"""AAS 연산 비동기 실행과 취소 테스트 (설계 문서의 T5).

가짜 FA³ST(`FakeSubmodel`, 파이썬 객체)와 실제 HTTP로 동작하는 가짜 취소 엔드포인트(`FakeControlServer`,
in-process `http.server`)로 `AASOperationExecution`, `OperationSubmodelExecution`, 두 Airflow 연산자의 취소를
확인한다.
"""
from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Optional
from unittest.mock import MagicMock

import pytest
from basyx.aas import model

from mdtpy import fa3st
from mdtpy.aas_misc import OperationHandle, OperationResult, OperationVariable
from mdtpy.airflow import AASOperationOperator, OperationSubmodelOperator, literal
from mdtpy.exceptions import (CancellationError, OperationError, ResourceNotFoundError,
                              TimeoutError as MDTTimeoutError)
from mdtpy.operation import (AASOperationExecution, AASOperationService, OperationSubmodelService,
                             cancel_operation_execution)
from mdtpy.operation.mdt_operation import OperationSubmodelExecution
from mdtpy.ref import ElementReference
from mdtpy.value import mdt_value

WAIT = 5.0


@pytest.fixture(autouse=True)
def _fast_polling(monkeypatch):
    monkeypatch.setattr("mdtpy.operation.aas_operation.DEFAULT_POLL_INTERVAL", 0.02)


class FakeSubmodel:
    """비동기 호출 경로만 흉내 내는 가짜 FA³ST submodel 서비스."""

    instance_id = "inst1"

    def __init__(self) -> None:
        self.submodel_elements = {
            "Op": model.Operation("Op", input_variable=[model.Property("X", model.datatypes.Int, 0)],
                                  output_variable=[model.Property("Y", model.datatypes.Int, 0)])
        }
        self.lock = threading.Lock()
        self.states: dict[str, str] = {}
        self.inputs: dict[str, int] = {}
        self.invoked = threading.Event()
        self.invoke_gate: Optional[threading.Event] = None  # 설정되면 invoke-async 응답을 이 이벤트까지 늦춘다.
        self.seq = 0
        self.status_error: Optional[Exception] = None   # 설정되면 상태 조회가 이 예외로 실패한다.

    def invoke_operation_async(self, path, in_vars, inout_vars, timeout) -> OperationHandle:
        with self.lock:
            self.seq += 1
            handle = OperationHandle(f"handle-{self.seq}")
            self.states[handle.handle_id] = "Running"
            self.inputs[handle.handle_id] = in_vars[0].value.value
        self.invoked.set()
        if self.invoke_gate is not None:
            assert self.invoke_gate.wait(WAIT)
        return handle

    def get_operation_async_status(self, path, handle) -> OperationResult:
        if self.status_error is not None:
            raise self.status_error
        with self.lock:
            state = self.states[handle.handle_id]
            x = self.inputs[handle.handle_id]
        if state == "Completed":
            out = [OperationVariable(value=model.Property("Y", model.datatypes.Int, x * 10))]
            return OperationResult(None, "Completed", True, out, None)
        if state == "Failed":
            return OperationResult(["boom"], "Failed", False, None, None)
        return OperationResult(None, state, False, None, None)

    def get_operation_async_result(self, path, handle) -> OperationResult:
        return self.get_operation_async_status(path, handle)

    def set_state(self, handle_id: str, state: str) -> None:
        with self.lock:
            self.states[handle_id] = state


class FakeControlServer:
    """mdt-instance 취소 엔드포인트(`DELETE /operation-executions/{handle}`)를 흉내 낸다."""

    def __init__(self, fa3st_fake: FakeSubmodel) -> None:
        self.requests: list[tuple[str, str]] = []
        self.reply: tuple[int, dict] = (200, {"status": "CANCELLED"})
        self.mark_cancelled = True   # 200이면 가짜 FA³ST 상태도 Canceled로 바꾼다.
        server = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args) -> None:
                pass

            def do_DELETE(self) -> None:
                encoded = self.path.rsplit("/", 1)[-1]
                handle_id = fa3st.decode_base64url(encoded)
                server.requests.append(("DELETE", handle_id))
                code, body = server.reply
                if code == 200 and server.mark_cancelled:
                    fa3st_fake.set_state(handle_id, "Canceled")
                data = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.endpoint = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def fake():
    return FakeSubmodel()


@pytest.fixture
def control(fake, monkeypatch):
    srv = FakeControlServer(fake)
    monkeypatch.setattr("mdtpy.operation.aas_operation._lookup_control_endpoint", lambda instance_id: srv.endpoint)
    try:
        yield srv
    finally:
        srv.close()


def _run_in_thread(execution) -> tuple[threading.Thread, dict]:
    box: dict = {}

    def target() -> None:
        try:
            box["result"] = execution.run()
        except BaseException as e:
            box["error"] = e

    th = threading.Thread(target=target, daemon=True)
    th.start()
    return th, box


def _wait_running(fake: FakeSubmodel, execution: AASOperationExecution) -> None:
    assert fake.invoked.wait(WAIT)
    deadline = time.monotonic() + WAIT
    while execution.handle is None:
        assert time.monotonic() < deadline
        time.sleep(0.01)


class TestCancelOperationExecution:
    def test_conflict_is_false_and_not_found_raises(self, fake, control):
        handle = OperationHandle("urn:x/y")
        control.reply = (409, {"code": "java.lang.IllegalStateException", "message": "finished"})
        assert cancel_operation_execution(control.endpoint, handle) is False

        control.reply = (404, {"code": "mdt.model.ResourceNotFoundException", "message": "no such execution"})
        with pytest.raises(ResourceNotFoundError):
            cancel_operation_execution(control.endpoint, handle)
        # 실행 ID는 FA³ST와 같은 base64url로 경로에 들어간다.
        assert control.requests == [("DELETE", "urn:x/y"), ("DELETE", "urn:x/y")]


class TestAASOperationExecution:
    def test_completes_with_outputs(self, fake, control):
        execution = AASOperationService(fake, "Op").new_execution(X=4)
        th, box = _run_in_thread(execution)
        _wait_running(fake, execution)
        fake.set_state(execution.handle.handle_id, "Completed")
        th.join(WAIT)
        assert box["result"] == {"Y": mdt_value(40)}
        assert control.requests == []
        assert execution.cancel() is False      # 끝난 뒤에는 요청을 보내지 않는다.
        assert control.requests == []

    def test_cancel_while_polling_stops_run(self, fake, control):
        execution = AASOperationService(fake, "Op").new_execution(X=1)
        th, box = _run_in_thread(execution)
        _wait_running(fake, execution)

        assert execution.cancel() is True
        th.join(WAIT)
        assert isinstance(box.get("error"), CancellationError)
        assert control.requests == [("DELETE", execution.handle.handle_id)]

    def test_accepted_but_still_stopping_counts_as_cancelled(self, fake, control):
        control.reply = (202, {"status": "RUNNING"})
        control.mark_cancelled = False
        execution = AASOperationService(fake, "Op").new_execution(X=1)
        th, box = _run_in_thread(execution)
        _wait_running(fake, execution)

        assert execution.cancel() is True
        th.join(WAIT)
        assert isinstance(box.get("error"), CancellationError)

    def test_conflict_returns_false_and_run_continues(self, fake, control):
        control.reply = (409, {"code": "java.lang.IllegalStateException", "message": "finished"})
        execution = AASOperationService(fake, "Op").new_execution(X=2)
        th, box = _run_in_thread(execution)
        _wait_running(fake, execution)

        assert execution.cancel() is False
        fake.set_state(execution.handle.handle_id, "Completed")
        th.join(WAIT)
        assert box["result"] == {"Y": mdt_value(20)}

    def test_unknown_execution_propagates(self, fake, control):
        control.reply = (404, {"code": "mdt.model.ResourceNotFoundException", "message": "gone"})
        execution = AASOperationService(fake, "Op").new_execution(X=1)
        th, box = _run_in_thread(execution)
        _wait_running(fake, execution)

        with pytest.raises(ResourceNotFoundError):
            execution.cancel()
        fake.set_state(execution.handle.handle_id, "Completed")
        th.join(WAIT)

    def test_cancel_before_run_does_not_start(self, fake, control):
        execution = AASOperationService(fake, "Op").new_execution(X=1)
        assert execution.cancel() is True
        with pytest.raises(CancellationError):
            execution.run()
        assert not fake.invoked.is_set()
        assert control.requests == []

    def test_cancel_before_handle_is_delivered_after_handle(self, fake, control):
        fake.invoke_gate = threading.Event()
        execution = AASOperationService(fake, "Op").new_execution(X=1)
        th, box = _run_in_thread(execution)
        assert fake.invoked.wait(WAIT)

        assert execution.cancel() is True        # 실행 ID를 받기 전: 기록만 한다.
        assert control.requests == []
        fake.invoke_gate.set()
        th.join(WAIT)
        assert isinstance(box.get("error"), CancellationError)
        assert control.requests == [("DELETE", "handle-1")]

    def test_instance_without_control_endpoint_cannot_cancel(self, fake, monkeypatch):
        monkeypatch.setattr("mdtpy.operation.aas_operation._lookup_control_endpoint", lambda instance_id: None)
        execution = AASOperationService(fake, "Op").new_execution(X=3)
        th, box = _run_in_thread(execution)
        _wait_running(fake, execution)

        assert execution.cancel() is False       # 실행은 계속된다.
        fake.set_state(execution.handle.handle_id, "Completed")
        th.join(WAIT)
        assert box["result"] == {"Y": mdt_value(30)}

    def test_lookup_failure_means_not_cancellable(self, fake, monkeypatch):
        def fail(instance_id):
            raise RuntimeError("manager is down")
        monkeypatch.setattr("mdtpy.operation.aas_operation._lookup_control_endpoint", fail)
        execution = AASOperationService(fake, "Op").new_execution(X=3)
        th, box = _run_in_thread(execution)
        _wait_running(fake, execution)
        assert execution.cancel() is False
        fake.set_state(execution.handle.handle_id, "Completed")
        th.join(WAIT)
        assert box["result"] == {"Y": mdt_value(30)}

    def test_overlapping_executions_are_independent(self, fake, control):
        service = AASOperationService(fake, "Op")
        first = service.new_execution(X=1)
        second = service.new_execution(X=2)
        th1, box1 = _run_in_thread(first)
        _wait_running(fake, first)
        fake.invoked.clear()
        th2, box2 = _run_in_thread(second)
        _wait_running(fake, second)

        assert first.cancel() is True
        fake.set_state(second.handle.handle_id, "Completed")
        th1.join(WAIT)
        th2.join(WAIT)
        assert isinstance(box1.get("error"), CancellationError)
        assert box2["result"] == {"Y": mdt_value(20)}
        assert control.requests == [("DELETE", first.handle.handle_id)]
        # 실행마다 연산 변수를 복사하므로 서비스의 변수와 다른 실행의 입력은 바뀌지 않는다.
        assert service.in_op_variables[0].value.value == 0
        assert fake.inputs == {"handle-1": 1, "handle-2": 2}

    def test_server_side_cancel_and_failure(self, fake, control):
        execution = AASOperationService(fake, "Op").new_execution(X=1)
        th, box = _run_in_thread(execution)
        _wait_running(fake, execution)
        fake.set_state(execution.handle.handle_id, "Canceled")
        th.join(WAIT)
        assert isinstance(box.get("error"), CancellationError)

        execution = AASOperationService(fake, "Op").new_execution(X=1)
        fake.invoked.clear()
        th, box = _run_in_thread(execution)
        _wait_running(fake, execution)
        fake.set_state(execution.handle.handle_id, "Failed")
        th.join(WAIT)
        assert isinstance(box.get("error"), OperationError)
        assert "boom" in str(box["error"])

    def test_timeout_cancels_remote_and_raises(self, fake, control):
        execution = AASOperationService(fake, "Op").new_execution(X=1)
        with pytest.raises(MDTTimeoutError):
            execution.run(timeout=0.1)
        assert control.requests == [("DELETE", "handle-1")]

    def test_cancel_after_status_error_sends_delete(self, fake, control):
        # 상태 조회 오류로 run()이 끝나도 원격 실행이 끝난 것은 아니므로 취소할 수 있다.
        fake.status_error = ConnectionError("instance unreachable")
        execution = AASOperationService(fake, "Op").new_execution(X=1)
        with pytest.raises(ConnectionError):
            execution.run()
        assert execution.handle is not None

        assert execution.cancel() is True
        assert control.requests == [("DELETE", execution.handle.handle_id)]
        assert execution.cancel() is True               # 이미 받아들여진 취소: 다시 보내지 않는다.
        assert len(control.requests) == 1

    def test_conflict_does_not_mark_remote_finished(self, fake, control):
        # 409만으로는 원격 종료로 보지 않으므로, 다음 cancel()은 다시 요청한다.
        control.reply = (409, {"code": "java.lang.IllegalStateException", "message": "finished"})
        execution = AASOperationService(fake, "Op").new_execution(X=2)
        th, box = _run_in_thread(execution)
        _wait_running(fake, execution)

        assert execution.cancel() is False
        assert execution.cancel() is False
        assert len(control.requests) == 2
        fake.set_state(execution.handle.handle_id, "Completed")
        th.join(WAIT)
        assert box["result"] == {"Y": mdt_value(20)}

    def test_run_twice_is_rejected(self, fake, control):
        execution = AASOperationService(fake, "Op").new_execution(X=1)
        assert execution.cancel() is True
        with pytest.raises(CancellationError):
            execution.run()
        with pytest.raises(RuntimeError, match="already"):
            execution.run()


class TestOperationSubmodelExecution:
    @staticmethod
    def _service(fake: FakeSubmodel, out_desc_ref: str = "param:inst1:Y") -> OperationSubmodelService:
        svc = OperationSubmodelService.__new__(OperationSubmodelService)
        svc.input_arg_descs = [MagicMock(id="X", reference="param:inst1:X")]
        svc.output_arg_desc_dict = {"Y": MagicMock(id="Y", reference=out_desc_ref)}
        svc.op = AASOperationService(fake, "Op")
        return svc

    def test_success_writes_outputs(self, fake, control):
        out_ref = MagicMock(spec=ElementReference)
        execution = self._service(fake).new_execution(X=5, Y=out_ref)
        assert isinstance(execution, OperationSubmodelExecution)
        th, box = _run_in_thread(execution)
        _wait_running(fake, execution.execution)
        fake.set_state(execution.execution.handle.handle_id, "Completed")
        th.join(WAIT)
        assert box["result"] == {"Y": mdt_value(50)}
        out_ref.update_value.assert_called_once_with(mdt_value(50))

    def test_cancelled_execution_writes_nothing(self, fake, control):
        out_ref = MagicMock(spec=ElementReference)
        execution = self._service(fake).new_execution(X=5, Y=out_ref)
        th, box = _run_in_thread(execution)
        _wait_running(fake, execution.execution)
        assert execution.cancel() is True
        th.join(WAIT)
        assert isinstance(box.get("error"), CancellationError)
        out_ref.update_value.assert_not_called()


class TestOperatorCancel:
    def test_aas_operation_operator_cancel_during_run(self, fake, control):
        out_ref = MagicMock(spec=ElementReference)
        context = MagicMock()
        context.get_submodel.return_value = fake
        operator = AASOperationOperator("inst1", "Data", "Op", inputs={"X": literal(1)}, outputs={"Y": out_ref})

        box: dict = {}
        th = threading.Thread(target=lambda: box.setdefault("error", _capture(lambda: operator.run(context))),
                              daemon=True)
        th.start()
        assert fake.invoked.wait(WAIT)
        deadline = time.monotonic() + WAIT
        while not control.requests:
            assert operator.cancel() in (True, False)
            assert time.monotonic() < deadline
            time.sleep(0.05)
        th.join(WAIT)
        assert isinstance(box["error"], CancellationError)
        out_ref.update_value.assert_not_called()
        context.set_task_outputs.assert_not_called()

    def test_cancel_before_execution_is_created_prevents_start(self, fake, control):
        context = MagicMock()
        context.get_submodel.return_value = fake
        operator = AASOperationOperator("inst1", "Data", "Op", inputs={"X": literal(1)})
        assert operator.cancel() is True
        with pytest.raises(CancellationError):
            operator.run(context)
        assert not fake.invoked.is_set()

    def test_operation_submodel_operator_cancel_before_start(self):
        submodel = MagicMock(spec=OperationSubmodelService)
        execution = submodel.new_execution.return_value
        execution.run.side_effect = CancellationError("cancelled before it starts")
        context = MagicMock()
        context.get_submodel.return_value = submodel
        operator = OperationSubmodelOperator("inst1", "Simulation", inputs={"A": literal(1)})

        assert operator.cancel() is True
        with pytest.raises(CancellationError):
            operator.run(context)
        execution.cancel.assert_called_once_with()      # 실행 객체를 만들자마자 취소했다.
        context.set_task_outputs.assert_not_called()

    def test_operation_submodel_operator_cancel_failure_is_swallowed(self):
        submodel = MagicMock(spec=OperationSubmodelService)
        execution = submodel.new_execution.return_value
        context = MagicMock()
        context.get_submodel.return_value = submodel
        operator = OperationSubmodelOperator("inst1", "Simulation", inputs={})
        started = threading.Event()
        release = threading.Event()

        def slow_run():
            started.set()
            assert release.wait(WAIT)
            return {}
        execution.run.side_effect = slow_run
        execution.cancel.side_effect = ResourceNotFoundError("gone")

        th = threading.Thread(target=lambda: operator.run(context), daemon=True)
        th.start()
        assert started.wait(WAIT)
        assert operator.cancel() is False
        release.set()
        th.join(WAIT)


def _capture(fn):
    try:
        fn()
        return None
    except BaseException as e:
        return e
