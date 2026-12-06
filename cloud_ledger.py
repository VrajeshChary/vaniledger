import hashlib
import re
from functools import lru_cache
from uuid import uuid4

from google.auth.exceptions import GoogleAuthError
from google.cloud import firestore

from cloud_identity import request_token, workload_credentials
from ledger import ClaimError, timestamp, validate, verify_remaining


@lru_cache(maxsize=2)
def firestore_client(project, audience, token):
    credentials = workload_credentials(audience, token, "https://www.googleapis.com/auth/datastore")
    return firestore.Client(project=project, credentials=credentials)


class FirestoreLedger:
    def __init__(self, project, audience):
        self.project = project
        self.audience = audience

    def reviewer_document(self, reviewer):
        if not self.audience:
            client = firestore.Client(project=self.project)
            return client, client.collection("reviewers").document(reviewer)
        try:
            token = request_token()
        except GoogleAuthError:
            raise ClaimError("Reviewer storage is unavailable. Please try again shortly.", 503) from None
        client = firestore_client(self.project, self.audience, token)
        return client, client.collection("reviewers").document(reviewer)

    def store_audio(self, reviewer, reference, evidence):
        _, document = self.reviewer_document(reviewer)
        document.collection("audio").document(reference).create({"evidence": evidence})

    def read_audio(self, reviewer, reference):
        _, document = self.reviewer_document(reviewer)
        item = document.collection("audio").document(reference).get().to_dict()
        return item["evidence"] if item else None

    def create_draft(self, reviewer, fields, evidence):
        claim = validate(fields)
        draft_id = uuid4().hex
        _, document = self.reviewer_document(reviewer)
        document.collection("drafts").document(draft_id).create({
            "claim": claim, "evidence": evidence, "created_at": timestamp(),
        })
        return {**claim, "draft_id": draft_id}

    def commit(self, reviewer, draft_id, override=False):
        if not re.fullmatch(r"[0-9a-f]{32}", draft_id):
            raise ClaimError("This review has expired. Prepare another draft.", 404)
        client, document = self.reviewer_document(reviewer)
        draft_ref = document.collection("drafts").document(draft_id)

        @firestore.transactional
        def confirm(transaction):
            draft = draft_ref.get(transaction=transaction).to_dict()
            if not draft:
                raise ClaimError("This review has expired. Prepare another draft.", 404)
            claim = draft["claim"]
            claim_key = f"{reviewer}/{claim['invoice']}/{claim['sku']}"
            line_id = hashlib.sha256(claim_key.encode()).hexdigest()[:32]
            base_ref = document.collection("claims").document(line_id)
            base = base_ref.get(transaction=transaction).to_dict()
            followup_ref = document.collection("claims").document(draft_id)
            if base and base["draft_id"] == draft_id:
                return line_id
            if followup_ref.get(transaction=transaction).exists:
                return draft_id
            balance_ref = document.collection("line_balances").document(line_id)
            balance = balance_ref.get(transaction=transaction).to_dict()
            previous = balance["quantity"] if balance else base["claim"]["quantity"] if base else 0
            verify_remaining(claim["quantity"], claim["ordered"], previous, override)
            claim_ref = followup_ref if previous else base_ref
            transaction.set(balance_ref, {"quantity": previous + claim["quantity"]})
            transaction.create(claim_ref, {
                "claim": claim, "evidence": draft["evidence"],
                "draft_id": draft_id, "committed_at": timestamp(),
            })
            return claim_ref.id

        return confirm(client.transaction())

    def read_claims(self, reviewer, claim_id=None):
        _, document = self.reviewer_document(reviewer)
        claims = document.collection("claims")
        if claim_id:
            if not re.fullmatch(r"[0-9a-f]{32}", claim_id):
                return []
            snapshot = claims.document(claim_id).get()
            snapshots = [snapshot] if snapshot.exists else []
        else:
            snapshots = claims.order_by("committed_at", direction=firestore.Query.DESCENDING).stream()
        result = []
        for snapshot in snapshots:
            entry = snapshot.to_dict()
            result.append({
                "id": snapshot.id, "committed_at": entry["committed_at"],
                "claim": entry["claim"], "evidence": entry["evidence"],
            })
        return result

    def ready(self, reviewer):
        _, document = self.reviewer_document(reviewer)
        list(document.collection("claims").limit(1).stream(timeout=4))

    def record_audit(self, reviewer, event):
        _, document = self.reviewer_document(reviewer)
        document.collection("audit").document(event["id"]).create(event, timeout=4)

    def consume_voice(self, reviewer, window, limit):
        client, document = self.reviewer_document(reviewer)
        limit_ref = document.collection("limits").document("voice")

        @firestore.transactional
        def consume(transaction):
            current = limit_ref.get(transaction=transaction).to_dict() or {}
            used = current.get("used", 0) if current.get("window") == window else 0
            if used >= limit:
                raise ClaimError("Voice limit reached. Retry shortly or enter the claim manually.", 429, "voice_limit")
            transaction.set(limit_ref, {"window": window, "used": used + 1})

        consume(client.transaction())

    def read_audit(self, reviewer):
        _, document = self.reviewer_document(reviewer)
        events = document.collection("audit").order_by("timestamp", direction=firestore.Query.DESCENDING).limit(50)
        return [event.to_dict() for event in events.stream(timeout=4)]
