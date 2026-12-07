from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from types import SimpleNamespace

import pytest
import requests

from app import SAMPLES, create_app
import voice


@pytest.mark.parametrize("first", [503, 502, requests.ReadTimeout()])
def test_voice_recovers_from_transient_provider_failure(monkeypatch, first):
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    monkeypatch.delenv("VERTEX_PROJECT", raising=False)
    steps = iter([first, 200])
    delays = []

    def post(*_args, **kwargs):
        assert kwargs["timeout"] == (3, 10)
        result = next(steps)
        if isinstance(result, Exception):
            raise result
        return SimpleNamespace(ok=result == 200, status_code=result, json=lambda: {
            "candidates": [{"content": {"parts": [{"functionCall": {"name": "lookup_po", "args": {}}}]}}],
        })

    monkeypatch.setattr(voice.requests, "post", post)
    monkeypatch.setattr(voice, "sleep", delays.append)
    assert voice.generate([], voice.LOOKUP)[1]["name"] == "lookup_po"
    assert delays == [0.4]


@pytest.mark.parametrize(("status", "expected", "backoff"), [(503, 503, [0.4, 1.2]), (400, 502, [])])
def test_voice_stops_after_retry_limit_or_nonretryable_error(monkeypatch, status, expected, backoff):
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    monkeypatch.delenv("VERTEX_PROJECT", raising=False)
    calls = []
    delays = []

    def post(*_args, **_kwargs):
        calls.append(status)
        return SimpleNamespace(ok=False, status_code=status)

    monkeypatch.setattr(voice.requests, "post", post)
    monkeypatch.setattr(voice, "sleep", delays.append)
    with pytest.raises(voice.ClaimError) as error:
        voice.generate([], voice.LOOKUP)
    assert error.value.status == expected
    assert len(calls) == 1 + len(backoff)
    assert delays == backoff


@pytest.fixture
def app(tmp_path):
    return create_app({"TESTING": True, "DATABASE": str(tmp_path / "test.sqlite")})


def draft_case(client, name="damage", **overrides):
    return client.post("/api/drafts", json={"sample": name, "fields": {**SAMPLES[name], **overrides}})


def confirm(client, draft_id, approved=True):
    return client.post("/api/claims", json={"confirmed": approved, "draft_id": draft_id})


def test_review_confirmation_and_pdf(app):
    with app.test_client() as client:
        response = draft_case(client, total=1, gst_rate=0)
        assert response.status_code == 201
        draft = response.json
        assert (draft["subtotal"], draft["gst_total"], draft["total"]) == (50000, 2500, 52500)
        assert client.get("/api/claims").json == []
        assert confirm(client, draft["draft_id"], False).status_code == 422
        committed = confirm(client, draft["draft_id"])
        assert committed.status_code == 200
        assert confirm(client, draft["draft_id"]).json == committed.json
        assert len(client.get("/api/claims").json) == 1
        pdf = client.get(committed.json["pdf_url"])
        assert pdf.mimetype == "application/pdf"
        assert pdf.data.startswith(b"%PDF-")
        assert app.test_client().get(committed.json["pdf_url"]).status_code == 404
        assert confirm(client, draft_case(client).json["draft_id"]).status_code == 409


def test_reviewer_responses_cannot_be_cached(app):
    client = app.test_client()
    assert client.get("/").headers["Cache-Control"] == "private, no-store"
    assert client.get("/api/claims").headers["Cache-Control"] == "private, no-store"
    draft_id = draft_case(client).json["draft_id"]
    result = confirm(client, draft_id)
    assert result.headers["Cache-Control"] == "private, no-store"
    assert client.get(result.json["pdf_url"]).headers["Cache-Control"] == "private, no-store"


def test_short_shipment_uses_its_own_invoice_and_tax_rate(app):
    client = app.test_client()
    draft = draft_case(client, "shortage", gst_rate=5, unit_price=1).json
    assert draft["invoice"] == "8840" and draft["reason"] == "shortage"
    assert (draft["subtotal"], draft["gst_rate"], draft["gst_total"], draft["total"]) == (126000, 18, 22680, 148680)
    assert confirm(client, draft["draft_id"]).status_code == 200
    distinct = draft_case(client, "damage").json
    assert confirm(client, distinct["draft_id"]).status_code == 200
    assert len(client.get("/api/claims").json) == 2


@pytest.mark.parametrize("overrides", [
    {"quantity": 60}, {"quantity": 0}, {"quantity": True}, {"quantity": 3.5}, {"quantity": -4},
    {"invoice": "missing"}, {"batch": "wrong"}, {"sku": "wrong"}, {"reason": "approve refund"},
])
def test_invalid_intent_creates_no_claim(app, overrides):
    client = app.test_client()
    assert draft_case(client, **overrides).status_code == 422
    assert client.get("/api/claims").json == []


def test_concurrent_confirmation_is_idempotent(app):
    client = app.test_client()
    draft_id = draft_case(client).json["draft_id"]
    cookie = client.get_cookie("session")

    def send():
        worker = app.test_client()
        worker.set_cookie("session", cookie.value)
        return confirm(worker, draft_id).json

    with ThreadPoolExecutor(max_workers=4) as workers:
        responses = list(workers.map(lambda _: send(), range(8)))
    assert len({response["id"] for response in responses}) == 1
    assert len(client.get("/api/claims").json) == 1


def test_voice_tool_path_and_human_validation(app, monkeypatch):
    calls = []

    def stub(contents, tool):
        calls.append(tool["name"])
        if tool["name"] == "lookup_po":
            assert contents[0]["parts"][1]["inlineData"]["mimeType"] == "audio/wav"
            return {"role": "model", "parts": []}, {"args": {"invoice": "8812"}}
        result = contents[-1]["parts"][0]["functionResponse"]["response"]["orders"]
        assert result[0]["lines"][0]["ordered"] == 50
        return {}, {"args": {**SAMPLES["damage"], "question": ""}}

    monkeypatch.setattr(voice, "generate", stub)
    client = app.test_client()
    parsed = client.post("/api/voice", data={"audio": (BytesIO(b"test"), "voice.wav")})
    assert parsed.status_code == 200
    assert calls == ["lookup_po", "propose_claim"]
    assert parsed.json["trace"]["matched_line"] is True
    assert parsed.json["trace"]["purchase_orders"] == 1
    assert confirm(client, parsed.json["audio_ref"]).status_code == 404
    draft = client.post("/api/drafts", json=parsed.json)
    assert draft.status_code == 201
    assert client.get("/api/claims").json == []
    assert confirm(client, draft.json["draft_id"]).status_code == 200
    claim = client.get("/api/claims").json[0]
    assert claim["amended_fields"] == []
    evidence = claim["evidence"]
    assert evidence["source"] == "gemini_audio" and len(evidence["audio_sha256"]) == 64


def test_audio_evidence_is_scoped_and_preserves_earlier_report(app, monkeypatch):
    def extract(audio, mime):
        fields = {**SAMPLES["damage"], "transcript": audio.decode()}
        return fields, {"source": "gemini_audio", "proposal": fields, "trace": {}}

    monkeypatch.setattr(voice, "extract", extract)
    client = app.test_client()
    one = client.post("/api/voice", data={"audio": (BytesIO(b"first report"), "one.wav")}).json
    two = client.post("/api/voice", data={"audio": (BytesIO(b"second report"), "two.wav")}).json
    assert one["audio_ref"] != two["audio_ref"]
    response = app.test_client().post("/api/drafts", json=one)
    assert response.status_code == 404
    one["fields"]["quantity"] = 5
    draft = client.post("/api/drafts", json=one).json
    assert draft["amended_fields"] == ["quantity"]
    assert draft["total"] == 65625
    assert confirm(client, draft["draft_id"]).status_code == 200
    claim = client.get("/api/claims").json[0]
    assert claim["evidence"]["proposal"]["transcript"] == "first report"
    assert claim["evidence"]["proposal"]["quantity"] == 4
    assert claim["claim"]["quantity"] == 5
    assert claim["amended_fields"] == ["quantity"]


def test_invalid_audio_inputs_do_not_call_gemini(app, monkeypatch):
    monkeypatch.setattr(voice, "MAX_AUDIO_BYTES", 4)

    def unexpected(*_args):
        pytest.fail("invalid input reached Gemini")

    monkeypatch.setattr(voice, "extract", unexpected)
    client = app.test_client()
    assert client.post("/api/voice", data={"audio": (BytesIO(b"data"), "not-audio.pdf")}).status_code == 422
    assert client.post("/api/voice", data={"audio": (BytesIO(b"12345"), "report.wav")}).status_code == 413


def test_invalid_model_tool_arguments_return_reviewable_error(app, monkeypatch):
    monkeypatch.setattr(voice, "generate", lambda *_args: ({}, {"args": ["not structured"]}))
    response = app.test_client().post("/api/voice", data={"audio": (BytesIO(b"test"), "voice.wav")})
    assert response.status_code == 422
    assert "incomplete report" in response.json["error"]


def test_live_example_serves_the_audio_fixture(app, monkeypatch):
    monkeypatch.setattr(voice, "available", lambda: True)
    client = app.test_client()
    assert "Run live audio example" in client.get("/").get_data(as_text=True)
    clip = client.get("/static/receiving-report.mp3")
    assert clip.status_code == 200
    assert voice.AUDIO_ALIASES.get(clip.mimetype, clip.mimetype) == "audio/mpeg"
    assert len(clip.data) > 1000


def test_agent_platform_uses_workload_identity(app, monkeypatch):
    from types import SimpleNamespace
    import cloud_identity

    monkeypatch.setenv("VERTEX_PROJECT", "test-project")
    monkeypatch.setenv("VERTEX_LOCATION", "global")
    monkeypatch.setenv("VERTEX_WORKLOAD_AUDIENCE", "//example.test/provider")
    monkeypatch.setenv("GEMINI_API_KEY", "unused-in-this-test")
    credentials = SimpleNamespace(valid=True, token="mock-federated-token")

    def get_credentials(audience, token, scope):
        assert audience == "//example.test/provider"
        assert token == "mock-vercel-token"
        assert scope.endswith("/cloud-platform")
        return credentials

    def send(url, headers, timeout, json):
        assert url.startswith("https://aiplatform.googleapis.com/v1/projects/test-project/locations/global/")
        assert headers == {"Authorization": "Bearer mock-federated-token"}
        return SimpleNamespace(ok=True, json=lambda: {
            "candidates": [{"content": {"parts": [{"functionCall": {"name": "lookup_po", "args": {}}}]}}]
        })

    monkeypatch.setattr(cloud_identity, "workload_credentials", get_credentials)
    monkeypatch.setattr(voice.requests, "post", send)
    with app.test_request_context(headers={"X-Vercel-OIDC-Token": "mock-vercel-token"}):
        assert voice.provider_name() == "Gemini Enterprise Agent Platform"
        assert voice.generate([], voice.LOOKUP)[1]["name"] == "lookup_po"
