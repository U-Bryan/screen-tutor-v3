/* Screen Tutor v3 Frontend — Live Streaming Markdown + Offline KaTeX + PyWebView Bridge */

const state = {
  modes: [],
  providers: [],
  config: null,
  history: [],
  idx: -1,
};

let streamRenderQueued = false;
const $ = (id) => document.getElementById(id);

// ── Math-Safe Markdown + Offline KaTeX Renderer ──────────────────────────────

function renderLatex(tex, displayMode) {
  try {
    return katex.renderToString(tex.trim(), {
      displayMode: !!displayMode,
      throwOnError: false,
      strict: false,
      trust: false,
    });
  } catch (e) {
    return `<code>${escapeHtml(tex)}</code>`;
  }
}

function escapeHtml(s) {
  return String(s || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function renderMathMarkdown(rawText) {
  if (!rawText) return "";
  const stashed = [];
  const stash = (html) => {
    const id = `STUTORTOKEN${stashed.length}END`;
    stashed.push({ id, html });
    return id;
  };

  let text = String(rawText).replace(/```([\w-]*)\n([\s\S]*?)```/g, (m, lang, code) => {
    const l = (lang || "").trim().toLowerCase();
    if (l === "latex" || l === "tex" || l === "math") {
      return stash(renderLatex(code, true));
    }
    return stash(`<pre><code>${escapeHtml(code)}</code></pre>`);
  });

  text = text.replace(/`([^`\n]+)`/g, (m, code) => stash(`<code>${escapeHtml(code)}</code>`));
  text = text.replace(/\\\$/g, () => stash("$"));
  text = text.replace(/\$\$([\s\S]+?)\$\$/g, (m, tex) => stash(renderLatex(tex, true)));
  text = text.replace(/\\\[([\s\S]+?)\\\]/g, (m, tex) => stash(renderLatex(tex, true)));
  text = text.replace(/\\\(([\s\S]+?)\\\)/g, (m, tex) => stash(renderLatex(tex, false)));
  text = extractInlineDollars(text, (tex) => stash(renderLatex(tex, false)));

  let html = marked.parse(text, { breaks: true, gfm: true });
  for (let i = stashed.length - 1; i >= 0; i--) {
    html = html.split(stashed[i].id).join(stashed[i].html);
  }
  return html;
}

function extractInlineDollars(text, replacer) {
  if (!text.includes("$")) return text;
  let out = "";
  let i = 0;
  const n = text.length;
  while (i < n) {
    if (text[i] !== "$") {
      out += text[i++];
      continue;
    }
    if (i + 1 >= n || /\s/.test(text[i + 1]) || text[i + 1] === "$") {
      out += "$";
      i++;
      continue;
    }
    let closeIdx = -1;
    for (let j = i + 1; j < n; j++) {
      if (text[j] === "\n" && text[j + 1] === "\n") break;
      if (text[j] === "$") {
        const prev = text[j - 1];
        const next = j + 1 < n ? text[j + 1] : "";
        if (!/\s/.test(prev) && !/[(\[{]/.test(prev) && !/\d/.test(next)) {
          const cand = text.slice(i + 1, j);
          if (!/^\d[\d,]*(?:\.\d+)?\s+(?:and|or|to|for|is|was|per|each)\b/i.test(cand)) {
            closeIdx = j;
            break;
          }
        }
      }
    }
    if (closeIdx !== -1) {
      out += replacer(text.slice(i + 1, closeIdx));
      i = closeIdx + 1;
    } else {
      out += "$";
      i++;
    }
  }
  return out;
}

function renderFinalAnswer(raw) {
  const s = String(raw || "").trim();
  if (!s) return "";
  if (s.includes("$") || s.includes("\\(") || s.includes("\\[")) {
    return renderMathMarkdown(s);
  }
  return renderLatex(s, true);
}

// ── UI Rendering ─────────────────────────────────────────────────────────────

function currentEntry() {
  return state.idx >= 0 && state.idx < state.history.length ? state.history[state.idx] : null;
}

function modeLabel(mid) {
  const found = state.modes.find((m) => m.id === mid);
  return found ? found.name : mid;
}

function scheduleStreamRender() {
  if (streamRenderQueued) return;
  streamRenderQueued = true;
  setTimeout(() => {
    streamRenderQueued = false;
    renderAll(true);
  }, 55);
}

function renderAll(preserveScroll = false) {
  const ws = $("workspace");
  const atBottom = ws.scrollTop + ws.clientHeight >= ws.scrollHeight - 40;

  const entry = currentEntry();
  const total = state.history.length;
  $("hist-label").textContent = total ? `${state.idx + 1}/${total}` : "0/0";
  $("btn-prev").disabled = state.idx <= 0;
  $("btn-next").disabled = state.idx < 0 || state.idx >= total - 1;

  if (!entry) {
    $("empty-state").classList.remove("hidden");
    $("entry-view").classList.add("hidden");
    $("footer").classList.add("hidden");
    return;
  }

  $("empty-state").classList.add("hidden");
  $("entry-view").classList.remove("hidden");
  $("footer").classList.remove("hidden");

  if (entry.mode) $("mode-select").value = entry.mode;
  if (entry.provider) $("provider-select").value = entry.provider;

  // Ask / Stop button state
  const isBusy = !!entry.running;
  const sendBtn = $("btn-send-or-stop");
  sendBtn.textContent = isBusy ? "Stop" : "Ask";
  sendBtn.className = isBusy ? "btn btn-danger" : "btn btn-primary";
  $("followup-input").disabled = isBusy;

  // Status bar
  if (entry.status) {
    $("status-bar").classList.remove("hidden");
    $("status-text").textContent = entry.status;
  } else {
    $("status-bar").classList.add("hidden");
  }

  // Error bar
  if (entry.error) {
    $("error-bar").classList.remove("hidden");
    $("error-text").textContent = entry.error;
  } else {
    $("error-bar").classList.add("hidden");
  }

  const isSolve = entry.mode === "solve";
  const kb = entry.byte_size ? Math.max(1, Math.round(entry.byte_size / 1024)) : 0;
  const dimText = entry.orig_width ? `${entry.orig_width}×${entry.orig_height} px • ${kb} KB` : "";

  if (isSolve) {
    $("compact-strip").classList.add("hidden");
    $("trans-card").classList.remove("hidden");

    if (entry.preview_uri) {
      $("crop-wrap").classList.remove("hidden");
      $("crop-img").src = entry.preview_uri;
      $("crop-meta").textContent = dimText;
    } else {
      $("crop-wrap").classList.add("hidden");
    }

    if (entry.ocr_engine) {
      $("ocr-badge").classList.remove("hidden");
      $("ocr-badge").textContent = entry.ocr_engine;
    } else {
      $("ocr-badge").classList.add("hidden");
    }
    const transText = entry.transcription_latex || (entry.running ? "_Analyzing capture…_" : "");
    $("trans-rendered").innerHTML = renderMathMarkdown(transText);

    // Hero Final Answer Card
    if (entry.final_answer_latex) {
      $("answer-card").classList.remove("hidden");
      $("final-answer-rendered").innerHTML = renderFinalAnswer(entry.final_answer_latex);
      const vb = $("verify-badge");
      if (entry.verified) {
        vb.className = "chip chip-verified";
        vb.textContent = "SymPy Verified ✓";
      } else if (entry.needs_sympy) {
        vb.className = "chip chip-unverified";
        vb.textContent = "Unverified (LLM only)";
      } else {
        vb.className = "chip chip-muted";
        vb.textContent = "Direct Answer";
      }
      const meta = [];
      if (entry.model) meta.push(entry.model);
      if (entry.elapsed_s) meta.push(`${entry.elapsed_s.toFixed(1)}s`);
      if (entry.attempts > 1) meta.push(`auto-corrected (${entry.attempts} tries)`);
      $("meta-line").textContent = meta.join("  •  ");
    } else {
      $("answer-card").classList.add("hidden");
    }

    $("body-card-title").textContent = "Step-by-Step Solution";
    $("body-card-header").classList.remove("hidden");
  } else {
    // General modes (Explain / OCR / Code / Translate / Summary)
    $("trans-card").classList.add("hidden");
    $("answer-card").classList.add("hidden");
    $("compact-strip").classList.remove("hidden");

    if (entry.preview_uri) {
      $("compact-thumb-wrap").classList.remove("hidden");
      $("compact-img").src = entry.preview_uri;
    } else {
      $("compact-thumb-wrap").classList.add("hidden");
    }
    $("compact-mode-title").textContent = modeLabel(entry.mode);
    const meta = [];
    if (dimText) meta.push(dimText);
    if (entry.model) meta.push(entry.model);
    if (entry.elapsed_s) meta.push(`${entry.elapsed_s.toFixed(1)}s`);
    $("compact-meta").textContent = meta.join("  •  ");
    $("body-card-header").classList.add("hidden");
  }

  // Body card (steps or general streamed answer)
  if (entry.body_markdown) {
    $("body-card").classList.remove("hidden");
    $("body-rendered").innerHTML = renderMathMarkdown(entry.body_markdown);
  } else {
    $("body-card").classList.add("hidden");
  }

  // SymPy Proof drawer
  if (isSolve && (entry.sympy_code || entry.sympy_error)) {
    $("sympy-drawer").classList.remove("hidden");
    $("sympy-summary-detail").textContent = entry.verified
      ? "Check passed"
      : entry.sympy_error
        ? "Worker error"
        : "Not verified";
    $("sympy-check-text").textContent =
      entry.check_detail || entry.sympy_error || "Executed in sandboxed local SymPy worker.";
    $("sympy-expr-line").textContent = entry.sympy_str ? `SymPy FINAL_EXPR = ${entry.sympy_str}` : "";
    $("sympy-code-pre").textContent = entry.sympy_code || "";
  } else {
    $("sympy-drawer").classList.add("hidden");
  }

  // Follow-ups
  const fu = $("followups");
  fu.innerHTML = "";
  for (const turn of entry.followups || []) {
    const qDiv = document.createElement("div");
    qDiv.className = "followup-q";
    qDiv.innerHTML = `<strong>You:</strong> ${escapeHtml(turn.q)}`;
    fu.appendChild(qDiv);

    const aDiv = document.createElement("div");
    aDiv.className = "card math-content";
    aDiv.innerHTML = turn.a
      ? renderMathMarkdown(turn.a)
      : `<div class="status-bar" style="margin:0"><div class="spinner"></div><span>Streaming…</span></div>`;
    fu.appendChild(aDiv);
  }

  if (!entry._editing) {
    $("trans-editor").classList.add("hidden");
    $("trans-rendered").classList.remove("hidden");
  }

  if (preserveScroll && atBottom) {
    ws.scrollTop = ws.scrollHeight;
  }
}

// ── Python -> JS Event Bus ───────────────────────────────────────────────────

window.__stEvent = function (type, payload) {
  if (type === "init") {
    state.modes = payload.modes || [];
    state.providers = payload.providers || [];
    state.config = payload.config || {};
    populateDropdowns();
    $("btn-pin").classList.toggle("active", !!state.config.pinned);
    if (state.config.hotkeys && state.config.hotkeys.capture) {
      $("hk-cap-hint").textContent = state.config.hotkeys.capture;
    }
    return;
  }

  if (type === "new_entry") {
    state.history.push(payload);
    if (state.history.length > 25) state.history.shift();
    state.idx = state.history.length - 1;
    renderAll(false);
    $("workspace").scrollTop = 0;
    return;
  }

  if (type === "update_entry") {
    const target = state.history.find((e) => e.id === payload.id);
    if (target) {
      Object.assign(target, payload.patch || {});
      renderAll(true);
    }
    return;
  }

  if (type === "body_chunk") {
    const target = state.history.find((e) => e.id === payload.id);
    if (target) {
      target.body_markdown = (target.body_markdown || "") + (payload.delta || "");
      scheduleStreamRender();
    }
    return;
  }

  if (type === "followup_chunk") {
    const target = state.history.find((e) => e.id === payload.id);
    if (target && target.followups && target.followups.length) {
      const last = target.followups[target.followups.length - 1];
      last.a = (last.a || "") + (payload.delta || "");
      scheduleStreamRender();
    }
    return;
  }

  if (type === "followup_done") {
    const target = state.history.find((e) => e.id === payload.id);
    if (target) {
      target.running = false;
      if (payload.error && target.followups && target.followups.length) {
        target.followups[target.followups.length - 1].a = payload.error;
      }
      renderAll(true);
    }
    return;
  }

  if (type === "toast_error") {
    const entry = currentEntry();
    if (entry) {
      entry.error = payload.message;
      entry.status = "";
      entry.running = false;
      renderAll(false);
    } else {
      alert(payload.message);
    }
  }
};

function populateDropdowns() {
  const mSel = $("mode-select");
  mSel.innerHTML = "";
  for (const m of state.modes) {
    const opt = document.createElement("option");
    opt.value = m.id;
    opt.textContent = m.short;
    mSel.appendChild(opt);
  }
  if (state.config && state.config.mode) mSel.value = state.config.mode;

  const pSel = $("provider-select");
  pSel.innerHTML = "";
  for (const p of state.providers) {
    const opt = document.createElement("option");
    opt.value = p.id;
    opt.textContent = p.label;
    pSel.appendChild(opt);
  }
  if (state.config && state.config.provider) pSel.value = state.config.provider;
}

// ── User Actions ─────────────────────────────────────────────────────────────

function api() { return window.pywebview && window.pywebview.api; }

function flashBtn(btn, label) {
  const orig = btn.textContent;
  btn.textContent = label;
  setTimeout(() => { btn.textContent = orig; }, 1200);
}

$("btn-capture").onclick = () => api()?.trigger_capture();
$("btn-empty-capture").onclick = () => api()?.trigger_capture();
$("btn-paste").onclick = () => api()?.trigger_clipboard();
$("btn-empty-paste").onclick = () => api()?.trigger_clipboard();

$("btn-prev").onclick = () => { if (state.idx > 0) { state.idx--; renderAll(false); } };
$("btn-next").onclick = () => { if (state.idx < state.history.length - 1) { state.idx++; renderAll(false); } };

$("mode-select").onchange = () => {
  const entry = currentEntry();
  api()?.set_mode_and_provider($("mode-select").value, $("provider-select").value, entry ? entry.id : "");
};
$("provider-select").onchange = () => {
  const entry = currentEntry();
  api()?.set_mode_and_provider($("mode-select").value, $("provider-select").value, entry ? entry.id : "");
};

$("btn-pin").onclick = async () => {
  const next = !$("btn-pin").classList.contains("active");
  $("btn-pin").classList.toggle("active", next);
  await api()?.set_pinned(next);
};

function submitManual() {
  const text = $("manual-input").value.trim();
  if (!text) return;
  $("manual-input").value = "";
  api()?.run_manual_text(text);
}
$("btn-manual-run").onclick = submitManual;
$("manual-input").addEventListener("keydown", (e) => { if (e.key === "Enter") submitManual(); });

// Edit Transcription inline
$("btn-edit-latex").onclick = () => {
  const entry = currentEntry();
  if (!entry) return;
  entry._editing = true;
  $("trans-textarea").value = entry.transcription_latex || "";
  $("editor-live-preview").innerHTML = renderMathMarkdown($("trans-textarea").value);
  $("trans-rendered").classList.add("hidden");
  $("trans-editor").classList.remove("hidden");
  $("trans-textarea").focus();
};
$("trans-textarea").oninput = () => {
  $("editor-live-preview").innerHTML = renderMathMarkdown($("trans-textarea").value);
};
$("btn-cancel-edit").onclick = () => {
  const entry = currentEntry();
  if (entry) entry._editing = false;
  $("trans-editor").classList.add("hidden");
  $("trans-rendered").classList.remove("hidden");
};
$("btn-resolve-edited").onclick = () => {
  const entry = currentEntry();
  if (!entry) return;
  const edited = $("trans-textarea").value.trim();
  if (!edited) return;
  entry._editing = false;
  entry.transcription_latex = edited;
  $("trans-editor").classList.add("hidden");
  $("trans-rendered").classList.remove("hidden");
  api()?.resolve_edited(entry.id, edited);
};

$("btn-retry").onclick = () => {
  const entry = currentEntry();
  if (entry) api()?.retry_entry(entry.id);
};

// Copy actions
$("btn-copy-latex").onclick = async () => {
  const entry = currentEntry();
  if (!entry) return;
  await api()?.copy_text(entry.final_answer_latex || entry.sympy_latex || "");
  flashBtn($("btn-copy-latex"), "Copied!");
};
$("btn-copy-all").onclick = async () => {
  const entry = currentEntry();
  if (!entry) return;
  const parts = [];
  if (entry.transcription_latex) parts.push(`**Transcription:**\n${entry.transcription_latex}`);
  if (entry.final_answer_latex) parts.push(`**Final Answer:**\n${entry.final_answer_latex}`);
  if (entry.body_markdown) parts.push(entry.body_markdown);
  await api()?.copy_text(parts.join("\n\n"));
  flashBtn($("btn-copy-all"), "Copied!");
};
$("btn-compact-copy").onclick = async () => {
  const entry = currentEntry();
  if (!entry) return;
  await api()?.copy_text(entry.body_markdown || "");
  flashBtn($("btn-compact-copy"), "Copied!");
};

// Follow-up or Stop
function sendFollowupOrStop() {
  const entry = currentEntry();
  if (!entry) return;
  if (entry.running) {
    api()?.cancel_active();
    return;
  }
  const q = $("followup-input").value.trim();
  if (!q) return;
  $("followup-input").value = "";
  entry.running = true;
  entry.followups = entry.followups || [];
  entry.followups.push({ q, a: "" });
  renderAll(true);
  api()?.ask_followup(entry.id, q);
}
$("btn-send-or-stop").onclick = sendFollowupOrStop;
$("followup-input").addEventListener("keydown", (e) => { if (e.key === "Enter") sendFollowupOrStop(); });

// Lightbox zoom
function openLightbox() {
  const entry = currentEntry();
  if (!entry || !entry.preview_uri) return;
  $("lightbox-img").src = entry.preview_uri;
  $("lightbox").classList.remove("hidden");
}
$("crop-wrap").onclick = openLightbox;
$("compact-thumb-wrap").onclick = openLightbox;
$("btn-close-lightbox").onclick = () => $("lightbox").classList.add("hidden");
$("lightbox").onclick = (e) => { if (e.target === $("lightbox")) $("lightbox").classList.add("hidden"); };

// Drag & Drop + Paste directly into window
const dropzone = $("dropzone");
document.addEventListener("dragover", (e) => { e.preventDefault(); dropzone?.classList.add("drag-over"); });
document.addEventListener("dragleave", () => dropzone?.classList.remove("drag-over"));
document.addEventListener("drop", (e) => {
  e.preventDefault();
  dropzone?.classList.remove("drag-over");
  const file = e.dataTransfer?.files?.[0];
  if (file && file.type.startsWith("image/")) {
    const reader = new FileReader();
    reader.onload = () => api()?.run_image_data_uri(String(reader.result));
    reader.readAsDataURL(file);
  }
});
document.addEventListener("paste", (e) => {
  const items = e.clipboardData?.items || [];
  for (const it of items) {
    if (it.type.startsWith("image/")) {
      e.preventDefault();
      const file = it.getAsFile();
      if (file) {
        const reader = new FileReader();
        reader.onload = () => api()?.run_image_data_uri(String(reader.result));
        reader.readAsDataURL(file);
      }
      return;
    }
  }
});

// ── Settings Modal ───────────────────────────────────────────────────────────

async function openSettings() {
  const data = await api()?.get_settings();
  if (!data) return;
  $("set-mistral-ocr").checked = data.ocr_mode === "mistral_ocr";
  $("set-sympy").checked = !!data.verify_sympy;
  $("set-target-lang").value = data.target_language || "English";
  $("set-custom-url").value = data.custom_base_url || "";
  $("set-hk-capture").value = data.hotkeys?.capture || "Ctrl+Shift+Space";
  $("set-hk-clipboard").value = data.hotkeys?.clipboard || "Ctrl+Shift+V";
  $("set-hk-toggle").value = data.hotkeys?.toggle || "Ctrl+Shift+H";
  $("set-autostart").checked = !!data.autostart;

  const container = $("settings-providers");
  container.innerHTML = "";
  for (const p of data.providers) {
    const row = document.createElement("div");
    row.className = "prov-row";
    const keyPh = p.has_key
      ? "•••••••• (saved — leave blank to keep)"
      : p.key_fallback
        ? `Optional (uses ${p.key_fallback} key)`
        : p.requires_key
          ? "Paste API key…"
          : "Optional";
    row.innerHTML = `
      <label>${escapeHtml(p.label)}</label>
      <input type="password" data-key-prov="${p.id}" placeholder="${escapeHtml(keyPh)}" />
      <input type="text" data-model-prov="${p.id}" value="${escapeHtml(p.model_override || "")}" placeholder="${escapeHtml(p.default_model)}" />
    `;
    container.appendChild(row);
  }
  $("settings-modal").classList.remove("hidden");
}

function closeSettings() { $("settings-modal").classList.add("hidden"); }

$("btn-settings").onclick = openSettings;
$("btn-err-settings").onclick = openSettings;
$("btn-close-settings").onclick = closeSettings;
$("btn-cancel-settings").onclick = closeSettings;

$("btn-save-settings").onclick = async () => {
  const newKeys = {};
  const models = {};
  document.querySelectorAll("[data-key-prov]").forEach((el) => {
    const v = el.value.trim();
    if (v) newKeys[el.dataset.keyProv] = v;
  });
  document.querySelectorAll("[data-model-prov]").forEach((el) => {
    const v = el.value.trim();
    if (v) models[el.dataset.modelProv] = v;
  });
  await api()?.save_settings({
    ocr_mode: $("set-mistral-ocr").checked ? "mistral_ocr" : "vision",
    verify_sympy: $("set-sympy").checked,
    target_language: $("set-target-lang").value.trim() || "English",
    new_keys: newKeys,
    models,
    custom_base_url: $("set-custom-url").value.trim(),
    hotkeys: {
      capture: $("set-hk-capture").value.trim(),
      clipboard: $("set-hk-clipboard").value.trim(),
      toggle: $("set-hk-toggle").value.trim(),
    },
    autostart: $("set-autostart").checked,
  });
  closeSettings();
};

document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") {
    if (!$("lightbox").classList.contains("hidden")) $("lightbox").classList.add("hidden");
    else if (!$("settings-modal").classList.contains("hidden")) closeSettings();
  }
});

window.addEventListener("pywebviewready", () => { api()?.on_frontend_ready(); });
