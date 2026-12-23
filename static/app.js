"use strict";

const $ = (id) => document.getElementById(id);
let state = null;
let allTags = [];
let polling = null;
let viewerIndex = -1;
let shownDocId = undefined;   // which document the details form is showing
let metaTimer = null;
let formFrom = "";            // the saved details the form was filled from
let formFilled = "";          // the form as filled, to tell what has been typed since
const selected = new Set();   // document ids ticked in the list
const bulkTags = new Set();

const STATUS = {
  draft: ["Not uploaded", ""],
  queued: ["Waiting to upload", "busy"],
  uploading: ["Uploading", "busy"],
  processing: ["Paperless is adding it", "busy"],
  done: ["In Paperless", "done"],
  failed: ["Upload failed", "bad"],
  rejected: ["Paperless couldn't add it", "bad"],
};
const EDITABLE = new Set(["draft", "failed"]);
let scannerReady = false;  // scanning is offered only once a scanner has been found
let scannerChecked = false;  // the first look for a scanner has finished (it takes a few seconds)
let scanStarting = "";  // while a scan is starting (the server is finding the scanner): what to show
let photoBusy = "";        // the message while a photo is being sent and processed
let photoInto = "new";
let lastError = "";        // the last action's error, shown until the next action

async function api(path, options = {}) {
  const form = options.body instanceof FormData;  // a photo goes as a form, the rest as JSON
  const resp = await fetch(path, {
    headers: form ? {} : { "Content-Type": "application/json" },
    ...options,
    body: options.body ? (form ? options.body : JSON.stringify(options.body)) : undefined,
  }).catch(() => { throw new Error("Can't reach Scan Station. Check it's still running, then try again."); });
  if (resp.status === 401) {  // server mode: the login has expired
    location.href = "/login";
    return new Promise(() => {});
  }
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) throw new Error(data.error || `Something went wrong in Scan Station (${resp.status}). Try again.`);
  return data;
}

const post = (path, body = {}) => api(path, { method: "POST", body });

// ------------------------------------------------------------ helpers

const currentDoc = () => state.docs.find((d) => d.id === state.current) || null;
const included = (doc) => (doc ? doc.pages.filter((p) => !p.excluded) : []);
const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;
const busy = () => state.scan.running || state.docs.some((d) => ["queued", "uploading", "processing"].includes(d.status));

function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  Object.assign(node, props);
  node.append(...children);
  return node;
}

// ------------------------------------------------------------ scan settings

function fillSelect(node, values, current, label = (v) => v) {
  node.innerHTML = "";
  for (const v of values) {
    node.append(el("option", { value: v, textContent: label(v), selected: String(v) === String(current) }));
  }
}

const sourceLabel = (v) => ({ "ADF Duplex": "Both sides", "ADF Front": "Front only", Flatbed: "Flatbed" })[v] || v;

function initSettings() {
  const saved = JSON.parse(localStorage.getItem("scan-settings") || "{}");
  // The options last used in this browser, or the chosen preset's the first time it's opened.
  const d = { ...state.defaults, ...presetChosen(), ...saved };
  const o = state.options;
  fillSelect($("source"), o.sources, d.source, sourceLabel);
  fillSelect($("mode"), o.modes, d.mode, (v) => ({ Color: "Colour", Gray: "Greyscale", Lineart: "Black and white" })[v]);
  fillSelect($("resolution"), o.resolutions, d.resolution, (v) => `${v} dpi`);
  fillSelect($("paper"), o.papers, d.paper);
  fillSelect($("split"), o.splits, d.split ?? 0,
             (v) => (v === 0 ? "Whole load as one document" : v === -1 ? "Split into documents at blank sheets"
                     : v === -2 ? `Split into documents at barcode sheets (${o.barcode_string})${o.barcodes ? "" : ", needs a program called zbar"}`
                     : v === 1 ? "One document per sheet" : `One document per ${v} sheets`));
  const barcode = [...$("split").options].find((x) => x.value === "-2");
  if (barcode && !o.barcodes) {
    barcode.disabled = true;
    if ($("split").value === "-2") $("split").value = "0";
  }
  for (const id of ["source", "mode", "resolution", "paper", "split"]) {
    $(id).addEventListener("change", () => {
      localStorage.setItem("scan-settings", JSON.stringify(scanSettings()));
      showOptionsSummary();
      renderPresets();  // a chosen preset whose options were changed shows as edited
    });
  }
  showOptionsSummary();
}

// The scan options fold into one line, such as "Both sides · Colour · 300 dpi · A4 · Whole load as one document".
function showOptionsSummary() {
  const shown = (id) => { const o = $(id).selectedOptions[0]; return o ? o.textContent.replace(/ \(.*\)$/, "") : ""; };
  $("options-summary").textContent = ["source", "mode", "resolution", "paper", "split"].map(shown).filter(Boolean).join(" · ");
}
$("options-toggle").addEventListener("click", () => {
  const open = $("options").hidden;
  $("options").hidden = !open;
  $("options-toggle").setAttribute("aria-expanded", open);
});

// Menus are <details>: one open at a time, closed by a click elsewhere or on one of their items.
document.addEventListener("click", (e) => {
  for (const menu of document.querySelectorAll("details.menu[open]")) {
    if (!menu.contains(e.target) || e.target.closest(".menu-list button")) menu.open = false;
  }
});

// Phones show one panel at a time, picked with the tabs along the bottom.
function showTab(tab) {
  document.body.dataset.tab = tab;
  for (const b of document.querySelectorAll(".tabs button")) b.setAttribute("aria-selected", b.dataset.tab === tab);
  document.querySelector("main").scrollTop = 0;
}
for (const b of document.querySelectorAll(".tabs button")) b.addEventListener("click", () => showTab(b.dataset.tab));

const scanSettings = () => ({
  source: $("source").value,
  mode: $("mode").value,
  resolution: Number($("resolution").value),
  paper: $("paper").value,
  split: Number($("split").value),
});

// ------------------------------------------------------------ rendering

let wasScanning = false;

function render() {
  // When a scan ends, look at the scanner again (not during it: a busy one may not list).
  if (wasScanning && !state.scan.running) checkScanner();
  wasScanning = state.scan.running;
  const doc = currentDoc();
  // While a scan is starting (finding the scanner takes a few seconds), show it as under way,
  // so the buttons grey out at once and can't start it twice.
  const scan = scanStarting && !state.scan.running
    ? { ...state.scan, running: true, pages: 0, error: "", message: scanStarting }
    : state.scan;

  // scan bar: "more" adds to the open document; "new" starts new documents
  const canAdd = doc && EDITABLE.has(doc.status) && doc.pages.length > 0;
  const split = Number($("split").value || 0);
  $("scan-new").disabled = scan.running || !scannerReady;
  $("scan-new").title = scannerReady ? "" : "Looking for the scanner";
  $("scan-new").textContent = scanStarting && !state.scan.running ? "Starting…" : scan.running ? "Scanning…" : split === 0 ? "Scan new document" : "Scan new documents";
  // Once the look for a scanner has found none (a phone with the container, say), the main
  // button takes a photo instead, and the menu offers only photos.
  const photoMain = scannerChecked && !scannerReady && !scan.running;
  if (photoMain) {
    $("scan-new").disabled = !!photoBusy;
    $("scan-new").textContent = "Photo as a new document";
    $("scan-new").title = "No scanner found: take a photo of a page, or pick a picture";
  }
  $("photo-new").hidden = photoMain;
  $("scan-more").hidden = !canAdd || photoMain;
  $("photo-more").hidden = !canAdd;
  $("scan-menu").hidden = [...$("scan-menu").querySelectorAll(".menu-list button")].every((b) => b.hidden);
  if ($("scan-menu").hidden) $("scan-menu").open = false;
  $("scan-more").disabled = scan.running || !scannerReady;
  if (canAdd) $("scan-more").textContent = `Scan more into document ${doc.number}`;
  // Photos need no scanner, so they stay on when there isn't one.
  $("photo-new").disabled = !!photoBusy;
  $("photo-more").disabled = !!photoBusy || (scan.running && doc && doc.id === scan.target);
  if (canAdd) $("photo-more").textContent = `Add a photo to document ${doc.number}`;
  const status = $("status");
  status.className = "status" + (scan.running || photoBusy ? " busy" : "")
    + ((lastError || scan.error) && !photoBusy && !scan.running ? " error" : "");
  status.textContent = photoBusy && !scan.running ? photoBusy : !scan.running && lastError ? lastError : scan.running
    ? `${scan.message}${scan.pages && scan.message.startsWith("Scanning") ? `: ${plural(scan.pages, "page")} so far` : ""}`
    : scan.error || scan.message;
  // On a phone the status floats over the pages: a finished scan's note goes after a few seconds.
  const calm = !scan.running && !photoBusy && !status.className.includes("error");
  if (!calm) {
    clearTimeout(render.calmTimer);
    render.calm = null;
  } else if (!render.calm || render.calm.text !== status.textContent) {
    clearTimeout(render.calmTimer);
    const note = render.calm = { text: status.textContent, gone: false };
    render.calmTimer = setTimeout(() => { note.gone = true; $("status").classList.add("quiet"); }, 6000);
  } else if (render.calm.gone) status.classList.add("quiet");

  for (const id of [...selected]) {  // drop ticks on documents that are gone or sent
    const d = state.docs.find((x) => x.id === id);
    if (!d || !EDITABLE.has(d.status)) selected.delete(id);
  }
  const editable = state.docs.filter((d) => EDITABLE.has(d.status)).length;
  $("tab-docs").textContent = editable ? `Documents (${editable})` : "Documents";
  $("tab-details").textContent = selected.size > 1 ? `Selected (${selected.size})` : doc ? `Document ${doc.number}` : "Details";
  renderPresets();
  renderQueue();
  renderDetails(doc);
  renderBulk();
  renderPages(doc);
}

// ------------------------------------------------------------ presets

// A preset is chosen, not run: clicking it sets the scan options (shown selected), and Scan new
// document then scans with them and puts its Paperless details on the new documents. Changing
// an option by hand keeps it chosen, marked edited, with Update and Undo changes beside it:
// nothing is saved into a preset without a click. Default is chosen to start with.
let chosenPreset = localStorage.getItem("preset") ?? "default";
const PRESET_KEYS = ["source", "mode", "resolution", "paper", "split"];

function choosePreset(p, apply = true) {
  chosenPreset = p ? p.id : "";
  localStorage.setItem("preset", chosenPreset);
  if (p && apply) {
    for (const key of PRESET_KEYS) {
      if ([...$(key).options].some((o) => o.value === String(p[key]))) $(key).value = p[key];
    }
    localStorage.setItem("scan-settings", JSON.stringify(scanSettings()));
    showOptionsSummary();
  }
  render();
}

const presetChosen = () => (state.presets || []).find((p) => p.id === chosenPreset);
const presetEdited = (p) => PRESET_KEYS.some((k) => String(p[k]) !== String($(k).value));

async function updatePreset(p) {
  await act(() => post("/api/presets", { name: p.name, ...scanSettings(), meta: p.meta }));
}

function renderPresets() {
  const box = $("presets");
  box.innerHTML = "";
  if (state.presets && chosenPreset && !presetChosen()) chosenPreset = "";  // it was deleted
  for (const p of state.presets || []) {
    const chosen = p.id === chosenPreset, edited = chosen && presetEdited(p);
    const wrap = el("span", { className: "preset" + (chosen ? " chosen" : "") + (edited ? " edited" : "") });
    const run = button(edited ? `${p.name} (edited)` : p.name,
      edited ? `You've changed some options since choosing this. It was saved with: ${presetSummary(p)}` : `Use this preset: ${presetSummary(p)}`,
      () => (edited ? choosePreset(p) : choosePreset(chosen ? null : p)));
    run.setAttribute("aria-pressed", p.id === chosenPreset);
    const remove = button("✕", `Delete the ${p.name} preset`, async () => {
      if (!confirm(`Delete the preset "${p.name}"?`)) return;
      act(() => post(`/api/presets/${p.id}/delete`));
    }, "remove");
    remove.setAttribute("aria-label", `Delete the ${p.name} preset`);
    wrap.append(run);
    if (p.id !== "default") wrap.append(remove);  // the Default preset stays; saving one named Default changes it
    box.append(wrap);
    if (edited) {
      box.append(el("span", { className: "preset-edits" },
        button(`Update ${p.name}`, `Save these options into the ${p.name} preset`, () => updatePreset(p), "link"),
        button("Undo changes", `Put the ${p.name} preset's options back`, () => choosePreset(p), "link")));
    }
  }
}

function presetSummary(p) {
  const parts = [sourceLabel(p.source), ({ Color: "colour", Gray: "greyscale", Lineart: "black and white" })[p.mode],
                 `${p.resolution} dpi`, p.paper];
  const tags = p.meta.tags.length && !uploadOnly ? plural(p.meta.tags.length, "tag") : "";
  const who = [...$("correspondent").options].find((o) => o.value === String(p.meta.correspondent));
  const type = [...$("document_type").options].find((o) => o.value === String(p.meta.document_type));
  return [...parts, who && who.textContent, type && type.textContent, tags].filter(Boolean).join(", ");
}

// Ids Paperless no longer has are dropped, so an old preset can't make uploads fail. Only
// once the lists have loaded: without them, nothing can be checked.
function liveMeta(meta) {
  if (!allTags.length && $("correspondent").options.length <= 1) return meta;
  const has = (id, sel) => [...$(sel).options].some((o) => o.value === String(id));
  return {
    correspondent: meta.correspondent && has(meta.correspondent, "correspondent") ? meta.correspondent : null,
    document_type: meta.document_type && has(meta.document_type, "document_type") ? meta.document_type : null,
    tags: meta.tags.filter((t) => allTags.some((x) => x.id === t)),
  };
}



// Every scan from the page goes through here: one at a time, with feedback straight away.
async function startScan(body, path = "/api/scan", message = "Getting the scanner ready…") {
  if (scanStarting || state.scan.running) return;
  scanStarting = message;
  render();
  try {
    await act(() => post(path, body));
  } finally {
    scanStarting = "";
    render();
  }
  if (lastError) checkScanner();  // it may have gone since the page last looked
}

$("preset-add").addEventListener("click", () => {
  $("preset-form").hidden = false;
  $("preset-add").hidden = true;
  $("preset-name").focus();
});
const closePresetForm = () => { $("preset-form").hidden = true; $("preset-add").hidden = false; $("preset-name").value = ""; };
$("preset-cancel").addEventListener("click", closePresetForm);
const NO_DETAILS = { correspondent: null, document_type: null, tags: [] };
async function savePreset() {
  const name = $("preset-name").value.trim();
  if (!name) { $("preset-name").focus(); return; }
  const doc = currentDoc();
  // In Upload only the details are out of sight, so a preset keeps what it had and gains none.
  const old = (state.presets || []).find((p) => p.name.toLowerCase() === name.toLowerCase());
  const meta = uploadOnly ? (old && old.meta) || NO_DETAILS
    : doc && EDITABLE.has(doc.status) ? readMeta() : NO_DETAILS;
  await act(() => post("/api/presets", { name, ...scanSettings(),
    meta: { correspondent: meta.correspondent, document_type: meta.document_type, tags: meta.tags } }));
  if (!lastError) {
    closePresetForm();
    const saved = (state.presets || []).find((p) => p.name.toLowerCase() === name.toLowerCase());
    if (saved) choosePreset(saved, false);  // what's on screen is now that preset
  }
}
$("preset-save").addEventListener("click", savePreset);
$("preset-name").addEventListener("keydown", (e) => {
  if (e.key === "Enter") savePreset();
  if (e.key === "Escape") closePresetForm();
});

function renderQueue() {
  const box = $("docs");
  box.innerHTML = "";
  for (const doc of state.docs) {
    const [label, kind] = STATUS[doc.status];
    const n = included(doc).length;
    const sub = doc.meta.title || (doc.status === "done" || doc.status === "processing" ? "" : "No title yet");
    const b = el("button", { className: "doc" },
      el("span", { className: "name", textContent: `Document ${doc.number}` }),
      el("span", { className: "sub", textContent: [sub, EDITABLE.has(doc.status) ? plural(n, "page") : ""].filter(Boolean).join(" · ") }),
      el("span", { className: `chip ${kind}`, textContent: label }));
    b.setAttribute("aria-current", doc.id === state.current);
    b.addEventListener("click", () => { showTab("scan"); act(() => post(`/api/docs/${doc.id}/select`)); });
    const tick = el("input", { type: "checkbox", checked: selected.has(doc.id),
                               disabled: !EDITABLE.has(doc.status), title: "Select for bulk changes" });
    tick.setAttribute("aria-label", `Select document ${doc.number}`);
    tick.addEventListener("change", () => {
      tick.checked ? selected.add(doc.id) : selected.delete(doc.id);
      render();
    });
    box.append(el("div", { className: "doc-row" }, tick, b));
  }
  const selectable = state.docs.filter((d) => EDITABLE.has(d.status));
  $("select-all-row").hidden = selectable.length < 2;
  $("select-all").checked = selectable.length > 0 && selectable.every((d) => selected.has(d.id));
  const ready = state.docs.filter((d) => EDITABLE.has(d.status) && included(d).length);
  $("send-all").disabled = ready.length === 0;
  $("send-all").textContent = ready.length ? `Upload all (${ready.length})` : "Upload all";
  $("clear-finished").hidden = !state.docs.some((d) => d.status === "done");
}

function renderDetails(doc) {
  const editable = doc && EDITABLE.has(doc.status);
  $("doc-heading").textContent = doc ? `Document ${doc.number}` : "Details";
  $("details").hidden = !editable;
  const msg = $("doc-message");
  msg.innerHTML = "";
  msg.className = "result";
  if (doc && doc.message) {
    msg.className = "result" + (["failed", "rejected"].includes(doc.status) ? " error" : "");
    msg.append(doc.message + " ");
  }
  if (doc && doc.document_url) {
    msg.append(el("a", { href: doc.document_url, target: "_blank", rel: "noopener", textContent: "Open in Paperless" }));
  }
  $("doc-menu").hidden = !editable;
  if (!doc) {
    $("count").textContent = "Scan, or pick a document on the left.";
    shownDocId = null;
    return;
  }
  const n = included(doc).length;
  const left = doc.pages.length - n;
  $("count").textContent = editable
    ? (doc.pages.length ? `${plural(n, "page")} will be uploaded${left ? `, ${left} left out` : ""}.` : "No pages yet.")
    : "";
  $("send").disabled = n === 0 || (state.scan.running && doc.id === state.scan.target);
  $("download").disabled = $("send").disabled;
  fillForm(doc);
}

function fillForm(doc) {
  // Fill the form for another document, or when this one was changed on another device. What
  // has been typed here and not saved yet is never overwritten.
  const saved = JSON.stringify(doc.meta), other = shownDocId !== doc.id;
  if (other || (saved !== formFrom && JSON.stringify(readMeta()) === formFilled)) {
    shownDocId = doc.id;
    const fill = (id, value) => { if ($(id).value !== String(value)) $(id).value = value; };
    fill("title", doc.meta.title || "");
    fill("created", doc.meta.created || "");
    fill("correspondent", doc.meta.correspondent || "");
    fill("document_type", doc.meta.document_type || "");
    if (other) $("tagfilter").value = "";
    renderTags();
    formFrom = saved;
    formFilled = JSON.stringify(readMeta());
  }
}

function renderPages(doc) {
  const grid = $("pages");
  grid.innerHTML = "";
  const editable = doc && EDITABLE.has(doc.status);
  $("empty").hidden = !!(doc && (doc.pages.length || !editable));
  $("sent").hidden = !doc || editable;
  if (doc && !editable) {
    $("sent").textContent = {
      queued: `Document ${doc.number} is waiting to upload.`,
      uploading: `Document ${doc.number} is uploading.`,
      processing: `Document ${doc.number} has been uploaded. Scan Station keeps the PDF until Paperless says it has it.`,
      done: `Document ${doc.number} is in Paperless, so its pages are no longer kept here.`,
      rejected: `Paperless couldn't add document ${doc.number}. The reason is in its details.`,
    }[doc.status];
    // Nothing more will happen to these by itself, so let them be cleared away. The PDF stays.
    if (doc.status === "rejected" || doc.unconfirmed) {
      $("sent").append(el("p", {}, button("Remove from the list", "Takes it off the list. The PDF is kept", async () => {
        if (!confirm(`Take document ${doc.number} off the list? Its PDF is kept at ${doc.pdf}.`)) return;
        await act(() => post(`/api/docs/${doc.id}/discard`));
      })));
    }
  }
  if (!editable) return;

  let number = 0;
  doc.pages.forEach((page, i) => {
    if (!page.excluded) number += 1;
    const card = el("div", { className: "card" + (page.excluded ? " excluded" : ""), draggable: true });
    if (i > 0 && doc.pages[i - 1].batch !== page.batch) card.classList.add("batch-start");
    card.dataset.id = page.id;

    const img = el("img", { src: `/pages/${page.id}/thumb.jpg?v=${page.rev}`, alt: `Page ${i + 1}`, draggable: false });
    const thumb = el("div", { className: "thumb" }, img);
    thumb.addEventListener("click", () => openViewer(i));
    if (page.blank) thumb.append(el("span", { className: "badge", textContent: "Looks blank" }));

    // The page's tools show on hover (always on a touch screen); the page view has the rest.
    const tools = el("div", { className: "card-tools" },
      button("↺", "Rotate left", () => rotate(page.id, 270)),
      button("↻", "Rotate right", () => rotate(page.id, 90)),
      button(page.excluded ? "↩" : "✕", page.excluded ? "Include this page" : "Leave this page out",
             () => setExcluded(page.id, !page.excluded)));
    if (i > 0) {
      tools.prepend(button("✂", "Start a new document from this page",
                           () => act(() => post(`/api/pages/${page.id}/split`))));
    }

    const meta = el("div", { className: "meta" },
      el("span", { className: "num", textContent: page.excluded ? "Left out" : `Page ${number}` }),
      el("span", { textContent: page.photo ? `Photo ${page.batch}` : `Load ${page.batch} · ${page.side}` }));

    card.append(thumb, tools, meta);
    addDrag(card, doc);
    grid.append(card);
  });
}

function button(text, title, onClick, className = "") {
  const b = el("button", { textContent: text, title, className });
  b.setAttribute("aria-label", title);
  b.addEventListener("click", onClick);
  return b;
}

// ------------------------------------------------------------ bulk changes

function renderBulk() {
  const n = selected.size;
  $("bulk").hidden = n === 0;
  $("single").hidden = n > 0;
  if (!n) return;
  $("bulk-heading").textContent = `${plural(n, "document")} selected`;
  const ready = [...selected].filter((id) => included(state.docs.find((d) => d.id === id)).length).length;
  $("b-send").disabled = ready === 0;
  $("b-send").textContent = `Upload ${plural(ready, "document")}`;
}

function renderBulkTags() {
  const filter = $("b-tagfilter").value.trim().toLowerCase();
  const box = $("b-tags");
  box.innerHTML = "";
  for (const tag of allTags) {
    const on = bulkTags.has(tag.id);
    if (filter && !on && !tag.name.toLowerCase().includes(filter)) continue;
    const b = el("button", { className: "tag", textContent: tag.name });
    b.setAttribute("aria-pressed", on);
    b.addEventListener("click", () => { on ? bulkTags.delete(tag.id) : bulkTags.add(tag.id); renderBulkTags(); });
    box.append(b);
  }
}
$("b-tagfilter").addEventListener("input", renderBulkTags);

$("select-all").addEventListener("change", () => {
  for (const d of state.docs) {
    if (!EDITABLE.has(d.status)) continue;
    $("select-all").checked ? selected.add(d.id) : selected.delete(d.id);
  }
  render();
});

$("b-clear").addEventListener("click", () => { selected.clear(); render(); });

$("b-apply").addEventListener("click", async () => {
  const body = {
    ids: [...selected],
    correspondent: $("b-correspondent").value || null,
    document_type: $("b-document_type").value || null,
    add_tags: [...bulkTags],
    clear_title: $("b-clear-title").checked,
  };
  if (!body.correspondent && !body.document_type && !body.add_tags.length && !body.clear_title) {
    return showError("Pick something to change first.");
  }
  await act(() => post("/api/docs/bulk-meta", body));
  $("b-correspondent").value = "";
  $("b-document_type").value = "";
  $("b-clear-title").checked = false;
  bulkTags.clear();
  renderBulkTags();
  shownDocId = undefined;  // the open document's form may have changed
  render();
  $("status").className = "status";
  $("status").textContent = `Updated ${plural(body.ids.length, "document")}.`;
});

$("b-discard").addEventListener("click", async () => {
  const docs = [...selected].map((id) => state.docs.find((d) => d.id === id)).filter(Boolean);
  if (!docs.length) return;
  const pages = docs.reduce((n, d) => n + d.pages.length, 0);
  if (!confirm(`Discard ${plural(docs.length, "document")} and ${plural(pages, "scanned page")}? ` +
               "They won't be uploaded, and you can't undo this.")) return;
  await act(() => post("/api/docs/bulk-discard", { ids: docs.map((d) => d.id) }));
  selected.clear();
  render();
});

$("b-send").addEventListener("click", async () => {
  const ids = [...selected];
  if (!(await duplicatesOk(ids))) return;
  await act(() => post("/api/send-selected", { ids }));
  selected.clear();
  render();
});

// ------------------------------------------------------------ drag to reorder

let dragId = null;

function addDrag(card, doc) {
  card.addEventListener("dragstart", (e) => {
    dragId = card.dataset.id;
    card.classList.add("dragging");
    e.dataTransfer.effectAllowed = "move";
  });
  card.addEventListener("dragend", () => {
    card.classList.remove("dragging");
    dragId = null;  // also when it was let go somewhere else
    document.querySelectorAll(".drop-before,.drop-after").forEach((c) => c.classList.remove("drop-before", "drop-after"));
  });
  card.addEventListener("dragover", (e) => {
    if (!dragId || dragId === card.dataset.id) return;
    e.preventDefault();
    const after = e.clientX > card.getBoundingClientRect().left + card.offsetWidth / 2;
    card.classList.toggle("drop-after", after);
    card.classList.toggle("drop-before", !after);
  });
  card.addEventListener("dragleave", () => card.classList.remove("drop-before", "drop-after"));
  card.addEventListener("drop", async (e) => {
    e.preventDefault();
    const after = card.classList.contains("drop-after");
    card.classList.remove("drop-before", "drop-after");
    if (!dragId || dragId === card.dataset.id) return;  // a file, say, or back where it was
    const ids = doc.pages.map((p) => p.id).filter((id) => id !== dragId);
    ids.splice(ids.indexOf(card.dataset.id) + (after ? 1 : 0), 0, dragId);
    dragId = null;
    await act(() => post(`/api/docs/${doc.id}/order`, { ids }));
  });
}

// ------------------------------------------------------------ actions

async function act(fn) {
  lastError = "";
  try {
    await flushMeta();
    state = await fn();
    render();
    if (busy()) poll();
  } catch (err) {
    showError(err.message);
    await refresh().catch(() => {});  // if Scan Station can't be reached, the message says so
  }
}

function showError(text) {
  lastError = text;  // kept, so the refresh after a failure doesn't wipe it
  $("status").className = "status error";
  $("status").textContent = text;
}

const rotate = (id, degrees) => act(() => post(`/api/pages/${id}/rotate`, { degrees }));
const setExcluded = (id, excluded) => act(() => post(`/api/pages/${id}/exclude`, { excluded }));

async function refresh() {
  state = await api("/api/state");
  render();
  if (viewerIndex >= 0) showViewer();
}

function poll() {
  if (polling) return;
  polling = setInterval(async () => {
    try { await refresh(); } catch { /* server restarting */ }
    if (!busy()) { clearInterval(polling); polling = null; }
  }, 1000);
}

$("scan-new").addEventListener("click", () => {
  if (scannerChecked && !scannerReady) { photoInto = "new"; $("photo-input").click(); return; }
  const p = presetChosen();
  startScan({ ...scanSettings(), into: "new", ...(p ? { meta: liveMeta(p.meta) } : {}) });
});
$("scan-more").addEventListener("click", () => startScan({ ...scanSettings(), into: "current" }));
$("split").addEventListener("change", () => render());

// A phone photo is shrunk to about 3000 pixels before it is sent: quicker over a slow link,
// turned upright by the browser, and a JPEG even when the phone saved HEIC.
async function shrinkPhoto(file) {
  try {
    const bitmap = await createImageBitmap(file, { imageOrientation: "from-image" });
    const scale = Math.min(1, 3000 / Math.max(bitmap.width, bitmap.height));
    const canvas = document.createElement("canvas");
    canvas.width = Math.round(bitmap.width * scale);
    canvas.height = Math.round(bitmap.height * scale);
    canvas.getContext("2d").drawImage(bitmap, 0, 0, canvas.width, canvas.height);
    bitmap.close();
    return await new Promise((resolve) => canvas.toBlob((b) => resolve(b || file), "image/jpeg", 0.9));
  } catch {
    return file;  // the browser can't read it; let the server try
  }
}

async function sendPhotos(files) {
  let failed = "";
  const replace = photoInto.startsWith("replace:") ? photoInto.slice(8) : "";
  if (replace) files = files.slice(0, 1);  // one page is being replaced
  let into = photoInto;
  for (const [i, file] of files.entries()) {
    photoBusy = files.length > 1 ? `Processing photo ${i + 1} of ${files.length}…` : "Processing the photo…";
    render();
    const form = new FormData();
    form.append("photo", await shrinkPhoto(file), "photo.jpg");
    if (replace) form.append("replace", replace);
    else form.append("into", into);
    form.append("mode", $("mode").value);
    await act(() => api("/api/photo", { method: "POST", body: form }));
    if (!lastError) into = "current";  // several pictures make one document
    failed = lastError || failed;
  }
  photoBusy = "";
  lastError = failed;
  render();
}

for (const [id, into] of [["photo-new", "new"], ["photo-more", "current"]]) {
  $(id).addEventListener("click", () => { photoInto = into; $("photo-input").click(); });
}
$("photo-input").addEventListener("change", (e) => {
  const files = [...e.target.files];
  e.target.value = "";  // so the same picture can be chosen again
  if (files.length) sendPhotos(files);
});
$("new-doc").addEventListener("click", () => act(() => post("/api/docs")));
$("send-all").addEventListener("click", async () => {
  const ids = state.docs.filter((d) => EDITABLE.has(d.status) && included(d).length).map((d) => d.id);
  if (await duplicatesOk(ids)) act(() => post("/api/send-all"));
});
$("clear-finished").addEventListener("click", () => act(() => post("/api/docs/clear-finished")));
$("send").addEventListener("click", async () => {
  const id = state.current;
  if (await duplicatesOk([id])) act(() => post(`/api/docs/${id}/send`));
});

// Before uploading, say if a document looks like one already uploaded (a rescan of the same
// paper), and let the user decide. If the check itself fails, the upload goes ahead.
async function duplicatesOk(ids) {
  if (!ids.length) return true;
  const status = $("status");
  status.className = "status busy";
  status.textContent = "Checking for documents already uploaded…";
  let found = [], unchecked = [];
  try {
    ({ duplicates: found, unchecked } = await post("/api/duplicates", { ids }));
  } catch (err) {
    found = [];
  }
  render();
  if (!found.length && !unchecked.length) return true;
  const lines = found.map((d) => d.like
    ? `Document ${d.number} looks like "${d.like.name}", uploaded ${d.like.at}.`
    : `Document ${d.number} looks like document ${d.twin}, in the same upload.`);
  if (found.length) lines.push("", "It may be the same page scanned twice.");
  if (unchecked.length) {
    lines.push("", `There wasn't time to check ${unchecked.length === 1 ? "document" : "documents"} ` +
               `${unchecked.join(", ")} against earlier uploads.`);
  }
  return confirm(`${lines.join("\n").trim()}\n\nUpload anyway?`);
}
// A link marked as a download, not a page change: the Mac app (WebKit) would otherwise show the
// PDF in its window, with no way back.
$("download").addEventListener("click", () => {
  const link = el("a", { href: `/api/docs/${state.current}/pdf`, download: "" });
  document.body.append(link);
  link.click();
  link.remove();
});
$("discard").addEventListener("click", async () => {
  const doc = currentDoc();
  if (!doc) return;
  const what = doc.pages.length ? ` and its ${plural(doc.pages.length, "scanned page")}` : "";
  if (!confirm(`Discard document ${doc.number}${what}? You can't undo this.`)) return;
  await act(() => post(`/api/docs/${doc.id}/discard`));
});

// ------------------------------------------------------------ details (saved as you type)

// A choice missing from its list (hidden, or not loaded) is kept, not cleared.
function chosen(key) {
  const doc = currentDoc(), saved = doc && doc.meta[key];
  const listed = [...$(key).options].some((o) => o.value === String(saved));
  return Number($(key).value) || (saved && !listed ? saved : null);
}

function readMeta() {
  return {
    title: $("title").value,
    created: $("created").value,
    correspondent: chosen("correspondent"),
    document_type: chosen("document_type"),
    tags: [...document.querySelectorAll("#tags .tag[aria-pressed=true]")].map((b) => Number(b.dataset.id))
      .concat(hiddenSelectedTags()).sort((a, b) => a - b),
  };
}

// Tags filtered out of view are still selected: keep them.
function hiddenSelectedTags() {
  const doc = currentDoc();
  if (!doc) return [];
  const shown = new Set([...document.querySelectorAll("#tags .tag")].map((b) => Number(b.dataset.id)));
  return doc.meta.tags.filter((t) => !shown.has(t));
}

function saveMetaSoon() {
  clearTimeout(metaTimer);
  metaTimer = setTimeout(flushMeta, 400);
}

async function flushMeta() {
  clearTimeout(metaTimer);
  const doc = currentDoc();
  if (!doc || shownDocId !== doc.id || !EDITABLE.has(doc.status)) return;
  const form = JSON.stringify(readMeta());
  if (form === formFilled) return;
  // Send only what was changed here: another device may have changed the rest.
  const meta = JSON.parse(form), was = JSON.parse(formFilled);
  for (const key of Object.keys(meta)) {
    if (JSON.stringify(meta[key]) === JSON.stringify(was[key])) delete meta[key];
  }
  try {
    state = await post(`/api/docs/${doc.id}/meta`, meta);
    if (shownDocId === doc.id) {
      formFilled = form;  // anything typed since still counts as a change
      const now = currentDoc();
      const saved = now && now.id === doc.id && { ...now.meta, tags: [...now.meta.tags].sort((a, b) => a - b) };
      // Another device changed something else in the meantime: show that too.
      if (saved && Object.entries(JSON.parse(form)).some(([k, v]) => JSON.stringify(v) !== JSON.stringify(saved[k]))) fillForm(now);
    }
    renderQueue();
  } catch (err) {
    showError(err.message);
  }
}

$("title").addEventListener("input", saveMetaSoon);
$("created").addEventListener("change", flushMeta);
$("correspondent").addEventListener("change", flushMeta);
$("document_type").addEventListener("change", flushMeta);

// The Paperless fields, each with its label and list on the document and bulk panels.
const LIST_FIELDS = {
  correspondents: { name: "correspondents", ids: ["correspondent", "b-correspondent"] },
  document_types: { name: "document types", ids: ["document_type", "b-document_type"] },
  tags: { name: "tags", ids: ["tagfilter", "b-tagfilter"] },
};
let uploadOnly = false;
let unseenLists = [];  // lists this Paperless token may not see

function showListFields() {
  $("preset-add").title = uploadOnly ? "Saves the scan options"
    : "Saves the scan options, plus the correspondent, document type and tags of the open document";
  for (const [kind, field] of Object.entries(LIST_FIELDS)) {
    const hide = uploadOnly || unseenLists.includes(kind);
    for (const id of field.ids) $(id).closest("label").hidden = hide;
    if (kind === "tags") {
      $("tags").hidden = $("b-tags").hidden = hide;
      if (hide) bulkTags.clear();  // nothing out of sight may be applied
    }
  }
}

async function loadMeta() {
  try {
    const meta = await api("/api/paperless/meta");
    await flushMeta();  // the form is filled again below
    for (const [key, items] of [["correspondent", meta.correspondents], ["document_type", meta.document_types]]) {
      for (const id of [key, `b-${key}`]) {
        $(id).length = 1;  // keep None or Keep as is: this runs again after Settings
        for (const it of items) $(id).append(el("option", { value: it.id, textContent: it.name }));
      }
    }
    allTags = meta.tags;
    uploadOnly = !!meta.upload_only;
    unseenLists = meta.unavailable || [];
    showListFields();
    renderBulkTags();
    $("meta-error").textContent = "";
    shownDocId = undefined;  // refill the form now the lists exist
    render();
  } catch (err) {
    $("meta-error").textContent = `Could not load lists from Paperless: ${err.message}`;
  }
}

function renderTags() {
  const doc = currentDoc();
  const selected = new Set(doc ? doc.meta.tags : []);
  const filter = $("tagfilter").value.trim().toLowerCase();
  const box = $("tags");
  box.innerHTML = "";
  for (const tag of allTags) {
    const on = selected.has(tag.id);
    if (filter && !on && !tag.name.toLowerCase().includes(filter)) continue;
    const b = el("button", { className: "tag", textContent: tag.name });
    b.dataset.id = tag.id;
    b.setAttribute("aria-pressed", on);
    b.addEventListener("click", async () => {
      b.setAttribute("aria-pressed", b.getAttribute("aria-pressed") !== "true");
      await flushMeta();
      renderTags();
    });
    box.append(b);
  }
}
$("tagfilter").addEventListener("input", renderTags);

// ------------------------------------------------------------ viewer

function openViewer(i) {
  viewerIndex = i;
  lastError = "";  // the viewer shows its own errors
  $("v-more").open = false;
  $("viewer").hidden = false;
  showViewer();
}

function showViewer() {
  const doc = currentDoc();
  const page = doc && doc.pages[viewerIndex];
  if (!page) return closeViewer();
  if (cropBox) return;  // leave the page alone while it is being cropped
  $("v-img").src = `/pages/${page.id}/preview.jpg?v=${page.rev}`;
  $("v-cap").textContent = lastError || `Page ${viewerIndex + 1} of ${doc.pages.length}` + (page.excluded ? ", left out" : "") +
    (page.crop ? ", cropped" : "");
  $("v-cap").classList.toggle("error", !!lastError);
  const editable = EDITABLE.has(doc.status);
  for (const id of ["v-rotl", "v-rotr", "v-exclude", "v-crop", "v-rescan", "v-more"]) $(id).hidden = !editable;
  $("v-exclude").textContent = page.excluded ? "Put back" : "Leave out";
  $("v-items").disabled = state.scan.running && doc.id === state.scan.target;
  $("v-rescan").disabled = state.scan.running || scanStarting || !scannerReady;
  $("v-photo").disabled = !!photoBusy || (state.scan.running && doc.id === state.scan.target);
  $("v-crop-apply").hidden = $("v-crop-cancel").hidden = true;
  $("v-crop-reset").hidden = !(editable && page.crop);
  $("crop-box").hidden = true;
}

function closeViewer() {
  cropBox = null;
  viewerIndex = -1;
  $("viewer").hidden = true;
}

// ------------------------------------------------------------ crop
// The box is in fractions of the uncropped page: [left, top, right, bottom].

let cropBox = null;

function startCrop() {
  const page = currentDoc().pages[viewerIndex];
  cropBox = page.crop ? [...page.crop] : [0, 0, 1, 1];
  const img = $("v-img");
  img.onload = () => { img.onload = null; drawCrop(); $("crop-box").hidden = false; };
  img.src = `/pages/${page.id}/full.jpg?v=${page.rev}`;
  $("v-cap").textContent = "Drag the edges or corners, or drag the box to move it. Enter applies, Esc cancels.";
  for (const id of ["v-rotl", "v-rotr", "v-exclude", "v-crop", "v-crop-reset", "v-rescan", "v-more"]) $(id).hidden = true;
  $("v-crop-apply").hidden = $("v-crop-cancel").hidden = false;
}

function drawCrop() {
  const [l, t, r, b] = cropBox;
  Object.assign($("crop-box").style, {
    left: `${l * 100}%`, top: `${t * 100}%`, width: `${(r - l) * 100}%`, height: `${(b - t) * 100}%`,
  });
}

function cancelCrop() {
  cropBox = null;
  showViewer();
}

async function applyCrop() {
  const page = currentDoc().pages[viewerIndex];
  const box = cropBox;
  cropBox = null;
  await act(() => post(`/api/pages/${page.id}/crop`, { box }));
  showViewer();
}

$("crop-box").addEventListener("pointerdown", (e) => {
  e.preventDefault();
  const edge = e.target.dataset.edge || "move";
  const rect = $("v-stage").getBoundingClientRect();
  const start = [...cropBox];
  const x0 = e.clientX, y0 = e.clientY;
  const MIN = 0.05;
  const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
  const move = (ev) => {
    const dx = (ev.clientX - x0) / rect.width, dy = (ev.clientY - y0) / rect.height;
    let [l, t, r, b] = start;
    if (edge === "move") {
      const mx = clamp(dx, -l, 1 - r), my = clamp(dy, -t, 1 - b);
      l += mx; r += mx; t += my; b += my;
    } else {
      if (edge.includes("w")) l = clamp(l + dx, 0, r - MIN);
      if (edge.includes("e")) r = clamp(r + dx, l + MIN, 1);
      if (edge.includes("n")) t = clamp(t + dy, 0, b - MIN);
      if (edge.includes("s")) b = clamp(b + dy, t + MIN, 1);
    }
    cropBox = [l, t, r, b];
    drawCrop();
  };
  const up = () => { window.removeEventListener("pointermove", move); window.removeEventListener("pointerup", up); };
  window.addEventListener("pointermove", move);
  window.addEventListener("pointerup", up);
});

$("v-crop").addEventListener("click", startCrop);
const viewerPage = () => currentDoc().pages[viewerIndex];
$("v-rotl").addEventListener("click", async () => { await rotate(viewerPage().id, 270); showViewer(); });
$("v-rotr").addEventListener("click", async () => { await rotate(viewerPage().id, 90); showViewer(); });
$("v-exclude").addEventListener("click", async () => { const page = viewerPage(); await setExcluded(page.id, !page.excluded); showViewer(); });
$("v-rescan").addEventListener("click", () => {
  const page = currentDoc().pages[viewerIndex];
  closeViewer();  // back to the pages, so the scan's progress shows and the new page appears
  startScan(scanSettings(), `/api/pages/${page.id}/rescan`, "Getting the scanner ready to rescan this page");
});
$("v-items").addEventListener("click", async () => {
  const page = currentDoc().pages[viewerIndex];
  if (!confirm("Turn each receipt or card on this page into its own document? They replace this page.")) return;
  $("v-cap").textContent = "Looking for separate items…";
  await act(() => post(`/api/pages/${page.id}/items`));
  if (lastError) { $("v-cap").textContent = lastError; return; }
  closeViewer();
});
$("v-photo").addEventListener("click", () => {
  photoInto = `replace:${currentDoc().pages[viewerIndex].id}`;
  $("photo-input").click();
});
$("v-crop-apply").addEventListener("click", applyCrop);
$("v-crop-cancel").addEventListener("click", cancelCrop);
$("v-crop-reset").addEventListener("click", async () => {
  const page = currentDoc().pages[viewerIndex];
  await act(() => post(`/api/pages/${page.id}/crop`, { box: null }));
  showViewer();
});

function step(delta) {
  const doc = currentDoc();
  lastError = "";
  $("v-more").open = false;
  viewerIndex = Math.max(0, Math.min(doc.pages.length - 1, viewerIndex + delta));
  showViewer();
}

$("v-close").addEventListener("click", closeViewer);
$("v-prev").addEventListener("click", () => step(-1));
$("v-next").addEventListener("click", () => step(1));
$("viewer").addEventListener("click", (e) => { if (e.target === $("viewer") && !cropBox) closeViewer(); });
document.addEventListener("keydown", async (e) => {
  if (viewerIndex < 0 || e.metaKey || e.ctrlKey || e.altKey) return;  // Cmd+R reloads, not rotates
  const doc = currentDoc(), page = doc && doc.pages[viewerIndex];
  if (!page) {  // removed in another window
    if (e.key === "Escape") closeViewer();
    return;
  }
  const canEdit = EDITABLE.has(doc.status);
  if (cropBox) {
    if (e.key === "Escape") cancelCrop();
    else if (e.key === "Enter") applyCrop();
    return;
  }
  if (e.key === "Escape") closeViewer();
  else if (e.key.toLowerCase() === "c" && canEdit) startCrop();
  else if (e.key === "ArrowLeft") step(-1);
  else if (e.key === "ArrowRight") step(1);
  else if (e.key.toLowerCase() === "r" && canEdit) { await rotate(page.id, e.shiftKey ? 270 : 90); showViewer(); }
  else if (e.key.toLowerCase() === "x" && canEdit) { await setExcluded(page.id, !page.excluded); showViewer(); }
});

// ------------------------------------------------------------ settings

const SETTING_IDS = ["paperless_url", "paperless_link_url", "scanner", "rotate_degrees", "deskew", "double_feed_detection", "colour.correction",
  "colour.saturation", "colour.brightness", "grey_when_colourless", "show_through.remove", "punch_holes.remove", "blank_page.leave_out", "duplicate_warning", "upload_only", "blank_page.max_dark_percent", "jpeg_quality", "copy_folder",
  "scanner_button.enabled", "scanner_button.preset"];
const sField = (key) => document.getElementById(`s-${key}`);
const PERCENT = "blank_page.max_dark_percent";

function showRange(input) {
  const out = input.parentElement.querySelector("output");
  if (!out) return;
  const v = Number(input.value);
  out.textContent = input.id === `s-${PERCENT}` ? `${(v * 100).toFixed(1)}%` : (Number.isInteger(v) ? v : v.toFixed(2));
}

function fillSettings(s) {
  fillScannerChoice(s.values.scanner || "");
  const presetChoice = sField("scanner_button.preset");
  presetChoice.innerHTML = "";
  for (const p of state.presets || []) presetChoice.append(el("option", { value: p.id, textContent: p.name }));
  for (const key of SETTING_IDS) {
    const f = sField(key), v = s.values[key];
    if (key === "scanner") continue;
    if (f.type === "checkbox") f.checked = !!v; else f.value = v;
    if (f.type === "range") showRange(f);
  }
  if (!presetChoice.value) presetChoice.value = "default";  // its preset was deleted, or none was chosen
  $("s-token").value = "";
  $("s-version").textContent = s.version ? `Version ${s.version}` : "";
  // What the compose file sets can't be changed here; say so plainly, not just in a tooltip.
  $("s-paperless_url").readOnly = !!s.paperless_url_from_env;
  $("s-url-note").hidden = !s.paperless_url_from_env;
  $("s-url-note").textContent = "Set in the compose file, so nobody can send your token somewhere else from here.";
  $("s-link-row").hidden = !(s.server || s.values.paperless_link_url);
  $("s-paperless_link_url").readOnly = !!s.link_url_from_env;
  if (s.link_url_from_env) $("s-link-note").textContent = "Set in the compose file.";
  sField("upload_only").disabled = !!s.upload_only_from_env;
  const unseen = unseenLists.map((k) => LIST_FIELDS[k].name);
  $("s-upload-only-note").textContent = s.upload_only_from_env ? "Set in the compose file."
    : unseen.length === 3 ? "This token isn't allowed to see any of these, so they're already hidden. You may as well turn this on."
    : unseen.length ? `This token isn't allowed to see ${unseen.join(" or ")}, so they're already hidden.` : "";
  $("s-upload-only-note").hidden = !$("s-upload-only-note").textContent;
  $("s-token").readOnly = !!s.token_from_env;
  $("s-token").placeholder = s.token_from_env ? "Set in the compose file" : "Paste a token to replace the saved one";
  $("s-store-note").textContent = s.token_from_env ? ""
    : s.server
    ? "It's saved in Scan Station's data folder, and cleared if the address changes."
    : `It's saved in the ${s.token_store}.`;
  // In the container the copy folder comes only from SCANSTATION_COPY_DIR.
  $("s-copy_folder").readOnly = s.server;
  if (s.server) $("s-copy_folder").value = s.copy_dir_from_env;
  $("s-copy_folder").placeholder = s.server ? "Not set (SCANSTATION_COPY_DIR)" : "Blank: no copy";
  showFolderPicker(s.server);
  $("s-copy-hint").textContent = s.server
    ? "Set in the compose file (SCANSTATION_COPY_DIR)."
    : "A full path, like /Users/you/Documents/Scans.";
  $("s-paperless_url").title = s.paperless_url_from_env ? "Set by SCANSTATION_PAPERLESS_URL" : "";
  $("s-token-state").textContent = s.token_problem ? s.token_problem
    : s.token_from_env ? "Set in the compose file."
    : s.token_saved ? "Saved." : "No token saved yet.";
  $("s-token-state").className = "hint " + (s.token_saved ? "ok" : "bad");
}

async function openSettings(welcome = false) {
  $("s-error").textContent = "";
  $("s-test-result").textContent = "";
  $("s-welcome").hidden = !welcome;
  try { fillSettings(await api("/api/settings")); } catch (err) { $("s-error").textContent = err.message; }
  $("settings").hidden = false;
  if (welcome) showSection("s-sec-paperless");
  // Refresh the list of connected scanners without holding the sheet up.
  checkScanner().then(() => { if (!$("settings").hidden) fillScannerChoice($("s-scanner").value); });
}

const closeSettings = () => { $("settings").hidden = true; };

// In the Mac app the copy folder is picked in a Finder window; elsewhere it's typed.
const folderPicker = () => window.pywebview && window.pywebview.api && window.pywebview.api.choose_folder;
function showFolderPicker(server = false) {
  const picker = !server && !!folderPicker();
  $("s-copy-choose").hidden = !picker;
  $("s-copy-clear").hidden = !picker || !$("s-copy_folder").value;
  if (picker) {
    $("s-copy_folder").readOnly = true;
    $("s-copy_folder").placeholder = "No folder chosen: no copies";
  }
}
window.addEventListener("pywebviewready", () => showFolderPicker());
$("s-copy-choose").addEventListener("click", async () => {
  const folder = await window.pywebview.api.choose_folder($("s-copy_folder").value);
  if (folder) $("s-copy_folder").value = folder;
  showFolderPicker();
});
$("s-copy-clear").addEventListener("click", () => { $("s-copy_folder").value = ""; showFolderPicker(); });

// One section of Settings at a time.
function showSection(id) {
  for (const f of document.querySelectorAll(".s-sections fieldset")) f.hidden = f.id !== id;
  for (const b of document.querySelectorAll(".s-nav button")) b.setAttribute("aria-selected", b.dataset.section === id);
}
for (const b of document.querySelectorAll(".s-nav button")) b.addEventListener("click", () => showSection(b.dataset.section));
showSection("s-sec-paperless");
// A field the browser won't accept (a bad address) may be in a section that isn't showing.
$("settings-form").addEventListener("invalid", (e) => {
  showSection(e.target.closest("fieldset").id);
  setTimeout(() => e.target.reportValidity());  // now it's showing, point at it
}, true);
$("s-close").addEventListener("click", () => closeSettings());

async function saveSettings() {
  const values = {};
  for (const key of SETTING_IDS) {
    const f = sField(key);
    values[key] = f.type === "checkbox" ? f.checked
      : (f.type === "url" || f.type === "text" || key === "scanner" || key === "scanner_button.preset") ? f.value
      : Number(f.value);
  }
  let s = await post("/api/settings", { values });
  const forgotten = s.token_forgotten;
  if ($("s-token").value.trim()) s = await post("/api/settings/token", { token: $("s-token").value.trim() });
  else if (forgotten) {
    fillSettings(s);
    throw new Error("The address changed, so Scan Station cleared the saved token to keep it safe. Paste the token again, then press Save.");
  }
  fillSettings(s);
  return s;
}

for (const input of document.querySelectorAll(".sheet input[type=range]")) {
  input.addEventListener("input", () => showRange(input));
}
$("open-settings").addEventListener("click", () => openSettings());
$("s-cancel").addEventListener("click", closeSettings);
$("settings").addEventListener("click", (e) => { if (e.target === $("settings")) closeSettings(); });
$("settings").addEventListener("keydown", (e) => { if (e.key === "Escape") closeSettings(); });
$("settings-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  $("s-error").textContent = "";
  try {
    await saveSettings();
    closeSettings();
    checkScanner();  // the scanner choice, and with it its profile, may have changed
    loadMeta();  // the Paperless address or token may have changed
  } catch (err) { $("s-error").textContent = err.message; }
});
$("s-test").addEventListener("click", async () => {
  $("s-error").textContent = "";
  $("s-test-result").className = "hint";
  $("s-test-result").textContent = "Saving and checking…";
  try {
    await saveSettings();  // test what is on screen, not what was saved before
    const r = await post("/api/settings/test");
    $("s-test-result").textContent = `Settings saved. ${r.message}`;  // so Cancel doesn't surprise
    $("s-test-result").className = "hint " + (r.ok ? "ok" : "bad");
    loadMeta();  // it saved the settings, so the page behind may need to change
  } catch (err) { $("s-test-result").textContent = ""; $("s-error").textContent = err.message; }
});
$("s-reset").addEventListener("click", async () => {
  if (!confirm("Put every setting back to how it came? The Paperless address, token and chosen scanner stay.")) return;
  try { fillSettings(await post("/api/settings/reset")); loadMeta(); } catch (err) { $("s-error").textContent = err.message; }
});

// ------------------------------------------------------------ start

// Scans that start without this page (the scanner's own button, another device) and uploads
// finishing: a cheap check every 2 seconds while the page is in view.
async function watchChanges() {
  if (polling || document.hidden) return;
  try {
    const now = await api("/api/changes");
    // A USB device came or went (the scanner unplugged, or switched off and on): look again.
    if (now.usb && watchChanges.usb && now.usb !== watchChanges.usb) checkScanner();
    watchChanges.usb = now.usb;
    if (!now.running && now.changes === state.changes) return;
    await flushMeta();  // a title being typed is saved to its own document first
    await refresh();
    if (busy()) poll();
  } catch { /* server restarting */ }
}

(async function start() {
  try { await refresh(); } catch (err) {
    showError(`${err.message.replace(/, then try again\.$/, "")}, then reload this page.`);
    return;
  }
  initSettings();
  if (busy()) poll();
  setInterval(watchChanges, 2000);
  document.addEventListener("visibilitychange", watchChanges);
  // First run: nothing to upload to yet, so start on Settings.
  const settings = await api("/api/settings").catch(() => null);
  if (settings && (!settings.values.paperless_url || !settings.token_saved)) openSettings(true);
  else loadMeta();
  checkScanner();
  $("logout").hidden = !(settings && settings.login);
  if ("serviceWorker" in navigator && window.isSecureContext) {
    navigator.serviceWorker.register("/sw.js").catch(() => {});
  }
})();

// ------------------------------------------------------------ scanner

let scanner = { devices: [] };

async function checkScanner() {
  if ((state.scan && state.scan.running) || checkScanner.busy) return;
  checkScanner.busy = true;
  $("scanner-again").disabled = true;
  try {
    scanner = await api("/api/scanner").catch(() => ({ found: false, detail: "Couldn't check for a scanner", devices: [] }));
  } finally {
    checkScanner.busy = false;
    $("scanner-again").disabled = false;
  }
  $("scanner-again").hidden = !!scanner.found;
  $("scanner").textContent = scanner.detail;
  $("scanner").className = scanner.found ? "pill ready" : "pill error";
  $("scanner").title = scanner.found ? "Ready" : "";
  scannerReady = !!scanner.found;
  scannerChecked = true;
  render();
  // Keep looking while there is none, so plugging one in enables scanning.
  clearTimeout(checkScanner.again);
  if (!scanner.found) checkScanner.again = setTimeout(checkScanner, 15000);
  $("untested").hidden = !scanner.found || scanner.tested;
  // Offer only the sides this scanner can do.
  if (scanner.found && scanner.sources) {
    const current = $("source").value;
    fillSelect($("source"), scanner.sources, scanner.sources.includes(current) ? current : scanner.sources[0], sourceLabel);
    showOptionsSummary();
  }
}

function fillScannerChoice(saved) {
  const options = [{ key: "", text: "Automatic" }, ...scanner.devices.map((d) => ({
    key: d.key, text: `${d.description} (${d.backend}${d.tested ? ", tested" : ", untested"})` }))];
  if (saved && !scanner.devices.some((d) => d.key === saved)) {
    options.push({ key: saved, text: `${saved.split("|")[1] || saved} (not connected)` });
  }
  const select = $("s-scanner");
  select.innerHTML = "";
  for (const o of options) select.append(el("option", { value: o.key, textContent: o.text, selected: o.key === saved }));
}

$("scanner-again").addEventListener("click", () => {
  $("scanner").textContent = "Looking for the scanner…";
  $("scanner").className = "pill";
  checkScanner();
});
