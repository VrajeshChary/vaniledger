from concurrent.futures import ThreadPoolExecutor
from io import BytesIO

import pytest

from app import SAMPLES, create_app
import voice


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
    assert confirm(client, parsed.json["audio_ref"]).status_code == 404
    draft = client.post("/api/drafts", json=parsed.json)
    assert draft.status_code == 201
    assert client.get("/api/claims").json == []
    assert confirm(client, draft.json["draft_id"]).status_code == 200
    evidence = client.get("/api/claims").json[0]["evidence"]
    assert evidence["source"] == "gemini_audio" and len(evidence["audio_sha256"]) == 64
