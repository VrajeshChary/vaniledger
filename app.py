from io import BytesIO
import os
from pathlib import Path
import re
from tempfile import gettempdir
from uuid import uuid4

from flask import Flask, jsonify, render_template, request, send_file, session
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

import ledger
import voice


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
        MAX_CONTENT_LENGTH=voice.MAX_AUDIO_BYTES + 64 * 1024,
        SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=os.environ.get("HTTPS_ONLY") == "1",
    )
    if config:
        app.config.update(config)
    firestore_project = os.environ.get("FIRESTORE_PROJECT")
    if firestore_project:
        from cloud_ledger import FirestoreLedger

        storage = FirestoreLedger(firestore_project, os.environ["FIRESTORE_AUDIENCE"])
    else:
        path = app.config["DATABASE"]
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        storage = ledger.SQLiteLedger(path)

    def reviewer():
        if "reviewer" not in session:
            session["reviewer"] = uuid4().hex
        return session["reviewer"]

    @app.after_request
    def prevent_caching_reviewer_data(response):
        if request.endpoint != "static":
            response.headers["Cache-Control"] = "private, no-store"
        return response

    @app.errorhandler(ledger.ClaimError)
    def claim_error(error):
        return jsonify(error=str(error)), error.status

    @app.errorhandler(413)
    def too_large(_error):
        return jsonify(error="Use an audio clip no larger than 4 MB."), 413

    @app.get("/")
    def index():
        reviewer()
        return render_template("index.html", live=voice.available())

    @app.get("/health")
    def health():
        return jsonify(ok=True, live_gemini_configured=voice.available(), gemini_provider=voice.provider_name(),
                       ledger_store="firestore" if firestore_project else "sqlite")

    @app.get("/api/orders")
    def orders():
        return jsonify([ledger.lookup_po(invoice)[0] for invoice in ledger.ORDERS])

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
        audio = audio_file.read(voice.MAX_AUDIO_BYTES + 1)
        if len(audio) > voice.MAX_AUDIO_BYTES:
            raise ledger.ClaimError("Use an audio clip no larger than 4 MB.", 413)
        if not audio:
            raise ledger.ClaimError("This recording is empty.")
        fields, evidence = voice.extract(audio, mime)
        reference = uuid4().hex
        storage.store_audio(viewer, reference, evidence)
        return jsonify(fields=fields, audio_ref=reference, trace=evidence["trace"])

    @app.post("/api/drafts")
    def draft():
        body = request.get_json()
        if not isinstance(body, dict) or not isinstance(body.get("fields"), dict):
            raise ledger.ClaimError("Claim fields are required.")
        viewer = reviewer()
        evidence = {"source": "manual"}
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
        result = storage.create_draft(viewer, body["fields"], evidence)
        result["source"] = evidence["source"]
        if evidence["source"] == "gemini_audio":
            result["amended_fields"] = amended_fields(result, evidence)
        return jsonify(result), 201

    @app.post("/api/claims")
    def commit():
        body = request.get_json()
        if not isinstance(body, dict) or not isinstance(body.get("draft_id"), str) or body.get("confirmed") is not True:
            raise ledger.ClaimError("Explicit confirmation is required.")
        claim_id = storage.commit(reviewer(), body["draft_id"])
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
        return send_file(note_pdf(entries[0]), mimetype="application/pdf", as_attachment=True,
                         download_name=f"VaniLedger-debit-note-{claim_id[:8]}.pdf")

    return app


app = create_app()

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", "8000")))
