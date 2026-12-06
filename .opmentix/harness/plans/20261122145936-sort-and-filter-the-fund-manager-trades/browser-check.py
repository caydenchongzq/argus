#!/usr/bin/env python3
"""Verify sorting and filtering against the saved-report browser fixture."""
import os
import runpy
from pathlib import Path
from tempfile import TemporaryDirectory

from playwright.sync_api import expect, sync_playwright


REPORT_FIXTURE = Path(__file__).resolve().parents[1] / (
    "20261122114236-redesign-stock-and-fund-manager-report/browser-check.py"
)


def check(page, fixture):
    page.goto("/fund")
    page.locator("#fmTabs").get_by_role("tab", name="Trades", exact=True).click()
    panel = page.locator("#fmPanelTrades")
    tickers = panel.locator("#fmTrades tbody .ar-ticker")
    expect(tickers).to_have_text(["ZEB", "ACE", "BOB", "ZIP", "DOT"])

    cash = panel.get_by_role("button", name="Cash effect", exact=True)
    cash.focus()
    cash.press("Enter")
    expect(cash.locator("..")).to_have_attribute("aria-sort", "ascending")
    expect(tickers).to_have_text(["ACE", "DOT", "ZEB", "ZIP", "BOB"])
    cash.press("Space")
    expect(cash.locator("..")).to_have_attribute("aria-sort", "descending")
    expect(tickers).to_have_text(["ZEB", "ZIP", "DOT", "ACE", "BOB"])

    search = panel.get_by_role("searchbox", name="Ticker")
    search.fill("z")
    expect(tickers).to_have_text(["ZEB", "ZIP"])
    panel.get_by_label("Status", exact=True).select_option("accepted")
    expect(tickers).to_have_text(["ZEB"])
    panel.get_by_label("Action", exact=True).select_option("sell")
    expect(tickers).to_have_count(0)
    expect(panel.locator("#fmTrades tbody")).to_contain_text("No trades match")
    panel.get_by_label("Action", exact=True).select_option("buy")
    expect(tickers).to_have_text(["ZEB"])
    note = panel.locator("#fmTrades tbody details").first
    note.locator("summary").click()
    expect(note.locator(".ar-trade-note__body")).to_contain_text("Review note")

    markdown = fixture["FUND"].replace("Historical", "Latest")
    fixture["export"](page, "#fmExportPdf", markdown, "fund")
    page.set_viewport_size({"width": 390, "height": 820})
    panel.get_by_role("button", name="Reset", exact=False).click()
    expect(tickers).to_have_text(["ZEB", "ACE", "BOB", "ZIP", "DOT"])
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")

    search.fill("ZEB")
    old_run = fixture["OLD_FUND"]
    page.locator(f'#fmHistory [data-path="{old_run}"]').click()
    page.locator("#fmTabs").get_by_role("tab", name="Trades", exact=True).click()
    expect(panel.locator("#fmTrades tbody")).to_contain_text("No trades in this run")
    expect(search).to_have_value("")


def main():
    fixture = runpy.run_path(str(REPORT_FIXTURE))
    with TemporaryDirectory(prefix="argus-trade-sort-") as temporary:
        folder = Path(temporary)
        with fixture["fixture_server"](folder) as base, sync_playwright() as api:
            latest = folder / "data/fund_manager" / fixture["LATEST_FUND"] / "portfolio_report.json"
            stat = latest.stat()
            trades = [
                {"ticker": "ZEB", "status": "accepted", "action": "buy", "cash_delta_usd": 10,
                 "shares": "0.002", "reason": "Review note. " * 8},
                {"ticker": "ACE", "status": "accepted", "action": "sell", "cash_delta_usd": -4},
                {"ticker": "BOB", "action": "hold"},
                {"ticker": "ZIP", "status": "deferred", "action": "buy", "cash_delta_usd": 10},
                {"ticker": "DOT", "status": "rejected", "action": "sell", "cash_delta_usd": 0},
            ]
            fixture["write"](latest, {"review_outcome": "complete", "decision": {"trades": []},
                                      "final_check": {"trades": trades}})
            os.utime(latest, ns=(stat.st_atime_ns, stat.st_mtime_ns))
            browser = api.chromium.launch(headless=True, args=["--no-sandbox"])
            page = browser.new_page(base_url=base, viewport={"width": 1280, "height": 900})
            check(page, fixture)
            browser.close()
    print("Trade sort/filter browser check passed")


if __name__ == "__main__":
    main()
