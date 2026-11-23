from __future__ import annotations

from typing import Optional

from ..submodel import SubmodelService
from ..descriptor import MDTOperationDescriptor, MDTSubmodelDescriptor
from ..ref import ElementReference, reference
from ..value import ElementValue
from ..exceptions import OutputWriteError, InvalidArgumentError
from .aas_operation import AASOperationService, AASOperationExecution, ArgumentType


class OperationSubmodelService(SubmodelService):
    """MDT ``Operation`` Submodel 하나를 감싸 연산 호출을 담당하는 서비스.

    연산 등록정보(:class:`~mdtpy.descriptor.MDTOperationDescriptor`)에 기술된
    입력·출력 인자 정의를 바탕으로, 호출 시 지정되지 않은 입력 인자는 등록정보의
    기본 참조(:class:`~mdtpy.ref.ElementReference`)로 채우고, 출력 인자로 참조가
    주어지면 결과 값을 그 참조 위치에 반영한다. 실제 동기 호출은 내부
    :class:`~mdtpy.operation.AASOperationService` 에 위임한다.

    Attributes:
        input_arg_descs: 입력 인자 등록정보 목록.
        output_arg_desc_dict (dict): 출력 인자 식별자를 키로 하는 등록정보 사전.
        op (AASOperationService): 실제 연산 호출을 수행하는 서비스.
    """
    def __init__(self, instance_id:str, sm_desc:MDTSubmodelDescriptor,
                 op_desc:MDTOperationDescriptor) -> None:
        """연산 등록정보로부터 서비스를 초기화한다.

        Args:
            instance_id (str): 연산 Submodel 이 속한 MDT 인스턴스 식별자.
            sm_desc (MDTSubmodelDescriptor): 연산 Submodel 의 등록정보.
            op_desc (MDTOperationDescriptor): 연산의 입력·출력 인자 등록정보.
        """
        super().__init__(instance_id, sm_desc)
        self.__op_desc = op_desc
        self.input_arg_descs = op_desc.input_arguments
        self.output_arg_desc_dict = { desc.id:desc for desc in op_desc.output_arguments }
        self.op = AASOperationService(self, 'Operation')

    @property
    def operation_descriptor(self) -> MDTOperationDescriptor:
        """
        연산의 등록정보를 반환한다.

        Returns:
          MDTOperationDescriptor: 연산의 등록정보.
        """
        return self.__op_desc

    def invoke(self, **kwargs: ArgumentType) -> dict[str, ElementValue]:
        """연산을 호출하고 출력 값을 돌려준다.

        지정하지 않은 입력 인자는 등록정보의 기본 참조로 채워진다. 출력 인자에
        :class:`~mdtpy.ref.ElementReference` 를 전달하면 결과 값이 그 참조 위치에
        갱신되고, 참조를 전달하지 않은 출력 인자는 등록정보에 정의된 참조에 갱신된다.
        입력이기도 한 출력 인자(입출력 인자)에 참조가 아닌 값을 주면, 그 값은 입력으로만
        쓰이고 결과는 등록정보에 정의된 참조에 갱신된다.

        출력 전용 인자에는 결과를 저장할 위치만 지정할 수 있으므로 ``ElementReference`` 만
        받는다. 다른 값을 주면 연산을 호출하지 않고 ``ValueError`` 를 낸다.

        Args:
            **kwargs (ArgumentType): 연산 인자 식별자(``id``)를 키로, 전달할 인자 값을
                값으로 하는 keyword 인자.
        Returns:
            dict[str, ElementValue]: 출력·입출력 인자 식별자를 키로 하는 결과 값 목록.
        Raises:
            InvalidArgumentError: 출력 전용 인자에 ``ElementReference`` 가 아닌 값을 주었거나, 입력 인자 값을
                연산 변수에 적용하지 못한 경우. 연산은 호출하지 않았다(``ValueError`` 이기도 하다).
            OperationError: 연산 호출이 실패한 경우.
            OutputWriteError: 연산은 성공했으나 출력 값을 저장하지 못한 경우. 나머지 출력은 저장을
                시도하며, 예외에 결과 전체(``outputs``)와 실패한 출력(``failures``)을 담는다.
        """
        input_args_dict = self._to_input_arguments(kwargs)
        result = self.op.invoke(**input_args_dict)
        self._write_outputs(result, kwargs)
        return result

    def new_execution(self, **kwargs: ArgumentType) -> OperationSubmodelExecution:
        """비동기 호출 한 번을 나타내는 실행 객체를 만든다. 원격 연산 호출은 하지 않는다.

        인자 처리 규칙과 출력 저장 규칙은 :meth:`invoke` 와 같다. 인자 검사와 기본 참조 채우기는 여기서
        하고, 출력 저장은 실행 객체의 :meth:`OperationSubmodelExecution.run` 이 연산이 성공한 뒤에 한다.
        실행 중에는 :meth:`OperationSubmodelExecution.cancel` 로 취소할 수 있고, 취소되면 출력을 저장하지
        않는다.

        Args:
            **kwargs (ArgumentType): 연산 인자 식별자(``id``)를 키로 하는 keyword 인자.
        Returns:
            OperationSubmodelExecution: 실행 객체.
        Raises:
            InvalidArgumentError: 출력 전용 인자에 ``ElementReference`` 가 아닌 값을 주었거나, 입력 인자 값을
                연산 변수에 적용하지 못한 경우.
        """
        input_args_dict = self._to_input_arguments(kwargs)
        return OperationSubmodelExecution(self, self.op.new_execution(**input_args_dict), kwargs)

    def _to_input_arguments(self, kwargs: dict[str, ArgumentType]) -> dict[str, ArgumentType]:
        """인자를 검사하고, 지정하지 않은 입력 인자를 등록정보의 기본 참조로 채운 입력 인자 목록을 만든다."""
        input_ids = { arg_desc.id for arg_desc in self.input_arg_descs }
        for arg_id, argspec in kwargs.items():
            if (arg_id in self.output_arg_desc_dict and arg_id not in input_ids
                    and not isinstance(argspec, ElementReference)):
                raise InvalidArgumentError(arg_id, f"output argument '{arg_id}' accepts only an ElementReference "
                                 f"(the location to store the result): {argspec!r}")

        # 함수 인자로 전달된 값을 input argument에 반영시킨다.
        input_args_dict: dict[str, ArgumentType] = {}
        for arg_desc in self.input_arg_descs:
            input_args_dict[arg_desc.id] = kwargs.get(arg_desc.id, reference(arg_desc.reference))
        return input_args_dict

    def _write_outputs(self, result: dict[str, ElementValue], kwargs: dict[str, ArgumentType]) -> None:
        """결과 값마다 저장 위치를 정해 갱신한다.

        연산은 이미 성공했으므로, 저장 실패를 연산 실패와 구분할 수 있도록 :class:`OutputWriteError` 로 모아
        알린다. 한 출력의 실패가 나머지 출력의 저장을 막지 않게 끝까지 시도한다.
        """
        failures: dict[str, Exception] = {}
        for arg_id, argv in result.items():
            try:
                if isinstance(argspec := kwargs.get(arg_id), ElementReference):
                    # 인자를 통해 출력 값을 저장할 ElementReference가 전달된 경우에는
                    # 해당 ElementReference의 값을 갱신한다.
                    argspec.update_value(argv)
                elif (def_out_arg := self.output_arg_desc_dict.get(arg_id)) is not None:
                    # 인자에 저장될 위치가 지정되지 않은 경우에는 연산 서브모델에
                    # 등록된 출력 인자에 해당하는 ElementReference의 값을 갱신한다.
                    reference(def_out_arg.reference).update_value(argv)
            except Exception as e:
                failures[arg_id] = e
        if failures:
            raise OutputWriteError(result, failures)


class OperationSubmodelExecution:
    """Operation 서브모델 연산의 비동기 호출 한 번.

    :meth:`OperationSubmodelService.new_execution` 으로 만든다. 연산 호출과 취소는 안쪽
    :class:`~mdtpy.operation.AASOperationExecution` 에 맡기고, 연산이 성공하면 출력을 저장한다.
    """
    def __init__(self, service: OperationSubmodelService, execution: AASOperationExecution,
                 kwargs: dict[str, ArgumentType]) -> None:
        self.__service = service
        self.__execution = execution
        self.__kwargs = dict(kwargs)

    @property
    def execution(self) -> AASOperationExecution:
        """안쪽 AAS 연산 실행 객체."""
        return self.__execution

    def run(self, *, timeout: Optional[float] = None) -> dict[str, ElementValue]:
        """연산을 비동기 호출하고, 성공하면 출력을 저장한 뒤 결과를 돌려준다.

        예외는 :meth:`AASOperationExecution.run` 과 같고, 출력 저장 실패는
        :class:`~mdtpy.exceptions.OutputWriteError` 로 알린다. 취소되거나 실패하면 출력을 저장하지 않는다.
        """
        result = self.__execution.run(timeout=timeout)
        self.__service._write_outputs(result, self.__kwargs)
        return result

    def cancel(self) -> bool:
        """실행 중인 연산의 취소를 요청한다. :meth:`AASOperationExecution.cancel` 과 같다."""
        return self.__execution.cancel()
