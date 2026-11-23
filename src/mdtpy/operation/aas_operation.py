from __future__ import annotations

from typing import Optional

import copy
import datetime
import logging
import threading
import time
from http import HTTPStatus

import requests
from basyx.aas import model

from ..submodel import SubmodelService
from ..ref import ElementReference
from ..value import ElementValue, update_element_with_raw_value, get_value, RawElementValueType
from ..aas_misc import OperationVariable, OperationHandle, OperationResult
from ..exceptions import (OperationError, InvalidArgumentError, MDTException, CancellationError,
                          TimeoutError as MDTTimeoutError)
from .. import fa3st

logger = logging.getLogger(__name__)

# 오퍼레이터 호출에 사용되는 인자의 타입을 정의한다.
ArgumentType = ElementValue | RawElementValueType | ElementReference | model.SubmodelElement

# 서버에 허용하는 연산 실행 시간. 동기·비동기 호출이 같은 값을 쓴다.
_SERVER_TIMEOUT = datetime.timedelta(days=7)

DEFAULT_POLL_INTERVAL = 1.0  # 비동기 연산 상태 폴링 주기 (초)
DEFAULT_CANCEL_TIMEOUT = 3.0  # 취소 요청(DELETE)의 응답 대기 제한 시간 (초)
_CANCEL_CHECK_INTERVAL = 0.1  # 폴링 대기 중 취소 요청을 확인하는 주기 (초)

# FA³ST가 실행 중인 비동기 연산에 대해 돌려주는 실행 상태.
_RUNNING_STATES = ("Initiated", "Running")

# 아직 조회하지 않은 취소 엔드포인트 주소를 나타내는 표지.
_UNRESOLVED = object()


def _apply_arguments(op_variables: list[OperationVariable], kwargs: dict[str, ArgumentType]) -> None:
    """keyword 인자 값을 같은 ``id_short`` 의 연산 변수에 반영한다.

    여기서 난 오류는 연산을 호출하기 전이므로, 호출 뒤의 오류와 구분할 수 있게
    :class:`~mdtpy.exceptions.InvalidArgumentError` 로 감싼다. 참조 인자를 원격으로 읽다 난
    오류(:class:`~mdtpy.exceptions.MDTException`)는 원인 그대로 올린다.
    """
    for opv in op_variables:
        var_id = str(opv.value.id_short)
        if var_id in kwargs:
            arg = kwargs[var_id]
            try:
                match arg:
                    case ElementReference():
                        arg.read_value().apply_to(opv.value)
                    case ElementValue():
                        arg.apply_to(opv.value)
                    case model.SubmodelElement():
                        # OperationVariable의 idshort가 연산 변수의 식별자로 사용되기 때문에
                        # SubmodelElement의 idshort를 덮어쓰지 않도록 보존한다.
                        arg_name = opv.value.id_short
                        opv.value = arg
                        opv.value.id_short = arg_name
                    case _:
                        update_element_with_raw_value(opv.value, arg)
            except MDTException:
                raise
            except Exception as e:
                raise InvalidArgumentError(var_id, f"cannot apply argument '{var_id}': "
                                                   f"{type(e).__name__}: {e}") from e


def _to_output_values(result: OperationResult, operation_path: str) -> dict[str, ElementValue]:
    """연산 결과에서 출력·입출력 값을 꺼낸다. 실패한 결과이면 :class:`OperationError` 를 던진다."""
    if result.success:
        output_values:dict[str, ElementValue] = {}
        if result.output_op_variables is not None:
            for op_var in result.output_op_variables:
                output_values[str(op_var.value.id_short)] = get_value(op_var.value)
        if result.inoutput_op_variables is not None:
            for op_var in result.inoutput_op_variables:
                output_values[str(op_var.value.id_short)] = get_value(op_var.value)
        return output_values
    elif result.messages:
        raise OperationError(f'Operation {operation_path} failed: {result.messages}')
    else:
        raise OperationError(f'Operation {operation_path} failed')


def cancel_operation_execution(control_endpoint: str, handle: OperationHandle, *,
                               timeout: float = DEFAULT_CANCEL_TIMEOUT) -> bool:
    """MDTInstance의 취소 엔드포인트로 비동기 연산 실행의 취소를 요청한다.

    ``DELETE {control_endpoint}/operation-executions/<base64url(handle_id)>`` 를 보낸다. 응답은
    ``utils.rpc.restful`` 의 취소 규약을 따르므로 ``RESTfulAsyncRpcClient.cancel()`` 과 같은 규칙으로
    해석한다.

    * ``2xx`` + ``CANCELLED`` - 취소가 확정되었다(서버의 ``operation-status`` 는 이미 ``Canceled``). ``True``.
    * ``2xx`` + ``RUNNING`` - 취소는 받아들여졌고 연산은 멈추는 중이다. ``True``.
    * ``409 Conflict`` - 이미 끝난 실행이다. ``False``.
    * 그 외(``404`` 등) - 예외.

    Args:
        control_endpoint (str): 취소 엔드포인트 주소 (``InstanceDescriptor.operation_control_endpoint``).
        handle (OperationHandle): 비동기 연산 핸들.
        timeout (float): 응답 대기 제한 시간(초).
    Returns:
        bool: 취소가 받아들여졌으면 ``True``, 이미 끝난 실행이면 ``False``.
    Raises:
        MDTException: 서버가 ``2xx``/``409`` 외의 응답을 돌려준 경우(``404`` 이면 ``ResourceNotFoundError``).
        RuntimeError: ``2xx`` 응답의 상태가 ``CANCELLED``/``RUNNING`` 이 아닌 경우.
        requests.RequestException: HTTP 통신 자체가 실패한 경우.
    """
    url = (f"{control_endpoint.rstrip('/')}/operation-executions/"
           f"{fa3st.encode_base64url(handle.handle_id)}")
    resp = requests.delete(url, timeout=timeout, verify=fa3st.VERIFY_TLS)
    if resp.status_code == HTTPStatus.CONFLICT:
        logger.info("operation execution already finished, cannot cancel: handle=%s", handle.handle_id)
        return False
    if not 200 <= resp.status_code < 300:
        raise fa3st.to_exception(resp)

    status = resp.json().get("status")
    if status not in ("CANCELLED", "RUNNING"):
        raise RuntimeError(f"unexpected cancel response status: {status}")
    logger.info("operation cancel is accepted: handle=%s, status=%s", handle.handle_id, status)
    return True


def _lookup_control_endpoint(instance_id: str) -> Optional[str]:
    """전역 MDT Manager에서 인스턴스의 취소 엔드포인트 주소를 조회한다."""
    from ..instance import mdt_manager
    if mdt_manager is None:
        raise RuntimeError("mdt_manager is not initialized")
    return mdt_manager.instances[instance_id].descriptor.operation_control_endpoint


class AASOperationExecution:
    """AAS ``Operation`` 의 비동기 호출 한 번.

    :meth:`AASOperationService.new_execution` 으로 만든다. 호출마다 새로 만들고, 실행 ID·취소 요청
    여부 같은 상태는 이 객체에만 둔다. 그래서 같은 서비스로 실행이 겹쳐도 한 실행의 :meth:`cancel` 이
    다른 실행에 영향을 주지 않는다.

    :meth:`run` 은 ``invoke-async`` 로 연산을 시작하고 상태를 폴링하여 결과를 돌려준다. 실행 중인 연산은
    다른 스레드나 시그널 핸들러에서 :meth:`cancel` 로 취소할 수 있다. 취소는 MDTInstance의 취소
    엔드포인트(``InstanceDescriptor.operation_control_endpoint``)로 보낸다.

    시그널 핸들러에서 호출된 :meth:`cancel` 과도 안전하도록, 공유 상태는 재진입 가능한 ``RLock`` 으로
    필드를 읽고 쓰는 동안만 보호하고(HTTP 요청 중에는 쥐지 않는다), 폴링 대기는 짧은 ``sleep`` 을
    반복한다.
    """
    def __init__(self, submodel_svc: SubmodelService, operation_path: str,
                 in_op_variables: list[OperationVariable], inout_op_variables: list[OperationVariable], *,
                 control_endpoint: Optional[str] | object = _UNRESOLVED,
                 poll_interval: Optional[float] = None,
                 cancel_timeout: Optional[float] = None) -> None:
        """실행 객체를 만든다. 원격 호출은 하지 않는다.

        Args:
            submodel_svc (SubmodelService): 대상 Operation 이 속한 Submodel 서비스.
            operation_path (str): Submodel 내에서 Operation 을 가리키는 id_short 경로.
            in_op_variables (list[OperationVariable]): 인자를 반영한 입력 변수 목록(이 실행 전용).
            inout_op_variables (list[OperationVariable]): 인자를 반영한 입출력 변수 목록(이 실행 전용).
            control_endpoint: 취소 엔드포인트 주소. 생략하면 :meth:`run` 이 시작할 때 MDT Manager에서
                조회한다. ``None`` 이면 취소할 수 없는 것으로 본다.
            poll_interval (Optional[float]): 상태 폴링 주기(초). 생략하면 ``DEFAULT_POLL_INTERVAL``(1초).
            cancel_timeout (Optional[float]): 취소 요청의 응답 대기 제한 시간(초). 생략하면
                ``DEFAULT_CANCEL_TIMEOUT``(3초). Airflow는 SIGTERM 5초 뒤 SIGKILL을 보내므로 그보다 짧게 둔다.
        """
        self.__submodel_svc = submodel_svc
        self.__operation_path = operation_path
        self.__in_op_variables = in_op_variables
        self.__inout_op_variables = inout_op_variables
        self.poll_interval = DEFAULT_POLL_INTERVAL if poll_interval is None else poll_interval
        self.cancel_timeout = DEFAULT_CANCEL_TIMEOUT if cancel_timeout is None else cancel_timeout

        # 아래 상태는 다른 스레드나 시그널 핸들러의 cancel() 과 공유되므로 __lock 으로 보호한다.
        self.__lock = threading.RLock()
        self.__control_endpoint = control_endpoint
        self.__started = False            # run() 이 호출되었는지 여부.
        self.__handle: Optional[OperationHandle] = None   # 실행 ID. 받기 전에는 None.
        self.__cancel_requested = False   # cancel() 이 받아들여 기록했는지 여부.
        self.__cancel_accepted = False    # 서버가 취소 요청을 받아들였는지 여부.
        self.__finished = False           # run() 이 끝났는지 여부.
        self.__remote_finished = False    # 원격 실행이 끝난 것을 확인했는지 여부(상태 조회의 종료 상태 응답).

    @property
    def operation_path(self) -> str:
        return self.__operation_path

    @property
    def handle(self) -> Optional[OperationHandle]:
        """서버가 발급한 실행 ID. 받기 전이면 ``None``."""
        with self.__lock:
            return self.__handle

    def run(self, *, timeout: Optional[float] = None) -> dict[str, ElementValue]:
        """연산을 비동기 호출하고 끝날 때까지 기다려 출력 값을 돌려준다.

        한 실행 객체에서 한 번만 부를 수 있다. 시작하기 전에 :meth:`cancel` 이 호출되었으면 연산을
        호출하지 않고 :class:`~mdtpy.exceptions.CancellationError` 를 던진다.

        Args:
            timeout (Optional[float]): 연산 완료를 기다리는 제한 시간(초). ``None`` 이면 무제한.
                넘기면 연산 취소를 요청한 뒤 :class:`~mdtpy.exceptions.TimeoutError` 를 던진다.
                FA³ST는 비동기 호출의 서버 쪽 시간 제한을 적용하지 않으므로 시간 제한은 여기서 둔다.
        Returns:
            dict[str, ElementValue]: 출력·입출력 인자 식별자를 키로 하는 결과 값 목록.
        Raises:
            CancellationError: 취소되었거나 서버가 ``Canceled`` 로 끝낸 경우.
            OperationError: 연산이 실패했거나 서버가 시간 초과로 끝낸 경우.
            TimeoutError: ``timeout`` 안에 끝나지 않은 경우 (``mdtpy.TimeoutError``).
            RuntimeError: 이미 :meth:`run` 을 부른 경우.
        """
        with self.__lock:
            if self.__started:
                raise RuntimeError(f"run() is already called: op={self.__operation_path}")
            self.__started = True
        try:
            return self.__run(timeout)
        finally:
            with self.__lock:
                self.__finished = True

    def __run(self, timeout: Optional[float]) -> dict[str, ElementValue]:
        deadline = None if timeout is None else time.monotonic() + timeout
        self.__resolve_control_endpoint()
        with self.__lock:
            if self.__cancel_requested:
                raise CancellationError(f"operation is cancelled before it starts: op={self.__operation_path}")

        handle = self.__submodel_svc.invoke_operation_async(self.__operation_path, self.__in_op_variables,
                                                            self.__inout_op_variables, timeout=_SERVER_TIMEOUT)
        with self.__lock:
            self.__handle = handle
            cancel_pending = self.__cancel_requested
        logger.info("operation started: op=%s, handle=%s", self.__operation_path, handle.handle_id)
        if cancel_pending:
            self.__deliver_pending_cancel()

        while True:
            self.__wait_poll_interval()
            if self.__is_cancel_accepted():
                raise CancellationError(f"operation is cancelled: op={self.__operation_path}, "
                                        f"handle={handle.handle_id}")
            if deadline is not None and time.monotonic() >= deadline:
                self.__cancel_on_timeout()
                raise MDTTimeoutError(f"operation timed out: op={self.__operation_path}, "
                                      f"handle={handle.handle_id}, timeout={timeout}s")

            result = self.__submodel_svc.get_operation_async_status(self.__operation_path, handle)
            state = result.execution_state
            if state in _RUNNING_STATES:
                continue
            with self.__lock:
                self.__remote_finished = True
            if state == "Completed":
                if result.success and result.output_op_variables is None and result.inoutput_op_variables is None:
                    # 상태 응답에 결과가 담기지 않았으면 결과를 따로 읽는다.
                    result = self.__submodel_svc.get_operation_async_result(self.__operation_path, handle)
                return _to_output_values(result, self.__operation_path)
            elif state == "Canceled":
                raise CancellationError(f"operation is cancelled: op={self.__operation_path}, "
                                        f"handle={handle.handle_id}")
            elif state == "Failed":
                _to_output_values(result, self.__operation_path)
                raise OperationError(f'Operation {self.__operation_path} failed')
            elif state == "Timeout":
                raise OperationError(f'Operation {self.__operation_path} timed out on the server')
            else:
                raise RuntimeError(f"unexpected execution state: {state}, op={self.__operation_path}")

    def cancel(self) -> bool:
        """실행 중인 연산의 취소를 요청한다.

        다른 스레드나 시그널 핸들러에서 :meth:`run` 진행 중에 호출할 수 있다.

        * :meth:`run` 이 연산을 호출하기 전이면 기록만 하고 ``True`` 를 반환한다. :meth:`run` 은 연산을
          호출하지 않고 :class:`~mdtpy.exceptions.CancellationError` 를 던진다.
        * 연산을 호출했지만 아직 실행 ID를 받기 전이면 기록만 하고 ``True`` 를 반환한다. 실행 ID를 받는 즉시
          취소를 보낸다.
        * 실행 ID가 있으면 :func:`cancel_operation_execution` 으로 취소를 보낸다. 받아들여지면 :meth:`run` 은
          서버의 최종 상태를 기다리지 않고 :class:`~mdtpy.exceptions.CancellationError` 를 던진다.
        * 인스턴스에 취소 엔드포인트가 없으면 경고 로그를 남기고 ``False`` 를 반환한다. 연산은 계속된다.
        * 원격 실행이 끝난 것을 확인했으면(상태 조회의 종료 상태 응답) 요청을 보내지 않고 ``False`` 를 반환한다.
          실행 ID를 받기 전에 :meth:`run` 이 끝났어도 ``False`` 다. ``409`` 만으로는 원격 종료로 보지 않으므로, 그 뒤의
          :meth:`cancel` 은 다시 요청한다.
        * :meth:`run` 이 통신 오류 등으로 끝나 원격 종료를 확인하지 못했으면, :meth:`run` 이 끝난 뒤에도 취소를 보낸다.
        * 이미 받아들여진 취소를 다시 요청하면 요청 없이 ``True`` 를 반환한다.

        Returns:
            bool: 취소 요청이 기록되었거나 받아들여졌으면 ``True``, 그렇지 않으면 ``False``.
        Raises:
            MDTException: 취소 요청이 실패한 경우(실행 ID를 모르는 ``404`` 등). :func:`cancel_operation_execution` 참고.
        """
        with self.__lock:
            if self.__remote_finished:
                return False
            handle = self.__handle
            if handle is None and self.__finished:
                return False
            endpoint = self.__control_endpoint
            if endpoint is not _UNRESOLVED and endpoint is None:
                logger.warning("operation cannot be cancelled: the instance has no operation control endpoint, "
                               "op=%s", self.__operation_path)
                return False
            if self.__cancel_accepted:
                return True
            self.__cancel_requested = True
        if endpoint is _UNRESOLVED or handle is None:
            logger.info("operation cancel is recorded before the execution id is known: op=%s",
                        self.__operation_path)
            return True
        return self.__send_cancel(endpoint, handle)  # type: ignore[arg-type]

    def __send_cancel(self, endpoint: str, handle: OperationHandle) -> bool:
        accepted = cancel_operation_execution(endpoint, handle, timeout=self.cancel_timeout)
        if accepted:
            with self.__lock:
                self.__cancel_accepted = True
        # 409는 원격 종료로 확정하지 않는다(RESTfulAsyncRpcClient와 같은 규칙). 원격 종료는 상태 조회로 확인한다.
        return accepted

    def __resolve_control_endpoint(self) -> None:
        with self.__lock:
            if self.__control_endpoint is not _UNRESOLVED:
                return
        try:
            endpoint = _lookup_control_endpoint(self.__submodel_svc.instance_id)
        except Exception as e:
            logger.warning("failed to look up the operation control endpoint; the operation cannot be cancelled: "
                           "instance=%s, cause=%s", self.__submodel_svc.instance_id, e)
            endpoint = None
        if endpoint is None:
            logger.info("the instance has no operation control endpoint; the operation cannot be cancelled: "
                        "instance=%s", self.__submodel_svc.instance_id)
        with self.__lock:
            self.__control_endpoint = endpoint

    def __deliver_pending_cancel(self) -> None:
        """실행 ID를 받기 전에 기록된 취소 요청을 전달한다. 실패하면 로그만 남긴다."""
        with self.__lock:
            endpoint = self.__control_endpoint
            handle = self.__handle
        if endpoint is None or handle is None:
            return
        try:
            self.__send_cancel(endpoint, handle)  # type: ignore[arg-type]
        except Exception as e:
            logger.warning("failed to deliver the pending cancel: op=%s, handle=%s, cause=%s",
                           self.__operation_path, handle.handle_id, e)

    def __cancel_on_timeout(self) -> None:
        try:
            self.cancel()
        except Exception as e:
            logger.warning("failed to cancel the timed-out operation: op=%s, cause=%s", self.__operation_path, e)

    def __is_cancel_accepted(self) -> bool:
        with self.__lock:
            return self.__cancel_accepted

    def __wait_poll_interval(self) -> None:
        """``poll_interval`` 만큼 대기하되, 취소가 받아들여지면 바로 돌아온다."""
        end = time.monotonic() + self.poll_interval
        while not self.__is_cancel_accepted():
            remaining = end - time.monotonic()
            if remaining <= 0:
                return
            time.sleep(min(remaining, _CANCEL_CHECK_INTERVAL))


class AASOperationService:
    """AAS ``Operation`` SubmodelElement 하나의 호출을 담당하는 서비스.

    Submodel 내 특정 경로(``operation_path``)의 ``model.Operation`` 을 감싸,
    그 입력(``input_variable``)·입출력(``in_output_variable``)·출력(``output_variable``)
    변수를 :class:`~mdtpy.aas_misc.OperationVariable` 목록으로 보관한다.

    * :meth:`invoke` - keyword 인자를 넘겨 연산을 동기 호출하고 출력 값을 돌려받는다. 취소할 수 없다.
    * :meth:`new_execution` - 비동기 호출 한 번을 나타내는 :class:`AASOperationExecution` 을 만든다.
      실행 중에 취소할 수 있다.

    Attributes:
        in_op_variables (list[OperationVariable]): 입력 변수 목록.
        inout_op_variables (list[OperationVariable]): 입출력 변수 목록.
        out_op_variables (list[OperationVariable]): 출력 변수 목록.
    """
    def __init__(self, submodel_svc:SubmodelService, operation_path:str) -> None:
        """지정한 경로의 SubmodelElement 를 ``Operation`` 으로 검증하고 서비스를 초기화한다.

        Args:
            submodel_svc (SubmodelService): 대상 Operation 이 속한 Submodel 서비스.
            operation_path (str): Submodel 내에서 Operation 을 가리키는 id_short 경로.
        Raises:
            ValueError: ``operation_path`` 가 가리키는 SubmodelElement 가
                ``model.Operation`` 이 아닌 경우.
        """
        self.__submodel_svc = submodel_svc
        self.__operation_path = operation_path

        # Submodel 내에서 지정한 경로의 SubmodelElement 를 조회하고
        # ``model.Operation`` 인지 확인한다.
        op = submodel_svc.submodel_elements[operation_path]
        if not isinstance(op, model.Operation):
            raise ValueError(f"not an Operation: path={operation_path}, type={type(op).__name__}")

        self.in_op_variables = [ OperationVariable(value=var) for var in op.input_variable ]
        self.inout_op_variables = [ OperationVariable(value=var) for var in op.in_output_variable ]
        self.out_op_variables = [ OperationVariable(value=var) for var in op.output_variable ]

    def invoke(self, **kwargs: ArgumentType) -> dict[str, ElementValue]:
        """연산을 동기 호출하고 출력 값을 돌려준다.

        전달된 keyword 인자로 입력·입출력 변수를 갱신한 뒤 연산을 호출한다.
        각 인자 값의 형태에 따라 다음과 같이 반영된다.

        * :class:`~mdtpy.ref.ElementReference`: 참조가 가리키는 값을 읽어 반영.
        * :class:`~mdtpy.value.ElementValue`: 값을 그대로 반영.
        * ``model.SubmodelElement``: 변수의 ``id_short`` 를 보존한 채 요소 자체를 대체.
        * 그 외 raw 값(:data:`~mdtpy.value.RawElementValueType`): 원시 값으로 반영.

        Args:
            **kwargs (ArgumentType): 연산 인자 식별자(``id_short``)를 키로, 전달할 인자
                값을 값으로 하는 keyword 인자.
        Returns:
            dict[str, ElementValue]: 출력·입출력 인자 식별자를 키로 하는 결과 값 목록.
        Raises:
            InvalidArgumentError: 인자 값을 연산 변수에 적용하지 못한 경우. 연산은 호출하지 않았다.
            OperationError: 연산 호출이 실패한 경우.
        """
        _apply_arguments(self.in_op_variables + self.inout_op_variables, kwargs)
        result = self.__submodel_svc.invoke_operation_sync(self.__operation_path,
                                                          self.in_op_variables,
                                                          self.inout_op_variables,
                                                          timeout=_SERVER_TIMEOUT)
        return _to_output_values(result, self.__operation_path)

    def new_execution(self, **kwargs: ArgumentType) -> AASOperationExecution:
        """비동기 호출 한 번을 나타내는 실행 객체를 만든다. 원격 연산 호출은 하지 않는다.

        연산 변수를 복사해 인자를 반영하므로 서비스의 변수와 다른 실행 객체의 변수는 바뀌지 않는다.
        인자 반영 규칙은 :meth:`invoke` 와 같다. 실행 객체는 원격 호출 전에 만들어지므로, 호출자가
        실행 객체를 보관한 뒤 들어온 취소도 받을 수 있다.

        Args:
            **kwargs (ArgumentType): 연산 인자 식별자(``id_short``)를 키로 하는 keyword 인자.
        Returns:
            AASOperationExecution: 실행 객체. :meth:`AASOperationExecution.run` 으로 실행한다.
        Raises:
            InvalidArgumentError: 인자 값을 연산 변수에 적용하지 못한 경우.
        """
        in_vars = copy.deepcopy(self.in_op_variables)
        inout_vars = copy.deepcopy(self.inout_op_variables)
        _apply_arguments(in_vars + inout_vars, kwargs)
        return AASOperationExecution(self.__submodel_svc, self.__operation_path, in_vars, inout_vars)
