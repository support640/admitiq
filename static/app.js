const form = document.getElementById("analyzeForm");
const loading = document.getElementById("loading");
const result = document.getElementById("result");
const errorBox = document.getElementById("errorBox");
const progressBar = document.getElementById("progressBar");
const progressText = document.getElementById("progressText");
let eventSource = null;
let pollTimer = null;
let pollAttempts = 0;
let integrationsTimer = null;

function initIntegrationsSlider() {
  const slider = document.querySelector(".integrations-slider");
  if (!slider) return;
  const track = slider.querySelector(".integration-track");
  if (!track) return;
  const cards = Array.from(track.children);
  if (cards.length <= 3) return;

  const originalCount = cards.length;
  cards.slice(0, 3).forEach(card => track.appendChild(card.cloneNode(true)));

  let index = 0;
  const visible = Math.max(1, parseInt(slider.dataset.slideCount || "3", 10));
  const cardWidth = () => {
    const first = track.querySelector(".integration-card");
    if (!first) return 0;
    const styles = window.getComputedStyle(track);
    const gap = parseFloat(styles.columnGap || styles.gap || "0");
    return first.getBoundingClientRect().width + gap;
  };

  const advance = () => {
    index += 1;
    track.style.transform = `translateX(-${index * cardWidth()}px)`;
    if (index >= originalCount) {
      setTimeout(() => {
        track.style.transition = "none";
        index = 0;
        track.style.transform = "translateX(0)";
        void track.offsetHeight;
        track.style.transition = "";
      }, 650);
    }
  };

  if (integrationsTimer) clearInterval(integrationsTimer);
  integrationsTimer = setInterval(advance, 3200);
  window.addEventListener("resize", () => {
    track.style.transform = `translateX(-${index * cardWidth()}px)`;
  });
}

function setProgress(value) {
  if (!progressBar) return;
  const clamped = Math.max(0, Math.min(100, value));
  progressBar.style.width = `${clamped}%`;
}

function setProgressText(text) {
  if (!progressText) return;
  progressText.textContent = text || "Analyzing referral PDF…";
}

function resetProgress() {
  setProgress(0);
  setProgressText("Analyzing referral PDF…");
}

function stopPolling() {
  if (pollTimer) {
    clearInterval(pollTimer);
    pollTimer = null;
  }
}

async function pollJobStatus(jobId) {
  pollAttempts += 1;
  try {
    const res = await fetch(`/analyze_status/${jobId}`);
    if (!res.ok) {
      throw new Error(`Status ${res.status}`);
    }
    const data = await res.json();
    setProgress(data.progress || 0);
    if (data.message) {
      setProgressText(data.message);
    }
    if (data.status === "done") {
      stopPolling();
      loading.classList.add("d-none");
      setProgress(100);
      renderResult(data.result || {});
      return;
    }
    if (data.status === "error") {
      stopPolling();
      loading.classList.add("d-none");
      errorBox.classList.remove("d-none");
      errorBox.className = "alert alert-danger mt-3";
      errorBox.innerHTML = esc(data.error || "Error");
    }
  } catch (_err) {
    if (pollAttempts >= 3) {
      setProgressText("Reconnecting…");
    }
    if (pollAttempts >= 120) {
      stopPolling();
      loading.classList.add("d-none");
      errorBox.classList.remove("d-none");
      errorBox.className = "alert alert-danger mt-3";
      errorBox.innerHTML = "Timed out waiting for results.";
    }
  }
}

function startPolling(jobId) {
  stopPolling();
  pollAttempts = 0;
  setProgressText("Connection lost. Checking status…");
  pollJobStatus(jobId);
  pollTimer = setInterval(() => pollJobStatus(jobId), 5000);
}

function esc(s) {
  return (s ?? "")
    .toString()
    .replaceAll("&","&amp;")
    .replaceAll("<","&lt;")
    .replaceAll(">","&gt;");
}

function escAttr(s) {
  return esc(s).replaceAll('"', "&quot;").replaceAll("'", "&#39;");
}

function normalizeEvidenceItems(items) {
  if (!items) return [];
  if (Array.isArray(items)) return items.filter(Boolean);
  if (typeof items === "string") {
    return [{ page: null, source_field: "", quote: items }];
  }
  return [];
}

function evidenceLine(item) {
  const quote = (item?.quote ?? "").toString().trim();
  const source = (item?.source_field ?? "").toString().trim();
  const page = item?.page;
  const bits = [];
  if (source) bits.push(source);
  if (page !== null && page !== undefined && page !== "") bits.push(`p${page}`);
  const prefix = bits.length ? `${bits.join(" ")}: ` : "";
  return `${prefix}${quote}`.trim();
}

function evidenceText(items) {
  const normalized = normalizeEvidenceItems(items);
  const lines = normalized
    .map(item => (item?.quote ?? "").toString().trim())
    .filter(Boolean);
  return lines.length ? lines.join(" | ") : "unknown";
}

function evidenceTitle(items) {
  const normalized = normalizeEvidenceItems(items);
  if (!normalized.length) return "Evidence: unknown";
  const lines = normalized.map(evidenceLine).filter(Boolean);
  const sliced = lines.slice(0, 4);
  const suffix = lines.length > 4 ? "\n…" : "";
  return `Evidence:\n${sliced.join("\n")}${suffix}`;
}

function evidencePage(items) {
  const normalized = normalizeEvidenceItems(items);
  const first = normalized.find(item => item?.page !== null && item?.page !== undefined && item?.page !== "");
  if (!first) return null;
  const num = Number(first.page);
  return Number.isFinite(num) ? num : null;
}

function evidenceAttrs(items) {
  const title = evidenceTitle(items);
  const text = evidenceText(items);
  const page = evidencePage(items);
  const pageAttr = page !== null ? ` data-page="${page}"` : "";
  return `title="${escAttr(title)}" data-evidence="${escAttr(text)}"${pageAttr}`;
}
function decisionBadge(decision) {
  const map = { accept: "text-bg-success", needs_review: "text-bg-warning", decline: "text-bg-danger" };
  const labelMap = { accept: "Accept", needs_review: "Needs Review", decline: "Decline" };
  return `<span class="badge rounded-pill ${map[decision] || "text-bg-secondary"}">${esc(labelMap[decision] || decision || "unknown")}</span>`;
}

function decisionLabel(decision) {
  const labelMap = { accept: "Accept", needs_review: "Needs Review", decline: "Decline" };
  return labelMap[decision] || (decision || "unknown");
}

function confidenceLabel(score) {
  const num = Number(score);
  if (!Number.isFinite(num)) return "Unknown";
  if (num >= 0.85) return "High";
  if (num >= 0.6) return "Medium";
  return "Low";
}

function pill(text, level="secondary") {
  return `<span class="badge rounded-pill text-bg-${level}">${esc(text)}</span>`;
}

function riskLevelToColor(level) {
  const s = (level || "").toLowerCase();
  if (s === "high") return "danger";
  if (s === "medium") return "warning";
  if (s === "low") return "success";
  return "secondary";
}

function evidenceBox(items) {
  const normalized = normalizeEvidenceItems(items);
  return `
    <details class="evidence mt-2">
      <summary class="evidence-label">Evidence</summary>
      <div>
        ${normalized.length ? normalized.map(item => `<div>${esc(evidenceLine(item))}</div>`).join("") : `<div class="text-muted">unknown</div>`}
      </div>
    </details>
  `;
}

function kvRow(label, value, evidenceItems) {
  const valueText = (value ?? "").toString();
  return `
    <div class="d-flex justify-content-between gap-3 py-2 border-bottom">
      <div class="text-muted">${esc(label)}</div>
      <div class="text-end fw-semibold">
        <button class="evidence-link" type="button" ${evidenceAttrs(evidenceItems)}>${esc(valueText)}</button>
      </div>
    </div>
  `;
}

function listItems(arr, evidenceItems) {
  if (!arr || !arr.length) return `<div class="text-muted">None.</div>`;
  const attrs = evidenceAttrs(evidenceItems);
  return `<ul class="mb-0">${arr.map(x => {
    const text = (x ?? "").toString();
    return `<li><button class="evidence-link" type="button" ${attrs}>${esc(text)}</button></li>`;
  }).join("")}</ul>`;
}

function listItemsWithFlags(arr, evidenceItems) {
  if (!arr || !arr.length) return `<div class="text-muted">None.</div>`;
  const attrs = evidenceAttrs(evidenceItems);
  return `
    <ul class="mb-0">
      ${arr.map(item => {
        const text = (item || "").toString();
        const low = text.toLowerCase();
        const isFlag = ["oxygen", "chemo", "radiation", "fall", "medicaid", "aps", "homeless"].some(k => low.includes(k));
        return `<li class="${isFlag ? "risk-flag" : ""}"><button class="evidence-link" type="button" ${attrs}>${esc(text)}</button></li>`;
      }).join("")}
    </ul>
  `;
}

function pickEvidence(fieldEvidence, fallbackEvidence) {
  const primary = normalizeEvidenceItems(fieldEvidence);
  if (primary.length) return primary;
  return normalizeEvidenceItems(fallbackEvidence);
}

function isUnknown(value) {
  const s = (value ?? "").toString().trim().toLowerCase();
  return ["", "unknown", "n/a", "na", "none", "?"].includes(s);
}

function buildMissingCritical(data) {
  const missing = [];
  const pay = data.payors || {};
  const oxy = data.oxygen_dependency || {};
  const therapy = data.therapy_needs || {};
  const diet = data.diet || {};
  const wound = data.wound_management || {};
  const dialysis = data.dialysis || {};

  if (isUnknown(pay.primary)) missing.push("Primary payor");
  if (isUnknown(oxy.uses_oxygen)) missing.push("Oxygen use status");
  if (isUnknown(oxy.liters_per_min)) missing.push("Oxygen LPM");
  if (isUnknown(therapy.pt_function_level)) missing.push("PT function level");
  if (isUnknown(therapy.ot_function_level)) missing.push("OT function level");
  if (isUnknown(therapy.st_function_level)) missing.push("ST function level");
  if (isUnknown(diet.feeding_assistance)) missing.push("Feeding assistance");
  if (isUnknown(wound.has_active_wounds)) missing.push("Active wounds status");

  const hasPressureUlcer = !isUnknown(wound.pressure_ulcer) && wound.pressure_ulcer.toString().toLowerCase() !== "no";
  if (hasPressureUlcer && isUnknown(wound.pressure_ulcer_stage)) {
    missing.push("Pressure ulcer stage");
  }

  if (isUnknown(dialysis.requires_dialysis)) {
    missing.push("Dialysis status");
  } else if (!isUnknown(dialysis.requires_dialysis) && dialysis.requires_dialysis.toString().toLowerCase() !== "no") {
    if (isUnknown(dialysis.dialysis_type)) missing.push("Dialysis type");
    if (isUnknown(dialysis.frequency)) missing.push("Dialysis frequency");
    if (isUnknown(dialysis.dialysis_location)) missing.push("Dialysis location");
    if (isUnknown(dialysis.transport_required)) missing.push("Dialysis transport needs");
    if (!dialysis.access_site || !dialysis.access_site.length) missing.push("Dialysis access site");
  }

  return missing;
}

function accordionItem(id, title, bodyHtml, open=false, titleIsHtml=false) {
  return `
    <div class="accordion-item">
      <h2 class="accordion-header">
        <button class="accordion-button ${open ? "" : "collapsed"}" type="button"
                data-bs-toggle="collapse" data-bs-target="#${id}">
          ${titleIsHtml ? title : esc(title)}
        </button>
      </h2>
      <div id="${id}" class="accordion-collapse collapse ${open ? "show" : ""}">
        <div class="accordion-body">${bodyHtml}</div>
      </div>
    </div>
  `;
}

function medKey(m) {
  const parts = [
    (m?.name || "").toString().trim().toLowerCase(),
    (m?.dose || "").toString().trim().toLowerCase(),
    (m?.route || "").toString().trim().toLowerCase(),
    (m?.frequency || "").toString().trim().toLowerCase(),
  ];
  return parts.join("|");
}

function uniqueMeds(meds) {
  const seen = new Set();
  return (meds || []).filter(m => {
    const key = medKey(m);
    if (!key || seen.has(key)) return false;
    seen.add(key);
    return true;
  });
}

function renderHighCostMeds(data) {
  const meds = data.medications || [];
  const high = uniqueMeds(meds.filter(m => m.high_cost_risk === "high"));
  if (!high.length) return `<div class="text-muted">None flagged above threshold.</div>`;

  return `
    <div class="table-responsive">
      <table class="table table-sm align-middle mb-0">
        <thead>
          <tr>
            <th>Name</th><th>Dose</th><th>Route</th><th>Freq</th><th>Cost risk</th>
          </tr>
        </thead>
        <tbody>
          ${high.map(m => `
            <tr>
              <td class="fw-semibold">
                <button class="evidence-link" type="button" ${evidenceAttrs(pickEvidence(m.name_evidence, m.evidence_items || m.evidence_quote))}>${esc(m.name)}</button>
              </td>
              <td><button class="evidence-link" type="button" ${evidenceAttrs(pickEvidence(m.dose_evidence, m.evidence_items || m.evidence_quote))}>${esc(m.dose)}</button></td>
              <td><button class="evidence-link" type="button" ${evidenceAttrs(pickEvidence(m.route_evidence, m.evidence_items || m.evidence_quote))}>${esc(m.route)}</button></td>
              <td><button class="evidence-link" type="button" ${evidenceAttrs(pickEvidence(m.frequency_evidence, m.evidence_items || m.evidence_quote))}>${esc(m.frequency)}</button></td>
              <td>${pill("HIGH", "danger")}</td>
            </tr>
            <tr>
              <td colspan="5" class="pt-0">
                ${m.notes ? `<div class="text-muted small"><button class="evidence-link" type="button" ${evidenceAttrs(pickEvidence(m.notes_evidence, m.evidence_items || m.evidence_quote))}>${esc(m.notes)}</button></div>` : ""}
                ${evidenceBox(m.evidence_items || m.evidence_quote)}
              </td>
            </tr>
          `).join("")}
        </tbody>
      </table>
    </div>
  `;
}

function renderIvMeds(items) {
  if (!items || !items.length) return `<div class="text-muted">None noted.</div>`;
  return `
    <ul class="mb-0">
      ${items.map(m => {
        const name = m.name || "unknown";
        const freq = m.frequency || "unknown";
        const days = (m.duration_days === null || m.duration_days === undefined || m.duration_days === "")
          ? "unknown"
          : m.duration_days;
        const freqText = freq.toString().trim();
        const freqFormatted = freqText ? (freqText[0].toLowerCase() === "q" ? freqText : `Q${freqText}`) : "unknown";
        const line = `${name} ${freqFormatted} for ${days} days`;
        return `<li><button class="evidence-link" type="button" ${evidenceAttrs(m.evidence_items || m.evidence_quote)}>${esc(line)}</button>${evidenceBox(m.evidence_items || m.evidence_quote)}</li>`;
      }).join("")}
    </ul>
  `;
}

function renderResult(data) {
  if (!result) return;
  const demo = data.patient_demographics || {};
  const qualifyingStay = data.medicare_qualifying_stay || {};
  const addr = data.address || {};
  const pay = data.payors || {};
  const pdx = data.primary_diagnosis || {};
  const sdx = data.secondary_diagnoses || {};
  const mental = data.mental_status || {};
  const cog = data.cognition || {};
  const social = data.social_risk || {};
  const onc = data.oncology || {};
  const oxy = data.oxygen_dependency || {};
  const diet = data.diet || {};
  const polst = data.polst_advance_directives || {};
  const tubes = data.tubes || {};
  const dialysis = data.dialysis || {};
  const wound = data.wound_management || {};
  const therapy = data.therapy_needs || {};
  const fall = data.fall_risk || {};
  const dme = data.dme || {};
  const labs = data.recent_labs_summary || {};
  const surg = data.recent_surgical_history || {};
  const derived = data.derived || {};
  const ivMeds = data.iv_medications || [];
  const hardStops = derived.hard_stops || [];
  const redFlags = derived.red_flags || [];
  const missingCritical = buildMissingCritical(data);
  const meds = data.medications || [];
  const highCostCount = uniqueMeds(meds.filter(m => m.high_cost_risk === "high")).length;

  const missingCriticalBox = missingCritical.length ? `
    <div class="alert alert-warning">
      <strong>Missing critical info:</strong>
      <ul class="mb-0">${missingCritical.map(x => `<li>${esc(x)}</li>`).join("")}</ul>
    </div>
  ` : "";

  const decisionSummary = `
    <div class="decision-summary">
      <div class="d-flex flex-wrap justify-content-between align-items-start gap-3">
        <div>
          <div class="summary-title">Decision</div>
          <div class="summary-decision fw-semibold">${esc(decisionLabel(data.final_decision))}</div>
          <div class="summary-sub">${esc(data.one_sentence_summary || "")}</div>
        </div>
        <div class="summary-actions">
          <button class="btn btn-outline-secondary btn-sm" type="button" data-action="verify-insurance">Verify Insurance</button>
          <button class="btn btn-primary btn-sm" type="button" data-action="accept-decline">Accept / Decline</button>
          <button class="btn btn-outline-secondary btn-sm" type="button" data-action="send-to-pcc">Send to PCC</button>
          <button class="btn btn-outline-secondary btn-sm" type="button" onclick="window.print()">Print / Export</button>
        </div>
      </div>
      <div class="summary-pills mt-3">
        ${pill(`Safety: ${derived.safety_risk || "unknown"}`, riskLevelToColor(derived.safety_risk))}
        ${pill(`Financial: ${derived.financial_risk || "unknown"}`, riskLevelToColor(derived.financial_risk))}
        ${pill(`Long-term: ${derived.long_term_stay_risk || "unknown"}`, riskLevelToColor(derived.long_term_stay_risk))}
        ${pill(`Distance: ${derived.distance_status || "unknown"}`, "secondary")}
        ${pill(`Hard stops: ${hardStops.length}`, hardStops.length ? "danger" : "secondary")}
      </div>
      ${missingCriticalBox}
      <div class="alert alert-warning mt-3">
        <strong>Human sign-off required:</strong> verify evidence quotes and document the final disposition.
      </div>
      ${hardStops.length ? `
        <div class="alert alert-danger mt-3 mb-0">
          <strong>Hard stops:</strong>
          <ul class="mb-0">${hardStops.map(x => `<li>${esc(x)}</li>`).join("")}</ul>
        </div>` : ""
      }
      ${redFlags.length ? `
        <div class="mt-3">
          <div class="text-muted small mb-1">Red flags</div>
          ${listItemsWithFlags(redFlags, [])}
        </div>` : ""
      }
      ${(data.policy_reasons || []).length ? `
        <div class="mt-3">
          <div class="text-muted small mb-1">Policy reasons</div>
          <ul class="mb-0">${(data.policy_reasons || []).map(x => `<li>${esc(x)}</li>`).join("")}</ul>
        </div>` : ""
      }
      <details class="mt-3">
        <summary class="text-muted small">How these are calculated</summary>
        <div class="small text-muted mt-2">
          <div><strong>Safety</strong>: derived from clinical risks (e.g., oxygen needs, wounds, falls, dialysis) and hard stops.</div>
          <div><strong>Financial</strong>: derived from payor mix and high-cost medication flags.</div>
          <div><strong>Long-term</strong>: derived from discharge barriers, social risks, and Medicaid indicators.</div>
          <div><strong>Distance</strong>: placeholder from address checks (not currently calculated).</div>
          <div><strong>Hard stops</strong>: deterministic rules based on facility constraints (e.g., max oxygen LPM).</div>
        </div>
      </details>
    </div>
  `;

  const header = `
    <div class="card shadow-sm border-0 mb-3">
      <div class="card-body p-4">
        ${decisionSummary}
      </div>
    </div>
  `;

  const gender = demo.gender || "";
  const genderSuffix = gender && !isUnknown(gender) ? ` (${gender})` : "";
  const nameLine = `${demo.name || "unknown"}${genderSuffix}`;
  const midnights = qualifyingStay.inpatient_midnights;
  let qualifyingLine = qualifyingStay.qualifying_stay || "unknown";
  if (midnights !== null && midnights !== undefined && midnights !== "") {
    qualifyingLine = `${qualifyingLine} (${midnights} inpatient midnights)`;
  }

  const snapshot = `
    <div class="card shadow-sm border-0 mb-3">
      <div class="card-body p-4">
        <div class="h6 mb-3">Snapshot</div>
        ${kvRow("Name", nameLine, pickEvidence(demo.name_evidence, demo.evidence_items || demo.evidence_quote))}
        ${kvRow("Medicare qualifying stay", qualifyingLine, pickEvidence(qualifyingStay.qualifying_stay_evidence, qualifyingStay.evidence_items || qualifyingStay.evidence_quote))}
        ${qualifyingStay.notes ? `<div class="text-muted small"><button class="evidence-link" type="button" ${evidenceAttrs(pickEvidence(qualifyingStay.notes_evidence, qualifyingStay.evidence_items || qualifyingStay.evidence_quote))}>${esc(qualifyingStay.notes)}</button></div>` : ""}
        ${evidenceBox(qualifyingStay.evidence_items || qualifyingStay.evidence_quote)}
        ${kvRow("Age", (demo.age ?? "unknown"), pickEvidence(demo.age_evidence, demo.evidence_items || demo.evidence_quote))}
        ${kvRow("Height", demo.height || "unknown", pickEvidence(demo.height_evidence, demo.evidence_items || demo.evidence_quote))}
        ${kvRow("Weight", demo.weight || "unknown", pickEvidence(demo.weight_evidence, demo.evidence_items || demo.evidence_quote))}
        ${kvRow("Mental status", mental.summary || "unknown", pickEvidence(mental.summary_evidence, mental.evidence_items || mental.evidence_quote))}
        <div class="mt-2">${evidenceBox(demo.evidence_items || demo.evidence_quote)}</div>

        <div class="mt-3">
          <div class="text-muted small">Address (distance check later)</div>
          <div class="fw-semibold">
            <button class="evidence-link" type="button" ${evidenceAttrs(pickEvidence(addr.raw_evidence, addr.evidence_items || addr.evidence_quote))}>${esc(addr.raw || "unknown")}</button>
          </div>
          ${evidenceBox(addr.evidence_items || addr.evidence_quote)}
        </div>

        <div class="mt-3">
          <div class="h6 mb-2">Payors (exact)</div>
          ${kvRow(`Primary (${pay.primary_source_field || "source"})`, pay.primary || "unknown", pickEvidence(pay.primary_evidence, pay.primary_evidence_quote))}
          ${evidenceBox(pay.primary_evidence || pay.primary_evidence_quote)}
          ${kvRow(`Secondary (${pay.secondary_source_field || "source"})`, pay.secondary || "unknown", pickEvidence(pay.secondary_evidence, pay.secondary_evidence_quote))}
          ${evidenceBox(pay.secondary_evidence || pay.secondary_evidence_quote)}
        </div>

        <div class="mt-3">
          <div class="text-muted small">Primary Diagnosis (current hospitalization)</div>
          <div class="fw-semibold">
            <button class="evidence-link" type="button" ${evidenceAttrs(pickEvidence(pdx.diagnosis_evidence, pdx.evidence_items || pdx.evidence_quote))}>${esc(pdx.diagnosis || "unknown")}</button>
          </div>
          ${evidenceBox(pdx.evidence_items || pdx.evidence_quote)}
        </div>

        <div class="mt-3">
          <div class="text-muted small">Secondary diagnoses</div>
          ${listItems(sdx.items || [], pickEvidence(sdx.items_evidence, sdx.evidence_items || sdx.evidence_quote))}
          ${evidenceBox(sdx.evidence_items || sdx.evidence_quote)}
        </div>

        <div class="mt-3">
          <div class="h6 mb-2">Recommended next steps</div>
          ${listItems(data.recommended_next_steps || [], [])}
        </div>
      </div>
    </div>
  `;

  const details = `
    <div class="card shadow-sm border-0 mb-3">
      <div class="card-body p-4">
        <div class="h6 mb-3">Details</div>
        <div class="accordion" id="detailsAcc">
          ${accordionItem("acc_fall", "Fall risk", `
              ${kvRow("Status", fall.status || "unknown", pickEvidence(fall.status_evidence, fall.evidence_items || fall.evidence_quote))}
              ${kvRow("Assist/device", fall.assist_device || "unknown", pickEvidence(fall.assist_device_evidence, fall.evidence_items || fall.evidence_quote))}
              ${kvRow("Falls last 3 months", fall.recent_falls_last_3_months || "unknown", pickEvidence(fall.recent_falls_last_3_months_evidence, fall.evidence_items || fall.evidence_quote))}
              ${kvRow("Injury from fall", fall.injury_from_fall || "unknown", pickEvidence(fall.injury_from_fall_evidence, fall.evidence_items || fall.evidence_quote))}
              <div class="mt-2">
                <div class="text-muted small">Details</div>
                <button class="evidence-link" type="button" ${evidenceAttrs(pickEvidence(fall.details_evidence, fall.evidence_items || fall.evidence_quote))}>${esc(fall.details || "unknown")}</button>
              </div>
              <div class="mt-2"><div class="text-muted small">Implied fall evidence</div>${listItems(fall.implied_fall_evidence || [], pickEvidence(fall.implied_fall_evidence_items, fall.evidence_items || fall.evidence_quote))}</div>
              ${evidenceBox(fall.evidence_items || fall.evidence_quote)}
          `, true)}
          ${accordionItem("acc_meds", `High-cost medications (>$ threshold/month) ${highCostCount ? `<span class="badge text-bg-danger ms-2">${highCostCount}</span>` : ""}`, `
              <div class="alert alert-info small">
                Medication costs are estimated (no web lookup). Any flagged med should be manually verified.
              </div>
              ${renderHighCostMeds(data)}
          `, false, true)}
          ${accordionItem("acc_iv_meds", "IV Medications", `
              ${renderIvMeds(ivMeds)}
          `)}
          ${accordionItem("acc_cog", "Cognition / Decision-making", `
              ${kvRow("A&O x", cog.ao_x || "unknown", pickEvidence(cog.ao_x_evidence, cog.evidence_items || cog.evidence_quote))}
              ${kvRow("Capacity concerns", cog.capacity_concerns || "unknown", pickEvidence(cog.capacity_concerns_evidence, cog.evidence_items || cog.evidence_quote))}
              ${kvRow("DPOA present", cog.dpoa_present || "unknown", pickEvidence(cog.dpoa_present_evidence, cog.evidence_items || cog.evidence_quote))}
              ${kvRow("Decision maker", cog.decision_maker || "unknown", pickEvidence(cog.decision_maker_evidence, cog.evidence_items || cog.evidence_quote))}
              ${evidenceBox(cog.evidence_items || cog.evidence_quote)}
          `)}
          ${accordionItem("acc_oxy", "Oxygen / CPAP / BiPAP", `
              ${kvRow("Uses oxygen", oxy.uses_oxygen || "unknown", pickEvidence(oxy.uses_oxygen_evidence, oxy.evidence_items || oxy.evidence_quote))}
              ${kvRow("Liters/min", oxy.liters_per_min || "unknown", pickEvidence(oxy.liters_per_min_evidence, oxy.evidence_items || oxy.evidence_quote))}
              ${kvRow("Delivery method", oxy.delivery_method || "unknown", pickEvidence(oxy.delivery_method_evidence, oxy.evidence_items || oxy.evidence_quote))}
              ${kvRow("CPAP/BiPAP", oxy.cpap_or_bipap || "unknown", pickEvidence(oxy.cpap_or_bipap_evidence, oxy.evidence_items || oxy.evidence_quote))}
              ${evidenceBox(oxy.evidence_items || oxy.evidence_quote)}
          `)}
          ${accordionItem("acc_therapy", "Therapy (PT / OT / ST)", `
              <div class="mb-2">
                <div class="text-muted small">Reason for SNF</div>
                <button class="evidence-link" type="button" ${evidenceAttrs(pickEvidence(therapy.reason_for_snf_evidence, therapy.evidence_items || therapy.evidence_quote))}>${esc(therapy.reason_for_snf || "unknown")}</button>
              </div>
              ${kvRow("Participation", therapy.participation || "unknown", pickEvidence(therapy.participation_evidence, therapy.evidence_items || therapy.evidence_quote))}
              <div class="mt-2"><div class="text-muted small">PT</div><button class="evidence-link" type="button" ${evidenceAttrs(pickEvidence(therapy.pt_evidence, therapy.evidence_items || therapy.evidence_quote))}>${esc(therapy.pt || "unknown")}</button></div>
              ${kvRow("PT function level", therapy.pt_function_level || "unknown", pickEvidence(therapy.pt_function_level_evidence, therapy.evidence_items || therapy.evidence_quote))}
              <div class="mt-2"><div class="text-muted small">OT</div><button class="evidence-link" type="button" ${evidenceAttrs(pickEvidence(therapy.ot_evidence, therapy.evidence_items || therapy.evidence_quote))}>${esc(therapy.ot || "unknown")}</button></div>
              ${kvRow("OT function level", therapy.ot_function_level || "unknown", pickEvidence(therapy.ot_function_level_evidence, therapy.evidence_items || therapy.evidence_quote))}
              <div class="mt-2"><div class="text-muted small">ST</div><button class="evidence-link" type="button" ${evidenceAttrs(pickEvidence(therapy.st_evidence, therapy.evidence_items || therapy.evidence_quote))}>${esc(therapy.st || "unknown")}</button></div>
              ${kvRow("ST function level", therapy.st_function_level || "unknown", pickEvidence(therapy.st_function_level_evidence, therapy.evidence_items || therapy.evidence_quote))}
              ${evidenceBox(therapy.evidence_items || therapy.evidence_quote)}
          `)}
          ${accordionItem("acc_tubes", "Tubes (NG/OG/G)", `
              ${kvRow("NG-tube", tubes.ng_tube || "unknown", pickEvidence(tubes.ng_tube_evidence, tubes.evidence_items || tubes.evidence_quote))}
              ${kvRow("OG-tube", tubes.og_tube || "unknown", pickEvidence(tubes.og_tube_evidence, tubes.evidence_items || tubes.evidence_quote))}
              ${kvRow("G-tube", tubes.g_tube || "unknown", pickEvidence(tubes.g_tube_evidence, tubes.evidence_items || tubes.evidence_quote))}
              <div class="mt-2"><div class="text-muted small">Other devices</div><button class="evidence-link" type="button" ${evidenceAttrs(pickEvidence(tubes.other_devices_evidence, tubes.evidence_items || tubes.evidence_quote))}>${esc(tubes.other_devices || "unknown")}</button></div>
              ${evidenceBox(tubes.evidence_items || tubes.evidence_quote)}
          `)}
          ${accordionItem("acc_dialysis", "Dialysis", `
              ${kvRow("Requires dialysis", dialysis.requires_dialysis || "unknown", pickEvidence(dialysis.requires_dialysis_evidence, dialysis.evidence_items || dialysis.evidence_quote))}
              ${kvRow("Type", dialysis.dialysis_type || "unknown", pickEvidence(dialysis.dialysis_type_evidence, dialysis.evidence_items || dialysis.evidence_quote))}
              ${kvRow("Frequency", dialysis.frequency || "unknown", pickEvidence(dialysis.frequency_evidence, dialysis.evidence_items || dialysis.evidence_quote))}
              <div class="mt-2"><div class="text-muted small">Access site</div>${listItems(dialysis.access_site || [], pickEvidence(dialysis.access_site_evidence, dialysis.evidence_items || dialysis.evidence_quote))}</div>
              ${kvRow("Location", dialysis.dialysis_location || "unknown", pickEvidence(dialysis.dialysis_location_evidence, dialysis.evidence_items || dialysis.evidence_quote))}
              ${kvRow("Transport required", dialysis.transport_required || "unknown", pickEvidence(dialysis.transport_required_evidence, dialysis.evidence_items || dialysis.evidence_quote))}
              <div class="mt-2"><div class="text-muted small">Special considerations</div><button class="evidence-link" type="button" ${evidenceAttrs(pickEvidence(dialysis.special_considerations_evidence, dialysis.evidence_items || dialysis.evidence_quote))}>${esc(dialysis.special_considerations || "unknown")}</button></div>
              ${evidenceBox(dialysis.evidence_items || dialysis.evidence_quote)}
          `)}
          ${accordionItem("acc_wounds", "Wound management", `
              ${kvRow("Active wounds", wound.has_active_wounds || "unknown", pickEvidence(wound.has_active_wounds_evidence, wound.evidence_items || wound.evidence_quote))}
              ${kvRow("Pressure ulcer", wound.pressure_ulcer || "unknown", pickEvidence(wound.pressure_ulcer_evidence, wound.evidence_items || wound.evidence_quote))}
              ${kvRow("Pressure ulcer stage", wound.pressure_ulcer_stage || "unknown", pickEvidence(wound.pressure_ulcer_stage_evidence, wound.evidence_items || wound.evidence_quote))}
              ${kvRow("Stage 2 count", (wound.pressure_ulcer_stage2_count ?? "unknown"), pickEvidence(wound.pressure_ulcer_stage2_count_evidence, wound.evidence_items || wound.evidence_quote))}
              <div class="mt-2"><div class="text-muted small">Other wound types</div>${listItems(wound.other_wound_types || [], pickEvidence(wound.other_wound_types_evidence, wound.evidence_items || wound.evidence_quote))}</div>
              ${kvRow("LAL recommended", wound.lal_recommended || "unknown", pickEvidence(wound.lal_recommended_evidence, wound.evidence_items || wound.evidence_quote))}
              ${evidenceBox(wound.evidence_items || wound.evidence_quote)}
          `)}
          ${accordionItem("acc_social", "Social / Psychosocial risk", `
              ${kvRow("Homelessness", social.homelessness || "unknown", pickEvidence(social.homelessness_evidence, social.evidence_items || social.evidence_quote))}
              ${kvRow("Hoarding", social.hoarding || "unknown", pickEvidence(social.hoarding_evidence, social.evidence_items || social.evidence_quote))}
              ${kvRow("APS open case", social.aps_open_case || "unknown", pickEvidence(social.aps_open_case_evidence, social.evidence_items || social.evidence_quote))}
              ${kvRow("Caregiver support", social.caregiver_support || "unknown", pickEvidence(social.caregiver_support_evidence, social.evidence_items || social.evidence_quote))}
              ${kvRow("Home safety concerns", social.home_safety_concerns || "unknown", pickEvidence(social.home_safety_concerns_evidence, social.evidence_items || social.evidence_quote))}
              <div class="mt-2"><div class="text-muted small">Notes</div><button class="evidence-link" type="button" ${evidenceAttrs(pickEvidence(social.psychosocial_notes_evidence, social.evidence_items || social.evidence_quote))}>${esc(social.psychosocial_notes || "unknown")}</button></div>
              ${evidenceBox(social.evidence_items || social.evidence_quote)}
          `)}
          ${accordionItem("acc_diet", "Diet / Texture", `
              ${kvRow("Diet", diet.diet_order || "unknown", pickEvidence(diet.diet_order_evidence, diet.evidence_items || diet.evidence_quote))}
              ${kvRow("Texture", diet.texture_or_consistency || "unknown", pickEvidence(diet.texture_or_consistency_evidence, diet.evidence_items || diet.evidence_quote))}
              ${kvRow("Feeding assistance", diet.feeding_assistance || "unknown", pickEvidence(diet.feeding_assistance_evidence, diet.evidence_items || diet.evidence_quote))}
              ${evidenceBox(diet.evidence_items || diet.evidence_quote)}
          `)}
          ${accordionItem("acc_onc", "Oncology", `
              ${kvRow("History of cancer", onc.history_of_cancer || "unknown", pickEvidence(onc.history_of_cancer_evidence, onc.evidence_items || onc.evidence_quote))}
              ${kvRow("Active chemo", onc.active_chemo || "unknown", pickEvidence(onc.active_chemo_evidence, onc.evidence_items || onc.evidence_quote))}
              ${kvRow("Active radiation", onc.active_radiation || "unknown", pickEvidence(onc.active_radiation_evidence, onc.evidence_items || onc.evidence_quote))}
              <div class="mt-2"><div class="text-muted small">Oncology meds</div>${listItems(onc.oncology_meds || [], pickEvidence(onc.oncology_meds_evidence, onc.evidence_items || onc.evidence_quote))}</div>
              ${evidenceBox(onc.evidence_items || onc.evidence_quote)}
          `)}
          ${accordionItem("acc_surg", "Recent surgical history", `
              <button class="evidence-link" type="button" ${evidenceAttrs(pickEvidence(surg.summary_evidence, surg.evidence_items || surg.evidence_quote))}>${esc(surg.summary || "unknown")}</button>
              ${evidenceBox(surg.evidence_items || surg.evidence_quote)}
          `)}
          ${accordionItem("acc_dme", "DME", `
              <div class="mb-2"><div class="text-muted small">Current DME</div>${listItems(dme.current_dme || [], pickEvidence(dme.current_dme_evidence, dme.evidence_items || dme.evidence_quote))}</div>
              <div class="mb-2"><div class="text-muted small">Needs DME at SNF</div>${listItems(dme.needs_dme_at_snf || [], pickEvidence(dme.needs_dme_at_snf_evidence, dme.evidence_items || dme.evidence_quote))}</div>
              ${evidenceBox(dme.evidence_items || dme.evidence_quote)}
          `)}
          ${accordionItem("acc_polst", "POLST / Code status", `
              ${kvRow("Code status", polst.code_status || "unknown", pickEvidence(polst.code_status_evidence, polst.evidence_items || polst.evidence_quote))}
              ${kvRow("POLST present", polst.polst_present || "unknown", pickEvidence(polst.polst_present_evidence, polst.evidence_items || polst.evidence_quote))}
              ${kvRow("Advance directive", polst.advance_directive || "unknown", pickEvidence(polst.advance_directive_evidence, polst.evidence_items || polst.evidence_quote))}
              ${kvRow("Healthcare decision maker", polst.healthcare_decision_maker || "unknown", pickEvidence(polst.healthcare_decision_maker_evidence, polst.evidence_items || polst.evidence_quote))}
              ${evidenceBox(polst.evidence_items || polst.evidence_quote)}
          `)}
          ${accordionItem("acc_labs", "Recent labs (contextual)", `
              <button class="evidence-link" type="button" ${evidenceAttrs(pickEvidence(labs.summary_evidence, labs.evidence_items || labs.evidence_quote))}>${esc(labs.summary || "unknown")}</button>
              ${evidenceBox(labs.evidence_items || labs.evidence_quote)}
          `)}
          ${accordionItem("acc_missing", "Missing info questions", listItems(data.missing_info_questions || [], []))}
        </div>
      </div>
    </div>

  `;

  result.innerHTML = `
    ${header}
    ${snapshot}
    ${details}
  `;
}

if (form) {
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (result) result.innerHTML = "";
    errorBox.classList.add("d-none");
    errorBox.innerHTML = "";
    loading.classList.remove("d-none");
    resetProgress();
    stopPolling();
    if (eventSource) {
      eventSource.close();
      eventSource = null;
    }

    const fd = new FormData(form);

    let res, data;
    try {
      res = await fetch("/analyze_start", { method: "POST", body: fd });
      data = await res.json();
    } catch (_err) {
      loading.classList.add("d-none");
      errorBox.classList.remove("d-none");
      errorBox.className = "alert alert-danger mt-3";
      errorBox.innerHTML = "Network/server error.";
      return;
    }

    if (!res.ok) {
      loading.classList.add("d-none");
      errorBox.classList.remove("d-none");
      errorBox.className = "alert alert-danger mt-3";
      errorBox.innerHTML = esc(data.error || "Error");
      return;
    }

    const jobId = data.job_id;
    eventSource = new EventSource(`/analyze_stream/${jobId}`);
    eventSource.addEventListener("progress", (event) => {
      try {
        const payload = JSON.parse(event.data);
        setProgress(payload.progress || 0);
        if (payload.message) {
          setProgressText(payload.message);
        }
      } catch (_err) {
        setProgressText("Analyzing referral PDF…");
      }
    });
    eventSource.addEventListener("result", (event) => {
      loading.classList.add("d-none");
      setProgress(100);
      stopPolling();
      eventSource.close();
      eventSource = null;
      const payload = JSON.parse(event.data);
      renderResult(payload);
    });
    eventSource.addEventListener("error", (event) => {
      if (eventSource) {
        eventSource.close();
        eventSource = null;
      }
      startPolling(jobId);
    });
  });
}

document.addEventListener("DOMContentLoaded", () => {
  initIntegrationsSlider();
});

function updateDecisionDisplay(label) {
  const node = document.querySelector(".summary-decision");
  if (node) node.textContent = label;
}

function updateDecisionStatus(message, variant = "info") {
  const box = document.getElementById("decisionStatus");
  if (!box) return;
  box.classList.remove("d-none");
  box.className = `alert alert-${variant} mt-3`;
  box.textContent = message;
}

function updateDecisionAudit(decision) {
  const audit = document.getElementById("decisionAudit");
  if (!audit || !decision) return;
  const fmt = (ts) => {
    if (!ts) return "—";
    const date = new Date(ts * 1000);
    return date.toLocaleString();
  };
  const rows = [
    { label: "Status", value: decision.status ? decision.status.replace("_", " ") : "—" },
    { label: "Decision", value: decision.value ? decision.value.replace("_", " ") : "—" },
    { label: "First submitted", value: decision.first_at ? `${fmt(decision.first_at)} · ${decision.first_by || "unknown"}` : "—" },
    { label: "Last update", value: decision.last_at ? `${fmt(decision.last_at)} · ${decision.last_by || "unknown"}` : "—" },
    { label: "Verified", value: decision.verified_at ? `${fmt(decision.verified_at)} · ${decision.verified_by || "unknown"}` : "—" },
    { label: "Notes", value: decision.note || "—" },
  ];
  audit.innerHTML = rows.map((row) => (
    `<div class="audit-row"><div class="audit-label">${esc(row.label)}</div><div class="audit-value">${esc(row.value)}</div></div>`
  )).join("");
}

const decisionModalEl = document.getElementById("decisionModal");
const decisionModal = decisionModalEl && window.bootstrap
  ? new window.bootstrap.Modal(decisionModalEl)
  : null;

const pdfState = {
  available: false,
  reportId: null,
  loaded: false,
  doc: null,
  pageNum: 1,
  viewport: null,
};

const pdfColumn = document.getElementById("pdfColumn");
const pdfCanvas = document.getElementById("pdfCanvas");
const pdfHighlights = document.getElementById("pdfHighlights");
const pdfStatus = document.getElementById("pdfStatus");
const pdfPageLabel = document.getElementById("pdfPageLabel");
const pdfPrev = document.getElementById("pdfPrev");
const pdfNext = document.getElementById("pdfNext");

function setPdfStatus(text) {
  if (pdfStatus) pdfStatus.textContent = text;
}

function showPdfColumn() {
  if (pdfColumn && pdfColumn.classList.contains("d-none")) {
    pdfColumn.classList.remove("d-none");
  }
}

async function loadPdfDocument(reportId) {
  if (!window.pdfjsLib || !pdfCanvas) return null;
  if (pdfState.loaded) return pdfState.doc;
  setPdfStatus("Loading PDF…");
  const res = await fetch(`/reports/${reportId}/pdf-url`);
  if (!res.ok) {
    const msg = await res.text();
    throw new Error(`PDF URL failed: ${msg}`);
  }
  const payload = await res.json();
  if (!payload.url) throw new Error("Missing PDF URL");

  window.pdfjsLib.GlobalWorkerOptions.workerSrc =
    "https://cdnjs.cloudflare.com/ajax/libs/pdf.js/2.6.347/pdf.worker.min.js";
  const loadingTask = window.pdfjsLib.getDocument(payload.url);
  pdfState.doc = await loadingTask.promise;
  pdfState.loaded = true;
  pdfState.pageNum = 1;
  return pdfState.doc;
}

async function renderPdfPage(pageNum) {
  if (!pdfState.doc || !pdfCanvas) return;
  const page = await pdfState.doc.getPage(pageNum);
  const wrap = pdfCanvas.parentElement;
  const baseViewport = page.getViewport({ scale: 1 });
  const scale = wrap ? (wrap.clientWidth / baseViewport.width) : 1;
  const viewport = page.getViewport({ scale });
  const ctx = pdfCanvas.getContext("2d");
  pdfCanvas.width = viewport.width;
  pdfCanvas.height = viewport.height;
  pdfCanvas.style.width = `${viewport.width}px`;
  pdfCanvas.style.height = `${viewport.height}px`;
  if (pdfHighlights) {
    pdfHighlights.style.width = `${viewport.width}px`;
    pdfHighlights.style.height = `${viewport.height}px`;
  }
  pdfState.viewport = viewport;
  pdfState.pageNum = pageNum;
  if (pdfPageLabel) pdfPageLabel.textContent = `Page ${pageNum} / ${pdfState.doc.numPages}`;
  await page.render({ canvasContext: ctx, viewport }).promise;
}

function clearPdfHighlights() {
  if (pdfHighlights) pdfHighlights.innerHTML = "";
}

function drawPdfHighlights(matches) {
  if (!pdfHighlights || !pdfState.viewport) return;
  clearPdfHighlights();
  matches.forEach((match) => {
    const bbox = match.bbox;
    if (!bbox) return;
    const left = bbox.left * pdfState.viewport.width;
    const top = bbox.top * pdfState.viewport.height;
    const width = bbox.width * pdfState.viewport.width;
    const height = bbox.height * pdfState.viewport.height;
    const div = document.createElement("div");
    div.className = "pdf-highlight";
    div.style.left = `${left}px`;
    div.style.top = `${top}px`;
    div.style.width = `${width}px`;
    div.style.height = `${height}px`;
    pdfHighlights.appendChild(div);
  });
}

async function showEvidenceInPdf(quote, pageNum) {
  if (!pdfState.reportId) return;
  showPdfColumn();
  const doc = await loadPdfDocument(pdfState.reportId);
  if (!doc) return;
  const page = pageNum || 1;
  await renderPdfPage(page);
  clearPdfHighlights();
  if (!quote) {
    setPdfStatus(`PDF ready · page ${page}`);
    return;
  }
  setPdfStatus("Locating evidence…");
  const params = new URLSearchParams({ quote });
  if (pageNum) params.set("page", String(pageNum));
  const res = await fetch(`/reports/${pdfState.reportId}/evidence?${params.toString()}`);
  if (!res.ok) {
    setPdfStatus("Evidence lookup failed");
    return;
  }
  const payload = await res.json();
  const matches = payload.matches || [];
  if (!matches.length) {
    setPdfStatus("Evidence not found on that page");
    return;
  }
  const targetPage = matches[0].page_number || page;
  if (targetPage !== page) {
    await renderPdfPage(targetPage);
  }
  drawPdfHighlights(matches.filter(m => (m.page_number || page) === targetPage));
  setPdfStatus(`Highlighted ${matches.length} match${matches.length === 1 ? "" : "es"}`);
}

function initPdfEvidence(data) {
  const pdfInfo = data?.pdf || {};
  if (!pdfInfo.available) return;
  pdfState.available = true;
  pdfState.reportId = pdfInfo.report_id;
  showPdfColumn();
  if (pdfInfo.textract_status && pdfInfo.textract_status !== "ready") {
    setPdfStatus(`Textract: ${pdfInfo.textract_status}`);
  } else {
    setPdfStatus("Click a field to view evidence");
  }
}

if (pdfPrev) {
  pdfPrev.addEventListener("click", () => {
    if (!pdfState.doc) return;
    const next = Math.max(1, pdfState.pageNum - 1);
    renderPdfPage(next).then(() => clearPdfHighlights());
  });
}

if (pdfNext) {
  pdfNext.addEventListener("click", () => {
    if (!pdfState.doc) return;
    const next = Math.min(pdfState.doc.numPages, pdfState.pageNum + 1);
    renderPdfPage(next).then(() => clearPdfHighlights());
  });
}

document.addEventListener("click", (event) => {
  const actionBtn = event.target.closest("[data-action]");
  if (actionBtn) {
    const action = actionBtn.dataset.action;
    if (action === "accept-decline") {
      if (decisionModal) decisionModal.show();
      return;
    }
  }
  const decisionBtn = event.target.closest("[data-decision]");
  if (decisionBtn) {
    const decision = decisionBtn.dataset.decision;
    const reportEl = document.getElementById("reportDataUrl");
    const reportId = reportEl?.dataset?.reportId;
    if (!reportId) return;
    const noteInput = document.getElementById("decisionNoteInput");
    const note = noteInput ? noteInput.value.trim() : "";
    fetch(`/reports/${reportId}/decision`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ decision, note })
    })
      .then(async (res) => {
        const data = await res.json().catch(() => ({}));
        if (!res.ok) throw new Error(data.error || "Decision update failed");
        updateDecisionDisplay(decision === "needs_review" ? "Needs Review" : decision === "accept" ? "Accept" : "Decline");
        if (data.status === "verified") {
          updateDecisionStatus("Decision finalized by admin.", "success");
        } else {
          updateDecisionStatus("Decision submitted for admin verification.", "info");
        }
        updateDecisionAudit({
          status: data.status,
          value: data.decision,
          first_at: data.submitted_at,
          first_by: null,
          last_at: data.submitted_at,
          last_by: null,
          verified_at: data.verified_at,
          verified_by: data.verified_by,
          note
        });
      })
      .catch((err) => {
        console.error("Decision update failed", err);
        updateDecisionStatus("Unable to submit decision.", "danger");
      })
      .finally(() => {
        if (noteInput) noteInput.value = "";
        if (decisionModal) decisionModal.hide();
      });
    return;
  }
  const btn = event.target.closest(".evidence-link");
  if (!btn || !pdfState.available) return;
  const quote = btn.dataset.evidence || "";
  const pageAttr = btn.dataset.page || "";
  const pageNum = pageAttr ? Number(pageAttr) : null;
  showEvidenceInPdf(quote, Number.isFinite(pageNum) ? pageNum : null).catch((err) => {
    console.error("PDF evidence error", err);
    setPdfStatus("Unable to render evidence");
  });
});

const reportDataEl = document.getElementById("reportDataUrl");
if (reportDataEl && result) {
  const url = reportDataEl.dataset.url;
  fetch(url)
    .then(async (res) => {
      const text = await res.text();
      if (!res.ok) {
        throw new Error(`Report fetch failed (${res.status}): ${text.slice(0, 200)}`);
      }
      try {
        return JSON.parse(text);
      } catch (err) {
        throw new Error(`Report JSON parse failed: ${err} | ${text.slice(0, 200)}`);
      }
    })
    .then((data) => {
      try {
        renderResult(data);
        initPdfEvidence(data);
        updateDecisionAudit(data?.decision || null);
        const decision = data?.decision || {};
        if (decision?.status === "pending_admin") {
          updateDecisionStatus("Decision pending admin verification.", "info");
        } else if (decision?.status === "verified") {
          updateDecisionStatus("Decision verified by admin.", "success");
        }
      } catch (err) {
        console.error("Report render failed", err);
        throw err;
      }
    })
    .catch((err) => {
      console.error("Report load failed", err);
      if (errorBox) {
        errorBox.classList.remove("d-none");
        errorBox.className = "alert alert-danger mt-3";
        errorBox.innerHTML = "Failed to load report.";
      }
    });
}
