const byId = (id) => document.getElementById(id);
const form = byId("claim-form");
const invoice = byId("invoice");
const line = byId("line");
const confirm = byId("confirm");
const download = byId("download");
const money = new Intl.NumberFormat("en-IN", { style: "currency", currency: "INR" });
let orders = [];
let draftId;
let source = {};
let revision = 0;

async function api(path, options) {
  if (globalThis.vaniSampleBackend) return globalThis.vaniSampleBackend.api(path, options);
  const response = await fetch(path, options);
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "The request could not be completed.");
  return data;
}

const post = (path, body) => api(path, {
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body),
});

function status(message, tone = "") {
  const region = byId("status");
  region.textContent = message;
  region.className = `status ${tone}`;
}

function clearReview() {
  revision += 1;
  draftId = undefined;
  byId("review-body").hidden = true;
  confirm.hidden = false;
  download.hidden = true;
}

function revealReview() {
  if (matchMedia("(max-width: 730px)").matches) byId("review-title").scrollIntoView({ block: "nearest" });
}

function showLines() {
  const selected = orders.find((order) => order.invoice === invoice.value);
  line.replaceChildren(new Option("Select item", ""));
  for (const item of selected?.lines || []) {
    line.add(new Option(`${item.name} · ${item.batch}`, item.sku));
  }
}

function populate(fields, reference, label) {
  clearReview();
  source = reference;
  invoice.value = fields.invoice ?? "";
  showLines();
  line.value = fields.sku ?? "";
  if (line.selectedIndex < 0) line.selectedIndex = 0;
  if (invoice.selectedIndex < 0) invoice.selectedIndex = 0;
  byId("quantity").value = fields.quantity ?? "";
  byId("reason").value = fields.reason ?? "";
  const transcript = byId("transcript");
  transcript.textContent = fields.transcript ? `${label}\n“${fields.transcript}”` : "";
  transcript.hidden = !fields.transcript;
  status(fields.question || "Check the fields, then select Verify and review.", fields.question ? "warn" : "");
}

form.addEventListener("change", (event) => {
  clearReview();
  if (event.target === invoice) showLines();
  status("Verify the updated fields to review this claim.");
});

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  clearReview();
  const submittedRevision = revision;
  const button = byId("review-button");
  button.disabled = true;
  const selected = orders.find((order) => order.invoice === invoice.value);
  const item = selected?.lines.find((record) => record.sku === line.value);
  try {
    const draft = await post("/api/drafts", {
      ...source,
      fields: {
        invoice: invoice.value, sku: line.value, batch: item?.batch,
        quantity: byId("quantity").valueAsNumber, reason: byId("reason").value,
      },
    });
    if (revision !== submittedRevision) return;
    draftId = draft.draft_id;
    status("Verified against the purchase order. Confirm to add it to the ledger.", "ok");
    byId("item-name").textContent = draft.name;
    byId("item-details").textContent = `Invoice ${draft.invoice} · Batch ${draft.batch} · ${draft.quantity} of ${draft.ordered} units`;
    const breakdown = [
      ["Taxable adjustment", draft.subtotal],
      [`GST (${draft.gst_rate}%)`, draft.gst_total],
      ["Total adjustment", draft.total],
    ];
    byId("breakdown").replaceChildren(...breakdown.map(([label, amount]) => {
      const row = document.createElement("div");
      const name = document.createElement("dt");
      const value = document.createElement("dd");
      name.textContent = label;
      value.textContent = money.format(amount / 100);
      row.append(name, value);
      return row;
    }));
    byId("review-body").hidden = false;
    revealReview();
  } catch (error) {
    if (revision === submittedRevision) {
      status(error.message, "error");
      revealReview();
    }
  } finally {
    button.disabled = false;
  }
});

confirm.addEventListener("click", async () => {
  const submittedRevision = revision;
  confirm.disabled = true;
  try {
    const result = await post("/api/claims", { draft_id: draftId, confirmed: true });
    if (revision === submittedRevision) {
      status("Confirmation recorded. Your debit note is ready.", "ok");
      confirm.hidden = true;
      download.href = result.pdf_url;
      download.hidden = false;
    }
    await refreshLedger();
  } catch (error) {
    if (revision === submittedRevision) status(error.message, "error");
  } finally {
    confirm.disabled = false;
  }
});

async function refreshLedger() {
  const entries = await api("/api/claims");
  byId("count").textContent = `${entries.length} ${entries.length === 1 ? "claim" : "claims"}`;
  byId("empty-ledger").hidden = entries.length > 0;
  byId("history").replaceChildren(...entries.map(({ id, claim }) => {
    const item = document.createElement("li");
    const label = document.createElement("span");
    const pdf = document.createElement("a");
    label.textContent = `${claim.invoice} · ${claim.quantity} × ${claim.name} · ${money.format(claim.total / 100)}`;
    pdf.href = globalThis.vaniSampleBackend?.pdfLink(id) || `/api/claims/${id}/debit-note.pdf`;
    if (globalThis.vaniSampleBackend) pdf.download = "VaniLedger-debit-note.pdf";
    pdf.textContent = "Debit note PDF";
    item.append(label, pdf);
    return item;
  }));
}

const ready = api("/api/orders").then((items) => {
  orders = items;
  for (const order of orders) invoice.add(new Option(`${order.invoice} · ${order.vendor}`, order.invoice));
});

if (globalThis.vaniSampleBackend) download.download = "VaniLedger-debit-note.pdf";
Promise.all([ready, refreshLedger()]).catch((error) => status(error.message, "error"));

document.querySelectorAll("[data-sample]").forEach((button) => button.addEventListener("click", async () => {
  try {
    await ready;
    const key = button.dataset.sample;
    const result = await api(`/api/samples/${key}`);
    populate(result.fields, { sample: key }, "Sample transcript");
  } catch (error) {
    status(error.message, "error");
  }
}));

async function sendAudio(file) {
  clearReview();
  status("Gemini is extracting the report and looking up the purchase order.");
  try {
    await ready;
    const body = new FormData();
    body.append("audio", file);
    const result = await api("/api/voice", { method: "POST", body });
    populate(result.fields, { audio_ref: result.audio_ref }, "Gemini transcript");
  } catch (error) {
    status(error.message, "error");
  }
}

const record = byId("record");
if (record) {
  let recorder;
  let timeout;
  byId("audio").addEventListener("change", (event) => {
    const file = event.target.files[0];
    if (file) sendAudio(file);
    event.target.value = "";
  });
  record.addEventListener("click", async () => {
    if (recorder?.state === "recording") {
      recorder.stop();
      return;
    }
    let stream;
    record.disabled = true;
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      recorder = new MediaRecorder(stream);
      const chunks = [];
      recorder.ondataavailable = (event) => chunks.push(event.data);
      recorder.onstop = () => {
        clearTimeout(timeout);
        stream.getTracks().forEach((track) => track.stop());
        record.textContent = "Start recording";
        const type = recorder.mimeType.split(";")[0];
        sendAudio(new File(chunks, "warehouse-voice-report", { type }));
      };
      recorder.start();
      record.textContent = "Stop recording";
      timeout = setTimeout(() => {
        if (recorder.state === "recording") recorder.stop();
      }, 30000);
    } catch {
      stream?.getTracks().forEach((track) => track.stop());
      status("Microphone unavailable. Upload an audio file or try the sample.", "warn");
    } finally {
      record.disabled = false;
    }
  });
}
