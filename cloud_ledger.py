from functools import lru_cache
import hashlib
import os
import re
from uuid import uuid4

from flask import request
from google.auth.identity_pool import Credentials, SubjectTokenSupplier
from google.cloud import firestore

from ledger import ClaimError, timestamp, validate


class VercelToken(SubjectTokenSupplier):
    def __init__(self, token):
        self.token = token

    def get_subject_token(self, context, auth_request):
        return self.token


@lru_cache(maxsize=2)
def firestore_client(project, audience, token):
    credentials = Credentials(
        audience=audience,
        subject_token_type="urn:ietf:params:oauth:token-type:jwt",
        token_url="https://sts.googleapis.com/v1/token",
        scopes=["https://www.googleapis.com/auth/datastore"],
        subject_token_supplier=VercelToken(token),
    )
    return firestore.Client(project=project, credentials=credentials)


class FirestoreLedger:
    def __init__(self, project, audience):
        self.project = project
        self.audience = audience

    def reviewer_document(self, reviewer):
        token = request.headers.get("X-Vercel-OIDC-Token") or os.environ.get("VERCEL_OIDC_TOKEN")
        if not token:
            raise ClaimError("Reviewer storage is unavailable. Please try again shortly.", 503)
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

    def commit(self, reviewer, draft_id):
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
            claim_id = hashlib.sha256(claim_key.encode()).hexdigest()[:32]
            claim_ref = document.collection("claims").document(claim_id)
            existing = claim_ref.get(transaction=transaction).to_dict()
            if existing:
                if existing["draft_id"] == draft_id:
                    return claim_id
                raise ClaimError("A claim for this invoice line is already in your ledger.", 409)
            transaction.create(claim_ref, {
                "claim": claim, "evidence": draft["evidence"],
                "draft_id": draft_id, "committed_at": timestamp(),
            })
            return claim_id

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
