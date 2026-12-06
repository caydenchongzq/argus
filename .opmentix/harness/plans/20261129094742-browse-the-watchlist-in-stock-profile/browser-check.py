#!/usr/bin/env python3
"""Check watchlist browsing in Stock Profile using isolated local fixtures."""
import json
import runpy
from pathlib import Path
from tempfile import TemporaryDirectory

from playwright.sync_api import expect, sync_playwright


WORKSPACE = Path(__file__).resolve().parents[5]
FIXTURE_PATH = WORKSPACE / ".opmentix/harness/plans/20261128133325-integrate-stock-selection-and-portfolio/browser-check.py"
fixture = runpy.run_path(str(FIXTURE_PATH))


def seed_watchlist(root):
    data = root / "data"
    data.mkdir(parents=True, exist_ok=True)
    (data / "watchlist.json").write_text(json.dumps({"items": [
        {"ticker": "TEST", "type": "stock", "sector": "Technology"},
        {"ticker": "ETF", "type": "etf", "sector": "Broad market"},
        {"ticker": "BAD/1", "type": "other", "sector": "Other"},
    ]}), encoding="utf-8")
    (data / "my_book.json").write_text(json.dumps({"positions": [{"ticker": "HOLD"}]}), encoding="utf-8")


def check(base, root):
    requests = []
    errors = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(base_url=base, viewport={"width": 1240, "height": 900})
        page.on("request", lambda request: requests.append((request.method, request.url.removeprefix(base))))
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(base + "/stocks")
        watch = page.locator("#stockProfileWatchlist")
        rows = watch.locator("[data-profile-watch-ticker]")
        expect(rows).to_have_count(3)
        assert rows.evaluate_all("items => items.map(item => item.dataset.profileWatchTicker)") == ["HOLD", "TEST", "ETF"]
        expect(watch).to_contain_text("held")
        expect(watch).to_contain_text("TEST")
        expect(watch).to_contain_text("ETF")
        expect(watch).to_contain_text("BAD/1")
        expect(watch.get_by_text("Symbol is not accepted by Stock Profile")).to_be_visible()
        expect(watch).to_contain_text("ETF · candidate · Scoring scope may be limited")
        assert [request for request in requests if "/api/watchlist" in request[1]] == [("GET", "/api/watchlist")]
        assert not [request for request in requests if "/api/stock-profile/" in request[1]]

        # Pointer selection can open a missing snapshot and offer its existing refresh path.
        test_row = watch.locator('[data-profile-watch-ticker="TEST"]')
        test_row.click()
        expect(page.locator("#stockProfileStatus")).to_contain_text("No saved profile for TEST")
        expect(test_row).to_be_focused()
        assert ("GET", "/api/stock-profile/TEST") in requests
        with page.expect_response("**/api/stock-profile/TEST/refresh") as response:
            page.get_by_role("button", name="Refresh data", exact=True).click()
        payload = response.value.json()
        assert response.value.request.method == "POST"
        assert payload["refresh"]["ok"] is True, payload
        assert payload["profile"]["ticker"] == "TEST", payload
        page.get_by_role("tab", name="Financials", exact=True).click()
        with page.expect_response("**/api/stock-profile/TEST/refresh") as response:
            page.get_by_role("button", name="Refresh data", exact=True).click()
        assert response.value.json()["refresh"]["ok"] is True, response.value.json()
        expect(page.get_by_role("tab", name="Financials", exact=True)).to_have_attribute("aria-selected", "true")

        # Keyboard selection reads the chosen saved snapshot and keeps focus on the row.
        etf = watch.locator('[data-profile-watch-ticker="ETF"]')
        etf.focus()
        page.keyboard.press("Enter")
        expect(page.locator("#stockProfileStatus")).to_contain_text("Showing saved data for ETF")
        expect(etf).to_be_focused()
        expect(page.locator("#stockProfileIdentity")).to_contain_text("ETF")
        expect(page.locator("#stockProfilePanel-overview")).to_contain_text("outside", ignore_case=True)
        assert [request for request in requests if "/api/stock-profile/" in request[1]][:4] == [
            ("GET", "/api/stock-profile/TEST"),
            ("POST", "/api/stock-profile/TEST/refresh"),
            ("POST", "/api/stock-profile/TEST/refresh"),
            ("GET", "/api/stock-profile/ETF"),
        ]

        # Manual entry outside the list remains available and only reads that ticker.
        ticker = page.get_by_role("textbox", name="Ticker", exact=True)
        ticker.fill("ZERO")
        page.get_by_role("button", name="Open profile", exact=True).click()
        expect(page.locator("#stockProfileIdentity")).to_contain_text("ZERO")
        expect(page.get_by_role("tab", name="Overview", exact=True)).to_have_attribute("aria-selected", "true")
        assert [request for request in requests if "/api/stock-profile/" in request[1]][-1] == (
            "GET", "/api/stock-profile/ZERO"
        )

        # A failed Watchlist read leaves the manual form usable.
        page.route("**/api/watchlist", lambda route: route.abort())
        page.get_by_role("link", name="Portfolio", exact=True).click()
        page.get_by_role("link", name="Stock Profile", exact=True).click()
        expect(page.locator("#stockProfileWatchlistStatus")).to_contain_text("Watchlist unavailable")
        ticker.fill("ZERO")
        page.get_by_role("button", name="Open profile", exact=True).click()
        expect(page.locator("#stockProfileStatus")).to_contain_text("Showing saved data for ZERO")

        # Empty lists keep manual entry available too.
        page.unroute("**/api/watchlist")
        page.route("**/api/watchlist", lambda route: route.fulfill(
            status=200, content_type="application/json", body='{"items": []}'
        ))
        page.get_by_role("link", name="Portfolio", exact=True).click()
        page.get_by_role("link", name="Stock Profile", exact=True).click()
        expect(page.locator("#stockProfileWatchlistStatus")).to_contain_text("No holdings or candidates")
        ticker.fill("ZERO")
        page.get_by_role("button", name="Open profile", exact=True).click()
        expect(page.locator("#stockProfileIdentity")).to_contain_text("ZERO")

        # A delayed Watchlist response does not block manual ticker entry.
        page.unroute("**/api/watchlist")
        loading_watchlist = []
        page.route("**/api/watchlist", lambda route: loading_watchlist.append(route))
        page.get_by_role("link", name="Portfolio", exact=True).click()
        page.get_by_role("link", name="Stock Profile", exact=True).click()
        expect(page.locator("#stockProfileWatchlistStatus")).to_contain_text("Loading watchlist")
        assert len(loading_watchlist) == 1
        ticker.fill("ZERO")
        page.get_by_role("button", name="Open profile", exact=True).click()
        expect(page.locator("#stockProfileStatus")).to_contain_text("Showing saved data for ZERO")
        loading_watchlist[0].continue_()
        expect(watch).to_contain_text("TEST")

        # Reentry starts a fresh read; an older response cannot replace it.
        page.unroute("**/api/watchlist")
        pending_watchlist = []
        page.route("**/api/watchlist", lambda route: pending_watchlist.append(route))
        page.get_by_role("link", name="Portfolio", exact=True).click()
        page.get_by_role("link", name="Stock Profile", exact=True).click()
        page.wait_for_timeout(100)
        assert len(pending_watchlist) == 1
        page.get_by_role("link", name="Portfolio", exact=True).click()
        page.get_by_role("link", name="Stock Profile", exact=True).click()
        page.wait_for_timeout(100)
        assert len(pending_watchlist) == 2
        pending_watchlist[1].fulfill(
            status=200, content_type="application/json",
            body='{"items": [{"ticker": "NEW", "instrument_type": "Stock", "origin": "candidate"}]}',
        )
        expect(watch).to_contain_text("NEW")
        pending_watchlist[0].fulfill(
            status=200, content_type="application/json",
            body='{"items": [{"ticker": "OLD", "instrument_type": "Stock", "origin": "candidate"}]}',
        )
        expect(watch).to_contain_text("NEW")
        expect(watch).not_to_contain_text("OLD")

        # At a narrow viewport, list, manual controls and all tabs remain reachable.
        page.unroute("**/api/watchlist")
        page.set_viewport_size({"width": 375, "height": 812})
        page.get_by_role("link", name="Portfolio", exact=True).click()
        page.get_by_role("link", name="Stock Profile", exact=True).click()
        expect(watch.locator('[data-profile-watch-ticker="TEST"]')).to_be_visible()
        expect(ticker).to_be_visible()
        for name in ("Overview", "Financials", "Growth", "Dividend", "Sources"):
            tab = page.get_by_role("tab", name=name, exact=True)
            expect(tab).to_be_visible()
            tab.focus()
            expect(tab).to_be_focused()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert not errors, errors
        browser.close()


def main():
    with TemporaryDirectory(prefix="argus-stock-profile-watchlist-") as temporary:
        root = Path(temporary)
        fixture["prepare_worker"](root)
        (root / "ETF.json").write_text(
            (root / "data" / "stock_profiles" / "ETF.json").read_text(encoding="utf-8"),
            encoding="utf-8",
        )
        seed_watchlist(root)
        with fixture["fixture_server"](root) as base:
            check(base, root)
    print("Stock Profile watchlist browser check passed")


if __name__ == "__main__":
    main()
