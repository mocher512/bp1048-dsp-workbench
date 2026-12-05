// Arylic DSP Workbench — Frontend Controller

const FILTER_TYPES = [
  { code: "PK", label: "PK (Peaking)" },
  { code: "LS", label: "LS (Low Shelf)" },
  { code: "HS", label: "HS (High Shelf)" },
  { code: "LP", label: "LP (Low Pass)" },
  { code: "HP", label: "HP (High Pass)" },
  { code: "BP", label: "BP (Band Pass)" },
  { code: "NH", label: "NH (Notch)" },
];

const TYPE_EQ = 0x0004;
const TYPE_GAIN = 0x000f;
const TYPE_DELAY = 0x0018;
const TYPE_VB = 0x000d;
const TYPE_USER_MODES = [0x0065, 0x0066];

let fullState = null;
let selectedEqId = null;
let eqDraft = null;
let parsedApo = null;
let toastTimer = null;

const $ = (id) => document.getElementById(id);

function showToast(msg, kind = "ok") {
  const el = $("toast");
  el.textContent = msg;
  el.className = `toast ${kind}`;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.add("hidden"), 4000);
}

async function api(path, options = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
  return data;
}

function getEffectsByType(types) {
  if (!fullState) return [];
  const arr = Array.isArray(types) ? types : [types];
  return fullState.effects.filter((e) => arr.includes(e.effect_type));
}

function getEffect(id) {
  return fullState?.effects.find((e) => e.effect_id === id) || null;
}

// ---------------------------------------------------------------------------
// Load state
// ---------------------------------------------------------------------------
async function loadState() {
  try {
    $("connDot").className = "logo-dot";
    $("deviceInfo").textContent = "Odczytywanie stanu DSP...";
    fullState = await api("/api/state");
    const d = fullState.device;
    const vid = d.vendor_id.toString(16).padStart(4, "0").toUpperCase();
    const pid = d.product_id.toString(16).padStart(4, "0").toUpperCase();
    $("connDot").className = "logo-dot connected";
    $("deviceInfo").textContent = `${d.manufacturer} ${d.product} (VID:${vid} PID:${pid}) • ${fullState.effects.length} bloków DSP`;

    const eqs = getEffectsByType(TYPE_EQ);
    if (!selectedEqId || !eqs.some((e) => e.effect_id === selectedEqId)) {
      const left = eqs.find((e) => e.name.toLowerCase().includes("left"));
      selectedEqId = (left || eqs[0])?.effect_id || null;
    }

    renderAll();
  } catch (err) {
    $("connDot").className = "logo-dot error";
    $("deviceInfo").textContent = `Błąd połączenia: ${err.message}`;
    showToast(err.message, "err");
  }
}

function renderAll() {
  renderEqSection();
  renderIoSection();
  renderFxSection();
}

// ---------------------------------------------------------------------------
// TAB 1: EQ & Biquad Frequency Response Chart
// ---------------------------------------------------------------------------
function renderEqSection() {
  const eqs = getEffectsByType(TYPE_EQ);
  const tabsEl = $("eqChannelTabs");
  tabsEl.innerHTML = "";

  eqs.forEach((e) => {
    const btn = document.createElement("button");
    btn.className = "ch-pill" + (e.effect_id === selectedEqId ? " active" : "");
    btn.textContent = `${e.name} (${e.state.active_count}/10)`;
    btn.onclick = () => {
      selectedEqId = e.effect_id;
      eqDraft = structuredClone(e.state);
      renderEqSection();
    };
    tabsEl.appendChild(btn);
  });

  const current = getEffect(selectedEqId);
  if (!current) return;
  if (!eqDraft || eqDraft._eid !== selectedEqId) {
    eqDraft = structuredClone(current.state);
    eqDraft._eid = selectedEqId;
  }

  $("eqBlockEnabled").checked = !!eqDraft.enabled;
  $("eqPreGain").value = Number(eqDraft.pre_gain_db || 0).toFixed(2);
  updateEqBadge();
  renderEqTable();
  drawEqChart();
}

function updateEqBadge() {
  const cnt = eqDraft.filters.filter((f) => f.enabled).length;
  $("eqActiveBadge").textContent = `${cnt} / 10 aktywnych pasm`;
}

function renderEqTable() {
  const tbody = $("eqTableBody");
  tbody.innerHTML = "";
  eqDraft.filters.forEach((f, idx) => {
    const tr = document.createElement("tr");
    if (!f.enabled) tr.className = "disabled-row";

    const typeOpts = FILTER_TYPES.map(
      (t) => `<option value="${t.code}" ${f.type === t.code ? "selected" : ""}>${t.label}</option>`
    ).join("");

    const hideGain = f.type === "LP" || f.type === "HP" || f.type === "BP" || f.type === "NH";

    tr.innerHTML = `
      <td><strong>F${idx + 1}</strong></td>
      <td><input type="checkbox" class="f-en" ${f.enabled ? "checked" : ""} /></td>
      <td><select class="f-type">${typeOpts}</select></td>
      <td><input type="number" class="f-freq" min="10" max="24000" step="1" value="${f.freq_hz}" /></td>
      <td><input type="number" class="f-q" min="0.1" max="25" step="0.01" value="${Number(f.q).toFixed(3)}" /></td>
      <td><input type="number" class="f-gain" min="-24" max="24" step="0.1" value="${Number(f.gain_db).toFixed(2)}" ${hideGain ? "disabled" : ""} /></td>
      <td><input type="range" class="f-slider" min="-18" max="18" step="0.1" value="${Number(f.gain_db)}" ${hideGain ? "disabled" : ""} /></td>
    `;

    tr.querySelector(".f-en").onchange = (ev) => {
      f.enabled = ev.target.checked;
      tr.className = f.enabled ? "" : "disabled-row";
      updateEqBadge();
      drawEqChart();
    };
    tr.querySelector(".f-type").onchange = (ev) => {
      f.type = ev.target.value;
      renderEqTable();
      drawEqChart();
    };
    tr.querySelector(".f-freq").oninput = (ev) => {
      f.freq_hz = Math.max(10, Math.min(24000, parseInt(ev.target.value || "1000", 10)));
      drawEqChart();
    };
    tr.querySelector(".f-q").oninput = (ev) => {
      f.q = Math.max(0.05, Math.min(30, parseFloat(ev.target.value || "0.707")));
      drawEqChart();
    };
    const gainInput = tr.querySelector(".f-gain");
    const slider = tr.querySelector(".f-slider");
    gainInput.oninput = (ev) => {
      f.gain_db = Math.max(-24, Math.min(24, parseFloat(ev.target.value || "0")));
      slider.value = f.gain_db;
      drawEqChart();
    };
    slider.oninput = (ev) => {
      f.gain_db = parseFloat(ev.target.value);
      gainInput.value = f.gain_db.toFixed(2);
      drawEqChart();
    };

    tbody.appendChild(tr);
  });
}

// RBJ Audio EQ Cookbook biquad magnitude response at frequency f (Hz)
function biquadMagDb(filter, f, fs = 48000) {
  const fc = Math.max(10, Math.min(fs / 2 - 10, filter.freq_hz || 1000));
  const Q = Math.max(0.05, filter.q || 0.707);
  const gain = filter.gain_db || 0;
  const w0 = (2 * Math.PI * fc) / fs;
  const cosw = Math.cos(w0);
  const sinw = Math.sin(w0);
  const A = Math.pow(10, gain / 40);
  const alpha = sinw / (2 * Q);

  let b0 = 1, b1 = 0, b2 = 0, a0 = 1, a1 = 0, a2 = 0;
  switch (filter.type) {
    case "PK":
      b0 = 1 + alpha * A; b1 = -2 * cosw; b2 = 1 - alpha * A;
      a0 = 1 + alpha / A; a1 = -2 * cosw; a2 = 1 - alpha / A;
      break;
    case "LS": {
      const sq = 2 * Math.sqrt(A) * alpha;
      b0 = A * ((A + 1) - (A - 1) * cosw + sq);
      b1 = 2 * A * ((A - 1) - (A + 1) * cosw);
      b2 = A * ((A + 1) - (A - 1) * cosw - sq);
      a0 = (A + 1) + (A - 1) * cosw + sq;
      a1 = -2 * ((A - 1) + (A + 1) * cosw);
      a2 = (A + 1) + (A - 1) * cosw - sq;
      break;
    }
    case "HS": {
      const sq = 2 * Math.sqrt(A) * alpha;
      b0 = A * ((A + 1) + (A - 1) * cosw + sq);
      b1 = -2 * A * ((A - 1) + (A + 1) * cosw);
      b2 = A * ((A + 1) + (A - 1) * cosw - sq);
      a0 = (A + 1) - (A - 1) * cosw + sq;
      a1 = 2 * ((A - 1) - (A + 1) * cosw);
      a2 = (A + 1) - (A - 1) * cosw - sq;
      break;
    }
    case "LP":
      b0 = (1 - cosw) / 2; b1 = 1 - cosw; b2 = (1 - cosw) / 2;
      a0 = 1 + alpha; a1 = -2 * cosw; a2 = 1 - alpha;
      break;
    case "HP":
      b0 = (1 + cosw) / 2; b1 = -(1 + cosw); b2 = (1 + cosw) / 2;
      a0 = 1 + alpha; a1 = -2 * cosw; a2 = 1 - alpha;
      break;
    case "BP":
      b0 = alpha; b1 = 0; b2 = -alpha;
      a0 = 1 + alpha; a1 = -2 * cosw; a2 = 1 - alpha;
      break;
    case "NH":
      b0 = 1; b1 = -2 * cosw; b2 = 1;
      a0 = 1 + alpha; a1 = -2 * cosw; a2 = 1 - alpha;
      break;
    default:
      return 0;
  }

  const w = (2 * Math.PI * f) / fs;
  const cw = Math.cos(w), sw = Math.sin(w);
  const c2w = Math.cos(2 * w), s2w = Math.sin(2 * w);

  const numRe = (b0 + b1 * cw + b2 * c2w) / a0;
  const numIm = -(b1 * sw + b2 * s2w) / a0;
  const denRe = (a0 + a1 * cw + a2 * c2w) / a0;
  const denIm = -(a1 * sw + a2 * s2w) / a0;

  const mag2 = (numRe * numRe + numIm * numIm) / Math.max(1e-18, denRe * denRe + denIm * denIm);
  return 10 * Math.log10(Math.max(1e-12, mag2));
}

function drawEqChart() {
  const canvas = $("eqChart");
  if (!canvas || !eqDraft) return;
  const ctx = canvas.getContext("2d");
  const W = canvas.width, H = canvas.height;
  const pad = { l: 46, r: 18, t: 16, b: 26 };
  const plotW = W - pad.l - pad.r;
  const plotH = H - pad.t - pad.b;

  ctx.clearRect(0, 0, W, H);

  const fMin = 20, fMax = 20000;
  const dbMin = -20, dbMax = 20;
  const xOf = (f) => pad.l + (Math.log10(f / fMin) / Math.log10(fMax / fMin)) * plotW;
  const yOf = (db) => pad.t + ((dbMax - db) / (dbMax - dbMin)) * plotH;

  // Grid: dB lines
  ctx.font = "11px sans-serif";
  for (let db = -20; db <= 20; db += 5) {
    const y = yOf(db);
    ctx.strokeStyle = db === 0 ? "rgba(148,163,184,0.45)" : "rgba(148,163,184,0.12)";
    ctx.lineWidth = db === 0 ? 1.2 : 1;
    ctx.beginPath(); ctx.moveTo(pad.l, y); ctx.lineTo(W - pad.r, y); ctx.stroke();
    ctx.fillStyle = "#8b98b0";
    ctx.fillText(`${db > 0 ? "+" : ""}${db}`, 6, y + 4);
  }

  // Grid: Freq lines
  const gridFreqs = [20, 30, 50, 100, 200, 500, 1000, 2000, 5000, 10000, 20000];
  gridFreqs.forEach((f) => {
    const x = xOf(f);
    ctx.strokeStyle = "rgba(148,163,184,0.12)";
    ctx.beginPath(); ctx.moveTo(x, pad.t); ctx.lineTo(x, H - pad.b); ctx.stroke();
    const label = f >= 1000 ? `${f / 1000}k` : `${f}`;
    ctx.fillStyle = "#8b98b0";
    ctx.fillText(label, x - 10, H - 8);
  });

  // Total response curve
  const activeFilters = eqDraft.filters.filter((f) => f.enabled);
  const pre = Number(eqDraft.pre_gain_db || 0);

  ctx.beginPath();
  const steps = 280;
  for (let i = 0; i <= steps; i++) {
    const f = fMin * Math.pow(fMax / fMin, i / steps);
    let totalDb = eqDraft.enabled ? pre : 0;
    if (eqDraft.enabled) {
      for (const flt of activeFilters) totalDb += biquadMagDb(flt, f);
    }
    const x = xOf(f);
    const y = Math.max(pad.t, Math.min(H - pad.b, yOf(totalDb)));
    if (i === 0) ctx.moveTo(x, y);
    else ctx.lineTo(x, y);
  }
  ctx.strokeStyle = eqDraft.enabled ? "#3b82f6" : "#64748b";
  ctx.lineWidth = 2.5;
  ctx.stroke();

  // Dots for active filters
  activeFilters.forEach((flt, idx) => {
    const x = xOf(Math.max(fMin, Math.min(fMax, flt.freq_hz)));
    const y = Math.max(pad.t, Math.min(H - pad.b, yOf(flt.gain_db + pre)));
    ctx.fillStyle = "#10b981";
    ctx.beginPath(); ctx.arc(x, y, 4, 0, Math.PI * 2); ctx.fill();
  });
}

// ---------------------------------------------------------------------------
// TAB 2: I/O & Extension Modes (SPDIF IN / OUT, Output Mode, GPIO1, KEY)
// ---------------------------------------------------------------------------
function renderIoSection() {
  const blocks = getEffectsByType(TYPE_USER_MODES);
  const spdifBlock = blocks.find((b) => b.name.toUpperCase().includes("SPDIF"));
  const hero = $("spdifHeroCard");

  if (spdifBlock && spdifBlock.state?.params?.length) {
    hero.style.display = "block";
    const p = spdifBlock.state.params[0];
    const currentLabel = p.value_label || "";
    $("spdifCurrentBadge").textContent = `Aktualnie: ${currentLabel}`;

    hero.querySelectorAll(".mode-tile").forEach((tile) => {
      const targetLabel = tile.dataset.spdifLabel;
      tile.classList.toggle("active", currentLabel === targetLabel);
      tile.onclick = async () => {
        const idx = p.options.indexOf(targetLabel);
        if (idx < 0) return showToast(`Opcja ${targetLabel} niedostępna`, "err");
        try {
          const res = await api("/api/user", {
            method: "POST",
            body: JSON.stringify({ effect_id: spdifBlock.effect_id, enabled: true, params: { 1: idx } }),
          });
          spdifBlock.state = res.state;
          renderIoSection();
          showToast(`Ustawiono PIN: SPDIF -> ${targetLabel}. Kliknij "Zapisz do Flash" i zrestartuj wzmacniacz!`);
        } catch (err) {
          showToast(err.message, "err");
        }
      };
    });
  } else {
    hero.style.display = "none";
  }

  const grid = $("ioBlocksGrid");
  grid.innerHTML = "";
  blocks.forEach((b) => {
    const card = document.createElement("div");
    card.className = "card";
    const st = b.state || { enabled: false, params: [] };

    let paramsHtml = "";
    (st.params || []).forEach((p) => {
      if (p.type === "select") {
        const opts = p.options
          .map((o, i) => `<option value="${i}" ${i === p.value ? "selected" : ""}>${i}: ${o}</option>`)
          .join("");
        paramsHtml += `
          <div class="form-row">
            <label>${p.name}</label>
            <select class="select-input io-param" data-sel="${p.selector}">${opts}</select>
          </div>`;
      } else if (p.type === "bool") {
        paramsHtml += `
          <div class="form-row">
            <label>${p.name}</label>
            <input type="checkbox" class="io-param-bool" data-sel="${p.selector}" ${p.value ? "checked" : ""} />
          </div>`;
      }
    });

    card.innerHTML = `
      <div class="card-title-row">
        <h3>${b.name} <span class="badge">${b.effect_id_hex}</span></h3>
        <label class="switch-label">
          <input type="checkbox" class="io-en" ${st.enabled ? "checked" : ""} />
          <span>Aktywny</span>
        </label>
      </div>
      ${paramsHtml}
      <div style="text-align:right;margin-top:8px">
        <button class="btn btn-primary btn-apply-io">Zastosuj</button>
      </div>
    `;

    card.querySelector(".btn-apply-io").onclick = async () => {
      const enabled = card.querySelector(".io-en").checked;
      const params = {};
      card.querySelectorAll(".io-param").forEach((el) => {
        params[el.dataset.sel] = parseInt(el.value, 10);
      });
      card.querySelectorAll(".io-param-bool").forEach((el) => {
        params[el.dataset.sel] = el.checked ? 1 : 0;
      });
      try {
        const res = await api("/api/user", {
          method: "POST",
          body: JSON.stringify({ effect_id: b.effect_id, enabled, params }),
        });
        b.state = res.state;
        renderIoSection();
        showToast(`Zaktualizowano ${b.name} w RAM.`);
      } catch (err) {
        showToast(err.message, "err");
      }
    };

    grid.appendChild(card);
  });
}

// ---------------------------------------------------------------------------
// TAB 3: Gains, Delay & Effects
// ---------------------------------------------------------------------------
function renderFxSection() {
  const gains = getEffectsByType(TYPE_GAIN);
  const gainGrid = $("gainGrid");
  gainGrid.innerHTML = "";

  gains.forEach((g) => {
    const st = g.state;
    const card = document.createElement("div");
    card.className = "card";
    card.innerHTML = `
      <div class="card-title-row">
        <h3>${g.name}</h3>
        <label class="switch-label"><input type="checkbox" class="g-en" ${st.enabled ? "checked" : ""} /><span>ON</span></label>
      </div>
      <div class="form-row">
        <span>Gain</span>
        <input type="range" class="g-slider" min="-30" max="12" step="0.5" value="${st.gain_db}" />
        <strong class="g-val" style="width:62px;text-align:right">${Number(st.gain_db).toFixed(1)} dB</strong>
      </div>
      <div class="form-row">
        <label class="switch-label"><input type="checkbox" class="g-mute" ${st.mute ? "checked" : ""} /><span>Mute</span></label>
        <button class="btn btn-secondary btn-apply-g">Zastosuj</button>
      </div>
    `;
    const slider = card.querySelector(".g-slider");
    const valEl = card.querySelector(".g-val");
    slider.oninput = () => (valEl.textContent = `${parseFloat(slider.value).toFixed(1)} dB`);
    card.querySelector(".btn-apply-g").onclick = async () => {
      try {
        const res = await api("/api/gain", {
          method: "POST",
          body: JSON.stringify({
            effect_id: g.effect_id,
            enabled: card.querySelector(".g-en").checked,
            mute: card.querySelector(".g-mute").checked,
            gain_db: parseFloat(slider.value),
          }),
        });
        g.state = res.state;
        showToast(`Zaktualizowano ${g.name} (${res.state.gain_db} dB)`);
      } catch (err) {
        showToast(err.message, "err");
      }
    };
    gainGrid.appendChild(card);
  });

  const fxGrid = $("fxGrid");
  fxGrid.innerHTML = "";

  // Delay blocks
  getEffectsByType(TYPE_DELAY).forEach((d) => {
    const st = d.state;
    const card = document.createElement("div");
    card.className = "card";
    card.innerHTML = `
      <div class="card-title-row">
        <h3>${d.name}</h3>
        <label class="switch-label"><input type="checkbox" class="d-en" ${st.enabled ? "checked" : ""} /><span>ON</span></label>
      </div>
      <div class="form-row"><label>Delay L (ms)</label><input type="number" class="field-input d-l" min="0" max="500" value="${st.delay_l_ms}" /></div>
      <div class="form-row"><label>Delay R (ms)</label><input type="number" class="field-input d-r" min="0" max="500" value="${st.delay_r_ms}" /></div>
      <div class="form-row">
        <label class="switch-label"><input type="checkbox" class="d-hq" ${st.hq ? "checked" : ""} /><span>HQ Mode</span></label>
        <button class="btn btn-secondary btn-apply-d">Zastosuj</button>
      </div>
    `;
    card.querySelector(".btn-apply-d").onclick = async () => {
      try {
        const res = await api("/api/delay", {
          method: "POST",
          body: JSON.stringify({
            effect_id: d.effect_id,
            enabled: card.querySelector(".d-en").checked,
            delay_l_ms: parseInt(card.querySelector(".d-l").value, 10),
            delay_r_ms: parseInt(card.querySelector(".d-r").value, 10),
            hq: card.querySelector(".d-hq").checked,
          }),
        });
        d.state = res.state;
        showToast(`Zaktualizowano ${d.name}`);
      } catch (err) {
        showToast(err.message, "err");
      }
    };
    fxGrid.appendChild(card);
  });

  // Virtual Bass blocks
  getEffectsByType(TYPE_VB).forEach((vb) => {
    const st = vb.state;
    const card = document.createElement("div");
    card.className = "card";
    card.innerHTML = `
      <div class="card-title-row">
        <h3>${vb.name}</h3>
        <label class="switch-label"><input type="checkbox" class="vb-en" ${st.enabled ? "checked" : ""} /><span>ON</span></label>
      </div>
      <div class="form-row"><label>Cutoff (Hz)</label><input type="number" class="field-input vb-cut" min="30" max="300" value="${st.cutoff_hz}" /></div>
      <div class="form-row"><label>Intensity (%)</label><input type="number" class="field-input vb-int" min="0" max="100" value="${st.intensity}" /></div>
      <div class="form-row">
        <label class="switch-label"><input type="checkbox" class="vb-enh" ${st.enhanced ? "checked" : ""} /><span>Enhanced</span></label>
        <button class="btn btn-secondary btn-apply-vb">Zastosuj</button>
      </div>
    `;
    card.querySelector(".btn-apply-vb").onclick = async () => {
      try {
        const res = await api("/api/virtual_bass", {
          method: "POST",
          body: JSON.stringify({
            effect_id: vb.effect_id,
            enabled: card.querySelector(".vb-en").checked,
            cutoff_hz: parseInt(card.querySelector(".vb-cut").value, 10),
            intensity: parseInt(card.querySelector(".vb-int").value, 10),
            enhanced: card.querySelector(".vb-enh").checked,
          }),
        });
        vb.state = res.state;
        showToast(`Zaktualizowano ${vb.name}`);
      } catch (err) {
        showToast(err.message, "err");
      }
    };
    fxGrid.appendChild(card);
  });
}

// ---------------------------------------------------------------------------
// Equalizer APO Modal Logic
// ---------------------------------------------------------------------------
function openApoModal() {
  const sel = $("apoTargetSelect");
  sel.innerHTML = "";
  const eqs = getEffectsByType(TYPE_EQ);
  const autoOpt = document.createElement("option");
  autoOpt.value = "AUTO";
  autoOpt.textContent = "Automatycznie (rozpoznaj Channel: L/R lub wybrany kanał)";
  sel.appendChild(autoOpt);
  eqs.forEach((e) => {
    const o = document.createElement("option");
    o.value = String(e.effect_id);
    o.textContent = `Wgraj do: ${e.name}`;
    if (e.effect_id === selectedEqId) o.selected = false;
    sel.appendChild(o);
  });
  parsedApo = null;
  $("apoPreview").classList.add("hidden");
  $("btnApplyApo").disabled = true;
  $("apoModal").classList.remove("hidden");
}

async function parseApoText() {
  const text = $("apoTextarea").value;
  if (!text.trim()) return;
  try {
    parsedApo = await api("/api/apo/parse", { method: "POST", body: JSON.stringify({ text }) });
    const prev = $("apoPreview");
    const lines = [];
    for (const [ch, info] of Object.entries(parsedApo.channels)) {
      lines.push(`<div><strong>Kanał ${ch}</strong>: ${info.filter_count} filtrów, Preamp ${info.preamp_db >= 0 ? "+" : ""}${info.preamp_db} dB</div>`);
      (info.warnings || []).forEach((w) => lines.push(`<div class="warn-line">⚠ ${w}</div>`));
    }
    (parsedApo.warnings || []).forEach((w) => lines.push(`<div class="warn-line">⚠ ${w}</div>`));
    prev.innerHTML = lines.join("");
    prev.classList.remove("hidden");
    $("btnApplyApo").disabled = false;
  } catch (err) {
    showToast(err.message, "err");
  }
}

async function applyApoImport() {
  if (!parsedApo) return;
  const target = $("apoTargetSelect").value;
  const channels = parsedApo.channels;
  const eqs = getEffectsByType(TYPE_EQ);

  try {
    if (target === "AUTO" && (channels.L || channels.R)) {
      if (channels.L) {
        const eL = eqs.find((e) => e.name.toLowerCase().includes("left"));
        if (eL) {
          const res = await api("/api/eq", { method: "POST", body: JSON.stringify({ effect_id: eL.effect_id, state: channels.L.eq_state }) });
          eL.state = res.state;
        }
      }
      if (channels.R) {
        const eR = eqs.find((e) => e.name.toLowerCase().includes("right"));
        if (eR) {
          const res = await api("/api/eq", { method: "POST", body: JSON.stringify({ effect_id: eR.effect_id, state: channels.R.eq_state }) });
          eR.state = res.state;
        }
      }
      showToast("Wgrano filtry Equalizer APO na kanały Left / Right!");
    } else {
      const targetId = target === "AUTO" ? selectedEqId : parseInt(target, 10);
      const firstCh = Object.values(channels)[0];
      const res = await api("/api/eq", { method: "POST", body: JSON.stringify({ effect_id: targetId, state: firstCh.eq_state }) });
      const eff = getEffect(targetId);
      if (eff) eff.state = res.state;
      selectedEqId = targetId;
      showToast(`Wgrano ${firstCh.filter_count} filtrów APO do ${eff?.name || targetId}!`);
    }
    eqDraft = null;
    $("apoModal").classList.add("hidden");
    renderEqSection();
  } catch (err) {
    showToast(err.message, "err");
  }
}

// ---------------------------------------------------------------------------
// Wire up UI events
// ---------------------------------------------------------------------------
document.querySelectorAll(".tab").forEach((btn) => {
  btn.onclick = () => {
    document.querySelectorAll(".tab").forEach((b) => b.classList.remove("active"));
    document.querySelectorAll(".tab-panel").forEach((p) => p.classList.remove("active"));
    btn.classList.add("active");
    $(`tab-${btn.dataset.tab}`).classList.add("active");
    if (btn.dataset.tab === "eq") drawEqChart();
  };
});

$("eqBlockEnabled").onchange = (ev) => {
  if (!eqDraft) return;
  eqDraft.enabled = ev.target.checked;
  drawEqChart();
};

$("eqPreGain").oninput = (ev) => {
  if (!eqDraft) return;
  eqDraft.pre_gain_db = parseFloat(ev.target.value || "0");
  drawEqChart();
};

$("btnApplyEq").onclick = async () => {
  if (!eqDraft || !selectedEqId) return;
  try {
    const res = await api("/api/eq", {
      method: "POST",
      body: JSON.stringify({ effect_id: selectedEqId, state: eqDraft }),
    });
    const eff = getEffect(selectedEqId);
    if (eff) eff.state = res.state;
    eqDraft = structuredClone(res.state);
    eqDraft._eid = selectedEqId;
    renderEqSection();
    showToast(`Zastosowano ${eff?.name} w DSP (RAM).`);
  } catch (err) {
    showToast(err.message, "err");
  }
};

$("btnResetEq").onclick = () => {
  if (!eqDraft) return;
  eqDraft.pre_gain_db = 0;
  eqDraft.filters = Array.from({ length: 10 }, () => ({
    enabled: false, type: "PK", freq_hz: 1000, q: 0.707, gain_db: 0,
  }));
  renderEqSection();
  showToast("Wyzerowano tabelę (kliknij 'Zastosuj do DSP', aby wysłać).");
};

$("btnCopyLR").onclick = async () => {
  const eqs = getEffectsByType(TYPE_EQ);
  const left = eqs.find((e) => e.name.toLowerCase().includes("left"));
  const right = eqs.find((e) => e.name.toLowerCase().includes("right"));
  if (!left || !right) return showToast("Brak pary Left/Right EQ", "err");
  const target = selectedEqId === left.effect_id ? right : left;
  if (!confirm(`Skopiować aktualne filtry do "${target.name}" i wgrać do DSP?`)) return;
  try {
    const res = await api("/api/eq", {
      method: "POST",
      body: JSON.stringify({ effect_id: target.effect_id, state: eqDraft }),
    });
    target.state = res.state;
    renderEqSection();
    showToast(`Skopiowano filtry do ${target.name}.`);
  } catch (err) {
    showToast(err.message, "err");
  }
};

$("btnExportApo").onclick = () => {
  if (!selectedEqId) return;
  window.location.href = `/api/export/apo?effect_id=${selectedEqId}`;
};

$("btnOpenApo").onclick = openApoModal;
$("btnCloseApo").onclick = () => $("apoModal").classList.add("hidden");
$("btnParseApo").onclick = parseApoText;
$("btnApplyApo").onclick = applyApoImport;

$("inputApoFile").onchange = async (ev) => {
  const file = ev.target.files[0];
  if (!file) return;
  $("apoTextarea").value = await file.text();
  await parseApoText();
  ev.target.value = "";
};

const dz = $("apoDropzone");
dz.ondragover = (e) => { e.preventDefault(); dz.classList.add("dragover"); };
dz.ondragleave = () => dz.classList.remove("dragover");
dz.ondrop = async (e) => {
  e.preventDefault();
  dz.classList.remove("dragover");
  const file = e.dataTransfer.files[0];
  if (file) {
    $("apoTextarea").value = await file.text();
    await parseApoText();
  }
};

$("btnRefresh").onclick = async () => {
  eqDraft = null;
  await loadState();
  showToast("Odświeżono stan DSP.");
};

$("btnBackup").onclick = () => {
  window.location.href = "/api/backup";
};

$("inputRestore").onchange = async (ev) => {
  const file = ev.target.files[0];
  if (!file) return;
  try {
    const json = JSON.parse(await file.text());
    if (!confirm(`Przywrócić ${json.effects?.length || 0} bloków DSP z pliku ${file.name}?`)) return;
    const res = await api("/api/restore", { method: "POST", body: JSON.stringify(json) });
    fullState = res.state;
    eqDraft = null;
    renderAll();
    showToast(`Przywrócono ${res.restored} bloków DSP do RAM.`);
  } catch (err) {
    showToast(err.message, "err");
  }
  ev.target.value = "";
};

$("btnSaveFlash").onclick = async () => {
  if (!confirm("Zapisać aktualne ustawienia DSP i trybów I/O na stałe do pamięci Flash wzmacniacza?")) return;
  try {
    await api("/api/save_flash", { method: "POST", body: "{}" });
    showToast("Zapisano na stałe do pamięci Flash!");
  } catch (err) {
    showToast(err.message, "err");
  }
};

loadState();
