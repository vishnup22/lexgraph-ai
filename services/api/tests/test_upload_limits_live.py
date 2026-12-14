"""Upload admission, request limits and the audit view over the live API (LEX-012).

Real PostgreSQL behind the full FastAPI stack; MOCKED model backend (never called here).
"""

import json
from typing import Any

import pytest
from fastapi.testclient import TestClient

from .test_api_live import CSRF, client, fresh_login_limiter, login

__all__ = ["client", "fresh_login_limiter"]  # fixtures, re-exported for pytest
TEXT = "Synthetic brief text for upload checks. " * 10


def _matter(client: TestClient) -> str:
    response = client.post("/api/matters", json={"name": "Synthetic"}, headers=CSRF)
    assert response.status_code == 201, response.text
    return str(response.json()["matter_id"])


def _upload(client: TestClient, matter: str, text: str) -> Any:
    payload = {"title": "Synthetic", "text": text, "classification": 0}
    body = {"workflow_type": "brief_verification", "payload": payload}
    return client.post(f"/api/matters/{matter}/runs", headers=CSRF, json=body)


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        (TEXT + "\x00", "control characters"),
        (TEXT + "\x1b[31m", "control characters"),
        (TEXT + "caf\ufffd", "U+FFFD"),
        (TEXT + "amount \u202e000,1\u202c", "bidirectional control"),
        ("%PDF-1.7 " + TEXT, "PDF"),
        ("PK\x03\x04" + TEXT, "ZIP"),
        ("{\\rtf1 " + TEXT, "RTF"),
    ],
)
def test_damaged_or_binary_uploads_are_quarantined(
    client: TestClient, text: str, reason: str
) -> None:
    """Refused before anything is stored; the audit names the reason, never the content."""
    login(client, "atty@a.example")
    matter = _matter(client)
    refused = _upload(client, matter, text)
    assert refused.status_code == 422, refused.text
    assert reason in refused.json()["detail"]
    assert client.get(f"/api/matters/{matter}/runs").json() == []
    login(client, "admin@a.example")
    entries = client.get("/api/admin/audit").json()
    denied = [e for e in entries if e["action"] == "security.denied"]
    assert reason in denied[0]["detail"]["reason"]
    assert "Synthetic brief text" not in str(entries)


def test_text_with_ordinary_typography_is_admitted(client: TestClient) -> None:
    login(client, "atty@a.example")
    text = TEXT + "“Curly” § 9.505—naïve\u00a0¶\t\r\n\f"
    assert _upload(client, _matter(client), text).status_code == 202


def test_a_nul_character_anywhere_is_invalid_input_not_a_server_error(client: TestClient) -> None:
    """Regression: PostgreSQL cannot store NUL, so it surfaced as a 500."""
    login(client, "atty@a.example")
    named = client.post("/api/matters", json={"name": "a\x00b"}, headers=CSRF)
    assert named.status_code == 422, named.text
    assert "PostgreSQL" not in named.text
    question = {"workflow_type": "research", "payload": {"question": "Is this\x00 a question?"}}
    started = client.post(f"/api/matters/{_matter(client)}/runs", headers=CSRF, json=question)
    assert started.status_code == 422, started.text


def test_oversized_bodies_are_refused_declared_or_streamed(client: TestClient) -> None:
    login(client, "atty@a.example")
    big = b'{"name": "' + b"x" * (2 * 1024 * 1024) + b'"}'
    headers = CSRF | {"Content-Type": "application/json"}
    declared = client.post("/api/matters", content=big, headers=headers)
    assert declared.status_code == 413
    chunks = (big[i : i + 65536] for i in range(0, len(big), 65536))  # no Content-Length
    streamed = client.post("/api/matters", content=chunks, headers=headers)
    assert streamed.status_code == 413


def test_the_audit_view_pages_filters_and_shows_counted_refusals(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("lexgraph.security.store.MAX_DENIAL_ROWS", 2)
    login(client, "atty@a.example")
    for _ in range(5):
        assert client.get("/api/admin/audit").status_code == 403
    assert client.get("/api/admin/audit/limited-denials").status_code == 403
    login(client, "admin@a.example")
    entries = client.get("/api/admin/audit", params={"limit": 500}).json()
    ids = [e["audit_id"] for e in entries]
    assert ids == sorted(ids, reverse=True)
    older = client.get("/api/admin/audit", params={"before": ids[1]}).json()
    assert [e["audit_id"] for e in older] == ids[2:102]
    denied = client.get("/api/admin/audit", params={"action": "security.denied"}).json()
    assert {e["action"] for e in denied} == {"security.denied"}
    limited = client.get("/api/admin/audit/limited-denials").json()
    assert sum(w["denials"] for w in limited) >= 5  # itemized or counted: none is missing
    assert all(w["not_itemized"] == w["denials"] - 2 for w in limited)
    assert client.get("/api/admin/audit", params={"before": 0}).status_code == 422


@pytest.mark.parametrize(
    ("path", "field"), [("/api/matters", "name"), ("/api/verification/check-text", "text")]
)
def test_invalid_unicode_is_refused_without_echoing_the_input(
    client: TestClient, path: str, field: str
) -> None:
    """Regression: the validation error echoed the input, which could not be encoded (500)."""
    login(client, "atty@a.example")
    body = json.dumps({field: "privileged \ud800 words"})  # sent as a JSON escape
    headers = {**CSRF, "content-type": "application/json"}
    refused = client.post(path, content=body, headers=headers)
    assert refused.status_code == 422
    assert refused.json()["detail"][0]["loc"] == ["body", field]
    assert "privileged" not in refused.text


def test_search_uses_the_tenants_approved_interpretations(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """LEX-012 review: the route passed no tenant, so with the ontology hop enabled (as in the
    example policy) every search was reported as degraded."""
    login(client, "atty@a.example")
    pipeline = client.app.state.container.search  # type: ignore[attr-defined]  # ASGI app type
    enabled = pipeline.config.model_copy(update={"ontology_hop": True})
    monkeypatch.setattr(pipeline, "_config", enabled)
    found = client.get("/api/search", params={"q": "evaluation documented"}).json()
    assert found["hits"]
    assert found["trace"]["failures"] == {}
