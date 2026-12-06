import json
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from difflib import SequenceMatcher
from typing import TypedDict
from uuid import uuid4


class OrderLine(TypedDict):
    name: str
    batch: str
    ordered: int
    price: int
    gst: int


class Order(TypedDict):
    vendor: str
    lines: dict[str, OrderLine]


ORDERS: dict[str, Order] = {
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

for invoice, vendor, sku, name, batch, size, price, rate in (
    ("8841", "Kaveri Foods", "ATTA-5KG", "Wheat flour, 5 kg", "611", 42, 19500, 5),
    ("8842", "Narmada Wholesale", "TEA-500", "Tea, 500 g", "612", 18, 14200, 5),
    ("8843", "Mahalakshmi Supply", "MILK-1L", "Packaged milk, 1 L", "613", 24, 5800, 0),
    ("8844", "Godavari Traders", "CLEAN-CASE", "Floor cleaner case", "614", 21, 27500, 18),
    ("8845", "Konkan Distribution", "SALT-1KG", "Salt, 1 kg", "615", 52, 1700, 0),
    ("8846", "Vindhya Supply", "DAL-1KG", "Toor dal, 1 kg", "616", 34, 10300, 5),
    ("8847", "Krishna Foods", "PASTA-500", "Pasta, 500 g", "617", 28, 4950, 12),
    ("8848", "Malabar Wholesale", "TISSUE-CASE", "Tissue case", "618", 30, 39000, 18),
):
    ORDERS[invoice] = {"vendor": vendor, "lines": {
        sku: {"name": name, "batch": batch, "ordered": size, "price": price, "gst": rate},
    }}

HSN_BY_SKU = {
    "RICE-5KG": "1006", "OIL-1L": "1512", "SOAP-CASE": "3401", "ATTA-5KG": "1101",
    "TEA-500": "0902", "MILK-1L": "0401", "CLEAN-CASE": "3402", "SALT-1KG": "2501",
    "DAL-1KG": "0713", "PASTA-500": "1902", "TISSUE-CASE": "4818",
}


def invoice_metadata(invoice):
    day = 5 if invoice == "8812" else 4 if invoice == "8840" else 6
    return {"po_ref": f"SAMPLE-PO-{invoice}", "issued_at": f"2026-12-{day:02d}T09:30:00+05:30"}


class ClaimError(ValueError):
    def __init__(self, message, status=422, code=None):
        super().__init__(message)
        self.status = status
        self.code = code


def connect(path):
    db = sqlite3.connect(path, timeout=5)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    return db


@contextmanager
def connection(path):
    with closing(connect(path)) as db, db:
        yield db


def initialize(path):
    with connection(path) as db:
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version > 1:
            raise RuntimeError(f"Unsupported ledger schema version: {version}.")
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
            CREATE TABLE IF NOT EXISTS audit (
                id TEXT PRIMARY KEY, reviewer TEXT NOT NULL, payload TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS followup_claims (
                id TEXT PRIMARY KEY, reviewer TEXT NOT NULL, invoice TEXT NOT NULL,
                sku TEXT NOT NULL, draft_id TEXT NOT NULL UNIQUE REFERENCES drafts(id),
                committed_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS followup_line ON followup_claims(reviewer, invoice, sku);
            CREATE TABLE IF NOT EXISTS voice_limits (
                reviewer TEXT PRIMARY KEY, window INTEGER NOT NULL, used INTEGER NOT NULL
            );
            CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit
            BEGIN SELECT RAISE(ABORT, 'audit events are append-only'); END;
            CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit
            BEGIN SELECT RAISE(ABORT, 'audit events are append-only'); END;
            PRAGMA user_version = 1;
        """)


def timestamp():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def claim_window(issued_at, now=None):
    deadline = datetime.fromisoformat(issued_at) + timedelta(hours=48)
    remaining = int((deadline - (now or datetime.now(timezone.utc))).total_seconds())
    return {"deadline": deadline.isoformat(), "remaining_seconds": remaining,
            "state": "expired" if remaining <= 0 else "urgent" if remaining <= 12 * 3600 else "open"}


def verify_remaining(quantity, ordered, already_claimed, override):
    if quantity + already_claimed > ordered:
        raise ClaimError(f"Only {ordered - already_claimed} unclaimed units remain on this purchase-order line.",
                         409, "cumulative_limit")
    if already_claimed and not override:
        raise ClaimError("A claim for this invoice line is already in your ledger. Review before confirming an additional claim.",
                         409, "duplicate_review")


def lookup_po(invoice="", vendor=""):
    if invoice:
        order = ORDERS.get(invoice)
        selected: dict[str, Order] = {invoice: order} if order else {}
    elif vendor:
        normalized = vendor.strip().casefold()
        selected = {key: row for key, row in ORDERS.items() if normalized in row["vendor"].casefold()}
    else:
        selected = {}
    return [
        {
            "invoice": key, "vendor": row["vendor"],
            **invoice_metadata(key),
            "lines": [
                {"sku": sku, "name": line["name"], "batch": line["batch"], "ordered": line["ordered"]}
                for sku, line in row["lines"].items()
            ],
        }
        for key, row in selected.items()
    ]


def suggested_lines(invoice="", vendor="", item=""):
    """Rank up to four catalog choices without selecting a financial line."""
    query = " ".join(part.casefold().strip() for part in (vendor, item) if part).strip()
    candidates = []
    for order in (lookup_po(invoice) or [lookup_po(key)[0] for key in ORDERS]):
        for line in order["lines"]:
            names = (order["vendor"], line["name"], line["sku"], line["batch"])
            score = max((SequenceMatcher(None, query, name.casefold()).ratio() for name in names), default=0)
            if query and any(token in " ".join(names).casefold().split() for token in query.split()):
                score += 1
            candidates.append((score, {**line, "invoice": order["invoice"], "vendor": order["vendor"]}))
    return [row for _, row in sorted(candidates, key=lambda row: -row[0])[:4]]


def validate(fields):
    invoice, sku, batch = (fields.get(key) for key in ("invoice", "sku", "batch"))
    if not all(isinstance(value, str) for value in (invoice, sku, batch)):
        raise ClaimError("Confirm the invoice, item and batch before reviewing.")
    order = ORDERS.get(invoice)
    if not order:
        raise ClaimError("This invoice is missing from the sample purchase orders.", 422, "unknown_invoice")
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
    cgst = gst_total // 2
    return {
        "invoice": invoice, "vendor": order["vendor"], "sku": sku, "batch": batch,
        "name": line["name"], "quantity": quantity, "reason": reason,
        "ordered": line["ordered"], "unit_price": line["price"], "gst_rate": line["gst"],
        "subtotal": subtotal, "gst_total": gst_total, "total": subtotal + gst_total,
        "cgst": cgst, "sgst": gst_total - cgst, "hsn": HSN_BY_SKU.get(sku, ""),
        **invoice_metadata(invoice),
    }


def create_draft(path, reviewer, fields, evidence):
    draft = validate(fields)
    draft_id = uuid4().hex
    with connection(path) as db:
        db.execute(
            "INSERT INTO drafts VALUES (?, ?, ?, ?)",
            (draft_id, reviewer, json.dumps({"claim": draft, "evidence": evidence}), timestamp()),
        )
    return {**draft, "draft_id": draft_id}


def commit(path, reviewer, draft_id, override=False):
    with connection(path) as db:
        db.execute("BEGIN IMMEDIATE")
        draft_row = db.execute("SELECT payload FROM drafts WHERE id = ? AND reviewer = ?", (draft_id, reviewer)).fetchone()
        if not draft_row:
            raise ClaimError("This review has expired. Prepare another draft.", 404)
        claim = json.loads(draft_row["payload"]).get("claim")
        if not claim:
            raise ClaimError("Prepare and review a draft before confirming.", 404)
        existing = db.execute("""
            SELECT c.id, c.draft_id, d.payload FROM (
                SELECT * FROM claims UNION ALL SELECT * FROM followup_claims
            ) c JOIN drafts d ON d.id = c.draft_id
            WHERE c.reviewer = ? AND c.invoice = ? AND c.sku = ?
        """,
            (reviewer, claim["invoice"], claim["sku"])).fetchall()
        for entry in existing:
            if entry["draft_id"] == draft_id:
                return entry["id"]
        already_claimed = sum(json.loads(entry["payload"])["claim"]["quantity"] for entry in existing)
        verify_remaining(claim["quantity"], claim["ordered"], already_claimed, override)
        claim_id = uuid4().hex
        table = "followup_claims" if already_claimed else "claims"
        db.execute(
            f"INSERT INTO {table} VALUES (?, ?, ?, ?, ?, ?)",
            (claim_id, reviewer, claim["invoice"], claim["sku"], draft_id, timestamp()),
        )
        return claim_id


def read_claims(path, reviewer, claim_id=None):
    query = """
        SELECT c.id, c.committed_at, d.payload
        FROM (SELECT * FROM claims UNION ALL SELECT * FROM followup_claims) c JOIN drafts d ON d.id = c.draft_id
        WHERE c.reviewer = ?
    """
    arguments = [reviewer]
    if claim_id:
        query += " AND c.id = ?"
        arguments.append(claim_id)
    query += " ORDER BY c.committed_at DESC, c.id"
    with connection(path) as db:
        return [
            {"id": row["id"], "committed_at": row["committed_at"], **json.loads(row["payload"])}
            for row in db.execute(query, arguments)
        ]


class SQLiteLedger:
    def __init__(self, path):
        self.path = path
        initialize(path)

    def store_audio(self, reviewer, reference, evidence):
        with connection(self.path) as db:
            db.execute(
                "INSERT INTO drafts VALUES (?, ?, ?, ?)",
                (reference, reviewer, json.dumps({"evidence": evidence}), timestamp()),
            )

    def read_audio(self, reviewer, reference):
        with connection(self.path) as db:
            row = db.execute(
                "SELECT payload FROM drafts WHERE id = ? AND reviewer = ?", (reference, reviewer)
            ).fetchone()
        return json.loads(row["payload"])["evidence"] if row else None

    def create_draft(self, reviewer, fields, evidence):
        return create_draft(self.path, reviewer, fields, evidence)

    def commit(self, reviewer, draft_id, override=False):
        return commit(self.path, reviewer, draft_id, override)

    def read_claims(self, reviewer, claim_id=None):
        return read_claims(self.path, reviewer, claim_id)

    def ready(self, reviewer):
        with connection(self.path) as db:
            db.execute("SELECT 1 FROM claims LIMIT 1").fetchone()

    def record_audit(self, reviewer, event):
        with connection(self.path) as db:
            db.execute("INSERT INTO audit VALUES (?, ?, ?)", (event["id"], reviewer, json.dumps(event)))

    def consume_voice(self, reviewer, window, limit):
        with connection(self.path) as db:
            db.execute("BEGIN IMMEDIATE")
            current = db.execute("SELECT window, used FROM voice_limits WHERE reviewer=?", (reviewer,)).fetchone()
            used = current["used"] if current and current["window"] == window else 0
            if used >= limit:
                raise ClaimError("Voice limit reached. Retry shortly or enter the claim manually.", 429, "voice_limit")
            db.execute("INSERT OR REPLACE INTO voice_limits VALUES (?, ?, ?)", (reviewer, window, used + 1))

    def read_audit(self, reviewer):
        with connection(self.path) as db:
            rows = db.execute("SELECT payload FROM audit WHERE reviewer = ? ORDER BY rowid DESC LIMIT 50", (reviewer,))
            return [json.loads(row["payload"]) for row in rows]
