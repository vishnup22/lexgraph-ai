"""MOCK model endpoint for the smoke test: the scripted ``RuleBasedModel`` of the integration
tests behind an OpenAI-compatible HTTP server on this computer. Its answers follow fixed
rules; nothing it returns says anything about the quality of a real model."""

import asyncio
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from lexgraph.gateway.client import ChatRequest
from lexgraph.gateway.config import ModelRoute

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "packages" / "lexgraph"))
from tests.integration.test_agents import RuleBasedModel

PORT = 18081
MAX_HOLD_SECONDS = 60.0


class MockModel:
    """Answers at once or, while ``hold`` is set, keeps each call open until the caller
    closes the connection (``abandoned``)."""

    def __init__(self) -> None:
        self.hold = threading.Event()
        self.waiting = threading.Event()
        self.abandoned = threading.Event()
        model = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # the name http.server requires
                body = json.loads(self.rfile.read(int(self.headers["content-length"])))
                if model.hold.is_set():
                    model.wait_for_close(self)
                    return
                answer = json.dumps(_complete(body)).encode()
                self.send_response(200)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(answer)))
                self.end_headers()
                self.wfile.write(answer)

            def log_message(self, *_args: object) -> None:
                """Prompts and requests are not logged."""

        self._server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
        self._server.daemon_threads = True

    def wait_for_close(self, handler: BaseHTTPRequestHandler) -> None:
        handler.close_connection = True
        handler.connection.settimeout(MAX_HOLD_SECONDS)
        self.waiting.set()
        try:
            closed = handler.connection.recv(1) == b""
        except ConnectionError:
            closed = True
        except TimeoutError:
            closed = False
        if closed:
            self.abandoned.set()

    def reset(self, *, hold: bool) -> None:
        self.waiting.clear()
        self.abandoned.clear()
        if hold:
            self.hold.set()
        else:
            self.hold.clear()

    def __enter__(self) -> "MockModel":
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self._server.shutdown()
        self._server.server_close()


def _complete(body: dict[str, object]) -> dict[str, object]:
    messages = {m["role"]: m["content"] for m in body["messages"]}  # type: ignore[attr-defined]
    request = ChatRequest(system=messages["system"], user=messages["user"])
    route = ModelRoute.model_validate(
        {"base_url": "http://mock.invalid/v1", "model_id": body["model"]}
    )
    result = asyncio.run(RuleBasedModel().complete(route, request))
    return {
        "model": result.model_id,
        "choices": [{"message": {"content": result.text}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 100, "completion_tokens": 50},
    }
