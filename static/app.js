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

function decisionBadge(decision) {
  const map = { accept: "text-bg-success", needs_review: "text-bg-warning", decline: "text-bg-danger" };
  return `<span class="badge rounded-pill ${map[decision] || "text-bg-secondary"}">${esc(decision)}</span>`;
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

function evidenceBox(text) {
  if (!text) return "";
  return `
    <details class="evidence mt-2">
      <summary class="evidence-label">Evidence</summary>
      <div>${esc(text)}</div>
    </details>
  `;
}

function kvRow(label, value) {
  return `
    <div class="d-flex justify-content-between gap-3 py-2 border-bottom">
      <div class="text-muted">${esc(label)}</div>
      <div class="text-end fw-semibold">${esc(value)}</div>
    </div>
  `;
}

function listItems(arr) {
  if (!arr || !arr.length) return `<div class="text-muted">None.</div>`;
  return `<ul class="mb-0">${arr.map(x => `<li>${esc(x)}</li>`).join("")}</ul>`;
}

function listItemsWithFlags(arr) {
  if (!arr || !arr.length) return `<div class="text-muted">None.</div>`;
  return `
    <ul class="mb-0">
      ${arr.map(item => {
        const text = (item || "").toString();
        const low = text.toLowerCase();
        const isFlag = ["oxygen", "chemo", "radiation", "fall", "medicaid", "aps", "homeless"].some(k => low.includes(k));
        return `<li class="${isFlag ? "risk-flag" : ""}">${esc(text)}</li>`;
      }).join("")}
    </ul>
  `;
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
              <td class="fw-semibold">${esc(m.name)}</td>
              <td>${esc(m.dose)}</td>
              <td>${esc(m.route)}</td>
              <td>${esc(m.frequency)}</td>
              <td>${pill("HIGH", "danger")}</td>
            </tr>
            <tr>
              <td colspan="5" class="pt-0">
                ${m.notes ? `<div class="text-muted small">${esc(m.notes)}</div>` : ""}
                ${evidenceBox(m.evidence_quote)}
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
        return `<li>${esc(line)}${evidenceBox(m.evidence_quote)}</li>`;
      }).join("")}
    </ul>
  `;
}

function renderResult(data) {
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

  const stickySummary = `
    <div class="sticky-summary">
      <div class="summary-main">
        <div class="summary-title">Decision</div>
        ${decisionBadge(data.final_decision)}
        <div class="summary-sub">${esc(data.one_sentence_summary || "")}</div>
      </div>
      <div class="summary-pills">
        ${pill(`Safety: ${derived.safety_risk || "unknown"}`, riskLevelToColor(derived.safety_risk))}
        ${pill(`Financial: ${derived.financial_risk || "unknown"}`, riskLevelToColor(derived.financial_risk))}
        ${pill(`Long-term: ${derived.long_term_stay_risk || "unknown"}`, riskLevelToColor(derived.long_term_stay_risk))}
        ${pill(`Hard stops: ${hardStops.length}`, hardStops.length ? "danger" : "secondary")}
      </div>
      <div class="summary-actions">
        <button class="btn btn-outline-secondary btn-sm" type="button" onclick="window.print()">Print / Export</button>
      </div>
    </div>
  `;

  const missingCriticalBox = missingCritical.length ? `
    <div class="alert alert-warning">
      <strong>Missing critical info:</strong>
      <ul class="mb-0">${missingCritical.map(x => `<li>${esc(x)}</li>`).join("")}</ul>
    </div>
  ` : "";

  const header = `
    ${stickySummary}
    <div class="card shadow-sm border-0 mb-3">
      <div class="card-body p-4">
        <div class="d-flex flex-wrap justify-content-between align-items-start gap-3">
          <div>
            <div class="d-flex align-items-center gap-2">
              <div class="h5 mb-0">Decision Memo</div>
              ${decisionBadge(data.final_decision)}
            </div>
            <div class="text-muted mt-1">${esc(data.one_sentence_summary)}</div>
          </div>
          <div class="text-end">
            <div class="small text-muted">Confidence: ${esc(data.confidence_0_1)}</div>
          </div>
        </div>

        <div class="row g-2 mt-3">
          <div class="col-12">
            <div class="kpi h-100">
              <div class="d-flex flex-wrap gap-2">
                ${pill(`Safety: ${derived.safety_risk || "unknown"}`, riskLevelToColor(derived.safety_risk))}
                ${pill(`Financial: ${derived.financial_risk || "unknown"}`, riskLevelToColor(derived.financial_risk))}
                ${pill(`Long-term: ${derived.long_term_stay_risk || "unknown"}`, riskLevelToColor(derived.long_term_stay_risk))}
                ${pill(`Distance: ${derived.distance_status || "unknown"}`, "secondary")}
              </div>
              ${hardStops.length ? `
                <div class="alert alert-danger mt-3 mb-0">
                  <strong>Hard stops:</strong>
                  <ul class="mb-0">${hardStops.map(x => `<li>${esc(x)}</li>`).join("")}</ul>
                </div>` : ""
              }
            </div>
          </div>
        </div>

        ${redFlags.length ? `
          <div class="mt-3">
            <div class="text-muted small mb-1">Red flags</div>
            ${listItemsWithFlags(redFlags)}
          </div>` : ""
        }

        ${(data.policy_reasons || []).length ? `
          <div class="mt-3">
            <div class="text-muted small mb-1">Policy reasons</div>
            <ul class="mb-0">${(data.policy_reasons || []).map(x => `<li>${esc(x)}</li>`).join("")}</ul>
          </div>` : ""
        }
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
        ${kvRow("Name", nameLine)}
        ${kvRow("Medicare qualifying stay", qualifyingLine)}
        ${qualifyingStay.notes ? `<div class="text-muted small">${esc(qualifyingStay.notes)}</div>` : ""}
        ${evidenceBox(qualifyingStay.evidence_quote)}
        ${kvRow("Age", (demo.age ?? "unknown"))}
        ${kvRow("Height", demo.height || "unknown")}
        ${kvRow("Weight", demo.weight || "unknown")}
        ${kvRow("Mental status", mental.summary || "unknown")}
        <div class="mt-2">${evidenceBox(demo.evidence_quote)}</div>

        <div class="mt-3">
          <div class="text-muted small">Address (distance check later)</div>
          <div class="fw-semibold">${esc(addr.raw || "unknown")}</div>
          ${evidenceBox(addr.evidence_quote)}
        </div>

        <div class="mt-3">
          <div class="h6 mb-2">Payors (exact)</div>
          ${kvRow(`Primary (${pay.primary_source_field || "source"})`, pay.primary || "unknown")}
          ${evidenceBox(pay.primary_evidence_quote)}
          ${kvRow(`Secondary (${pay.secondary_source_field || "source"})`, pay.secondary || "unknown")}
          ${evidenceBox(pay.secondary_evidence_quote)}
        </div>

        <div class="mt-3">
          <div class="text-muted small">Primary Diagnosis (current hospitalization)</div>
          <div class="fw-semibold">${esc(pdx.diagnosis || "unknown")}</div>
          ${evidenceBox(pdx.evidence_quote)}
        </div>

        <div class="mt-3">
          <div class="text-muted small">Secondary diagnoses</div>
          ${listItems(sdx.items || [])}
          ${evidenceBox(sdx.evidence_quote)}
        </div>

        ${missingCriticalBox}

        <div class="mt-3">
          <div class="h6 mb-2">Recommended next steps</div>
          ${listItems(data.recommended_next_steps || [])}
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
              ${kvRow("Status", fall.status || "unknown")}
              ${kvRow("Assist/device", fall.assist_device || "unknown")}
              ${kvRow("Falls last 3 months", fall.recent_falls_last_3_months || "unknown")}
              ${kvRow("Injury from fall", fall.injury_from_fall || "unknown")}
              <div class="mt-2"><div class="text-muted small">Details</div><div>${esc(fall.details || "unknown")}</div></div>
              <div class="mt-2"><div class="text-muted small">Implied fall evidence</div>${listItems(fall.implied_fall_evidence || [])}</div>
              ${evidenceBox(fall.evidence_quote)}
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
              ${kvRow("A&O x", cog.ao_x || "unknown")}
              ${kvRow("Capacity concerns", cog.capacity_concerns || "unknown")}
              ${kvRow("DPOA present", cog.dpoa_present || "unknown")}
              ${kvRow("Decision maker", cog.decision_maker || "unknown")}
              ${evidenceBox(cog.evidence_quote)}
          `)}
          ${accordionItem("acc_oxy", "Oxygen / CPAP / BiPAP", `
              ${kvRow("Uses oxygen", oxy.uses_oxygen || "unknown")}
              ${kvRow("Liters/min", oxy.liters_per_min || "unknown")}
              ${kvRow("Delivery method", oxy.delivery_method || "unknown")}
              ${kvRow("CPAP/BiPAP", oxy.cpap_or_bipap || "unknown")}
              ${evidenceBox(oxy.evidence_quote)}
          `)}
          ${accordionItem("acc_therapy", "Therapy (PT / OT / ST)", `
              <div class="mb-2"><div class="text-muted small">Reason for SNF</div><div class="fw-semibold">${esc(therapy.reason_for_snf || "unknown")}</div></div>
              ${kvRow("Participation", therapy.participation || "unknown")}
              <div class="mt-2"><div class="text-muted small">PT</div><div>${esc(therapy.pt || "unknown")}</div></div>
              ${kvRow("PT function level", therapy.pt_function_level || "unknown")}
              <div class="mt-2"><div class="text-muted small">OT</div><div>${esc(therapy.ot || "unknown")}</div></div>
              ${kvRow("OT function level", therapy.ot_function_level || "unknown")}
              <div class="mt-2"><div class="text-muted small">ST</div><div>${esc(therapy.st || "unknown")}</div></div>
              ${kvRow("ST function level", therapy.st_function_level || "unknown")}
              ${evidenceBox(therapy.evidence_quote)}
          `)}
          ${accordionItem("acc_tubes", "Tubes (NG/OG/G)", `
              ${kvRow("NG-tube", tubes.ng_tube || "unknown")}
              ${kvRow("OG-tube", tubes.og_tube || "unknown")}
              ${kvRow("G-tube", tubes.g_tube || "unknown")}
              <div class="mt-2"><div class="text-muted small">Other devices</div><div>${esc(tubes.other_devices || "unknown")}</div></div>
              ${evidenceBox(tubes.evidence_quote)}
          `)}
          ${accordionItem("acc_dialysis", "Dialysis", `
              ${kvRow("Requires dialysis", dialysis.requires_dialysis || "unknown")}
              ${kvRow("Type", dialysis.dialysis_type || "unknown")}
              ${kvRow("Frequency", dialysis.frequency || "unknown")}
              <div class="mt-2"><div class="text-muted small">Access site</div>${listItems(dialysis.access_site || [])}</div>
              ${kvRow("Location", dialysis.dialysis_location || "unknown")}
              ${kvRow("Transport required", dialysis.transport_required || "unknown")}
              <div class="mt-2"><div class="text-muted small">Special considerations</div><div>${esc(dialysis.special_considerations || "unknown")}</div></div>
              ${evidenceBox(dialysis.evidence_quote)}
          `)}
          ${accordionItem("acc_wounds", "Wound management", `
              ${kvRow("Active wounds", wound.has_active_wounds || "unknown")}
              ${kvRow("Pressure ulcer", wound.pressure_ulcer || "unknown")}
              ${kvRow("Pressure ulcer stage", wound.pressure_ulcer_stage || "unknown")}
              ${kvRow("Stage 2 count", (wound.pressure_ulcer_stage2_count ?? "unknown"))}
              <div class="mt-2"><div class="text-muted small">Other wound types</div>${listItems(wound.other_wound_types || [])}</div>
              ${kvRow("LAL recommended", wound.lal_recommended || "unknown")}
              ${evidenceBox(wound.evidence_quote)}
          `)}
          ${accordionItem("acc_social", "Social / Psychosocial risk", `
              ${kvRow("Homelessness", social.homelessness || "unknown")}
              ${kvRow("Hoarding", social.hoarding || "unknown")}
              ${kvRow("APS open case", social.aps_open_case || "unknown")}
              ${kvRow("Caregiver support", social.caregiver_support || "unknown")}
              ${kvRow("Home safety concerns", social.home_safety_concerns || "unknown")}
              <div class="mt-2"><div class="text-muted small">Notes</div><div>${esc(social.psychosocial_notes || "unknown")}</div></div>
              ${evidenceBox(social.evidence_quote)}
          `)}
          ${accordionItem("acc_diet", "Diet / Texture", `
              ${kvRow("Diet", diet.diet_order || "unknown")}
              ${kvRow("Texture", diet.texture_or_consistency || "unknown")}
              ${kvRow("Feeding assistance", diet.feeding_assistance || "unknown")}
              ${evidenceBox(diet.evidence_quote)}
          `)}
          ${accordionItem("acc_onc", "Oncology", `
              ${kvRow("History of cancer", onc.history_of_cancer || "unknown")}
              ${kvRow("Active chemo", onc.active_chemo || "unknown")}
              ${kvRow("Active radiation", onc.active_radiation || "unknown")}
              <div class="mt-2"><div class="text-muted small">Oncology meds</div>${listItems(onc.oncology_meds || [])}</div>
              ${evidenceBox(onc.evidence_quote)}
          `)}
          ${accordionItem("acc_surg", "Recent surgical history", `
              <div>${esc(surg.summary || "unknown")}</div>
              ${evidenceBox(surg.evidence_quote)}
          `)}
          ${accordionItem("acc_dme", "DME", `
              <div class="mb-2"><div class="text-muted small">Current DME</div>${listItems(dme.current_dme || [])}</div>
              <div class="mb-2"><div class="text-muted small">Needs DME at SNF</div>${listItems(dme.needs_dme_at_snf || [])}</div>
              ${evidenceBox(dme.evidence_quote)}
          `)}
          ${accordionItem("acc_polst", "POLST / Code status", `
              ${kvRow("Code status", polst.code_status || "unknown")}
              ${kvRow("POLST present", polst.polst_present || "unknown")}
              ${kvRow("Advance directive", polst.advance_directive || "unknown")}
              ${kvRow("Healthcare decision maker", polst.healthcare_decision_maker || "unknown")}
              ${evidenceBox(polst.evidence_quote)}
          `)}
          ${accordionItem("acc_labs", "Recent labs (contextual)", `
              <div>${esc(labs.summary || "unknown")}</div>
              ${evidenceBox(labs.evidence_quote)}
          `)}
          ${accordionItem("acc_missing", "Missing info questions", listItems(data.missing_info_questions || []))}
        </div>
      </div>
    </div>

    <div class="alert alert-warning">
      <strong>Human sign-off required:</strong> verify evidence quotes and document the final disposition.
    </div>
  `;

  result.innerHTML = `
    ${header}
    <div class="row g-4">
      <div class="col-12 col-lg-5">${snapshot}</div>
      <div class="col-12 col-lg-7">${details}</div>
    </div>
  `;
}

if (form) {
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    result.innerHTML = "";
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

const reportDataEl = document.getElementById("reportDataUrl");
if (reportDataEl && result) {
  const url = reportDataEl.dataset.url;
  fetch(url)
    .then((res) => res.json())
    .then((data) => {
      renderResult(data);
    })
    .catch((_err) => {
      if (errorBox) {
        errorBox.classList.remove("d-none");
        errorBox.className = "alert alert-danger mt-3";
        errorBox.innerHTML = "Failed to load report.";
      }
    });
}
