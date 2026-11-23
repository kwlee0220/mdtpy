# mdtpy

mdtpy는 MDT(Manufacturing Digital Twin) 플랫폼을 위한 Python 클라이언트 라이브러리다.
MDT Instance Manager와 개별 FA³ST 인스턴스에 REST API로 접근해 디지털 트윈을
조회·관리하고, 파라미터를 읽고 쓰며, AI·시뮬레이션 연산을 호출한다.
AAS(Asset Administration Shell) 모델은 `basyx-python-sdk`로 처리하고,
시계열 데이터는 pandas DataFrame으로 변환할 수 있다.

## 목차

- [1. 설치](#1-설치)
- [2. 빠른 시작](#2-빠른-시작)
- [3. 핵심 개념](#3-핵심-개념)
- [4. 문서 안내](#4-문서-안내)

## 1. 설치

Python 3.10 이상이 필요하다.

```bash
pip install mdtpy
```

사용하려면 접속할 수 있는 MDT Instance Manager와 등록된 인스턴스가 있어야 한다.
저장소에서 개발하는 방법은 [개발 가이드](doc/development_guide.md)를 참고한다.

## 2. 빠른 시작

다음 예제는 `Welder` 인스턴스에 `Status` 파라미터가 정의되어 있다고 가정한다.
주소와 식별자는 환경에 맞게 바꾼다. 값을 읽고 쓰려면 인스턴스가 실행 중이어야 한다.

```python
import mdtpy

manager = mdtpy.connect("http://localhost:12985/instance-manager")
instance = manager.instances["Welder"]
if not instance.is_running():
    instance.start(timeout=60)

status = instance.parameters["Status"]
value = status.read_value()
print(value.to_raw_object())

# 서버의 파라미터 값이 실제로 바뀌므로 모델이 허용하는 값을 전달한다.
status.update_with_raw_value("Running")
```

연산과 시계열 서브모델이 등록되어 있다면 다음과 같이 사용할 수 있다.

```python
parameters = instance.parameters
operation = instance.operations["TotalQuantityPrediction"]
outputs = operation.invoke(NozzleProduction=parameters["NozzleProduction"])
print({name: value.to_raw_object() for name, value in outputs.items()})

series = instance.timeseries["WelderAmpereLog"].timeseries()
df = series.segments["Tail"].records_as_pandas()
print(df.head())
```

`invoke()`는 결과를 반환하고, 같은 값을 등록된 출력 참조에도 저장한다.
위 시계열 예제의 `Tail`은 레코드를 직접 담고 있는 세그먼트(`InternalSegment`)라고 가정한다.
인자 전달 방식, 출력 저장이 실패했을 때의 처리, 취소 방법은 [프로그래밍 가이드](doc/programming_guide.md)에서 설명한다.

## 3. 핵심 개념

| 타입 | 역할 | 대표 사용법 |
|---|---|---|
| `MDTInstanceManager` | 인스턴스 조회·등록·제거의 진입점 | `manager.instances["Welder"]` |
| `MDTInstance` | 디지털 트윈 하나(트윈 프로세스 및 관련 서비스) | `instance.start(timeout=60)` |
| `MDTParameter` | 이름으로 접근하는 파라미터(`ElementReference`의 구현체) | `instance.parameters["Status"]` |
| `ElementReference` | 파라미터·연산 인자·AAS 요소의 공통 읽기·쓰기 인터페이스 | `mdtpy.reference("param:Welder:Status")` |
| `ElementValue` | AAS 요소 값을 감싸는 타입 계층 | `value.to_raw_object()` |
| `OperationSubmodelService` | MDT 연산 호출과 출력 저장 | `operation.invoke(**arguments)` |
| `TimeSeriesService` | 시계열 메타데이터와 레코드 조회 | `service.timeseries()` |

값을 읽으면 `ElementValue`가 반환된다. 일반 Python 값이 필요하면 `to_raw_object()`로 변환한다.
`update_value()`에는 `ElementValue`를, `update_with_raw_value()`에는 일반 Python 값을 전달한다.
인스턴스의 `RUNNING` 상태는 트윈 프로세스의 상태이며 실제 설비의 가동 상태와는 관계가 없다.

## 4. 문서 안내

| 문서 | 내용 |
|---|---|
| [프로그래밍 가이드](doc/programming_guide.md) | 핵심 API 시그니처, 기능별 예제, 값·참조, 연산·취소, 예외와 통신 정책 |
| [개발 가이드](doc/development_guide.md) | 개발 환경, 테스트, 코드 작성 규칙, 빌드와 배포 |
| [Airflow 통합](src/mdtpy/airflow/README.md) | DAG 구성, 입력·출력 연결, 태스크 취소 |
| [Airflow 연산자](src/mdtpy/airflow/operator/README.md) | 연산자별 설정과 실행 방식 |
| [값 타입](src/mdtpy/value/README.md) | 값 변환과 직렬화의 상세 규칙 |
| [샘플 프로그램](src/samples/) | 실제 서버를 대상으로 하는 응용 예제 |
