"""``InjectionProcessSimulation`` 워크플로우를 실행하고, 끝나면 InjectionProcess 트윈의 설비 속성 목록을 출력하는 예제.

1. 워크플로우 모델 ``InjectionProcessSimulation`` 으로 새 워크플로우 실행을 시작한다.
2. 실행이 끝날 때까지(``COMPLETED`` 또는 ``FAILED``) 상태를 주기적으로 확인한다. 진행 상황은 표준 오류로 나간다.
3. 성공하면 ``InjectionProcess`` 트윈의 ``EquipmentPropertiesList`` 파라미터 값을 표준 출력에 쓴다.

실패하면 실패한 태스크를 표준 오류에 쓰고 종료 코드 1로 끝난다. 기다리는 도중 Ctrl-C 를 누르면 실행을 중지한다.

사용 예::

    python get_facility.py > equipment-properties.json
"""
from __future__ import annotations

import sys
import time

import mdtpy
from mdtpy import WorkflowStatus

MDT_MANAGER_URL = "http://localhost:12985/instance-manager"
WORKFLOW_MANAGER_URL = "http://localhost:12989/workflow-manager"
WORKFLOW_MODEL_ID = "InjectionProcessSimulation"
INSTANCE_ID = "InjectionProcess"
PARAMETER_ID = "EquipmentPropertiesList"
POLL_INTERVAL = 5.0     # 워크플로우 상태 확인 주기 (초)

FINISHED = (WorkflowStatus.COMPLETED, WorkflowStatus.FAILED)


def log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def run_workflow(wf_manager: mdtpy.MDTWorkflowManager, model_id: str) -> mdtpy.Workflow:
    """워크플로우를 시작하고 끝날 때까지 기다린 뒤 마지막 상태를 돌려준다."""
    wf = wf_manager.start_workflow(model_id)
    log(f"워크플로우 시작: {wf.name}")

    last_states: dict[str, WorkflowStatus] = {}
    try:
        while wf.status not in FINISHED:
            time.sleep(POLL_INTERVAL)
            wf = wf_manager.get_workflow(wf.name)
            # 상태가 바뀐 태스크만 출력한다.
            for task in wf.tasks:
                if last_states.get(task.task_id) != task.status:
                    log(f"  {task.task_id}: {task.status.value}")
                    last_states[task.task_id] = task.status
    except KeyboardInterrupt:
        log(f"중지 요청: {wf.name}")
        wf_manager.stop_workflow(wf.name)
        raise
    return wf


def main() -> int:
    manager = mdtpy.connect(url=MDT_MANAGER_URL)
    wf_manager = mdtpy.connect_workflow_manager(WORKFLOW_MANAGER_URL)

    wf = run_workflow(wf_manager, WORKFLOW_MODEL_ID)
    if wf.status != WorkflowStatus.COMPLETED:
        failed = [task.task_id for task in wf.tasks if task.status == WorkflowStatus.FAILED]
        log(f"워크플로우 실패: {wf.name} (실패한 태스크: {', '.join(failed) or '알 수 없음'})")
        return 1
    log(f"워크플로우 완료: {wf.name}")

    # EquipmentPropertiesList 는 설비 속성 목록 JSON 을 담은 문자열(xs:string) 파라미터다.
    param = manager.instances[INSTANCE_ID].parameters[PARAMETER_ID]
    value = param.read_value().to_raw_object()
    print(value)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
