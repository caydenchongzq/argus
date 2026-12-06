// Exercise the same pure renderer used by the Fund Manager table, without a DOM
// or broker/model access.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
require("./static/formatters.js");
require("./static/fund-trade-render.js");

const render = globalThis.argusRenderFundTrades;
assert.equal(typeof render, "function");
const sortValue = globalThis.argusFundTradeSortValue;
assert.equal(typeof sortValue, "function");
assert.equal(sortValue({ requested_shares: 0, shares: 8 }, "requested"), 0);
assert.equal(sortValue({ proposed_shares: "2.5" }, "requested"), 2.5);
assert.equal(sortValue({ calc_price: null, est_price: 11 }, "price"), 11);
assert.equal(sortValue({ cash_delta_usd: -3 }, "cash"), -3);
assert.equal(sortValue({ cash_delta_usd: "not available" }, "cash"), null);
assert.equal(sortValue({ status: " Accepted " }, "status"), "Accepted");
assert.equal(sortValue({ account: "Trading" }, "account"), "Trading");
assert.equal(sortValue({ ticker: "   " }, "ticker"), null);
const format = {
  esc: (value) => String(value ?? "").replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  })[c]),
  qty: globalThis.argusFormatters.quantity,
  price: (value) => value == null ? "—" : `$${Number(value).toFixed(2)}`,
  moneyLevel: globalThis.argusFormatters.moneyLevel,
  actionClass: (value) => String(value || "").toLowerCase().includes("sell") ? "ar-loss" : "ar-gain",
  ratingMarkup: (value) => value ? `<span>${String(value)}</span>` : "—",
};

const rows = render([
  { status: "accepted", account_label: "Tiger · One", ticker: "AAA", action: "buy", requested_shares: 10, effective_shares: 10, calc_price: 100, fee_usd: 3, cash_delta_usd: -1003, reason: "Within policy", rationale: "Accepted" },
  { status: "adjusted", account_label: "Moomoo SG", ticker: "BBB", action: "sell", requested_shares: 10, effective_shares: 15, calc_price: 100, fee_usd: 3, cash_delta_usd: 1497, reason: "Full exit to avoid small residual", availability_caveat: "All available shares", rationale: "Adjusted" },
  { status: "rejected", account_label: "Moomoo SG", ticker: "CCC", action: "buy", requested_shares: 4, effective_shares: 0, calc_price: 250, fee_usd: 0, cash_delta_usd: 0, reason: "USD cash unknown", rationale: "Rejected" },
], format);
assert.match(rows, /accepted/);
assert.match(rows, /adjusted/);
assert.match(rows, /rejected/);
assert.match(rows, /Tiger · One/);
assert.match(rows, /10<\/td>/);
assert.match(rows, /15<\/td>/);
assert.match(rows, /\$3\.00/);
assert.match(rows, /−\$1,003\.00/);
assert.match(rows, /USD cash unknown/);
assert.match(rows, /All available shares/);

const allRejected = render([
  { status: "rejected", ticker: "BAD", action: "buy", requested_shares: 1, effective_shares: 0, fee_usd: 0, cash_delta_usd: 0, reason: "<script>alert(1)</script>" },
], format);
assert.match(allRejected, /&lt;script&gt;alert\(1\)&lt;\/script&gt;/);
assert.doesNotMatch(allRejected, /<script>/);
assert.match(render([], format), /No trades in this run/);
const fractionalExits = render([
  { status: "adjusted", ticker: "F1", action: "sell", requested_shares: 0.00001, effective_shares: 0.00005 },
], format);
assert.match(fractionalExits, /0\.00001<\/td>/);
assert.match(fractionalExits, /0\.00005<\/td>/);

// Reports created before validation have only the original fields. Null fields
// remain unavailable instead of becoming zero, and their text is escaped.
const legacy = render([{ ticker: "OLD", action: "hold", shares: 2, rationale: "<legacy>" }], format);
assert.match(legacy, /<td>—<\/td>/);
assert.match(legacy, /<td class="ar-num">2<\/td>/);
assert.match(legacy, /&lt;legacy&gt;/);
assert.match(legacy, /<td class="ar-num">—<\/td>/);

const contract = render([
  { status: "deferred", account_id: "A1", ticker: "AAA", action: "buy", requested_shares: 8,
    target_shares: 20, effective_shares: 0, execution_intent: "deferred", review_horizon: "6 months",
    reason: "Deferred this review", condition: "Close above $100", change_reason: "Wait for evidence",
    sizing_rationale: "Build toward target. ".repeat(10) + "<full rationale>" },
], format);
assert.match(contract, /deferred/);
assert.match(contract, /20<\/td>/);
assert.match(contract, /6 months/);
assert.match(contract, /<summary><span>Close above \$100<\/span><\/summary>/);
assert.match(contract, /<strong>Reason:<\/strong> Deferred this review/);
assert.match(contract, /<strong>Change reason:<\/strong> Wait for evidence/);
assert.match(contract, /<strong>Rationale:<\/strong> Build toward target[^<]+&lt;full rationale&gt;/);
assert.doesNotMatch(contract, /<details[^>]*\bopen\b/);
assert.match(rows, /class="ar-trade-note-cell ar-subtle">Within policy<\/td>/);

const app = fs.readFileSync("static/app.js", "utf8");
const policySummary = globalThis.argusRenderTradePolicy({
  fee_per_order_usd: 5, min_buy_notional_usd: 2000, min_residual_notional_usd: 1500,
}, format);
assert.match(policySummary, /\$5\.00 per order/);
assert.match(policySummary, /minimum buy \$2,000\.00/);
assert.match(policySummary, /residual guideline \$1,500\.00/);
assert.equal(globalThis.argusRenderTradePolicy(null, format), "");
assert.match(app, /argusRenderTradePolicy\(data\.trade_policy/);
assert.match(app, /data\.validated_trades \|\| data\.trades \|\| \[\]/);
assert.match(app, /loadFundTradeRows\(trades\)/);
assert.match(app, /review_outcome === "incomplete"/);
assert.match(app, /fmUnvalidatedCard/);
const rawStart = app.indexOf("function renderUnvalidatedOutputs(");
const rawEnd = app.indexOf("async function exportReportPdf", rawStart);
assert.ok(rawStart >= 0 && rawEnd > rawStart, "unvalidated output should use a dedicated safe renderer");
const rawFixture = { sanitizedBeforeReturn: false };
vm.runInNewContext(`${app.slice(rawStart, rawEnd)}\nglobalThis.result = renderUnvalidatedOutputs([{ label: "model", mode: "text", content: "raw" }], { esc: String, marked: { parse: () => "<img src=x onerror=alert(1)><script>alert(2)</script><p>safe</p>" }, DOMPurify: { sanitize(html) { globalThis.sanitizedBeforeReturn = true; return html.replace(/<script>[\\s\\S]*?<\\/script>/gi, "").replace(/ onerror=[^ >]*/gi, ""); } } });`, rawFixture);
assert.equal(rawFixture.sanitizedBeforeReturn, true);
assert.doesNotMatch(rawFixture.result, /<script|onerror=/i, "raw model HTML must be sanitized before insertion");
assert.match(rawFixture.result, /<p>safe<\/p>/);
assert.match(app, /renderUnvalidatedOutputs\(rawOutputs, \{ esc, marked, DOMPurify \}\)/);
assert.match(app, /unvalidated_outputs/);
assert.match(app, /raw model output|raw model output/i);
assert.match(app, /argusRenderFundContext\(/);
assert.match(app, /argusFundTradeSortValue\(left\.trade, key\)/);
assert.match(app, /No trades match these filters/);
assert.match(app, /fmTradeReset/);
assert.match(app, /aria-sort/);
for (const key of ["status", "account", "ticker", "action", "requested", "target", "effective", "intent", "price", "fee", "cash"]) {
  assert.match(fs.readFileSync("static/index.html", "utf8"), new RegExp(`data-fm-sort="${key}"`));
}
assert.match(fs.readFileSync("static/index.html", "utf8"), /Cash effect<span aria-hidden="true"><\/span>/);
const fundContext = globalThis.argusRenderFundContext({
  baseline_status: "matched", prior_run_id: "2026-11-14/run-1", prior_report_date: "2026-11-14",
  prior_decision_summary: "<earlier rationale>", prior_cash_decision: { target_cash_pct: 10 },
  prior_objections: ["wait for earnings"], prior_changes_vs_draft: ["reduced first tranche"],
  comparisons: [{ account_id: "A1", ticker: "AAA", observed_shares: 5, prior_observed_shares: 4,
    quantity_change: 1, prior_proposed_shares: 2, prior_intent: "current", execution_attribution: "unknown",
    current_research_status: "fresh" }],
}, [{ ticker: "BBB", disposition: "reviewed", research_status: "legacy", source_profile: "unknown",
  evidence_date: "2026-11-14", rationale: "<legacy>" }], [{ account_id: "A1", ticker: "AAA", observed_shares: 5,
  hypothetical_after_shares: 6, target_shares: 8, target_gap_shares: 2, position_status: "partial",
  validation_status: "accepted" }], { esc: format.esc });
assert.match(fundContext, /Previously observed/);
assert.match(fundContext, /&lt;earlier rationale&gt;/);
assert.match(fundContext, /wait for earnings/);
assert.match(fundContext, /reduced first tranche/);
assert.match(fundContext, /unknown/);
assert.match(fundContext, /&lt;legacy&gt;/);
assert.doesNotMatch(fundContext, /<legacy>/);
assert.match(fundContext, /Hypothetical after/);
assert.match(fundContext, /legacy/);
const html = fs.readFileSync("static/index.html", "utf8");
assert.match(html, /styles\.css\?v=trade-table-1/);
assert.match(html, /fund-trade-render\.js\?v=trade-table-1/);
assert.match(html, /app\.js\?v=trade-table-1/);

console.log("argus fund manager UI offline check: ok (statuses, explicit empty, legacy, nulls, escaped text)");
