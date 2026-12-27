"""The requests of the fixer on the wire, through the real client and a real HTTP server."""

from __future__ import annotations

import json
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from kubernetes import client as k8s_client

from fixerfake import deployment, op
from kubepulse.fixer.api import FixerApi, LostLeaseError, may_pass_later, nothing_changed
from kubepulse.fixer.model import Target
from kubepulse.service.kube import KubeApiError, RestKubeClient

WEB = Target("apps/v1", "Deployment", "shop", "web", "uid-web")


class Server:
    """Answers every request with `answer` (status, body); None breaks the connection instead."""

    def __init__(self) -> None:
        self.requests: list[tuple[str, str, str, Any]] = []
        self.answer: tuple[int, Any] | None = (200, {})
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def _handle(self) -> None:
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                content_type = self.headers.get("Content-Type") or ""
                parsed = json.loads(body) if body else None
                outer.requests.append((self.command, self.path, content_type, parsed))
                if outer.answer is None:
                    self.close_connection = True
                    return
                data = json.dumps(outer.answer[1]).encode()
                self.send_response(outer.answer[0])
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_PATCH = _handle

            def log_message(self, *_: object) -> None:
                pass

        self.http = HTTPServer(("127.0.0.1", 0), Handler)
        Thread(target=self.http.serve_forever, daemon=True).start()

    def api(self, *, leads: bool = True) -> FixerApi:
        configuration = k8s_client.Configuration(host=f"http://127.0.0.1:{self.http.server_port}")
        client = RestKubeClient(k8s_client.ApiClient(configuration), sleep=lambda _: None)
        return FixerApi(client, "kubepulse-system", may_write=lambda: leads)


@pytest.fixture
def server() -> Iterator[Server]:
    out = Server()
    yield out
    out.http.shutdown()
    out.http.server_close()


def web() -> dict[str, Any]:
    obj = deployment()
    obj["metadata"]["resourceVersion"] = "7"
    return obj


@pytest.mark.parametrize("dry_run", [True, False])
def test_a_change_is_one_pinned_json_patch(server: Server, dry_run: bool) -> None:
    change = [op("replace", "/spec/replicas", 2), op("add", "/spec/paused", None)]
    server.api().change(WEB, web(), change, dry_run=dry_run)
    ((method, path, content_type, body),) = server.requests
    url = urlsplit(path)
    assert (method, url.path) == ("PATCH", "/apis/apps/v1/namespaces/shop/deployments/web")
    expected = {"fieldManager": ["kubepulse-fixer"], "fieldValidation": ["Strict"]}
    assert parse_qs(url.query) == ({**expected, "dryRun": ["All"]} if dry_run else expected)
    assert content_type == "application/json-patch+json"
    assert body == [op("replace", "/metadata/resourceVersion", "7"), *change], "a null is sent as a null"


@pytest.mark.parametrize("answer", [None, (500, {}), (503, {}), (429, {})])
def test_a_patch_is_sent_once_whatever_happens(server: Server, answer: Any) -> None:
    """Not repeated by the fixer, by core's client, nor by the HTTP library below it."""
    server.answer = answer
    with pytest.raises(KubeApiError) as caught:
        server.api().change(WEB, web(), [op("remove", "/spec/paused")])
    assert caught.value.status == (0 if answer is None else answer[0])
    assert len(server.requests) == 1


def test_the_reason_of_a_refusal_arrives(server: Server) -> None:
    text = 'admission webhook "policy.example.com" denied the request: images need a digest'
    server.answer = (403, {"kind": "Status", "reason": "Forbidden", "message": text})
    with pytest.raises(KubeApiError) as caught:
        server.api().change(WEB, web(), [op("remove", "/spec/paused")])
    assert (caught.value.reason, caught.value.message) == ("Forbidden", text)


def test_nothing_is_sent_without_the_lease(server: Server) -> None:
    api = server.api(leads=False)
    with pytest.raises(LostLeaseError):
        api.change(WEB, web(), [op("remove", "/spec/paused")], dry_run=True)
    with pytest.raises(LostLeaseError):
        api.store("fx-1", "7", {"phase": "Checked"})
    assert server.requests == []
    assert api.target(WEB) == {}, "reading is allowed"


def test_the_status_is_replaced_as_a_whole(server: Server) -> None:
    status = {"phase": "Applying", "applied": {"undoOperations": [op("test", "/spec/paused", None)]}}
    server.api().store("fx-1", "7", status)
    ((_, path, _, body),) = server.requests
    base = "/apis/kubepulse.example.io/v1alpha1/namespaces/kubepulse-system/remediationfixes"
    assert urlsplit(path).path == f"{base}/fx-1/status"
    assert body[1] == op("add", "/status", status), "with its nulls, which a merge patch would drop"


def test_the_list_is_read_to_its_end(server: Server) -> None:
    pages = [
        {"metadata": {"continue": "next/+"}, "items": [{"a": 1}]},
        {"metadata": {}, "items": [{"b": 2}]},
    ]

    class Pages:
        def __iter__(self) -> Iterator[Any]:
            yield 200
            yield pages.pop(0)

        def __getitem__(self, index: int) -> Any:
            return 200 if index == 0 else pages.pop(0)

    server.answer = Pages()  # type: ignore[assignment]
    assert server.api().fixes() == [{"a": 1}, {"b": 2}]
    queries = [parse_qs(urlsplit(path).query) for _, path, _, _ in server.requests]
    assert queries == [{"limit": ["100"]}, {"limit": ["100"], "continue": ["next/+"]}]


@pytest.mark.parametrize("answer", [[], None, "text"])
def test_an_answer_that_is_no_object_is_no_answer(server: Server, answer: Any) -> None:
    server.answer = (200, answer)
    with pytest.raises(KubeApiError) as caught:
        server.api().target(WEB)
    assert caught.value.status == 0


@pytest.mark.parametrize(
    ("status", "unchanged", "later"),
    [
        (0, False, True),
        (400, True, False),
        (403, True, False),
        (404, True, False),
        (408, False, True),
        (409, True, True),
        (422, True, False),
        (429, True, True),
        (500, False, True),
        (504, False, True),
    ],
)
def test_what_an_error_says_about_the_object(status: int, unchanged: bool, later: bool) -> None:
    error = KubeApiError(status, "x")
    assert (nothing_changed(error), may_pass_later(error)) == (unchanged, later)
