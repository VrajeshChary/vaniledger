const byId = (id) => document.getElementById(id);
const form = byId("claim-form");
const invoice = byId("invoice");
const line = byId("line");
const confirm = byId("confirm");
const verify = byId("review-button");
const download = byId("download");
const money = new Intl.NumberFormat("en-IN", { style: "currency", currency: "INR" });
const sourceLabels = { gemini_audio: "Gemini audio", sample: "Prepared example", manual: "Manual entry" };
const amendmentLabels = { invoice: "invoice", sku: "item", batch: "batch", quantity: "quantity", reason: "discrepancy" };
let orders = [];
let draftId;
let source = {};
let revision = 0;
let overridePending = false;
let activeReport = null;
let inputPending = 0;
let reviewPending = false;

function updateVerifyButton() {
  verify.disabled = inputPending > 0 || reviewPending;
}

function describeCorrections(fields) {
  const labels = fields?.map((field) => amendmentLabels[field]).filter(Boolean);
  return labels?.length ? `Edited in review: ${labels.join(", ")}` : "";
}

async function api(path, options) {
  if (globalThis.vaniSampleBackend) return globalThis.vaniSampleBackend.api(path, options);
  const response = await fetch(path, options);
  const data = await response.json().catch(() => null);
  if (!response.ok || data === null) {
    const error = new Error(data?.error || "The request could not be completed. Try again.");
    error.code = data?.code;
    error.candidates = data?.candidates;
    throw error;
  }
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
  overridePending = false;
  confirm.textContent = "Confirm and record claim";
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
  const window = selected?.claim_window;
  const notice = byId("claim-window");
  notice.hidden = !window;
  if (window) {
    const hours = Math.ceil(Math.abs(window.remaining_seconds) / 3600);
    notice.textContent = window.state === "expired" ? `Sample claim window expired ${hours} h ago.`
      : `${hours} h left in the sample vendor claim window.`;
    notice.className = window.state === "open" ? "status" : "status warn";
  }
}

function choices(element, records, label, select) {
  element.replaceChildren(...records.map((record, index) => {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = label(record, index);
    button.addEventListener("click", () => select(record, index));
    return button;
  }));
  element.hidden = !records.length;
}

function showReportItem(item, index) {
  const { fields, audio_ref, trace } = activeReport;
  const proposal = { transcript: fields.transcript, ...item.fields };
  if (!item.matched) proposal.question = "Select the matching purchase-order line before verifying.";
  populate(proposal, { audio_ref, item_index: index }, "Gemini transcript", trace);
  showCandidateLines(item.candidates);
}

function showCandidateLines(candidates) {
  choices(byId("candidate-lines"), candidates, row => `${row.invoice} · ${row.name} · ${row.batch}`, row => {
    invoice.value = row.invoice;
    showLines();
    line.value = row.sku;
    clearReview();
    status("Candidate selected. Check the quantity and discrepancy before verifying.");
  });
}

function populate(fields, reference, label, trace) {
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
  const evidence = byId("voice-trace");
  evidence.hidden = !trace;
  evidence.open = Boolean(trace);
  if (trace) {
    byId("trace-model").textContent = [trace.model, trace.provider].filter(Boolean).join(" · ");
    byId("trace-orders").textContent = `${trace.purchase_orders} found`;
    byId("trace-match").textContent = trace.matched_line ? "Matched" : "Needs selection";
    byId("trace-time").textContent = `${(trace.elapsed_ms / 1000).toFixed(1)} s`;
  }
  status(fields.question || "Check the fields, then select Verify and review.", fields.question ? "warn" : "");
}

form.addEventListener("change", (event) => {
  clearReview();
  if (event.target === invoice) showLines();
  status("Verify the updated fields to review this claim.");
});
byId("quantity").addEventListener("input", () => {
  clearReview();
  status("Verify the updated fields to review this claim.");
});

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (inputPending || reviewPending) return;
  clearReview();
  const submittedRevision = revision;
  reviewPending = true;
  updateVerifyButton();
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
    const sourceLine = byId("claim-source");
    sourceLine.textContent = [sourceLabels[draft.source], describeCorrections(draft.amended_fields)]
      .filter(Boolean).join(" · ");
    sourceLine.hidden = !sourceLine.textContent;
    byId("review-body").hidden = false;
    revealReview();
  } catch (error) {
    if (revision === submittedRevision) {
      status(error.message, "error");
      if (error.candidates) showCandidateLines(error.candidates);
      revealReview();
    }
  } finally {
    reviewPending = false;
    updateVerifyButton();
    void refreshAudit();
  }
});

confirm.addEventListener("click", async () => {
  const submittedRevision = revision;
  confirm.disabled = true;
  try {
    const result = await post("/api/claims", { draft_id: draftId, confirmed: true, duplicate_override: overridePending });
    if (revision === submittedRevision) {
      status("Confirmation recorded. Your debit note is ready.", "ok");
      confirm.hidden = true;
      download.href = result.pdf_url;
      download.hidden = false;
    }
    await refreshLedger().catch(() => {
      if (revision === submittedRevision) {
        status("Claim recorded and PDF ready. Reload to refresh the ledger.", "warn");
      }
    });
  } catch (error) {
    if (revision === submittedRevision) {
      overridePending = error.code === "duplicate_review";
      confirm.textContent = overridePending ? "Approve additional claim" : "Confirm and record claim";
      status(error.message, overridePending ? "warn" : "error");
    }
  } finally {
    confirm.disabled = false;
    void refreshAudit();
  }
});

async function refreshLedger() {
  const entries = await api("/api/claims");
  byId("count").textContent = `${entries.length} ${entries.length === 1 ? "claim" : "claims"}`;
  byId("empty-ledger").hidden = entries.length > 0;
  byId("history").replaceChildren(...entries.map(({ id, claim, evidence, amended_fields }) => {
    const item = document.createElement("li");
    const description = document.createElement("div");
    const label = document.createElement("span");
    const pdf = document.createElement("a");
    label.textContent = `${claim.invoice} · ${claim.quantity} × ${claim.name} · ${money.format(claim.total / 100)}`;
    pdf.href = globalThis.vaniSampleBackend?.pdfLink(id) || `/api/claims/${id}/debit-note.pdf`;
    if (globalThis.vaniSampleBackend) pdf.download = "VaniLedger-debit-note.pdf";
    pdf.textContent = "Debit note PDF";
    description.append(label);
    if (evidence?.source) {
      const origin = document.createElement("small");
      origin.textContent = [sourceLabels[evidence.source] || "Receiving report", describeCorrections(amended_fields)]
        .filter(Boolean).join(" · ");
      description.append(origin);
    }
    const links = document.createElement("div");
    links.className = "claim-links";
    links.append(pdf);
    if (!globalThis.vaniSampleBackend) {
      const csv = document.createElement("a");
      csv.href = `/api/claims/${id}/export.csv`;
      csv.textContent = "Accounting CSV";
      const share = document.createElement("a");
      const summary = `Please review invoice ${claim.invoice}, batch ${claim.batch}: ${claim.quantity} × ${claim.name}, ${claim.reason}, ${money.format(claim.total / 100)}. Claim ${id.slice(0, 12)}.`;
      share.href = `https://wa.me/?text=${encodeURIComponent(summary)}`;
      share.target = "_blank";
      share.rel = "noopener noreferrer";
      share.textContent = "Draft WhatsApp message";
      links.append(csv, share);
    }
    item.append(description, links);
    return item;
  }));
}

const ready = api("/api/orders").then((items) => {
  orders = items;
  for (const order of orders) {
    invoice.add(new Option(`${order.invoice} · ${order.vendor}`, order.invoice));
    const entry = document.createElement("li");
    entry.textContent = `${order.invoice} · ${order.vendor} · ${order.lines.map(line => line.name).join(", ")}`;
    byId("order-list").append(entry);
  }
});

if (globalThis.vaniSampleBackend) download.download = "VaniLedger-debit-note.pdf";
Promise.all([ready, refreshLedger()]).catch((error) => status(error.message, "error"));
function showConnection() {
  byId("network-status").hidden = navigator.onLine;
}
for (const event of ["online", "offline"]) addEventListener(event, showConnection);
showConnection();

const auditPanel = byId("audit-panel");
async function refreshAudit() {
  if (!auditPanel?.open) return;
  const list = byId("audit-list");
  try {
    const events = await api("/api/audit");
    list.replaceChildren(...events.map(event => {
      const item = document.createElement("li");
      const detail = document.createElement("details");
      const label = document.createElement("summary");
      const evidence = document.createElement("pre");
      label.textContent = `${event.operation} · ${event.outcome} · ${event.status} · ${event.elapsed_ms} ms`;
      evidence.textContent = `${event.timestamp} · ${event.id}\n${event.reason}\n${event.evidence}`;
      detail.append(label, evidence);
      item.append(detail);
      return item;
    }));
  } catch (error) {
    list.textContent = error.message;
  }
}
auditPanel?.addEventListener("toggle", refreshAudit);

document.querySelectorAll("[data-sample]").forEach((button) => button.addEventListener("click", async () => {
  clearReview();
  const requested = revision;
  inputPending += 1;
  updateVerifyButton();
  try {
    await ready;
    const key = button.dataset.sample;
    const result = await api(`/api/samples/${key}`);
    if (revision === requested) {
      for (const id of ["report-items", "candidate-lines", "photo-observation"]) byId(id).hidden = true;
      populate(result.fields, { sample: key }, "Sample transcript");
    }
  } catch (error) {
    if (revision === requested) status(error.message, "error");
  } finally {
    inputPending -= 1;
    updateVerifyButton();
  }
}));

async function sendAudio(load, expectedRevision = revision) {
  if (revision !== expectedRevision) return;
  clearReview();
  for (const id of ["report-items", "candidate-lines", "photo-observation"]) byId(id).hidden = true;
  const requested = revision;
  inputPending += 1;
  updateVerifyButton();
  status("Gemini is extracting the report and looking up the purchase order.");
  try {
    const [, file] = await Promise.all([ready, load()]);
    if (revision !== requested) return;
    if (file.size > Number(byId("audio").dataset.limit)) throw new Error("The recording is too large for this deployment.");
    const body = new FormData();
    body.append("audio", file);
    const photo = byId("photo").files[0];
    if (photo) {
      if (photo.size > Number(byId("photo").dataset.limit)) throw new Error("Resize the photo before uploading.");
      body.append("photo", photo);
    }
    const result = await api("/api/voice", { method: "POST", body });
    if (revision !== requested) return;
    activeReport = result;
    const photoNote = byId("photo-observation");
    photoNote.textContent = result.photo_observation ? `Gemini photo observation: ${result.photo_observation}`
      : result.photo_status === "unavailable" ? "Photo recorded. Automated observation was unavailable." : "";
    photoNote.hidden = !photoNote.textContent;
    choices(byId("report-items"), result.items.length > 1 ? result.items : [],
      (row, index) => `Review item ${index + 1}${row.fields.sku ? " · " + row.fields.sku : ""}`,
      (_, index) => showReportItem(result.items[index], index));
    if (result.items.length) showReportItem(result.items[0], 0);
    else populate(result.fields, { audio_ref: result.audio_ref }, "Gemini transcript", result.trace);
    revealReview();
  } catch (error) {
    if (revision === requested) {
      status(error.message, "error");
      revealReview();
    }
  } finally {
    inputPending -= 1;
    updateVerifyButton();
  }
  void refreshAudit();
}

const record = byId("record");
if (record) {
  let recorder;
  let timeout;
  let animation;
  const example = byId("live-sample");
  async function runClip(button, path) {
    button.disabled = true;
    try {
      await sendAudio(async () => {
        const response = await fetch(path);
        if (!response.ok) throw new Error("The example audio could not load. Try recording or uploading a clip.");
        return new File([await response.blob()], "receiving-report.mp3", { type: "audio/mpeg" });
      });
    } finally {
      button.disabled = false;
    }
  }
  example.addEventListener("click", () => runClip(example, example.dataset.audio));
  for (const button of document.querySelectorAll("[data-live-clip]")) {
    button.addEventListener("click", () => runClip(button, button.dataset.liveClip));
  }
  byId("audio").addEventListener("change", (event) => {
    const file = event.target.files[0];
    if (file) sendAudio(() => file);
    event.target.value = "";
  });
  record.addEventListener("click", async () => {
    if (recorder?.state === "recording") {
      recorder.stop();
      return;
    }
    let stream;
    clearReview();
    const recording = revision;
    record.disabled = true;
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      if (recording !== revision) {
        stream.getTracks().forEach((track) => track.stop());
        return;
      }
      recorder = new MediaRecorder(stream);
      const timer = byId("record-timer");
      const level = byId("record-level");
      const audioContext = globalThis.AudioContext ? new AudioContext() : null;
      const analyser = audioContext?.createAnalyser();
      const samples = analyser && new Uint8Array(analyser.fftSize);
      if (analyser) audioContext.createMediaStreamSource(stream).connect(analyser);
      const start = performance.now();
      timer.hidden = false;
      level.hidden = !analyser;
      const paint = () => {
        timer.value = `0:${String(Math.floor((performance.now() - start) / 1000)).padStart(2, "0")}`;
        if (analyser) {
          analyser.getByteTimeDomainData(samples);
          level.value = Math.min(1, samples.reduce((sum, sample) => sum + Math.abs(sample - 128), 0) / samples.length / 32);
        }
        animation = requestAnimationFrame(paint);
      };
      const chunks = [];
      recorder.ondataavailable = (event) => chunks.push(event.data);
      recorder.onstop = () => {
        clearTimeout(timeout);
        cancelAnimationFrame(animation);
        timer.hidden = true;
        level.hidden = true;
        void audioContext?.close().catch(() => {});
        stream.getTracks().forEach((track) => track.stop());
        record.textContent = "Start recording";
        const type = recorder.mimeType.split(";")[0];
        sendAudio(() => new File(chunks, "warehouse-voice-report", { type }), recording);
      };
      recorder.start();
      paint();
      record.textContent = "Stop recording";
      timeout = setTimeout(() => {
        if (recorder.state === "recording") recorder.stop();
      }, 30000);
    } catch {
      stream?.getTracks().forEach((track) => track.stop());
      if (revision === recording) status("Microphone unavailable. Upload an audio file or try the sample.", "warn");
    } finally {
      record.disabled = false;
    }
  });
}
