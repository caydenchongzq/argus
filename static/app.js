/* Argus frontend. Rendering uses the brand system; API behaviour is unchanged. */
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const SPRITE = "/static/argus-brand/assets/icons/argus-icons.svg";
const MINUS = "\u2212";
const RunDraft = globalThis.ArgusRunDraft;
let runDraftPreviewGeneration = 0;
const PAGE_PATHS = Object.freeze({ portfolio: "/portfolio", stocks: "/stocks", watchlist: "/watchlist", reports: "/reports", fund: "/fund", themes: "/themes", runs: "/runs", settings: "/settings" });
let pageNavigationGeneration = 0;
let sessionReady = Promise.resolve();

const state = {
  tab: "portfolio",
  stockProfile: null,
  stockProfileTicker: "",
  stockProfileTab: "overview",
  stockProfileLoading: false,
  stockProfileWatchlist: [],
  stockProfileWatchlistLoading: false,
  stockProfileWatchlistLoaded: false,
  stockProfileWatchlistError: "",
  stockProfileWatchlistGeneration: 0,
  portfolio: null,
  portfolioAccountId: "all",
  watchlist: [],
  refreshTickers: [],
  watchlistProposal: null,
  reports: [],
  latestByTicker: {},
  fund: null,
  fundHistory: [],
  fundTradeRows: [],
  fundTradeSort: null,
  themeReport: null,
  runs: [],
  flags: {},
  selectedReport: null,
  stockReportGeneration: 0,
  stockReport: null,
  selectedFundPath: null,
  fundLoadGeneration: 0,
  selectedRun: null,
  runScopeRows: {},
  runDraft: RunDraft.create(),
  runDraftErrors: [],
  pendingTheme: null,
  pendingRemove: null,
  logOffset: 0,
  logText: "",
  logTimer: null,
  chart: null,
  bookTickers: [],
  pendingRun: null,
  runReviewFocusOnClose: false,
  tigerPreview: null,
  tigerPreviewRequestId: 0,
  pendingAgentSave: false,
  pendingSettingsSave: false,
  settings: null,
  token: null,
  agentDoc: null,
  agentDraft: {},
  agentSelected: null,
  agentTab: "preview",
  agentQuery: "",
  agentModifiedOnly: false,
  agentLoading: false,
  agentError: "",
  agentCloseMode: null,
  settingsSection: "agents",
  settingsFormInitialized: false,
  modelCatalog: null,
  modelQuery: "",
  modelSearchTimer: null,
  modelRefreshPromise: null,
  modelRefreshInFlight: false,
  modelCatalogRequestId: 0,
  modelCatalogEpoch: 0,
  settingsFormBaseline: null,
};

let closingFromConfirm = false;

function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", "\"": "&quot;", "'": "&#39;",
  }[c]));
}

function iconSvg(name, cls = "ar-btn__icon") {
  return `<svg class="${cls}" aria-hidden="true"><use href="${SPRITE}#${name}"/></svg>`;
}

function cssVar(name) {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
}

function looksNumeric(text) {
  const t = String(text || "").replace(/\s+/g, " ").trim();
  if (!t || t === "—" || t === "-" || t === "–") return false;
  return /^[+\u2212−-]?(?:US)?\$?\d{1,3}(?:,\d{3})*(?:\.\d+)?%?$/.test(t)
    || /^[+\u2212−-]?\d+(?:\.\d+)?%?$/.test(t);
}

function renderMarkdown(el, md) {
  if (!md) {
    el.innerHTML = "<p class='ar-muted'>No markdown report</p>";
    return;
  }
  if (!window.marked || !window.DOMPurify) {
    el.textContent = md;
    return;
  }
  el.innerHTML = DOMPurify.sanitize(marked.parse(md), { USE_PROFILES: { html: true } });
  el.querySelectorAll("table").forEach((table) => {
    const wrap = document.createElement("div");
    wrap.className = "ar-md-table";
    table.parentNode.insertBefore(wrap, table);
    wrap.appendChild(table);
    table.querySelectorAll("th, td").forEach((cell) => {
      const text = (cell.textContent || "").replace(/\s+/g, " ").trim();
      if (looksNumeric(text)) cell.classList.add("ar-num");
      else if (cell.tagName === "TD" && text.length > 48) cell.classList.add("ar-md-prose");
    });
  });
}

function groupThousands(digits) {
  return digits.replace(/\B(?=(\d{3})+(?!\d))/g, ",");
}

function moneyAbs(n, abbreviate) {
  const abs = Math.abs(Number(n));
  if (abbreviate && abs >= 1000000) {
    const millions = abs / 1000000;
    return `$${millions.toFixed(2)}M`;
  }
  const [whole, frac] = abs.toFixed(2).split(".");
  return `$${groupThousands(whole)}.${frac}`;
}

function moneyLevel(n, abbreviate = false) {
  return globalThis.argusFormatters.moneyLevel(n, abbreviate);
}

function moneyChange(n, abbreviate = false) {
  if (n == null || Number.isNaN(Number(n))) return null;
  const v = Number(n);
  const body = moneyAbs(v, abbreviate);
  if (v > 0) return { text: `+${body}`, dir: "gain", arrow: "▲" };
  if (v < 0) return { text: `${MINUS}${body}`, dir: "loss", arrow: "▼" };
  return { text: body, dir: "flat", arrow: "■" };
}

function pctLevel(n, digits = 1) {
  if (n == null || Number.isNaN(Number(n))) return "—";
  return `${Number(n).toFixed(digits)}%`;
}

function pctChange(n, digits = 2) {
  if (n == null || Number.isNaN(Number(n))) return null;
  const v = Number(n);
  const abs = Math.abs(v).toFixed(digits);
  if (v > 0) return { text: `+${abs}%`, dir: "gain", arrow: "▲" };
  if (v < 0) return { text: `${MINUS}${abs}%`, dir: "loss", arrow: "▼" };
  return { text: `${(0).toFixed(digits)}%`, dir: "flat", arrow: "■" };
}

function deltaHtml(part) {
  if (!part) return `<span class="ar-subtle">—</span>`;
  return `<span class="ar-delta ar-delta--${part.dir}">${esc(part.text)} <span class="ar-delta__arrow">${part.arrow}</span></span>`;
}

function price(n) {
  if (n == null || Number.isNaN(Number(n))) return "—";
  const v = Number(n);
  const digits = v !== 0 && Math.abs(v) < 1 ? 4 : 2;
  const abs = Math.abs(v).toLocaleString(undefined, { minimumFractionDigits: digits, maximumFractionDigits: digits });
  const body = `$${abs}`;
  return v < 0 ? `${MINUS}${body}` : body;
}

function qty(n) {
  return globalThis.argusFormatters.quantity(n);
}

function ratingClass(r) {
  const x = (r || "").toLowerCase();
  if (x.includes("sell")) return "ar-rating ar-rating--sell";
  if (x.includes("underweight")) return "ar-rating ar-rating--underweight";
  if (x.includes("overweight")) return "ar-rating ar-rating--overweight";
  if (x.includes("buy")) return "ar-rating ar-rating--buy";
  return "ar-rating ar-rating--hold";
}

function ratingMarkup(r) {
  if (!r) return `<span class="ar-subtle">—</span>`;
  return `<span class="${ratingClass(r)}">${esc(r)}</span>`;
}

function actionClass(action) {
  const x = (action || "").toLowerCase();
  if (x.includes("sell") || x.includes("trim") || x.includes("reduce")) return "ar-loss";
  if (x.includes("buy") || x === "add") return "ar-gain";
  return "ar-flat";
}

function formatSessionDate(iso) {
  if (!iso) return null;
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(iso));
  if (!m) return String(iso);
  const d = new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]));
  const days = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
  const months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  return `${days[d.getDay()]} ${d.getDate()} ${months[d.getMonth()]}`;
}

function showToast(message, kind = "info") {
  const stack = $("#toasts");
  if (!stack) return;
  const el = document.createElement("div");
  el.className = `ar-toast ar-toast--${kind}`;
  el.setAttribute("role", kind === "danger" ? "alert" : "status");
  const icon = kind === "danger" ? "circle-x" : kind === "warn" ? "triangle-alert" : kind === "ok" ? "circle-check" : "info";
  el.innerHTML = `${iconSvg(icon, "ar-icon")}<div class="ar-toast__body"><div class="ar-toast__text"></div></div>
    <button type="button" class="ar-btn ar-btn--sm ar-btn--ghost" aria-label="Dismiss" data-tooltip="Dismiss">${iconSvg("x")}<span class="ar-btn__label">Dismiss</span></button>`;
  el.querySelector(".ar-toast__text").textContent = message;
  el.querySelector("button").addEventListener("click", () => el.remove());
  stack.appendChild(el);
  if (kind !== "danger") setTimeout(() => { el.remove(); }, 5000);
}

async function api(path, opts = {}) {
  const headers = { "Content-Type": "application/json", ...(opts.headers || {}) };
  if (state.token) headers["X-Argus-Confirm"] = state.token;
  const res = await fetch(path, { ...opts, headers });
  const text = await res.text();
  let data;
  try { data = text ? JSON.parse(text) : null; } catch { data = { detail: text }; }
  if (!res.ok) {
    const msg = data?.detail || res.statusText;
    const error = new Error(typeof msg === "string" ? msg : JSON.stringify(msg));
    error.status = res.status;
    throw error;
  }
  return data;
}

function profileDate(value) {
  if (!value) return "—";
  return String(value).slice(0, 10);
}

function isStockProfileTicker(value) {
  return /^[A-Z][A-Z0-9.-]{0,9}$/.test(String(value || "").trim().toUpperCase());
}

function normalizeStockProfileTicker(value) {
  return String(value || "").trim().toUpperCase().replace(/\./g, "-");
}

function profileNumber(value) {
  const number = Number(value);
  const formatted = value == null || value === "" ? "—"
    : Number.isFinite(number) ? number.toLocaleString(undefined, { maximumFractionDigits: 4 }) : String(value);
  return esc(formatted);
}

function profileSourceLink(source, label = "Source") {
  const url = typeof source === "string" ? source : source?.url;
  if (!url || !/^https:\/\//i.test(url)) return esc(label);
  return `<a href="${esc(url)}" target="_blank" rel="noopener noreferrer">${esc(label)}</a>`;
}

function profileSourceName(source) {
  const value = typeof source === "string" ? source : source?.provider || source?.name || "";
  const normalized = String(value).toLowerCase();
  if (normalized.includes("yfinance") || normalized.includes("yahoo")) return "Yahoo Finance";
  if (normalized.includes("sec") || normalized.includes("edgar")) return "EDGAR filings";
  return "Public data source";
}

function profileInputEvidence(input, fallbackName = "Filing") {
  const name = input?.name || fallbackName;
  const span = input?.fiscal_year ? `FY${esc(input.fiscal_year)}`
    : [input?.period_start, input?.period_end].filter(Boolean).map(profileDate).join(" to ");
  const sourceName = input?.source ? profileSourceName(input.source) : input?.source_url ? "EDGAR filings" : "";
  const source = input?.source_url ? ` · ${profileSourceLink(input.source_url, sourceName)}`
    : input?.source ? ` · ${esc(sourceName)}` : "";
  return `<span class="ar-stock-profile__input-evidence"><strong>${esc(name)}</strong>
    ${span ? esc(span) : "Period unavailable"}${input?.filed ? ` · filed ${esc(profileDate(input.filed))}` : ""}${input?.accession ? ` · ${esc(input.accession)}` : ""}${source}</span>`;
}

function profilePeriodEvidence(period) {
  if (Array.isArray(period?.inputs) && period.inputs.length) {
    return period.inputs.map((input) => profileInputEvidence(input)).join("<br>");
  }
  return profileInputEvidence(period);
}

function profileFactEvidence(fact) {
  if (Array.isArray(fact?.inputs) && fact.inputs.length) {
    return fact.inputs.map((input) => profileInputEvidence(input)).join("");
  }
  return profileInputEvidence(fact, fact?.metric || "Annual value");
}

function profileMetric(name, value, fallbackDate) {
  if (value == null) return { name, value: "—", date: "—" };
  const metric = typeof value === "object" ? value : { value };
  const unit = metric.currency || metric.unit || "";
  const date = metric.as_of ? `As of ${profileDate(metric.as_of)}`
    : metric.period_end ? `Period end ${profileDate(metric.period_end)}`
      : `Retrieved ${profileDate(fallbackDate)}`;
  return {
    name,
    value: `${profileNumber(metric.value)}${unit ? ` ${esc(unit)}` : ""}`,
    date,
    source: metric.source_url ? profileSourceLink(metric.source_url, profileSourceName(metric.source))
      : metric.source ? esc(profileSourceName(metric.source)) : "",
  };
}

function profileScoreMarkup(score, label, summaryTab = "") {
  if (score && Object.hasOwn(score, "verdict")) {
    const passed = Number(score.passed || 0);
    const evaluable = Number(score.evaluable || 0);
    const applicable = Number(score.applicable || 0);
    const ratio = score.ratio == null ? null : Number(score.ratio);
    const coverage = score.coverage == null ? null : Number(score.coverage);
    const threshold = Number(score.threshold);
    const percent = (value) => Number.isFinite(value) ? `${(100 * value).toFixed(1)}%` : "—";
    const verdict = ["Good", "Below target", "Insufficient data"].includes(score.verdict)
      ? score.verdict : "Insufficient data";
    return `<section class="ar-card ar-stock-profile__score-card">
      <div class="ar-card__header"><h2 class="ar-card__title">${esc(label)}</h2></div>
      <div class="ar-card__body">
        <p class="ar-stock-profile__score" data-verdict="${esc(verdict)}">${esc(verdict)}</p>
        <p>${passed}/${evaluable} checks passed · ${percent(ratio)} of evaluable checks · ${percent(threshold)} pass target</p>
        <p class="ar-stock-profile__coverage">Coverage ${evaluable}/${applicable}${coverage == null ? "" : ` (${percent(coverage)})`} · 80% minimum</p>
        <p>${esc(score.label || "Automated screen, not a buy signal")}</p>
        ${summaryTab ? `<button class="ar-stock-profile__jump" type="button" data-profile-jump="${esc(summaryTab)}">View checks</button>` : ""}
      </div>
    </section>`;
  }
  const supported = Number(score?.supported || 0);
  const refuted = Number(score?.refuted || 0);
  const unresolved = Number(score?.unresolved || 0);
  const denominator = Number(score?.denominator || 0);
  const assessed = supported + refuted;
  const value = assessed === 0 || !Number.isFinite(Number(score?.score)) ? "Insufficient evidence" : `${Number(score.score).toFixed(1)}/10`;
  const coverage = `${assessed}/${denominator} assessed`;
  const target = score?.target == null || score.target === "" ? NaN : Number(score.target);
  const result = Number.isFinite(target)
    ? supported >= target ? "Target met" : supported + unresolved >= target ? "Target unconfirmed" : "Target not met"
    : unresolved > 0 ? "Target unconfirmed" : score?.target_met === true ? "Target met" : score?.target_met === false ? "Target not met" : "Target not assessed";
  return `<section class="ar-card ar-stock-profile__score-card">
    <div class="ar-card__header"><h2 class="ar-card__title">${esc(label)}</h2></div>
    <div class="ar-card__body">
      <p class="ar-stock-profile__score">${value}${assessed < denominator && assessed > 0 ? " confirmed so far" : ""}</p>
      <p>${supported}/${denominator} supported · ${refuted} refuted · ${unresolved} unresolved</p>
      <p class="ar-stock-profile__coverage">${coverage}${Number.isFinite(target) ? ` · target ${target}/${denominator}` : ""} · ${esc(result)}</p>
      ${summaryTab ? `<button class="ar-stock-profile__jump" type="button" data-profile-jump="${esc(summaryTab)}">View checks</button>` : ""}
    </div>
  </section>`;
}

function profileCriteriaMarkup(score) {
  const criteria = Array.isArray(score?.criteria) ? score.criteria : [];
  if (!criteria.length) return `<p class="ar-stock-profile__empty">No scored checks are available for this instrument.</p>`;
  const notScored = criteria.filter((item) => item.status === "not_counted");
  const groups = [
    ["judgement", "Not scored · your judgement"],
    ["peer", "Not scored · peer comparison"],
  ].map(([category, title]) => {
    const items = notScored.filter((item) => item.reason_category === category);
    return items.length ? `<p class="ar-stock-profile__not-scored"><strong>${esc(title)}:</strong> ${items.map((item) => `${esc(item.id)} ${esc(item.name || "")}`).join(", ")}</p>` : "";
  }).join("");
  return `${groups}<div class="ar-table-wrap ar-stock-profile__narrow-table-wrap"><table class="ar-table ar-stock-profile__table ar-stock-profile__criteria-table">
    <thead><tr><th>Criterion</th><th>Rule</th><th>Status</th><th class="ar-num">Actual</th><th>Evidence dates</th><th>Source</th></tr></thead>
    <tbody>${criteria.map((item) => {
      const periodsArray = Array.isArray(item.periods) ? item.periods : [];
      const status = ["supported", "refuted", "unresolved", "pass", "fail", "not_counted"].includes(item.status) ? item.status : "unresolved";
      const statusLabel = status === "not_counted" ? "Not scored" : status[0].toUpperCase() + status.slice(1);
      const value = item.value == null ? "—" : `${profileNumber(item.value)}${item.unit ? ` ${esc(item.unit)}` : ""}`;
      const periods = periodsArray.map((period) => {
        if (!period || typeof period !== "object") return esc(profileDate(period));
        return profilePeriodEvidence(period);
      }).join("<br>");
      const details = item.reason ? `<small>${esc(item.reason)}</small>` : "";
      const sourceName = profileSourceName(item.source);
      const evidenceSource = item.source_url || periodsArray.find((period) => period?.source_url)?.source_url || item.source;
      const evidence = evidenceSource ? profileSourceLink(evidenceSource, sourceName) : "—";
      const dates = [item.as_of && `As of ${esc(profileDate(item.as_of))}`, periods].filter(Boolean).join("<br>");
      return `<tr><th scope="row">${esc(item.name || item.id || "Check")}<small>${esc(item.id || "")}</small>${details}</th>
        <td>${esc(item.rule || item.reason || "Rule unavailable")}${item.reason_category ? `<small>${esc(item.reason_category.replaceAll("_", " "))}</small>` : ""}</td>
        <td><span class="ar-stock-profile__status-label" data-status="${status}">${esc(statusLabel)}</span></td>
        <td class="ar-stock-profile__value">${value}</td><td>${dates || "—"}</td><td>${evidence}</td></tr>`;
    }).join("")}</tbody>
  </table></div>`;
}

function renderStockProfile() {
  const profile = state.stockProfile;
  const content = $("#stockProfileContent");
  const refresh = $("#stockProfileRefresh");
  $("#stockProfileOpen").setAttribute("aria-disabled", String(state.stockProfileLoading));
  $("#stockProfileTicker").disabled = state.stockProfileLoading;
  const draftMatchesProfile = normalizeStockProfileTicker($("#stockProfileTicker").value) === state.stockProfileTicker;
  refresh.disabled = !state.stockProfileTicker || !draftMatchesProfile;
  refresh.setAttribute("aria-disabled", String(!state.stockProfileTicker || !draftMatchesProfile || state.stockProfileLoading));
  updateStockProfileWatchlistSelection();
  content.classList.toggle("hidden", !profile);
  if (!profile) return;

  const company = profile.company || {};
  const quote = profile.quote || {};
  const dailyClose = quote.price_basis === "daily_close";
  const refreshed = profileDate(profile.refreshed_at);
  const quoteDate = quote.as_of ? `${dailyClose ? "Close date" : "Quote date"} ${profileDate(quote.as_of)}`
    : `Quote retrieved ${quote.retrieved_at || profile.refreshed_at || "timestamp unavailable"}`;
  $("#stockProfileIdentity").innerHTML = `<div><h2>${esc(company.name || profile.ticker)} <span class="ar-ticker">${esc(profile.ticker)}</span></h2>
    <p>${esc(company.exchange || "Exchange unavailable")} · ${esc(company.currency || quote.currency || "Currency unavailable")}${company.quote_type ? ` · ${esc(company.quote_type)}` : ""}</p></div>
    <p class="ar-subtle">${esc(quoteDate)} · Last successful refresh ${esc(refreshed)}</p>`;

  const metrics = profile.metrics || {};
  const annualFacts = profile.annual_facts || {};
  const latestAnnualFact = (name) => {
    const facts = Array.isArray(annualFacts[name]) ? annualFacts[name] : [];
    return [...facts].sort((left, right) => String(right.period_end || "").localeCompare(String(left.period_end || "")))[0] || null;
  };
  const latestGrossMargin = () => {
    const grossProfits = Array.isArray(annualFacts.gross_profit)
      ? [...annualFacts.gross_profit].sort((left, right) => String(right.period_end || "").localeCompare(String(left.period_end || ""))) : [];
    const revenues = Array.isArray(annualFacts.revenue) ? annualFacts.revenue : [];
    const gross = grossProfits.find((fact) => revenues.some((revenue) => fact.period_start
      && fact.period_end && fact.period_start === revenue.period_start
      && fact.period_end === revenue.period_end && fact.unit === revenue.unit && Number(revenue.value) !== 0));
    if (!gross) return null;
    const revenue = revenues.find((fact) => fact.period_start === gross.period_start
      && fact.period_end === gross.period_end && fact.unit === gross.unit);
    return { value: 100 * Number(gross.value) / Number(revenue.value), unit: "%",
      period_end: gross.period_end, source_url: gross.source_url };
  };
  const overviewMetrics = [
    profileMetric(dailyClose ? "Last close" : "Price", quote.price == null ? null : { value: quote.price, currency: quote.currency, as_of: quote.as_of }, profile.refreshed_at),
    ...((profile.schema_version === 2
      && (typeof metrics.market_cap === "number" && Number.isFinite(metrics.market_cap)
        || metrics.market_cap?.value != null))
      || metrics.market_cap?.issuer_verified === true
      ? [profileMetric("Market capitalization", metrics.market_cap, profile.refreshed_at)] : []),
    profileMetric("Revenue", metrics.revenue ?? latestAnnualFact("revenue"), profile.refreshed_at),
    profileMetric("Net income", metrics.net_income ?? latestAnnualFact("net_income"), profile.refreshed_at),
    profileMetric("Gross margin", metrics.gross_margin ?? latestGrossMargin(), profile.refreshed_at),
    profileMetric("Free cash flow", metrics.free_cash_flow ?? latestAnnualFact("free_cash_flow"), profile.refreshed_at),
  ];
  const eligible = company.eligible !== false;
  const growth = profile.scores?.growth;
  const dividend = profile.scores?.dividend;
  const statusNotice = profile.schema_version === 1
    ? `<p class="ar-warning">This saved profile uses the earlier format. Refresh it to see the automated screen.</p>${!company.eligible && company.scope_message ? `<p class="ar-warning">${esc(company.scope_message)}</p>` : ""}`
    : profile.status !== "scored" ? `<p class="ar-warning">${esc(profile.status_reason || company.scope_message || "This instrument cannot be scored with available data.")}</p>` : "";
  const classNotice = company.multi_class ? `<p class="ar-subtle">This issuer has multiple share classes.</p>` : "";
  $("#stockProfilePanel-overview").innerHTML = `${statusNotice}${classNotice}
    <div class="ar-grid ar-grid--stock-profile"><section class="ar-card ar-card--flush"><div class="ar-card__header"><h2 class="ar-card__title">Key metrics</h2></div>
      <div class="ar-table-wrap ar-stock-profile__narrow-table-wrap"><table class="ar-table ar-stock-profile__metrics-table"><thead><tr><th>Metric</th><th class="ar-num">Value</th><th>Date</th></tr></thead><tbody>
      ${overviewMetrics.map((metric) => `<tr><th scope="row">${esc(metric.name)}</th><td class="ar-stock-profile__value">${metric.value}</td><td>${esc(metric.date || "—")}${metric.source ? ` · ${metric.source}` : ""}</td></tr>`).join("")}
      </tbody></table></div></section><div class="ar-stock-profile__summary">
      ${eligible ? profileScoreMarkup(growth, "Growth", "growth") : ""}${eligible ? profileScoreMarkup(dividend, "Dividend", "dividend") : ""}
    </div></div>`;
  renderProfileFinancials(profile);
  const scopeNotice = `<p class="ar-warning">${esc(profile.status_reason || company.scope_message || "This instrument is outside the company scoring scope.")}</p>`;
  $("#stockProfilePanel-growth").innerHTML = eligible ? `${profileScoreMarkup(growth, "Growth score")}<section class="ar-card ar-card--flush"><div class="ar-card__header"><h2 class="ar-card__title">Growth checks</h2></div>${profileCriteriaMarkup(growth)}</section>` : scopeNotice;
  $("#stockProfilePanel-dividend").innerHTML = eligible ? `${profileScoreMarkup(dividend, "Dividend score")}<section class="ar-card ar-card--flush"><div class="ar-card__header"><h2 class="ar-card__title">Dividend checks</h2></div>${profileCriteriaMarkup(dividend)}</section>` : scopeNotice;
  const sources = Array.isArray(profile.sources) ? profile.sources : [];
  $("#stockProfilePanel-sources").innerHTML = sources.length ? `<section class="ar-card"><div class="ar-card__header"><h2 class="ar-card__title">Data sources</h2></div><div class="ar-card__body"><ul class="ar-stock-profile__source-list">${sources.map((source) => {
    const name = source.name || "Public source";
    const provider = source.provider ? ` · OpenBB (${esc(source.provider)})` : "";
    const periods = Array.isArray(source.periods) ? source.periods.map((period) => {
      if (!period || typeof period !== "object") return profileDate(period);
      return [period.period_start, period.period_end].filter(Boolean).map(profileDate).join(" to ");
    }).map(esc).join(", ") : "";
    const dates = source.period_start || source.period_end
      ? `${profileDate(source.period_start)} to ${profileDate(source.period_end)}` : periods;
    const dateLabel = source.as_of ? `As of ${profileDate(source.as_of)}` : `Retrieved ${refreshed}`;
    return `<li>${profileSourceLink(source, name)}${provider}<p>${esc(dateLabel)}${dates ? ` · periods ${dates}` : ""}</p>${source.note ? `<p>${esc(source.note)}</p>` : ""}</li>`;
  }).join("")}</ul></div></section>` : `<p class="ar-stock-profile__empty">No source links were returned.</p>`;
  setStockProfileTab(state.stockProfileTab);
}

function updateStockProfileWatchlistSelection() {
  for (const button of $$("#stockProfileWatchlist [data-profile-watch-ticker]")) {
    button.setAttribute("aria-pressed", String(normalizeStockProfileTicker(button.dataset.profileWatchTicker) === state.stockProfileTicker));
  }
}

function renderStockProfileWatchlist() {
  const status = $("#stockProfileWatchlistStatus");
  const list = $("#stockProfileWatchlist");
  if (state.stockProfileWatchlistLoading) status.textContent = "Loading watchlist…";
  else if (!state.stockProfileWatchlistLoaded) status.textContent = state.stockProfileWatchlistError || "Watchlist could not be loaded.";
  else if (!state.stockProfileWatchlist.length) status.textContent = "No holdings or candidates to monitor.";
  else status.textContent = `${state.stockProfileWatchlist.length} watchlist ${state.stockProfileWatchlist.length === 1 ? "item" : "items"}. Select a supported ticker to open its saved profile.`;

  list.innerHTML = state.stockProfileWatchlist.map((item) => {
    const ticker = String(item?.ticker || "").trim().toUpperCase();
    const type = String(item?.instrument_type || "Unknown");
    const detail = [type, item?.origin || "candidate"].join(" · ");
    if (!isStockProfileTicker(ticker)) {
      return `<div class="ar-list__item ar-stock-profile__watchlist-item" role="listitem"><div><strong>${esc(item?.ticker || "Unknown symbol")}</strong><div class="ar-list__meta">${esc(detail)} · Symbol is not accepted by Stock Profile</div></div></div>`;
    }
    return `<div role="listitem"><button class="ar-list__item ar-stock-profile__watchlist-item" type="button" aria-pressed="${normalizeStockProfileTicker(ticker) === state.stockProfileTicker}" data-profile-watch-ticker="${esc(ticker)}">
      <span><strong class="ar-ticker">${esc(ticker)}</strong><span class="ar-list__meta">${esc(detail)}${type.toUpperCase() === "ETF" ? " · Scoring scope may be limited" : ""}</span></span>
    </button></div>`;
  }).join("");
  updateStockProfileWatchlistSelection();
}

async function loadStockProfileWatchlist(generation) {
  if (state.stockProfileWatchlistGeneration === generation) return;
  state.stockProfileWatchlistGeneration = generation;
  state.stockProfileWatchlistLoading = true;
  state.stockProfileWatchlist = [];
  renderStockProfileWatchlist();
  try {
    const data = await api("/api/watchlist");
    if (generation !== pageNavigationGeneration || state.tab !== "stocks") return;
    state.stockProfileWatchlist = Array.isArray(data?.items) ? data.items : [];
    state.stockProfileWatchlistLoaded = true;
    state.stockProfileWatchlistError = "";
  } catch (error) {
    if (generation !== pageNavigationGeneration || state.tab !== "stocks") return;
    state.stockProfileWatchlist = [];
    state.stockProfileWatchlistLoaded = false;
    state.stockProfileWatchlistError = `Watchlist unavailable: ${error.message}. You can still enter a ticker.`;
  } finally {
    if (generation === pageNavigationGeneration && state.tab === "stocks") {
      state.stockProfileWatchlistLoading = false;
      renderStockProfileWatchlist();
    }
  }
}

$("#stockProfileWatchlist").addEventListener("click", async (event) => {
  const button = event.target.closest("[data-profile-watch-ticker]");
  if (!button || state.stockProfileLoading) return;
  const ticker = button.dataset.profileWatchTicker;
  for (const row of $$("#stockProfileWatchlist [data-profile-watch-ticker]")) {
    row.setAttribute("aria-pressed", String(row === button));
  }
  await openStockProfile(ticker);
});

function renderProfileFinancials(profile) {
  const facts = profile.annual_facts || {};
  const labels = {
    revenue: "Revenue", net_income: "Net income", gross_profit: "Gross profit", gross_margin: "Gross margin",
    operating_cash_flow: "Operating cash flow", capital_expenditure: "Capital expenditure",
    free_cash_flow: "Free cash flow", investing_cash_flow: "Investing cash flow",
  };
  const byPeriodEnd = new Map();
  for (const [key, label] of Object.entries(labels)) {
    if (key === "gross_margin") continue;
    const values = Array.isArray(facts[key]) ? facts[key] : [];
    for (const fact of values) {
      const periodEnd = String(fact.period_end || "");
      if (!periodEnd) continue;
      if (!byPeriodEnd.has(periodEnd)) byPeriodEnd.set(periodEnd, {});
      byPeriodEnd.get(periodEnd)[key] = fact;
    }
  }
  const periods = [...byPeriodEnd.keys()].sort((a, b) => b.localeCompare(a));
  const cell = (fact) => fact ? `<span class="ar-stock-profile__value">${profileNumber(fact.value)}${fact.unit ? ` ${esc(fact.unit)}` : ""}</span>
    <small>${profileFactEvidence(fact)}</small>` : "—";
  const markup = periods.length ? `<div class="ar-table-wrap"><table class="ar-table ar-stock-profile__table ar-stock-profile__financials-table">
    <thead><tr><th scope="col">Metric</th>${periods.map((periodEnd) => `<th scope="col" class="ar-num">${esc(profileDate(periodEnd))}</th>`).join("")}</tr></thead>
    <tbody>${Object.entries(labels).filter(([key]) => key !== "gross_profit").map(([key, label]) => `<tr><th scope="row">${label}</th>${periods.map((periodEnd) => {
      const items = byPeriodEnd.get(periodEnd) || {};
      if (key !== "gross_margin") return `<td>${cell(items[key])}</td>`;
      const gross = items.gross_profit;
      const revenue = items.revenue;
      const comparable = gross && revenue && gross.period_start && gross.period_end
        && gross.period_start === revenue.period_start && gross.period_end === revenue.period_end
        && gross.unit === revenue.unit && Number(revenue.value) !== 0;
      return `<td>${comparable ? `<span class="ar-stock-profile__value">${profileNumber(100 * Number(gross.value) / Number(revenue.value))}%</span><small>${profileInputEvidence({ ...gross, name: "Gross profit" })}${profileInputEvidence({ ...revenue, name: "Revenue" })}</small>` : "—"}</td>`;
    }).join("")}</tr>`).join("")}</tbody>
  </table></div>` : `<p class="ar-stock-profile__empty">No annual financial statements are available.</p>`;
  $("#stockProfilePanel-financials").innerHTML = `<section class="ar-card ar-card--flush"><div class="ar-card__header"><h2 class="ar-card__title">Annual financials</h2><p class="ar-subtle">Values retain source units and filing dates.</p></div>${markup}</section>`;
}

function setStockProfileTab(name, focus = false) {
  const valid = ["overview", "financials", "growth", "dividend", "sources"];
  if (!valid.includes(name)) return;
  state.stockProfileTab = name;
  for (const button of $$("#stockProfileTabs [role=tab]")) {
    const selected = button.dataset.profileTab === name;
    button.setAttribute("aria-selected", String(selected));
    button.tabIndex = selected ? 0 : -1;
    if (selected && focus) button.focus();
  }
  for (const panel of $$("[data-profile-panel]")) {
    const selected = panel.dataset.profilePanel === name;
    panel.classList.toggle("hidden", !selected);
    panel.hidden = !selected;
  }
}

$("#stockProfileTabs").addEventListener("click", (event) => {
  const tab = event.target.closest("[role=tab]");
  if (tab) setStockProfileTab(tab.dataset.profileTab);
});

$("#stockProfileContent").addEventListener("click", (event) => {
  const jump = event.target.closest("[data-profile-jump]");
  if (!jump) return;
  setStockProfileTab(jump.dataset.profileJump);
  $("#stockProfileTabs [aria-selected='true']")?.focus();
});

$("#stockProfileTabs").addEventListener("keydown", (event) => {
  const tabs = $$("#stockProfileTabs [role=tab]");
  const index = tabs.indexOf(event.target);
  if (index < 0 || !["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
  event.preventDefault();
  const next = event.key === "Home" ? 0 : event.key === "End" ? tabs.length - 1
    : (index + (event.key === "ArrowRight" ? 1 : tabs.length - 1)) % tabs.length;
  setStockProfileTab(tabs[next].dataset.profileTab, true);
});

async function openStockProfile(ticker) {
  if (state.stockProfileLoading) return;
  const normalized = normalizeStockProfileTicker(ticker);
  if (!isStockProfileTicker(normalized)) {
    state.stockProfileLoading = false;
    state.stockProfileTicker = "";
    state.stockProfile = null;
    renderStockProfile();
    $("#stockProfileStatus").textContent = "Enter a valid ticker symbol.";
    $("#stockProfileTicker").focus();
    return;
  }
  if (state.stockProfileTicker !== normalized) state.stockProfileTab = "overview";
  state.stockProfileTicker = normalized;
  state.stockProfileLoading = true;
  state.stockProfile = null;
  $("#stockProfileTicker").value = normalized;
  $("#stockProfileStatus").textContent = `Loading saved profile for ${normalized}…`;
  renderStockProfile();
  try {
    const profile = await api(`/api/stock-profile/${encodeURIComponent(normalized)}`);
    state.stockProfile = profile;
    $("#stockProfileStatus").textContent = profile.schema_version === 1
      ? `Showing saved data for ${normalized}. Refresh to see the automated screen.`
      : profile.status === "scored" ? `Showing automated screen for ${normalized}.`
        : `Showing ${profile.status === "out_of_scope" ? "out-of-scope result" : "insufficient-data result"} for ${normalized}. ${profile.status_reason || ""}`.trim();
  } catch (error) {
    if (error.status === 404) {
      $("#stockProfileStatus").textContent = `No saved profile for ${normalized}. Refresh data to create one.`;
    } else {
      $("#stockProfileStatus").textContent = `Could not open ${normalized}: ${error.message}`;
    }
  } finally {
    state.stockProfileLoading = false;
    renderStockProfile();
  }
}

$("#stockProfileTicker").addEventListener("input", () => {
  const matches = normalizeStockProfileTicker($("#stockProfileTicker").value) === state.stockProfileTicker;
  $("#stockProfileRefresh").disabled = !state.stockProfileTicker || !matches;
  $("#stockProfileRefresh").setAttribute("aria-disabled", String(!state.stockProfileTicker || !matches || state.stockProfileLoading));
});

$("#stockProfileForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  await openStockProfile($("#stockProfileTicker").value);
});

$("#stockProfileRefresh").addEventListener("click", async () => {
  if (!state.stockProfileTicker || state.stockProfileLoading
      || normalizeStockProfileTicker($("#stockProfileTicker").value) !== state.stockProfileTicker) return;
  state.stockProfileLoading = true;
  const selectedTicker = state.stockProfileTicker;
  $("#stockProfileStatus").textContent = `Refreshing ${selectedTicker} via OpenBB…`;
  renderStockProfile();
  const failureMessage = (message) => {
    const detail = message || "Unknown provider error";
    const saved = state.stockProfile
      ? ` Showing the last saved profile from ${profileDate(state.stockProfile.refreshed_at)}.` : "";
    return `Refresh failed: ${detail}${/[.!?]$/.test(detail) ? "" : "."}${saved}`;
  };
  try {
    const result = await api(`/api/stock-profile/${encodeURIComponent(selectedTicker)}/refresh`, { method: "POST" });
    state.stockProfile = result.profile;
    const refreshed = result.refresh || {};
    $("#stockProfileStatus").textContent = refreshed.ok === false
      ? failureMessage(refreshed.error)
      : state.stockProfile?.schema_version === 1 ? `Saved profile refreshed for ${state.stockProfileTicker}. Refresh again to calculate the automated screen.`
        : state.stockProfile?.status === "scored" ? `Automated screen refreshed for ${state.stockProfileTicker}.`
          : state.stockProfile?.status === "out_of_scope" ? `Scope result recorded for ${state.stockProfileTicker}. ${state.stockProfile?.status_reason || ""}`.trim()
            : `Data check completed for ${state.stockProfileTicker}. ${state.stockProfile?.status_reason || ""}`.trim();
  } catch (error) {
    $("#stockProfileStatus").textContent = failureMessage(error.message);
  } finally {
    state.stockProfileLoading = false;
    renderStockProfile();
  }
});

async function loadSettings() {
  const settings = await api("/api/settings");
  const draftChanged = state.settingsFormInitialized && state.settingsFormBaseline && (
    $("#settingsBudgetEnabled").checked !== !!state.settingsFormBaseline.weekly_budget_enabled
    || Number($("#settingsBudgetUsd").value) !== Number(state.settingsFormBaseline.weekly_budget_usd)
    || nullableNumber("#settingsMaxCandidates") !== (state.settingsFormBaseline.max_candidates ?? null)
    || nullableNumber("#settingsMaxSector") !== (state.settingsFormBaseline.max_stocks_per_sector ?? null)
  );
  state.settings = settings;
  state.settingsFormBaseline = settings;
  if (draftChanged) {
    $("#settingsStatus").textContent = "Policy settings changed elsewhere. Your edits are still here. Review them before saving.";
    return;
  }
  $("#settingsBudgetEnabled").checked = !!settings.weekly_budget_enabled;
  $("#settingsBudgetUsd").value = settings.weekly_budget_usd ?? 25;
  $("#settingsMaxCandidates").value = settings.max_candidates ?? "";
  $("#settingsMaxSector").value = settings.max_stocks_per_sector ?? "";
  state.settingsFormInitialized = true;
  const limits = [
    settings.max_candidates == null ? "unlimited saved candidates" : `${settings.max_candidates} saved candidates`,
    settings.max_stocks_per_sector == null ? "unlimited stocks per sector" : `${settings.max_stocks_per_sector} stocks per sector`,
  ].join("; ");
  const cooldown = settings.cooldown_days == null ? "14-day" : `${settings.cooldown_days}-day`;
  $("#settingsStatus").textContent = `Weekly spending check ${settings.weekly_budget_enabled ? `enabled at $${Number(settings.weekly_budget_usd).toFixed(2)}` : "disabled"}; ${limits}; ${cooldown} cooldown. Weekly add and drop caps are unlimited.`;
}

function nullableNumber(id) {
  const value = $(id).value.trim();
  return value === "" ? null : Number(value);
}

function requestSettingsSave() {
  const amount = Number($("#settingsBudgetUsd").value);
  if (!Number.isFinite(amount) || amount < 0) {
    showToast("Enter a valid weekly amount.", "warning");
    return;
  }
  state.pendingRun = null;
  state.pendingTheme = null;
  state.pendingRemove = null;
  state.pendingAgentSave = false;
  state.pendingSettingsSave = true;
  const weekly = $("#settingsBudgetEnabled").checked ? "enabled" : "disabled";
  $("#confirmText").textContent = `Save these policy settings? The weekly spending check will be ${weekly}; the $${amount.toFixed(2)} allowance is kept for later if disabled. New watchlist additions use the limits shown. Existing candidates will stay saved. No model is called.`;
  openConfirm();
}

async function persistSettings() {
  const body = {
    weekly_budget_enabled: $("#settingsBudgetEnabled").checked,
    weekly_budget_usd: Number($("#settingsBudgetUsd").value),
    max_candidates: nullableNumber("#settingsMaxCandidates"),
    max_stocks_per_sector: nullableNumber("#settingsMaxSector"),
  };
  const saved = await api("/api/settings", { method: "PUT", body: JSON.stringify(body) });
  state.settings = saved && typeof saved === "object" ? saved : body;
  state.settingsFormBaseline = state.settings;
  state.settingsFormInitialized = false;
  await loadSettings();
  showToast("Policy settings saved.", "ok");
}

$("#settingsSave").addEventListener("click", requestSettingsSave);

function settingsPath(section = "agents") {
  return section === "models" ? "/settings/models" : section === "watchlist" ? "/settings/watchlist" : "/settings";
}

function sectionForPath(path) {
  return path === "/settings/models" ? "models" : path === "/settings/watchlist" ? "watchlist" : "agents";
}

function pageForPath(path) {
  return path.startsWith("/settings") ? "settings"
    : Object.keys(PAGE_PATHS).find((key) => PAGE_PATHS[key] === path) || "portfolio";
}

function setSettingsSection(section) {
  state.settingsSection = ["agents", "models", "watchlist"].includes(section) ? section : "agents";
  $$("[data-settings-section]").forEach((link) => {
    if (link.dataset.settingsSection === state.settingsSection) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  });
  $("#settings-agents").classList.toggle("hidden", state.settingsSection !== "agents");
  $("#settings-models").classList.toggle("hidden", state.settingsSection !== "models");
  $("#settings-watchlist").classList.toggle("hidden", state.settingsSection !== "watchlist");
}

function modelId(row) { return String(row && (row.id || row.canonical_slug) || ""); }

function savedModelRows(catalog = state.modelCatalog) {
  if (Array.isArray(catalog.saved_rows)) return catalog.saved_rows;
  if (!Array.isArray(catalog.saved_models)) return [];
  const ids = catalog.saved_models.map((row) => typeof row === "string" ? row : modelId(row));
  const known = new Map((state.agentDoc?.models || []).map((row) => [row.id, row]));
  return ids.map((id) => known.get(id) || { id, label: id, availability: "unavailable" });
}

function savedModelIds(catalog = state.modelCatalog) {
  return Array.isArray(catalog.saved_models) ? catalog.saved_models.map((row) => typeof row === "string" ? row : modelId(row)) : [];
}

function modelPrice(row, direction) {
  const direct = row && row["usd_per_mtok_" + direction];
  if (direct !== undefined) return direct != null && Number.isFinite(Number(direct)) && Number(direct) >= 0 ? Number(direct) : null;
  const key = direction === "in" ? "prompt" : "completion";
  const raw = row && row.pricing && row.pricing[key];
  if (raw == null || raw === "") return null;
  const amount = Number(raw);
  return Number.isFinite(amount) && amount >= 0 ? amount * 1000000 : null;
}

function modelRate(row, direction) {
  const value = modelPrice(row, direction);
  if (value == null) return "Unknown";
  const stale = row.availability === "unavailable" || row.available === false;
  if (value === 0) return stale ? "Last known free" : "Free";
  return (stale ? "Last known " : "") + moneyCost(value) + " / 1M tokens";
}

function modelDetails(row) {
  const context = row.context_length ?? row.context ?? (row.top_provider && row.top_provider.context_length);
  const output = row.max_output_tokens ?? row.max_output ?? (row.top_provider && row.top_provider.max_completion_tokens);
  const parameters = row.supported_parameters || (row.architecture && row.architecture.input_modalities) || [];
  const rawTiers = row.price_tiers || row.tiers || row.pricing_tiers || [];
  const tiers = Array.isArray(rawTiers) ? rawTiers : [];
  const capabilityText = Array.isArray(parameters) ? parameters.join(", ") : String(parameters || "Unknown");
  const priceSource = row.price_source || row.pricing_source || row.source || "OpenRouter catalog";
  const priceFetched = row.price_fetched_at || row.fetched_at || "Catalog update time";
  const tierText = tiers.length ? tiers.map((tier) => {
    const threshold = tier.min_prompt_tokens ?? tier.prompt_tokens ?? tier.context_length ?? tier.threshold_tokens;
    const input = tier.usd_per_mtok_in ?? tier.input_per_million;
    const outputRate = tier.usd_per_mtok_out ?? tier.output_per_million;
    return (threshold == null ? "Tier" : Number(threshold).toLocaleString("en-US") + "+ tokens") +
      (input == null && outputRate == null ? "" : " (" + (input == null ? "unknown" : "$" + input) + " in / " + (outputRate == null ? "unknown" : "$" + outputRate) + " out per 1M)");
  }).join(", ") : "Base rate";
  const conditionalPricing = row.has_conditional_pricing
    ? "<div><dt>Additional pricing</dt><dd>Additional time-based rates may apply. Estimates use base rates.</dd></div>"
    : "";
  return "<dl class=\"ar-model-details\"><div><dt>Price source</dt><dd>" + esc(priceSource) + "</dd></div><div><dt>Rate updated</dt><dd>" + esc(priceFetched) + "</dd></div>" +
    "<div><dt>Context</dt><dd>" + esc(context == null ? "Unknown" : Number(context).toLocaleString("en-US") + " tokens") + "</dd></div>" +
    "<div><dt>Maximum output</dt><dd>" + esc(output == null ? "Unknown" : Number(output).toLocaleString("en-US") + " tokens") + "</dd></div>" +
    "<div><dt>Capabilities</dt><dd>" + esc(capabilityText || "Unknown") + "</dd></div>" +
    "<div><dt>Pricing tiers</dt><dd>" + esc(tierText) + "</dd></div>" + conditionalPricing + "</dl>";
}

function modelCard(row, options = {}) {
  const id = modelId(row);
  const label = row.label || row.name || id;
  const saved = !!options.saved;
  const result = !!options.result;
  const assigned = row.assigned_seats || [];
  const unavailable = row.availability === "unavailable" || row.available === false;
  const incompatible = row.eligible === false || row.addable === false || (Array.isArray(row.compatible_seats) && row.compatible_seats.length === 0);
  const preview = row.is_preview || row.preview ? "<span class=\"ar-badge ar-badge--warn\">Preview</span>" : "";
  let action;
  if (result) {
    action = "<button type=\"button\" class=\"ar-btn ar-btn--sm " + (saved ? "" : "ar-btn--primary") + "\" data-model-action=\"add\" data-model-id=\"" + esc(id) + "\" " + (saved || unavailable || incompatible ? "disabled" : "") + ">" + (saved ? "Saved" : unavailable ? "Unavailable" : incompatible ? "Not supported" : "Add model") + "</button>";
  } else if (assigned.length) {
    action = "<button type=\"button\" class=\"ar-btn ar-btn--sm ar-btn--ghost\" disabled>In use</button>";
  } else {
    action = "<button type=\"button\" class=\"ar-btn ar-btn--sm ar-btn--ghost\" data-model-action=\"remove\" data-model-id=\"" + esc(id) + "\">Remove</button>";
  }
  const useNote = assigned.length ? "<p class=\"ar-subtle\">Assigned to " + esc(assigned.join(", ")) +
    "." + (result ? "" : " Reassign these agents to remove this model.") + "</p>" : "";
  const unavailableNote = !result && unavailable ? "<p class=\"ar-subtle\">Saved model is unavailable in the current catalog. Displayed rates are last known.</p>" : "";
  return "<article class=\"ar-model-row\"><div class=\"ar-model-main\"><div class=\"ar-model-title\"><h4>" + esc(label) + "</h4>" + preview + "</div>" +
    "<code>" + esc(id) + "</code><p class=\"ar-model-description\">" + esc(row.description || "No provider description.") + "</p>" + unavailableNote + useNote +
    "<details><summary>Model details</summary>" + modelDetails(row) + "</details></div><div class=\"ar-model-price\"><span><small>Input</small><strong>" + esc(modelRate(row, "in")) + "</strong></span>" +
    "<span><small>Output</small><strong>" + esc(modelRate(row, "out")) + "</strong></span></div><div class=\"ar-model-action\">" + action + "</div></article>";
}

function renderModelCatalog() {
  const catalog = state.modelCatalog || {};
  const updated = catalog.fetched_at ? "Last updated " + catalog.fetched_at + "." : "Catalog has not been updated yet.";
  $("#modelCatalogStatus").textContent = (catalog.source || "OpenRouter") + ". " + updated +
    (catalog.stale ? " Catalog may be out of date." : "") + (catalog.refreshing ? " Updating catalog…" : "") +
    (catalog.error ? " " + catalog.error : "");
  $("#modelRefresh").disabled = state.modelRefreshInFlight;
  $("#modelRefresh").textContent = state.modelRefreshInFlight ? "Refreshing…" : "Refresh catalog";
  const saved = savedModelRows(catalog);
  $("#savedModelCount").textContent = saved.length + " saved";
  $("#savedModels").innerHTML = saved.length ? saved.map((row) => modelCard(row)).join("") :
    "<div class=\"ar-model-empty\"><p>No models saved yet.</p><p>Search OpenRouter below and add models for your agents.</p></div>";
  const results = Array.isArray(catalog.results) ? catalog.results : [];
  $("#modelResults").innerHTML = state.modelQuery.trim()
    ? results.length ? results.map((row) => modelCard(row, { saved: row.saved === true || savedModelIds(catalog).includes(modelId(row)), result: true })).join("")
      : "<div class=\"ar-model-empty\"><p>No models found.</p><p>Try another name, publisher, or model ID.</p></div>"
    : "<p class=\"ar-subtle\">Search the catalog to compare models and rates.</p>";
}

function mergeCatalogModels(catalog) {
  if (!state.agentDoc) return;
  const savedIds = savedModelIds(catalog);
  const saved = new Set(savedIds);
  const previous = new Map((state.agentDoc.models || []).map((row) => [row.id, row]));
  const merged = new Map(savedModelRows(catalog).map((row) => [modelId(row), { ...row, saved: true }]));
  (state.agentDoc.seats || []).forEach((seat) => {
    const draft = state.agentDraft[seat.id] || {};
    [seat.model, draft.model].filter(Boolean).forEach((id) => {
      if (merged.has(id)) return;
      const row = previous.get(id);
      merged.set(id, row ? { ...row, saved: saved.has(id) } : {
        id, label: id, availability: "unavailable", saved: saved.has(id),
        usd_per_mtok_in: null, usd_per_mtok_out: null,
      });
    });
  });
  state.agentDoc.models = [...merged.values()];
  state.agentDoc.saved_models = savedIds;
  state.agentDoc.catalog = catalog;
  renderAgents();
}

function modelAssignmentIssue(seat, modelId) {
  if (!modelId || modelId === seat.model) return "";
  const row = (state.agentDoc?.models || []).find((model) => model.id === modelId);
  const saved = new Set(state.agentDoc?.saved_models || []);
  if (!saved.has(modelId)) return "Removed from the saved list. Choose another model or add this one again in Settings → Models.";
  if (!row || row.availability === "unavailable" || row.available === false) return "Unavailable in OpenRouter. Choose another saved model.";
  if (Array.isArray(row.compatible_seats) && !row.compatible_seats.includes(seat.id)) return "This model does not support this agent.";
  return "";
}

function invalidModelDrafts() {
  return (state.agentDoc?.seats || []).filter((seat) => {
    const draft = state.agentDraft[seat.id];
    return draft && seatDirty(seat) && modelAssignmentIssue(seat, draft.model);
  });
}

async function loadModelCatalog(query = state.modelQuery, refreshIfStale = false) {
  state.modelQuery = query;
  const requestId = ++state.modelCatalogRequestId;
  const epoch = state.modelCatalogEpoch;
  const params = new URLSearchParams({ q: query });
  let catalog;
  try {
    catalog = await api("/api/models?" + params.toString());
  } catch (error) {
    if (requestId !== state.modelCatalogRequestId || epoch !== state.modelCatalogEpoch || query !== state.modelQuery) return;
    throw error;
  }
  if (requestId !== state.modelCatalogRequestId || epoch !== state.modelCatalogEpoch || query !== state.modelQuery) return;
  state.modelCatalog = catalog;
  mergeCatalogModels(state.modelCatalog);
  renderModelCatalog();
  if (refreshIfStale && state.modelCatalog.stale && !state.modelRefreshPromise) refreshModelCatalog();
}

async function refreshModelCatalog() {
  if (state.modelRefreshPromise) return state.modelRefreshPromise;
  state.modelRefreshInFlight = true;
  state.modelCatalogEpoch += 1;
  state.modelCatalogRequestId += 1;
  state.modelCatalog = { ...(state.modelCatalog || {}), refreshing: true, error: "" };
  renderModelCatalog();
  state.modelRefreshPromise = (async () => {
    try {
      await api("/api/models/refresh", { method: "POST", body: "{}" });
      await loadModelCatalog(state.modelQuery);
    } catch (error) {
      state.modelCatalog = { ...(state.modelCatalog || {}), refreshing: false, error: error.message };
      renderModelCatalog();
    } finally {
      state.modelRefreshPromise = null;
      state.modelRefreshInFlight = false;
      if (state.modelCatalog?.refreshing) {
        state.modelCatalog = { ...state.modelCatalog, refreshing: false };
      }
      renderModelCatalog();
    }
  })();
  return state.modelRefreshPromise;
}

async function setModelSaved(id, saved) {
  state.modelCatalogEpoch += 1;
  state.modelCatalogRequestId += 1;
  try {
    await api("/api/models", { method: "PUT", body: JSON.stringify({ id, saved }) });
    await loadModelCatalog(state.modelQuery);
    showToast(saved ? "Model added to the saved list." : "Model removed from the saved list.", "ok");
  } catch (error) {
    showToast(error.message, "danger");
    await loadModelCatalog(state.modelQuery).catch(() => {});
  }
}

$$("[data-settings-section]").forEach((link) => link.addEventListener("click", (event) => {
  if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
  event.preventDefault();
  const section = link.dataset.settingsSection;
  const path = settingsPath(section);
  if (location.pathname !== path) window.history.pushState({ page: "settings", section }, "", path);
  setSettingsSection(section);
  if (section === "models") loadModelCatalog(state.modelQuery, true).catch((error) => {
    state.modelCatalog = { ...(state.modelCatalog || {}), error: error.message };
    renderModelCatalog();
  });
}));

$("#modelSearch").addEventListener("input", (event) => {
  state.modelQuery = event.target.value;
  state.modelCatalogRequestId += 1;
  clearTimeout(state.modelSearchTimer);
  state.modelSearchTimer = setTimeout(() => loadModelCatalog(state.modelQuery).catch((error) => {
    state.modelCatalog = { ...(state.modelCatalog || {}), error: error.message };
    renderModelCatalog();
  }), 220);
});

$("#modelRefresh").addEventListener("click", refreshModelCatalog);
$("#modelResults").addEventListener("click", (event) => {
  const button = event.target.closest("[data-model-action=add]");
  if (button) setModelSaved(button.dataset.modelId, true);
});
$("#savedModels").addEventListener("click", (event) => {
  const button = event.target.closest("[data-model-action=remove]");
  if (button) setModelSaved(button.dataset.modelId, false);
});

/* ---------- theme ---------- */
function syncChromeToggles() {
  const choice = document.documentElement.getAttribute("data-theme") || "system";
  $$("[data-theme-set]").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.themeSet === choice)));
  const density = document.documentElement.getAttribute("data-density") || "comfortable";
  $$("[data-density-set]").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.densitySet === density)));
}

function repaintChart() {
  if (state.tab === "portfolio" && state.portfolio) renderWeightsChart(state.portfolio);
}

$("#themeToggle").addEventListener("click", (e) => {
  const b = e.target.closest("[data-theme-set]");
  if (!b || !window.argusSetTheme) return;
  window.argusSetTheme(b.dataset.themeSet);
  syncChromeToggles();
  repaintChart();
});

$("#densityToggle").addEventListener("click", (e) => {
  const b = e.target.closest("[data-density-set]");
  if (!b || !window.argusSetDensity) return;
  window.argusSetDensity(b.dataset.densitySet);
  syncChromeToggles();
  if (state.chart) state.chart.resize();
});

matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => {
  if (!document.documentElement.hasAttribute("data-theme")) repaintChart();
});

/* ---------- tabs ---------- */
async function setTab(name, { history = true } = {}) {
  if (!PAGE_PATHS[name]) return;
  const path = name === "settings" ? settingsPath(state.settingsSection) : PAGE_PATHS[name];
  if (history && location.pathname !== path) {
    if (state.tab === name) window.history.replaceState({ page: name }, "", path);
    else window.history.pushState({ page: name }, "", path);
  }
  const generation = ++pageNavigationGeneration;
  if (state.tab === "runs" && name !== "runs") runDraftPreviewGeneration += 1;
  state.tab = name;
  $$("#nav .ar-tab").forEach((b) => {
    const on = b.dataset.tab === name;
    if (on) b.setAttribute("aria-current", "page");
    else b.removeAttribute("aria-current");
  });
  $$(".ar-page").forEach((t) => t.classList.toggle("hidden", t.id !== `tab-${name}`));
  try {
    await sessionReady;
    if (generation !== pageNavigationGeneration || state.tab !== name) return;
    if (name === "portfolio") await loadPortfolio();
    if (name === "stocks") await loadStockProfileWatchlist(generation);
    if (name === "watchlist") await loadWatchlist();
    if (name === "reports") await loadReports();
    if (name === "fund") await loadFund();
    if (name === "themes") await loadThemes();
    if (name === "runs") await loadRuns(generation);
    if (name === "settings") {
      setSettingsSection(state.settingsSection);
      await Promise.all([loadAgents(), loadSettings()]);
      if (state.settingsSection === "models") await loadModelCatalog(state.modelQuery, true);
      else if (unsavedIds().length) await loadModelCatalog(state.modelQuery);
    }
  } catch (e) {
    showToast(e.message, "danger");
  }
}

$("#nav").addEventListener("click", (e) => {
  const link = e.target.closest("a[data-tab]");
  if (!link || e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
  e.preventDefault();
  if (link.dataset.tab === "settings") state.settingsSection = "agents";
  setTab(link.dataset.tab);
});

window.addEventListener("popstate", () => {
  const page = pageForPath(location.pathname);
  if (page === "settings") state.settingsSection = sectionForPath(location.pathname);
  setTab(page, { history: false });
});

/* ---------- health ---------- */
async function loadHealth() {
  const pill = $("#healthPill");
  try {
    const h = await api("/api/health");
    pill.className = `ar-badge ${h.data_ok ? "ar-badge--ok" : "ar-badge--warn"}`;
    pill.innerHTML = `<span class="ar-badge__dot"></span> ${h.data_ok ? "Connected" : "Data missing"}`;
  } catch (e) {
    pill.className = "ar-badge ar-badge--danger";
    pill.innerHTML = `<span class="ar-badge__dot"></span> Offline`;
  }
}

/* ---------- portfolio ---------- */
function setHeaderAsOf(data) {
  const el = $("#headerAsOf");
  const when = formatSessionDate(data.prices_as_of);
  if (!when) {
    el.textContent = "Cost basis only · no prices yet";
    return;
  }
  const stale = data.book_newer_than_stats
    ? ` <span class="ar-badge ar-badge--warn" data-tooltip="As of ${esc(data.prices_as_of)}" tabindex="0">⚠ Stale</span>`
    : "";
  el.innerHTML = `Data as of ${esc(when)} · US session${stale}`;
}

async function loadPortfolio() {
  const data = await api("/api/portfolio");
  state.portfolio = data;
  state.bookTickers = (data.positions || []).map((p) => p.ticker);
  setHeaderAsOf(data);
  const cashKnown = data.cash_known !== false && data.cash != null;
  const accounts = data.accounts || [];
  const unknownCashAccounts = accounts.filter((a) => a.cash_known === false || a.cash == null);
  const accountSelect = $("#pfAccountFilter");
  const previousAccount = state.portfolioAccountId || accountSelect.value || "all";
  accountSelect.innerHTML = `<option value="all">All accounts</option>${accounts
    .filter((a) => a.account_id != null)
    .map((a) => `<option value="${esc(a.account_id)}">${esc(a.label || a.account_id)} · ${esc(a.broker || "Legacy")}</option>`).join("")}`;
  state.portfolioAccountId = accounts.some((a) => a.account_id === previousAccount) ? previousAccount : "all";
  accountSelect.value = state.portfolioAccountId;
  $("#pfSub").textContent = cashKnown && data.total_market_value != null
    ? `Equity ${moneyLevel(data.total_market_value)} · cash ${moneyLevel(data.cash)}`
    : unknownCashAccounts.length
      ? `Holdings ${moneyLevel(data.holdings_value)} · known cash subtotal ${moneyLevel(data.known_cash_subtotal)} · total equity unavailable because at least one account's USD cash is unknown`
      : `Holdings ${moneyLevel(data.holdings_value)} · cash ${moneyLevel(data.cash)} · total value unavailable because one or more holding prices are missing`;
  $("#pfAccountsNote").textContent = unknownCashAccounts.length
    ? `${unknownCashAccounts.length} account(s) have unknown USD cash; totals and cash percentages are partial/unavailable.`
    : `${accounts.length} account(s) included in the combined holdings.`;
  $("#pfAccounts tbody").innerHTML = globalThis.argusRenderPortfolioAccounts(accounts, {
    esc, moneyLevel,
  });

  const pnl = data.account?.unrealized_pnl ?? null;
  const change = moneyChange(pnl, true);
  const allPriced = (data.positions || []).length > 0 && (data.positions || []).every((p) => p.price != null);
  let pnlPct = null;
  if (cashKnown && allPriced && pnl != null && data.total_cost != null) {
    const basis = Number(data.total_cost) - Number(data.cash || 0);
    if (basis) {
      const raw = (pnl / basis) * 100;
      pnlPct = pctChange(raw, Math.abs(raw) > 0 && Math.abs(raw) < 1 ? 2 : 1);
    }
  }
  const pnlValue = change ? esc(change.text) : "—";
  const pnlClass = change && change.dir !== "flat" ? `ar-${change.dir}` : "";
  const pnlDelta = !change
    ? `<span class="ar-subtle">—</span>`
    : pnlPct
      ? `${deltaHtml(pnlPct)} <span class="ar-subtle">vs cost</span>`
      : deltaHtml({ text: "vs cost basis", dir: change.dir, arrow: change.arrow });

  $("#pfCards").innerHTML = `
    <article class="ar-stat ar-span-3"><span class="ar-stat__label">Total value</span><span class="ar-stat__value">${data.total_market_value == null ? "Unavailable" : esc(moneyLevel(data.total_market_value, true))}</span><span class="ar-stat__delta"><span class="ar-subtle">Invested + cash</span></span></article>
    <article class="ar-stat ar-span-3"><span class="ar-stat__label">Cash</span><span class="ar-stat__value">${cashKnown ? esc(moneyLevel(data.cash, true)) : "Unknown"}</span><span class="ar-stat__delta"><span class="ar-subtle">${esc(pctLevel(data.cash_pct, 1))} · approved target ${data.cash_target_pct != null ? esc(pctLevel(data.cash_target_pct, 1)) : "none"}</span></span></article>
    <article class="ar-stat ar-span-3"><span class="ar-stat__label">Unrealized P&amp;L</span><span class="ar-stat__value ${pnlClass}">${pnlValue}</span><span class="ar-stat__delta">${pnlDelta}</span></article>
    <article class="ar-stat ar-span-3"><span class="ar-stat__label">Positions</span><span class="ar-stat__value">${data.positions.length}</span><span class="ar-stat__delta"><span class="ar-subtle">Currency ${esc(data.currency || "USD")}</span></span></article>
  `;

  renderPortfolioHoldings(data);

  const sleeveNote = $("#pfSleeve");
  if (sleeveNote) {
    const core = (data.sleeves || {}).core_etf || {};
    const swing = (data.sleeves || {}).swing || {};
    const unknown = (data.sleeves || {}).unclassified || {};
    const corePnl = moneyChange(core.unrealized_pnl);
    const swingPnl = moneyChange(swing.unrealized_pnl);
    sleeveNote.innerHTML = state.portfolioAccountId === "all"
      ? `Instrument type grouping only; long-term / swing roles are proposed separately. ETFs ${esc(pctLevel(core.weight_pct, 1))} · ${corePnl ? deltaHtml(corePnl) : "—"} · Stocks and cash ${esc(pctLevel(swing.weight_pct, 1))} · ${swingPnl ? deltaHtml(swingPnl) : "—"} · Unclassified ${esc(pctLevel(unknown.weight_pct, 1))}`
      : "Single-account holding details; consolidated allocation figures are hidden while an account is selected.";
  }

  const riskNote = $("#pfRiskNote");
  if (riskNote) riskNote.textContent = `AI look-through warning cap: ${pctLevel(data.ai_sleeve_cap_pct, 0)}. This is a portfolio risk summary and is separate from sector and instrument classifications.`;
  renderWeightsChart(data);
}

function renderPortfolioHoldings(data) {
  const selected = state.portfolioAccountId || "all";
  const account = (data.accounts || []).find((item) => item.account_id === selected);
  $("#pfHoldingsNote").textContent = selected === "all"
    ? "Combined holdings across accounts. Select an account to inspect its quantity, average cost, sellable shares and P&L."
    : `${account?.label || "Selected account"}: quantities, acquisition costs and sellable shares are account-specific; weights are not consolidated.`;
  $("#pfTable tbody").innerHTML = globalThis.argusRenderPortfolioHoldings(data, selected, {
    esc, qty, price, moneyLevel, moneyChange, pctChange, deltaHtml, pctLevel,
  });
}

$("#pfAccountFilter").addEventListener("change", (event) => {
  state.portfolioAccountId = event.target.value || "all";
  if (state.portfolio) renderPortfolioHoldings(state.portfolio);
});

function renderWeightsChart(data) {
  const labels = [];
  const current = [];
  const target = [];
  const tickers = [...new Set([
    ...data.positions.map((p) => p.ticker),
    ...Object.keys(data.targets || {}).filter((k) => k !== "cash"),
  ])];
  tickers.forEach((t) => {
    const row = data.weights.find((w) => w.ticker === t) || {};
    labels.push(t);
    current.push(row.weight_pct ?? null);
    target.push(data.targets?.[t] ?? null);
  });
  labels.push("cash");
  current.push(data.cash_pct ?? null);
  target.push(data.cash_target_pct ?? null);

  const hasCurrent = current.some(Number.isFinite);
  const hasTargets = target.some(Number.isFinite);
  const chartNote = $("#weightsChartNote");
  chartNote.textContent = data.cash == null
    ? "Current weights require verified USD cash for every account."
    : data.holdings_value_complete === false
      ? "Current weights require prices for every holding. Refresh the snapshot to update prices."
      : "Current weights are unavailable without a nonzero total value.";
  chartNote.classList.toggle("hidden", hasCurrent);
  $("#weightsChartPlot").classList.toggle("hidden", !hasCurrent && !hasTargets);
  if (state.chart) {
    state.chart.destroy();
    state.chart = null;
  }
  if (!hasCurrent && !hasTargets) return;
  const axis = cssVar("--argus-chart-axis");
  const grid = cssVar("--argus-chart-grid");
  const text = cssVar("--argus-text");
  const font = cssVar("--argus-font-sans");
  state.chart = new Chart($("#weightsChart"), {
    type: "bar",
    data: {
      labels,
      datasets: [
        ...(hasCurrent ? [{ label: "Current %", data: current, backgroundColor: cssVar("--argus-chart-1"), borderWidth: 0 }] : []),
        ...(hasTargets ? [{ label: "Approved target %", data: target, backgroundColor: cssVar("--argus-chart-2"), borderWidth: 0 }] : []),
      ],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      font: { family: font },
      scales: {
        x: { ticks: { color: axis, font: { family: font } }, grid: { color: grid } },
        y: {
          ticks: { color: axis, font: { family: font } },
          grid: { color: grid },
          title: { display: true, text: "% of NAV", color: axis, font: { family: font } },
        },
      },
      plugins: { legend: { labels: { color: text, font: { family: font } } } },
    },
  });
}

/* ---------- read-only broker account import ---------- */
function currentBroker() { return $("#brokerType").value; }
function selectedLegacyReplacement() { return document.querySelector('input[name="legacyChoice"]:checked')?.value === "true"; }
function resetBrokerPreview(message = "Select an authorized account, then fetch a preview.") {
  state.tigerPreviewRequestId += 1;
  state.tigerPreview = null;
  $("#brokerPreviewBody").textContent = message;
  ["legacyChoiceWrap", "brokerReplaceWrap", "brokerStockOnlyWrap", "brokerEmptyWrap"].forEach((id) => $("#" + id).classList.add("hidden"));
  document.querySelectorAll('input[name="legacyChoice"]').forEach((el) => { el.checked = false; });
  ["brokerReplace", "brokerStockOnly", "brokerEmpty"].forEach((id) => { $("#" + id).checked = false; });
  $("#brokerApply").disabled = true;
}

function syncBrokerApply() {
  const preview = state.tigerPreview;
  const empty = Boolean(preview && (preview.positions || []).length === 0);
  const needsLegacyChoice = Boolean(preview?.replace_legacy_choice_required);
  $("#legacyChoiceWrap").classList.toggle("hidden", !preview?.can_apply || !needsLegacyChoice);
  $("#brokerReplaceWrap").classList.toggle("hidden", !preview?.can_apply || !preview?.replaces_existing_account);
  $("#brokerStockOnlyWrap").classList.toggle("hidden", !preview?.can_apply);
  $("#brokerEmptyWrap").classList.toggle("hidden", !preview?.can_apply || !empty);
  $("#brokerApply").disabled = !preview?.can_apply
    || (preview.replaces_existing_account && !$("#brokerReplace").checked)
    || (needsLegacyChoice && !document.querySelector('input[name="legacyChoice"]:checked'))
    || !$("#brokerStockOnly").checked
    || (empty && !$("#brokerEmpty").checked);
}

function renderBrokerPreview(preview) {
  const body = $("#brokerPreviewBody");
  $("#brokerAccount").dataset.legacyChoiceRequired = preview.replace_legacy_choice_required ? "true" : "false";
  const rows = (preview.positions || []).map((p) => `<tr>
    <td class="ar-ticker">${esc(p.ticker)}</td><td class="ar-num">${qty(p.quantity)}</td>
    <td class="ar-num">${price(p.average_price)}</td></tr>`).join("");
  const rejected = (preview.rejected || []).map((item) => `<li>${esc(item.market ? `${item.ticker || `Row ${item.row || "?"}`} [${item.market}]` : (item.ticker || `Row ${item.row || "?"}`))}: ${esc(item.reason)}</li>`).join("");
  const excluded = (preview.excluded || []).map((item) => `<li>${esc(item.market ? `${item.ticker || `Row ${item.row || "?"}`} [${item.market}]` : (item.ticker || `Row ${item.row || "?"}`))}: ${esc(item.reason)}</li>`).join("");
  const issues = (preview.issues || []).map((issue) => `<li>${esc(issue)}</li>`).join("");
  const warnings = (preview.warnings || []).map((warning) => `<li>${esc(warning)}</li>`).join("");
  const cash = preview.cash_known === false || preview.cash == null ? "Unknown USD cash" : moneyLevel(preview.cash);
  body.innerHTML = `<p><strong>${esc(preview.account_label || "Selected account")}</strong> · Snapshot ${esc(preview.fetched_at || "time unavailable")} · ${preview.position_count ?? (preview.positions || []).length} rows · ${preview.currency ? `currency ${esc(preview.currency)}` : "currency unavailable"} · cash ${esc(cash)}</p>
    ${rows ? `<div class="ar-table-wrap"><table class="ar-table"><thead><tr><th>Ticker</th><th>Quantity</th><th>Average cost</th></tr></thead><tbody>${rows}</tbody></table></div>` : "<p>No supported positions in snapshot.</p>"}
    ${warnings.length || excluded.length ? `<div class="ar-callout ar-callout--warn"><strong>Stock-only import scope</strong><ul>${warnings}${excluded}</ul></div>` : ""}
    ${issues.length || rejected.length ? `<div class="ar-callout ar-callout--warn"><strong>Cannot apply this snapshot</strong><ul>${issues}${rejected}</ul></div>` : "<p class=\"ar-subtle\">All stock rows are supported.</p>"}`;
  const replace = $("#brokerReplaceWrap");
  const replaceText = replace.querySelector("span");
  replaceText.textContent = preview.replaces_existing_legacy
    ? "I reviewed this snapshot and want to replace the legacy Argus book with this broker account."
    : `I reviewed this snapshot and want to update ${preview.account_label || "only this account"}.`;
  $("#legacyChoiceWrap").classList.toggle("hidden", !preview.can_apply || !preview.replace_legacy_choice_required);
  $("#brokerReplace").checked = false;
  $("#brokerStockOnly").checked = false;
  $("#brokerEmpty").checked = false;
  syncBrokerApply();
}

async function loadBrokerAccounts() {
  const broker = currentBroker();
  const select = $("#brokerAccount");
  select.innerHTML = '<option value="">Loading authorized accounts…</option>';
  try {
    const data = await api(`/api/${broker}/accounts`);
    select.innerHTML = '<option value="">Select an account…</option>' + (data.accounts || []).map((a) =>
      `<option value="${esc(a.account_key)}">${esc(a.label)} · ${esc(a.account_type)}${a.status ? ` · ${esc(a.status)}` : ""}</option>`).join("");
    if (!data.accounts?.length) select.innerHTML = '<option value="">No authorized accounts</option>';
    select.dataset.hasLegacy = data.has_legacy_account ? "true" : "false";
    select.dataset.legacyChoiceRequired = data.replace_legacy_choice_required ? "true" : "false";
    $("#legacyChoiceWrap").classList.toggle("hidden", !data.replace_legacy_choice_required);
  } catch (e) {
    select.innerHTML = '<option value="">Could not load accounts</option>';
    $("#brokerPreviewBody").textContent = e.message;
  }
}

$("#brokerImportOpen").addEventListener("click", async () => {
  resetBrokerPreview("Load an authorized broker account to preview positions.");
  $("#brokerImportModal").showModal();
  await loadBrokerAccounts();
});
$("#brokerCancel").addEventListener("click", () => {
  resetBrokerPreview();
  $("#brokerImportModal").close();
});
$("#brokerType").addEventListener("change", () => { resetBrokerPreview(); loadBrokerAccounts(); });
$("#brokerAccount").addEventListener("change", () => {
  resetBrokerPreview("Account changed. Fetch a new preview before applying.");
  $("#legacyChoiceWrap").classList.toggle("hidden", $("#brokerAccount").dataset.hasLegacy !== "true");
});
document.querySelectorAll('input[name="legacyChoice"]').forEach((el) => el.addEventListener("change", () => {
  if (state.tigerPreview) {
    const chosen = el.value;
    resetBrokerPreview("Legacy account choice changed. Fetch a new preview before applying.");
    $("#legacyChoiceWrap").classList.toggle("hidden", $("#brokerAccount").dataset.legacyChoiceRequired !== "true");
    el.checked = true;
    el.value = chosen;
  }
}));
["brokerReplace", "brokerStockOnly", "brokerEmpty"].forEach((id) => $("#" + id).addEventListener("change", syncBrokerApply));
$("#brokerFetch").addEventListener("click", async () => {
  const account_key = $("#brokerAccount").value;
  const broker = currentBroker();
  if (!account_key) { showToast("Select an authorized account first.", "warn"); return; }
  const requestId = ++state.tigerPreviewRequestId;
  state.tigerPreview = null;
  $("#brokerPreviewBody").textContent = "Fetching read-only positions and cash…";
  $("#brokerApply").disabled = true;
  try {
    const legacyChoice = document.querySelector('input[name="legacyChoice"]:checked');
    const replace_legacy = legacyChoice ? selectedLegacyReplacement() : null;
    const preview = await api(`/api/${broker}/preview`, { method: "POST", body: JSON.stringify({ account_key, replace_legacy }) });
    if (!globalThis.argusBrokerPreviewIsCurrent(requestId, state.tigerPreviewRequestId, account_key,
      $("#brokerAccount").value, preview.account_key, $("#brokerImportModal").open)) return;
    state.tigerPreview = preview;
    renderBrokerPreview(preview);
  } catch (e) {
    if (!globalThis.argusBrokerPreviewIsCurrent(requestId, state.tigerPreviewRequestId, account_key,
      $("#brokerAccount").value, account_key, $("#brokerImportModal").open)) return;
    $("#brokerPreviewBody").textContent = e.message;
    showToast(e.message, "danger");
  }
});
$("#brokerApply").addEventListener("click", async () => {
  const preview = state.tigerPreview;
  const broker = currentBroker();
  if (!preview || !$("#brokerStockOnly").checked) return;
  if (preview.replaces_existing_account && !$("#brokerReplace").checked) return;
  if ((preview.positions || []).length === 0 && !$("#brokerEmpty").checked) return;
  const button = $("#brokerApply");
  button.disabled = true;
  try {
    const result = await api(`/api/${broker}/apply`, { method: "POST", body: JSON.stringify({
      account_key: $("#brokerAccount").value, preview_id: preview.preview_id, confirm: true,
      confirm_empty: $("#brokerEmpty").checked, confirm_stock_only: true,
      replace_legacy: selectedLegacyReplacement(),
    }) });
    $("#brokerImportModal").close();
    resetBrokerPreview();
    showToast(result.backup ? `Account snapshot applied. Backup saved as ${result.backup}.` : "Broker account snapshot applied.", "ok");
    await loadPortfolio();
  } catch (e) {
    showToast(e.message, "danger");
    syncBrokerApply();
  }
});

/* ---------- watchlist ---------- */
async function loadWatchlist() {
  const [data, proposal] = await Promise.all([
    api("/api/watchlist"),
    api("/api/watchlist/proposal"),
  ]);
  state.watchlist = data.items || [];
  state.refreshTickers = state.refreshTickers.filter((ticker) => state.watchlist.some((item) => item.ticker === ticker && item.earnings_stale === true));
  state.watchlistProposal = proposal;
  const tb = $("#wlTable tbody");
  tb.innerHTML = state.watchlist.map((it) => {
    const eps = it.earnings_data || {};
    const lastEvent = eps.last || {};
    const nextEvent = eps.next || {};
    const calendarMeta = eps.error
      ? `Calendar error: ${esc(eps.error)}`
      : eps.fetched_at
        ? `Calendar checked ${esc(formatDateTime(eps.fetched_at))}${Number.isFinite(Number(eps.source_age_days)) ? ` · ${esc(eps.source_age_days)}d old` : ""}`
        : eps.as_of
          ? `Calendar as of ${esc(eps.as_of)} · age unknown`
          : "Calendar coverage unavailable";
    const last = it.earnings_last_datetime || (parseKnownDate(lastEvent.datetime) ? lastEvent.datetime : null);
    const lastDate = last || lastEvent.date || eps.last_date;
    const next = it.earnings_next_datetime || (parseKnownDate(nextEvent.datetime) ? nextEvent.datetime : null);
    const nextDateValue = next || nextEvent.date || eps.next_date;
    const earningsEps = earningsEpsValues(lastEvent, nextEvent, eps);
    const earningsData = [
      earningsEps.lastReported != null ? `Reported EPS ${esc(earningsEps.lastReported)}` : "",
      earningsEps.lastEstimated != null ? `Estimate ${esc(earningsEps.lastEstimated)}` : "",
      earningsEps.lastSurprise != null ? `Surprise ${esc(earningsEps.lastSurprise)}%` : "",
    ].filter(Boolean).join(" · ") || "EPS unavailable";
    const nextEstimate = earningsEps.nextEstimated;
    const nextDate = parseEarningsDate(nextDateValue);
    const now = new Date();
    const soon = nextDate && dayDistance(now, nextDate) >= 0 && dayDistance(now, nextDate) <= 5;
    const stale = it.earnings_stale === true;
    const status = stale ? "Earnings reported · rerun needed" : it.earnings_status === "updated" ? "Updated after earnings" : it.earnings_status === "missing" ? "No report" : it.earnings_status === "unknown" ? "Freshness unknown" : "—";
    return `<tr class="${soon ? "ar-earnings-soon" : ""} ${stale ? "ar-earnings-stale" : ""}">
      <td class="ar-ticker">${esc(it.ticker)}</td>
      <td>${esc(it.origin || "candidate")}</td>
      <td>${esc(it.sector || "")}</td>
      <td>${esc(it.instrument_type || "Unknown")}</td>
      <td>${esc(it.sleeve === "core_etf" ? "ETF" : it.sleeve === "swing" ? "Stock / cash" : "Unclassified")}</td>
      <td>${lastDate ? `${esc(formatEarningsDate(lastDate))}<br/><span class="ar-subtle">${earningsData}</span>` : `<span class="ar-subtle">No completed date</span>`}<br/><span class="ar-subtle">${calendarMeta}</span></td>
      <td>${nextDateValue ? `<span>${esc(formatEarningsDate(nextDateValue))}</span>${nextEstimate != null ? `<br/><span class="ar-subtle">Est. EPS ${esc(nextEstimate)}</span>` : ""}${soon ? `<br/><span class="ar-earnings-label">Within 5 days</span>` : ""}` : `<span class="ar-subtle">No upcoming date</span>`}</td>
      <td>${it.report_generated_at ? esc(formatDateTime(it.report_generated_at)) : it.report_generation_unknown ? "Time unknown" : "No report"}<br/><span class="${stale ? "ar-earnings-label" : "ar-subtle"}">${esc(status)}</span></td>
      <td>${stale && it.instrument_type !== "ETF" ? `<input type="checkbox" data-refresh-ticker="${esc(it.ticker)}" aria-label="Select ${esc(it.ticker)} to analyze after earnings" ${state.refreshTickers.includes(it.ticker) ? "checked" : ""}/>` : "—"}</td>
      <td class="ar-actions">${(it.origins || ["candidate"]).includes("candidate") ? `<button type="button" class="ar-btn ar-btn--sm ar-btn--danger" data-rm="${esc(it.ticker)}" aria-label="Remove ${esc(it.ticker)} candidate" data-tooltip="Remove saved candidate ${esc(it.ticker)}">${iconSvg("trash-2")}<span class="ar-btn__label">Remove</span></button>` : ""}</td>
    </tr>`;
  }).join("") || `<tr><td colspan="10" class="ar-subtle">No holdings or candidates to monitor</td></tr>`;
  syncRefreshButton();
  renderWatchlistProposal();
}

function parseKnownDate(value) {
  if (typeof value !== "string" || !/(Z|[+-]\d\d:\d\d)$/i.test(value)) return null;
  const parsed = new Date(value);
  return Number.isNaN(parsed.getTime()) ? null : parsed;
}

function parseEarningsDate(value) {
  const known = parseKnownDate(value);
  if (known) return known;
  if (typeof value !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(value)) return null;
  const [year, month, day] = value.split("-").map(Number);
  const parsed = new Date(year, month - 1, day);
  return parsed.getFullYear() === year && parsed.getMonth() === month - 1 && parsed.getDate() === day ? parsed : null;
}

function earningsEpsValues(lastEvent, nextEvent, earnings) {
  return {
    lastReported: lastEvent.reported_eps ?? earnings.reported_eps,
    lastEstimated: lastEvent.estimated_eps,
    lastSurprise: lastEvent.surprise_percent ?? earnings.surprise_percent,
    nextEstimated: nextEvent.estimated_eps,
  };
}

function formatDateTime(value) {
  const date = parseKnownDate(value);
  return date ? date.toLocaleString() : "Time unknown";
}

function formatEarningsDate(value) {
  const parsed = parseKnownDate(value);
  if (parsed) return parsed.toLocaleString();
  const date = parseEarningsDate(value);
  return date ? `${date.toLocaleDateString()} (time unknown)` : "Time unknown";
}

function dayDistance(from, to) {
  const start = new Date(from.getFullYear(), from.getMonth(), from.getDate());
  const end = new Date(to.getFullYear(), to.getMonth(), to.getDate());
  return Math.round((end - start) / 86400000);
}

function syncRefreshButton() {
  const button = $("#wlRefreshSelected");
  if (button) {
    button.disabled = !state.refreshTickers.length;
    button.textContent = state.refreshTickers.length
      ? `Analyze ${state.refreshTickers.length} selected + review`
      : "Analyze selected + review";
  }
}

$("#wlTable").addEventListener("change", (event) => {
  const input = event.target.closest("[data-refresh-ticker]");
  if (!input) return;
  const ticker = input.dataset.refreshTicker;
  state.refreshTickers = input.checked
    ? [...new Set([...state.refreshTickers, ticker])]
    : state.refreshTickers.filter((item) => item !== ticker);
  syncRefreshButton();
});

function selectedScoutSectors() {
  return $$("#scoutSectors input[data-scout-sector]:checked").map((el) => el.dataset.scoutSector);
}

function syncScoutSectors() {
  const selected = selectedScoutSectors();
  const atLimit = selected.length >= 8;
  $$("#scoutSectors input[data-scout-sector]").forEach((el) => {
    el.disabled = atLimit && !el.checked;
  });
  $("#scoutSectorCount").textContent = `${selected.length} of 8 selected`;
  const none = selected.length === 0;
  $("#btnScreen").disabled = none;
  $("#btnScout").disabled = none;
}

$("#scoutSectors").addEventListener("change", syncScoutSectors);
syncScoutSectors();

function renderWatchlistProposal() {
  const view = state.watchlistProposal || {};
  const proposal = view.proposal;
  const coverage = view.coverage || {};
  const changes = view.review_changes || [];
  const stale = proposal && !view.applicable;
  const coverageStatus = coverage.ranking_status === "partial"
    ? ` · partial ranking ${coverage.ranking_count ?? "?"}/${coverage.ranking_expected_count ?? "?"} (${(coverage.ranking_missing_tickers || []).length} omitted)`
    : coverage.ranking_status === "complete" ? ` · complete ranking (${coverage.ranking_count ?? "?"})` : "";
  const missingCount = (coverage.ranking_missing_tickers || []).length;
  const validationWarnings = (coverage.ranking_warnings || [])
    .filter((warning) => !String(warning).startsWith("missing from ranking:")
      && !String(warning).startsWith("partial ranking:"))
    .slice(0, 3);
  const coverageParts = [];
  if (coverage.ranking_status === "partial" && missingCount) {
    coverageParts.push(`${missingCount} expected names were omitted; they have no inferred rank or action. Review returned candidates only.`);
  } else if (coverage.ranking_status === "partial") {
    coverageParts.push("All expected names were returned, but validation conflicts make one or more rows non-actionable.");
  }
  if (validationWarnings.length) coverageParts.push(`Validation warnings: ${validationWarnings.join("; ")}`);
  const coverageReason = coverageParts.join(" ");
  $("#wlProposalStatus").textContent = proposal ? `${view.date || proposal.date || "Proposal"} · ${stale ? "stale" : "fresh"}${coverageStatus}` : "No proposal";
  $("#wlProposalReason").textContent = proposal
    ? [coverageReason, view.reason || "Choose changes from this proposal. Applying any selection uses this proposal once; run the scout again to make another change."].filter(Boolean).join(" ")
    : (view.reason || "No scout proposal is available.");
  const tbody = $("#wlProposalTable tbody");
  tbody.innerHTML = changes.map((change) => {
    const allowed = view.applicable && !change.blocked_reason;
    return `<tr>
      <td><input type="checkbox" data-proposal-action="${esc(change.action)}" data-proposal-ticker="${esc(change.ticker)}" aria-label="Apply ${esc(change.action)} ${esc(change.ticker)}" ${allowed ? "" : "disabled"} /></td>
      <td>${esc(change.action)}</td>
      <td class="ar-ticker">${esc(change.ticker)}</td>
      <td>${esc(change.sector || "Unknown")}</td>
      <td>${esc(change.type || "Unknown")}</td>
      <td>${esc(change.blocked_reason || change.reason || "")}</td>
    </tr>`;
  }).join("") || `<tr><td colspan="6" class="ar-subtle">${proposal ? "This proposal has no add or drop actions." : "Run the weekly scout to create a proposal."}</td></tr>`;
  $("#wlProposalApply").disabled = !view.applicable || !changes.some((row) => !row.blocked_reason);
}

$("#wlProposalApply").addEventListener("click", async () => {
  const view = state.watchlistProposal || {};
  if (!view.applicable || !view.proposal) return;
  const selected = $$("#wlProposalTable input[data-proposal-action]:checked");
  const add = selected.filter((el) => el.dataset.proposalAction === "add").map((el) => el.dataset.proposalTicker);
  const drop = selected.filter((el) => el.dataset.proposalAction === "drop").map((el) => el.dataset.proposalTicker);
  if (!add.length && !drop.length) return showToast("Select at least one proposal change", "warning");
  try {
    await api("/api/watchlist/proposal/apply", { method: "POST", body: JSON.stringify({
      date: view.date,
      base_watchlist_version: view.base_watchlist_version,
      proposal_sha256: view.proposal_sha256,
      add,
      drop,
      confirm: true,
    }) });
    showToast(`Applied ${add.length} add(s) and ${drop.length} removal(s)`, "success");
    await loadWatchlist();
  } catch (e) {
    showToast(e.message, "danger");
    await loadWatchlist();
  }
});

$("#wlUndo").addEventListener("click", async () => {
  const err = $("#wlErr");
  err.classList.add("hidden");
  try {
    await api("/api/watchlist/undo", { method: "POST", body: "{}" });
    await loadWatchlist();
  } catch (e) {
    $("#wlErrText").textContent = e.message;
    err.classList.remove("hidden");
  }
});

$("#wlAdd").addEventListener("click", async () => {
  const err = $("#wlErr");
  err.classList.add("hidden");
  $("#wlTicker").removeAttribute("aria-invalid");
  try {
    await api("/api/watchlist", {
      method: "POST",
      body: JSON.stringify({
        ticker: $("#wlTicker").value,
        sector: $("#wlSector").value || "Other",
        type: $("#wlType").value,
      }),
    });
    $("#wlTicker").value = "";
    await loadWatchlist();
  } catch (e) {
    $("#wlErrText").textContent = e.message;
    err.classList.remove("hidden");
    $("#wlTicker").setAttribute("aria-invalid", "true");
  }
});

$("#wlTable").addEventListener("click", (e) => {
  const btn = e.target.closest("[data-rm]");
  if (!btn) return;
  state.pendingRun = null;
  state.pendingTheme = null;
  state.pendingRemove = btn.getAttribute("data-rm");
  $("#confirmText").textContent = `Remove ${state.pendingRemove} from the watchlist?`;
  openConfirm();
});

/* ---------- reports ---------- */
async function loadReports() {
  const data = await api("/api/reports");
  state.reports = data.reports || [];
  state.latestByTicker = data.latest_by_ticker || {};
  const tickers = [...new Set(state.reports.map((r) => r.ticker))].sort();
  const sel = $("#repFilter");
  const cur = sel.value;
  sel.innerHTML = `<option value="">All tickers</option>` + tickers.map((t) => {
    const lat = state.latestByTicker[t];
    const r = lat?.rating ? ` (${lat.rating})` : "";
    return `<option value="${esc(t)}">${esc(t + r)}</option>`;
  }).join("");
  sel.value = cur;
  const themeSel = $("#repThemeFilter");
  const theme = themeSel.value;
  const themes = [...new Set(state.reports.flatMap((report) => report.current_themes || []))].sort();
  themeSel.innerHTML = `<option value="">All themes</option>${themes.map((value) => `<option value="${esc(value)}">${esc(value)}</option>`).join("")}<option value="__unclassified">Unclassified</option>`;
  themeSel.value = [...themeSel.options].some((option) => option.value === theme) ? theme : "";
  renderReportList();
}

function renderReportList() {
  const focusedId = document.activeElement?.dataset?.id;
  const filter = $("#repFilter").value;
  const theme = $("#repThemeFilter").value;
  const items = state.reports.filter((report) => {
    const themes = report.current_themes || [];
    return (!filter || report.ticker === filter)
      && (!theme || (theme === "__unclassified" ? themes.length === 0 : themes.includes(theme)));
  });
  $("#repList").innerHTML = items.map((r) => {
    const latest = state.latestByTicker[r.ticker]?.id === r.id;
    const on = state.selectedReport === r.id;
    return `<button class="ar-list__item" type="button" aria-pressed="${on ? "true" : "false"}" data-id="${esc(r.id)}">
      <div>
        <div><span class="ar-ticker">${esc(r.ticker)}</span>
          ${r.rating ? ratingMarkup(r.rating) : ""}
          ${latest ? `<span class="ar-badge ar-badge--neutral">● Latest</span>` : ""}
        </div>
        <div class="ar-list__meta">${esc(r.analysis_date || r.ymd || "")} · ${esc(r.generated || r.stamp || r.id)}</div>
      </div>
    </button>`;
  }).join("") || `<div class="ar-muted">No reports yet</div>`;
  if (focusedId) $("#repList").querySelector(`[data-id="${CSS.escape(focusedId)}"]`)?.focus({ preventScroll: true });
}

$("#repFilter").addEventListener("change", renderReportList);
$("#repThemeFilter").addEventListener("change", renderReportList);

function splitTopLevelSections(markdown, allowedHeadings) {
  const sections = [];
  let current = null;
  let fence = null;
  for (const line of String(markdown || "").split(/(?<=\n)/)) {
    const fenceMatch = line.trimEnd().match(/^ {0,3}(`{3,}|~{3,})(.*)$/);
    if (fenceMatch) {
      if (!fence) fence = { character: fenceMatch[1][0], length: fenceMatch[1].length };
      else if (fenceMatch[1][0] === fence.character && fenceMatch[1].length >= fence.length && !fenceMatch[2].trim()) fence = null;
    }
    const heading = !fence && line.match(/^##\s+(.+?)\s*#*\s*\n?$/);
    if (heading && (!allowedHeadings || allowedHeadings.test(heading[1].trim()))) {
      if (current) sections.push(current);
      current = { title: heading[1].trim(), markdown: line };
    } else if (current) current.markdown += line;
    else if (sections.length) sections[sections.length - 1].markdown += line;
    else current = { title: "", markdown: line };
  }
  if (current) sections.push(current);
  return sections;
}

function setupReportTabs(container, panel, tabs, initial, onChange) {
  const panelForTab = (id) => container.id === "repTabs" ? "repMd"
    : ({ summary: "fmPanelSummary", trades: "fmPanelTrades", context: "fmPanelContext", risk: "fmPanelRisk", full: "fmPanelFull", evidence: "fmPanelEvidence" }[id]);
  container.innerHTML = tabs.map(([id, label]) => `<button type="button" class="ar-report-tab" role="tab" id="${container.id}-${id}" aria-controls="${panelForTab(id)}" aria-selected="${id === initial}" tabindex="${id === initial ? "0" : "-1"}" data-tab="${id}">${esc(label)}</button>`).join("");
  const activate = (id, focus = false) => {
    for (const button of container.querySelectorAll("[role=tab]")) {
      const selected = button.dataset.tab === id;
      button.setAttribute("aria-selected", String(selected));
      button.tabIndex = selected ? 0 : -1;
      if (selected && focus) button.focus();
    }
    onChange(id);
    const panelElement = document.getElementById(panelForTab(id));
    if (panelElement) panelElement.setAttribute("aria-labelledby", `${container.id}-${id}`);
  };
  container.onclick = (event) => {
    const button = event.target.closest("[role=tab]");
    if (button) activate(button.dataset.tab);
  };
  container.onkeydown = (event) => {
    const buttons = [...container.querySelectorAll("[role=tab]")];
    const index = buttons.indexOf(event.target);
    if (index < 0 || !["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
    event.preventDefault();
    const next = event.key === "Home" ? 0 : event.key === "End" ? buttons.length - 1
      : (index + (event.key === "ArrowRight" ? 1 : buttons.length - 1)) % buttons.length;
    activate(buttons[next].dataset.tab, true);
  };
  activate(initial);
}

function renderStockReport(data) {
  const preambleAndSections = splitTopLevelSections(data.markdown, /^[IVX]+\.\s+(?:Analyst Team Reports|Research Team Decision|Trading Team Plan|Risk Management Team Decision|Portfolio Manager Decision|Instrument Research Debate|Instrument Hypothesis|Instrument Risk Review|Instrument Research Brief)$/i);
  const preamble = preambleAndSections.find((section) => !section.title);
  const sections = preambleAndSections.filter((section) => section.title);
  const brief = sections.find((section) => /instrument research brief/i.test(section.title));
  const summarySection = preamble ? splitTopLevelSections(preamble.markdown, /^(?:Executive Summary|Summary)$/i)
    .find((section) => /^(?:executive summary|summary)$/i.test(section.title)) : null;
  const explicitSummary = summarySection?.markdown || "";
  const briefSummary = brief ? ["Instrument Outlook", "Thesis", "Counter Thesis", "Confidence"]
    .map((label) => {
      const match = brief.markdown.match(new RegExp(`(?:^|\\n)\\*\\*${label}\\*\\*:\\s*([\\s\\S]*?)(?=\\n\\*\\*[^*]+\\*\\*:|$)`, "i"));
      return match ? `### ${label}\n\n${match[1].trim()}` : "";
    }).filter(Boolean).join("\n\n") || (brief ? brief.markdown : "") : "";
  const summary = explicitSummary || briefSummary;
  const sectionLabel = (title) => {
    if (/Analyst Team Reports/.test(title)) return "Analysts";
    if (/Research Team Decision|Instrument Research Debate/.test(title)) return "Research";
    if (/Trading Team Plan|Instrument Hypothesis/.test(title)) return "Hypothesis";
    if (/Risk Management Team Decision|Instrument Risk Review/.test(title)) return "Risk";
    if (/Instrument Research Brief/.test(title)) return "Research brief";
    if (/Portfolio Manager Decision/.test(title)) return "Decision";
    return title;
  };
  const tabs = [["summary", "Summary"], ...sections.map((section, index) => [`section-${index}`, sectionLabel(section.title)]), ["full", "Full report"]];
  const content = new Map([["summary", summary || ""]]);
  sections.forEach((section, index) => content.set(`section-${index}`, section.markdown));
  content.set("full", data.markdown || "");
  setupReportTabs($("#repTabs"), null, tabs, "summary", (id) => {
    const markdown = content.get(id);
    renderMarkdown($("#repMd"), markdown || (id === "summary" ? "No summary available for this report." : "No content available for this section."));
  });
}

$("#repList").addEventListener("click", async (e) => {
  const item = e.target.closest("[data-id]");
  if (!item) return;
  state.selectedReport = item.dataset.id;
  const generation = ++state.stockReportGeneration;
  const requestedId = state.selectedReport;
  state.stockReport = null;
  $("#repExportPdf").disabled = true;
  $("#repTabs").replaceChildren();
  $("#repTitle").textContent = item.dataset.id.split("_")[0];
  $("#repMeta").textContent = "Loading report…";
  $("#repMd").textContent = "Loading report…";
  renderReportList();
  try {
    const data = await api(`/api/reports/${encodeURIComponent(requestedId)}`);
    if (state.selectedReport !== requestedId || generation !== state.stockReportGeneration) return;
    state.stockReport = data;
    $("#repExportPdf").disabled = !data.markdown;
    $("#repTitle").textContent = data.meta.ticker;
    $("#repMeta").innerHTML = `${data.meta.rating ? `${ratingMarkup(data.meta.rating)} · ` : ""}
      analysis ${esc(data.meta.analysis_date || "—")} · generated ${esc(data.meta.generated || "—")}`;
    renderStockReport(data);
  } catch (err) {
    if (state.selectedReport === requestedId && generation === state.stockReportGeneration) {
      $("#repMeta").textContent = "Could not load report.";
      $("#repMd").textContent = "Report unavailable. Select another report or try again.";
      showToast(err.message, "danger");
    }
  }
});

/* ---------- fund manager ---------- */
function renderFundTrades() {
  const search = $("#fmTradeSearch").value.trim().toLocaleLowerCase();
  const status = $("#fmTradeStatus").value;
  const action = $("#fmTradeAction").value;
  const visible = state.fundTradeRows.map((trade, index) => ({ trade, index })).filter(({ trade }) => {
    const ticker = String(trade.ticker || "").toLocaleLowerCase();
    return (!search || ticker.includes(search))
      && (!status || String(trade.status || "") === status)
      && (!action || String(trade.action || "") === action);
  });
  if (state.fundTradeSort) {
    const { key, direction } = state.fundTradeSort;
    const multiplier = direction === "ascending" ? 1 : -1;
    visible.sort((left, right) => {
      const a = globalThis.argusFundTradeSortValue(left.trade, key);
      const b = globalThis.argusFundTradeSortValue(right.trade, key);
      if (a == null || b == null) {
        if (a == null && b == null) return left.index - right.index;
        return a == null ? 1 : -1;
      }
      const comparison = typeof a === "number"
        ? a - b
        : String(a).localeCompare(String(b), undefined, { numeric: true, sensitivity: "base" });
      return comparison === 0 ? left.index - right.index : comparison * multiplier;
    });
  } else {
    visible.sort((left, right) => left.index - right.index);
  }
  const emptyMessage = state.fundTradeRows.length
    ? "No trades match these filters"
    : "No trades in this run";
  $("#fmTrades tbody").innerHTML = globalThis.argusRenderFundTrades(visible.map(({ trade }) => trade), {
    esc, qty, price, moneyLevel, ratingMarkup, actionClass, emptyMessage,
  });
  for (const header of document.querySelectorAll("#fmTrades thead [data-fm-sort]")) {
    const active = state.fundTradeSort?.key === header.dataset.fmSort;
    header.setAttribute("aria-sort", active ? state.fundTradeSort.direction : "none");
  }
}

function resetFundTradeFilters() {
  $("#fmTradeSearch").value = "";
  $("#fmTradeStatus").value = "";
  $("#fmTradeAction").value = "";
}

function loadFundTradeRows(trades) {
  state.fundTradeRows = Array.isArray(trades) ? trades : [];
  state.fundTradeSort = null;
  resetFundTradeFilters();
  for (const [selector, key, label] of [
    ["#fmTradeStatus", "status", "All statuses"],
    ["#fmTradeAction", "action", "All actions"],
  ]) {
    const options = [...new Set(state.fundTradeRows
      .map((trade) => trade[key])
      .filter((value) => typeof value === "string" && value.trim()))]
      .sort((left, right) => left.localeCompare(right, undefined, { numeric: true, sensitivity: "base" }));
    $(selector).innerHTML = `<option value="">${label}</option>${options.map((value) =>
      `<option value="${esc(value)}">${esc(value)}</option>`).join("")}`;
  }
  renderFundTrades();
}

$("#fmTradeSearch").addEventListener("input", renderFundTrades);
$("#fmTradeStatus").addEventListener("change", renderFundTrades);
$("#fmTradeAction").addEventListener("change", renderFundTrades);
$("#fmTradeReset").addEventListener("click", () => {
  resetFundTradeFilters();
  state.fundTradeSort = null;
  renderFundTrades();
});
$("#fmTrades thead").addEventListener("click", (event) => {
  const header = event.target.closest("[data-fm-sort]");
  if (!header) return;
  const current = state.fundTradeSort;
  const direction = current?.key === header.dataset.fmSort && current.direction === "ascending"
    ? "descending" : "ascending";
  state.fundTradeSort = { key: header.dataset.fmSort, direction };
  renderFundTrades();
});

function renderFundHistory(history, selectedPath) {
  const focusedPath = document.activeElement?.dataset?.path;
  const status = $("#fmStatusFilter").value;
  const date = $("#fmDate").value;
  const rows = (history || []).filter((run) => {
    const runDate = String(run.path || run.date || "").slice(0, 10);
    const outcome = run.review_outcome === "incomplete" ? "incomplete"
      : run.review_outcome === "snapshot" || run.kind === "snapshot" ? "snapshot"
      : run.review_outcome === "complete" ? "complete" : "unknown";
    return (!date || date === runDate) && (!status || status === outcome);
  });
  $("#fmHistory").innerHTML = rows.map((run) => {
    const id = run.path || run.date;
    const outcome = run.review_outcome === "incomplete" ? "Review incomplete"
      : run.review_outcome === "snapshot" || run.kind === "snapshot" ? "Quantitative snapshot"
      : run.review_outcome === "complete" ? "Completed review" : "Outcome unknown";
    return `<button class="ar-list__item" type="button" aria-pressed="${id === selectedPath}" data-path="${esc(id)}">
      <span><strong>${esc(id)}</strong><span class="ar-list__meta">${esc(outcome)}</span></span>
    </button>`;
  }).join("") || `<div class="ar-muted">No runs match this status</div>`;
  if (focusedPath) $("#fmHistory").querySelector(`[data-path="${CSS.escape(focusedPath)}"]`)?.focus({ preventScroll: true });
}

function setFundTab(id) {
  for (const panel of document.querySelectorAll("[data-fm-panel]")) {
    panel.classList.toggle("hidden", panel.dataset.fmPanel !== id);
    if (panel.dataset.fmPanel === id) panel.setAttribute("aria-labelledby", `fmTabs-${id}`);
  }
}

async function loadFund(path) {
  const generation = ++state.fundLoadGeneration;
  const requestedPath = path || null;
  state.selectedFundPath = requestedPath;
  state.fund = null;
  $("#fmExportPdf").disabled = true;
  setFundTab("summary");
  $("#fmSummary").textContent = "Loading report…";
  renderFundHistory(state.fundHistory, state.selectedFundPath);
  $("#fmTabs").replaceChildren();
  $("#fmReportTitle").textContent = "Loading report…";
  const previousRun = state.fundHistory.find((run) => (run.path || run.date) === requestedPath);
  const previousStatus = previousRun?.review_outcome === "incomplete" ? "incomplete review"
    : previousRun?.review_outcome === "snapshot" || previousRun?.kind === "snapshot" ? "quantitative snapshot"
    : previousRun?.review_outcome === "complete" ? "completed review" : "run";
  $("#fmSub").textContent = requestedPath ? `Loading ${previousStatus} · ${requestedPath}` : "Loading latest fund manager run";
  let data;
  try {
    data = requestedPath
      ? await api(`/api/fund-manager/at?path=${encodeURIComponent(requestedPath)}`)
      : await api("/api/fund-manager");
  } catch (err) {
    if (generation === state.fundLoadGeneration) {
      $("#fmReportTitle").textContent = "Report unavailable";
      $("#fmSub").textContent = "Could not load selected run";
      $("#fmSummary").textContent = "Run report could not be loaded. Select another run or try again.";
      $("#fmMd").textContent = "";
      showToast(err.message, "danger");
    }
    return;
  }
  if (generation !== state.fundLoadGeneration) return;
  state.fund = data;
  state.selectedFundPath = data.path || data.date || null;
  state.fundHistory = data.history || state.fundHistory;
  const selectedDate = $("#fmDate").value;
  const dates = [...new Set(state.fundHistory.map((run) => String(run.path || run.date || "").slice(0, 10)).filter(Boolean))].sort().reverse();
  $("#fmDate").innerHTML = `<option value="">All dates</option>${dates.map((date) => `<option value="${esc(date)}">${esc(date)}</option>`).join("")}`;
  $("#fmDate").value = dates.includes(selectedDate) ? selectedDate : "";
  renderFundHistory(state.fundHistory, state.selectedFundPath);
  const runStatus = data.review_outcome === "incomplete" ? "Review incomplete"
    : data.review_outcome === "snapshot" || data.kind === "snapshot" ? "Quantitative snapshot"
    : data.review_outcome === "complete" ? "Completed review" : "Outcome unknown";
  $("#fmSub").textContent = `${runStatus}${data.path ? ` · ${data.path}` : ""}`;
  const trades = data.validated_trades || data.trades || [];
  loadFundTradeRows(trades);

  const d = data.decision || {};
  $("#fmDecisionContext").innerHTML = globalThis.argusRenderFundContext(
    data.decision_context,
    data.candidate_coverage,
    data.position_results,
    { esc },
  );
  const summary = d.decision_summary || d.diagnosis || "";
  const warns = (data.warnings || []).map((w) => `<li>${esc(w)}</li>`).join("");
  const cash = d.cash_decision || data.cash_decision || {};
  const policySummary = globalThis.argusRenderTradePolicy(data.trade_policy, { moneyLevel });
  const incomplete = data.review_outcome === "incomplete";
  const snapshot = data.review_outcome === "snapshot" || data.kind === "snapshot";
  const rawOutputs = data.unvalidated_outputs || [];
  $("#fmUnvalidatedCard").classList.toggle("hidden", !(incomplete && rawOutputs.length));
  $("#fmIncompleteNotice").textContent = incomplete
    ? `This fund-manager review is incomplete${data.incomplete_stage ? ` at ${data.incomplete_stage}` : ""}. The content below is raw model output; no validated decision or trade list was produced.${data.incomplete_error ? ` ${data.incomplete_error}` : ""}`
    : "";
  $("#fmUnvalidatedOutput").innerHTML = renderUnvalidatedOutputs(rawOutputs, { esc, marked, DOMPurify });
  $("#fmSummary").innerHTML = `
    ${incomplete ? `<p class="ar-warning" role="alert">Review incomplete${data.incomplete_stage ? ` · ${esc(data.incomplete_stage)}` : ""}; do not rely on this run as a completed recommendation.</p>` : ""}
    ${snapshot ? `<p class="ar-subtle">Quantitative snapshot only; model review was not requested.</p>` : ""}
    <p><strong>${esc(d.headline || "—")}</strong></p>
    <p>${summary ? esc(summary) : "<span class='ar-muted'>No summary field</span>"}</p>
    <p class="ar-subtle">Confidence: ${esc(d.confidence ?? "—")}
      ${cash.target_cash_pct != null ? ` · target cash ${esc(cash.target_cash_pct)}%` : ""}
      ${data.ending_cash != null ? ` · post-trade cash ${moneyLevel(data.ending_cash)} (${esc(data.ending_cash_pct)}%)` : ""}
      ${data.fees_usd != null ? ` · estimated fees ${moneyLevel(data.fees_usd)}` : ""}
      ${policySummary ? ` · ${esc(policySummary)}` : ""}</p>
    ${warns ? `<ul>${warns}</ul>` : ""}`;
  renderMarkdown($("#fmMd"), data.markdown || "");
  const fundSections = splitTopLevelSections(data.markdown || "", /^.+$/);
  const reviewStatusIndex = fundSections.findIndex((section) => /^Review status$/i.test(section.title));
  const decisionSections = reviewStatusIndex < 0 ? fundSections : fundSections.slice(0, reviewStatusIndex);
  const riskSections = decisionSections.filter((section) => /^(?:Key risks|Data gaps|What would change my mind|Stops and levels|Portfolio risk committee debate)$/i.test(section.title));
  const evidenceSections = decisionSections.filter((section) => /^(?:Instrument research coverage|Appendix [A-Z](?:\s|$))/i.test(section.title));
  renderMarkdown($("#fmRiskMd"), riskSections.map((section) => section.markdown).join("\n\n") || "No separate risk notes are available for this run.");
  renderMarkdown($("#fmEvidenceMd"), evidenceSections.map((section) => section.markdown).join("\n\n") || "No research coverage or appendices are available for this run.");
  $("#fmReportTitle").textContent = data.path || data.date || "Fund Manager report";
  $("#fmExportPdf").disabled = !data.markdown;
  const tabs = [["summary", "Summary"], ["trades", "Trades"], ["context", "Decision Context"], ["risk", "Risk Review"]];
  if (evidenceSections.length) tabs.push(["evidence", "Evidence and appendices"]);
  tabs.push(["full", "Full report"]);
  setupReportTabs($("#fmTabs"), null, tabs, "summary", setFundTab);
}

function renderUnvalidatedOutputs(outputs, { esc, marked, DOMPurify }) {
  return outputs.map((item) => {
    const rendered = item.content ? marked.parse(item.content) : "";
    const safe = DOMPurify.sanitize(rendered, { USE_PROFILES: { html: true } });
    return `<section class="ar-unvalidated-item"><h3 class="ar-h3">${esc(item.label || "Model response")} · ${esc(item.mode || "raw")}</h3><p class="ar-subtle">${esc(item.reason || "This output has not passed structured parsing and trade validation.")}</p><div class="ar-md">${safe}</div></section>`;
  }).join("");
}

async function exportReportPdf(kind) {
  const report = kind === "fund" ? state.fund : kind === "themes" ? state.themeReport : state.stockReport;
  if (!report || !report.markdown) return;
  const button = $({ fund: "#fmExportPdf", themes: "#themeExportPdf", stock: "#repExportPdf" }[kind]);
  button.disabled = true;
  try {
    const response = await fetch("/api/report-pdf", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ kind, markdown: report.markdown }),
    });
    if (!response.ok) throw new Error(`PDF export failed (${response.status})`);
    const url = URL.createObjectURL(await response.blob());
    const link = document.createElement("a");
    link.href = url;
    const ticker = String(report.meta?.ticker || "stock").replace(/[^a-z0-9._-]/gi, "_");
    link.download = kind === "fund" ? "fund-manager-report.pdf" : kind === "themes" ? "theme-scout-report.pdf" : `${ticker}-report.pdf`;
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  } catch (err) {
    showToast(err.message, "danger");
  } finally {
    const current = kind === "fund" ? state.fund : kind === "themes" ? state.themeReport : state.stockReport;
    button.disabled = !current?.markdown;
  }
}

$("#repExportPdf").addEventListener("click", () => exportReportPdf("stock"));
$("#fmExportPdf").addEventListener("click", () => exportReportPdf("fund"));
$("#themeExportPdf").addEventListener("click", () => exportReportPdf("themes"));

$("#fmDate").addEventListener("change", () => renderFundHistory(state.fundHistory, state.selectedFundPath));
$("#fmStatusFilter").addEventListener("change", () => renderFundHistory(state.fundHistory, state.selectedFundPath));
$("#fmHistory").addEventListener("click", (e) => {
  const it = e.target.closest("[data-path]");
  if (!it) return;
  loadFund(it.dataset.path).catch((err) => showToast(err.message, "danger"));
});

/* ---------- runs ---------- */
async function loadRuns(generation = pageNavigationGeneration) {
  const [book, wl, runs, spend, settings, reports] = await Promise.all([
    api("/api/portfolio"),
    api("/api/watchlist"),
    api("/api/runs"),
    api("/api/spend"),
api("/api/settings"),
    api("/api/reports").then((value) => ({ value }), () => ({ error: true })),
  ]);
  if (generation !== pageNavigationGeneration || state.tab !== "runs") return;
  const latestReports = reports.value?.latest_by_ticker;
  if (reports.error || !latestReports || typeof latestReports !== "object" || Array.isArray(latestReports)) {
    state.latestRunReports = null;
  } else {
    state.latestRunReports = Object.create(null);
    Object.entries(latestReports).forEach(([ticker, report]) => {
      const key = String(ticker).trim().toUpperCase();
      if (key && !Object.prototype.hasOwnProperty.call(state.latestRunReports, key)) state.latestRunReports[key] = report;
    });
  }
  const spendEl = $("#runSpend");
  if (spendEl && spend) {
    const spent = Number(spend.spent_usd || 0);
    const budget = Number(spend.budget_usd || 0);
    const unpriced = Number(spend.unpriced_runs || 0);
    const estimated = Number(spend.estimated_runs || 0);
    let extra = "";
    if (estimated) extra += ` · ${estimated} older runs priced from tokens (upper bound)`;
    if (unpriced) extra += ` · ${unpriced} runs with no tokens or price`;
    const text = spend.budget_enabled === false
      ? `This week ${moneyCost(spent)} spent · weekly check disabled${extra}`
      : `This week ${moneyCost(spent)} of ${moneyCost(budget)}${extra}`;
    spendEl.textContent = text;
    spendEl.classList.toggle("is-over", budget > 0 && spent >= budget);
  }
  state.bookTickers = (book.positions || []).map((p) => p.ticker);
  state.watchlist = wl.items || [];
  state.settings = settings;
  state.runs = runs.runs || [];
  renderRunTickerLists();
  renderRunList();
  renderRunComposer();
}

function runEligibility() {
  const holdings = [...new Set((state.bookTickers || []).map((ticker) => String(ticker).toUpperCase()))];
  const held = new Set(holdings);
  const candidates = [...new Set((state.watchlist || [])
    .map((row) => String(row.ticker || "").toUpperCase())
    .filter((ticker) => ticker && !held.has(ticker)))];
  const groups = {};
  holdings.forEach((ticker) => { groups[ticker] = "holding"; });
  candidates.forEach((ticker) => { groups[ticker] = "candidate"; });
  return { holdings, candidates, groups };
}

function renderRunSectorOptions() {
  $("#runSectors").innerHTML = RunDraft.sectors.map((sector) => `
    <label class="ar-run-chip"><input type="checkbox" data-run-sector value="${esc(sector.ticker)}" checked aria-describedby="runSectorHelp runSectorError" />
      <span><strong>${esc(sector.label)}</strong><small>${esc(sector.ticker)}</small></span></label>`).join("");
}

renderRunSectorOptions();

let runPreviewInFlight = false;

function renderRunTickerLists() {
  const eligible = runEligibility();
  const selected = new Set(state.runDraft.tickers || []);
  const today = new Date();
  const renderGroup = (tickers, group) => tickers.length
    ? tickers.map((ticker) => {
      const row = (state.watchlist || []).find((item) => String(item.ticker || "").toUpperCase() === ticker) || {};
      const detail = group === "holding" ? "Current holding" : (row.sector || row.type || "Saved candidate");
      const freshness = runReportFreshness(state.latestRunReports, ticker, today);
      const report = freshness.text ? `<small class="ar-run-report-date${freshness.stale || freshness.warning ? " ar-run-report-date--warning" : ""}"${freshness.stale || freshness.warning ? ' role="status"' : ""}>${esc(freshness.text)}</small>` : "";
      return `<label class="ar-run-chip"><input type="checkbox" data-run-ticker="${esc(ticker)}" data-run-source="${group}" value="${esc(ticker)}" ${selected.has(ticker) ? "checked" : ""} aria-describedby="runTickerHelp runTickerError" /><span><strong>${esc(ticker)}</strong><small>${esc(detail)}</small>${report}</span></label>`;
    }).join("")
    : `<p class="ar-subtle">No ${group === "holding" ? "saved holdings" : "non-held saved candidates"} available.</p>`;
  $("#runHoldingTickers").innerHTML = renderGroup(eligible.holdings, "holding");
  $("#runCandidateTickers").innerHTML = renderGroup(eligible.candidates, "candidate");
  renderRunTickerChanges(eligible.groups);
}

function runReportFreshness(latestByTicker, ticker, now = new Date()) {
  if (latestByTicker === null) return { text: "Report data unavailable", warning: true };
  if (!Object.prototype.hasOwnProperty.call(latestByTicker || {}, ticker)) return { text: "No report", warning: true };
  const report = latestByTicker[ticker];
  if (!report || typeof report !== "object" || Array.isArray(report)) return { text: "Report date unknown", warning: true };
  const raw = String(report.ymd || "");
  if (!/^\d{8}$/.test(raw)) return { text: "Report date unknown", warning: true };
  const year = Number(raw.slice(0, 4));
  const month = Number(raw.slice(4, 6));
  const day = Number(raw.slice(6, 8));
  const saved = new Date(Date.UTC(year, month - 1, day));
  if (saved.getUTCFullYear() !== year || saved.getUTCMonth() !== month - 1 || saved.getUTCDate() !== day || saved.getTime() > Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate())) {
    return { text: "Report date unknown", warning: true };
  }
  const age = Math.floor((Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate()) - saved.getTime()) / 86400000);
  return { text: `Last report: ${raw.slice(0, 4)}-${raw.slice(4, 6)}-${raw.slice(6, 8)}${age > 7 ? " · Older than 7 days" : ""}`, stale: age > 7 };
}

function renderRunTickerChanges(groups = runEligibility().groups) {
  const changes = RunDraft.selectedSourceChanges(state.runDraft, groups);
  const rows = [
    ...changes.missing.map((ticker) => ({ ticker, message: "No longer eligible" })),
    ...changes.changed.map((ticker) => ({ ticker, message: `Scope changed from ${state.runDraft.tickerSources[ticker]} to ${groups[ticker]}` })),
  ];
  const box = $("#runTickerChanges");
  box.hidden = rows.length === 0;
  box.innerHTML = rows.length ? `<p class="ar-subtle">Review these selected names before continuing. Uncheck and reselect a name to confirm its current scope, or remove it.</p>${rows.map(({ ticker, message }) => `<div class="ar-run-change"><span><strong>${esc(ticker)}</strong> · ${esc(message)}</span><button class="ar-btn ar-btn--sm" type="button" data-remove-run-ticker="${esc(ticker)}" aria-label="Remove ${esc(ticker)} from selected research">Remove</button></div>`).join("")}` : "";
}

function renderRunComposer() {
  const draft = state.runDraft;
  const meta = RunDraft.modes[draft.mode];
  const research = RunDraft.isResearch(draft.mode);
  const portfolio = RunDraft.isPortfolioReview(draft.mode);
  const discovery = RunDraft.isDiscovery(draft.mode);
  const snapshot = draft.mode === "snapshot";
  const selected = draft.tickers || [];
  const sectorLabels = RunDraft.sectors.filter((sector) => draft.sectors.includes(sector.ticker)).map((sector) => sector.ticker);
  const names = selected.length ? selected.join(", ") : "none selected";
  const summaryRefresh = snapshot ? "Prices and calculated portfolio statistics"
    : discovery ? `${draft.mode === "screen" ? "Screen" : "Scout screen"} across ${sectorLabels.length ? sectorLabels.join(", ") : "no sectors selected"}`
      : research ? `New ticker research: ${names}` : "No fresh ticker research";
  const summaryReuse = portfolio ? "Saved research for all holdings and watchlist candidates, with dates and evidence gaps"
    : snapshot ? "Saved holdings and watchlist context"
      : discovery ? "Selected discovery sectors; saved candidates remain unchanged"
        : "No portfolio review; existing reports are not included in a fund decision";

  $("#runPurpose").textContent = meta.title;
  $("#runPurposeCopy").textContent = meta.description;
  $("#runTickerScope").hidden = !research;
  $("#runPortfolioScope").hidden = !portfolio;
  $("#runSnapshotScope").hidden = !snapshot;
  $("#runSectorScope").hidden = !discovery;
  $("#runDateBlock").hidden = discovery;
  $("#runDiscoveryDate").hidden = !discovery;
  $("#runCustomDateWrap").hidden = draft.dateMode !== "custom";
  $("#runOptions").hidden = !(snapshot || portfolio);
  $("#runEconomicWrap").hidden = !(snapshot || portfolio);
  $("#runRiskNote").hidden = !portfolio;
  $("#runSinceWrap").hidden = !portfolio;
  $("#runTickerCount").textContent = `· ${selected.length} selected`;
  $("#runSectorCount").textContent = `· ${sectorLabels.length} of 8 selected`;
  $("#runSummaryRefresh").textContent = summaryRefresh;
  $("#runSummaryReuse").textContent = summaryReuse;
  $("#runSummaryOutput").textContent = meta.output;
  $("#runSummaryCost").textContent = meta.paid
    ? "Paid AI; current scope and estimate are shown in the review."
    : "No AI calls.";
  $("#runEconomicData").checked = Boolean(draft.includeEconomicData);
  $("#runSince").value = draft.since || "";
  $("#runDateInput").value = draft.date || "";
  $("input[name='runDateMode'][value='auto']").checked = draft.dateMode !== "custom";
  $("input[name='runDateMode'][value='custom']").checked = draft.dateMode === "custom";
  $$("#runSectors input[data-run-sector]").forEach((input) => { input.checked = draft.sectors.includes(input.value); });
  $$("#runTickerScope input[data-run-ticker]").forEach((input) => { input.checked = selected.includes(input.value); });
  $$("#runScenarios input[name='runScenario']").forEach((input) => { input.checked = input.value === draft.mode; });
  $("#runStart").disabled = runPreviewInFlight;
  $("#runStart").textContent = runPreviewInFlight ? "Preparing review…" : "Start run";
  renderRunTickerChanges();
}

function clearRunValidation() {
  state.runDraftErrors = [];
  const summary = $("#runErrors");
  summary.hidden = true;
  $("#runErrorList").replaceChildren();
  ["runTickerError", "runSectorError", "runDateError"].forEach((id) => {
    const input = $("#" + id);
    input.hidden = true;
    input.textContent = "";
  });
  $$("#runComposer [aria-invalid='true']").forEach((input) => input.removeAttribute("aria-invalid"));
}

function showRunValidation(errors, focus = true) {
  state.runDraftErrors = errors;
  const inline = { tickers: "runTickerError", sectors: "runSectorError", date: "runDateError" };
  const target = { tickers: "runTickerScope", sectors: "runSectorScope", date: "runDateInput" };
  errors.forEach((error) => {
    const inlineEl = $("#" + inline[error.field]);
    inlineEl.textContent = error.message;
    inlineEl.hidden = false;
    $("#" + target[error.field]).setAttribute("aria-invalid", "true");
  });
  const summary = $("#runErrors");
  $("#runErrorList").innerHTML = errors.map((error) => `<li><a href="#${target[error.field]}">${esc(error.message)}</a></li>`).join("");
  summary.hidden = errors.length === 0;
  if (focus && errors.length) summary.focus();
}

function renderRunResult(message, isError = false) {
  const result = $("#runResult");
  result.textContent = message;
  result.classList.toggle("ar-run-result--error", isError);
}

function updateRunDraft(patch) {
  state.runDraft = RunDraft.setOptions(state.runDraft, patch);
  clearRunValidation();
  renderRunComposer();
}

// The scenario cards only edit the local draft. They never preview or navigate.
$("#runScenarios").addEventListener("change", (event) => {
  const input = event.target.closest("input[name='runScenario']");
  if (!input) return;
  state.runDraft = RunDraft.setMode(state.runDraft, input.value);
  clearRunValidation();
  renderRunComposer();
  $("#runStatus").textContent = `New run set to ${RunDraft.modes[input.value].title}. Your selections are kept.`;
  renderRunResult("");
});

$("#runComposer").addEventListener("change", (event) => {
  const input = event.target;
  if (input.matches("input[data-run-ticker]")) {
    state.runDraft = RunDraft.toggleTicker(state.runDraft, input.value, input.dataset.runSource);
  } else if (input.matches("input[data-run-sector]")) {
    state.runDraft = RunDraft.toggleSector(state.runDraft, input.value);
  } else if (input.name === "runDateMode") {
    state.runDraft = RunDraft.setOptions(state.runDraft, { dateMode: input.value });
  } else if (input.id === "runDateInput") {
    state.runDraft = RunDraft.setOptions(state.runDraft, { date: input.value });
  } else if (input.id === "runEconomicData") {
    state.runDraft = RunDraft.setOptions(state.runDraft, { includeEconomicData: input.checked });
  } else if (input.id === "runSince") {
    state.runDraft = RunDraft.setOptions(state.runDraft, { since: input.value });
  } else return;
  clearRunValidation();
  renderRunComposer();
});

$("#runComposer").addEventListener("click", (event) => {
  const bulk = event.target.closest("[data-run-bulk]");
  if (bulk) {
    const eligible = runEligibility();
    if (bulk.dataset.runBulk === "clear") {
      state.runDraft = RunDraft.setTickerSelection(state.runDraft, [], {});
    } else if (bulk.dataset.runBulk === "all") {
      state.runDraft = RunDraft.setTickerSelection(state.runDraft, [...eligible.holdings, ...eligible.candidates], eligible.groups);
    } else {
      const names = bulk.dataset.runBulk === "holding" ? eligible.holdings : eligible.candidates;
      state.runDraft = RunDraft.mergeTickerSelection(state.runDraft, names, eligible.groups);
    }
  } else {
    const remove = event.target.closest("[data-remove-run-ticker]");
    if (!remove) return;
    state.runDraft = RunDraft.toggleTicker(state.runDraft, remove.dataset.removeRunTicker);
  }
  clearRunValidation();
  renderRunComposer();
});

async function handoffWatchlistRefresh() {
  const tickers = [...new Set((state.refreshTickers || []).map((ticker) => String(ticker).toUpperCase()))];
  if (!tickers.length) return;
  const navigation = setTab("runs");
  const generation = pageNavigationGeneration;
  await navigation;
  if (generation !== pageNavigationGeneration || state.tab !== "runs") return;
  const eligible = runEligibility();
  state.runDraft = RunDraft.setMode(state.runDraft, "analyze-review");
  state.runDraft = RunDraft.setTickerSelection(state.runDraft, tickers, eligible.groups);
  state.refreshTickers = [];
  syncRefreshButton();
  clearRunValidation();
  renderRunComposer();
  $("#runStart").scrollIntoView({ behavior: "smooth", block: "center" });
  renderRunResult("Review the selected fresh research scope, then choose Start run to prepare it.");
}

$("#wlRefreshSelected").addEventListener("click", handoffWatchlistRefresh);
renderRunComposer();

function statusMarkup(status) {
  const s = status || "";
  if (s === "succeeded") return `<span class="ar-gain">✓ ${esc(s)}</span>`;
  if (s === "failed") return `<span class="ar-loss">✕ ${esc(s)}</span>`;
  return `<span class="ar-flat">● ${esc(s)}</span>`;
}

function renderRunList() {
  $("#runList").innerHTML = state.runs.map((r) => `
    <div class="ar-list__item" aria-selected="${state.selectedRun === r.id ? "true" : "false"}" data-run="${esc(r.id)}">
      <div>
        <div><span class="ar-mono">${esc(r.id)}</span> · ${statusMarkup(r.status)}</div>
        <div class="ar-list__meta">${esc(r.started_at || "")} · est ${esc(r.estimate_minutes ?? "?")} min · tickers ${esc(r.ticker_count ?? "?")}</div>
      </div>
    </div>`).join("") || `<div class="ar-muted">No runs yet</div>`;
}

$("#runList").addEventListener("click", (e) => {
  const it = e.target.closest("[data-run]");
  if (!it) return;
  selectRun(it.dataset.run);
});

function logLineClass(line) {
  const s = line.toLowerCase();
  if (/\b(error|exception|traceback)\b|status=failed/.test(s)) return "ar-log__line--error";
  if (/\bwarn/.test(s)) return "ar-log__line--warn";
  if (/status=succeeded|\bdone\b/.test(s)) return "ar-log__line--ok";
  return "ar-log__line--info";
}

function renderLog() {
  const el = $("#runLog");
  if (!state.logText) {
    el.innerHTML = `<div class="ar-log__line ar-log__line--info"><span class="ar-log__msg">Select a run to tail its log.</span></div>`;
    return;
  }
  el.innerHTML = state.logText.split(/\n/).map((line) => (
    `<div class="ar-log__line ${logLineClass(line)}"><span class="ar-log__msg">${esc(line) || " "}</span></div>`
  )).join("");
  el.scrollTop = el.scrollHeight;
}

async function selectRun(id) {
  state.selectedRun = id;
  state.logOffset = 0;
  state.logText = "";
  renderRunList();
  renderLog();
  if (state.logTimer) clearInterval(state.logTimer);
  await pollLog();
  state.logTimer = setInterval(pollLog, 1500);
}

async function pollLog() {
  if (!state.selectedRun) return;
  try {
    const data = await api(`/api/runs/${encodeURIComponent(state.selectedRun)}/log?from_byte=${state.logOffset}`);
    if (data.chunk) {
      state.logText += data.chunk;
      state.logOffset = data.offset;
      renderLog();
    }
    if (data.done && state.logTimer) {
      clearInterval(state.logTimer);
      state.logTimer = null;
      const runs = await api("/api/runs");
      state.runs = runs.runs || [];
      renderRunList();
    }
  } catch (_) { /* ignore transient */ }
}

function showRunSubmissionError(message) {
  const error = String(message || "The preview could not be prepared.");
  $("#runErrors").hidden = false;
  $("#runErrorList").innerHTML = `<li>${esc(error)} Review the draft and choose Start run to try again.</li>`;
  $("#runErrors").focus();
  renderRunResult(error, true);
}

function isCurrentRunDraftPreview(draftRevision, previewGeneration) {
  return state.tab === "runs"
    && state.runDraft.revision === draftRevision
    && runDraftPreviewGeneration === previewGeneration;
}

function discardStaleRunDraftPreview(message) {
  if (state.tab === "runs") renderRunResult(message);
  return false;
}

function renderRunConfirmation(manifest, { paid, scoutMode, selectedSectors = [] }) {
  const list = (values) => values.length ? values.join(", ") : "None";
  const rows = (values) => values.filter(([, value]) => value != null && value !== "")
    .map(([label, value]) => `<dt>${esc(label)}</dt><dd>${esc(value)}</dd>`).join("");
  const details = (label, content) => content
    ? `<details class="ar-confirm-details"><summary>${esc(label)}</summary><div>${content}</div></details>`
    : "";
  const notes = (values) => values.filter(Boolean).map((value) => `<p>${esc(value)}</p>`).join("");
  const summary = (values) => `<dl class="ar-dialog__summary ar-confirm-summary">${rows(values)}</dl>`;
  const items = (values) => values.length ? `<ul>${values.map((value) => `<li>${esc(value)}</li>`).join("")}</ul>` : "";
  const scope = manifest.model_scope || {};
  const fresh = manifest.fresh_analysis_tickers || [];
  const portfolio = manifest.portfolio_review_context_tickers || [];
  const reviewsPortfolio = ["REV", "ANL+REV"].includes(manifest.mode);
  const estimate = manifest.cost_estimate || {};
  const spending = manifest.spending_controls || {};
  const stages = manifest.stages || [];
  const modeTitle = ({
    ANL: "Research selected tickers", "ANL+REV": "Research + portfolio review",
    REV: "Review portfolio", snapshot: "Refresh prices & portfolio metrics",
  })[manifest.mode] || "Portfolio workflow";
  const scout = scoutMode === "weekly";
  const sectorNames = (scope.selected_sector_etfs || []).map((item) => `${item.ticker} · ${item.sector}`);
  const primary = scoutMode ? [
    ["Run", scout ? "Find watchlist ideas" : "Screen the market"],
    ["Sectors", list(sectorNames.length ? sectorNames : selectedSectors)],
    ["Scout model", paid ? manifest.model?.model || "Configured scout model" : null],
  ] : [
    ["Run", modeTitle],
    ["Market date", manifest.analysis_date],
    ["Fresh research", fresh.length > 8 ? `${fresh.length} selected tickers` : fresh.length ? list(fresh) : null],
    ["Portfolio review", reviewsPortfolio ? `Whole portfolio · ${portfolio.length} tickers` : null],
    ["Holding report cutoff", manifest.since],
  ];
  const cost = paid
    ? summary([
      [scout ? "Estimated cost" : "Planning amount", estimate.amount_usd == null ? "Unavailable" : moneyLevel(estimate.amount_usd)],
      ["Weekly spending check", spending.weekly_budget_enabled === false ? "Disabled"
        : spending.weekly_budget_usd == null ? "Enabled" : moneyLevel(spending.weekly_budget_usd)],
      ["Spent this week", spending.spent_usd == null ? "Unavailable" : moneyLevel(spending.spent_usd)],
    ]) + `<p class="ar-caption">${scout ? "Actual provider charges may differ." : "Uses budget assumptions. Actual provider charges depend on usage."}</p>`
    : '<p class="ar-caption">No paid model calls.</p>';

  const sources = Object.entries(manifest.portfolio_report_inputs || {}).map(([ticker, source]) =>
    [ticker, [String(source.status || "unknown").replaceAll("_", " "), source.analysis_date].filter(Boolean).join(" · ")]);
  const scopeDetails = scoutMode ? details("Scope details", summary([
    ["Current holdings", list(scope.holdings || [])],
    ["Saved watchlist candidates", list(scope.saved_candidates || [])],
    ["Possible new tickers", scope.dynamic_discovery?.maximum_stock_tickers == null ? null
      : `Up to ${scope.dynamic_discovery.maximum_stock_tickers} · ${scope.dynamic_discovery.max_stock_tickers_per_sector || 20} per sector`],
  ]) + notes([scope.dynamic_discovery?.note])) : details(portfolio.length ? "Scope and saved research" : "Selected tickers",
    (fresh.length > 8 || portfolio.length ? summary([
      ["Fresh research", fresh.length > 8 ? list(fresh) : null],
      ["Portfolio tickers", portfolio.length ? list(portfolio) : null],
    ]) : "")
      + (sources.length ? summary(sources) : ""));

  const seats = new Map();
  for (const stage of stages) {
    for (const seat of [stage.seat, ...(stage.seats || []), ...(stage.configured_seats || [])]) {
      if (seat?.id && seat.model) seats.set(seat.id, [seat.label || seat.id,
        `${seat.model} · ${typeof seat.max_tokens_setting === "number"
          ? `${seat.max_tokens_setting} max tokens`
          : seat.max_tokens_setting || (seat.max_tokens ? `${seat.max_tokens} max tokens` : "runtime default")}`]);
    }
  }
  if (scout && manifest.model?.model) seats.set("scout", [manifest.model.label || "Scout",
    `${manifest.model.model}${manifest.model.max_tokens ? ` · ${manifest.model.max_tokens} max tokens` : ""}`]);
  const pricing = manifest.model_price_inventory || {};
  const rates = (pricing.rates || []).map((rate) => [rate.id, `$${rate.usd_per_mtok_in ?? "?"} input / $${rate.usd_per_mtok_out ?? "?"} output`]);
  const modelDetails = details("Models and pricing",
    (seats.size ? summary([...seats.values()]) : "")
    + (rates.length ? '<p class="ar-caption">Local rates per million tokens</p>' + summary(rates) : "")
    + (paid ? notes([estimate.note, pricing.warning, pricing.pricing_note, spending.gate || spending.note]) : ""));
  const workflow = details("Stages and outputs", items(stages.map((stage) => stage.name))
    + items(Object.values(manifest.outputs || {})));
  return summary(primary) + cost + scopeDetails + modelDetails + workflow;
}

async function prepareRunPreview(body, { draftRevision, previewGeneration } = {}) {
  const preview = await api("/api/runs/manifest", { method: "POST", body: JSON.stringify(body) });
  if (draftRevision != null && !isCurrentRunDraftPreview(draftRevision, previewGeneration)) {
    return discardStaleRunDraftPreview("The draft or page changed while preparing the review. Return to Runs, check the scope, and choose Start run again.");
  }
  $("#confirmText").innerHTML = renderRunConfirmation(preview.manifest || {}, { paid: !body.no_llm });
  const pending = { ...body, manifest_sha256: preview.manifest_sha256 };
  state.pendingTheme = null;
  state.pendingRemove = null;
  state.pendingRun = Object.freeze(pending);
  state.runReviewFocusOnClose = draftRevision != null;
  openConfirm();
  renderRunResult("Review ready. Confirm the scope and consent before starting.");
  return true;
}

let themePreviewInFlight = false;

async function prepareThemePreview(mode, includeLlm, sectors, { draftRevision, previewGeneration } = {}) {
  if (themePreviewInFlight) return false;
  themePreviewInFlight = true;
  try {
    const selectedSectors = [...sectors];
    if (!selectedSectors.length || selectedSectors.length > 8) throw new Error("Choose between one and eight discovery sectors.");
    const body = { mode, include_llm: Boolean(includeLlm), sectors: selectedSectors, single_call: Boolean(includeLlm), confirm: false };
    const reviewed = await api("/api/theme-scout/manifest", { method: "POST", body: JSON.stringify(body) });
    if (draftRevision != null && !isCurrentRunDraftPreview(draftRevision, previewGeneration)) {
      return discardStaleRunDraftPreview("The draft or page changed while preparing the review. Return to Runs, check the sectors, and choose Start run again.");
    }
    $("#confirmText").innerHTML = renderRunConfirmation(reviewed.manifest || {}, {
      paid: mode === "weekly" && Boolean(includeLlm), scoutMode: mode, selectedSectors,
    });
    state.pendingRun = null;
    state.pendingRemove = null;
    state.pendingTheme = Object.freeze({ ...body, manifest_sha256: reviewed.manifest_sha256 });
    state.runReviewFocusOnClose = draftRevision != null;
    openConfirm();
    if (draftRevision != null) renderRunResult("Review ready. Confirm the scope and consent before starting.");
    return true;
  } catch (error) {
    if (draftRevision != null && isCurrentRunDraftPreview(draftRevision, previewGeneration)) showRunSubmissionError(error.message);
    else if (draftRevision != null) discardStaleRunDraftPreview("The draft or page changed while preparing the review. Return to Runs, check the sectors, and choose Start run again.");
    else showToast(error.message, "danger");
    return false;
  } finally {
    themePreviewInFlight = false;
  }
}

async function startRunDraft() {
  if (runPreviewInFlight) return;
  clearRunValidation();
  renderRunResult("");
  const eligibility = runEligibility();
  const prepared = RunDraft.request(state.runDraft, eligibility.groups);
  if (prepared.errors.length) {
    showRunValidation(prepared.errors);
    return;
  }
  const revision = state.runDraft.revision;
  const previewGeneration = runDraftPreviewGeneration;
  runPreviewInFlight = true;
  renderRunComposer();
  try {
    if (prepared.family === "theme-scout") {
      await prepareThemePreview(prepared.body.mode, prepared.body.include_llm, prepared.body.sectors, { draftRevision: revision, previewGeneration });
    } else {
      await prepareRunPreview(prepared.body, { draftRevision: revision, previewGeneration });
    }
  } catch (error) {
    if (isCurrentRunDraftPreview(revision, previewGeneration)) showRunSubmissionError(error.message);
    else discardStaleRunDraftPreview("The draft or page changed while preparing the review. Return to Runs, check the scope, and choose Start run again.");
  } finally {
    runPreviewInFlight = false;
    renderRunComposer();
  }
}

$("#runStart").addEventListener("click", startRunDraft);

function isPendingPaid() {
  if (state.pendingRemove || state.pendingAgentSave) return false;
  if (state.pendingTheme) return state.pendingTheme.mode === "weekly" && !!state.pendingTheme.include_llm;
  const b = state.pendingRun;
  if (!b) return false;
  return !b.no_llm;
}

function setConfirmButton(label, variant, icon) {
  const btn = $("#confirmGo");
  btn.className = `ar-btn ar-btn--${variant}`;
  btn.innerHTML = `${iconSvg(icon)}<span class="ar-btn__label">${esc(label)}</span>`;
}

function openConfirm() {
  const paid = isPendingPaid();
  $("#confirmModal").classList.toggle("ar-run-confirm", Boolean(state.pendingRun || state.pendingTheme));
  const icon = $("#confirmIcon");
  icon.className = `ar-dialog__icon${state.pendingRemove ? " ar-dialog__icon--danger" : ""}`;
  icon.innerHTML = iconSvg(state.pendingRemove ? "trash-2" : "triangle-alert", "ar-icon");
  $("#confirmConsentWrap").classList.toggle("hidden", !paid);
  $("#confirmConsent").checked = false;
  $("#confirmGo").disabled = paid;
  if (state.pendingAgentSave) {
    $("#confirmTitle").textContent = "Save agent config";
    $("#confirmCaption").textContent = "Writes addons/agent_config.json. The next run reads it. No model is called.";
    setConfirmButton("Save agents", "primary", "check");
  } else if (state.pendingSettingsSave) {
    $("#confirmTitle").textContent = "Save policy settings";
    $("#confirmCaption").textContent = "Updates the active spending and watchlist policy. No model is called.";
    setConfirmButton("Save settings", "primary", "check");
  } else if (state.pendingRemove) {
    $("#confirmTitle").textContent = "Remove from watchlist";
    $("#confirmCaption").textContent = "Writes data/watchlist.json and appends the change log. Undo restores the last add or removal.";
    setConfirmButton("Remove", "danger", "trash-2");
  } else if (state.pendingTheme?.mode === "screen") {
    $("#confirmTitle").textContent = "Run daily screen";
    $("#confirmCaption").textContent = "This step does not call a paid model.";
    setConfirmButton("Run screen", "primary", "play");
  } else if (state.pendingTheme) {
    $("#confirmTitle").textContent = paid ? "Start a paid run?" : "Weekly scout";
    $("#confirmCaption").textContent = paid
      ? "Uses OpenRouter credits."
      : "This step does not call a paid model.";
    setConfirmButton("Weekly scout", "primary", "play");
  } else {
    $("#confirmTitle").textContent = paid ? "Start a paid run?" : "Confirm run";
    $("#confirmCaption").textContent = paid
      ? "Uses OpenRouter credits."
      : "This step does not call a paid model.";
    setConfirmButton("Start run", "primary", "play");
  }
  $("#confirmModal").showModal();
}

$("#confirmCancel").addEventListener("click", () => $("#confirmModal").close());
$("#confirmModal").addEventListener("close", () => {
  const returnToRunStart = state.runReviewFocusOnClose;
  state.runReviewFocusOnClose = false;
  if (closingFromConfirm) return;
  state.pendingRun = null;
  state.pendingTheme = null;
  state.pendingRemove = null;
  state.pendingAgentSave = false;
  state.pendingSettingsSave = false;
  if (returnToRunStart) $("#runStart").focus();
});
$("#confirmConsent").addEventListener("change", (e) => {
  if (!$("#confirmConsentWrap").classList.contains("hidden")) $("#confirmGo").disabled = !e.target.checked;
});

$("#confirmGo").addEventListener("click", async () => {
  const theme = state.pendingTheme ? { ...state.pendingTheme, confirm: true } : null;
  const saveAgents = state.pendingAgentSave;
  const saveSettings = state.pendingSettingsSave;
  const body = !theme && !saveAgents && state.pendingRun ? { ...state.pendingRun, confirm: true } : null;
  const remove = state.pendingRemove;
  state.pendingTheme = null;
  state.pendingRun = null;
  state.pendingRemove = null;
  state.pendingAgentSave = false;
  state.pendingSettingsSave = false;
  state.runReviewFocusOnClose = false;
  closingFromConfirm = true;
  $("#confirmModal").close();
  closingFromConfirm = false;
  try {
    if (remove) {
      await api(`/api/watchlist/${encodeURIComponent(remove)}`, { method: "DELETE" });
      await loadWatchlist();
      return;
    }
    if (saveAgents) {
      await persistAgents();
      return;
    }
    if (saveSettings) {
      await persistSettings();
      return;
    }
    if (theme) {
      const generation = pageNavigationGeneration;
      const res = await api("/api/theme-scout", { method: "POST", body: JSON.stringify(theme) });
      if (generation !== pageNavigationGeneration) return;
      await setTab("runs");
      if (res.run?.id) await selectRun(res.run.id);
      return;
    }
    if (!body) return;
    const generation = pageNavigationGeneration;
    const res = await api("/api/runs", { method: "POST", body: JSON.stringify(body) });
    if (generation !== pageNavigationGeneration) return;
    await loadRuns();
    if (res.run?.id) await selectRun(res.run.id);
  } catch (e) {
    showToast(e.message, "danger");
  }
});

/* ---------- themes ---------- */
async function loadThemes() {
  const data = await api("/api/theme-scout");
  state.themeReport = data;
  const when = formatSessionDate(data.date);
  $("#themeAsOf").textContent = when ? `As of ${when}` : "No report yet";
  $("#themeSub").textContent = data.model_skipped === false
    ? "Weekly scout included the configured model call"
    : "Latest pack did not call a model";
  const screen = data.screen || [];
  $("#themeScreen tbody").innerHTML = screen.slice(0, 40).map((r) => `<tr>
    <td class="ar-num">${r.rank ?? "—"}</td>
    <td class="ar-ticker">${esc(r.ticker || "")}</td>
    <td class="ar-num">${r.score == null || r.score === "" ? "—" : Number(r.score).toFixed(3)}</td>
    <td class="ar-num">${deltaHtml(pctChange(r.rs_1m, 2))}</td>
    <td class="ar-num">${deltaHtml(pctChange(r.dist_ma50, 2))}</td>
    <td class="ar-num">${r.atr_pct == null || r.atr_pct === "" ? "—" : pctLevel(r.atr_pct, 2)}</td>
    <td class="ar-num">${r.earnings_days == null || r.earnings_days === "" ? "—" : esc(r.earnings_days)}</td>
  </tr>`).join("") || `<tr><td colspan="7" class="ar-subtle">No screen yet</td></tr>`;
  const rs = data.relative_strength || [];
  $("#themeRs tbody").innerHTML = rs.map((r) => `<tr>
    <td>${esc(r.id || "")}</td>
    <td class="ar-num">${deltaHtml(pctChange(r.rs_1w, 2))}</td>
    <td class="ar-num">${deltaHtml(pctChange(r.rs_1m, 2))}</td>
    <td class="ar-num">${deltaHtml(pctChange(r.rs_3m, 2))}</td>
  </tr>`).join("") || `<tr><td colspan="4" class="ar-subtle">Run a weekly pack to fill this</td></tr>`;
  const changes = data.changes || [];
  $("#themeChanges").innerHTML = changes.length
    ? changes.map((c) => `<div>${esc(c.action || "")} <span class="ar-mono">${esc(c.ticker || "")}</span> ${esc(c.reason || "")}</div>`).join("")
    : `<p class="ar-muted">No watchlist edits in this pack.</p>`;
  renderMarkdown($("#themeMd"), data.markdown || "_No theme-scout report yet._");
  $("#themeExportPdf").disabled = !data.markdown;
}

async function queueThemeRun(mode) {
  const includeLlm = mode === "weekly" && $("#optScoutLlm").checked;
  const sectors = selectedScoutSectors();
  return prepareThemePreview(mode, includeLlm, sectors);
}

$("#btnScreen").addEventListener("click", () => queueThemeRun("screen"));
$("#btnScout").addEventListener("click", () => queueThemeRun("weekly"));

/* ---------- agents ---------- */
const AGENT_STAGES = [
  { id: "macro", label: "Macro", seats: ["theme_scout"] },
  { id: "analysts", label: "Analysts", seats: ["market", "sentiment", "news", "fundamentals"] },
  { id: "research", label: "Research", seats: ["bull", "bear", "research_manager"] },
  { id: "trader", label: "Trader", seats: ["trader"] },
  { id: "risk", label: "Per-ticker risk", seats: ["risk_aggressive", "risk_conservative", "risk_neutral"] },
  { id: "fund", label: "Fund manager & portfolio risk", seats: ["fm_manager", "fm_aggressive", "fm_conservative", "fm_neutral", "portfolio_manager"] },
  { id: "memory", label: "Memory", seats: ["memory"] },
];
const AGENT_ROLES = {
  theme_scout: "Weekly themes and watchlist ideas",
  market: "Price action and technicals",
  sentiment: "Social, insider, and mood signals",
  news: "Headlines and catalysts",
  fundamentals: "Financials and valuation",
  bull: "Case for the long",
  bear: "Case against the trade",
  research_manager: "Judges the bull and bear debate",
  trader: "Turns the verdict into an order",
  risk_aggressive: "Per-ticker case for taking the trade",
  risk_conservative: "Per-ticker case for staying strict",
  risk_neutral: "Per-ticker case between the two",
  portfolio_manager: "Final per-ticker decision",
  memory: "Lesson written after the run",
  fm_manager: "Portfolio draft and final plan",
  fm_aggressive: "Fund debate: push for more risk",
  fm_conservative: "Fund debate: defend the limits",
  fm_neutral: "Fund debate: the middle view",
};
const AGENT_EFFORTS = [["", "Default"], ["low", "Low"], ["medium", "Med"], ["high", "High"]];

function lineDiff(before, after) {
  const a = String(before ?? "").split("\n");
  const b = String(after ?? "").split("\n");
  const n = a.length;
  const m = b.length;
  const dp = Array.from({ length: n + 1 }, () => new Uint16Array(m + 1));
  for (let i = n - 1; i >= 0; i--) {
    for (let j = m - 1; j >= 0; j--) {
      dp[i][j] = a[i] === b[j] ? dp[i + 1][j + 1] + 1 : Math.max(dp[i + 1][j], dp[i][j + 1]);
    }
  }
  const rows = [];
  let i = 0;
  let j = 0;
  while (i < n && j < m) {
    if (a[i] === b[j]) { rows.push([" ", a[i]]); i++; j++; }
    else if (dp[i + 1][j] >= dp[i][j + 1]) { rows.push(["−", a[i]]); i++; }
    else { rows.push(["+", b[j]]); j++; }
  }
  while (i < n) rows.push(["−", a[i++]]);
  while (j < m) rows.push(["+", b[j++]]);
  return rows;
}

function fillDiff(pre, before, after) {
  pre.replaceChildren();
  if (String(before) === String(after)) {
    const same = document.createElement("div");
    same.textContent = "Same as the default role text.";
    pre.appendChild(same);
    return;
  }
  lineDiff(before, after).forEach(([mark, line]) => {
    const row = document.createElement("div");
    if (mark === "+") row.className = "ar-diff__add";
    if (mark === "−") row.className = "ar-diff__del";
    row.textContent = `${mark} ${line}`;
    pre.appendChild(row);
  });
}

function seatById(id) {
  return (state.agentDoc?.seats || []).find((s) => s.id === id) || null;
}

function draftFrom(seat) {
  return {
    model: seat.model || "",
    effort: seat.effort || "",
    temperature: seat.temperature ?? null,
    max_tokens: seat.max_tokens ?? null,
    system: seat.system || "",
  };
}

function applyServer(doc) {
  state.agentDoc = doc;
  state.agentDraft = {};
  (doc.seats || []).forEach((seat) => { state.agentDraft[seat.id] = draftFrom(seat); });
}

function normEffort(value) {
  return value || null;
}

function seatDirty(seat) {
  const draft = state.agentDraft[seat.id];
  if (!draft) return false;
  return (draft.model || "") !== (seat.model || "")
    || normEffort(draft.effort) !== normEffort(seat.effort)
    || (draft.max_tokens ?? null) !== (seat.max_tokens ?? null)
    || (draft.temperature ?? null) !== (seat.temperature ?? null)
    || (draft.system || "") !== (seat.system || "");
}

function isModified(seat) {
  const draft = state.agentDraft[seat.id];
  if (!draft) return !!seat.customized;
  return (draft.model || "") !== (seat.default_model || "")
    || normEffort(draft.effort) !== normEffort(seat.default_effort)
    || (draft.max_tokens ?? null) !== (seat.default_max_tokens ?? null)
    || (draft.system || "") !== (seat.default_system || "")
    || (seat.supports_temperature && draft.temperature != null);
}

function unsavedIds() {
  return (state.agentDoc?.seats || []).filter(seatDirty).map((s) => s.id);
}

function stageOf(id) {
  return AGENT_STAGES.find((stage) => stage.seats.includes(id)) || { id: "other", label: "Other" };
}

function familyOf(model) {
  const prefix = String(model || "").split("/")[0].toLowerCase();
  const names = {
    openai: "OpenAI", anthropic: "Anthropic", google: "Google",
    "meta-llama": "Meta", mistralai: "Mistral", "x-ai": "xAI",
  };
  if (!prefix) return "Model";
  return names[prefix] || prefix.charAt(0).toUpperCase() + prefix.slice(1);
}

function moneyCost(n) {
  const v = Number(n);
  if (!Number.isFinite(v)) return "\u2014";
  const digits = Math.abs(v) < 1 ? 4 : 2;
  return "$" + v.toLocaleString("en-US", { minimumFractionDigits: digits, maximumFractionDigits: digits });
}

function seatCost(seat, modelId) {
  const row = (state.agentDoc?.models || []).find((m) => m.id === modelId);
  if (!row || seat.est_input_tokens == null || seat.est_output_tokens == null) return null;
  const promptTokens = Number(seat.est_input_tokens);
  const completionTokens = Number(seat.est_output_tokens);
  if (![promptTokens, completionTokens].every(Number.isFinite)) return null;
  if (seat.id === "fm_manager" && row.price_tiers?.length) return null;
  const tier = (row.price_tiers || [])
    .filter((item) => {
      const threshold = Number(item.min_prompt_tokens);
      return Number.isFinite(threshold) && promptTokens >= threshold;
    })
    .sort((left, right) => Number(left.min_prompt_tokens) - Number(right.min_prompt_tokens))
    .at(-1);
  const rawInput = tier?.usd_per_mtok_in == null ? row.usd_per_mtok_in : tier.usd_per_mtok_in;
  const rawOutput = tier?.usd_per_mtok_out == null ? row.usd_per_mtok_out : tier.usd_per_mtok_out;
  if (rawInput == null || rawOutput == null) return null;
  const input = Number(rawInput);
  const output = Number(rawOutput);
  if (!Number.isFinite(input) || !Number.isFinite(output)) return null;
  return promptTokens / 1e6 * input + completionTokens / 1e6 * output;
}

function opusWarn(seat) {
  const model = state.agentDraft[seat.id]?.model || "";
  if (seat.id === "risk_conservative" || seat.id === "fm_conservative") return false;
  return /opus/i.test(model);
}

function visibleStages() {
  const query = state.agentQuery.trim().toLowerCase();
  const known = new Set(AGENT_STAGES.flatMap((stage) => stage.seats));
  const extras = (state.agentDoc?.seats || []).map((s) => s.id).filter((id) => !known.has(id));
  const stages = extras.length ? AGENT_STAGES.concat([{ id: "other", label: "Other", seats: extras }]) : AGENT_STAGES;
  return stages.map((stage) => ({
    ...stage,
    rows: stage.seats.map(seatById).filter(Boolean).filter((seat) => {
      if (state.agentModifiedOnly && !isModified(seat)) return false;
      if (!query) return true;
      const draft = state.agentDraft[seat.id] || {};
      const blob = `${seat.label} ${AGENT_ROLES[seat.id] || ""} ${draft.model || ""} ${stage.label}`.toLowerCase();
      return blob.includes(query);
    }),
  })).filter((stage) => stage.rows.length);
}

function visibleIds() {
  return visibleStages().flatMap((stage) => stage.rows.map((seat) => seat.id));
}

function iconEl(name, cls) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("class", cls);
  svg.setAttribute("aria-hidden", "true");
  const use = document.createElementNS("http://www.w3.org/2000/svg", "use");
  use.setAttribute("href", `${SPRITE}#${name}`);
  svg.append(use);
  return svg;
}

function badge(cls, label, icon) {
  const el = document.createElement("span");
  el.className = `ar-badge ${cls}`;
  if (icon) el.append(iconEl(icon, "ar-icon ar-icon--sm"));
  el.append(document.createTextNode(label));
  return el;
}

function fillStatus(cell, seat) {
  const wrap = document.createElement("div");
  wrap.className = "ar-agent-status";
  if (opusWarn(seat)) wrap.append(badge("ar-badge--warn", "Opus", "triangle-alert"));
  if (isModified(seat)) {
    const mod = badge("ar-badge--info", "Modified");
    mod.prepend(Object.assign(document.createElement("span"), { className: "ar-badge__dot" }));
    wrap.append(mod);
  } else {
    wrap.append(badge("ar-badge--neutral", "Default"));
  }
  cell.replaceChildren(wrap);
}

function modelOptions(select, seat) {
  const draft = state.agentDraft[seat.id];
  const known = state.agentDoc.models || [];
  select.replaceChildren();
  if (draft.model && !known.some((m) => m.id === draft.model)) {
    const custom = document.createElement("option");
    custom.value = draft.model;
    custom.textContent = draft.model;
    select.append(custom);
  }
  known.forEach((model) => {
    const compatibleSeats = model.compatible_seats;
    const issue = modelAssignmentIssue(seat, model.id);
    const incompatible = Array.isArray(compatibleSeats) && !compatibleSeats.includes(seat.id);
    const opt = document.createElement("option");
    opt.value = model.id;
    opt.textContent = (model.label || model.id) + (issue ? " · " + issue.split(".")[0] : incompatible ? " · unavailable for this agent" : "");
    opt.disabled = !!issue || incompatible;
    if (model.id === draft.model) opt.disabled = false;
    select.append(opt);
  });
  select.value = draft.model;
}

function buildRow(seat) {
  const draft = state.agentDraft[seat.id];
  const tr = document.createElement("tr");
  tr.dataset.seat = seat.id;
  tr.tabIndex = -1;
  if (state.agentSelected === seat.id) tr.setAttribute("aria-selected", "true");

  const name = document.createElement("td");
  const nameEl = document.createElement("div");
  nameEl.className = "ar-agent-name";
  nameEl.textContent = seat.label;
  const role = document.createElement("div");
  role.className = "ar-agent-role";
  role.textContent = AGENT_ROLES[seat.id] || seat.group || "";
  name.append(nameEl, role);

  const model = document.createElement("td");
  const modelWrap = document.createElement("div");
  modelWrap.className = "ar-agent-model";
  const fam = document.createElement("span");
  fam.className = "ar-badge ar-badge--neutral";
  fam.dataset.family = "1";
  fam.textContent = familyOf(draft.model);
  const select = document.createElement("select");
  select.className = "ar-select ar-select--sm";
  select.dataset.model = "1";
  select.setAttribute("aria-label", `Model for ${seat.label}`);
  modelOptions(select, seat);
  modelWrap.append(fam, select);
  model.append(modelWrap);

  const effort = document.createElement("td");
  const effortWrap = document.createElement("div");
  effortWrap.className = "ar-agent-effort";
  const effortSelect = document.createElement("select");
  effortSelect.className = "ar-select ar-select--sm";
  effortSelect.dataset.effort = "1";
  effortSelect.setAttribute("aria-label", `Reasoning effort for ${seat.label}`);
  AGENT_EFFORTS.forEach(([value, label]) => {
    const opt = document.createElement("option");
    opt.value = value;
    opt.textContent = label;
    effortSelect.append(opt);
  });
  effortSelect.value = draft.effort || "";
  effortSelect.disabled = !seat.supports_effort;
  if (!seat.supports_effort) {
    effortWrap.dataset.tooltip = "Effort is not sent";
    effortWrap.tabIndex = 0;
  }
  effortWrap.append(effortSelect);
  effort.append(effortWrap);

  const tokens = document.createElement("td");
  tokens.className = "ar-num ar-col-extra";
  const tokenInput = document.createElement("input");
  tokenInput.className = "ar-input ar-input--num ar-input--sm";
  tokenInput.dataset.tokens = "1";
  tokenInput.inputMode = "numeric";
  tokenInput.setAttribute("aria-label", `Max tokens for ${seat.label}`);
  tokenInput.value = draft.max_tokens == null ? "" : String(draft.max_tokens);
  tokenInput.placeholder = "\u2014";
  tokenInput.disabled = !seat.supports_max_tokens;
  if (!seat.supports_max_tokens) {
    tokenInput.dataset.tooltip = "Max tokens are not sent";
    tokenInput.tabIndex = 0;
  }
  tokens.append(tokenInput);

  const cost = document.createElement("td");
  cost.className = "ar-num ar-agent-cost ar-col-extra";
  cost.dataset.cost = "1";
  if (seat.est_cost_note) cost.title = seat.est_cost_note;
  const amount = seatCost(seat, draft.model);
  const costValue = document.createElement("span");
  costValue.textContent = amount == null ? "\u2014" : moneyCost(amount);
  cost.append(costValue);

  const status = document.createElement("td");
  status.dataset.status = "1";
  fillStatus(status, seat);
  tr.append(name, model, effort, tokens, cost, status);
  return tr;
}

function patchRow(id) {
  const seat = seatById(id);
  const tr = document.querySelector(`#agentTable tr[data-seat="${id}"]`);
  if (!seat || !tr) return;
  const draft = state.agentDraft[id];
  tr.toggleAttribute("aria-selected", state.agentSelected === id);
  if (state.agentSelected === id) tr.setAttribute("aria-selected", "true");
  else tr.removeAttribute("aria-selected");
  const fam = tr.querySelector("[data-family]");
  if (fam) fam.textContent = familyOf(draft.model);
  const select = tr.querySelector("[data-model]");
  if (select && document.activeElement !== select) {
    modelOptions(select, seat);
  }
  const effort = tr.querySelector("[data-effort]");
  if (effort && document.activeElement !== effort) {
    effort.value = draft.effort || "";
    effort.disabled = !seat.supports_effort;
  }
  const tokens = tr.querySelector("[data-tokens]");
  if (tokens && document.activeElement !== tokens) {
    tokens.value = draft.max_tokens == null ? "" : String(draft.max_tokens);
    tokens.disabled = !seat.supports_max_tokens;
  }
  const cost = tr.querySelector("[data-cost]");
  if (cost) {
    const amount = seatCost(seat, draft.model);
    const value = cost.querySelector("span");
    if (value) value.textContent = amount == null ? "\u2014" : moneyCost(amount);
  }
  fillStatus(tr.querySelector("[data-status]"), seat);
  syncPanelFields(id);
}

function syncPanelFields(id) {
  if (state.agentSelected !== id || !$("#agentPanelTokens")) return;
  const seat = seatById(id);
  const draft = state.agentDraft[id];
  if (!seat || !draft) return;
  $$("[data-panel-effort]").forEach((btn) => {
    btn.setAttribute("aria-pressed", String((btn.dataset.panelEffort || "") === (draft.effort || "")));
    btn.disabled = !seat.supports_effort;
  });
  const tokens = $("#agentPanelTokens");
  if (tokens && document.activeElement !== tokens) {
    tokens.value = draft.max_tokens == null ? "" : String(draft.max_tokens);
    tokens.disabled = !seat.supports_max_tokens;
  }
  const custom = $("#agentCustomModel");
  if (custom && document.activeElement !== custom) {
    const known = new Set((state.agentDoc.models || []).map((m) => m.id));
    custom.value = known.has(draft.model) ? "" : draft.model;
  }
  const temp = $("#agentPanelTemp");
  if (temp && document.activeElement !== temp) {
    temp.value = draft.temperature == null ? "" : String(draft.temperature);
  }
  const cost = $("#agentPanelCost");
  if (cost) {
    const amount = seatCost(seat, draft.model);
    cost.value = amount == null ? "\u2014" : moneyCost(amount);
  }
  refreshPanelChrome();
}

function renderEmpty(title, text, retry) {
  const tbody = $("#agentTable");
  tbody.replaceChildren();
  const tr = document.createElement("tr");
  const td = document.createElement("td");
  td.colSpan = 6;
  const box = document.createElement("div");
  box.className = "ar-empty ar-agents__empty";
  const icon = document.createElement("div");
  icon.className = "ar-empty__icon";
  icon.append(iconEl(retry ? "circle-x" : "search", "ar-icon ar-icon--lg"));
  const h = document.createElement("p");
  h.className = "ar-empty__title";
  h.textContent = title;
  const p = document.createElement("p");
  p.className = "ar-empty__text";
  p.textContent = text;
  box.append(icon, h, p);
  if (retry) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "ar-btn";
    btn.innerHTML = `${iconSvg("refresh-cw")}<span class="ar-btn__label">Retry</span>`;
    btn.addEventListener("click", () => { state.agentDoc = null; loadAgents(); });
    box.append(btn);
  }
  td.append(box);
  tr.append(td);
  tbody.append(tr);
}

function renderTable() {
  const tbody = $("#agentTable");
  if (!$("#agentTable")) return;
  if (state.agentLoading && !state.agentDoc) {
    tbody.replaceChildren();
    for (let i = 0; i < 8; i += 1) {
      const tr = document.createElement("tr");
      const td = document.createElement("td");
      td.colSpan = 6;
      const bar = document.createElement("span");
      bar.className = "ar-skeleton ar-skeleton--row";
      td.append(bar);
      tr.append(td);
      tbody.append(tr);
    }
    return;
  }
  if (!state.agentDoc) {
    renderEmpty("Agents did not load", state.agentError || "The config could not be read.", true);
    return;
  }
  const stages = visibleStages();
  if (!stages.length) {
    const title = state.agentModifiedOnly ? "No modified agents" : "No agents match";
    const text = state.agentModifiedOnly
      ? "Every visible seat still uses its default model and role text."
      : "Try another name, role, or model id.";
    renderEmpty(title, text, false);
    return;
  }
  tbody.replaceChildren();
  stages.forEach((stage) => {
    const group = document.createElement("tr");
    group.className = "ar-agents__group";
    const cell = document.createElement("td");
    cell.colSpan = 6;
    cell.textContent = stage.label;
    group.append(cell);
    tbody.append(group);
    stage.rows.forEach((seat) => tbody.append(buildRow(seat)));
  });
}

function paintLines(text) {
  const count = Math.max(1, String(text || "").split("\n").length);
  const lines = [];
  for (let i = 1; i <= count; i += 1) lines.push(String(i));
  $("#agentLines").textContent = lines.join("\n");
}

function setAgentTab(name) {
  state.agentTab = name;
  $$("[data-agent-tab]").forEach((btn) => {
    const on = btn.dataset.agentTab === name;
    btn.setAttribute("aria-selected", on ? "true" : "false");
  });
  $("#agentPreview").classList.toggle("hidden", name !== "preview");
  $("#agentEdit").classList.toggle("hidden", name !== "edit");
  $("#agentDiff").classList.toggle("hidden", name !== "diff");
  const seat = seatById(state.agentSelected);
  if (!seat) return;
  const system = state.agentDraft[seat.id]?.system || "";
  if (name === "preview") renderMarkdown($("#agentPreview"), system || "_No role text._");
  if (name === "diff") fillDiff($("#agentDiff"), seat.default_system || "", system);
  if (name === "edit") paintLines(system);
}

function buildPanelMeta(seat) {
  const host = $("#agentPanelMeta");
  host.replaceChildren();
  const draft = state.agentDraft[seat.id];

  const effortField = document.createElement("div");
  effortField.className = "ar-field";
  const effortLabel = document.createElement("span");
  effortLabel.className = "ar-label";
  effortLabel.textContent = "Reasoning effort";
  effortField.classList.add("ar-agents__span-2");
  const seg = document.createElement("div");
  seg.className = "ar-segmented ar-agents__effort";
  seg.setAttribute("role", "group");
  seg.setAttribute("aria-label", "Reasoning effort");
  if (!seat.supports_effort) {
    seg.dataset.tooltip = "Effort is not sent";
    seg.tabIndex = 0;
  }
  AGENT_EFFORTS.forEach(([value, label]) => {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.textContent = label;
    btn.dataset.panelEffort = value;
    btn.setAttribute("aria-pressed", String((draft.effort || "") === value));
    btn.disabled = !seat.supports_effort;
    btn.addEventListener("click", () => {
      state.agentDraft[seat.id].effort = value;
      $$("[data-panel-effort]", seg).forEach((b) => b.setAttribute("aria-pressed", String(b === btn)));
      patchRow(seat.id);
      syncBar();
    });
    seg.append(btn);
  });
  effortField.append(effortLabel, seg);

  const tokenField = document.createElement("div");
  tokenField.className = "ar-field";
  const tokenLabel = document.createElement("label");
  tokenLabel.className = "ar-label";
  tokenLabel.htmlFor = "agentPanelTokens";
  tokenLabel.textContent = "Max tokens";
  const tokenInput = document.createElement("input");
  tokenInput.className = "ar-input ar-input--num";
  tokenInput.id = "agentPanelTokens";
  tokenInput.inputMode = "numeric";
  tokenInput.value = draft.max_tokens == null ? "" : String(draft.max_tokens);
  tokenInput.disabled = !seat.supports_max_tokens;
  tokenInput.addEventListener("input", () => {
    const parsed = parseTokens(tokenInput.value);
    tokenInput.setAttribute("aria-invalid", parsed.ok ? "false" : "true");
    if (!parsed.ok) return;
    state.agentDraft[seat.id].max_tokens = parsed.value == null ? seat.default_max_tokens : parsed.value;
    patchRow(seat.id);
    syncBar();
  });
  tokenField.append(tokenLabel, tokenInput);

  const customField = document.createElement("div");
  customField.className = "ar-field";
  const customLabel = document.createElement("label");
  customLabel.className = "ar-label";
  customLabel.htmlFor = "agentCustomModel";
  customLabel.textContent = "Custom model id";
  const custom = document.createElement("input");
  custom.className = "ar-input ar-input--mono";
  custom.id = "agentCustomModel";
  custom.autocomplete = "off";
  custom.spellcheck = false;
  custom.placeholder = "provider/model";
  const known = new Set((state.agentDoc.models || []).map((m) => m.id));
  custom.value = known.has(draft.model) ? "" : draft.model;
  custom.addEventListener("input", () => {
    const text = custom.value.trim();
    const rowSelect = document.querySelector(`#agentTable tr[data-seat="${seat.id}"] [data-model]`);
    state.agentDraft[seat.id].model = text || rowSelect?.value || seat.model;
    patchRow(seat.id);
    refreshPanelChrome();
    refreshAgentWarnings();
    syncBar();
  });
  customField.append(customLabel, custom);

  const costField = document.createElement("div");
  costField.className = "ar-field";
  const costLabel = document.createElement("label");
  costLabel.className = "ar-label";
  costLabel.htmlFor = "agentPanelCost";
  costLabel.textContent = "Est. cost";
  const costInput = document.createElement("input");
  costInput.className = "ar-input ar-input--mono";
  costInput.id = "agentPanelCost";
  costInput.readOnly = true;
  costInput.tabIndex = -1;
  const amount = seatCost(seat, draft.model);
  costInput.value = amount == null ? "\u2014" : moneyCost(amount);
  costField.append(costLabel, costInput);
  if (seat.est_cost_note) {
    const costNote = document.createElement("p");
    costNote.className = "ar-subtle";
    costNote.textContent = seat.est_cost_note;
    costField.append(costNote);
  }

  host.append(effortField, tokenField);
  if (!seat.supports_temperature) customField.classList.add("ar-agents__span-2");
  host.append(customField);
  if (seat.supports_temperature) {
    const tempField = document.createElement("div");
    tempField.className = "ar-field";
    const tempLabel = document.createElement("label");
    tempLabel.className = "ar-label";
    tempLabel.htmlFor = "agentPanelTemp";
    tempLabel.textContent = "Temperature";
    const temp = document.createElement("input");
    temp.className = "ar-input ar-input--num";
    temp.id = "agentPanelTemp";
    temp.inputMode = "decimal";
    temp.placeholder = "Not sent";
    temp.value = draft.temperature == null ? "" : String(draft.temperature);
    temp.addEventListener("input", () => {
      const parsed = parseTemp(temp.value);
      temp.setAttribute("aria-invalid", parsed.ok ? "false" : "true");
      if (!parsed.ok) return;
      state.agentDraft[seat.id].temperature = parsed.value;
      patchRow(seat.id);
      syncBar();
    });
    tempField.append(tempLabel, temp);
    host.append(tempField);
  }
  host.append(costField);
}

function parseTokens(value) {
  const text = String(value || "").trim();
  if (!text) return { ok: true, value: null };
  if (!/^\d+$/.test(text)) return { ok: false };
  const number = Number(text);
  if (number < 1 || number > 200000) return { ok: false };
  return { ok: true, value: number };
}

function parseTemp(value) {
  const text = String(value || "").trim();
  if (!text) return { ok: true, value: null };
  const number = Number(text);
  if (!Number.isFinite(number) || number < 0 || number > 2) return { ok: false };
  return { ok: true, value: number };
}

function refreshPanelChrome() {
  const seat = seatById(state.agentSelected);
  if (!seat) return;
  const draft = state.agentDraft[seat.id];
  $("#agentPanelName").textContent = seat.label;
  $("#agentPanelStage").textContent = stageOf(seat.id).label;
  const chip = $("#agentPanelChip");
  chip.textContent = `${familyOf(draft.model)} \u00b7 ${draft.model}`;
  const note = $("#agentLockNote");
  if (opusWarn(seat)) {
    note.classList.remove("hidden");
    note.textContent = `${seat.label} uses ${draft.model}. Opus on this seat is allowed and is not blocked.`;
  } else {
    note.classList.add("hidden");
    note.textContent = "";
  }
}

function refreshPanel(opts = {}) {
  const seat = seatById(state.agentSelected);
  if (!seat) return;
  refreshPanelChrome();
  const system = state.agentDraft[seat.id].system || "";
  const area = $("#agentPrompt");
  if (opts.forceText || document.activeElement !== area) area.value = system;
  paintLines(area.value);
  setAgentTab(state.agentTab || "preview");
  syncBar();
}

function hidePanel() {
  state.agentSelected = null;
  $("#agentPanel").classList.add("hidden");
  $("#agentPanel").setAttribute("aria-hidden", "true");
  $("#tab-settings").classList.remove("is-panel");
  $$("#agentTable tr[data-seat]").forEach((tr) => tr.removeAttribute("aria-selected"));
  syncBar();
}

function selectAgent(id) {
  if (!seatById(id)) return;
  state.agentSelected = id;
  $("#agentPanel").classList.remove("hidden");
  $("#agentPanel").setAttribute("aria-hidden", "false");
  $("#tab-settings").classList.add("is-panel");
  $$("#agentTable tr[data-seat]").forEach((tr) => {
    if (tr.dataset.seat === id) tr.setAttribute("aria-selected", "true");
    else tr.removeAttribute("aria-selected");
  });
  buildPanelMeta(seatById(id));
  refreshPanel({ forceText: true });
  const row = document.querySelector(`#agentTable tr[data-seat="${id}"]`);
  if (row) row.scrollIntoView({ block: "nearest" });
}

function requestClosePanel() {
  const seat = seatById(state.agentSelected);
  if (!seat) return;
  if (seatDirty(seat)) {
    state.agentCloseMode = "panel";
    $("#agentCloseTitle").textContent = "Close this agent?";
    $("#agentCloseText").textContent = `${seat.label} has unsaved changes. Discard them, or keep them in the table until you save.`;
    $("#agentCloseModal").showModal();
    return;
  }
  hidePanel();
}

function revertSeat(id) {
  const seat = seatById(id);
  if (!seat) return;
  state.agentDraft[id] = draftFrom(seat);
}

function revertAll() {
  (state.agentDoc?.seats || []).forEach((seat) => revertSeat(seat.id));
}

function syncBar() {
  const count = unsavedIds().length;
  const invalid = invalidModelDrafts();
  const open = !!state.agentSelected && !$("#agentPanel").classList.contains("hidden");
  $("#agentDirtyCount").textContent = invalid.length
    ? `${count} unsaved change${count === 1 ? "" : "s"} · choose a saved model before saving`
    : count === 0
    ? "No unsaved changes"
    : `${count} unsaved change${count === 1 ? "" : "s"}`;
  $("#agentDiscard").disabled = count === 0;
  $("#agentSaveAll").disabled = count === 0 || invalid.length > 0;
  $("#agentSave").disabled = count === 0 || invalid.length > 0;
  $("#agentSaveAll").className = open ? "ar-btn" : "ar-btn ar-btn--primary";
  const seat = seatById(state.agentSelected);
  $("#agentSeatDirty").classList.toggle("hidden", !(seat && seatDirty(seat)));
}

function refreshAgentWarnings() {
  const warnings = [];
  (state.agentDoc?.seats || []).forEach((seat) => {
    const model = state.agentDraft[seat.id]?.model || "";
    if (opusWarn(seat)) {
      warnings.push(`${seat.label} uses ${model}. Opus on this seat is allowed and is not blocked.`);
    }
  });
  $("#agentWarn").classList.toggle("hidden", warnings.length === 0);
  $("#agentWarnText").textContent = warnings.join(" ");
}

function renderAgents() {
  const doc = state.agentDoc;
  $("#agentPricing").textContent = doc?.pricing_note || "";
  const err = $("#agentError");
  err.classList.toggle("hidden", !state.agentError);
  $("#agentErrorText").textContent = state.agentError || "";
  const invalidModels = invalidModelDrafts();
  const modelConflict = $("#agentModelConflict");
  modelConflict.classList.toggle("hidden", invalidModels.length === 0);
  modelConflict.textContent = invalidModels.map((seat) => {
    const issue = modelAssignmentIssue(seat, state.agentDraft[seat.id].model);
    return `${seat.label}: ${issue}`;
  }).join(" ");
  renderTable();
  refreshAgentWarnings();
  if (state.agentSelected && seatById(state.agentSelected)) {
    buildPanelMeta(seatById(state.agentSelected));
    refreshPanel();
  } else if (state.agentSelected) hidePanel();
  syncBar();
}

async function loadAgents() {
  if (unsavedIds().length) return;
  state.agentError = "";
  const loadGeneration = (state.agentLoadGeneration || 0) + 1;
  state.agentLoadGeneration = loadGeneration;
  if (!state.agentDoc) {
    state.agentLoading = true;
    renderAgents();
  }
  try {
    const payload = await api("/api/agents");
    if (loadGeneration !== state.agentLoadGeneration) return;
    if (unsavedIds().length) {
      const savedRows = (state.agentDoc?.models || []).filter((row) => row.saved);
      const incomingRows = payload.models || [];
      const preserved = new Map(savedRows.map((row) => [row.id, row]));
      incomingRows.forEach((row) => preserved.set(row.id, row));
      state.agentDoc.models = [...preserved.values()];
      state.agentDoc.saved_models = payload.saved_models || [];
      state.agentDoc.catalog = payload.catalog || null;
      renderAgents();
      return;
    }
    applyServer(payload);
    state.agentLoading = false;
    renderAgents();
  } catch (e) {
    if (loadGeneration !== state.agentLoadGeneration) return;
    state.agentLoading = false;
    state.agentError = e.message || "Could not load agents";
    renderAgents();
  }
}

function collectAgents() {
  const seats = {};
  (state.agentDoc.seats || []).forEach((seat) => {
    const draft = state.agentDraft[seat.id];
    const model = (draft.model || "").trim() || seat.model;
    seats[seat.id] = {
      model,
      effort: draft.effort || null,
      temperature: seat.supports_temperature ? draft.temperature : null,
      max_tokens: draft.max_tokens,
      system: draft.system || "",
    };
  });
  return { seats, unlock: [] };
}

async function persistAgents() {
  let doc;
  const submitted = collectAgents();
  const draftAtSubmit = JSON.parse(JSON.stringify(state.agentDraft));
  state.agentLoadGeneration = (state.agentLoadGeneration || 0) + 1;
  try {
    doc = await api("/api/agents", { method: "PUT", body: JSON.stringify(submitted) });
  } catch (error) {
    await loadModelCatalog(state.modelQuery).catch(() => {});
    throw error;
  }
  const editedDuringSave = {};
  Object.entries(state.agentDraft).forEach(([seatId, current]) => {
    const before = draftAtSubmit[seatId];
    if (!before) return;
    const changed = Object.keys(current).filter((key) => JSON.stringify(current[key]) !== JSON.stringify(before[key]));
    if (changed.length) editedDuringSave[seatId] = Object.fromEntries(changed.map((key) => [key, current[key]]));
  });
  applyServer(doc);
  Object.entries(editedDuringSave).forEach(([seatId, changes]) => {
    if (state.agentDraft[seatId]) Object.assign(state.agentDraft[seatId], changes);
  });
  renderAgents();
  const warns = doc.warnings || [];
  showToast(warns.length ? `Saved. ${warns.length} Opus warning${warns.length === 1 ? "" : "s"}.` : "Agent config saved.", warns.length ? "warn" : "ok");
}

function requestSave() {
  if (!unsavedIds().length) return;
  const invalid = invalidModelDrafts();
  if (invalid.length) {
    showToast(`${invalid[0].label}: ${modelAssignmentIssue(invalid[0], state.agentDraft[invalid[0].id].model)}`, "danger");
    return;
  }
  state.pendingRun = null;
  state.pendingTheme = null;
  state.pendingRemove = null;
  state.pendingAgentSave = true;
  $("#confirmText").textContent = "Save these models and role prompts? The next fund-manager, theme-scout, and per-ticker run reads them. Nothing is called now.";
  openConfirm();
}

$("#agentTable").addEventListener("click", (e) => {
  if (e.target.closest("input, select, button, textarea, a, label")) return;
  const tr = e.target.closest("tr[data-seat]");
  if (tr) selectAgent(tr.dataset.seat);
});

$("#agentTable").addEventListener("change", (e) => {
  const tr = e.target.closest("tr[data-seat]");
  if (!tr) return;
  const draft = state.agentDraft[tr.dataset.seat];
  if (!draft) return;
  if (e.target.matches("[data-model]")) draft.model = e.target.value;
  if (e.target.matches("[data-effort]")) draft.effort = e.target.value;
  patchRow(tr.dataset.seat);
  refreshAgentWarnings();
  syncBar();
});

$("#agentTable").addEventListener("input", (e) => {
  if (!e.target.matches("[data-tokens]")) return;
  const tr = e.target.closest("tr[data-seat]");
  const seat = seatById(tr?.dataset.seat);
  if (!seat) return;
  const parsed = parseTokens(e.target.value);
  e.target.setAttribute("aria-invalid", parsed.ok ? "false" : "true");
  if (!parsed.ok) return;
  state.agentDraft[seat.id].max_tokens = parsed.value == null ? seat.default_max_tokens : parsed.value;
  patchRow(seat.id);
  syncBar();
});

$("#agentSearch").addEventListener("input", () => {
  state.agentQuery = $("#agentSearch").value;
  renderTable();
});

$("#agentModifiedOnly").addEventListener("change", () => {
  state.agentModifiedOnly = $("#agentModifiedOnly").checked;
  renderTable();
});

$$("[data-agent-tab]").forEach((btn) => {
  btn.addEventListener("click", () => setAgentTab(btn.dataset.agentTab));
});

$("#agentPrompt").addEventListener("input", () => {
  const seat = seatById(state.agentSelected);
  if (!seat) return;
  state.agentDraft[seat.id].system = $("#agentPrompt").value;
  paintLines($("#agentPrompt").value);
  if (state.agentTab === "preview") renderMarkdown($("#agentPreview"), $("#agentPrompt").value || "_No role text._");
  if (state.agentTab === "diff") fillDiff($("#agentDiff"), seat.default_system || "", $("#agentPrompt").value);
  patchRow(seat.id);
  syncBar();
});

$("#agentPrompt").addEventListener("scroll", () => {
  $("#agentLines").scrollTop = $("#agentPrompt").scrollTop;
});

$("#agentReset").addEventListener("click", () => {
  const seat = seatById(state.agentSelected);
  if (!seat) return;
  state.agentDraft[seat.id].system = seat.default_system || "";
  refreshPanel({ forceText: true });
  patchRow(seat.id);
  syncBar();
});

$("#agentSave").addEventListener("click", requestSave);
$("#agentSaveAll").addEventListener("click", requestSave);
$("#agentPanelClose").addEventListener("click", requestClosePanel);
$("#agentBackdrop").addEventListener("click", requestClosePanel);

$("#agentDiscard").addEventListener("click", () => {
  const count = unsavedIds().length;
  if (!count) return;
  state.agentCloseMode = "all";
  $("#agentCloseTitle").textContent = "Discard unsaved edits?";
  $("#agentCloseText").textContent = `Discard ${count} unsaved change${count === 1 ? "" : "s"}? The table returns to the last save.`;
  $("#agentCloseModal").showModal();
});

$("#agentCloseKeep").addEventListener("click", () => {
  const mode = state.agentCloseMode;
  $("#agentCloseModal").close();
  state.agentCloseMode = null;
  if (mode === "panel") hidePanel();
});

$("#agentCloseDiscard").addEventListener("click", () => {
  const mode = state.agentCloseMode;
  const selected = state.agentSelected;
  $("#agentCloseModal").close();
  state.agentCloseMode = null;
  if (mode === "panel" && selected) revertSeat(selected);
  if (mode === "all") revertAll();
  hidePanel();
  renderAgents();
});

$("#agentResize").addEventListener("pointerdown", (e) => {
  if (window.innerWidth <= 1100) return;
  e.preventDefault();
  const body = $(".ar-agents__body");
  const panel = $("#agentPanel");
  const move = (ev) => {
    const rect = body.getBoundingClientRect();
    const pct = Math.min(56, Math.max(28, ((rect.right - ev.clientX) / rect.width) * 100));
    panel.style.width = `${pct}%`;
    panel.style.flexBasis = `${pct}%`;
  };
  const up = () => {
    window.removeEventListener("pointermove", move);
    window.removeEventListener("pointerup", up);
  };
  window.addEventListener("pointermove", move);
  window.addEventListener("pointerup", up);
});

document.addEventListener("keydown", (e) => {
  if (state.tab !== "settings" || state.settingsSection !== "agents") return;
  if (document.querySelector("dialog[open]")) return;
  if (e.key === "Escape" && state.agentSelected) {
    e.preventDefault();
    requestClosePanel();
    return;
  }
  if (e.key !== "ArrowDown" && e.key !== "ArrowUp") return;
  const tag = document.activeElement?.tagName || "";
  if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || document.activeElement?.isContentEditable) return;
  const ids = visibleIds();
  if (!ids.length) return;
  e.preventDefault();
  let index = ids.indexOf(state.agentSelected);
  if (e.key === "ArrowDown") index = index < 0 ? 0 : Math.min(ids.length - 1, index + 1);
  else index = index < 0 ? ids.length - 1 : Math.max(0, index - 1);
  selectAgent(ids[index]);
});

/* ---------- boot ---------- */
(async function boot() {
  syncChromeToggles();
  const initialPage = pageForPath(location.pathname);
  if (initialPage === "settings") state.settingsSection = sectionForPath(location.pathname);
  state.tab = initialPage;
  $$("#nav .ar-tab").forEach((link) => {
    if (link.dataset.tab === initialPage) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  });
  $$(".ar-page").forEach((page) => page.classList.toggle("hidden", page.id !== `tab-${initialPage}`));
  if (initialPage === "settings") setSettingsSection(state.settingsSection);
  sessionReady = (async () => {
    try {
      const res = await fetch("/api/session");
      if (res.ok) state.token = (await res.json()).token;
    } catch (_) { /* protected calls report the unavailable session */ }
  })();
  const healthReady = loadHealth();
  await setTab(initialPage, { history: false });
  await healthReady;
})();
