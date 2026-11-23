"""mdtpy `Operator`를 Airflow task로 실행하는 어댑터 `MDTOperatorTask`를 정의한다.

이 모듈은 `airflow.sdk`를 모듈 최상위에서 import하므로 Airflow가 설치된 환경에서만 import할 수 있다.
그래서 `mdtpy.airflow` 패키지의 `__init__`에서 다시 내보내지 않으며, 사용하는 쪽에서
`from mdtpy.airflow.task import MDTOperatorTask`로 직접 import한다.
"""

from __future__ import annotations

from typing import Any

from airflow.sdk import BaseOperator

from .operator import Operator

__all__ = ['MDTOperatorTask']


class MDTOperatorTask(BaseOperator):
    """mdtpy `Operator` 하나를 본문으로 실행하는 Airflow operator이다.

    Airflow가 task를 실행하면 `execute()`가 `Operator.run()`을 호출하고, task가 중단되면
    (UI의 Mark Failed, DAG run 실패 처리, `execution_timeout` 초과 등) Airflow가 호출하는
    `on_kill()`이 `Operator.cancel()`을 호출한다. 취소를 지원하지 않는 Operator는 `cancel()`이
    아무것도 하지 않으므로 task 프로세스만 종료된다.

    ```python
    t_sim = MDTOperatorTask(
        task_id="sim",
        operator=RestfulAsyncRpcOperator(base_url=..., op_endpoint=..., inputs={...}),
    )
    ```

    `task_id`, `trigger_rule` 등 `operator` 외의 키워드 인자는 그대로 `BaseOperator`에 전달된다.
    """

    def __init__(self, *, operator:Operator, **kwargs:Any) -> None:
        super().__init__(**kwargs)
        self.mdt_operator = operator

    def execute(self, context:Any) -> None:
        """mdtpy `Operator.run()`을 실행한다.

        `Operator.run()`은 Airflow 런타임 컨텍스트(`AirflowDagContext`)를 스스로 만들므로 Airflow가
        전달한 `context`는 사용하지 않는다.
        """
        self.mdt_operator.run()

    def on_kill(self) -> None:
        """task가 중단될 때 Airflow가 호출하며, 실행 중인 `Operator`의 취소를 요청한다."""
        self.mdt_operator.cancel()
