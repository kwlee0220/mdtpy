# mdtpy 프로그래밍 가이드: Python으로 MDT 응용 프로그램 개발하기

이 문서는 mdtpy로 MDT 응용 프로그램을 작성하는 개발자와 AI 코딩 도구를 위한 사용 안내다.
핵심 타입의 역할과 주요 메서드, 기능별 예제, 원격 호출 시 주의 사항을 설명한다.
설치는 [README](../README.md), 라이브러리 개발과 배포는 [개발 가이드](development_guide.md)를 참고한다.

예제의 서버 주소, 인스턴스 ID, 파라미터·연산·세그먼트 이름은 환경에 맞게 바꾼다.
각 예제는 앞 절에서 만든 객체(`manager`, `instance`, `parameters`, `operation` 등)를 이어서 사용한다.
메서드 시그니처에서는 `self`를 생략하며, `Optional[T]`는 `T` 또는 `None`을 뜻한다.
`model`은 `basyx.aas.model`을 가리킨다.

이 문서에서 쓰는 용어는 다음과 같다.

| 용어 | 뜻 |
|---|---|
| 설비 | 트윈이 나타내는 실제 기계나 공정 |
| 디스크립터 | 서버에 등록된 인스턴스·파라미터·연산·서브모델의 등록 정보 |
| 출력 참조 | 연산 결과를 저장할 위치를 가리키는 `ElementReference` |

## 목차

- [1. 핵심 개념](#1-핵심-개념)
- [2. 접속과 인스턴스 관리](#2-접속과-인스턴스-관리)
- [3. 파라미터와 파일](#3-파라미터와-파일)
- [4. 참조와 서브모델](#4-참조와-서브모델)
- [5. 연산 호출과 취소](#5-연산-호출과-취소)
- [6. 시계열 데이터](#6-시계열-데이터)
- [7. 예외와 통신 정책](#7-예외와-통신-정책)
- [8. 값 변환과 직렬화](#8-값-변환과-직렬화)
- [9. 외부 서비스 통합](#9-외부-서비스-통합)
- [10. 모듈과 예제 안내](#10-모듈과-예제-안내)

## 1. 핵심 개념

### 1.1 객체 구성

```mermaid
flowchart TD
    C["mdtpy.connect(url)"] --> M["MDTInstanceManager"]
    M -->|instances| I["MDTInstance"]
    I -->|parameters| P["MDTParameter"]
    I -->|operations| O["OperationSubmodelService"]
    I -->|timeseries| T["TimeSeriesService"]
    I -->|submodel_services| S["SubmodelService"]
    P -->|read_value| V["ElementValue"]
    R["ElementReference"] -->|read_value| V
    V -->|to_raw_object| RAW["Python 값"]
```

`MDTInstance`는 디지털 트윈 프로세스를 나타낸다. `RUNNING`은 트윈 프로세스가 실행 중이라는 뜻이며,
실제 설비의 가동 상태와는 관계가 없다. 설비 상태는 보통 `Status` 같은 파라미터로 표현한다.

`MDTParameter`는 `BaseElementReference`를 상속하므로 파라미터와 일반 참조는 같은 읽기·쓰기
인터페이스를 제공한다. 연산의 출력 참조도 `ElementReference`로 표현한다.

### 1.2 값 객체와 Python 값

`read_value()`는 Python 값이 아니라 `ElementValue` 하위 타입의 값 객체를 반환한다.
출력·비교·계산에 쓰려면 먼저 `to_raw_object()`로 Python 값으로 변환한다.

```python
value = instance.parameters["Status"].read_value()   # PropertyValue
print(value.to_raw_object())                         # 'Running'
```

값 클래스별 변환 결과는 [3.1절](#31-값-타입), 그 밖의 변환·직렬화 API는 [8장](#8-값-변환과-직렬화)에서 설명한다.

## 2. 접속과 인스턴스 관리

### 2.1 접속과 조회

`connect()`로 매니저 객체를 만들고, `manager.instances`에서 ID로 인스턴스를 가져온다.

```python
import mdtpy

manager = mdtpy.connect("http://localhost:12985/instance-manager")
instance = manager.instances["Welder"]
```

`manager.instances`는 ID 접근과 순회를 지원한다. 순회 결과는 ID가 아니라 `MDTInstance`다.

```python
instances = manager.instances
print("Welder" in instances)
print(len(instances))
for item in instances.find("parameter.id='CurrentLotNo'"):
    print(item.id, item.status)
```

| 타입·함수 | 시그니처 | 수행 내용 |
|---|---|---|
| `mdtpy.connect` | `connect(url: str) -> MDTInstanceManager` | 매니저 객체를 만들고 전역 매니저로 설정한다. |
| `MDTInstanceManager` | `resolve_reference(ref_string: str) -> BaseElementReference` | 서버에 참조의 접근 URL을 질의하고 참조 객체를 반환한다. |
| `MDTInstanceCollection` | `find(condition: str) -> Generator[MDTInstance, None, None]` | 서버 검색 조건에 맞는 인스턴스를 순회한다. |
| `MDTInstanceCollection` | `add(instance_id: str, port: int, inst_dir: str) -> MDTInstance` | 디렉터리를 ZIP으로 묶어 인스턴스를 등록한다. |
| `MDTInstanceCollection` | `remove(instance_id: str) -> None` | 지정한 인스턴스를 제거한다. |
| `MDTInstanceCollection` | `remove_all() -> None` | 등록된 인스턴스를 모두 제거한다. |

`connect()`는 서버에 요청을 보내지 않는다. 주소가 잘못되었는지는 첫 HTTP 요청 시점에 확인된다.
참조 객체는 접속 전에 만들 수 있지만, 읽기·쓰기 전에는 `connect()`를 호출해야 한다.
참조는 항상 마지막으로 `connect()`한 매니저를 통해 해석되므로, 여러 매니저를 쓰는 응용 프로그램에서는
이 점에 유의한다.

`bool(instances)`는 항상 `True`다. 비어 있는지는 `len(instances) == 0`으로 확인한다.
`in` 검사 중 서버 오류가 나면 `False`를 반환하지 않고 예외를 그대로 던진다.
검색 조건식은 서버가 해석한다.

### 2.2 시작과 중지

```python
instance.reload_descriptor()
if not instance.is_running():
    instance.start(timeout=60)

# 인스턴스를 중지할 때만 실행한다.
# instance.stop(timeout=30)
```

| `MDTInstance` 메서드 | 수행 내용 |
|---|---|
| `is_running() -> bool` | 캐시된 디스크립터의 상태가 `RUNNING`인지 확인한다. |
| `reload_descriptor() -> InstanceDescriptor` | 서버에서 최신 디스크립터를 조회한다. |
| `start(nowait: bool = False, timeout: Optional[float] = None) -> InstanceDescriptor` | 시작을 요청하고, 기본적으로 상태 전환이 끝날 때까지 기다린다. |
| `stop(nowait: bool = False, timeout: Optional[float] = None) -> InstanceDescriptor` | 중지를 요청하고, 기본적으로 상태 전환이 끝날 때까지 기다린다. |
| `read_asset_administration_shell() -> model.AssetAdministrationShell` | 인스턴스의 AAS 객체를 조회한다. |

상태는 `STOPPED`, `STARTING`, `RUNNING`, `STOPPING`, `FAILED`로 구분한다.
이미 실행 중인 인스턴스를 다시 시작하는 등 허용되지 않는 전이를 요청하면 `InvalidResourceStateError`가 발생한다.
`nowait=True`이면 완료를 기다리지 않는다. `timeout`은 상태 전환을 기다리는 시간(초)이며,
초과하면 Python 내장 `TimeoutError`가 발생한다([7.3절](#73-시간-제한-한눈에-보기)).
대기 시간이 지나도 서버의 시작·중지 작업은 계속 진행된다.

### 2.3 주요 속성과 원격 조회

| 속성 | 반환 내용 | 주의 사항 |
|---|---|---|
| `id`, `aas_id`, `status`, `base_endpoint`, `descriptor` | ID, 상태, 주소, 전체 디스크립터 | 캐시된 정보다. 최신 정보는 `reload_descriptor()`로 읽는다. |
| `parameters` | `MDTParameterCollection` | 파라미터 디스크립터를 조회한다. 값 접근에는 실행 중인 인스턴스가 필요하다. |
| `parameter_descriptors` | `dict[str, MDTParameterDescriptor]` | 파라미터 디스크립터를 조회한다. |
| `operation_descriptors` | `dict[str, MDTOperationDescriptor]` | 연산 디스크립터를 조회한다. |
| `submodel_descriptors` | `dict[str, MDTSubmodelDescriptor]` | `RUNNING` 상태에서 조회한다. |
| `submodel_services`, `operations`, `timeseries` | 종류별 `SubmodelServiceCollection` | `RUNNING` 상태에서 접근한다. |

캐시된 정보를 제외한 이 속성들은 접근할 때마다 HTTP 요청을 보낸다. 반복문에서 같은 컬렉션을 쓴다면
지역 변수에 담아 재사용한다([7.5절](#75-원격-호출과-캐시)). `aas_id_short`, `global_asset_id`, `asset_type`,
`asset_kind` 등 부가 정보도 디스크립터 기반 속성으로 제공된다.

### 2.4 등록과 제거

```python
created = manager.instances.add(
    "new-instance", port=19001, inst_dir="/path/to/instance-bundle"
)
print(created.id)

# 등록을 제거할 때만 실행한다.
# manager.instances.remove("new-instance")
```

`inst_dir`은 디렉터리여야 한다. 업로드에 쓰는 임시 ZIP 파일은 자동으로 삭제된다.
하나만 제거할 때는 `del manager.instances[instance_id]`도 쓸 수 있다.

## 3. 파라미터와 파일

### 3.1 값 타입

파라미터와 참조에서 읽은 값은 다음 값 클래스 중 하나다. `to_raw_object()`는 컬렉션과 리스트의
내부 값까지 재귀적으로 변환한다.

| 값 클래스 | AAS 요소 | `to_raw_object()` 결과 |
|---|---|---|
| `PropertyValue` | Property | 문자열, 정수, 실수, 날짜 등 해당 XSD 타입의 Python 값 |
| `ElementCollectionValue` | SubmodelElementCollection | 멤버 이름을 키로 하는 `dict` |
| `ElementListValue` | SubmodelElementList | 멤버 값을 담은 `list` |
| `FileValue` | File | `content_type`, `value`를 가진 메타데이터 `dict` |
| `RangeValue` | Range | `min`, `max`를 가진 `dict` |
| `MLPropertyValue` | MultiLanguageProperty | `[{"ko": "값"}, {"en": "value"}]` 형태의 `list` |

컬렉션 값은 읽기 전용 `Mapping`, 리스트 값은 읽기 전용 `Sequence`다.
값을 바꾸려면 Python 값으로 변환해 고치거나, 바꿀 멤버만 담은 `dict`를 `update_with_raw_value()`에 전달한다.
`FileValue`는 파일 내용이 아니라 메타데이터를 담는다. 실제 파일은 첨부 API([3.4절](#34-파일-업로드와-다운로드))로 다룬다.

### 3.2 공통 읽기·쓰기 인터페이스

`MDTParameter`는 `id`, `name`, `descriptor`, `value_type` 속성과 다음 `ElementReference`
메서드를 제공한다. `MDTParameterCollection`은 파라미터 ID를 키로 하는 읽기 전용 매핑이다.

| 시그니처 | 수행 내용 |
|---|---|
| `read() -> model.SubmodelElement` | 값과 메타데이터를 포함한 AAS 요소를 조회한다. |
| `write(sme: model.SubmodelElement) -> None` | AAS 요소를 원격 대상에 기록한다. |
| `read_value() -> ElementValue` | 요소의 값만 조회한다. |
| `update_value(value: ElementValue) -> None` | 값 객체를 원격 대상에 반영한다. |
| `update_with_raw_value(raw_data: Any) -> None` | Python 값을 원격 대상에 반영한다. |
| `get_attachment(max_bytes: Optional[int] = None) -> Optional[bytes]` | 첨부 파일을 읽는다. 첨부가 없으면 `None`이며 크기 제한을 넘으면 `FileTooLargeError`가 발생한다. |
| `put_attachment(file_path: str, content_type: Optional[str] = None) -> None` | 로컬 파일을 업로드한다. MIME 타입을 생략하면 파일 이름으로 추정한다. |
| `put_attachment_with_bytes(file_name: str, content_type: str, file_bytes: bytes) -> None` | 메모리의 바이트를 파일로 업로드한다. |
| `delete_attachment() -> None` | 첨부 파일을 삭제한다. |

### 3.3 단순 값과 컬렉션

```python
parameters = instance.parameters
status = parameters["Status"]
print(status.read_value().to_raw_object())
status.update_value(mdtpy.mdt_value("Running"))

production = parameters["NozzleProduction"]
value = production.read_value()
quantity = value["QuantityProduced"].to_raw_object()
production.update_with_raw_value({"QuantityProduced": quantity + 10})
```

컬렉션은 바꿀 멤버만 `dict`로 전달해 부분 갱신할 수 있다. 다만 위의 조회와 갱신은 별도의
원격 호출이므로, 그 사이에 다른 클라이언트가 값을 바꾸면 그 변경을 덮어쓸 수 있다.

### 3.4 파일 업로드와 다운로드

```python
from pathlib import Path

image = parameters["UpperImage"]
image.put_attachment("/path/to/image.jpg", content_type="image/jpeg")
content = image.get_attachment(max_bytes=5_000_000)
if content is not None:
    Path("downloaded.jpg").write_bytes(content)

# 첨부 파일이 더 이상 필요하지 않을 때 실행한다.
# image.delete_attachment()
```

첨부 API는 `File` 타입 요소에 사용한다. `update_value()`로 `File` 요소의 메타데이터(경로, MIME 타입)를
바꿔도 파일 내용은 업로드되지 않는다. 파일 내용은 `put_attachment()`로 업로드한다.

## 4. 참조와 서브모델

### 4.1 참조 문자열

`mdtpy.reference()`로 참조 문자열에서 참조 객체를 만든다.

```python
status_ref = mdtpy.reference("param:Welder:Status")
print(status_ref.read_value().to_raw_object())

recent = mdtpy.reference(
    "timeseries:Welder:NozzleProductionLog#last=50s|Time,QuantityProduced"
).read()
```

| 형식 | 의미 |
|---|---|
| `<instance>:<submodel>:<elementPath>` | 서브모델의 AAS 요소. 점 경로와 `[인덱스]`를 사용한다. |
| `param:<instance>:<parameter>` | 파라미터 |
| `oparg:<instance>:<operation>:in\|out:<argument>` | 입력 또는 출력 인자 |
| `timeseries:<instance>:<submodel>#last=<N>` | 최근 N개 레코드 |
| `timeseries:<instance>:<submodel>#last=<기간>\|<열1>,<열2>` | 최근 기간과 조회할 열 지정 |

`reference(ref_string: str) -> ElementReference`는 `BaseElementReference` 객체를 만든다.
만들 때는 HTTP 요청을 보내지 않으며, 대상이 있는지도 확인하지 않는다. 실제로 접근할 때 전역 매니저를
통해 서버가 참조를 해석하고, 대상 확인과 통신 오류도 이때 발생한다.
`ref_string` 속성은 서버 접근 없이 원래 문자열을 반환한다. 반면 `model_type`, `value_type`,
`semantic_id`는 서버에 질의할 수 있다.

### 4.2 서브모델 API

`instance.submodel_services`에서 서브모델의 `idShort`로 서비스를 가져온다.

```python
service = instance.submodel_services["Data"]
path = "DataInfo.Equipment.EquipmentParameterValues[0].ParameterValue"
reference = service.element_reference(path)
print(reference.read_value().to_raw_object())

submodel = service.read()
elements = service.submodel_elements
for element_path in elements:
    print(element_path)
elements.refresh()
```

| 타입 | 시그니처 | 수행 내용 |
|---|---|---|
| `SubmodelService` | `read() -> model.Submodel` | 서브모델 전체를 조회한다. |
| `SubmodelService` | `write(submodel: model.Submodel) -> None` | 서브모델을 기록한다. |
| `SubmodelService` | `element_reference(path: str) -> ElementReference` | 요소 경로의 참조를 만든다. |
| `SubmodelServiceCollection` | `get_by_id(id: str) -> T` | 전역 서브모델 ID로 서비스를 찾는다. |
| `SubmodelServiceCollection` | `find_by_semantic_id(semantic_id: str) -> list[T]` | semantic ID가 일치하는 서비스를 찾는다. |
| `SubmodelElementCollection` | `get_value(path: str) -> Any` | 경로의 값을 조회한다. 반환값은 `ElementValue`다. |
| `SubmodelElementCollection` | `update_value(path: str, value: Any) -> None` | 경로의 값을 바꾼다. `value`에는 `ElementValue`를 전달한다. |
| `SubmodelElementCollection` | `refresh() -> None` | 요소 경로 목록 캐시를 비운다. |

`submodel_elements`가 반환하는 `mdtpy.submodel.SubmodelElementCollection`은 AAS의
SubmodelElementCollection 타입과 이름만 같은 별개의 클래스다.

경로 목록의 순회·길이·포함 여부 검사는 같은 캐시를 사용한다. 개별 요소의 `[]` 조회와 값 조회는
별도의 원격 요청이다. `elements[path] = …`와 `del elements[path]`는 경로 캐시를 비운다.
다른 곳에서 서브모델 구조를 바꾼 경우에는 `refresh()`를 호출한다.
원격 요청 횟수를 줄이는 방법은 [7.5절](#75-원격-호출과-캐시)을 참고한다.

### 4.3 서비스 분류

| 서브모델 분류 | 생성되는 서비스 |
|---|---|
| Data, InformationModel | `SubmodelService` |
| Simulation, AI | `OperationSubmodelService` |
| TimeSeries | `TimeSeriesService` |

분류는 디스크립터의 `semantic_id`로 정해진다. 지원하지 않는 분류는 서비스 컬렉션에 포함되지 않는다.
`is_data()`, `is_information_model()`, `is_simulation()`, `is_ai()`, `is_time_series()`로
서비스의 분류를 확인할 수 있다.

## 5. 연산 호출과 취소

### 5.1 기본 호출

일반적인 MDT 연산은 `instance.operations[...]`로 얻는 `OperationSubmodelService`의 `invoke()`로 호출한다.

```python
operation = instance.operations["TotalQuantityPrediction"]
outputs = operation.invoke(NozzleProduction=instance.parameters["NozzleProduction"])
for name, value in outputs.items():
    print(name, value.to_raw_object())
```

| 타입 | 시그니처 | 수행 내용 |
|---|---|---|
| `OperationSubmodelService` | `invoke(**kwargs: ArgumentType) -> dict[str, ElementValue]` | MDT 연산을 호출하고 출력·입출력 값을 저장한 뒤 반환한다. |
| `OperationSubmodelService` | `new_execution(**kwargs: ArgumentType) -> OperationSubmodelExecution` | 취소 가능한 실행 객체를 만든다. 원격 연산은 아직 실행하지 않는다. |
| `OperationSubmodelExecution` | `run(*, timeout: Optional[float] = None) -> dict[str, ElementValue]` | 비동기 API로 연산을 시작하고 완료를 기다린 뒤 출력을 저장한다. |
| `OperationSubmodelExecution` | `cancel() -> bool` | 실행 취소를 요청한다. 취소가 접수되었거나, 실행 ID를 받기 전에 취소 요청이 예약되었으면 `True`를 반환한다. |
| `AASOperationService` | `AASOperationService(submodel_svc: SubmodelService, operation_path: str)` | 서브모델 안의 AAS `Operation` 경로를 대상으로 서비스를 만든다. |
| `AASOperationService` | `invoke(**kwargs: ArgumentType) -> dict[str, ElementValue]` | AAS 연산을 직접 호출한다. 기본 입력 참조 보충과 출력 자동 저장은 하지 않는다. |
| `AASOperationService` | `new_execution(**kwargs: ArgumentType) -> AASOperationExecution` | AAS 연산의 취소 가능한 실행 객체를 만든다. |
| `AASOperationExecution` | `run(*, timeout: Optional[float] = None) -> dict[str, ElementValue]` | 연산을 비동기로 시작하고 결과를 기다린다. 한 객체에서 한 번만 호출한다. |
| `AASOperationExecution` | `cancel() -> bool` | 원격 취소를 요청하거나, 실행 ID를 받을 때까지 취소 요청을 보관한다. |

`ArgumentType`은 참조, `ElementValue`, AAS 요소, Python 값 등을 받는 인자 타입이다.
`AASOperationService`는 출력 저장을 직접 제어하거나 임의 경로의 AAS 연산을 호출할 때 사용한다.

### 5.2 입력과 출력 처리

| 인자 형태 | 입력으로 사용할 때 | 출력 참조로 사용할 때 |
|---|---|---|
| `ElementReference` 또는 `MDTParameter` | 대상의 현재 값을 읽어 전달한다. | 결과를 해당 참조에 저장한다. |
| `ElementValue` | 값 객체를 연산 인자에 적용한다. | 출력 전용 인자에는 사용할 수 없다. |
| Python 값 | 연산 인자의 타입에 맞게 적용한다. | 출력 전용 인자에는 사용할 수 없다. |
| `model.SubmodelElement` | 인자의 이름을 유지하면서 요소를 대체한다. | 출력 전용 인자에는 사용할 수 없다. |

고수준 `invoke()`의 처리 순서는 다음과 같다.

```mermaid
flowchart LR
    A["인자 검사·기본 입력 참조 보충"] --> B["원격 연산 호출"]
    B --> C["출력·입출력 값 수신"]
    C --> D["지정된 참조 또는 기본 출력 참조에 저장"]
    D --> E["결과 반환"]
```

입력을 생략하면 디스크립터에 등록된 기본 입력 참조를 사용한다. 출력 참조를 지정하지 않으면 기본
출력 참조에 저장한다. 입출력 인자에 참조가 아닌 값을 전달하면 입력으로 사용하고 결과는 기본 출력
참조에 기록한다. 반환값을 쓰지 않더라도 출력 저장은 수행된다.

연산은 성공했지만 일부 출력 저장에 실패하면, 나머지 출력은 끝까지 저장을 시도하고 그 뒤에
`OutputWriteError`를 던진다. 이 예외는 결과 전체를 `outputs`, 저장 실패 원인을 `failures`에 담는다.
출력 저장은 여러 요청으로 이루어지므로 전체가 하나의 트랜잭션으로 처리되지는 않는다.

### 5.3 인자 정의 확인과 참조 생성

인자 목록은 서비스의 `input_arg_descs`와 `output_arg_desc_dict`로 확인한다. 각 인자 디스크립터의
`reference`는 해당 인자의 기본 참조 문자열이다.

```python
for argument in operation.input_arg_descs:
    print(argument.id, argument.value_type, argument.reference)

for name, argument in operation.output_arg_desc_dict.items():
    output_ref = mdtpy.reference(argument.reference)
    print(name, output_ref.read_value().to_raw_object())
```

`operation.operation_descriptor`는 전체 `MDTOperationDescriptor`를 반환한다.
`input_arguments`·`output_arguments`는 이 디스크립터의 속성이며, 서비스에는 같은 이름의 속성이 없다.

### 5.4 시간 제한과 취소 가능한 실행

`invoke()`는 동기 호출이다. 취소하거나 완료 대기 시간을 지정하려면 실행 객체를 만든 뒤
`run(timeout=...)`을 사용한다. `run()`은 비동기 서버 API를 사용하지만 호출한 Python 스레드는
완료까지 기다린다. 다른 작업을 병행하려면 별도 스레드에서 실행한다.

```python
from concurrent.futures import ThreadPoolExecutor
from mdtpy import CancellationError

execution = operation.new_execution(
    NozzleProduction=instance.parameters["NozzleProduction"]
)
with ThreadPoolExecutor(max_workers=1) as pool:
    future = pool.submit(execution.run, timeout=60)
    # 다른 스레드(예: 중지 버튼 처리기)에서 execution.cancel()을 호출하면 취소된다.
    try:
        outputs = future.result()
    except CancellationError:
        print("연산 취소가 처리되었습니다.")
```

원격 실행을 취소하려면 인스턴스가 연산 취소 엔드포인트를 제공해야 한다.
`cancel()`의 `True`는 취소 요청이 접수됐다는 뜻일 뿐, 원격 작업이 끝났다는 확인은 아니다.
취소 엔드포인트가 없으면 실행 중인 연산에 대한 `cancel()`이 `False`를 반환할 수 있다.
완료 대기 시간이 지나면 취소를 시도한 뒤 `mdtpy.TimeoutError`가 발생하지만, 원격 작업의 종료까지
보장하지는 않는다. 진행 중인 HTTP 요청이 끝나야 반환되므로 실제 반환 시점은 `timeout`보다 늦어질 수 있다.

실행 ID는 `execution.execution.handle`로 확인한다. 앞의 `execution`은 `OperationSubmodelExecution`이고,
그 `execution` 속성은 실제 원격 호출을 맡는 내부 `AASOperationExecution`이다. 서버 응답을 받기 전에는
`handle`이 `None`이다. 더 낮은 수준에서는 `SubmodelService.invoke_operation_async()`,
`get_operation_async_status()`, `get_operation_async_result()`로 시작·상태 조회·결과 조회를
직접 수행할 수 있다.

### 5.5 검사와 시뮬레이션 연결

다음 예제는 `inspector`에 해당 파라미터와 세 연산이 정의되어 있다고 가정한다.

```python
inspector = manager.instances["inspector"]
if not inspector.is_running():
    inspector.start(timeout=60)

parameters = inspector.parameters
operations = inspector.operations
inspection = operations["ThicknessInspection"]
update = operations["UpdateDefectList"]
simulate = operations["ProcessSimulation"]

image = parameters["UpperImage"]
defect_list = parameters["DefectList"]
cycle_time = parameters["CycleTime"]
defect = mdtpy.reference(inspection.output_arg_desc_dict["Defect"].reference)

image.put_attachment("/path/to/image.jpg", "image/jpeg")
inspection.invoke(UpperImage=image)
update.invoke(DefectList=defect_list, Defect=defect, UpdatedDefectList=defect_list)
simulate.invoke(DefectList=defect_list, AverageCycleTime=cycle_time)
```

첫 연산의 출력은 기본 출력 참조에 저장되고, 다음 연산은 그 참조에서 값을 읽는다.
`UpdatedDefectList`에는 출력 참조를 지정했으므로 결과가 `defect_list`에 반영된다.
중간 단계가 실패해도 앞선 단계의 변경은 되돌려지지 않는다.

## 6. 시계열 데이터

### 6.1 DataFrame으로 조회

```python
series = instance.timeseries["WelderAmpereLog"].timeseries()
print(series.metadata.name)
print(list(series.segments.keys()))

segment = series.segments["Tail"]
print(segment.record_count, segment.start_time, segment.end_time)
df = segment.records_as_pandas()
print(df.head())
```

이 예제는 `Tail`이 `InternalSegment`인 경우다. 세그먼트 이름과 유형은 트윈 모델에서 확인한다.

| 타입 | 시그니처·속성 | 수행 내용 |
|---|---|---|
| `TimeSeriesService` | `timeseries() -> TimeSeries` | 메타데이터와 세그먼트 접근 객체를 만든다. |
| `TimeSeriesService` | `read_records_since(since: str \| datetime, count: int) -> tuple[ElementCollectionValue, ElementCollectionValue]` | 기준 시각 이후의 레코드를 조회한다. |
| `TimeSeriesService` | `read_records_by_period(start: str, end: str) -> tuple[ElementCollectionValue, ElementCollectionValue]` | 지정한 기간을 조회한다. |
| `TimeSeriesService` | `read_records_by_range(ts_range: str) -> tuple[ElementCollectionValue, ElementCollectionValue]` | 서버의 범위 표현식으로 조회한다. |
| `TimeSeries` | `metadata`, `segments` | 메타데이터와 세그먼트 목록에 접근한다. |
| `InternalSegment` | `records_as_pandas() -> pd.DataFrame` | 레코드를 DataFrame으로 변환한다. |
| `Segment` | `record_count`, `start_time`, `end_time` | 레코드 수와 시간 범위를 반환한다. |

기간·범위 조회는 `(레코드 컬렉션, 레코드 메타데이터)` 순서의 튜플을 반환한다.
`LinkedSegment`는 레코드를 외부 링크로, `ExternalSegment`는 File·Blob으로 가리킨다.
이 두 세그먼트는 `records_as_pandas()`를 지원하지 않으며, 호출하면 `NotImplementedError`가 발생한다.

### 6.2 연산 입력으로 전달

시계열 범위를 연산 입력으로 전달할 때는 참조의 `read()`로 AAS 요소를 얻어 전달할 수 있다.

```python
recent_records = mdtpy.reference(
    "timeseries:Welder:NozzleProductionLog#last=7"
).read()
# 대상 연산에 TimeSeriesData 입력이 정의되어 있다고 가정한다.
result = instance.operations["CountRecords"].invoke(TimeSeriesData=recent_records)
```

## 7. 예외와 통신 정책

### 7.1 실패 단계 구분

| 예외 | 의미 | 처리 시 고려 사항 |
|---|---|---|
| `ResourceNotFoundError` | 대상 리소스가 없다. | ID와 참조를 확인한다. |
| `InvalidResourceStateError` | 현재 상태에서 허용되지 않는 요청이다. | 디스크립터를 갱신하고 상태를 확인한다. |
| `InvalidArgumentError` | 연산 인자를 적용하지 못했다. | 연산은 호출되지 않았다. 인자를 수정한다. `ValueError`도 상속한다. |
| `OperationError` | 서버 연산이 실패했다. | 서버 결과와 오류 내용을 확인한다. |
| `OutputWriteError` | 연산은 성공했으나 출력 저장에 실패했다. | `outputs`·`failures`를 확인하고 실패한 출력만 다시 저장한다. 연산 자체를 재실행하지 않는다. |
| `ResultUnknownError` | 요청 이후 결과를 확인하지 못했다. | 서버 상태를 확인한 뒤 재시도 여부를 판단한다. |
| `mdtpy.TimeoutError` | 원격 응답 또는 연산 완료 대기 시간이 초과됐다. | `ResultUnknownError`의 하위 타입이다. 원격 작업이 계속 실행될 수 있다. |
| `ConnectionLostError` | 응답 대기 중 연결이 끊겼다. | `ResultUnknownError`이면서 `MDTInstanceConnectionError`다. |
| `MDTInstanceConnectionError` | 연결 실패 계열이다. | `except` 절에서 `ResultUnknownError`보다 뒤에 둔다(아래 설명 참고). |
| `CancellationError` | 실행이 취소됐다. | 취소 경로와 원격 상태를 확인한다. |
| `FileTooLargeError` | 다운로드 크기 제한을 초과했다. | 파일 크기와 제한값을 확인한다. |
| `RemoteError` | 그 밖의 서버 오류다. | 응답에서 생성된 경우 `status_code`를 확인한다. |

위 예외는 `MDTException` 계층에 속한다. 인스턴스 시작·중지의 상태 전환 대기에서 사용하는
Python 내장 `TimeoutError`는 `mdtpy.TimeoutError`와 다르다.

`ConnectionLostError`는 `ResultUnknownError`와 `MDTInstanceConnectionError` 두 계열에 모두 속한다.
`except` 절에 `ResultUnknownError`를 먼저 두어야 "요청은 갔지만 결과를 모르는 경우"와
"처음부터 연결하지 못한 경우"를 구분할 수 있다.

### 7.2 연산 오류 처리 예제

```python
from mdtpy import (
    InvalidArgumentError, MDTException, MDTInstanceConnectionError,
    OperationError, OutputWriteError, ResultUnknownError
)

try:
    outputs = operation.invoke(NozzleProduction=instance.parameters["NozzleProduction"])
except InvalidArgumentError as error:
    print("입력 확인:", error)
except OutputWriteError as error:
    print("연산 결과:", error.outputs)
    print("출력 저장 실패:", error.failures)
except ResultUnknownError as error:
    print("서버 상태를 확인한 후 재시도 여부를 결정합니다:", error)
except MDTInstanceConnectionError as error:
    print("서버 연결 실패:", error)
except OperationError as error:
    print("연산 실행 실패:", error)
except MDTException as error:
    print("MDT 요청 실패:", error)
```

### 7.3 시간 제한 한눈에 보기

| 대상 | 기본값 | 초과 시 | 설명 |
|---|---|---|---|
| Instance Manager HTTP 요청 | 30초 | `mdtpy.TimeoutError` | 인스턴스 조회·등록·시작·중지와 참조 기반 값 요청에 적용된다. 연결 단계의 시간 초과는 `MDTInstanceConnectionError`다. |
| 개별 FA³ST 인스턴스 HTTP 요청 | 30초 | `mdtpy.TimeoutError` | 파라미터·서브모델 읽기·쓰기에 적용된다. |
| 동기 연산 `invoke()` | 서버 측 실행 제한 7일 | `mdtpy.TimeoutError` | HTTP 응답은 이보다 조금 더 기다린다. 짧은 대기가 필요하면 실행 객체를 사용한다. |
| 실행 객체 `run(timeout=...)` | `None`(제한 없음) | 취소 시도 후 `mdtpy.TimeoutError` | 비동기 연산의 완료를 기다리는 시간이다. HTTP 요청별 제한과 별개다([5.4절](#54-시간-제한과-취소-가능한-실행)). |
| `start(timeout=...)`, `stop(timeout=...)` | `None`(제한 없음) | Python 내장 `TimeoutError` | 인스턴스 상태 전환을 기다리는 시간이다([2.2절](#22-시작과-중지)). |

어느 경우든 시간 제한은 클라이언트의 대기만 끝낸다. 서버의 작업은 계속될 수 있다.

### 7.4 TLS

개별 인스턴스와의 통신은 자체 서명 인증서 환경을 위해 기본적으로 인증서를 검증하지 않는다
(`VERIFY_TLS = False`). 인증서 신뢰가 구성된 환경에서는 검증을 켤 수 있다.

```python
import mdtpy.fa3st

mdtpy.fa3st.VERIFY_TLS = True
```

### 7.5 원격 호출과 캐시

`instance.parameters` 등의 컬렉션 조회와 각 값의 읽기는 서로 다른 원격 요청이다.
여러 값을 읽을 때는 컬렉션 객체를 재사용한다. 여러 값이 한 컬렉션에 들어 있으면 상위 컬렉션을
한 번 읽어 멤버를 꺼낸다. 디스크립터 캐시는 `reload_descriptor()`, 서브모델 요소 경로 캐시는
`refresh()`로 갱신한다.

## 8. 값 변환과 직렬화

### 8.1 값 변환 API

```python
value = mdtpy.mdt_value("Running")                         # PropertyValue
nested = mdtpy.to_element_value({"QuantityProduced": 10})  # ElementCollectionValue
print(nested.to_json_node())
```

| 타입·함수 | 시그니처 | 수행 내용 |
|---|---|---|
| `ElementValue` | `to_raw_object() -> Optional[RawElementValueType]` | 값 객체를 Python 값으로 변환한다. |
| `ElementValue` | `to_json_node() -> dict[str, Any]` | `@type`을 포함한 MDT 값 JSON 객체를 만든다. |
| `ElementValue` | `to_json_string() -> str` | MDT 값 JSON 문자열을 만든다. |
| `ElementValue` | `apply_to(element: model.SubmodelElement) -> None` | 메모리의 AAS 요소에 값을 적용한다. 원격 저장은 하지 않는다. |
| `mdtpy.mdt_value` | `mdt_value(value: PropertyJsonValue) -> PropertyValue` | 스칼라 값을 `PropertyValue`로 변환한다. `str`, `bool`, `int`, `float`, `timedelta`를 받는다. |
| `mdtpy.to_element_value` | `to_element_value(value: Any) -> ElementValue` | `dict`·`list`를 포함한 중첩 값을 재귀적으로 변환한다. |
| `mdtpy.get_value` | `get_value(sme: model.SubmodelElement) -> ElementValue` | BaSyx 요소에서 값 객체를 추출한다. |

`RawElementValueType`, `PropertyJsonValue`는 라이브러리의 타입 별칭이다. `PropertyJsonValue`의
타입 힌트에는 `timedelta`가 빠져 있지만 `mdt_value()`는 `timedelta`도 받는다.
전체 변환 규칙은 [값 타입 문서](../src/mdtpy/value/README.md)를 참고한다.

### 8.2 값과 AAS 모델의 직렬화

```python
value = instance.parameters["Status"].read_value()
encoded = value.to_json_string()
restored = mdtpy.parse_json_string(encoded)
print(mdtpy.json_dumps(restored.to_raw_object()))

from mdtpy.basyx import serde

submodel = instance.submodel_services["Data"].read()
model_json = serde.to_json(submodel)
model_copy = serde.from_json(model_json)
```

| 대상 | 직렬화 | 역직렬화 |
|---|---|---|
| MDT 값 객체 | `value.to_json_string() -> str` | `mdtpy.parse_json_string(json_str: str) -> ElementValue` |
| Python 값 | `mdtpy.json_dumps(value.to_raw_object())` | `json.loads()` 등 |
| BaSyx AAS 모델 | `mdtpy.basyx.serde.to_json(obj)` | `mdtpy.basyx.serde.from_json(text)` |
| 디스크립터 | `descriptor.to_dict()` | 해당 디스크립터 클래스의 `from_dict()` |

`json_dumps()`는 날짜와 XSD 값의 직렬화를 지원하지만 `ElementValue` 자체는 처리하지 않으므로
먼저 `to_raw_object()`를 호출한다. 모델 객체용 JSON과 MDT 값 객체용 JSON은 형식이 달라 서로 바꿔 쓸 수 없다.
`to_raw_json_node()`·`from_raw_json_node()`는 `@type` 없는 값 JSON을 위한 별도 변환 API다.
상세 형식은 [값 타입 문서](../src/mdtpy/value/README.md)를 참고한다.

### 8.3 날짜와 요소 값 변환

```python
from datetime import datetime, timedelta, timezone
from mdtpy import to_str, to_int
from mdtpy.utils import (
    datetime_to_iso8601, iso8601_to_datetime,
    timedelta_to_iso8601, iso8601_to_timedelta
)

text = datetime_to_iso8601(datetime.now(timezone.utc))
instant = iso8601_to_datetime(text)
period = timedelta_to_iso8601(timedelta(minutes=5))
duration = iso8601_to_timedelta(period)

sme = instance.parameters["Status"].read()
status_text = to_str(sme)
```

`to_str`, `to_int`, `to_datetime`, `to_duration`은 BaSyx 요소에서 해당 타입의 값을 추출하는
편의 함수다. 값 객체 전체가 필요하면 `get_value(sme)`를 사용한다.

## 9. 외부 서비스 통합

### 9.1 Airflow

Airflow 연산자는 입력 명세와 출력 참조를 미리 정의해 두고, 실행할 때 컨텍스트를 통해 실제 값을 얻는다.
`LocalDagContext`를 사용하면 Airflow 없이 실행할 수 있다.

```python
from mdtpy.airflow import LocalDagContext, OperationSubmodelOperator, reference

operator = OperationSubmodelOperator(
    instance="inspector",
    submodel="ThicknessInspection",
    inputs={"UpperImage": reference("param:inspector:UpperImage")}
)
operator.run(LocalDagContext("inspect_image", "http://localhost:12985/instance-manager"))
```

Airflow용 `reference()`는 입력 명세를 만드는 함수로, 일반 `mdtpy.reference()`와 다르다.
후속 태스크의 입력에는 `task_output(task_id, arg_id)`, 출력 참조에는 `sink(ref_string)`을 사용한다.
실제 DAG에서는 연산자를 `MDTOperatorTask`로 감싼다. Airflow는 mdtpy와 별도로 설치한다.
DAG 구성, 결과 전달, 태스크 취소는 [Airflow 통합 문서](../src/mdtpy/airflow/README.md)와
[연산자 문서](../src/mdtpy/airflow/operator/README.md)에서 설명한다.

### 9.2 Workflow Manager

Workflow Manager는 Instance Manager와 별도의 서버다. `connect_workflow_manager()`는 참조 해석에
쓰는 전역 Instance Manager를 바꾸지 않는다.

```python
workflow_manager = mdtpy.connect_workflow_manager("http://localhost:12989/workflow-manager")
print(workflow_manager.models())
workflow = workflow_manager.start_workflow("Inspection", run_id="inspection-001")
print(workflow_manager.get_workflow(workflow.name).status)
```

| 타입·함수 | 시그니처 | 수행 내용 |
|---|---|---|
| `mdtpy.connect_workflow_manager` | `connect_workflow_manager(url: str) -> MDTWorkflowManager` | Workflow Manager 클라이언트를 만든다. |
| `MDTWorkflowManager` | `models() -> list[dict[str, Any]]` | 워크플로우 모델 목록을 조회한다. |
| `MDTWorkflowManager` | `get_model(model_id: str) -> dict[str, Any]` | 모델 정의를 조회한다. |
| `MDTWorkflowManager` | `workflows(model_id: Optional[str] = None) -> list[Workflow]` | 실행 목록을 조회한다. |
| `MDTWorkflowManager` | `start_workflow(model_id: str, run_id: Optional[str] = None) -> Workflow` | 실행을 시작하며 완료를 기다리지 않는다. |
| `MDTWorkflowManager` | `get_workflow(workflow_id: str) -> Workflow` | 실행 상태와 태스크 정보를 조회한다. |
| `MDTWorkflowManager` | `get_task_log(workflow_id: str, task_id: str) -> str` | 태스크 로그를 조회한다. |
| `MDTWorkflowManager` | `stop_workflow(workflow_id: str) -> None` | 실행 중인 워크플로우의 중지를 요청한다. |

같은 `run_id`로 다시 요청하면 새로 시작하지 않고 기존 실행 정보를 반환한다. 그래서 시작 요청의 응답을
받지 못했다면 같은 `run_id`로 다시 요청해 확인한다. 독립적인 새 실행에는 새 ID를 사용한다.

### 9.3 RESTful RPC

`mdtpy.rpc.restful`은 MDT 연산 서브모델을 거치지 않고 원격 연산 서버를 호출할 때 사용한다.
동기 호출은 `RESTfulRpcClient`, 상태 조회 기반 비동기 호출은 `RESTfulAsyncRpcClient`가 담당한다.
구체적인 인자와 호출 예제는 [비동기 RPC 샘플](../src/samples/sample_restful_async_rpc.py)을 참고한다.

## 10. 모듈과 예제 안내

| 모듈 | 주요 역할 |
|---|---|
| `mdtpy.instance` | 매니저 접속, 인스턴스 관리, 참조 기반 값 요청 |
| `mdtpy.parameter`, `mdtpy.ref` | 파라미터와 공통 요소 참조 |
| `mdtpy.value` | 값 타입과 변환 |
| `mdtpy.submodel` | 서브모델 및 AAS 요소 접근 |
| `mdtpy.operation` | MDT·AAS 연산 호출, 실행 객체와 취소 |
| `mdtpy.timeseries` | 시계열 조회와 DataFrame 변환 |
| `mdtpy.descriptor` | 인스턴스·파라미터·연산 디스크립터 |
| `mdtpy.exceptions` | 원격 호출과 연산 오류 계층 |
| `mdtpy.workflow` | Workflow Manager 접속과 실행 관리 |
| `mdtpy.airflow` | DAG 연산자와 실행 컨텍스트 |
| `mdtpy.rpc.restful` | 원격 연산 서버의 RESTful RPC |
| `mdtpy.basyx.serde` | BaSyx 모델의 JSON 변환 |

실제 서버 응용 예제는 [샘플 디렉터리](../src/samples/)에 있다. 샘플과 이 가이드의 시그니처가
다르면 이 가이드와 소스를 기준으로 한다.
