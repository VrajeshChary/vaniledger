import csv
import hmac
import json
import logging
import os
import re
from io import BytesIO, StringIO
from pathlib import Path
from tempfile import gettempdir
from time import perf_counter, time
from typing import Any
from uuid import uuid4

from flask import Flask, g, jsonify, render_template, request, send_file, session
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas
from werkzeug.exceptions import BadRequest

import ledger
import voice
from cloud_ledger import FirestoreLedger

SAMPLES = {
    "damage": {
        "invoice": "8812", "sku": "RICE-5KG", "batch": "402", "quantity": 4, "reason": "damage",
        "transcript": "Sharma Traders invoice 8812. Rice batch 402 ke 4 boxes toot gaye.",
    },
    "overflow": {
        "invoice": "8812", "sku": "RICE-5KG", "batch": "402", "quantity": 60, "reason": "damage",
        "transcript": "Sharma Traders invoice 8812. Rice batch 402 ke 60 boxes toot gaye.",
    },
    "shortage": {
        "invoice": "8840", "sku": "SOAP-CASE", "batch": "517", "quantity": 3, "reason": "shortage",
        "transcript": "Deccan Supplies invoice 8840. Three bath soap cases are missing from batch 517.",
    },
}

REVIEW_FIELDS = {"invoice": "invoice", "sku": "item", "batch": "batch",
                 "quantity": "quantity", "reason": "discrepancy"}


def amended_fields(claim, evidence):
    proposal = evidence.get("proposal")
    if evidence.get("source") != "gemini_audio" or not isinstance(proposal, dict):
        return []
    return [field for field in REVIEW_FIELDS if proposal.get(field) != claim[field]]


def money(paise):
    return f"INR {paise // 100:,}.{paise % 100:02}"


def mask_audit(value):
    serialized = json.dumps(value, ensure_ascii=False)
    serialized = re.sub(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}", "[email]", serialized)
    return re.sub(r"(?<!\w)(?:\+91[ -]?)?[6-9][0-9]{9}(?!\w)", "[phone]", serialized)


def note_pdf(entry):
    claim = entry["claim"]
    output = BytesIO()
    pdf = canvas.Canvas(output, pagesize=A4)
    width, height = A4
    pdf.setTitle("VaniLedger prototype debit note")
    pdf.setFillColor(colors.HexColor("#193c32"))
    pdf.rect(0, height - 135, width, 135, fill=1, stroke=0)
    pdf.setFillColor(colors.white)
    pdf.setFont("Helvetica-Bold", 30)
    pdf.drawString(48, height - 68, "Debit note")
    pdf.setFont("Helvetica", 12)
    pdf.drawString(49, height - 96, "VaniLedger  /  Prototype document")
    pdf.setFillColor(colors.HexColor("#193c32"))
    reason = {"damage": "Damaged delivery", "shortage": "Short shipment"}[claim["reason"]]
    rows = [
        ("Claim", entry["id"][:12].upper()), ("Confirmed (UTC)", entry["committed_at"]),
        ("Vendor", claim["vendor"]), ("Supplier invoice", claim["invoice"]),
        ("Item", claim["name"]), ("SKU / Batch", f'{claim["sku"]} / {claim["batch"]}'),
        ("Reason", reason), ("Affected units", str(claim["quantity"])),
        ("Unit value", money(claim["unit_price"])), ("Taxable adjustment", money(claim["subtotal"])),
        (f'Sample GST ({claim["gst_rate"]}%)', money(claim["gst_total"])), ("Total adjustment", money(claim["total"])),
    ]
    if claim.get("po_ref"):
        rows[4:4] = [("Purchase order", claim["po_ref"]), ("HSN (sample)", claim["hsn"])]
        rows[-1:-1] = [("Sample CGST / SGST", f'{money(claim["cgst"])} / {money(claim["sgst"])}')]
    for index, (label, value) in enumerate(rows):
        y = height - 180 - 31 * index
        pdf.setFont("Helvetica-Bold" if index == len(rows) - 1 else "Helvetica", 12)
        pdf.drawString(49, y, label)
        pdf.drawRightString(width - 49, y, value)
        pdf.setStrokeColor(colors.HexColor("#d7e0db"))
        pdf.line(49, y - 8, width - 49, y - 8)
    pdf.setFillColor(colors.HexColor("#53695f"))
    pdf.setFont("Helvetica", 10)
    evidence = entry.get("evidence", {})
    source = {"gemini_audio": "Gemini audio reviewed by a person", "sample": "Prepared example"}.get(
        evidence.get("source"), "Manually entered report"
    )
    pdf.drawString(49, 126, f"Report source: {source}")
    changes = [REVIEW_FIELDS[field] for field in amended_fields(claim, evidence)]
    if changes:
        pdf.drawString(49, 109, f'Supervisor corrections: {", ".join(changes)}')
    if evidence.get("photo_sha256"):
        pdf.setFont("Helvetica", 8)
        pdf.drawString(49, 97, f'Photo SHA-256: {evidence["photo_sha256"]}')
        pdf.setFont("Helvetica", 10)
    pdf.drawString(49, 83, "Synthetic purchase order. For prototype demonstration only.")
    pdf.save()
    output.seek(0)
    return output


def create_app(config=None):
    app = Flask(__name__)
    database_dir = Path(gettempdir()) / "vaniledger" if os.environ.get("VERCEL") else Path(app.instance_path)
    app.config.from_mapping(
        SECRET_KEY=os.environ.get("SESSION_SECRET") or uuid4().hex,
        DATABASE=os.environ.get("VANILEDGER_DB", str(database_dir / "ledger.sqlite3")),
        MAX_CONTENT_LENGTH=(4 * 1024 + 256 if os.environ.get("VERCEL") else 10 * 1024 + 576) * 1024,
        AUDIO_LIMIT=voice.MAX_AUDIO_BYTES if os.environ.get("VERCEL") else 10 * 1024 * 1024,
        PHOTO_LIMIT=192 * 1024 if os.environ.get("VERCEL") else voice.MAX_PHOTO_BYTES,
        MUTATION_API_KEY=os.environ.get("MUTATION_API_KEY"),
        VOICE_LIMIT=int(os.environ.get("VOICE_LIMIT", "12")),
        PUBLIC_ORIGIN=os.environ.get("PUBLIC_ORIGIN"),
        SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=os.environ.get("HTTPS_ONLY") == "1",
    )
    if config:
        app.config.update(config)
    if app.config["VOICE_LIMIT"] < 1:
        raise ValueError("VOICE_LIMIT must be a positive integer.")
    if os.environ.get("VANILEDGER_PRODUCTION") == "1" and len(os.environ.get("SESSION_SECRET", "")) < 32:
        raise ValueError("VANILEDGER_PRODUCTION requires SESSION_SECRET to contain at least 32 characters.")
    if os.environ.get("VERTEX_WORKLOAD_AUDIENCE") and not os.environ.get("VERTEX_PROJECT"):
        raise ValueError("Set VERTEX_PROJECT when VERTEX_WORKLOAD_AUDIENCE is configured.")
    app.logger.setLevel(logging.INFO)
    firestore_project = os.environ.get("FIRESTORE_PROJECT")
    storage: ledger.SQLiteLedger | FirestoreLedger
    if firestore_project:
        audience = os.environ.get("FIRESTORE_AUDIENCE")
        if os.environ.get("VERCEL") and not audience:
            raise ValueError("Set FIRESTORE_AUDIENCE for Vercel Firestore federation.")
        storage = FirestoreLedger(firestore_project, audience)
    else:
        path = app.config["DATABASE"]
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        storage = ledger.SQLiteLedger(path)

    def reviewer():
        if "reviewer" not in session:
            session["reviewer"] = uuid4().hex
        return session["reviewer"]

    @app.before_request
    def prepare_request():
        g.request_id = uuid4().hex
        g.started = perf_counter()
        if not request.path.startswith("/api/") or request.method not in {"POST", "PUT", "PATCH", "DELETE"}:
            return
        origin = request.headers.get("Origin")
        expected = app.config["PUBLIC_ORIGIN"] or request.host_url.rstrip("/")
        if origin and origin != expected:
            raise ledger.ClaimError("Submit the request from the VaniLedger workspace.", 403)
        key = app.config["MUTATION_API_KEY"]
        if key and not hmac.compare_digest(request.headers.get("X-VaniLedger-Key", "").encode(), key.encode()):
            raise ledger.ClaimError("An authorized API key is required.", 401)

    @app.after_request
    def record_request(response):
        response.headers["X-Request-Id"] = g.request_id
        if request.path.startswith("/api/") and request.method == "POST":
            details = getattr(g, "audit_details", {})
            event = {
                "id": g.request_id, "timestamp": ledger.timestamp(), "operation": request.endpoint or "unknown",
                "status": response.status_code, "elapsed_ms": round((perf_counter() - g.started) * 1000),
                "outcome": ("warning" if getattr(g, "audit_warning", False)
                            else "blocked" if response.status_code >= 400 else "accepted"),
                "flags": details.get("flags", []),
                "reason": getattr(g, "audit_reason", ""),
                "evidence": mask_audit(details)[:12000],
            }
            try:
                storage.record_audit(reviewer(), event)
            except Exception:  # noqa: BLE001 - An audit outage must not misreport a successful commit.
                app.logger.error(json.dumps({"event": "audit_write_failed", "request_id": g.request_id}))
            app.logger.info(json.dumps({k: v for k, v in event.items() if k != "evidence"}))
        return response

    @app.after_request
    def prevent_caching_reviewer_data(response):
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        if request.endpoint != "static":
            response.headers["Cache-Control"] = "private, no-store"
        return response

    @app.errorhandler(ledger.ClaimError)
    def claim_error(error):
        g.audit_reason = str(error)
        g.audit_warning = error.code == "duplicate_review"
        if error.code == "unknown_invoice":
            return jsonify(error=str(error), code=error.code, candidates=ledger.suggested_lines()), error.status
        return jsonify(error=str(error), code=error.code), error.status

    @app.errorhandler(BadRequest)
    @app.errorhandler(415)
    def invalid_request(_error):
        return claim_error(ledger.ClaimError("Send valid JSON or a supported audio upload.", 400))

    @app.errorhandler(413)
    def too_large(_error):
        return claim_error(ledger.ClaimError("The upload exceeds this deployment's size limit.", 413))

    @app.get("/")
    def index():
        reviewer()
        return render_template("index.html", live=voice.available(), audio_limit=app.config["AUDIO_LIMIT"],
                               photo_limit=app.config["PHOTO_LIMIT"])

    @app.get("/health")
    def health():
        return jsonify(ok=True, live_gemini_configured=voice.available(), gemini_provider=voice.provider_name(),
                       ledger_store="firestore" if firestore_project else "sqlite")

    @app.get("/api/orders")
    def orders():
        orders = [ledger.lookup_po(invoice)[0] for invoice in ledger.ORDERS]
        return jsonify([{**order, "claim_window": ledger.claim_window(order["issued_at"])} for order in orders])

    @app.get("/ready")
    def ready():
        try:
            storage.ready("readiness")
        except Exception:  # noqa: BLE001 - Readiness reports storage unavailable without exposing provider errors.
            return jsonify(ready=False, storage="unavailable", gemini_configured=voice.available()), 503
        live = voice.available()
        return jsonify(ready=live, storage="reachable", gemini_configured=live), 200 if live else 503

    @app.get("/api/samples/<name>")
    def sample(name):
        if name not in SAMPLES:
            raise ledger.ClaimError("Unknown sample.", 404)
        return jsonify(fields=SAMPLES[name])

    @app.post("/api/voice")
    def parse_voice():
        viewer = reviewer()
        audio_file = request.files.get("audio")
        if not audio_file:
            raise ledger.ClaimError("Choose a supported audio file or record from your microphone.")
        mime = voice.AUDIO_ALIASES.get(audio_file.mimetype, audio_file.mimetype)
        if mime not in voice.AUDIO_TYPES:
            raise ledger.ClaimError("Choose a supported audio file or record from your microphone.")
        limit = app.config["AUDIO_LIMIT"]
        audio = audio_file.read(limit + 1)
        if len(audio) > limit:
            raise ledger.ClaimError("The recording exceeds this deployment's size limit.", 413)
        if not audio:
            raise ledger.ClaimError("This recording is empty.")
        voice.check_audio(audio, mime)
        storage.consume_voice(viewer, int(time()) // 60, app.config["VOICE_LIMIT"])
        photo = request.files.get("photo")
        if photo:
            image = photo.read(app.config["PHOTO_LIMIT"] + 1)
            if len(image) > app.config["PHOTO_LIMIT"]:
                raise ledger.ClaimError("Resize the photo before uploading.", 413)
            signature = voice.PHOTO_TYPES.get(photo.mimetype)
            if not signature or not image.startswith(signature):
                raise ledger.ClaimError("Use a valid JPEG or PNG photo.")
            fields, evidence = voice.extract(audio, mime, (image, photo.mimetype))
        else:
            fields, evidence = voice.extract(audio, mime)
        g.audit_details = {key: evidence[key] for key in ("transcript", "raw_tool_call", "flags", "trace") if key in evidence}
        if evidence.get("flags"):
            raise ledger.ClaimError("The report contains instruction-like language. Record the receiving discrepancy again.", 422)
        if evidence.get("photo_status") == "unavailable":
            g.audit_details.setdefault("flags", []).append("photo_observation_unavailable")
            g.audit_warning = True
        if evidence.get("proposals") and any(not item["matched"] for item in evidence["proposals"]):
            g.audit_warning = True
        reference = uuid4().hex
        storage.store_audio(viewer, reference, evidence)
        return jsonify(fields=fields, audio_ref=reference, trace=evidence["trace"],
                       items=evidence.get("proposals", []), photo_observation=evidence.get("photo_observation", ""),
                       photo_status=evidence.get("photo_status"))

    @app.post("/api/drafts")
    def draft():
        body = request.get_json()
        if not isinstance(body, dict) or not isinstance(body.get("fields"), dict):
            raise ledger.ClaimError("Claim fields are required.")
        viewer = reviewer()
        evidence: dict[str, Any] = {"source": "manual"}
        sample_name = body.get("sample")
        if isinstance(sample_name, str) and sample_name in SAMPLES:
            evidence = {"source": "sample", "transcript": SAMPLES[sample_name]["transcript"]}
        audio_ref = body.get("audio_ref")
        if audio_ref is not None:
            if not isinstance(audio_ref, str) or not re.fullmatch(r"[0-9a-f]{32}", audio_ref):
                raise ledger.ClaimError("The audio reference is invalid.")
            evidence = storage.read_audio(viewer, audio_ref)
            if evidence is None:
                raise ledger.ClaimError("This audio report is unavailable in your session. Record a new report.", 404)
            if "item_index" in body:
                proposals = evidence.get("proposals", [])
                index = body["item_index"]
                if type(index) is not int or not 0 <= index < len(proposals):
                    raise ledger.ClaimError("Select one of the report items.")
                evidence = {**evidence, "proposal": proposals[index]["fields"]}
        invoice = body["fields"].get("invoice")
        g.audit_details = {"invoice": invoice[:40] if isinstance(invoice, str) else None, "source": evidence["source"]}
        result = storage.create_draft(viewer, body["fields"], evidence)
        result["claim_window"] = ledger.claim_window(result["issued_at"])
        if result["claim_window"]["state"] != "open":
            g.audit_details["flags"] = ["claim_window_" + result["claim_window"]["state"]]
            g.audit_warning = True
        result["source"] = evidence["source"]
        if evidence["source"] == "gemini_audio":
            result["amended_fields"] = amended_fields(result, evidence)
        return jsonify(result), 201

    @app.post("/api/claims")
    def commit():
        body = request.get_json()
        if not isinstance(body, dict) or not isinstance(body.get("draft_id"), str) or body.get("confirmed") is not True:
            raise ledger.ClaimError("Explicit confirmation is required.")
        claim_id = storage.commit(reviewer(), body["draft_id"], body.get("duplicate_override") is True)
        g.audit_details = {"claim_id": claim_id, "duplicate_override": body.get("duplicate_override") is True}
        return jsonify(id=claim_id, pdf_url=f"/api/claims/{claim_id}/debit-note.pdf")

    @app.get("/api/claims")
    def history():
        entries = storage.read_claims(reviewer())
        return jsonify([
            {**entry, "amended_fields": amended_fields(entry["claim"], entry["evidence"])}
            for entry in entries
        ])

    @app.get("/api/claims/<claim_id>/debit-note.pdf")
    def download_note(claim_id):
        entries = storage.read_claims(reviewer(), claim_id)
        if not entries:
            raise ledger.ClaimError("Claim not found in your ledger.", 404)
        try:
            pdf = note_pdf(entries[0])
        except Exception:  # noqa: BLE001 - Rendering failure leaves the committed claim downloadable as CSV.
            app.logger.error(json.dumps({"event": "pdf_failed", "request_id": g.request_id}))
            raise ledger.ClaimError("Claim is saved. Download the CSV now or retry the PDF.", 503) from None
        return send_file(pdf, mimetype="application/pdf", as_attachment=True,
                         download_name=f"VaniLedger-debit-note-{claim_id[:8]}.pdf")

    @app.get("/api/claims/<claim_id>/export.csv")
    def export_claim(claim_id):
        entries = storage.read_claims(reviewer(), claim_id)
        if not entries:
            raise ledger.ClaimError("Claim not found in your ledger.", 404)
        claim = entries[0]["claim"]
        out = StringIO(newline="")
        writer = csv.writer(out)
        writer.writerow(["Claim ID", "Invoice", "Purchase order", "Vendor", "SKU", "HSN", "Batch", "Quantity",
                         "Reason", "Taxable INR", "CGST INR", "SGST INR", "GST INR", "Total INR"])
        money_fields = ("subtotal", "cgst", "sgst", "gst_total", "total")
        amounts = [f"{claim[k] // 100}.{claim[k] % 100:02d}" if k in claim else "" for k in money_fields]
        writer.writerow([claim_id, claim["invoice"], claim.get("po_ref", ""), claim["vendor"], claim["sku"],
                         claim.get("hsn", ""), claim["batch"], claim["quantity"], claim["reason"], *amounts])
        return send_file(BytesIO(out.getvalue().encode("utf-8-sig")), mimetype="text/csv", as_attachment=True,
                         download_name=f"VaniLedger-{claim_id[:8]}.csv")

    @app.get("/api/audit")
    def audit():
        return jsonify(storage.read_audit(reviewer()))

    return app


app = create_app()

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", "8000")))
