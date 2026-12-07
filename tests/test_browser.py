import os
from threading import Thread

from playwright.sync_api import expect, sync_playwright
from werkzeug.serving import make_server

import voice
from app import SAMPLES, create_app


def test_review_states_exports_and_offline(tmp_path, monkeypatch):
    monkeypatch.setattr(voice, "available", lambda: True)

    def model(_contents, tool):
        args = {"invoice": "8812"} if tool == voice.LOOKUP else {
            "transcript": "Two cartons of oil and four boxes of rice are damaged.", "question": "",
            "items": [
                SAMPLES["damage"],
                {"item_hint": "oil", "quantity": 2, "reason": "damage"},
            ],
        }
        return {"role": "model", "parts": []}, {"args": args}

    monkeypatch.setattr(voice, "generate", model)
    app = create_app({"TESTING": True, "DATABASE": str(tmp_path / "browser.sqlite")})
    server = make_server("127.0.0.1", 0, app, threaded=True)
    worker = Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        with sync_playwright() as playwright:
            channel = os.getenv("PLAYWRIGHT_CHANNEL")
            browser = playwright.chromium.launch(channel=channel) if channel else playwright.chromium.launch()
            page = browser.new_page(viewport={"width": 390, "height": 844})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(f"http://127.0.0.1:{server.server_port}")
            expect(page.locator("#invoice option")).to_have_count(11)
            page.get_by_role("button", name="Run live audio example").click()
            page.get_by_role("button", name="Review item 2").click()
            expect(page.locator("#status")).to_have_class("status warn")
            page.get_by_role("button", name="8812 · Sunflower oil, 1 L · 215").click()
            page.get_by_role("button", name="Verify and review").click()
            expect(page.locator("#status")).to_have_class("status ok")
            page.get_by_role("button", name="Confirm and record claim").click()
            expect(page.locator("#count")).to_have_text("1 claim")
            with page.expect_download() as downloaded:
                page.get_by_role("link", name="Accounting CSV").click()
            assert "OIL-1L" in downloaded.value.path().read_text(encoding="utf-8-sig")
            page.get_by_role("button", name="Load quantity overflow").click()
            expect(page.locator("#quantity")).to_have_value("60")
            page.get_by_role("button", name="Verify and review").click()
            expect(page.locator("#status")).to_have_class("status error")
            page.get_by_text("Agent and guardrail trace").click()
            expect(page.get_by_text("draft · blocked · 422", exact=False)).to_be_visible()
            page.context.set_offline(True)
            expect(page.locator("#network-status")).to_be_visible()
            assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
            assert not errors
            browser.close()
    finally:
        server.shutdown()
        worker.join(timeout=5)
        server.server_close()
