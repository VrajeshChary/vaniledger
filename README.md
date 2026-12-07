# VaniLedger

VaniLedger is a Build with Google Gemini prototype for wholesale receiving teams. A supervisor drafts a delivery discrepancy from speech or a sample transcript, checks it against a sample purchase order, and confirms the adjustment. The reviewer can then download a prototype debit note.

## Reviewer walkthrough

Open the [live workspace](https://vaniledger.vercel.app/) and select **Run live audio example**. The bundled synthetic recording reports four damaged boxes of rice from invoice 8812, batch 402. The app sends the clip through the same Gemini endpoint as microphone and file uploads. Open **Gemini tool activity** to see the model, results from the read-only order lookup, line match, and measured Gemini processing time for that request.

The [reviewer walkthrough](https://vrajeshchary.github.io/vaniledger/judge-walkthrough.html) shows the deployed audio and approval flow.

Verify the proposed adjustment, confirm it, and download the debit note. The expected total is INR 525.00. Reload to check that the approved claim persists in the current browser session. Select **Load quantity overflow** to verify that a 60-unit claim against a 50-unit order is blocked.

The player below the voice controls lets reviewers hear the original bundled recording. To see the correction trail, change the proposed quantity from four to five before verification. After approval, the ledger and downloaded debit note identify the quantity as supervisor-edited, and the total reflects the approved five units.

**Load short shipment** opens three missing soap cases on invoice 8840. The catalog uses an 18% sample tax rate for that item, giving an INR 1,486.80 adjustment. The two examples use different invoice lines and can coexist in one reviewer ledger.

## Why this workflow

[Oracle Warehouse Management Cloud](https://docs.oracle.com/en/cloud/saas/warehouse-management/26b/owmol/online-help.pdf#page=92) documents comparing received and shipped quantities. [Honeywell Voice](https://automation.honeywell.com/content/dam/honeywell-edam/sps/ppr/en-us/public/campaigns/distribution-center-solutions/documents/sps-ppr-Voice-Infographic.pdf#page=3) documents headset-guided receiving. VaniLedger focuses on the exception between those steps and supplier follow-up: a receiver describes damaged or missing stock in their own words, Gemini finds the sample purchase order, and a person approves the resulting adjustment with a record of any corrections.

The demo uses synthetic orders and a browser-scoped ledger. A warehouse pilot would measure time from first report to approved claim, the proportion of proposals that require correction, and how often purchase-order details are missing. The sample amounts demonstrate the workflow; they are not estimates of savings.

## Architecture

```mermaid
flowchart LR
    Capture[Browser audio and optional photo] --> Voice[Flask voice endpoint]
    Voice --> Gemini[Gemini proposal tools]
    Gemini --> PO[Read-only sample PO lookup]
    PO --> Gemini
    Gemini --> Review[Line-by-line supervisor review]
    Review --> Draft[Deterministic PO, quantity and pricing]
    Draft --> Approval[Explicit approval]
    Approval --> Ledger[(SQLite or Firestore transaction)]
    Ledger --> Export[Dispute PDF and accounting CSV]
    Voice --> Audit[(Append-only application audit)]
    Draft --> Audit
    Approval --> Audit
```

## Run locally

```console
python -m pip install -r requirements.txt
python app.py
```

Open http://127.0.0.1:8000. Start with **Load 4 damaged boxes**, choose **Verify and review**, then confirm the claim. The seeded invoice 8812 produces INR 500.00 taxable adjustment, INR 25.00 sample GST and INR 525.00 total. **Load quantity overflow** proposes 60 units against 50 ordered and should be blocked. Another browser profile gets a separate sample ledger.

### Docker, Railway and Cloud Run

From the repository root, run `docker compose up --build --wait` and open http://127.0.0.1:8080. Optionally copy `.env.example` to `.env` and set a Gemini credential. Compose uses a named SQLite volume. `docker compose down` preserves the volume. The Docker image runs Flask through Gunicorn as UID 10001 and serves both the UI and API from the same origin.

Railway detects `railway.toml`. Attach a volume at `/data` for SQLite in a single replica, or configure Firestore for shared durable state. Set `SESSION_SECRET`, `VANILEDGER_PRODUCTION=1`, `HTTPS_ONLY=1`, `PUBLIC_ORIGIN` and the Gemini provider settings in Railway variables.

For Cloud Run, build the image with the repository Dockerfile, and deploy it with an assigned runtime service account and Secret Manager references for the session secret and any Developer API credential. Configure `FIRESTORE_PROJECT` and give the runtime account access to the designated Firestore database. The runtime uses Application Default Credentials. Set `VERTEX_PROJECT` for Agent Platform and grant the runtime account model prediction access in that project. Set `PUBLIC_ORIGIN` to the deployed URL and `HTTPS_ONLY=1`. Run the smoke checks on a candidate revision before shifting traffic. SQLite on a Cloud Run instance is ephemeral, so use Firestore when retaining claims.

## Enable native Gemini audio

Configure `VERTEX_PROJECT` and Application Default Credentials for Vertex AI. Optionally set `VERTEX_LOCATION` (default `global`) and `GEMINI_MODEL` (default `gemini-3.1-flash-lite`). Alternatively the server accepts a `GEMINI_API_KEY` for the Gemini Developer API. Keep credentials server-side. Restart the app, then use **Start recording** or upload audio. The app uses a read-only purchase-order tool followed by a claim proposal tool. A supervisor can fill missing fields before verification. Use synthetic audio in this demo. The audio is sent to Gemini and the prototype stores a hash and transcript for the draft.

On Vercel, set `VERTEX_WORKLOAD_AUDIENCE` to use the deployment's OIDC identity for Gemini Enterprise Agent Platform. The Google Cloud project needs active billing or credits, the Agent Platform API, and prediction permission for that identity. `/health` reports which provider is configured. The current public demo uses the Gemini Developer API.

## Ledger controls

Python checks invoice, SKU, batch, reason and quantity. Purchase-order prices and tax rates determine the amount in integer paise. An explicit confirmation commits the claim and references its original draft evidence. Retrying the same draft returns the original claim. A distinct draft for an already claimed invoice line requires an explicit second confirmation. Both storage adapters serialize the cumulative quantity check and commit. The demo scopes the ledger to a reviewer session and stores one line per claim. The ten sample orders use a fixed catalog and a sample 48-hour window.

The commercial dispute PDF includes PO reference, SKU, example HSN and a sample intrastate GST split. CBIC describes the supplier credit-note process for deficient goods. The PDF is for prototype demonstration and supplier follow-up only. The accounting CSV is a mapping source for an ERP import. Configure ledger names, tax accounts and import settings in the target system before posting real transactions. The WhatsApp button prepares message text for the person to review and send. [CBIC sectoral FAQ](https://cbic-gst.gov.in/hindi/sectoral-faq.html)

Set `VANILEDGER_DB` to a writable SQLite path and `SESSION_SECRET` to a stable random value for a persistent single-instance deployment. Set `HTTPS_ONLY=1` when serving over HTTPS. For serverless deployment, set the database to a writable temporary path. An instance restart can reset the sample ledger on ephemeral hosting.

For Vercel, set `FIRESTORE_PROJECT` and `FIRESTORE_AUDIENCE` to use Cloud Firestore across function instances. The workload identity provider must accept the project's production Vercel OIDC subject, with Firestore access in the designated Google Cloud project. Vercel supplies a short-lived identity token. The browser receives only an opaque reviewer session cookie, and Firestore claims are scoped to that session. The demo uses the Gemini Developer API for audio separately from its Firestore identity.

The public browser sample under `docs/prototype` uses the same interface and exported purchase-order fixtures. Its alternate backend records sample claims only in the current browser tab. Run `python build_sample.py` after changing the shared interface or fixtures. The narrated reviewer demo shows the server-backed audio workflow.

## API and operational checks

| Route | Contract |
| --- | --- |
| `GET /health` | Liveness and configured model provider and ledger adapter |
| `GET /ready` | Checks storage reachability and model configuration; a live smoke test verifies inference |
| `GET /api/orders` | Sample purchase orders with claim-window status |
| `POST /api/voice` | Multipart audio and optional photo. Returns a session-scoped reference, transcript and proposed line choices |
| `POST /api/drafts` | Validates `fields` and optional `audio_ref` and `item_index`; creates a draft |
| `POST /api/claims` | Requires `draft_id` and `confirmed: true`; use `duplicate_override: true` after reviewing a duplicate warning |
| `GET /api/claims` | Committed claims for the current reviewer |
| `GET /api/claims/<id>/debit-note.pdf` | Downloadable commercial dispute note |
| `GET /api/claims/<id>/export.csv` | UTF-8 accounting CSV |
| `GET /api/audit` | Last 50 application audit events for the current reviewer |

Voice requests check the declared media type and file signature. PCM WAV silence is rejected locally; compressed audio still relies on the provider to produce a usable transcript. The photo is evidence for a model observation, and its hash identifies the uploaded bytes. It does not establish damage, liability, or the claimed quantity. Vercel uses a 4 MiB audio limit plus a smaller photo allowance; the container accepts up to 10 MiB of audio. Voice limits are enforced per reviewer session. A shared identity or edge quota is required for open-internet abuse resistance. Browser writes validate the Origin when one is sent. Setting `MUTATION_API_KEY` makes writes API-key-only; the public reviewer UI does not send a key.

Each application-handled POST produces a correlation ID and an audit event with status, flags and bounded evidence. Voice events capture the model tool arguments and mask recognized phone and email patterns. Claim evidence can still include a source transcript, so use synthetic recordings in public environments. App-level audit records have no edit endpoint. SQLite rejects updates and deletes with triggers; Firestore uses create-only writes in the app. Audit-write failures produce an operational log and do not undo a committed claim. A separately administered retention policy is required for regulatory immutability.

## Demo runbook

1. Run the bundled audio and inspect the Gemini tool activity. Verify four boxes of rice for INR 525.00.
2. Open **Live demo test clips** and choose **Two items**. Verify and approve each item separately. The other clips exercise ambiguous matching, instruction-like language, and quantity overflow through the same Gemini path.
3. For a distinct draft on an already claimed line, the first approval shows a duplicate warning. Review the remaining quantity before explicitly approving the follow-up.
4. Download the note and accounting CSV. Open **Agent and guardrail trace** to inspect outcomes and correlation IDs.

| Edge case | Control |
| --- | --- |
| Wrong invoice, SKU or batch | Reject or offer catalog suggestions for explicit selection |
| Negative, zero, fractional, boolean or oversized quantity | Deterministic draft validation |
| Concurrent follow-ups | Atomic cumulative quantity limit |
| Model-supplied price, tax or approval | Server catalog and separate human confirmation |
| Unreadable or silent WAV, wrong media signature, oversized upload | Reject before inference |
| Provider rate limit or timeout | Bounded retries for 429 and transient gateway errors; manual review remains available |
| PDF failure after commit | Keep the committed claim and offer CSV or PDF retry |

## Tests

```console
python -m pip install -r requirements-dev.txt
python -m playwright install chromium
python -m pytest -q
python scripts/run_benchmark.py
ruff check .
mypy --ignore-missing-imports --check-untyped-defs app.py ledger.py voice.py cloud_ledger.py cloud_identity.py
```

The GitHub verification workflow checks claim validation, audio evidence isolation, retries, PDF generation, and the generated browser sample on pushes and pull requests. For a production release, stage with `vercel deploy --prod --skip-domain`, check the staged deployment, and promote only after the checks pass. Re-run the reviewer walkthrough on the public domain after promotion. Use `vercel rollback` if the public smoke check fails.
