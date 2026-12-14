"""What ``smoke_local.py`` checks over HTTP, through the web proxy of the throwaway stack."""

import time
from typing import Any

import httpx2 as httpx
from smoke_model import MockModel

BASE = "http://127.0.0.1:18080"
CSRF = {"X-LexGraph-CSRF": "1"}
PRIVILEGED = "zebra privileged phrase"  # must never appear in a log or an audit record
BRIEF = (
    f"Introduction. This synthetic brief holds a {PRIVILEGED}.\n\n"
    "An agency's evaluation must be adequately documented. See B-900010.\n\n"
    "Conclusion. The protest should be sustained, in this synthetic test document."
)
CANCEL_SECONDS = 10.0
REORDERING = (0x061C, 0x200F, 0x202B, 0x202D, 0x202E, 0x2067)  # invisible bidi controls


def expect(response: httpx.Response, status: int) -> Any:
    where = f"{response.request.method} {response.request.url}"
    assert response.status_code == status, f"{where}: {response.status_code} {response.text[:500]}"
    return response.json() if response.content else None


def login(http: httpx.Client, name: str, password: str, status: int = 200) -> None:
    body = {"email": f"{name}@smoke.example", "password": password}
    expect(http.post("/api/auth/login", json=body), status)


def check_page(http: httpx.Client) -> None:
    page = http.get("/")
    assert page.status_code == 200
    assert "default-src 'self'" in page.headers["content-security-policy"]


def check_authentication(http: httpx.Client, password: str) -> None:
    """Leaves the attorney signed in."""
    for path in ("/api/matters", "/api/search?q=evaluation", "/api/inbox", "/api/admin/audit"):
        expect(http.get(path), 401)
    login(http, "attorney", password + "x", status=401)
    login(http, "attorney", password)
    stolen = dict(http.cookies)
    forged = httpx.post(f"{BASE}/api/matters", json={"name": "x"}, cookies=stolen)
    expect(forged, 403)  # no CSRF header
    expect(http.post("/api/auth/logout"), 204)
    expect(httpx.get(f"{BASE}/api/matters", cookies=stolen), 401)  # the session is over
    login(http, "attorney", password)


def check_search(http: httpx.Client) -> None:
    result = expect(http.get("/api/search", params={"q": "evaluation documented"}), 200)
    assert result["hits"], "search returned nothing from the ingested fixtures"
    assert result["trace"]["failures"] == {}
    version = result["hits"][0]["version_id"]
    assert expect(http.get(f"/api/documents/{version}"), 200)["paragraphs"]
    expect(http.get("/api/search", params={"q": PRIVILEGED}), 200)


def check_text(http: httpx.Client) -> None:
    body = {"text": "See B-900010 and the unknown decision B-999999."}
    found = expect(http.post("/api/verification/check-text", json=body), 200)
    statuses = {c["raw"]: c["acceptable"] for c in found["citations"]}
    assert statuses["B-999999"] is False, statuses


def _raw(http: httpx.Client, path: str, body: str) -> httpx.Response:
    return http.post(path, content=body, headers={"content-type": "application/json"})


def check_invalid_input(http: httpx.Client) -> None:
    """NUL, lone surrogates, reordering characters, disguised files and oversized bodies."""
    matter = _matter(http, "Invalid input")
    runs = f"/api/matters/{matter}/runs"
    assert http.post("/api/matters", content=b"x" * (2 * 1024 * 1024 + 1)).status_code == 413
    for escape in ("\\u0000", "\\ud800"):
        bad = f'"{PRIVILEGED} {escape} more words"'
        brief = '{"title": "t", "classification": 0, "text": %s}' % bad  # noqa: UP031 - braces
        for path, body in [
            ("/api/matters", f'{{"name": {bad}}}'),
            (runs, f'{{"workflow_type": "research", "payload": {{"question": {bad}}}}}'),
            (runs, f'{{"workflow_type": "brief_verification", "payload": {brief}}}'),
        ]:
            refused = _raw(http, path, body)
            expect(refused, 422)
            assert PRIVILEGED not in refused.text
    uploads = [BRIEF + chr(code) + "100 - 200" for code in REORDERING]
    for text in [*uploads, "%PDF-1.7 " + BRIEF]:
        detail = expect(_start(http, matter, "brief_verification", _brief(text)), 422)["detail"]
        assert "quarantined" in detail
        expect(http.post("/api/verification/check-text", json={"text": text}), 422)
    assert expect(http.get(runs), 200) == []  # nothing refused was stored


def _matter(http: httpx.Client, name: str) -> str:
    return str(expect(http.post("/api/matters", json={"name": name}), 201)["matter_id"])


def _brief(text: str) -> dict[str, object]:
    return {"title": "Brief", "text": text, "classification": 0}


def _start(http: httpx.Client, matter: str, kind: str, payload: dict[str, Any]) -> httpx.Response:
    body = {"workflow_type": kind, "payload": payload}
    return http.post(f"/api/matters/{matter}/runs", json=body)


def _inputs(http: httpx.Client) -> dict[str, dict[str, Any]]:
    hits = expect(http.get("/api/search", params={"q": "evaluation documented"}), 200)["hits"]
    version = {"version_id": hits[0]["version_id"]}
    return {
        "research": {"question": f"Must an agency document its evaluation ({PRIVILEGED})?"},
        "brief_verification": _brief(BRIEF),
        "ontology_extraction": version,
        "document_summary": version,
        "assertion_verification": {"assertion": "The evaluation must be documented."},
    }


def _settled(http: httpx.Client, run_id: str, seconds: float) -> dict[str, Any]:
    deadline = time.monotonic() + seconds
    while True:
        detail: dict[str, Any] = expect(http.get(f"/api/runs/{run_id}"), 200)
        if detail["run"]["status"] not in ("pending", "running"):
            return detail
        assert time.monotonic() < deadline, f"run still {detail['run']['status']}"
        time.sleep(0.5)


def check_workflows(http: httpx.Client) -> str:
    """Every workflow runs in the worker container. The gated ones stop for an attorney, whose
    decision must name the exact output. Returns the matter."""
    matter = _matter(http, "Browser matter")
    for kind, payload in _inputs(http).items():
        run_id = expect(_start(http, matter, kind, payload), 202)["run_id"]
        detail = _settled(http, run_id, 120)
        assert detail["run"]["error"] is None, f"{kind}: {detail['run']['error']}"
        if kind != "ontology_extraction":  # stores provisional items, each reviewed on its own
            assert detail["run"]["status"] == "awaiting_approval", kind
            (gate,) = [g for g in detail["gates"] if g["status"] == "pending"]
            decision = {"approve": True, "subject_sha256": "0" * 64, "rationale": "Reviewed."}
            path = f"/api/gates/{gate['gate_id']}/decision"
            assert http.post(path, json=decision).status_code in (403, 409)  # another output
            expect(http.post(path, json=decision | {"subject_sha256": gate["subject_sha256"]}), 200)
            detail = _settled(http, run_id, 30)
        assert detail["run"]["status"] == "completed", kind
    return matter


def check_cancellation(http: httpx.Client, matter: str, model: MockModel) -> None:
    """Cancelling while the model is answering stops the run and closes the connection."""
    for kind, payload in _inputs(http).items():
        model.reset(hold=True)
        run_id = expect(_start(http, matter, kind, payload), 202)["run_id"]
        assert model.waiting.wait(30), f"{kind}: no model call arrived"
        expect(http.post(f"/api/runs/{run_id}/cancel"), 204)
        assert _settled(http, run_id, CANCEL_SECONDS)["run"]["status"] == "cancelled", kind
        assert model.abandoned.wait(CANCEL_SECONDS), f"{kind}: the model call stayed open"
    model.reset(hold=False)


def check_isolation(http: httpx.Client, matter: str, password: str) -> None:
    """A colleague outside the matter and another firm see and change nothing of it."""
    (run, *_rest) = expect(http.get(f"/api/matters/{matter}/runs"), 200)
    for name in ("colleague", "outsider"):
        with httpx.Client(base_url=BASE, headers=CSRF, timeout=30) as other:
            login(other, name, password)
            assert matter not in other.get("/api/matters").text
            refused = [
                other.get(f"/api/matters/{matter}/runs"),
                other.get(f"/api/runs/{run['run_id']}"),
                other.post(f"/api/runs/{run['run_id']}/cancel"),
                _start(other, matter, "research", {"question": "May I see this matter?"}),
            ]
            assert {r.status_code for r in refused} <= {403, 404}, [r.status_code for r in refused]
    expect(http.get("/api/admin/audit"), 403)  # an attorney is not an administrator


def check_audit(http: httpx.Client, password: str) -> None:
    login(http, "admin", password)
    entries = http.get("/api/admin/audit")
    actions = {e["action"] for e in expect(entries, 200)}
    assert {"security.denied", "workflow.cancel"} <= actions, actions
    assert PRIVILEGED not in entries.text
    expect(http.get("/api/admin/audit/limited-denials"), 200)
