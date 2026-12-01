"""InjectionProcess 트윈의 ``SetParameters`` 연산을 호출하는 예제.

표준 입력으로 받은 설비 속성 목록 JSON(시뮬레이터의 ``facility`` 메시지 또는 감싸지 않은 설비 속성 목록)을
``ProcessSimulation`` 서브모델의 ``Operations.SetParameters`` 연산에 넘긴다. 연산은 설비 ``Name`` 이 같은 하위
트윈의 ``CycleTime`` 파라미터를 갱신하고, 갱신한 트윈 식별자들을 CSV 문자열(``UpdatedTwins``)로 돌려준다.

사용 예::

    python set_injection_parameters.py < facility.json
    cat facility.json | python set_injection_parameters.py
"""
from __future__ import annotations

import json
import sys

import mdtpy
from mdtpy.operation.aas_operation import AASOperationService

MDT_MANAGER_URL = "http://localhost:12985/instance-manager"
INSTANCE_ID = "InjectionProcess"


def main() -> int:
    # 표준 입력에서 설비 속성 목록을 읽고, JSON 인지 먼저 확인한다.
    text = sys.stdin.read()
    try:
        json.loads(text)
    except json.JSONDecodeError as e:
        print(f"표준 입력이 JSON 이 아닙니다: {e}", file=sys.stderr)
        return 1

    manager = mdtpy.connect(url=MDT_MANAGER_URL)
    instance = manager.instances[INSTANCE_ID]

    # SetParameters 는 ProcessSimulation 서브모델 안의 일반 AAS Operation 이다.
    simulation = instance.submodel_services['ProcessSimulation']
    set_parameters = AASOperationService(simulation, "Operations.SetParameters")

    # facility 인자는 xs:string 이므로 JSON 텍스트를 그대로 넘긴다.
    set_parameters.invoke(facility=text.strip())
    return 0


if __name__ == "__main__":
    sys.exit(main())
