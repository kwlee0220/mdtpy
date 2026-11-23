"""
`RESTfulAsyncRpcClient`의 취소(cancel) 동작 테스트.

같은 프로세스에 띄운 가짜 연산 서버(`http.server`)를 상대로 실제 HTTP 요청을 주고받는다.
서버는 POST로 세션을 열고, GET에는 `RUNNING`(또는 지정한 종료 상태)을, DELETE에는 테스트가 지정한
응답을 돌려준다.
"""
from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import requests

from mdtpy.rpc.restful import RESTfulAsyncRpcClient, RestfulRemoteException, RpcCancelledError, RpcExecutionError

SESSION = "/sessions/1"
POLL_INTERVAL = 0.5


class FakeRpcServer:
    """세션 하나를 다루는 가짜 비동기 연산 서버."""

    def __init__(self) -> None:
        self.requests: list[tuple[str, str]] = []
        self.post_delay = 0.0
        self.poll_status: dict = {"status": "RUNNING", "session_endpoint": SESSION}
        self.poll_code = 200
        self.delete_reply: tuple[int, dict] = (200, {"status": "CANCELLED",
                                                     "session_endpoint": SESSION})
        self.post_received = threading.Event()
        server = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args) -> None:
                pass

            def _reply(self, code: int, body: dict) -> None:
                data = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_POST(self) -> None:
                self.rfile.read(int(self.headers.get("Content-Length", 0)))
                server.requests.append(("POST", self.path))
                server.post_received.set()
                time.sleep(server.post_delay)
                self._reply(200, {"status": "RUNNING", "session_endpoint": SESSION})

            def do_GET(self) -> None:
                server.requests.append(("GET", self.path))
                self._reply(server.poll_code, server.poll_status)

            def do_DELETE(self) -> None:
                server.requests.append(("DELETE", self.path))
                code, body = server.delete_reply
                self._reply(code, body)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base_url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def methods(self) -> list[str]:
        return [m for m, _ in self.requests]

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def server():
    srv = FakeRpcServer()
    try:
        yield srv
    finally:
        srv.close()


def _client(server: FakeRpcServer) -> RESTfulAsyncRpcClient:
    return RESTfulAsyncRpcClient(base_url=server.base_url, op_endpoint="/ops/sim", inputs={},
                                 poll_interval=POLL_INTERVAL)


def _call_in_thread(client: RESTfulAsyncRpcClient) -> tuple[threading.Thread, dict]:
    result: dict = {}

    def run() -> None:
        try:
            result["value"] = client.call()
        except BaseException as e:
            result["error"] = e

    th = threading.Thread(target=run, daemon=True)
    th.start()
    return th, result


def _wait_for_session(client: RESTfulAsyncRpcClient) -> None:
    deadline = time.monotonic() + 5
    while client.session_url is None:
        assert time.monotonic() < deadline, "session was not created"
        time.sleep(0.01)


class TestCancel:
    def test_cancel_while_polling_stops_call(self, server):
        client = _client(server)
        th, result = _call_in_thread(client)
        _wait_for_session(client)

        started = time.monotonic()
        assert client.cancel() is True
        th.join(5)

        assert isinstance(result.get("error"), RpcCancelledError)
        # 다음 폴링 주기를 기다리지 않고 끝난다.
        assert time.monotonic() - started < POLL_INTERVAL
        assert ("DELETE", SESSION) in server.requests

    def test_accepted_but_still_stopping_counts_as_cancelled(self, server):
        # 원격이 취소를 받았지만 아직 멈추는 중이면 2xx + RUNNING 을 보낸다.
        server.delete_reply = (202, {"status": "RUNNING", "session_endpoint": SESSION})
        client = _client(server)
        th, result = _call_in_thread(client)
        _wait_for_session(client)

        assert client.cancel() is True
        th.join(5)
        assert isinstance(result.get("error"), RpcCancelledError)

    def test_conflict_returns_false_and_call_continues(self, server):
        # 원격이 이미 끝났으면 409. 취소는 실패하고 call()은 원격의 최종 결과를 받는다.
        server.delete_reply = (409, {"code": "IllegalStateException", "message": "finished"})
        client = _client(server)
        th, result = _call_in_thread(client)
        _wait_for_session(client)

        assert client.cancel() is False
        server.poll_status = {"status": "COMPLETED", "session_endpoint": SESSION, "outputs": {}}
        th.join(5)
        assert result == {"value": {}}

    def test_unknown_session_propagates(self, server):
        server.delete_reply = (404, {"code": "ResourceNotFoundException", "message": "no session"})
        client = _client(server)
        th, result = _call_in_thread(client)
        _wait_for_session(client)

        with pytest.raises(RestfulRemoteException):
            client.cancel()
        server.poll_status = {"status": "CANCELLED", "session_endpoint": SESSION}
        th.join(5)
        assert isinstance(result.get("error"), RpcCancelledError)

    def test_cancel_before_call_does_not_start(self, server):
        client = _client(server)
        assert client.cancel() is True

        with pytest.raises(RpcCancelledError):
            client.call()
        assert server.requests == []

    def test_cancel_during_start_is_delivered_after_session(self, server):
        # 시작 요청(POST)의 응답을 받기 전에 취소하면, 세션을 받는 즉시 DELETE 를 보낸다.
        server.post_delay = 0.5
        client = _client(server)
        th, result = _call_in_thread(client)
        assert server.post_received.wait(5)

        assert client.session_url is None
        assert client.cancel() is True
        th.join(5)

        assert isinstance(result.get("error"), RpcCancelledError)
        assert server.methods() == ["POST", "DELETE"]

    def test_cancel_after_finish_sends_nothing(self, server):
        server.poll_status = {"status": "COMPLETED", "session_endpoint": SESSION, "outputs": {}}
        client = _client(server)
        assert client.call() == {}

        assert client.cancel() is False
        assert "DELETE" not in server.methods()

    def test_conflict_does_not_mark_remote_finished(self, server):
        # 409는 "취소 거부"일 수도 있으므로, 원격이 아직 실행 중이면 다음 cancel()은 다시 요청한다.
        server.delete_reply = (409, {"code": "IllegalStateException", "message": "refused"})
        client = _client(server)
        th, result = _call_in_thread(client)
        _wait_for_session(client)

        assert client.cancel() is False
        server.delete_reply = (200, {"status": "CANCELLED", "session_endpoint": SESSION})
        assert client.cancel() is True
        assert server.methods().count("DELETE") == 2
        th.join(5)
        assert isinstance(result.get("error"), RpcCancelledError)

    def test_terminal_poll_marks_remote_finished(self, server):
        # 상태 조회로 종료를 확인한 뒤에는 요청하지 않는다.
        server.poll_status = {"status": "FAILED", "session_endpoint": SESSION,
                              "error": {"code": "java.lang.IllegalStateException", "message": "boom"}}
        client = _client(server)
        with pytest.raises(RpcExecutionError):
            client.call()
        assert client.cancel() is False
        assert "DELETE" not in server.methods()

    def test_cancel_after_timeout_sends_delete(self, server):
        # 시간 초과로 call()이 끝나도 원격 세션은 계속 돈다. 그 뒤의 cancel()은 세션을 취소한다.
        client = RESTfulAsyncRpcClient(base_url=server.base_url, op_endpoint="/ops/sim", inputs={},
                                       poll_interval=0.05, timeout=0.2)
        with pytest.raises(TimeoutError):
            client.call()
        assert client.session_url is not None

        assert client.cancel() is True
        assert server.methods().count("DELETE") == 1

    def test_cancel_after_poll_error_sends_delete(self, server):
        # 폴링 중 통신 오류로 call()이 끝나도 원격 종료를 확인하지 못했으므로 취소할 수 있다.
        server.poll_code = 500
        server.poll_status = {"code": "java.lang.IllegalStateException", "message": "poll failed"}
        client = RESTfulAsyncRpcClient(base_url=server.base_url, op_endpoint="/ops/sim", inputs={},
                                       poll_interval=0.05)
        with pytest.raises(Exception):
            client.call()

        assert client.cancel() is True
        assert server.methods().count("DELETE") == 1

    def test_cancel_uses_cancel_timeout(self, server, monkeypatch):
        client = RESTfulAsyncRpcClient(base_url=server.base_url, op_endpoint="/ops/sim", inputs={},
                                       poll_interval=POLL_INTERVAL, cancel_timeout=1.5)
        th, _ = _call_in_thread(client)
        _wait_for_session(client)

        seen = {}
        real_delete = requests.delete

        def spy_delete(url, **kwargs):
            seen.update(kwargs)
            return real_delete(url, **kwargs)

        monkeypatch.setattr(requests, "delete", spy_delete)
        client.cancel()
        th.join(5)
        assert seen["timeout"] == 1.5
