
import json
from urllib.parse import quote
from urllib.request import urlopen

# MDT instance 선택.
manager_url = "http://localhost:12985/instance-manager"
instance_id = "Workpiece"
urlopen(f"{manager_url}/instances/{quote(instance_id, safe='')}").close()     # 없는 인스턴스면 HTTPError(404)

# Workpiece의 material_family 파라미터 읽기.
# 참조식 'param:<instance>:<parameter>'로 값을 원시값(ValueOnly JSON)으로 읽는다.
ref = f"param:{instance_id}:material_family"
with urlopen(f"{manager_url}/submodel-element/$raw?ref={quote(ref, safe='')}") as resp:
    material = json.load(resp)
print(material)
