from __future__ import annotations

from typing import Any, Optional
from http import HTTPStatus
import logging
import threading
import time

import requests

from mdtpy.ref import ElementReference

from .rpc_request_message import RpcRequestMessage
from .rpc_response_message import RpcResponseMessage, parse_response_message
from .rpc_state import RpcState
from .common import DEFAULT_TIMEOUT, VERIFY_TLS, RpcArgument, encode_argument_to_json_node
from .error import RpcExecutionError, RpcCancelledError
from mdtpy.value import ElementValue

logger = logging.getLogger(__name__)

DEFAULT_POLL_INTERVAL = 3.0  # 세션 상태 폴링 주기 (초)
DEFAULT_CANCEL_TIMEOUT = 3.0  # 취소 요청(DELETE)의 응답 대기 제한 시간 (초)
_CANCEL_CHECK_INTERVAL = 0.1  # 폴링 대기 중 취소 요청을 확인하는 주기 (초)


class RESTfulAsyncRpcClient:
    """원격 연산(operation)을 비동기 방식의 HTTP로 호출하는 클라이언트.

    연산을 시작시키는 최초 POST 요청으로 세션을 얻고(``RUNNING``), 이후 주기적 폴링으로 세션 상태를
    조회하여 완료를 기다린다. 연산 상태에 따라 다음과 같이 동작한다.

    * ``COMPLETED`` - 연산 출력을 결과로 반환한다.
    * ``FAILED`` - 복원된 원인 예외를 ``__cause__`` 로 갖는 :class:`RpcExecutionError` 를 던진다.
    * ``CANCELLED`` - :class:`RpcCancelledError` 를 던진다.

    수행 중인 연산은 :meth:`cancel` 로 취소할 수 있다. 취소가 받아들여지면 :meth:`call` 은 원격의
    최종 상태를 기다리지 않고 바로 :class:`RpcCancelledError` 를 던진다.
    """

    def __init__(self, *, base_url: str, op_endpoint: str,
                 inputs: dict[str, Optional[RpcArgument]],
                 outputs: Optional[dict[str, ElementReference]] = None,
                 poll_interval: float = DEFAULT_POLL_INTERVAL,
                 timeout: Optional[float] = None,
                 request_timeout: float = DEFAULT_TIMEOUT,
                 cancel_timeout: float = DEFAULT_CANCEL_TIMEOUT,
                 verify_tls: bool = VERIFY_TLS) -> None:
        """클라이언트를 생성한다.

        :param base_url: 연산 서버의 기본 URL. 연산 호출 URL과 세션 상태 조회 URL의 접두어로 사용된다.
        :param op_endpoint: 연산 엔드포인트. 최종 호출 URL은 ``base_url + op_endpoint`` 로
            단순 연결되므로 ``op_endpoint`` 는 ``/`` 로 시작해야 한다.
            (예: ``"/operations/AddAndSleep"``)
        :param inputs: 연산 입력 인자. (입력 이름 → 값, 필수) 값으로는 ``ElementValue`` /
            ``ElementReference`` / 리터럴(str/int/float/bool)을 받는다.
        :param outputs: 연산 출력 인자. (출력 이름 → ``ElementReference``) 생략하면 출력
            인자 없이 호출한다.
        :param poll_interval: 세션 상태 폴링 주기(초). (기본값 3초)
        :param timeout: 연산 완료를 기다리는 전체 제한 시간(초). ``None`` 이면 무제한.
        :param request_timeout: 개별 HTTP 요청의 응답 대기 제한 시간(초).
        :param cancel_timeout: 취소 요청(``DELETE``)의 응답 대기 제한 시간(초). (기본값 3초)
            종료 신호를 받은 뒤 짧은 시간 안에 취소를 전달해야 하는 경우(예: Airflow task 중단)를
            위해 ``request_timeout`` 보다 짧게 둔다.
        :param verify_tls: TLS 인증서 검증 여부.
        :raises ValueError: ``base_url`` 또는 ``op_endpoint`` 가 비어 있는 경우.
        """
        if not base_url:
            raise ValueError("base_url is not specified")
        if not op_endpoint:
            raise ValueError("op_endpoint is not specified")

        self.base_url = base_url
        self.op_endpoint = op_endpoint
        self.inputs = inputs
        self.outputs = outputs
        self.poll_interval = poll_interval
        self.timeout = timeout
        self.request_timeout = request_timeout
        self.cancel_timeout = cancel_timeout
        self.verify_tls = verify_tls

        # 아래 상태는 다른 스레드나 시그널 핸들러의 cancel() 과 공유되므로 __lock 으로 보호한다.
        # 시그널 핸들러는 lock 을 쥔 스레드 안에서도 실행될 수 있으므로 재진입 가능한 RLock 을 쓴다.
        self.__lock = threading.RLock()
        self.__session_url: Optional[str] = None  # 연산 세션 URL. 연산 시작 전에는 None.
        self.__cancel_requested = False  # cancel() 이 호출되었는지 여부.
        self.__cancel_accepted = False   # 원격이 취소 요청을 받아들였는지 여부.
        self.__finished = False          # call() 이 끝났는지 여부.
        self.__remote_finished = False   # 원격 연산이 끝난 것을 확인했는지 여부(종료 상태 응답 또는 200 CANCELLED).

    @property
    def session_url(self) -> Optional[str]:
        """연산 시작 후 할당된 세션 URL을 반환한다. 시작 전이면 ``None``."""
        with self.__lock:
            return self.__session_url

    def call(self) -> dict[str, Any]:
        """연산을 호출하고 완료될 때까지 폴링하여 결과 출력을 반환한다.

        연산 시작 후 ``poll_interval`` 만큼 대기한 뒤 첫 폴링을 수행한다. 대기 중에
        :meth:`cancel` 이 받아들여지면 다음 폴링을 기다리지 않고 :class:`RpcCancelledError` 를 던진다.
        호출 전에 이미 :meth:`cancel` 이 호출되었으면 연산을 시작하지 않고 바로 던진다.

        Note:
            ``timeout`` 초과 시 :class:`TimeoutError` 를 던지지만 서버 측 세션은
            취소되지 않고 계속 실행된다. 중단이 필요하면 :meth:`call` 이 끝난 뒤 :meth:`cancel` 을
            호출한다. 폴링 중 통신 오류로 끝난 경우도 같다.

        :return: 연산 출력. (출력 이름 → 값)
        :raises RpcExecutionError: 원격 연산이 ``FAILED`` 상태로 종료된 경우.
        :raises RpcCancelledError: 원격 연산이 ``CANCELLED`` 상태로 종료되었거나, :meth:`cancel` 이
            받아들여진 경우.
        :raises TimeoutError: 제한 시간 내에 연산이 완료되지 않은 경우.
        :raises RuntimeError: 예상치 못한 연산 상태가 반환된 경우.
        :raises RestfulRemoteException: HTTP 에러 응답이 구조화된 에러 본문
            (``code``/``message``)을 담은 경우.
        :raises requests.HTTPError: 그 외 HTTP 통신 자체가 실패한 경우.
        """
        try:
            return self.__call()
        finally:
            with self.__lock:
                self.__finished = True

    def __call(self) -> dict[str, Any]:
        deadline = None if self.timeout is None else time.monotonic() + self.timeout
        with self.__lock:
            if self.__cancel_requested:
                raise RpcCancelledError("rpc is cancelled before it starts")
        self.__start()

        while True:
            self.__wait_poll_interval()
            if self.__is_cancel_accepted():
                raise RpcCancelledError(f"rpc is cancelled: session={self.__session_url}")
            if deadline is not None and time.monotonic() >= deadline:
                raise TimeoutError(f"rpc timed out: session={self.__session_url}")

            resp = self.__poll()
            if resp.state == RpcState.RUNNING:
                logger.info("rpc is running, session=%s", self.__session_url)
                continue
            with self.__lock:
                self.__remote_finished = True
            if resp.state == RpcState.COMPLETED:
                logger.info("rpc is completed, session=%s, outputs=%s",
                            self.__session_url, resp.outputs)
                return resp.outputs if resp.outputs is not None else {}
            elif resp.state == RpcState.FAILED:
                cause = resp.to_exception()
                raise RpcExecutionError(f"rpc failed: {cause}") from cause
            elif resp.state == RpcState.CANCELLED:
                raise RpcCancelledError(f"rpc is cancelled: session={self.__session_url}")
            else:
                raise RuntimeError(f"unexpected rpc state: {resp.state}")

    def cancel(self) -> bool:
        """수행 중인 연산의 취소를 요청한다.

        다른 스레드나 시그널 핸들러에서 :meth:`call` 진행 중에 호출할 수 있다.

        * :meth:`call` 전이거나 아직 세션을 받기 전(연산 시작 요청 중)이면 취소 요청을 기록만 하고
          ``True`` 를 반환한다. :meth:`call` 전이면 연산을 시작하지 않고, 시작 요청 중이면 세션을
          받는 즉시 취소를 전달한다. 시작이 실패하면 기록은 버려진다.
        * 세션이 있으면 세션 URL로 ``DELETE`` 를 보낸다. (응답 대기 제한 시간은 ``cancel_timeout``)
          응답 상태 코드에 따라 다음과 같이 처리한다.

          - ``2xx`` + ``CANCELLED`` - 취소가 확정되었다. ``True``.
          - ``2xx`` + ``RUNNING`` - 취소는 받아들여졌고 원격은 멈추는 중이다. ``True``.
          - ``409 Conflict`` - 이미 종료되었거나 원격이 취소를 거부했다. ``False``.
          - 그 외(세션이 없거나 회수된 ``404`` 등) - 예외가 그대로 전파된다.

        * 원격 연산이 끝난 것을 확인했으면(상태 조회의 종료 상태 응답, 또는 ``200 CANCELLED``) 요청을 보내지 않고
          ``False`` 를 반환한다. 세션을 받기 전에 :meth:`call` 이 끝났어도(시작 실패) ``False`` 다. ``409`` 는
          "이미 끝남"과 "취소 거부"를 모두 뜻하므로 원격 종료로 보지 않는다. 그래서 그 뒤의 :meth:`cancel` 은 다시 요청한다.
        * :meth:`call` 이 시간 초과나 통신 오류로 끝나 원격 종료를 확인하지 못했으면, :meth:`call` 이 끝난 뒤에도
          세션으로 ``DELETE`` 를 보낸다.

        ``True`` 는 원격이 취소 요청을 받아들였다는 뜻이며, 원격 연산이 실제로 멈췄음을 보장하지는
        않는다.

        :return: 취소 요청이 기록되었거나 받아들여졌으면 ``True``, 취소할 대상이 없으면 ``False``.
        :raises RuntimeError: 응답 상태가 ``CANCELLED`` / ``RUNNING`` 이 아닌 경우.
        :raises RestfulRemoteException: 세션이 존재하지 않는 등 취소 요청 자체가 실패한 경우.
        :raises requests.RequestException: 그 외 HTTP 통신 자체가 실패한 경우.
        """
        with self.__lock:
            if self.__remote_finished:
                return False
            session_url = self.__session_url
            if session_url is None and self.__finished:
                return False
            self.__cancel_requested = True
        if session_url is None:
            logger.info("rpc cancel is requested before the session exists: op=%s",
                        self.op_endpoint)
            return True
        return self.__send_cancel(session_url)

    def __send_cancel(self, session_url: str) -> bool:
        """세션 URL로 취소 요청을 보내고, 받아들여졌는지 여부를 반환한다."""
        http_resp = requests.delete(session_url, timeout=self.cancel_timeout,
                                    verify=self.verify_tls)
        if http_resp.status_code == HTTPStatus.CONFLICT:
            # 대상 세션이 이미 종료 상태이거나 원격이 취소를 거부한 경우.
            # 409는 "이미 끝남"과 "취소 거부"를 모두 뜻하므로 원격 종료로 확정하지 않는다. 원격 종료는 상태 조회로 확인한다.
            logger.info("rpc cannot be cancelled: session=%s", session_url)
            return False

        resp = parse_response_message(http_resp)
        if resp.state not in (RpcState.CANCELLED, RpcState.RUNNING):
            # 취소할 수 없는 경우는 409로 전달되므로, 2xx에 그 외의 종료 상태가 올 수 없다.
            raise RuntimeError(f"unexpected rpc state: {resp.state}")

        logger.info("rpc cancel is accepted: session=%s, state=%s", session_url, resp.state.value)
        with self.__lock:
            self.__cancel_accepted = True
            if resp.state == RpcState.CANCELLED:
                self.__remote_finished = True
        return True

    def __deliver_pending_cancel(self, session_url: str) -> None:
        """세션을 받기 전에 기록된 취소 요청을 전달한다. 실패하면 로그만 남긴다."""
        try:
            self.__send_cancel(session_url)
        except Exception as e:
            logger.warning("failed to deliver the pending cancel: session=%s, cause=%s",
                           session_url, e)

    def __is_cancel_accepted(self) -> bool:
        with self.__lock:
            return self.__cancel_accepted

    def __wait_poll_interval(self) -> None:
        """``poll_interval`` 만큼 대기하되, 취소가 받아들여지면 바로 돌아온다.

        시그널 핸들러에서 호출된 :meth:`cancel` 과도 안전하게 동작하도록, 잠금 대기 대신 짧은
        ``sleep`` 을 반복한다.
        """
        end = time.monotonic() + self.poll_interval
        while not self.__is_cancel_accepted():
            remaining = end - time.monotonic()
            if remaining <= 0:
                return
            time.sleep(min(remaining, _CANCEL_CHECK_INTERVAL))

    def __start(self) -> None:
        """폴링을 시작하기 전에 연산을 호출하여 세션을 확보한다."""
        logger.info("calling rpc: %s, inputs=%s", self.op_endpoint, self.inputs)

        inputs = { name:encode_argument_to_json_node(arg) for name, arg in self.inputs.items() }
        outputs = { name:arg.to_json_node() for name, arg in self.outputs.items() } if self.outputs is not None else None

        request_msg = RpcRequestMessage(inputs, outputs)
        op_url = self.base_url + self.op_endpoint
        http_resp = requests.post(op_url, json=request_msg.to_json_object(),
                                    timeout=self.request_timeout, verify=self.verify_tls)
        resp = parse_response_message(http_resp)
        # 비동기 연산 시작 응답은 RUNNING 또는 FAILED 만 가능하다.
        if resp.state == RpcState.RUNNING:
            assert resp.session_endpoint is not None
            session_url = self.base_url + resp.session_endpoint
            with self.__lock:
                self.__session_url = session_url
                cancel_pending = self.__cancel_requested
            if cancel_pending:
                self.__deliver_pending_cancel(session_url)
        elif resp.state == RpcState.FAILED:
            cause = resp.to_exception()
            raise RpcExecutionError(f"operation failed: {cause}") from cause
        else:
            raise RuntimeError(f"unexpected state: {resp.state}")

    def __poll(self) -> RpcResponseMessage:
        """세션 상태를 한 번 조회한다."""
        http_resp = requests.get(self.__session_url,
                                       timeout=self.request_timeout,
                                       verify=self.verify_tls)
        return parse_response_message(http_resp)
