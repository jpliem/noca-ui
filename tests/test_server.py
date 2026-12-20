"""The page's server, with a small model server behind it."""
import http.client
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from noca_ui import server
from noca_ui.settings import Store


class ModelServer(BaseHTTPRequestHandler):
    keys: list = []
    text_only = False

    def do_GET(self):
        self.keys.append(self.headers["Authorization"])
        self.answer({"data": [{"id": "b"}, {"id": "a"}]})

    def do_POST(self):
        self.keys.append(self.headers["Authorization"])
        body = self.rfile.read(int(self.headers["Content-Length"]))
        if self.text_only and b"image_url" in body:
            return self.answer({"error": "no images"}, 400)
        self.answer({"choices": [{"message": {"tool_calls": [{"function": {"name": "ping", "arguments": '{"color": "Red"}'}}]}}]})

    def answer(self, data, code=200):
        self.send_response(code)
        self.end_headers()
        self.wfile.write(json.dumps(data).encode())

    def log_message(self, *_):
        pass


def run(handler):
    running = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=running.serve_forever, daemon=True).start()
    return running


@pytest.fixture
def page(monkeypatch, tmp_path):
    model, site = run(type("M", (ModelServer,), {"keys": []})), run(server.Handler)
    origin = f"http://127.0.0.1:{site.server_port}"
    monkeypatch.setattr(server, "PORT", site.server_port)
    monkeypatch.setattr(server, "ORIGIN", origin)
    monkeypatch.setattr(server, "STORE", Store(tmp_path))

    def ask(method, path, body=None, **headers):
        connection = http.client.HTTPConnection("127.0.0.1", site.server_port, timeout=5)
        connection.request(method, path, json.dumps(body) if body is not None else None,
                           {"Cookie": f"{server.COOKIE}={server.TOKEN}", "Origin": origin, **headers})
        reply = connection.getresponse()
        return reply, reply.read()
    yield ask, f"http://127.0.0.1:{model.server_port}/v1", model.RequestHandlerClass
    site.shutdown()
    model.shutdown()


@pytest.mark.parametrize("headers", [{"Cookie": ""}, {"Origin": "http://evil.example"}, {"Host": "evil.example"}])
def test_settings_need_this_page_and_the_private_link(page, headers):
    assert page[0]("POST", "/settings", {"settings": {"model_name": "x"}}, **headers)[0].status == 403
    assert server.STORE.now.model_name == ""


def test_saves_settings_and_never_returns_the_key(page):
    ask, url, _ = page
    reply, body = ask("POST", "/settings", {"settings": {"model_url": url, "model_name": "a"}, "model_key": "secret"})
    assert reply.status == 200 and json.loads(body)["has_key"] and b"secret" not in body
    assert b"secret" not in ask("GET", "/settings.json")[1]
    assert server.target() == (url, "a", "secret", "")


def test_explains_a_bad_setting(page):
    reply, body = page[0]("POST", "/settings", {"settings": {"sandbox": "A B"}})
    assert reply.status == 400 and "sandbox" in json.loads(body)["error"]


def test_lists_and_tests_models_without_sending_the_key_elsewhere(page):
    ask, url, model = page
    ask("POST", "/settings", {"settings": {"model_url": "http://127.0.0.1:1/v1"}, "model_key": "secret"})
    assert json.loads(ask("POST", "/models", {"model_url": url})[1]) == {"models": ["a", "b"]}
    result = json.loads(ask("POST", "/test", {"model_url": url, "model_name": "a", "model_key": "new"})[1])
    assert result["tools"] and result["images"]
    assert model.keys == [None, "Bearer new"]


def test_notices_a_model_that_cannot_see(page):
    ask, url, model = page
    model.text_only = True
    result = json.loads(ask("POST", "/test", {"model_url": url, "model_name": "a"})[1])
    assert result["tools"] and not result["images"]


def test_the_page_may_show_only_the_chosen_desktop(page):
    page[0]("POST", "/settings", {"settings": {"desktop_url": "http://localhost:7000"}})
    assert "frame-src 'self' http://localhost:7000;" in page[0]("GET", "/settings")[0].headers["Content-Security-Policy"]
