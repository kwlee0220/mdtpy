"""특정 instance의 submodel `Operation`을 호출하는 `OperationSubmodelOperator`를 정의한다."""

from __future__ import annotations

from typing import Mapping, Optional

import logging

from ... import ElementReference, OperationSubmodelService
from ..dag_context import DagContext, AirflowDagContext
from .operator import Operator, DagTaskInputArgument, ExecutionCancelSlot

logger = logging.getLogger(__name__)

__all__ = ['OperationSubmodelOperator']


class OperationSubmodelOperator(Operator):
    """특정 instance의 submodel `Operation`을 호출하는 `Operator`이다.

    `run`은 입력 명세와 출력 명세를 병합하여 `new_execution`에 넘긴다. 출력 명세를 함께
    전달하는 이유는, 실행 객체가 kwargs로 받은 `ElementReference` 중 출력 인자에 해당하는 것에
    연산 결과를 자동으로 기록하기 때문이다(`OperationSubmodelService.invoke`와 같은 규칙).

    연산은 비동기 호출(`invoke-async`)로 실행하므로, 실행 중에 `cancel()`로 취소할 수 있다(Airflow task 중단 시
    `on_kill()`이 부른다). 취소되면 출력을 기록하지 않고 `mdtpy.CancellationError`를 던진다.
    """

    def __init__(self, instance: str, submodel: str, *,
                inputs: Mapping[str, DagTaskInputArgument],
                outputs: Mapping[str, ElementReference] = {}) -> None:
        self.instance = instance
        self.submodel = submodel
        self.inputs = inputs
        self.outputs = outputs
        self.__cancel_slot = ExecutionCancelSlot(f"{instance}:{submodel}")

    def run(self, context:Optional[DagContext]=None) -> None:
        """대상 submodel이 Operation submodel인지 확인한 뒤 인자를 해석하여 호출한다."""
        logger.info(f"Invoking operation {self.instance}:{self.submodel} "
                    f"with inputs {self.inputs} and outputs {self.outputs}")
        if context is None:
            context = AirflowDagContext()

        submodel = context.get_submodel(self.instance, self.submodel)
        # 조회된 Submodel이 OperationSubmodelService가 아니면 예외를 발생시킨다.
        if not isinstance(submodel, OperationSubmodelService):
            raise ValueError(f"Submodel {self.instance}:{self.submodel} is not an operation submodel")

        # 입력 인자와 출력 인자를 병합하여 kwargs로 전달한다.
        # 출력 인자는 연산 결과를 기록할 ElementReference이다.
        in_args = { arg_id: arg.get(context) for arg_id, arg in self.inputs.items() }
        args = { **in_args, **self.outputs }

        # 실행 객체의 run()은 연산이 성공하면 출력 인자에 해당하는 ElementReference에 결과를 기록한다.
        execution = submodel.new_execution(**args)
        # 입력을 해석하는 중에 취소가 요청되었으면 여기서 취소되어 run()은 연산을 시작하지 않는다.
        self.__cancel_slot.attach(execution)
        out_arg_values = execution.run()
        context.set_task_outputs(out_arg_values)

    def cancel(self) -> bool:
        """실행 중인 연산의 취소를 요청한다. `OperationSubmodelExecution.cancel()`에 위임한다.

        실행 객체를 만들기 전(입력 해석 중)이면 요청을 기록해 두었다가 만든 직후 취소하므로 연산은 시작되지
        않는다. 인스턴스에 취소 엔드포인트가 없거나 취소 요청이 실패하면 로그만 남기고 `False`를 반환한다.
        """
        return self.__cancel_slot.cancel()

    def __repr__(self) -> str:
        return ( f"{self.__class__.__name__}(task={self.instance}:{self.submodel}, "
                 f"inputs={self.inputs}, "
                 f"outputs={self.outputs})" )
