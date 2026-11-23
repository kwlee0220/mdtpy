"""Airflow task 본문으로 실행되는 `Operator`의 추상 베이스를 정의한다.

`Operator`는 `DagTaskArgument`로 기술된 입력 명세를 받아, task 실행 시점에
`DagContext`를 통해 실제 값을 해석하고 동작을 수행한다. 구체 구현들은
`set_element` / `operation_submodel` / `aas_operation` / `restful_async_rpc` /
`restful_rpc` / `python_script` 모듈에 각각 분리되어 있다.
"""

from __future__ import annotations

from typing import Optional, Protocol

from abc import ABC, abstractmethod
import logging
import threading

from ..dag_task_argument import DagTaskArgument, ElementReferenceArgument
from ..dag_context import DagContext

__all__ = ['Operator', 'DagTaskInputArgument', 'DagTaskOutputArgument']

logger = logging.getLogger(__name__)

# 입력 인자는 세 가지 `DagTaskArgument`(task_output/reference/literal) 중 무엇이든 허용한다.
DagTaskInputArgument = DagTaskArgument

# 출력 인자의 경우에는 `ElementReferenceArgument`만 허용한다.
# 이는 연산 호출 결과가 저장될 SubmodelElement의 위치를 지정한다.
DagTaskOutputArgument = ElementReferenceArgument


class Operator(ABC):
    """Airflow task 본문으로 실행되는 동작의 추상 베이스이다."""

    @abstractmethod
    def run(self, context:Optional[DagContext]=None) -> None:
        """`context` 하에서 이 Operator를 실행한다.
        `context`가 `None`이면 기본 컨텍스트를 생성한다."""
        ...

    def cancel(self) -> bool:
        """실행 중인 `run()`의 취소를 요청한다.

        다른 스레드나 시그널 핸들러(Airflow의 `on_kill()`)에서 호출되며, 예외를 던지지 않는다.
        기본 구현은 취소를 지원하지 않으므로 아무것도 하지 않고 `False`를 반환한다. 원격 작업을
        취소할 수 있는 Operator는 이 메소드를 재정의한다.

        :return: 취소 요청이 기록되었거나 받아들여졌으면 `True`, 그렇지 않으면 `False`.
        """
        return False


class _CancellableExecution(Protocol):
    def cancel(self) -> bool: ...


class ExecutionCancelSlot:
    """`run()`이 만든 원격 실행 객체와, 그 전에 들어온 취소 요청을 보관한다.

    `cancel()`은 `run()`이 입력 인자를 해석하는 중(실행 객체를 만들기 전)에도 올 수 있다. 이때는 요청을
    기록해 두었다가 `attach()`가 실행 객체를 받는 즉시 그 객체의 `cancel()`을 부른다. 실행 객체는 원격 호출
    전에 취소되면 연산을 시작하지 않는다. 다른 스레드나 시그널 핸들러에서 불려도 안전하도록 상태는 재진입
    가능한 `RLock`으로 보호한다.
    """
    def __init__(self, name: str) -> None:
        self.__name = name
        self.__lock = threading.RLock()
        self.__execution: Optional[_CancellableExecution] = None
        self.__cancel_requested = False

    def attach(self, execution: _CancellableExecution) -> None:
        """실행 객체를 보관한다. 그 전에 취소가 요청되었으면 곧바로 취소한다."""
        with self.__lock:
            self.__execution = execution
            cancel_requested = self.__cancel_requested
        if cancel_requested:
            execution.cancel()

    def cancel(self) -> bool:
        """보관한 실행 객체의 취소를 요청한다. 예외는 로그만 남기고 `False`를 반환한다.

        :return: 취소 요청이 기록되었거나 받아들여졌으면 `True`, 그렇지 않으면 `False`.
        """
        with self.__lock:
            self.__cancel_requested = True
            execution = self.__execution
        if execution is None:
            logger.info("cancel is requested before the execution starts: %s", self.__name)
            return True
        try:
            return execution.cancel()
        except Exception as e:
            logger.warning("failed to cancel the execution: %s, cause=%s", self.__name, e)
            return False
