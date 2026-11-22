#!/usr/bin/env python3
"""Exercise report browsing and real PDF exports against isolated Argus data."""
from __future__ import annotations

import json
import os
import socket
import subprocess
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.request import urlopen

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[4]
NEW = "AAA_20261121_120000"
OLD = "AAA_20261120_120000"
UNKNOWN = "BBB_20261119_120000"
EXPLICIT = "CCC_20261118_120000"
STOCK = """# Trading Analysis Report: AAA

- Analysis date: 2026-11-21

## I. Analyst Team Reports

### Market Analyst

## Summary table

| Metric | Value |
| --- | --- |
| Close | 100 |

## Summary

Nested analyst recap.

```text
## III. Instrument Hypothesis
```

<script>window.reportFixtureExecuted = true</script>

## II. Instrument Research Debate

Evidence from both sides.

## III. Instrument Hypothesis

Observed breakout level.

## IV. Instrument Risk Review

Liquidity concern.

## V. Instrument Research Brief

### Portfolio Manager

**Instrument Outlook**: neutral

**Thesis**: Recurring revenue supports the thesis.

Upcoming renewal rates will test that thesis.

**Counter Thesis**: Recent margins weakened.
"""
LEGACY = """# Trading Analysis Report

## I. Analyst Team Reports

### Market Analyst

## Summary table

Analyst-only recap.

## V. Portfolio Manager Decision

Legacy decision narrative.
"""
FUND = """# Fund Manager Report

## Verdict - Final

Historical portfolio review.

## Portfolio risk committee debate

Committee liquidity challenge.

## Instrument research coverage

Research coverage marker.

## Appendix A - Portfolio snapshot

Historical appendix marker.
"""
LATEST_FUND = "2026-11-21/120000_a"
OLD_FUND = "2026-11-20/120000_b"
INCOMPLETE = "2026-11-19/120000_c"
SNAPSHOT = "2026-11-18/120000_d"
RAW = "## Key risks\n\nRaw fixture response.\n\n## Appendix A - Portfolio snapshot\n\nRaw fake appendix."


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(value if isinstance(value, str) else json.dumps(value), encoding="utf-8")


@contextmanager
def fixture_server(folder):
    actual_addons = Path(os.environ.get("TRADINGAGENTS_ROOT", ROOT.parent / "TradingAgents")) / "addons"
    for name in ("agent_config.py", "model_inventory.py"):
        (folder / "addons").mkdir(exist_ok=True)
        (folder / "addons" / name).symlink_to(actual_addons / name)
    data = folder / "data"
    write(data / "my_book.json", {"positions": [], "cash": 0})
    write(data / "watchlist.json", [{"ticker": "AAA", "theme": "Infrastructure"}, {"ticker": "CCC", "theme": "Energy"}])
    write(folder / "addons/fund_manager/themes.json", {"themes": {"Infrastructure": ["aaa"]}})
    for report, content in {
        NEW: STOCK, OLD: LEGACY, UNKNOWN: "# Unusual archived Markdown\n\nArchive marker.",
        EXPLICIT: "# Archived stock report\n\n## Executive Summary\n\nSaved executive overview.\n\n" + LEGACY.split("\n", 1)[1],
    }.items():
        write(data / "logs/reports" / report / "complete_report.md", content)
    fund = data / "fund_manager"
    for run, report, content, prefix in (
        (LATEST_FUND, {"review_outcome": "complete", "final": {"headline": "Latest fund headline", "decision_summary": "Latest saved summary."}}, FUND.replace("Historical", "Latest"), "report"),
        (OLD_FUND, {"review_outcome": "complete", "final": {"headline": "Historical fund headline", "decision_summary": "Historical saved summary."}}, FUND, "report"),
        (INCOMPLETE, {"review_outcome": "incomplete", "incomplete_stage": "final", "raw_text_fallbacks": [RAW]}, "# Incomplete review\n\n## Review status\n\nRaw response follows.\n\n" + RAW, "report"),
        (SNAPSHOT, {"review_outcome": "snapshot"}, "# Portfolio snapshot\n\nSaved snapshot metrics.", "snapshot"),
    ):
        root = fund / run
        for suffix, value in (("json", report), ("md", content)):
            path = root / f"portfolio_{prefix}.{suffix}"
            write(path, value)
            stamp = 1_800_000_000 + int(run[8:10])
            os.utime(path, (stamp, stamp))
    env = {**os.environ, "TRADINGAGENTS_ROOT": str(folder), "DASHBOARD_RUNS_DIR": str(folder / "runs"), "ARGUS_HOST": "127.0.0.1"}
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        base = f"http://127.0.0.1:{listener.getsockname()[1]}"
        with subprocess.Popen(
            [str(ROOT / ".venv/bin/python"), "-m", "uvicorn", "server:app", "--fd", str(listener.fileno()), "--log-level", "warning"],
            cwd=ROOT, env=env, pass_fds=(listener.fileno(),),
        ) as process:
            try:
                for _ in range(100):
                    if process.poll() is not None:
                        raise RuntimeError("Fixture Argus server exited")
                    try:
                        with urlopen(base + "/api/health", timeout=0.2):
                            break
                    except OSError:
                        time.sleep(0.05)
                else:
                    raise RuntimeError("Fixture Argus server did not start")
                yield base
            finally:
                process.terminate()
                process.wait(timeout=10)


def export(page, button, markdown, kind):
    with page.expect_request("**/api/report-pdf") as request, page.expect_download() as download:
        page.locator(button).click()
    assert request.value.post_data_json == {"kind": kind, "markdown": markdown}
    assert download.value.path().read_bytes().startswith(b"%PDF-")


def check_stocks(page):
    history = page.locator("#repList")
    body = page.locator("#repMd")
    row = lambda report: history.locator(f'[data-id="{report}"]')
    theme = page.get_by_label("Current theme")
    ticker = page.locator("#tab-reports").get_by_label("Ticker", exact=True)
    tabs = page.get_by_role("tablist", name="Stock report sections")
    expect(row(NEW)).to_be_visible()
    index = page.request.get("/api/reports").json()
    assert index["latest_by_ticker"]["AAA"]["id"] == NEW
    assert index["latest_by_ticker"]["AAA"]["current_themes"] == ["Infrastructure"]
    theme.select_option(label="Infrastructure")
    expect(row(NEW)).to_be_visible()
    expect(row(UNKNOWN)).to_have_count(0)
    ticker.select_option("BBB")
    expect(history).not_to_contain_text("AAA")
    ticker.select_option("")
    theme.select_option(label="Unclassified")
    expect(row(UNKNOWN)).to_be_visible()
    expect(row(NEW)).to_have_count(0)
    row(UNKNOWN).focus()
    row(UNKNOWN).press("Enter")
    expect(row(UNKNOWN)).to_be_focused()
    expect(tabs.get_by_role("tab", name="Summary")).to_have_attribute("aria-selected", "true")
    expect(body).to_contain_text("No summary available")
    tabs.get_by_role("tab", name="Full report").click()
    expect(body).to_contain_text("Archive marker")
    theme.select_option("")
    row(EXPLICIT).click()
    expect(body).to_contain_text("Saved executive overview")
    row(OLD).click()
    expect(body).to_contain_text("No summary available")
    held = []
    page.route(f"**/api/reports/{OLD}", lambda route: held.append(route))
    row(OLD).click()
    expect(page.locator("#repExportPdf")).to_be_disabled()
    row(NEW).click()
    expect(body).to_contain_text("Recurring revenue supports the thesis")
    expect(body).to_contain_text("Upcoming renewal rates")
    assert held, "The older request must be pending before the new report is selected"
    with page.expect_response(f"**/api/reports/{OLD}") as response:
        held[0].fulfill(json={"meta": {"ticker": "WRONG"}, "markdown": LEGACY})
    response.value.finished()
    page.unroute(f"**/api/reports/{OLD}")
    summary = tabs.get_by_role("tab", name="Summary")
    summary.focus()
    summary.press("ArrowRight")
    expect(tabs.get_by_role("tab", selected=False).first).to_be_visible()
    assert page.evaluate("document.activeElement.getAttribute('role')") == "tab"
    assert page.evaluate("document.activeElement.textContent.trim()") != "Summary"
    page.keyboard.press("Enter")
    expect(body).to_contain_text("Summary table")
    expect(body).to_contain_text("Nested analyst recap")
    expect(body).to_contain_text("## III. Instrument Hypothesis")
    expect(body.locator("script")).to_have_count(0)
    assert page.evaluate("window.reportFixtureExecuted") is None
    export(page, "#repExportPdf", STOCK, "stock")
    page.route(f"**/api/reports/{OLD}", lambda route: route.fulfill(status=503, json={"detail": "Fixture failure"}))
    row(OLD).click()
    expect(page.get_by_text("Fixture failure").first).to_be_visible()
    expect(page.locator("#repExportPdf")).to_be_disabled()
    expect(body).not_to_contain_text("Recurring revenue")
    page.set_viewport_size({"width": 380, "height": 800})
    row(NEW).click()
    expect(body).to_contain_text("Recurring revenue")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.set_viewport_size({"width": 1280, "height": 900})


def check_fund(page):
    history = page.locator("#fmHistory")
    summary = page.locator("#fmSummary")
    run = lambda path: history.locator(f'[data-path="{path}"]')
    tabs = page.get_by_role("tablist", name="Fund manager report sections")
    expect(summary).to_contain_text("Latest saved summary")
    date_filter = page.locator("#tab-fund").get_by_label("Run date")
    date_filter.select_option("2026-11-20")
    expect(run(OLD_FUND)).to_be_visible()
    expect(run(LATEST_FUND)).to_have_count(0)
    date_filter.select_option("")
    run(OLD_FUND).focus()
    run(OLD_FUND).press("Enter")
    expect(summary).to_contain_text("Historical saved summary")
    expect(run(OLD_FUND)).to_be_focused()
    tabs.get_by_role("tab", name="Risk Review", exact=False).click()
    expect(page.locator("#fmRiskMd")).to_contain_text("Committee liquidity challenge.")
    expect(page.locator("#fmRiskMd")).not_to_contain_text("Historical appendix marker.")
    export(page, "#fmExportPdf", FUND, "fund")
    tabs.get_by_role("tab", name="Evidence").click()
    expect(page.locator("#fmEvidenceMd")).to_contain_text("Historical appendix marker.")
    expect(page.locator("#fmPanelEvidence")).to_be_visible()
    held = []
    page.route("**/api/fund-manager/at?*", lambda route: held.append(route) if OLD_FUND in route.request.url.replace("%2F", "/") else route.continue_())
    run(OLD_FUND).click()
    expect(page.locator("#fmExportPdf")).to_be_disabled()
    run(LATEST_FUND).click()
    expect(summary).to_contain_text("Latest saved summary")
    assert held, "The historical fund request must still be outstanding"
    with page.expect_response("**/api/fund-manager/at?*") as response:
        held[0].fulfill(json={"path": OLD_FUND, "decision": {"headline": "Stale response"}, "markdown": FUND})
    response.value.finished()
    page.unroute("**/api/fund-manager/at?*")
    expect(summary).to_contain_text("Latest saved summary")
    tabs.get_by_role("tab", name="Trades", exact=True).click()
    expect(page.locator("#fmTrades")).to_be_visible()
    page.route("**/api/fund-manager/at?*", lambda route: route.fulfill(status=503, json={"detail": "Fund fixture failure"}))
    run(OLD_FUND).click()
    expect(summary).to_be_visible()
    expect(summary).to_contain_text("could not be loaded")
    expect(run(OLD_FUND)).to_have_attribute("aria-pressed", "true")
    expect(run(LATEST_FUND)).to_have_attribute("aria-pressed", "false")
    expect(page.locator("#fmTrades")).to_be_hidden()
    expect(page.locator("#fmExportPdf")).to_be_disabled()
    page.unroute("**/api/fund-manager/at?*")
    status = page.get_by_label("Status", exact=True)
    status.select_option(label="Incomplete review")
    expect(run(OLD_FUND)).to_have_count(0)
    run(INCOMPLETE).click()
    expect(tabs.get_by_role("tab", name="Summary")).to_have_attribute("aria-selected", "true")
    expect(page.locator("#tab-fund")).to_contain_text("Incomplete")
    raw_tab = tabs.get_by_role("tab", name="Unvalidated", exact=False)
    if not raw_tab.count():
        raw_tab = tabs.get_by_role("tab", name="Risk Review")
    raw_tab.click()
    expect(page.locator("#fmUnvalidatedOutput")).to_contain_text("Raw fixture response.")
    expect(page.locator("#fmUnvalidatedCard")).to_be_visible()
    expect(page.locator("#fmRiskMd")).not_to_contain_text("Raw fixture response.")
    expect(tabs.get_by_role("tab", name="Evidence")).to_have_count(0)
    status.select_option(label="Quantitative snapshot")
    run(SNAPSHOT).click()
    expect(summary).to_contain_text("Quantitative snapshot", ignore_case=True)
    page.set_viewport_size({"width": 380, "height": 800})
    tabs.get_by_role("tab", name="Full report").click()
    expect(page.locator("#fmMd")).to_contain_text("Saved snapshot metrics")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def main():
    with tempfile.TemporaryDirectory(prefix="argus-report-check-") as temporary:
        folder = Path(temporary)
        with fixture_server(folder) as base, sync_playwright() as browser_api:
            artifacts = {
                path: path.read_bytes() for path in (folder / "data").rglob("*")
                if path.is_file()
            }
            browser = browser_api.chromium.launch(headless=True, args=["--no-sandbox"])
            page = browser.new_page(base_url=base, viewport={"width": 1280, "height": 900})
            errors = []
            writes = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("request", lambda req: writes.append(req.url) if req.method != "GET" else None)
            page.goto(base + "/reports")
            check_stocks(page)
            page.goto(base + "/fund")
            check_fund(page)
            assert not errors, errors
            assert writes == [base + "/api/report-pdf", base + "/api/report-pdf"], writes
            assert artifacts == {
                path: path.read_bytes() for path in (folder / "data").rglob("*")
                if path.is_file()
            }
            (folder / "addons/fund_manager/themes.json").write_bytes(b"\xff")
            (folder / "data/watchlist.json").write_text("{", encoding="utf-8")
            degraded_index = page.request.get("/api/reports").json()
            assert degraded_index["latest_by_ticker"]["AAA"]["id"] == NEW
            assert not degraded_index["latest_by_ticker"]["AAA"]["current_themes"]
            browser.close()
    print("report browser check: passed")


if __name__ == "__main__":
    main()
