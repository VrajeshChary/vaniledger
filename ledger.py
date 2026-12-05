from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
import json
import sqlite3
from uuid import uuid4


ORDERS = {
    "8812": {
        "vendor": "Sharma Traders",
        "lines": {
            "RICE-5KG": {"name": "Sona Masoori rice, 5 kg", "batch": "402", "ordered": 50, "price": 12500, "gst": 5},
            "OIL-1L": {"name": "Sunflower oil, 1 L", "batch": "215", "ordered": 36, "price": 9600, "gst": 5},
        },
    },
    "8840": {
        "vendor": "Deccan Supplies",
        "lines": {
            "SOAP-CASE": {"name": "Bath soap case", "batch": "517", "ordered": 24, "price": 42000, "gst": 18},
        },
    },
}


class ClaimError(ValueError):
    def __init__(self, message, status=422):
        super().__init__(message)
        self.status = status


def connect(path):
    db = sqlite3.connect(path, timeout=5)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    return db


def initialize(path):
    with connect(path) as db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS drafts (
                id TEXT PRIMARY KEY, reviewer TEXT NOT NULL, payload TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS claims (
                id TEXT PRIMARY KEY, reviewer TEXT NOT NULL, invoice TEXT NOT NULL,
                sku TEXT NOT NULL, draft_id TEXT NOT NULL UNIQUE REFERENCES drafts(id),
                committed_at TEXT NOT NULL, UNIQUE(reviewer, invoice, sku)
            );
        """)


def timestamp():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def lookup_po(invoice="", vendor=""):
    if invoice:
        order = ORDERS.get(invoice)
        selected = {invoice: order} if order else {}
    elif vendor:
        normalized = vendor.strip().casefold()
        selected = {key: row for key, row in ORDERS.items() if normalized in row["vendor"].casefold()}
    else:
        selected = {}
    return [
        {
            "invoice": key, "vendor": row["vendor"],
            "lines": [
                {"sku": sku, "name": line["name"], "batch": line["batch"], "ordered": line["ordered"]}
                for sku, line in row["lines"].items()
            ],
        }
        for key, row in selected.items()
    ]


def validate(fields):
    invoice, sku, batch = (fields.get(key) for key in ("invoice", "sku", "batch"))
    if not all(isinstance(value, str) for value in (invoice, sku, batch)):
        raise ClaimError("Confirm the invoice, item and batch before reviewing.")
    order = ORDERS.get(invoice)
    if not order:
        raise ClaimError("This invoice is missing from the sample purchase orders.")
    line = order["lines"].get(sku)
    if not line or batch != line["batch"]:
        raise ClaimError("Select the matching purchase-order item and batch.")
    quantity, reason = fields.get("quantity"), fields.get("reason")
    if type(quantity) is not int or not 1 <= quantity <= line["ordered"]:
        raise ClaimError(f"Quantity must be a whole number from 1 to {line['ordered']}.")
    if reason not in ("damage", "shortage"):
        raise ClaimError("Choose damage or short shipment.")
    subtotal = line["price"] * quantity
    gst_total = int((Decimal(subtotal) * line["gst"] / 100).quantize(Decimal(1), ROUND_HALF_UP))
    return {
        "invoice": invoice, "vendor": order["vendor"], "sku": sku, "batch": batch,
        "name": line["name"], "quantity": quantity, "reason": reason,
        "ordered": line["ordered"], "unit_price": line["price"], "gst_rate": line["gst"],
        "subtotal": subtotal, "gst_total": gst_total, "total": subtotal + gst_total,
    }


def create_draft(path, reviewer, fields, evidence):
    draft = validate(fields)
    draft_id = uuid4().hex
    with connect(path) as db:
        db.execute(
            "INSERT INTO drafts VALUES (?, ?, ?, ?)",
            (draft_id, reviewer, json.dumps({"claim": draft, "evidence": evidence}), timestamp()),
        )
    return {**draft, "draft_id": draft_id}


def commit(path, reviewer, draft_id):
    with connect(path) as db:
        db.execute("BEGIN IMMEDIATE")
        draft_row = db.execute("SELECT payload FROM drafts WHERE id = ? AND reviewer = ?", (draft_id, reviewer)).fetchone()
        if not draft_row:
            raise ClaimError("This review has expired. Prepare another draft.", 404)
        claim = json.loads(draft_row["payload"]).get("claim")
        if not claim:
            raise ClaimError("Prepare and review a draft before confirming.", 404)
        existing = db.execute(
            "SELECT id, draft_id FROM claims WHERE reviewer = ? AND invoice = ? AND sku = ?",
            (reviewer, claim["invoice"], claim["sku"]),
        ).fetchone()
        if existing:
            if existing["draft_id"] == draft_id:
                return existing["id"]
            raise ClaimError("A claim for this invoice line is already in your ledger.", 409)
        claim_id = uuid4().hex
        db.execute(
            "INSERT INTO claims VALUES (?, ?, ?, ?, ?, ?)",
            (claim_id, reviewer, claim["invoice"], claim["sku"], draft_id, timestamp()),
        )
        return claim_id


def read_claims(path, reviewer, claim_id=None):
    query = """
        SELECT c.id, c.committed_at, d.payload
        FROM claims c JOIN drafts d ON d.id = c.draft_id
        WHERE c.reviewer = ?
    """
    arguments = [reviewer]
    if claim_id:
        query += " AND c.id = ?"
        arguments.append(claim_id)
    query += " ORDER BY c.committed_at DESC, c.id"
    with connect(path) as db:
        return [
            {"id": row["id"], "committed_at": row["committed_at"], **json.loads(row["payload"])}
            for row in db.execute(query, arguments)
        ]


class SQLiteLedger:
    def __init__(self, path):
        self.path = path
        initialize(path)

    def store_audio(self, reviewer, reference, evidence):
        with connect(self.path) as db:
            db.execute(
                "INSERT INTO drafts VALUES (?, ?, ?, ?)",
                (reference, reviewer, json.dumps({"evidence": evidence}), timestamp()),
            )

    def read_audio(self, reviewer, reference):
        with connect(self.path) as db:
            row = db.execute(
                "SELECT payload FROM drafts WHERE id = ? AND reviewer = ?", (reference, reviewer)
            ).fetchone()
        return json.loads(row["payload"])["evidence"] if row else None

    def create_draft(self, reviewer, fields, evidence):
        return create_draft(self.path, reviewer, fields, evidence)

    def commit(self, reviewer, draft_id):
        return commit(self.path, reviewer, draft_id)

    def read_claims(self, reviewer, claim_id=None):
        return read_claims(self.path, reviewer, claim_id)
