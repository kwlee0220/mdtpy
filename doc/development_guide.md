# mdtpy 개발 가이드

이 문서는 mdtpy 자체를 수정하고 테스트하거나 배포하는 개발자를 위한 안내다.
라이브러리를 이용한 응용 프로그램 작성 방법은 [프로그래밍 가이드](programming_guide.md),
설치와 기본 사용법은 [README](../README.md)를 참고한다.

## 목차

- [1. 개발 환경](#1-개발-환경)
- [2. 테스트](#2-테스트)
- [3. 코드와 문서 작성 규칙](#3-코드와-문서-작성-규칙)
- [4. 패키지 빌드](#4-패키지-빌드)
- [5. 패키지 배포](#5-패키지-배포)

## 1. 개발 환경

Python 3.10 이상과 `uv`를 사용한다. 다음 명령은 저장소 루트에서 실행한다.

```bash
make install-dev
```

`make install-dev`는 `uv sync --group dev`를 실행해 pytest를 포함한 개발 의존성을 설치한다.
소스는 `src/mdtpy/`, 단위 테스트는 `tests/`, 실서버 예제는 `src/samples/`에 있다.

## 2. 테스트

### 2.1 단위 테스트

```bash
make test
# 특정 파일만 실행
uv run --env-file .env pytest tests/test_instance.py
```

단위 테스트는 mock을 사용하므로 MDT 서버 없이 실행할 수 있다.

ROS2 환경을 source한 셸에서는 시스템에 설치된 `launch_pytest` 플러그인이 자동으로 로드되어 테스트가
실패할 수 있다. 이를 막으려고 `.env`에 `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1`을 두어 플러그인 자동 로드를 끈다.
`make test`는 이 파일을 읽으며, pytest를 직접 실행할 때도 위 예처럼 `--env-file .env`를 붙인다.

### 2.2 커버리지

Makefile의 `test-cov` 타깃은 그대로 실행할 수 없다. `pytest-cov`가 개발 의존성에 없고,
플러그인 자동 로드도 꺼져 있기 때문이다. 커버리지는 다음 명령으로 측정한다.

```bash
uv run --with pytest-cov --env-file .env pytest -p pytest_cov \
  --cov=mdtpy --cov-report=term-missing
```

`--with pytest-cov`는 이번 실행에만 플러그인을 설치하고, `-p pytest_cov`는 꺼진 자동 로드 대신
플러그인을 명시적으로 불러온다.

### 2.3 실제 서버 예제

`src/samples/sample_*.py`는 pytest 단위 테스트에 포함되지 않는다.
실행 전에 서버 주소, 인스턴스·파라미터 식별자, 파일 경로를 확인한다.
일부 예제는 서버의 값을 바꾸거나 연산을 실행한다.

## 3. 코드와 문서 작성 규칙

### 3.1 코드 작성 규칙

| 항목 | 규칙 |
|---|---|
| 주석·docstring | 한국어 평서문으로 작성한다. |
| 로그·예외 메시지 | 영어로 작성한다. |
| import 순서 | `__future__` → `typing` → 그 밖의 표준 라이브러리 → 외부 패키지 → 로컬 모듈 |
| 타입 힌트 | `list`, `dict` 등 내장 제네릭을 우선 사용하고 선택적 타입은 `Optional[T]`로 표현한다. |
| 서식 | 들여쓰기 4칸, 새 코드는 한 줄 100자 이내, 불필요한 후행 쉼표는 쓰지 않는다. |

### 3.2 문서 유지보수

- README에는 설치, 빠른 시작, 핵심 개념 요약과 문서 링크를 둔다.
- 공개 API가 바뀌면 프로그래밍 가이드의 시그니처와 예제를 함께 고친다.
- Airflow의 상세 설정은 전용 문서에서 관리하고, 다른 문서에서는 그 절로 링크만 건다.
- 절 제목은 세 단계까지 번호를 붙이고 문서 앞에 목차를 둔다.
- 예제에는 실행 조건과, 실행하면 서버에서 바뀌는 내용을 밝힌다.

## 4. 패키지 빌드

### 4.1 버전과 패키지 설명

버전은 `src/mdtpy/__init__.py`의 `__version__`에서 관리한다.
`pyproject.toml`은 이 값을 패키지 버전으로 읽고, `README.md`를 PyPI 패키지 설명으로 쓴다.
README의 상대 링크는 저장소에서 볼 때만 동작하고 PyPI 페이지에서는 열리지 않는다.
PyPI에서도 열려야 하는 링크는 공개 저장소의 절대 URL로 쓴다.

### 4.2 빌드와 검사

`dist/`에 이전 버전 산출물이 있으면 먼저 지운다. 다음 명령의 `<version>`은 이번에 만든 버전으로 바꾼다.

```bash
uv build
uv run --with twine twine check dist/*
unzip -l dist/mdtpy-<version>-py3-none-any.whl
```

`twine check`는 패키지 메타데이터와 설명의 형식을 검사한다. `unzip -l` 출력에서 `samples` 패키지가
wheel에 포함되지 않았는지 확인한다. 문서의 링크와 예제 동작은 `twine check`가 검사하지 않으므로 따로 확인한다.

## 5. 패키지 배포

### 5.1 배포 절차

1. 변경한 부분의 테스트와 전체 단위 테스트를 실행한다([2장](#2-테스트)).
2. 공개 API 변경 사항을 사용자 문서에 반영한다([3.2절](#32-문서-유지보수)).
3. `__version__`을 올린다([4.1절](#41-버전과-패키지-설명)).
4. sdist와 wheel을 만들고 검사한다([4.2절](#42-빌드와-검사)).
5. TestPyPI에 업로드해 설치를 확인한다([5.2절](#52-testpypi-검증)).
6. PyPI에 정식 배포하고 설치를 확인한다([5.3절](#53-정식-배포)).

### 5.2 TestPyPI 검증

배포 계정의 API 토큰을 준비한다.

```bash
uv run --with twine twine upload --repository testpypi \
  dist/mdtpy-<version>.tar.gz dist/mdtpy-<version>-py3-none-any.whl
```

설치 확인은 저장소 밖의 새 가상환경에서 한다. 저장소 안에서 확인하면 로컬 소스가 import될 수 있다.
mdtpy는 TestPyPI에서, 의존성은 PyPI에서 받는다.

```bash
pip install --index-url https://test.pypi.org/simple/ \
  --extra-index-url https://pypi.org/simple/ mdtpy==<version>
python -c "import mdtpy; print(mdtpy.__version__)"
```

### 5.3 정식 배포

```bash
uv run --with twine twine upload \
  dist/mdtpy-<version>.tar.gz dist/mdtpy-<version>-py3-none-any.whl
```

토큰으로 인증할 때는 사용자명을 `__token__`으로 지정한다. 자동화 환경에서는
`TWINE_USERNAME`, `TWINE_PASSWORD` 환경 변수나 `~/.pypirc`를 사용한다.
토큰을 소스나 문서에 저장하지 않는다.

배포한 뒤 새 환경에서 해당 버전을 지정해 설치한다.

```bash
pip install mdtpy==<version>
python -c "import mdtpy; print(mdtpy.__version__)"
```
