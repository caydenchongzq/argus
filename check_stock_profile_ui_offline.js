// Render Stock Profile snapshots with the browser renderer and a minimal DOM.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");

const source = fs.readFileSync("static/app.js", "utf8");
const between = (start, end) => {
  const first = source.indexOf(start);
  const last = source.indexOf(end, first);
  assert.ok(first >= 0 && last > first, `could not find ${start}`);
  return source.slice(first, last);
};

const elements = new Map();
function element(selector) {
  if (!elements.has(selector)) {
    elements.set(selector, {
      innerHTML: "", value: "", disabled: false, dataset: {}, hidden: false,
      classList: { toggle() {} }, setAttribute() {},
    });
  }
  return elements.get(selector);
}

const context = {
  state: { stockProfileLoading: false, stockProfileTicker: "ACME", stockProfileTab: "overview" },
  $: element,
  $$: () => [],
  esc: (value) => String(value ?? "").replace(/[&<>"']/g, (character) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  })[character]),
  profileDate: (value) => value ? String(value).slice(0, 10) : "—",
  renderProfileFinancials() {},
  updateStockProfileWatchlistSelection() {},
  setStockProfileTab() {},
};

const functions = [
  between("function normalizeStockProfileTicker(", "function profileNumber("),
  between("function profileNumber(", "function profileSourceName("),
  between("function profileSourceName(", "function profileMetric("),
  between("function profileMetric(", "function profileScoreMarkup("),
  between("function profileScoreMarkup(", "function profileCriteriaMarkup("),
  between("function profileCriteriaMarkup(", "function renderStockProfile("),
  between("function renderStockProfile()", "function updateStockProfileWatchlistSelection()"),
].join("\n");
vm.runInNewContext(`${functions}\nglobalThis.render = renderStockProfile; globalThis.criteria = profileCriteriaMarkup; globalThis.factEvidence = profileFactEvidence;`, context);

function makeScore(track, verdict) {
  const automated = track === "growth"
    ? ["G2", "G3", "G6", "G9", "G11", "G12", "G16", "G19"]
    : ["D2", "D3", "D4", "D5", "D6", "D7", "D8", "D10", "D11", "D12"];
  const judgement = track === "growth" ? ["G1", "G4", "G13", "G14", "G15", "G17", "G18"] : ["D1", "D9"];
  const peers = track === "growth" ? ["G5", "G7", "G8", "G10"] : [];
  const criteria = [...automated.map((id, index) => ({
    id, name: `Check ${id}`, rule: "Calculated from public data",
    status: index < 5 ? "pass" : "fail",
    reason: index === 0 ? "Value cleared the threshold" : "Measured against the stated rule",
    reason_category: null, value: index === 0 ? 0.12 : 0.08,
    unit: "ratio", periods: [], source: "yfinance",
  })), ...judgement.map((id) => ({
    id, name: `Check ${id}`, rule: "Requires analyst judgement", status: "not_counted",
    reason: "Requires analyst judgement", reason_category: "judgement", value: null,
    unit: null, periods: [], source: null,
  })), ...peers.map((id) => ({
    id, name: `Check ${id}`, rule: "Peer comparison is not included", status: "not_counted",
    reason: "Peer comparison is not included", reason_category: "peer", value: null,
    unit: null, periods: [], source: null,
  }))];
  const applicable = automated.length;
  const evaluable = track === "growth" ? 7 : 8;
  return {
    criteria, passed: 5, evaluable, applicable, ratio: 5 / evaluable,
    coverage: evaluable / applicable, threshold: track === "dividend" ? 7 / 12 : 13 / 19,
    verdict, label: "Automated screen, not a buy signal",
  };
}

function render(profile) {
  context.state.stockProfile = profile;
  context.state.stockProfileTicker = profile.ticker;
  context.state.stockProfileLoading = false;
  vm.runInNewContext("render()", context);
  return Object.fromEntries([...elements].map(([selector, item]) => [selector, item.innerHTML]));
}

const base = {
  schema_version: 2, ticker: "ACME", refreshed_at: "2026-12-06T00:00:00Z",
  company: { name: "Acme", exchange: "NASDAQ", currency: "USD", quote_type: "EQUITY", eligible: true, multi_class: false },
  quote: { price: 50, currency: "USD", as_of: "2026-12-05" }, annual_facts: {},
  sources: [], metrics: { market_cap: 250000000000 },
  scores: { growth: makeScore("growth", "Good"), dividend: makeScore("dividend", "Below target") },
  status: "scored", status_reason: "",
};

let markup = render(base);
assert.match(markup["#stockProfilePanel-overview"], /Good/);
assert.match(markup["#stockProfilePanel-overview"], /71\.4% of evaluable checks · 68\.4% pass target/);
assert.match(markup["#stockProfilePanel-overview"], /Coverage 7\/8 \(87\.5%\) · 80% minimum/);
assert.match(markup["#stockProfilePanel-overview"], /58\.3% pass target/);
assert.match(markup["#stockProfilePanel-overview"], /Coverage 8\/10 \(80\.0%\) · 80% minimum/);
assert.match(markup["#stockProfilePanel-overview"], /250,000,000,000/);
assert.match(markup["#stockProfilePanel-overview"], /Automated screen, not a buy signal/);
assert.match(markup["#stockProfilePanel-growth"], /Calculated from public data/);
assert.match(markup["#stockProfilePanel-growth"], /G1 Check G1/);
assert.match(markup["#stockProfilePanel-growth"], /Not scored · your judgement/);
assert.match(markup["#stockProfilePanel-growth"], /Yahoo Finance/);
assert.match(markup["#stockProfilePanel-dividend"], /Below target/);

markup = render({ ...base, metrics: { market_cap: { value: 125000000000, currency: "USD", source: "yfinance" } } });
assert.match(markup["#stockProfilePanel-overview"], /125,000,000,000 USD/);

markup = render({ ...base, ticker: "SPY", status: "out_of_scope", status_reason: "ETF instruments are outside scope", company: { ...base.company, eligible: false, quote_type: "ETF", scope_message: "ETF instruments are outside scope" } });
assert.match(markup["#stockProfilePanel-overview"], /ETF instruments are outside scope/);
assert.doesNotMatch(markup["#stockProfilePanel-overview"], /Insufficient evidence/);

markup = render({ ...base, ticker: "ASML", status: "insufficient_data", status_reason: "Statements are reported in EUR", company: { ...base.company, eligible: false, currency: "EUR" } });
assert.match(markup["#stockProfilePanel-overview"], /Statements are reported in EUR/);
assert.match(source, /insufficient-data result/);

markup = render({ ...base, status: "insufficient_data", status_reason: "Coverage is below 80%", company: base.company,
  scores: { ...base.scores, growth: { ...base.scores.growth, verdict: "Insufficient data", evaluable: 6, coverage: 0.75 } } });
assert.match(markup["#stockProfilePanel-overview"], /Coverage is below 80%/);
assert.match(markup["#stockProfilePanel-overview"], /Insufficient data/);
assert.match(markup["#stockProfilePanel-growth"], /Check G2/);
assert.match(markup["#stockProfilePanel-growth"], /80% minimum/);
const malformedPeriods = vm.runInNewContext('criteria({ criteria: [{ id: "G2", status: "pass", periods: {}, source: null }] })', context);
assert.match(malformedPeriods, /<small>G2<\/small>/);

const v2Evidence = vm.runInNewContext('factEvidence({ fiscal_year: 2025, period_end: "2025-12-31", source: "yfinance" })', context);
assert.match(v2Evidence, /FY2025/);
assert.match(v2Evidence, /Yahoo Finance/);
assert.doesNotMatch(v2Evidence, /filed —|SEC filing/);
assert.match(vm.runInNewContext('factEvidence({ fiscal_year: 2025, period_end: "2025-12-31", source: "sec", source_url: "https://www.sec.gov/Archives/edgar/data/" })', context), /EDGAR filings/);

const legacy = {
  ...base, schema_version: 1, status: "partial", ticker: "OLD",
  company: { ...base.company, eligible: false, scope_message: "Only verified US listings are supported" }, scores: {
    growth: { supported: 1, refuted: 0, unresolved: 18, denominator: 19, assessed: 1, score: 10, target: 13 },
    dividend: { supported: 1, refuted: 0, unresolved: 11, denominator: 12, assessed: 1, score: 10, target: 7 },
  },
};
markup = render(legacy);
assert.match(markup["#stockProfilePanel-overview"], /earlier format/);
assert.match(markup["#stockProfilePanel-overview"], /Only verified US listings are supported/);
assert.match(source, /Refresh to see the automated screen/);

assert.equal(vm.runInNewContext('normalizeStockProfileTicker("brk.b")', context), "BRK-B");
assert.doesNotMatch(source, /incomplete source coverage/);
assert.match(source, /Automated screen refreshed for/);
assert.doesNotMatch(source, /`Profile refreshed for \$\{selectedTicker\}/);
assert.match(source, /status === "out_of_scope" \? `Scope result recorded/);
console.log("Stock Profile UI fixture checks passed.");
