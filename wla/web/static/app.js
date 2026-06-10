"use strict";
const $ = (id) => document.getElementById(id);
const BUSY = ["logging_in", "listing", "scraping", "paused", "stopping"];
const selected = new Set();   // toc_guids of checked tree nodes
let lastTree = [];
let lastBusy = false;
let lastPubUrl = null;

async function post(path, body) {
  try {
    const r = await fetch("/api" + path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body || {}),
    });
    if (r.status === 409) { const j = await r.json(); flash(`busy (${j.activity}) — try again when idle`); }
    return r.ok;
  } catch (e) { return false; }
}

let _flash = "";
function flash(msg) { _flash = msg; setTimeout(() => { if (_flash === msg) _flash = ""; }, 4000); }

// --- wire buttons -----------------------------------------------------------
$("login").onclick = () => post("/login");
$("confirm").onclick = () => post("/login/confirm");
$("go").onclick = () => { const u = $("puburl").value.trim(); if (u) post("/publication", { url: u }); };
$("scrapeAll").onclick = () => post("/scrape", { scope: "all" });
$("scrapeSel").onclick = () => {
  const ids = [...selected];
  if (ids.length) post("/scrape", { scope: "selected", nodeids: ids });
};
$("selAll").onchange = (e) => {
  if (e.target.checked) lastTree.forEach((t) => selected.add(t.nodeid));
  else selected.clear();
  _rowsKey = "";
  renderTree(lastTree, lastBusy);
  updateSelUi();
};
$("pause").onclick = () => post("/pause");
$("resume").onclick = () => post("/resume");
$("stop").onclick = () => post("/stop");
$("retryAll").onclick = () => post("/retry", {});
$("build").onclick = () => post("/build");
$("applyPacing").onclick = () =>
  post("/pacing", { min: parseFloat($("pmin").value), max: parseFloat($("pmax").value) });
$("puburl").addEventListener("keydown", (e) => { if (e.key === "Enter") $("go").click(); });

// --- render -----------------------------------------------------------------
function focused(el) { return document.activeElement === el; }

function render(s) {
  const busy = BUSY.includes(s.activity);
  const havePub = !!s.publication_url;
  lastBusy = busy;
  if (s.publication_url !== lastPubUrl) { selected.clear(); lastPubUrl = s.publication_url; }

  $("loginDot").className = "dot" + (s.logged_in ? " on" : "");
  $("activity").textContent = _flash || s.activity;
  $("activity").className = "pill " + s.activity;
  $("publication").textContent = s.publication ? s.publication : "no publication loaded";

  $("login").disabled = busy;
  $("confirm").hidden = !s.can_confirm_login;
  $("go").disabled = busy;
  $("scrapeAll").disabled = busy || !havePub;
  $("retryAll").disabled = busy || !havePub;
  $("build").disabled = busy;
  $("pause").hidden = s.activity === "paused";
  $("resume").hidden = s.activity !== "paused";
  $("pause").disabled = s.activity !== "scraping";
  $("stop").disabled = !(s.activity === "scraping" || s.activity === "paused");

  if (!focused($("pmin"))) $("pmin").value = s.pacing.min;
  if (!focused($("pmax"))) $("pmax").value = s.pacing.max;

  const ov = s.overall || {};
  const showOv = s.activity === "scraping" || s.activity === "paused" || (ov.total > 0);
  $("overall").hidden = !showOv;
  if (showOv) {
    const denom = ov.total || 1, n = (ov.done || 0) + (ov.failed || 0);
    $("overallBar").style.width = Math.min(100, (n / denom) * 100) + "%";
    $("overallText").textContent =
      `${ov.title ? ov.title + " — " : ""}${ov.done || 0} done · ${ov.failed || 0} failed · of ${ov.total || 0}`;
    $("current").textContent = s.current ? "→ " + s.current : "";
  }

  renderTree(s.tree || [], busy);
  updateSelUi();

  const log = $("log");
  const atBottom = log.scrollTop + log.clientHeight >= log.scrollHeight - 20;
  log.textContent = (s.log || []).join("\n");
  if (atBottom) log.scrollTop = log.scrollHeight;
}

let _rowsKey = "";
function renderTree(tree, busy) {
  const tbody = $("titleRows");
  lastTree = tree;
  if (!tree.length) {
    tbody.innerHTML = `<tr><td colspan="5" class="muted">No entries — load a publication
      and expand ▸ the Table of Contents.</td></tr>`;
    _rowsKey = "";
    return;
  }
  const key = JSON.stringify(tree.map((t) =>
    [t.nodeid, t.depth, t.expanded, t.loaded, t.has_children, t.done, t.failed, t.total, t.status]))
    + busy + "|" + [...selected].join(",");
  if (key === _rowsKey) return;
  _rowsKey = key;

  tbody.innerHTML = tree.map((t) => {
    const total = t.total == null ? "—" : t.total;
    const pct = t.total ? Math.min(100, (t.done / t.total) * 100) : 0;
    const cls = "badge " + String(t.status).replace(/ /g, "_");
    const canRetry = t.failed > 0 && !busy;
    const pad = 6 + t.depth * 20;
    const toggle = t.has_children
      ? `<button class="tw" data-act="toggle" data-id="${t.nodeid}" title="${t.expanded ? "collapse" : "expand"}">${t.expanded ? "▾" : "▸"}</button>`
      : `<span class="tw-leaf"></span>`;
    return `<tr>
      <td class="sel"><input type="checkbox" class="rowsel" data-id="${t.nodeid}" ${selected.has(t.nodeid) ? "checked" : ""}></td>
      <td><span class="tlabel" style="padding-left:${pad}px">${toggle}<span class="${t.is_doc ? "" : "muted"}">${escapeHtml(t.label)}</span></span></td>
      <td class="num">${t.done}/${total}${t.failed ? ` · <span style="color:#e57">${t.failed}✗</span>` : ""}
        ${t.total ? `<div class="minibar"><div style="width:${pct}%"></div></div>` : ""}</td>
      <td><span class="${cls}">${escapeHtml(t.status)}</span></td>
      <td class="act">
        <button class="act-btn" ${busy ? "disabled" : ""} data-act="scrape" data-id="${t.nodeid}">Scrape</button>
        <button class="act-btn" ${canRetry ? "" : "disabled"} data-act="retry" data-id="${t.nodeid}">Retry</button>
      </td></tr>`;
  }).join("");

  tbody.querySelectorAll("button[data-act]").forEach((b) => {
    b.onclick = () => {
      const id = b.dataset.id;
      const act = b.dataset.act;
      if (act === "toggle") {
        const node = lastTree.find((t) => t.nodeid === id);
        post(node && node.expanded ? "/collapse" : "/expand", { nodeid: id });
      } else if (act === "scrape") {
        post("/scrape", { scope: "node", nodeid: id });
      } else {
        post("/retry", { nodeid: id });
      }
    };
  });
  tbody.querySelectorAll("input.rowsel").forEach((c) => {
    c.onchange = () => {
      if (c.checked) selected.add(c.dataset.id); else selected.delete(c.dataset.id);
      updateSelUi();
    };
  });
}

function updateSelUi() {
  const n = selected.size, totalT = lastTree.length;
  const sel = $("scrapeSel");
  if (sel) {
    sel.textContent = n ? `▶ Scrape selected (${n})` : "▶ Scrape selected";
    sel.disabled = lastBusy || n === 0;
  }
  // header reflects the VISIBLE rows it controls (selected nodes may be hidden
  // under collapsed parents, so selected.size can exceed the visible count)
  const visSel = lastTree.filter((t) => selected.has(t.nodeid)).length;
  const all = $("selAll");
  if (all) { all.checked = totalT > 0 && visSel === totalT; all.indeterminate = visSel > 0 && visSel < totalT; }
}

function escapeHtml(s) {
  return String(s).replace(/[&<>"]/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
}

async function refresh() {
  try {
    const r = await fetch("/api/state");
    if (r.ok) render(await r.json());
  } catch (e) {
    $("activity").textContent = "offline (server stopped?)";
  }
}
refresh();
setInterval(refresh, 1000);
