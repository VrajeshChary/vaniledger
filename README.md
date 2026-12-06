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

## Run locally

```console
python -m pip install -r requirements.txt
python app.py
```

Open http://127.0.0.1:8000. Start with **Load 4 damaged boxes**, choose **Verify and review**, then confirm the claim. The seeded invoice 8812 produces INR 500.00 taxable adjustment, INR 25.00 sample GST and INR 525.00 total. **Load quantity overflow** proposes 60 units against 50 ordered and should be blocked. A second draft for the same invoice line is rejected after a successful commit. Another browser profile gets a separate sample ledger.

## Enable native Gemini audio

Configure `VERTEX_PROJECT` and Application Default Credentials for Vertex AI. Optionally set `VERTEX_LOCATION` (default `global`) and `GEMINI_MODEL` (default `gemini-3.1-flash-lite`). Alternatively the server accepts a `GEMINI_API_KEY` for the Gemini Developer API. Keep credentials server-side. Restart the app, then use **Start recording** or upload audio. The app uses a read-only purchase-order tool followed by a claim proposal tool. A supervisor can fill missing fields before verification. Use synthetic audio in this demo. The audio is sent to Gemini and the prototype stores a hash and transcript for the draft.

On Vercel, set `VERTEX_WORKLOAD_AUDIENCE` to use the deployment's OIDC identity for Gemini Enterprise Agent Platform. The Google Cloud project needs active billing or credits, the Agent Platform API, and prediction permission for that identity. `/health` reports which provider is configured. The current public demo uses the Gemini Developer API.

## Ledger controls

Python checks invoice, SKU, batch, reason and quantity. Purchase-order prices and tax rates determine the amount in integer paise. An explicit confirmation commits the claim and references its original draft evidence in one SQLite transaction. Retrying the same draft returns the original claim. The demo supports one discrepancy per invoice line per reviewer session, one line per claim, and sample orders from a fixed catalog. The PDF uses synthetic tax data and is marked for demonstration. No ERP connection is configured.

Set `VANILEDGER_DB` to a writable SQLite path and `SESSION_SECRET` to a stable random value for a persistent single-instance deployment. Set `HTTPS_ONLY=1` when serving over HTTPS. For serverless deployment, set the database to a writable temporary path. An instance restart can reset the sample ledger on ephemeral hosting.

For Vercel, set `FIRESTORE_PROJECT` and `FIRESTORE_AUDIENCE` to use Cloud Firestore across function instances. The workload identity provider must accept the project's production Vercel OIDC subject, with Firestore access in the designated Google Cloud project. Vercel supplies a short-lived identity token. The browser receives only an opaque reviewer session cookie, and Firestore claims are scoped to that session. The demo uses the Gemini Developer API for audio separately from its Firestore identity.

The public browser sample under `docs/prototype` uses the same interface and exported purchase-order fixtures. Its alternate backend records sample claims only in the current browser tab. Run `python build_sample.py` after changing the shared interface or fixtures. The narrated reviewer demo shows the server-backed audio workflow.

## Tests

```console
python -m pip install pytest
python -m pytest -q
```

The GitHub verification workflow checks claim validation, audio evidence isolation, retries, PDF generation, and the generated browser sample on pushes and pull requests. For a production release, stage with `vercel deploy --prod --skip-domain`, check the staged deployment, and promote only after the checks pass. Re-run the reviewer walkthrough on the public domain after promotion. Use `vercel rollback` if the public smoke check fails.
