(() => {
  const dataset = fetch("sample-data.json").then((response) => {
    if (!response.ok) throw new Error("The sample purchase orders could not load.");
    return response.json();
  });
  const storageKey = "vaniledger-reviewer-sample-v1";
  const drafts = new Map();
  const pdfLinks = new Map();

  const claims = () => JSON.parse(sessionStorage.getItem(storageKey) || "[]");
  const rupees = (paise) => `INR ${(paise / 100).toFixed(2)}`;
  const pdfEscape = (value) => value.replace(/[()\\]/g, "\\$&");

  function pdfLink(id) {
    if (pdfLinks.has(id)) return pdfLinks.get(id);
    const entry = claims().find((row) => row.id === id);
    if (!entry) return "";
    const item = entry.claim;
    const lines = [
      "VaniLedger | Prototype debit note", "Synthetic purchase order", "",
      `Claim ${id.slice(0, 12)}`, `Vendor: ${item.vendor}`, `Invoice: ${item.invoice}`,
      `Item: ${item.name}`, `SKU / Batch: ${item.sku} / ${item.batch}`,
      `Affected units: ${item.quantity}`, `Reason: ${item.reason}`, "",
      `Taxable adjustment: ${rupees(item.subtotal)}`, `Sample GST (${item.gst_rate}%): ${rupees(item.gst_total)}`,
      `Total adjustment: ${rupees(item.total)}`, "",
      "For prototype demonstration only.",
    ];
    const stream = "BT /F1 13 Tf 58 750 Td 23 TL\n" + lines.map((value) =>
      `(${pdfEscape(value)}) Tj T*`).join("\n") + "\nET";
    const objects = [
      "<< /Type /Catalog /Pages 2 0 R >>",
      "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
      "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 5 0 R /Resources << /Font << /F1 4 0 R >> >> >>",
      "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
      `<< /Length ${stream.length} >>\nstream\n${stream}\nendstream`,
    ];
    let pdf = "%PDF-1.4\n";
    const offsets = ["0000000000 65535 f \n"];
    objects.forEach((object, index) => {
      offsets.push(`${String(pdf.length).padStart(10, "0")} 00000 n \n`);
      pdf += `${index + 1} 0 obj\n${object}\nendobj\n`;
    });
    const xref = pdf.length;
    pdf += `xref\n0 ${offsets.length}\n${offsets.join("")}trailer\n<< /Size ${offsets.length} /Root 1 0 R >>\nstartxref\n${xref}\n%%EOF\n`;
    const url = URL.createObjectURL(new Blob([pdf], { type: "application/pdf" }));
    pdfLinks.set(id, url);
    return url;
  }

  function verified(fields, catalog) {
    const { invoice, sku, batch, quantity, reason } = fields;
    const order = catalog[invoice];
    if (!order) throw new Error("This invoice is missing from the sample purchase orders.");
    const item = order.lines[sku];
    if (!item || item.batch !== batch) throw new Error("Select the matching purchase-order item and batch.");
    if (!Number.isInteger(quantity) || quantity < 1 || quantity > item.ordered) {
      throw new Error(`Quantity must be a whole number from 1 to ${item.ordered}.`);
    }
    if (reason !== "damage" && reason !== "shortage") throw new Error("Choose damage or short shipment.");
    const subtotal = quantity * item.price;
    const gst = Math.floor((subtotal * item.gst + 50) / 100);
    return {
      invoice, sku, batch, quantity, reason, name: item.name, vendor: order.vendor,
      ordered: item.ordered, subtotal, gst_rate: item.gst, gst_total: gst, total: subtotal + gst,
    };
  }

  async function api(path, options) {
    const { orders, catalog, samples } = await dataset;
    if (path === "/api/orders") return orders;
    if (path.startsWith("/api/samples/")) return { fields: samples[path.split("/").at(-1)] };
    if (path === "/api/claims" && !options) return claims();
    const body = JSON.parse(options.body);
    if (path === "/api/drafts") {
      const draftId = crypto.randomUUID();
      const claim = verified(body.fields, catalog);
      drafts.set(draftId, claim);
      return { ...claim, draft_id: draftId };
    }
    if (path === "/api/claims") {
      if (body.confirmed !== true) throw new Error("Explicit confirmation is required.");
      const ledger = claims();
      const existing = ledger.find((entry) => entry.draftId === body.draft_id);
      if (existing) return { id: existing.id, pdf_url: pdfLink(existing.id) };
      const claim = drafts.get(body.draft_id);
      if (!claim) throw new Error("Prepare and review a draft before confirming.");
      if (ledger.some((entry) => entry.claim.invoice === claim.invoice && entry.claim.sku === claim.sku)) {
        throw new Error("A claim for this invoice line is already in your ledger.");
      }
      const id = crypto.randomUUID();
      sessionStorage.setItem(storageKey, JSON.stringify([{ id, claim, draftId: body.draft_id }, ...ledger]));
      return { id, pdf_url: pdfLink(id) };
    }
    throw new Error("This action is unavailable in the sample workspace.");
  }

  globalThis.vaniSampleBackend = { api, pdfLink };
})();
