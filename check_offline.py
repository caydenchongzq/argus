"""Offline check for the watchlist change log, undo, and weekly spend endpoints.

Uses a temp TradingAgents root with a copy of the real add-ons. No network, no model call,
and the real data folder is not touched.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent


def check_stock_profile_api(server):
    from fastapi.testclient import TestClient

    with tempfile.TemporaryDirectory(prefix="argus_stock_profile_check_") as fixture_root:
        data = Path(fixture_root) / "data"
        data.mkdir()
        book = data / "my_book.json"
        watchlist = data / "watchlist.json"
        targets = data / "targets.json"
        book.write_text('{"positions":[{"ticker":"KEEP"}]}', encoding="utf-8")
        watchlist.write_text('[{"ticker":"KEEP","type":"stock"}]', encoding="utf-8")
        targets.write_text('{"weekly_budget_usd":25}', encoding="utf-8")
        reports = data / "logs" / "reports"
        reports.mkdir(parents=True)
        report_sentinel = reports / "KEEP" / "complete_report.md"
        report_sentinel.parent.mkdir()
        report_sentinel.write_text("fixture report", encoding="utf-8")
        with patch.multiple(server, DATA=data, BOOK=book, WATCHLIST=watchlist, TARGETS=targets,
                            REPORTS_DIR=reports, STOCK_PROFILES_DIR=data / "stock_profiles"):
            c = TestClient(server.app, base_url="http://127.0.0.1")
            # Stock Profile cache reads never start the free-data worker. Refresh
            # replaces only its per-ticker snapshot and retains the previous copy
            # when the worker fails or times out.
            profile = {
                "schema_version": 1, "ticker": "ACME", "refreshed_at": "2026-11-29T00:00:00+00:00",
                "status": "partial", "company": {"name": "Acme", "exchange": "NASDAQ", "currency": "USD",
                    "quote_type": "EQUITY", "eligible": True, "scope_message": "",
                    "sec_identity": {"domestic": True, "security_title": "Common Stock", "ticker_count": 1,
                                     "jurisdiction": "US"}},
                "quote": {"price": None, "currency": "USD", "as_of": None},
                "metrics": {"market_cap": None, "revenue_cagr_3y": None},
                "annual_facts": {key: [] for key in ("revenue", "net_income", "gross_profit", "operating_cash_flow",
                    "investing_cash_flow", "capital_expenditure", "free_cash_flow")},
                "scores": {"growth": {"supported": 0, "refuted": 0, "unresolved": 19, "assessed": 0,
                                       "denominator": 19, "criteria": [{"id": f"G{i}", "status": "unresolved",
                                           "value": None, "unit": None, "periods": [], "source": "SEC EDGAR",
                                           "source_url": None, "reason": "Insufficient evidence"} for i in range(19)]},
                           "dividend": {"supported": 0, "refuted": 0, "unresolved": 12, "assessed": 0,
                                        "denominator": 12, "criteria": [{"id": f"D{i}", "status": "unresolved",
                                            "value": None, "unit": None, "periods": [], "source": "SEC EDGAR",
                                            "source_url": None, "reason": "Insufficient evidence"} for i in range(12)]}},
                "sources": [],
            }
            protected_files = (server.BOOK, server.WATCHLIST, server.TARGETS)
            protected_before = {path: path.read_bytes() if path.is_file() else None
                                for path in protected_files}
            reports_before = {
                path.relative_to(server.REPORTS_DIR): path.read_bytes()
                for path in server.REPORTS_DIR.rglob("*") if path.is_file()
            } if server.REPORTS_DIR.exists() else {}
            server.STOCK_PROFILES_DIR.mkdir(parents=True, exist_ok=True)
            profile_path = server._stock_profile_path("ACME")
            profile_path.write_text(json.dumps(profile), encoding="utf-8")
            with patch.object(server.subprocess, "run", side_effect=AssertionError("cache read invoked worker")):
                assert c.get("/api/stock-profile/ACME").json() == profile
                assert c.get("/api/stock-profile/ACME").json() == profile
            assert c.get("/api/stock-profile/BAD_").status_code == 400
            assert c.get("/api/stock-profile/-ACME").status_code == 400
            assert c.get("/api/stock-profile/MISSING").status_code == 404
            assert server._stock_profile_ticker("BRK.B") == "BRK-B"
            assert server._stock_profile_path(server._stock_profile_ticker("BRK.B")).name == "BRK-B.json"
            assert server._validate_stock_profile(profile, "ACME")["schema_version"] == 1

            def v2_profile(ticker="ACME", eligible=True):
                definitions = {
                    "growth": (19, {"G2", "G3", "G6", "G9", "G11", "G12", "G16", "G19"}, 13),
                    "dividend": (12, {"D2", "D3", "D4", "D5", "D6", "D7", "D8", "D10", "D11", "D12"}, 7),
                }
                scores = {}
                for name, (denominator, automated, target) in definitions.items():
                    criteria = []
                    for index in range(1, denominator + 1):
                        identifier = f"{name[0].upper()}{index}"
                        category = None if identifier in automated else ("judgement" if identifier in {
                            "D1", "D9", "G1", "G4", "G13", "G14", "G15", "G17", "G18"
                        } else "peer")
                        criteria.append({"id": identifier,
                            "status": "not_counted" if category or not eligible else "pass",
                            "reason_category": category or ("missing_data" if not eligible and identifier in automated else None),
                            "value": None, "unit": None, "periods": [], "source": None,
                            "source_url": None, "reason": "No SEC data" if not eligible
                                else "Fixture criterion outcome"})
                    applicable = len(automated)
                    evaluable = len(automated) if eligible else 0
                    passed = evaluable
                    scores[name] = {"criteria": criteria, "passed": passed, "evaluable": evaluable,
                        "applicable": applicable, "ratio": passed / evaluable if evaluable else None,
                        "coverage": evaluable / applicable if applicable else None,
                        "threshold": target / denominator,
                        "verdict": "Good" if eligible else "Insufficient data",
                        "label": "Automated screen, not a buy signal"}
                return {"schema_version": 2, "ticker": ticker,
                    "refreshed_at": "2026-11-29T00:00:00+00:00",
                    "status": "scored" if eligible else "out_of_scope",
                    "status_reason": "" if eligible else "ETFs are outside scope",
                    "company": {"name": ticker, "exchange": "NASDAQ", "currency": "USD",
                        "quote_type": "EQUITY" if eligible else "ETF", "eligible": eligible,
                        "scope_message": "" if eligible else "ETFs are outside scope",
                        "multi_class": ticker == "GOOGL", "cik": None},
                    "quote": {"price": None, "currency": "USD", "as_of": None},
                    "metrics": {"market_cap": None, "revenue_cagr_3y": None},
                    "annual_facts": {key: [] for key in ("revenue", "net_income", "gross_profit",
                        "operating_cash_flow", "investing_cash_flow", "capital_expenditure", "free_cash_flow",
                        "operating_income", "interest_expense", "diluted_eps", "dividends_per_share",
                        "diluted_shares")},
                    "scores": scores, "sources": []}

            scored_v2 = v2_profile()
            assert server._validate_stock_profile(scored_v2, "ACME") == scored_v2
            etf_v2 = v2_profile("SPY", eligible=False)
            assert server._validate_stock_profile(etf_v2, "SPY")["status"] == "out_of_scope"

            def assert_invalid_v2(snapshot, message):
                try:
                    server._validate_stock_profile(snapshot, snapshot.get("ticker", "ACME"))
                except ValueError:
                    return
                raise AssertionError(message)

            invalid_v2_cases = []
            invalid_v2 = json.loads(json.dumps(scored_v2))
            invalid_v2["scores"]["growth"]["passed"] = 7
            invalid_v2_cases.append((invalid_v2, "inconsistent v2 score was accepted"))
            invalid_v2 = json.loads(json.dumps(scored_v2))
            invalid_v2["scores"]["dividend"]["criteria"][0].update(
                status="pass", reason_category=None)
            invalid_v2_cases.append((invalid_v2, "judgement criterion was evaluated"))
            invalid_v2 = json.loads(json.dumps(scored_v2))
            invalid_v2["scores"]["growth"]["criteria"][4]["reason_category"] = "judgement"
            invalid_v2_cases.append((invalid_v2, "peer criterion accepted judgement category"))
            invalid_v2 = json.loads(json.dumps(scored_v2))
            invalid_v2["scores"]["dividend"]["criteria"][0]["reason_category"] = "peer"
            invalid_v2_cases.append((invalid_v2, "judgement criterion accepted peer category"))
            invalid_v2 = json.loads(json.dumps(scored_v2))
            invalid_v2["scores"]["growth"]["coverage"] = True
            invalid_v2_cases.append((invalid_v2, "boolean coverage was accepted"))
            invalid_v2 = json.loads(json.dumps(scored_v2))
            invalid_v2["scores"]["growth"]["criteria"][0]["periods"] = {}
            invalid_v2_cases.append((invalid_v2, "non-list criterion periods were accepted"))
            invalid_v2 = json.loads(json.dumps(scored_v2))
            invalid_v2["scores"]["growth"]["criteria"][0]["reason"] = "  "
            invalid_v2_cases.append((invalid_v2, "blank criterion reason was accepted"))
            for field, bad_value in (("schema_version", []), ("schema_version", True), ("status", [])):
                invalid_v2 = json.loads(json.dumps(scored_v2))
                invalid_v2[field] = bad_value
                invalid_v2_cases.append((invalid_v2, f"unhashable {field} was accepted"))
            invalid_v2 = json.loads(json.dumps(scored_v2))
            invalid_v2["scores"]["growth"]["criteria"][0]["id"] = []
            invalid_v2_cases.append((invalid_v2, "unhashable criterion ID was accepted"))
            invalid_v2 = json.loads(json.dumps(scored_v2))
            invalid_v2["scores"]["growth"]["criteria"][0]["reason_category"] = []
            invalid_v2_cases.append((invalid_v2, "unhashable reason category was accepted"))
            invalid_v2 = json.loads(json.dumps(etf_v2))
            invalid_v2["status"] = "scored"
            invalid_v2_cases.append((invalid_v2, "scored status for an ineligible instrument was accepted"))
            invalid_v2 = json.loads(json.dumps(scored_v2))
            invalid_v2["status"] = "out_of_scope"
            invalid_v2_cases.append((invalid_v2, "out-of-scope status for an eligible instrument was accepted"))
            invalid_v2 = json.loads(json.dumps(etf_v2))
            invalid_v2["status_reason"] = "  "
            invalid_v2_cases.append((invalid_v2, "blank ineligible status reason was accepted"))
            invalid_v2 = json.loads(json.dumps(etf_v2))
            del invalid_v2["status_reason"]
            invalid_v2_cases.append((invalid_v2, "missing ineligible status reason was accepted"))
            for invalid_snapshot, message in invalid_v2_cases:
                assert_invalid_v2(invalid_snapshot, message)

            fact_v2 = json.loads(json.dumps(scored_v2))
            fact_v2["annual_facts"]["operating_income"] = [
                {"value": 10, "source": "sec", "fiscal_year": 2025}]
            assert server._validate_stock_profile(fact_v2, "ACME")["annual_facts"]["operating_income"]
            for broken_fact in ({"value": 10, "fiscal_year": 2025},
                                {"value": 10, "source": "sec", "fiscal_year": True}):
                invalid_v2 = json.loads(json.dumps(scored_v2))
                invalid_v2["annual_facts"]["free_cash_flow"] = [broken_fact]
                assert_invalid_v2(invalid_v2, "invalid sourced annual fact was accepted")
            session_headers = {"X-Argus-Confirm": c.get("/api/session").json()["token"]}
            assert c.post("/api/stock-profile/ACME/refresh").status_code == 401

            refreshed = {**profile, "refreshed_at": "2026-11-29T00:01:00+00:00"}
            invocations = []

            def successful_profile_worker(command, **kwargs):
                invocations.append((command, kwargs))
                Path(command[-1]).write_text(json.dumps(refreshed), encoding="utf-8")
                return subprocess.CompletedProcess(command, 0, "", "")

            with patch.dict(os.environ, {"OPENAI_API_KEY": "offline-fixture", "ALPHA_VANTAGE_API_KEY": "offline-fixture",
                                        "OPENBB_API_URL": "http://127.0.0.1:16900",
                                        "TRADINGAGENTS_PYTHON": "fixture-python"}):
                with patch.object(server.subprocess, "run", side_effect=successful_profile_worker):
                    result = c.post("/api/stock-profile/ACME/refresh", headers=session_headers)
            assert result.status_code == 200 and result.json()["profile"] == refreshed
            assert result.json()["refresh"]["ok"] is True
            command, options = invocations[0]
            assert command[0] == "fixture-python", "TRADINGAGENTS_PYTHON must select the worker interpreter"
            assert command[1:4] == ["-m", "tradingagents.stock_profile", "ACME"]
            assert command[4] == "--output" and Path(command[5]).parent == server.STOCK_PROFILES_DIR
            assert options["cwd"] == server.TA_ROOT and options["timeout"] == 180
            assert options["capture_output"] and options["check"] is False
            assert "OPENAI_API_KEY" not in options["env"] and "ALPHA_VANTAGE_API_KEY" not in options["env"]
            assert "TRADINGAGENTS_PYTHON" not in options["env"]
            assert options["env"]["OPENBB_API_URL"] == "http://127.0.0.1:16900"
            assert options["env"]["TRADINGAGENTS_ROOT"] == str(server.TA_ROOT)
            assert options["env"]["TRADINGAGENTS_CACHE_DIR"] == str(server.DATA / "stock_profile_cache")
            assert c.get("/api/stock-profile/ACME").json() == refreshed

            malformed_outputs = (
                json.dumps(refreshed).replace('"status": "partial"', '"status": []'),
                json.dumps(refreshed).replace('"price": null', '"price": 1e999', 1),
            )
            for invalid_output in malformed_outputs:
                def malformed_success_worker(command, **kwargs):
                    Path(command[-1]).write_text(invalid_output, encoding="utf-8")
                    return subprocess.CompletedProcess(command, 0, "", "")

                with patch.object(server.subprocess, "run", side_effect=malformed_success_worker):
                    result = c.post("/api/stock-profile/ACME/refresh", headers=session_headers)
                assert result.status_code == 200 and result.json()["profile"] == refreshed
                assert result.json()["refresh"]["ok"] is False
                assert c.get("/api/stock-profile/ACME").json() == refreshed

            def failed_profile_worker(command, **kwargs):
                Path(command[-1]).write_text('{"incomplete":', encoding="utf-8")
                return subprocess.CompletedProcess(command, 1, "", "SEC rate limit")

            with patch.object(server.subprocess, "run", side_effect=failed_profile_worker):
                result = c.post("/api/stock-profile/ACME/refresh", headers=session_headers)
                missing = c.post("/api/stock-profile/UNKNOWN/refresh", headers=session_headers)
            assert result.status_code == 200
            assert result.json() == {"profile": refreshed, "refresh": {
                "ok": False, "error": "Public data source is rate limited. Try again later."}}
            assert missing.status_code == 502
            assert c.get("/api/stock-profile/ACME").json() == refreshed

            unavailable = subprocess.CompletedProcess(command, 3, "", "OpenBB transport error")
            with patch.object(server.subprocess, "run", return_value=unavailable):
                result = c.post("/api/stock-profile/ACME/refresh", headers=session_headers)
                missing = c.post("/api/stock-profile/UNKNOWN/refresh", headers=session_headers)
            assert result.status_code == 200 and result.json()["profile"] == refreshed
            assert result.json()["refresh"] == {"ok": False, "error": "OpenBB is unavailable. Try again later."}
            assert missing.status_code == 502 and missing.json()["detail"] == result.json()["refresh"]["error"]

            timed_out = subprocess.CompletedProcess(command, 3, "", "OpenBB request timed out")
            with patch.object(server.subprocess, "run", return_value=timed_out):
                result = c.post("/api/stock-profile/ACME/refresh", headers=session_headers)
            assert result.status_code == 200 and result.json()["profile"] == refreshed
            assert result.json()["refresh"] == {
                "ok": False, "error": "Public data source timed out. Try again later."}

            def timed_out_profile_worker(command, **kwargs):
                raise subprocess.TimeoutExpired(command, kwargs["timeout"])

            with patch.object(server.subprocess, "run", side_effect=timed_out_profile_worker):
                result = c.post("/api/stock-profile/ACME/refresh", headers=session_headers)
            assert result.status_code == 200 and result.json()["profile"] == refreshed
            assert result.json()["refresh"] == {"ok": False, "error": "Stock Profile refresh timed out"}

            active_workers = 0
            max_active_workers = 0
            concurrent_guard = threading.Lock()

            def concurrent_profile_worker(command, **kwargs):
                nonlocal active_workers, max_active_workers
                with concurrent_guard:
                    active_workers += 1
                    max_active_workers = max(max_active_workers, active_workers)
                time.sleep(0.03)
                Path(command[-1]).write_text(json.dumps(refreshed), encoding="utf-8")
                with concurrent_guard:
                    active_workers -= 1
                return subprocess.CompletedProcess(command, 0, "", "")

            with patch.object(server.subprocess, "run", side_effect=concurrent_profile_worker):
                with ThreadPoolExecutor(max_workers=2) as pool:
                    responses = list(pool.map(lambda _: c.post(
                        "/api/stock-profile/ACME/refresh", headers=session_headers), range(2)))
            assert all(response.status_code == 200 for response in responses)
            assert max_active_workers == 1, "same-ticker refreshes must be coordinated"

            etf = {**profile, "ticker": "FUND", "company": {**profile["company"], "name": "Sample ETF",
                "quote_type": "ETF", "eligible": False, "scope_message": "ETF instruments are outside company scoring scope",
                "sec_identity": {"domestic": True, "security_title": "ETF", "ticker_count": 1,
                                 "jurisdiction": "US"}}}

            def etf_profile_worker(command, **kwargs):
                Path(command[-1]).write_text(json.dumps(etf), encoding="utf-8")
                return subprocess.CompletedProcess(command, 0, "", "")

            with patch.object(server.subprocess, "run", side_effect=etf_profile_worker):
                result = c.post("/api/stock-profile/FUND/refresh", headers=session_headers)
            assert result.status_code == 200 and result.json()["profile"]["company"]["eligible"] is False
            assert c.get("/api/stock-profile/FUND").json()["scores"]["growth"]["supported"] == 0
            assert {path: path.read_bytes() if path.is_file() else None for path in protected_files} == protected_before
            reports_after = {
                path.relative_to(server.REPORTS_DIR): path.read_bytes()
                for path in server.REPORTS_DIR.rglob("*") if path.is_file()
            } if server.REPORTS_DIR.exists() else {}
            assert reports_after == reports_before
            assert not list(server.STOCK_PROFILES_DIR.glob(".*.tmp.json"))


def main() -> int:
    default_ta = Path(r"D:\software development\trading\TradingAgents") if os.name == "nt" else HERE.parent / "TradingAgents"
    real_ta = Path(os.environ.get("TRADINGAGENTS_ROOT", str(default_ta)))
    tmp = Path(tempfile.mkdtemp(prefix="argus_check_"))
    try:
        shutil.copytree(real_ta / "addons", tmp / "addons", ignore=shutil.ignore_patterns(".git", "__pycache__", "*.bak*"))
        (tmp / "addons" / "agent_config.json").write_text('{"seats": {}}\n', encoding="utf-8")
        for name in ("ARGUS_ADDONS_DIR", "ARGUS_AGENT_CONFIG", "ARGUS_MODELS_CONFIG"):
            os.environ.pop(name, None)
        profile_cli = tmp / "cli" / "main.py"
        profile_cli.parent.mkdir(parents=True)
        profile_cli.write_text("# profile fingerprint fixture\n", encoding="utf-8")
        (tmp / "cli" / "run.py").write_text("# profile runner fingerprint fixture\n", encoding="utf-8")
        profile_graph = tmp / "tradingagents" / "graph"
        profile_graph.mkdir(parents=True)
        (profile_graph / "propagation.py").write_text("# profile propagation fixture\n", encoding="utf-8")
        profile_agents = tmp / "tradingagents" / "agents"
        profile_agents.mkdir(parents=True)
        (profile_agents / "rating.py").write_text("# profile rating fixture\n", encoding="utf-8")
        data = tmp / "data"
        (data / "fund_manager" / "run_costs").mkdir(parents=True)
        (data / "watchlist.json").write_text(json.dumps([{"ticker": "AAA", "sector": "X", "type": "stock"}]), encoding="utf-8")
        (data / "targets.json").write_text(json.dumps({"weekly_budget_usd": 25, "budget": {"enabled": False}}), encoding="utf-8")
        (data / "my_book.json").write_text(json.dumps({"cash": 0, "positions": []}), encoding="utf-8")
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        (data / "fund_manager" / "run_costs" / "AAA_x.json").write_text(json.dumps(
            {"ticker": "AAA", "generated_utc": now, "cost_usd": 1.25, "cost_source": "provider"}), encoding="utf-8")
        os.environ["TRADINGAGENTS_ROOT"] = str(tmp)
        os.environ["DASHBOARD_RUNS_DIR"] = str(tmp / "runs")
        sys.path.insert(0, str(HERE))
        from fastapi.testclient import TestClient
        import server

        # New and legacy failed fund-manager reviews stay visibly incomplete;
        # raw prose is exposed separately from validated trade rows.
        legacy_fallback = server._fund_review_outcome({
            "draft": None, "final": None, "llm_calls": [{"label": "fm/draft"}],
            "raw_text_fallbacks": ["# Draft\n\nRaw text only"],
        }, "report")
        assert legacy_fallback["review_outcome"] == "incomplete"
        assert legacy_fallback["unvalidated_outputs"][0]["content"].startswith("# Draft")
        assert server._decision_bundle({"draft": None, "final": None, "raw_text_fallbacks": ["Buy it"]})["trades"] == []
        legacy_bundle = server._decision_bundle({"draft": {"trades": []}})
        assert legacy_bundle["decision_contract_version"] is None
        assert legacy_bundle["decision_context"] is None
        assert legacy_bundle["candidate_coverage"] == [] and legacy_bundle["position_results"] == []
        v2_bundle = server._decision_bundle({"draft": {"decision_contract_version": 2,
            "decision_context": {"baseline_status": "matched"},
            "candidate_coverage": [{"ticker": "AAA"}],
            "position_results": [{"ticker": "AAA", "observed_shares": 5}]}})
        assert v2_bundle["decision_contract_version"] == 2
        assert v2_bundle["decision_context"]["baseline_status"] == "matched"
        assert v2_bundle["candidate_coverage"] == [{"ticker": "AAA"}]
        assert v2_bundle["position_results"][0]["observed_shares"] == 5
        assert server._fund_review_outcome({"draft": None, "final": None}, "snapshot")["review_outcome"] == "snapshot"
        assert server._fund_review_outcome({"review_outcome": "complete", "final": {"headline": "done"}}, "report")["review_outcome"] == "complete"
        class ReconcileLedgerFixture:
            def __init__(self, failures=None, raised=None):
                self.calls = []
                self.failures = failures or []
                self.raised = raised

            def weekly_spend(self, data_root, today, targets):
                self.calls.append("spend")
                assert data_root == server.DATA
                if self.raised:
                    raise OSError(self.raised)
                return {"spent_usd": 4.5, "reconciliation_failures": self.failures}

        ledger_fixture = ReconcileLedgerFixture()
        assert server._weekly_spend_after_reconciliation(ledger_fixture, {}, datetime.now(timezone.utc).date()) == {"spent_usd": 4.5, "reconciliation_failures": []}
        assert ledger_fixture.calls == ["spend"], "dashboard must use the spend result from the same reconciliation pass"
        try:
            server._weekly_spend_after_reconciliation(ReconcileLedgerFixture(["disk full"]), {}, datetime.now(timezone.utc).date())
        except Exception as exc:
            assert getattr(exc, "status_code", None) == 503, exc
        else:
            raise AssertionError("spend preview must fail closed when its reconciliation reports errors")
        try:
            server._weekly_spend_after_reconciliation(ReconcileLedgerFixture(raised="second pass failed"), {}, datetime.now(timezone.utc).date())
        except Exception as exc:
            assert getattr(exc, "status_code", None) == 503, exc
        else:
            raise AssertionError("spend preview must fail closed when reconciliation raises during spend calculation")
        history_json = data / "fund_manager" / "2026-01-01" / "120000_fixture" / "portfolio_report.json"
        history_json.parent.mkdir(parents=True)
        history_json.write_text(json.dumps({"draft": None, "final": None, "llm_calls": [{"label": "draft"}],
                                            "raw_text_fallbacks": ["A very long raw model response"]}), encoding="utf-8")
        history_row = server._history_row({"date": "2026-01-01", "rel": "2026-01-01/120000_fixture",
                                           "kind": "report", "report_json": history_json, "stats_path": None})
        assert history_row["review_outcome"] == "incomplete"
        assert "unvalidated_outputs" not in history_row, "history rows must not copy raw model responses"

        c = TestClient(server.app, base_url="http://127.0.0.1")
        for route in ("/", "/portfolio", "/watchlist", "/reports", "/fund", "/themes", "/runs",
                      "/settings", "/settings/models", "/settings/watchlist", "/stocks", "/agents"):
            response = c.get(route)
            assert response.status_code == 200, (route, response.status_code)
            assert "id=\"nav\"" in response.text, route
        for route in ("/unknown-page", "/api/unknown", "/static/unknown.js"):
            assert c.get(route).status_code == 404, route

        check_stock_profile_api(server)

        assert server._has_legacy_account()
        assert server._bound_legacy_choice({"replace_legacy": False}, False) is False
        for preview_choice, changed in ((False, True), (None, True), (True, False)):
            try:
                server._bound_legacy_choice({"replace_legacy": preview_choice}, changed)
            except Exception as exc:
                assert getattr(exc, "status_code", None) == 409, exc
            else:
                raise AssertionError("apply-time legacy choice changed after preview")
        (data / "my_book.json").write_text(json.dumps({"schema_version": 2, "accounts": [],
                                                        "cash": None, "currency": "USD", "positions": []}),
                                             encoding="utf-8")
        assert not server._has_legacy_account()
        assert server._bound_legacy_choice({"replace_legacy": None}, False) is False
        try:
            server._bound_legacy_choice({"replace_legacy": None}, True)
        except Exception as exc:
            assert getattr(exc, "status_code", None) == 409, exc
        else:
            raise AssertionError("add-account preview was changed to replace legacy")
        (data / "my_book.json").write_text(json.dumps({
            "schema_version": 2,
            "accounts": [{"account_id": "legacy", "broker": "legacy", "currency": "USD",
                          "cash": 0, "positions": []}],
            "cash": 0, "currency": "USD", "positions": [],
        }), encoding="utf-8")
        assert server._has_legacy_account(), "v2 wrapped legacy account was missed"
        (data / "my_book.json").write_text(json.dumps({"cash": 0, "positions": []}), encoding="utf-8")
        from run_inputs import fingerprint as fingerprint_run_inputs
        fingerprint_data = tmp / "fingerprint_data"
        fingerprint_data.mkdir()
        fingerprint_rates = tmp / "fingerprint_models.json"
        fingerprint_rates.write_text('{"fetched_at":"2026-01-01","models":[]}', encoding="utf-8")
        fingerprint_config = {"model_rates": fingerprint_rates}
        stable_rate_rows = [{"id": "openai/gpt-6.2-sol", "usd_per_mtok_in": 2,
                             "usd_per_mtok_out": 10, "price_tiers": []}]
        first_digest = fingerprint_run_inputs(fingerprint_data, tmp, fingerprint_config,
                                              model_rate_inventory=stable_rate_rows)["sha256"]
        fingerprint_rates.write_text('{"fetched_at":"2026-01-02","models":[{"id":"other/model"}]}',
                                     encoding="utf-8")
        refreshed_digest = fingerprint_run_inputs(fingerprint_data, tmp, fingerprint_config,
                                                  model_rate_inventory=stable_rate_rows)["sha256"]
        assert first_digest == refreshed_digest, "unrelated catalog content changed the paid-run fingerprint"
        changed_digest = fingerprint_run_inputs(fingerprint_data, tmp, fingerprint_config,
            model_rate_inventory=[{**stable_rate_rows[0], "usd_per_mtok_out": 11}])["sha256"]
        assert changed_digest != refreshed_digest, "effective model rate changes must invalidate review"
        token = c.get("/api/session").json()["token"]
        headers = {"X-Argus-Confirm": token, "Origin": "http://127.0.0.1"}
        model_rows = c.get("/api/models", params={"q": "gpt-6.2-sol"}).json()["results"]
        assert any(row["id"] == "openai/gpt-6.2-sol" for row in model_rows), "cached model search missed GPT-6.2 Sol"
        agents_before = c.get("/api/agents").json()
        market_before = next(seat for seat in agents_before["seats"] if seat["id"] == "market")
        blocked_default = c.put("/api/models", json={"id": market_before["default_model"], "saved": False},
                                headers=headers)
        assert blocked_default.status_code == 409 and "Reassign" in blocked_default.text
        candidate = next(row for row in c.get("/api/models", params={"q": "gpt"}).json()["results"]
                         if "market" in row.get("compatible_seats", [])
                         and row["id"] not in agents_before["saved_models"]
                         and row["id"] != market_before["model"]
                         and row["id"] != market_before["default_model"])
        candidate_id = candidate["id"]
        unused_candidate = next((row["id"] for row in c.get("/api/models", params={"q": "gpt"}).json()["results"]
                                 if row["id"] not in agents_before["saved_models"]
                                 and row["id"] != candidate_id
                                 and row["id"] != market_before["model"]
                                 and row["id"] != market_before["default_model"]), None)
        assert c.put("/api/models", json={"id": candidate_id, "saved": True}).status_code == 401
        added_model = c.put("/api/models", json={"id": candidate_id, "saved": True}, headers=headers)
        assert added_model.status_code == 200, added_model.text
        assert candidate_id in c.get("/api/agents").json()["saved_models"]
        changed_agent = c.put("/api/agents", json={"seats": {"market": {"model": candidate_id}}}, headers=headers)
        assert changed_agent.status_code == 200, changed_agent.text
        returned_models = {row["id"] for row in changed_agent.json()["models"]}
        assert candidate_id in returned_models
        assert unused_candidate not in returned_models, "saving agent settings leaked unlisted provider models"
        blocked_remove = c.put("/api/models", json={"id": candidate_id, "saved": False}, headers=headers)
        assert blocked_remove.status_code == 409 and "Market analyst" in blocked_remove.text
        reset_agent = c.put("/api/agents", json={"seats": {"market": {"model": market_before["model"]}}}, headers=headers)
        assert reset_agent.status_code == 200, reset_agent.text
        removed_model = c.put("/api/models", json={"id": candidate_id, "saved": False}, headers=headers)
        assert removed_model.status_code == 200, removed_model.text
        assert candidate_id not in c.get("/api/agents").json()["saved_models"]
        assert c.put("/api/models", json={"id": candidate_id, "saved": True}, headers=headers).status_code == 200
        assert c.put("/api/models", json={"id": candidate_id, "saved": True}, headers=headers).status_code == 200
        with ThreadPoolExecutor(max_workers=2) as pool:
            assign_future = pool.submit(c.put, "/api/agents",
                json={"seats": {"market": {"model": candidate_id}}}, headers=headers)
            remove_future = pool.submit(c.put, "/api/models",
                json={"id": candidate_id, "saved": False}, headers=headers)
            assign_race = assign_future.result()
            remove_race = remove_future.result()
        assert not (assign_race.status_code == 200 and remove_race.status_code == 200), \
            "concurrent assignment and removal both committed"
        race_state = c.get("/api/agents").json()
        market_after_race = next(seat for seat in race_state["seats"] if seat["id"] == "market")
        assert (candidate_id in race_state["saved_models"]) == (market_after_race["model"] == candidate_id), \
            "concurrent assignment and removal left membership inconsistent"
        if market_after_race["model"] == candidate_id:
            assert c.put("/api/agents", json={"seats": {"market": {"model": market_before["model"]}}},
                         headers=headers).status_code == 200
            assert c.put("/api/models", json={"id": candidate_id, "saved": False}, headers=headers).status_code == 200
        assert c.get("/api/models", params={"q": "gpt-6.2-sol"}).status_code == 200
        import model_inventory
        paid_manifest = c.post("/api/runs/manifest", json={})
        assert paid_manifest.status_code == 200, paid_manifest.text
        rate_snapshot = model_inventory.load_snapshot(server.agent_config.models_path())
        rate_row = next(row for row in rate_snapshot["models"] if row["id"] == "openai/gpt-6-luna")
        rate_row["usd_per_mtok_out"] = (rate_row.get("usd_per_mtok_out") or 0) + 1
        model_inventory.write_snapshot(server.agent_config.models_path(), rate_snapshot)
        stale_paid_run = c.post("/api/runs", json={"confirm": True,
            "manifest_sha256": paid_manifest.json()["manifest_sha256"]}, headers=headers)
        assert stale_paid_run.status_code == 409, stale_paid_run.text
        scout_manifest = c.post("/api/theme-scout/manifest", json={"mode": "weekly", "include_llm": False})
        assert scout_manifest.status_code == 200, scout_manifest.text
        rate_snapshot = model_inventory.load_snapshot(server.agent_config.models_path())
        rate_row = next(row for row in rate_snapshot["models"] if row["id"] == "openai/gpt-6-luna")
        rate_row["usd_per_mtok_out"] += 1
        model_inventory.write_snapshot(server.agent_config.models_path(), rate_snapshot)
        unchanged_scout = c.post("/api/theme-scout/manifest", json={"mode": "weekly", "include_llm": False})
        assert unchanged_scout.status_code == 200 and unchanged_scout.json()["manifest_sha256"] == scout_manifest.json()["manifest_sha256"], \
            "no-LLM scout preview should not depend on model prices"
        from portfolio_import import book_version
        now = datetime.now(timezone.utc).isoformat()
        def apply_fixture(broker, preview_id, record, choice):
            preview_dir = server.RUNS_DIR / ("tiger-previews" if broker == "tiger" else "broker-previews")
            preview_dir.mkdir(parents=True, exist_ok=True)
            server._write_json(preview_dir / f"{preview_id}.json", record)
            return c.post(f"/api/{broker}/apply", json={
                "preview_id": preview_id, "confirm": True, "confirm_stock_only": True,
                "replace_legacy": choice,
            }, headers=headers)

        tiger_account = {
            "account_id": "tiger_fixture_account", "broker": "tiger", "label": "Tiger 1",
            "scope": "US_STOCKS", "currency": "USD", "cash": 100, "available_cash": None,
            "fetched_at": now, "positions": [{"ticker": "AAA", "quantity": 2, "average_price": 10}],
        }
        tiger_preview = {
            "created_at": now, "book_version": book_version(server.BOOK), "replace_legacy": False,
            "snapshot": {"scope": "stocks_only", "can_apply": True,
                         "book": {"cash": 100, "currency": "USD", "positions": [
                             {"ticker": "AAA", "quantity": 2, "average_price": 10}]},
                         "account": tiger_account},
        }
        flipped_tiger = apply_fixture("tiger", "tiger_fixture_preview_flip_0001", tiger_preview, True)
        assert flipped_tiger.status_code == 409, flipped_tiger.text
        added_tiger = apply_fixture("tiger", "tiger_fixture_preview_add_00001", tiger_preview, False)
        assert added_tiger.status_code == 200, added_tiger.text
        refreshed_tiger = {**tiger_preview, "created_at": datetime.now(timezone.utc).isoformat(),
                           "book_version": book_version(server.BOOK)}
        tiger_again = apply_fixture("tiger", "tiger_fixture_preview_refresh_01", refreshed_tiger, False)
        assert tiger_again.status_code == 200, tiger_again.text
        saved_book = json.loads((data / "my_book.json").read_text(encoding="utf-8"))
        assert len(saved_book["accounts"]) == 2
        assert sum(a["account_id"] == tiger_account["account_id"] for a in saved_book["accounts"]) == 1

        moomoo_account = {
            "account_id": "moomoo_fixture_account", "broker": "moomoo_sg", "label": "Moomoo 1",
            "scope": "US_STOCKS", "currency": "USD", "cash": None, "available_cash": None,
            "fetched_at": now, "positions": [{"ticker": "AAA", "quantity": 1, "average_price": None}],
        }
        moomoo_preview = {
            "created_at": datetime.now(timezone.utc).isoformat(), "book_version": book_version(server.BOOK),
            "replace_legacy": True,
            "snapshot": {"scope": "stocks_only", "can_apply": True, "positions": moomoo_account["positions"],
                         "account": moomoo_account},
        }
        flipped_moomoo = apply_fixture("moomoo", "moomoo_fixture_preview_flip_0001", moomoo_preview, False)
        assert flipped_moomoo.status_code == 409, flipped_moomoo.text
        added_moomoo = apply_fixture("moomoo", "moomoo_fixture_preview_replace_001", moomoo_preview, True)
        assert added_moomoo.status_code == 200, added_moomoo.text
        original_latest_stats = server._latest_stats
        server._latest_stats = lambda: {"positions": [{"ticker": "AAA", "price": 10}]}
        combined = c.get("/api/portfolio").json()
        server._latest_stats = original_latest_stats
        assert combined["cash"] is None and combined["total_market_value"] is None, combined
        assert combined["holdings_value"] == 30 and combined["holdings_value_complete"] is True, combined
        assert combined["known_cash_subtotal"] == 100 and combined["known_cash_complete"] is False, combined
        assert {row["cash_known"] for row in combined["accounts"]} == {False, True}

        # First import into a missing book defaults null/false to add-account,
        # and must not manufacture a synthetic empty legacy cash account.
        server.BOOK.unlink()
        first_moomoo_preview = {
            "created_at": datetime.now(timezone.utc).isoformat(), "book_version": "missing",
            "replace_legacy": None,
            "snapshot": {"scope": "stocks_only", "can_apply": True, "positions": moomoo_account["positions"],
                         "account": moomoo_account},
        }
        first_moomoo = apply_fixture("moomoo", "moomoo_fixture_preview_first_001", first_moomoo_preview, False)
        assert first_moomoo.status_code == 200, first_moomoo.text
        first_book = json.loads((data / "my_book.json").read_text(encoding="utf-8"))
        assert len(first_book["accounts"]) == 1 and first_book["cash"] is None
        broker_backups = set(data.glob("*.bak*"))
        server.BOOK.write_text(json.dumps({"cash": 0, "currency": "USD", "positions": []}), encoding="utf-8")

        r = c.post("/api/watchlist", json={"ticker": "BBB", "sector": "Y", "type": "stock"}, headers=headers)
        assert r.status_code == 200, r.text
        r = c.delete("/api/watchlist/AAA", headers=headers)
        assert r.status_code == 200, r.text
        log = [json.loads(x) for x in (data / "watchlist_log.jsonl").read_text(encoding="utf-8").splitlines()]
        assert [e["action"] for e in log] == ["add", "drop"], log
        assert set(data.glob("*.bak*")) == broker_backups, list(data.glob("*.bak*"))
        r = c.post("/api/watchlist/undo", json={}, headers=headers)
        assert r.status_code == 200, r.text
        tickers = sorted(i["ticker"] for i in r.json()["items"])
        assert tickers == ["AAA", "BBB"], tickers
        r = c.post("/api/watchlist/undo", json={}, headers=headers)
        assert r.status_code == 200 and [i["ticker"] for i in r.json()["items"]] == ["AAA"], r.text
        r = c.post("/api/watchlist/undo", json={}, headers=headers)
        assert r.status_code == 404, r.text
        denied = c.post("/api/watchlist/undo", json={}, headers={**headers, "Origin": "http://evil.example"})
        assert denied.status_code == 403, denied.text
        s = c.get("/api/spend").json()
        assert s["spent_usd"] == 1.25 and s["budget_usd"] == 25 and s["budget_enabled"] is False, s
        current_settings = c.get("/api/settings").json()
        assert "max_adds_per_week" not in current_settings
        assert "max_drops_per_week" not in current_settings
        assert current_settings["cooldown_days"] == 14
        saved_settings = c.put("/api/settings", json={
            "weekly_budget_enabled": False, "weekly_budget_usd": 40,
            "max_candidates": 100, "max_stocks_per_sector": 10,
        }, headers=headers)
        assert saved_settings.status_code == 200, saved_settings.text
        targets = json.loads((data / "targets.json").read_text(encoding="utf-8"))
        assert targets["weekly_budget_usd"] == 40 and targets["budget"]["weekly_usd"] == 40, targets
        assert targets["budget"]["enabled"] is False
        assert "max_adds_per_week" not in targets.get("watchlist_curator", {})
        assert "max_drops_per_week" not in targets.get("watchlist_curator", {})
        assert c.get("/api/spend").json()["budget_usd"] == 40
        limited = c.put("/api/settings", json={
            "weekly_budget_enabled": False, "weekly_budget_usd": 40,
            "max_adds_per_week": None, "max_drops_per_week": None,
            "max_candidates": 1, "max_stocks_per_sector": 10,
        }, headers=headers)
        assert limited.status_code == 200, limited.text
        full = c.post("/api/watchlist", json={"ticker": "BBB", "sector": "Other", "type": "stock"}, headers=headers)
        assert full.status_code == 400 and "candidate limit" in full.text.lower(), full.text
        sector_limited = c.put("/api/settings", json={
            "weekly_budget_enabled": False, "weekly_budget_usd": 40,
            "max_adds_per_week": None, "max_drops_per_week": None,
            "max_candidates": 2, "max_stocks_per_sector": 1,
        }, headers=headers)
        assert sector_limited.status_code == 200, sector_limited.text
        sector_full = c.post("/api/watchlist", json={"ticker": "BBB", "sector": "X", "type": "stock"}, headers=headers)
        assert sector_full.status_code == 400 and "active stock" in sector_full.text.lower(), sector_full.text
        (data / "my_book.json").write_text(json.dumps({"positions": [{"ticker": "HELD"}]}), encoding="utf-8")
        server._validate_watchlist_add({"ticker": "HELD", "sector": "X", "type": "stock"},
                                       server._saved_watchlist_items())
        (data / "my_book.json").write_text(json.dumps({"positions": []}), encoding="utf-8")
        c.put("/api/settings", json={
            "weekly_budget_enabled": False, "weekly_budget_usd": 40,
            "max_adds_per_week": None, "max_drops_per_week": None,
            "max_candidates": 100, "max_stocks_per_sector": 10,
        }, headers=headers)

        # Holdings are derived monitor rows, never written back as candidates.
        (data / "my_book.json").write_text(json.dumps({"cash": 0, "positions": [
            {"ticker": "AAA", "quantity": 1, "average_price": 10},
            {"ticker": "BRK-B", "quantity": 2, "average_price": 20},
        ]}), encoding="utf-8")
        (data / "watchlist.json").write_text(json.dumps([
            {"ticker": "AAA", "sector": "Tech", "type": "stock"},
            {"ticker": "BRK-B", "sector": "Finance", "type": "stock"},
            {"ticker": "CCC", "sector": "Other", "type": "stock"},
        ]), encoding="utf-8")
        (data / "targets.json").write_text(json.dumps({"weights_pct": {"AAA": 50, "cash": 10}}), encoding="utf-8")
        portfolio = c.get("/api/portfolio").json()
        assert portfolio["targets"] == {} and portfolio["cash_target_pct"] is None, portfolio
        assert all(row["target_pct"] is None for row in portfolio["positions"]), portfolio
        monitor = c.get("/api/watchlist").json()["items"]
        by_ticker = {row["ticker"]: row for row in monitor}
        assert by_ticker["AAA"]["origins"] == ["held", "candidate"]
        assert by_ticker["BRK-B"]["instrument_type"] == "Stock"
        assert by_ticker["CCC"]["origins"] == ["candidate"]
        fixture_zone = timezone(timedelta(hours=-5))
        previous_earnings = (datetime.now(fixture_zone) - timedelta(days=7)).replace(
            hour=16, minute=30, second=0, microsecond=0)
        next_earnings = previous_earnings + timedelta(days=19)
        previous_earnings_utc = previous_earnings.astimezone(timezone.utc)
        earnings_stats = {"positions": [], "watchlist": [
            {"ticker": "CCC", "earnings": {"last": previous_earnings.date().isoformat(),
                                               "last_datetime": previous_earnings.isoformat(),
                                               "date": next_earnings.date().isoformat(),
                                               "next_datetime": next_earnings.isoformat(),
                                               "reported_eps": 1.4, "estimated_eps": 1.5, "surprise_percent": 12.0}},
        ]}
        with patch.object(server, "_latest_stats", return_value=earnings_stats), \
             patch.object(server, "_list_reports", return_value=[
                 {"ticker": "CCC", "generated_at": (previous_earnings_utc - timedelta(minutes=90)).isoformat()},
             ]):
            enriched = {row["ticker"]: row for row in server.get_watchlist()["items"]}["CCC"]
        assert enriched["earnings_last_datetime"] == previous_earnings_utc.isoformat().replace("+00:00", "Z"), enriched
        assert enriched["earnings_next_datetime"] == next_earnings.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"), enriched
        assert enriched["earnings_data"]["reported_eps"] == 1.4
        assert enriched["earnings_data"]["last"]["reported_eps"] == 1.4
        assert enriched["earnings_data"]["next"]["estimated_eps"] == 1.5
        assert enriched["earnings_stale"] is True and enriched["earnings_status"] == "stale", enriched
        with patch.object(server, "_latest_stats", return_value=earnings_stats), \
             patch.object(server, "_list_reports", return_value=[
                 {"ticker": "CCC", "generated_at": (previous_earnings_utc + timedelta(minutes=30)).isoformat()},
             ]):
            refreshed = {row["ticker"]: row for row in server.get_watchlist()["items"]}["CCC"]
        assert refreshed["earnings_stale"] is False and refreshed["earnings_status"] == "updated", refreshed
        with patch.object(server, "_latest_stats", return_value=earnings_stats), \
             patch.object(server, "_list_reports", return_value=[]):
            missing_report = {row["ticker"]: row for row in server.get_watchlist()["items"]}["CCC"]
        assert missing_report["earnings_status"] == "stale" and missing_report["earnings_stale"] is True
        date_only_past = (datetime.now(timezone.utc).date() - timedelta(days=1)).isoformat()
        date_only_stats = {"positions": [], "watchlist": [{"ticker": "CCC", "earnings": {
            "last": (datetime.now(timezone.utc).date() - timedelta(days=90)).isoformat(),
            "last_datetime": (datetime.now(timezone.utc) - timedelta(days=90)).isoformat().replace("+00:00", "Z"),
            "date": date_only_past, "next_datetime": None,
            "next_event": {"date": date_only_past, "datetime": None,
                           "reported_eps": 1.8, "estimated_eps": 1.5, "surprise_percent": 20.0},
        }}]}
        with patch.object(server, "_latest_stats", return_value=date_only_stats), \
             patch.object(server, "_list_reports", return_value=[{"ticker": "CCC", "generated_at": datetime.now(timezone.utc).isoformat()}]):
            date_only = {row["ticker"]: row for row in server.get_watchlist()["items"]}["CCC"]
        assert date_only["earnings_data"]["last_date"] == date_only_past
        assert date_only["earnings_data"]["last"]["reported_eps"] == 1.8
        assert date_only["earnings_last_datetime"] is None
        assert date_only["earnings_status"] == "unknown" and date_only["earnings_stale"] is None
        just_passed = datetime.now(timezone.utc).replace(microsecond=0)
        old_event = (just_passed - timedelta(days=1)).isoformat().replace("+00:00", "Z")
        passed_event = (just_passed - timedelta(minutes=1)).isoformat().replace("+00:00", "Z")
        prior_report = (just_passed - timedelta(minutes=2)).isoformat().replace("+00:00", "Z")
        cached_stats = {"positions": [], "watchlist": [{"ticker": "CCC", "earnings": {
            "last": old_event[:10], "last_datetime": old_event, "date": passed_event[:10],
            "next_datetime": passed_event, "as_of": old_event[:10],
            "next_event": {"date": passed_event[:10], "datetime": passed_event,
                           "reported_eps": 1.8, "estimated_eps": 1.5, "surprise_percent": 20.0}}}]}
        with patch.object(server, "_latest_stats", return_value=cached_stats), \
             patch.object(server, "_list_reports", return_value=[{"ticker": "CCC", "generated_at": prior_report}]):
            rolled = {row["ticker"]: row for row in server.get_watchlist()["items"]}["CCC"]
        assert rolled["earnings_last_datetime"] == passed_event
        assert rolled["earnings_data"]["next_date"] is None
        assert rolled["earnings_data"]["last"]["reported_eps"] == 1.8
        assert rolled["earnings_data"]["last"]["surprise_percent"] == 20.0
        assert rolled["earnings_data"]["last"]["estimated_eps"] == 1.5
        assert rolled["earnings_data"]["estimated_eps"] is None
        assert rolled["earnings_stale"] is True, rolled
        with patch.object(server, "_latest_stats", return_value={"positions": [], "watchlist": [
                 {"ticker": "CCC", "earnings": {"error": "calendar unavailable"}},
             ]}), \
             patch.object(server, "_list_reports", return_value=[
                 {"ticker": "CCC", "generated_at": "2026-11-12T21:00:00Z"},
             ]):
            unavailable = {row["ticker"]: row for row in server.get_watchlist()["items"]}["CCC"]
        assert unavailable["report_generation_unknown"] is False
        assert unavailable["earnings_status"] == "unknown" and unavailable["earnings_stale"] is None
        with patch.object(server, "_latest_stats", return_value=earnings_stats), \
             patch.object(server, "_list_reports", return_value=[
                 {"ticker": "CCC", "generated_at": "2026-11-12 21:00:00"},
             ]):
            legacy = {row["ticker"]: row for row in server.get_watchlist()["items"]}["CCC"]
        assert legacy["report_generation_unknown"] is True
        assert legacy["report_generated_at"] is None and legacy["earnings_status"] == "unknown"
        # Selling a holding removes only the held origin; the saved candidate survives.
        book = json.loads((data / "my_book.json").read_text(encoding="utf-8"))
        book["positions"] = [row for row in book["positions"] if row["ticker"] != "AAA"]
        (data / "my_book.json").write_text(json.dumps(book), encoding="utf-8")
        assert next(row for row in c.get("/api/watchlist").json()["items"] if row["ticker"] == "AAA")["origins"] == ["candidate"]
        # Reholding then removing its candidate leaves the derived holding only.
        book["positions"].append({"ticker": "AAA", "quantity": 1, "average_price": 10})
        (data / "my_book.json").write_text(json.dumps(book), encoding="utf-8")
        r = c.delete("/api/watchlist/AAA", headers=headers)
        assert r.status_code == 200, r.text
        remaining = {row["ticker"]: row for row in r.json()["items"]}
        assert remaining["AAA"]["origins"] == ["held"]
        stored = json.loads((data / "watchlist.json").read_text(encoding="utf-8"))
        assert [row["ticker"] for row in stored] == ["BRK-B", "CCC"], stored
        book["positions"] = [row for row in book["positions"] if row["ticker"] != "AAA"]
        (data / "my_book.json").write_text(json.dumps(book), encoding="utf-8")
        assert "AAA" not in {row["ticker"] for row in c.get("/api/watchlist").json()["items"]}
        (data / "targets.json").write_text(json.dumps({"weights_pct": {"AAA": 50},
                                                       "approved_targets_pct": {"AAA": 40, "cash": 15},
                                                       "weekly_budget_usd": 25,
                                                       "budget": {"enabled": False}}), encoding="utf-8")
        portfolio = c.get("/api/portfolio").json()
        assert portfolio["targets"] == {"AAA": 40, "cash": 15}, portfolio
        assert portfolio["cash_target_pct"] == 15, portfolio
        assert server._instrument_type("NOTETF", {"type": "ETN"}) == "ETN"
        app_js = (HERE / "static" / "app.js").read_text(encoding="utf-8")
        assert "target.push(data.targets?.[t] ?? null)" in app_js
        assert "target.push(data.cash_target_pct ?? null)" in app_js

        # Paid scope preview is immutable by hash and records exact stages/seats.
        (data / "my_book.json").write_text(json.dumps({"cash": 1000, "positions": [
            {"ticker": "BBB", "quantity": 1, "average_price": 1},
        ]}), encoding="utf-8")
        (data / "watchlist.json").write_text(json.dumps([
            {"ticker": "CCC", "sector": "Technology", "type": "stock"},
        ]), encoding="utf-8")
        prior_report = data / "logs" / "reports" / "BBB_20261103_120000"
        prior_report.mkdir(parents=True)
        (prior_report / "complete_report.md").write_text("Analysis date: 2026-11-03\n", encoding="utf-8")
        original_spawn = server._spawn_run
        server._spawn_run = lambda _meta, _args: None
        try:
            rev_request = {"confirm": False, "run_agents": False, "include_watchlist": False,
                           "no_llm": False, "analysis_date": "2026-11-08", "since": "", "tickers": []}
            rev_preview = c.post("/api/runs/manifest", json=rev_request).json()
            rev_manifest = rev_preview["manifest"]
            assert rev_manifest["input_fingerprint"]["sha256"]
            assert rev_manifest["stock_analysis_profile"] is None
            assert rev_manifest["mode"] == "REV"
            assert [stage["id"] for stage in rev_manifest["stages"]] == ["REV:DRAFT", "REV:RISK:1", "REV:FINAL"]
            assert rev_manifest["cost_estimate"]["is_hard_ceiling"] is False
            assert rev_manifest["cost_estimate"]["kind"] == "configured_budget_planning_placeholder"
            assert "not a model-priced estimate" in rev_manifest["cost_estimate"]["note"]
            assert rev_manifest["model_price_inventory"]["verified_current"] is False
            app_js = (HERE / "static" / "app.js").read_text(encoding="utf-8")
            assert "Planning amount" in app_js and "Uses budget assumptions." in app_js
            assert "estimate.note" in app_js
            assert rev_manifest["portfolio_report_inputs"]["BBB"]["status"] == "reused"
            assert rev_manifest["portfolio_report_inputs"]["BBB"]["analysis_date"] == "2026-11-03"
            changed = {**rev_request, "no_macro": True, "manifest_sha256": rev_preview["manifest_sha256"], "confirm": True}
            assert c.post("/api/runs", json=changed, headers=headers).status_code == 409
            book_bytes = (data / "my_book.json").read_bytes()
            changed_book = json.loads(book_bytes)
            changed_book["positions"][0]["quantity"] = 2
            (data / "my_book.json").write_text(json.dumps(changed_book), encoding="utf-8")
            changed_input = c.post("/api/runs", json={**rev_request,
                "manifest_sha256": rev_preview["manifest_sha256"], "confirm": True}, headers=headers)
            assert changed_input.status_code == 409, changed_input.text
            (data / "my_book.json").write_bytes(book_bytes)
            rev_start = c.post("/api/runs", json={**rev_request,
                "manifest_sha256": rev_preview["manifest_sha256"], "confirm": True}, headers=headers)
            assert rev_start.status_code == 200, rev_start.text
            assert rev_start.json()["run"]["manifest"]["mode"] == "REV"
            rev_args = rev_start.json()["run"]["args"]
            assert "--manifest-input-fingerprint" in rev_args and "--manifest-analysis-tickers-json" in rev_args
            assert rev_args[rev_args.index("--manifest-analysis-tickers-json") + 1] == "[]"

            anl_request = {"confirm": False, "run_agents": True, "analysis_only": True,
                           "include_watchlist": False, "no_llm": False, "analysis_date": "",
                           "since": "", "tickers": ["BBB"]}
            anl_preview = c.post("/api/runs/manifest", json=anl_request)
            assert anl_preview.status_code == 200, anl_preview.text
            anl_manifest = anl_preview.json()["manifest"]
            assert anl_manifest["mode"] == "ANL" and anl_manifest["fresh_analysis_tickers"] == ["BBB"]
            assert anl_manifest["stock_analysis_profile"] == "research_only_v1"
            assert "custom stock seat text suppressed" in anl_manifest["stock_analysis_prompt_policy"]
            profile_files = anl_manifest["stock_analysis_profile_fingerprint"]["files"]
            assert profile_files and profile_files["research_cli"]
            assert profile_files["research_cli_runner"]
            assert profile_files["research_propagation"]
            assert profile_files["research_rating"]
            assert profile_files == {key: anl_manifest["input_fingerprint"]["files"][key] for key in profile_files}
            assert len(anl_manifest["stages"]) == 1 and anl_manifest["stages"][0]["id"] == "ANL:BBB"
            profile_sources = [Path(server.TA_ROOT) / "cli" / "main.py",
                               Path(server.TA_ROOT) / "cli" / "run.py"]
            for profile_source in profile_sources:
                original_profile_source = profile_source.read_bytes()
                try:
                    profile_source.write_bytes(original_profile_source + b"\n# reviewed profile fingerprint fixture\n")
                    profile_changed = c.post("/api/runs", json={**anl_request,
                        "manifest_sha256": anl_preview.json()["manifest_sha256"], "confirm": True}, headers=headers)
                    assert profile_changed.status_code == 409, profile_changed.text
                finally:
                    profile_source.write_bytes(original_profile_source)
            anl_start = c.post("/api/runs", json={**anl_request,
                "manifest_sha256": anl_preview.json()["manifest_sha256"], "confirm": True}, headers=headers)
            assert anl_start.status_code == 200, anl_start.text
            assert "--anl-only" in anl_start.json()["run"]["args"]

            bundle_request = {**anl_request, "analysis_only": False}
            bundle_preview = c.post("/api/runs/manifest", json=bundle_request).json()
            assert bundle_preview["manifest"]["mode"] == "ANL+REV"
            assert [stage["id"] for stage in bundle_preview["manifest"]["stages"]][-3:] == [
                "REV:DRAFT", "REV:RISK:1", "REV:FINAL"]

            snapshot_preview = c.post("/api/runs/manifest", json={**rev_request, "no_llm": True,
                                                                   "run_agents": True, "tickers": ["BBB"]}).json()
            assert snapshot_preview["manifest"]["mode"] == "snapshot"
            assert not any(stage["paid"] for stage in snapshot_preview["manifest"]["stages"])
            assert snapshot_preview["manifest"]["fresh_analysis_tickers"] == []
        finally:
            server._spawn_run = original_spawn

        # A proposal carries the exact scout-time candidate fingerprint.
        watch = [{"ticker": "AAA", "sector": "Technology", "type": "stock"},
                 {"ticker": "BBB", "sector": "Technology", "type": "stock"}]
        (data / "watchlist.json").write_text(json.dumps(watch), encoding="utf-8")
        (data / "my_book.json").write_text(json.dumps({"positions": [{"ticker": "BBB"}]}), encoding="utf-8")
        proposal_dir = data / "theme_scout" / "2026-11-08"
        proposal_dir.mkdir(parents=True)
        version = server._watchlist_version(server._saved_watchlist_items())
        proposal = {
            "date": "2026-11-08", "sectors": ["XLK"], "shadow": True,
            "ranking_status": "partial", "ranking_count": 33,
            "ranking_expected_count": 166, "ranking_missing_tickers": ["CCC"],
            "ranking_warnings": ["duplicate row CCC"],
            "base_watchlist_version": version,
            "changes": [
                {"action": "add", "ticker": "NVDA", "reason": "fresh candidate"},
                {"action": "drop", "ticker": "AAA", "reason": "weak relative strength"},
                {"action": "drop", "ticker": "BBB", "reason": "held protection fixture"},
            ],
            "proposed": [
                {"ticker": "BBB", "sector": "Technology", "type": "stock"},
                {"ticker": "NVDA", "sector": "Technology", "type": "stock"},
            ],
        }
        (proposal_dir / "watchlist_proposals.json").write_text(json.dumps(proposal), encoding="utf-8")
        view = c.get("/api/watchlist/proposal").json()
        assert view["applicable"] and view["base_watchlist_version"] == version and len(view["proposal_sha256"]) == 64, view
        assert view["coverage"]["ranking_status"] == "partial"
        assert view["coverage"]["ranking_count"] == 33 and view["coverage"]["ranking_expected_count"] == 166
        assert view["coverage"]["ranking_missing_tickers"] == ["CCC"]
        held_change = next(row for row in view["review_changes"] if row["ticker"] == "BBB")
        assert held_change["blocked_reason"]
        app_js = (Path(server.__file__).resolve().parent / "static" / "app.js").read_text(encoding="utf-8")
        assert "partial ranking" in app_js and "expected names were omitted" in app_js
        assert "All expected names were returned, but validation conflicts" in app_js
        assert "Validation warnings:" in app_js
        mutated = dict(proposal, note="same base, replacement contents")
        (proposal_dir / "watchlist_proposals.json").write_text(json.dumps(mutated), encoding="utf-8")
        replaced = c.post("/api/watchlist/proposal/apply", json={
            "date": "2026-11-08", "base_watchlist_version": version,
            "proposal_sha256": view["proposal_sha256"], "add": ["NVDA"], "confirm": True,
        }, headers=headers)
        assert replaced.status_code == 409, replaced.text
        (proposal_dir / "watchlist_proposals.json").write_text(json.dumps(proposal), encoding="utf-8")
        # A field change after scouting invalidates the proposal even at the same list size.
        stale_watch = [dict(watch[0], sector="Communication Services"), watch[1]]
        (data / "watchlist.json").write_text(json.dumps(stale_watch), encoding="utf-8")
        stale = c.post("/api/watchlist/proposal/apply", json={
            "date": "2026-11-08", "base_watchlist_version": version,
            "proposal_sha256": view["proposal_sha256"],
            "add": ["NVDA"], "drop": ["AAA"], "confirm": True,
        }, headers=headers)
        assert stale.status_code == 409, stale.text
        (data / "watchlist.json").write_text(json.dumps(watch), encoding="utf-8")
        held = c.post("/api/watchlist/proposal/apply", json={
            "date": "2026-11-08", "base_watchlist_version": version,
            "proposal_sha256": view["proposal_sha256"],
            "drop": ["BBB"], "confirm": True,
        }, headers=headers)
        assert held.status_code == 409, held.text
        applied = c.post("/api/watchlist/proposal/apply", json={
            "date": "2026-11-08", "base_watchlist_version": version,
            "proposal_sha256": view["proposal_sha256"],
            "add": ["NVDA"], "drop": ["AAA"], "confirm": True,
        }, headers=headers)
        assert applied.status_code == 200, applied.text
        applied_names = {row["ticker"] for row in applied.json()["items"]}
        assert applied_names == {"BBB", "NVDA"}, applied.json()
        events = [json.loads(line) for line in (data / "watchlist_log.jsonl").read_text(encoding="utf-8").splitlines()]
        assert events[-2]["source"] == events[-1]["source"] == "scout_review"
        assert events[-2]["action"] == "drop" and events[-1]["action"] == "add"
        # A reviewed proposal is undone as one grouped transaction.
        undone = c.post("/api/watchlist/undo", json={}, headers=headers)
        assert undone.status_code == 200 and {row["ticker"] for row in undone.json()["items"]} == {"AAA", "BBB"}

        # A pending journal is recovered under the next write lock before newer edits.
        wrapped = {"candidates": watch, "metadata": "preserve me"}
        (data / "watchlist.json").write_text(json.dumps(wrapped), encoding="utf-8")
        before_recovery = server._saved_watchlist_items()
        recovered_row = {"ticker": "RECOVERED", "sector": "Utilities", "type": "stock"}
        txn_id = "offline-recovery"
        server._write_json(server._watchlist_txn_path(), {
            "transaction_id": txn_id, "before": before_recovery,
            "after": before_recovery + [recovered_row],
            "events": [{"as_of": "2026-11-08", "action": "add", "ticker": "RECOVERED",
                        "source": "scout_review", "row": recovered_row}],
        })
        recovered_add = c.post("/api/watchlist", json={"ticker": "FRESH", "sector": "Utilities", "type": "stock"}, headers=headers)
        assert recovered_add.status_code == 200, recovered_add.text
        wrapped_after = json.loads((data / "watchlist.json").read_text(encoding="utf-8"))
        assert wrapped_after["metadata"] == "preserve me"
        assert {row["ticker"] for row in wrapped_after["candidates"]} >= {"RECOVERED", "FRESH"}
        assert not server._watchlist_txn_path().exists()
        assert any(row.get("transaction_id") == txn_id for row in __import__("watchlist_log").read_events(data))

        # A third-party edit that matches neither journal state fails closed.
        current = server._saved_watchlist_items()
        server._write_json(server._watchlist_txn_path(), {
            "transaction_id": "offline-conflict", "before": current,
            "after": current + [{"ticker": "PENDING", "sector": "Utilities", "type": "stock"}], "events": [],
        })
        (data / "watchlist.json").write_text(json.dumps([{"ticker": "EXTERNAL", "sector": "Other", "type": "stock"}]), encoding="utf-8")
        conflicted = c.post("/api/watchlist", json={"ticker": "NOPE", "sector": "Other", "type": "stock"}, headers=headers)
        assert conflicted.status_code == 409, conflicted.text
        assert [row["ticker"] for row in server._saved_watchlist_items()] == ["EXTERNAL"]
        server._watchlist_txn_path().unlink()

        assert server._canonical_sector_key("Technology") == server._canonical_sector_key("Information Technology")
        assert server._canonical_sector_key("XLK") == server._canonical_sector_key("Technology")

        assert server._validate_scout_sectors(list(server.SCOUT_SECTOR_LABELS)) == list(server.SCOUT_SECTOR_LABELS)
        try:
            server._validate_scout_sectors([*server.SCOUT_SECTOR_LABELS, "INVALID"])
            raise AssertionError("unknown discovery sector should be rejected")
        except server.HTTPException as exc:
            assert exc.status_code == 400
        six = [{"ticker": f"STK{i}", "sector": "Technology", "type": "stock"} for i in range(6)]
        (data / "watchlist.json").write_text(json.dumps(six), encoding="utf-8")
        (data / "my_book.json").write_text(json.dumps({"positions": []}), encoding="utf-8")
        wide_scope = c.post("/api/runs/manifest", json={
            "confirm": False, "run_agents": False, "analysis_only": True,
            "include_watchlist": True, "no_llm": False, "analysis_date": "",
            "since": "", "tickers": [row["ticker"] for row in six] + ["STK0"],
        })
        assert wide_scope.status_code == 200, wide_scope.text
        assert wide_scope.json()["manifest"]["fresh_analysis_tickers"] == [row["ticker"] for row in six]
        assert [stage["id"] for stage in wide_scope.json()["manifest"]["stages"]] == [
            f"ANL:{row['ticker']}" for row in six]
        sector_aliases = ["Technology", "Information Technology", "XLK"]
        ten = [{"ticker": f"STK{i}", "sector": sector_aliases[i % len(sector_aliases)], "type": "stock"}
               for i in range(10)]
        (data / "watchlist.json").write_text(json.dumps(ten), encoding="utf-8")
        assert len(server._sector_stock_tickers("Technology")) == 10
        assert len(server._sector_stock_tickers("XLK")) == 10
        capped = c.post("/api/watchlist", json={"ticker": "STK10", "sector": "Technology", "type": "stock"}, headers=headers)
        assert capped.status_code == 400, capped.text
        etf_at_stock_cap = c.post("/api/watchlist", json={"ticker": "TECHF", "sector": "Technology", "type": "etf"}, headers=headers)
        assert etf_at_stock_cap.status_code == 200, etf_at_stock_cap.text
        original_spawn = server._spawn_run
        spawned = []
        server._spawn_run = lambda _meta, _args: spawned.append(_args)
        original_public_payload = server.agent_config.public_payload
        def scout_without_price(snapshot=None):
            payload = original_public_payload(snapshot=snapshot)
            for seat in payload.get("seats", []):
                if seat.get("id") == "theme_scout":
                    seat["est_cost_usd"] = None
            return payload
        server.agent_config.public_payload = scout_without_price
        try:
            scout_request = {"mode": "weekly", "include_llm": True, "single_call": True,
                             "sectors": ["XLK", "XLY", "XLV"]}
            scout_preview = c.post("/api/theme-scout/manifest", json=scout_request)
            assert scout_preview.status_code == 200, scout_preview.text
            saved_targets_text = server.TARGETS.read_text(encoding="utf-8")
            server._write_json(server.TARGETS, {"trade_policy": {"fee_per_order_usd": -1}})
            invalid_scout_policy = c.post("/api/theme-scout/manifest", json=scout_request)
            assert invalid_scout_policy.status_code == 400, invalid_scout_policy.text
            server.TARGETS.write_text(saved_targets_text, encoding="utf-8")
            scout_manifest = scout_preview.json()["manifest"]
            assert scout_manifest["single_call"] and scout_manifest["model"]
            assert scout_manifest["cost_estimate"]["verified_current"] is False
            assert scout_manifest["cost_estimate"]["amount_usd"] is None
            assert scout_manifest["cost_estimate"]["source"] == "unavailable"
            assert "no local price and token estimate" in scout_manifest["cost_estimate"]["note"]
            assert scout_manifest["spending_controls"]["weekly_budget_enabled"] is False
            scout_scope = scout_manifest["model_scope"]
            assert scout_scope["selected_sector_etfs"] == [
                {"ticker": "XLK", "sector": "Information Technology"},
                {"ticker": "XLY", "sector": "Consumer Cyclical"},
                {"ticker": "XLV", "sector": "Healthcare"},
            ], scout_scope
            assert "STK0" in scout_scope["saved_candidates"] and "TECHF" in scout_scope["saved_candidates"], scout_scope
            assert scout_scope["dynamic_discovery"]["max_stock_tickers_per_sector"] == 20
            app_js = (HERE / "static" / "app.js").read_text(encoding="utf-8")
            assert "scope.selected_sector_etfs" in app_js and "Current holdings" in app_js
            assert "Weekly spending check" in app_js and 'spending.weekly_budget_enabled === false ? "Disabled"' in app_js
            assert "Possible new tickers" in app_js and "scope.dynamic_discovery?.note" in app_js
            html = (HERE / "static" / "index.html").read_text(encoding="utf-8")
            assert "configured scout model" in html and "Include the Sol call" not in html
            assert "Estimated cost" in app_js and "Actual provider charges may differ." in app_js
            assert '"Sol call is paid"' not in app_js
            assert "Weekly scout included the configured model call" in app_js
            server_py = (HERE / "server.py").read_text(encoding="utf-8")
            assert "weekly configured model call" in server_py
            queued = c.post("/api/theme-scout", json={**scout_request,
                "manifest_sha256": scout_preview.json()["manifest_sha256"], "confirm": True}, headers=headers)
            assert queued.status_code == 200, queued.text
            run_args = queued.json()["run"]["args"]
            sector_start = run_args.index("--scout-sectors")
            assert run_args[sector_start + 1:sector_start + 3] == ["XLK", "XLY"], run_args
            assert "--scout-single-call" in run_args and "--manifest-input-fingerprint" in run_args
            stale_scout = c.post("/api/theme-scout", json={**scout_request,
                "manifest_sha256": scout_preview.json()["manifest_sha256"], "confirm": True}, headers=headers)
            assert stale_scout.status_code == 200, stale_scout.text
            scout_changed = c.post("/api/theme-scout", json={**scout_request, "sectors": ["XLY", "XLK"],
                "manifest_sha256": scout_preview.json()["manifest_sha256"], "confirm": True}, headers=headers)
            assert scout_changed.status_code == 409, scout_changed.text
            too_many_sectors = c.post("/api/theme-scout", json={"mode": "screen", "sectors":
                                                                 [*server.SCOUT_SECTOR_LABELS, "ZZZ"],
                                                                 "confirm": True}, headers=headers)
            assert too_many_sectors.status_code == 400, too_many_sectors.text
        finally:
            server.agent_config.public_payload = original_public_payload
            server._spawn_run = original_spawn

        # Restore the runner fixture after API-specific portfolio assertions.
        (data / "my_book.json").write_text(json.dumps({"positions": [{"ticker": "AAA"}]}), encoding="utf-8")
        (data / "watchlist.json").write_text(json.dumps([{"ticker": "AAA"}]), encoding="utf-8")

        # Exercise the runner using fake add-on scripts: no provider/network access.
        fake_ta = tmp / "fake-ta"
        fm = fake_ta / "addons" / "fund_manager"
        fm.mkdir(parents=True)
        real_addons = HERE.parent / "TradingAgents" / "addons"
        (fake_ta / "addons" / "portfolio_book.py").write_text(
            (real_addons / "portfolio_book.py").read_text(encoding="utf-8"), encoding="utf-8")
        (fm / "trade_validation.py").write_text(
            (real_addons / "fund_manager" / "trade_validation.py").read_text(encoding="utf-8"),
            encoding="utf-8")
        symbols = fake_ta / "tradingagents" / "dataflows"
        symbols.mkdir(parents=True)
        (fake_ta / "tradingagents" / "__init__.py").write_text("\n", encoding="utf-8")
        (symbols / "__init__.py").write_text("\n", encoding="utf-8")
        (symbols / "symbols.py").write_text("def normalize_symbol(value): return value\ndef safe_ticker_component(value): return value\n", encoding="utf-8")
        (fake_ta / "pandas.py").write_text("\n", encoding="utf-8")
        (fake_ta / "yfinance.py").write_text("\n", encoding="utf-8")
        for module in ("langchain_core", "langgraph", "langchain_openai", "langchain_anthropic",
                       "langchain_google_genai", "stockstats"):
            (fake_ta / f"{module}.py").write_text("\n", encoding="utf-8")
        (fake_ta / "addons" / "cost_ledger.py").write_text("raise SystemExit('must not price no-LLM run')\n", encoding="utf-8")
        (fm / "preflight.py").write_text(
            "import sys\nprint('ANALYSIS_DATE=2025-01-02')\nprint('PREFLIGHT_STATUS=ok')\n", encoding="utf-8")
        (fm / "fund_manager.py").write_text(
            "import os, pathlib, sys\n"
            "assert '--no-llm' in sys.argv\n"
            "assert pathlib.Path(os.environ['TRADINGAGENTS_RESULTS_DIR']).is_absolute()\n"
            "pathlib.Path(os.environ['FM_DATA_ROOT'], 'offline-run.txt').write_text('ok')\n", encoding="utf-8")
        (fm / "my_book.json").write_text("{}", encoding="utf-8")
        (fm / "targets.json").write_text("{}", encoding="utf-8")
        (fake_ta / "addons" / "agent_config.py").write_text(
            "from pathlib import Path\n"
            "def config_path(): return Path(__file__).with_name('agent_config.json')\n"
            "def models_path(): return Path(__file__).with_name('openrouter_models.json')\n"
            "def public_payload(snapshot=None): return {'seats': [], 'models': []}\n",
            encoding="utf-8")
        shutil.copy2(real_addons / "model_inventory.py", fake_ta / "addons" / "model_inventory.py")
        (fake_ta / "addons" / "agent_config.json").write_text("{}\n", encoding="utf-8")
        (fake_ta / "addons" / "openrouter_models.json").write_text('{"models":[]}\n', encoding="utf-8")
        (data / "my_book.json").write_text(json.dumps({
            "positions": [{"ticker": "AAA", "quantity": 1}], "cash": 0, "currency": "USD"}), encoding="utf-8")
        run = subprocess.run([
            sys.executable, str(HERE / "run_analysis.py"), "--ta-root", str(fake_ta), "--no-llm",
            "--run-agents", "--include-watchlist", "--tickers", "AAA",
        ], env={**os.environ, "FM_DATA_ROOT": str(data)}, cwd=fake_ta, text=True,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=20)
        assert run.returncode == 0, run.stdout
        assert "STAGE=native:" not in run.stdout, run.stdout
        assert (data / "offline-run.txt").is_file(), run.stdout
        assert (data / "offline-run.txt").read_text(encoding="utf-8") == "ok", run.stdout
        from run_inputs import fingerprint as fingerprint_run_inputs
        expected_inputs = fingerprint_run_inputs(data, fake_ta, {
            "agent_config": fake_ta / "addons" / "agent_config.json",
            "model_rates": fake_ta / "addons" / "openrouter_models.json",
            "argus_runner": HERE / "run_analysis.py",
            "argus_run_inputs": HERE / "run_inputs.py",
        }, model_rate_inventory=[])["sha256"]
        expected_profile_inputs = fingerprint_run_inputs(data, fake_ta, {
            "agent_config": fake_ta / "addons" / "agent_config.json",
            "model_rates": fake_ta / "addons" / "openrouter_models.json",
            "argus_runner": HERE / "run_analysis.py",
            "argus_run_inputs": HERE / "run_inputs.py",
        }, include_research_profile=True, model_rate_inventory=[])["sha256"]
        verified = subprocess.run([
            sys.executable, str(HERE / "run_analysis.py"), "--ta-root", str(fake_ta),
            "--data-root", str(data), "--manifest-input-fingerprint", expected_inputs,
            "--manifest-analysis-tickers-json", "[]", "--no-llm",
        ], env=os.environ.copy(), cwd=fake_ta, text=True,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=20)
        assert verified.returncode == 0, verified.stdout
        wrong_scope = subprocess.run([
            sys.executable, str(HERE / "run_analysis.py"), "--ta-root", str(fake_ta),
            "--data-root", str(data), "--manifest-input-fingerprint", expected_profile_inputs,
            "--manifest-analysis-tickers-json", '["BBB"]', "--run-agents", "--tickers", "AAA",
        ], env=os.environ.copy(), cwd=fake_ta, text=True,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=20)
        assert wrong_scope.returncode == 78 and "selected ticker scope changed" in wrong_scope.stdout, wrong_scope.stdout
        before_book = (data / "my_book.json").read_bytes()
        changed_book = json.loads(before_book)
        changed_book["positions"][0]["quantity"] = 99
        (data / "my_book.json").write_text(json.dumps(changed_book), encoding="utf-8")
        rejected = subprocess.run([
            sys.executable, str(HERE / "run_analysis.py"), "--ta-root", str(fake_ta),
            "--data-root", str(data), "--manifest-input-fingerprint", expected_inputs,
            "--manifest-analysis-tickers-json", "[]", "--no-llm",
        ], env=os.environ.copy(), cwd=fake_ta, text=True,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=20)
        assert rejected.returncode == 78 and "changed after review" in rejected.stdout, rejected.stdout
        (data / "my_book.json").write_bytes(before_book)
        scout_dir = fake_ta / "addons" / "theme_scout"
        scout_dir.mkdir(parents=True)
        (scout_dir / "theme_scout.py").write_text(
            "import json, os, pathlib, sys\n"
            "pathlib.Path(os.environ['FM_DATA_ROOT'], 'scout-args.json').write_text(json.dumps(sys.argv))\n",
            encoding="utf-8")
        scoped = subprocess.run([
            sys.executable, str(HERE / "run_analysis.py"), "--ta-root", str(fake_ta),
            "--scout-mode", "screen", "--scout-sectors", "XLK", "XLY",
        ], env={**os.environ, "FM_DATA_ROOT": str(data)}, cwd=fake_ta, text=True,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=20)
        assert scoped.returncode == 0, scoped.stdout
        scout_args = json.loads((data / "scout-args.json").read_text(encoding="utf-8"))
        sector_at = scout_args.index("--sectors")
        assert scout_args[sector_at + 1:sector_at + 3] == ["XLK", "XLY"] and "--screen" in scout_args, scout_args

        retired = market_before["default_model"]
        replacement = "openai/gpt-6.2-sol"
        current_agents = c.get("/api/agents").json()["seats"]
        assert c.put("/api/models", json={"id": replacement, "saved": True},
                     headers=headers).status_code == 200
        assignments = {seat["id"]: {**seat, "model": replacement}
                       for seat in current_agents if seat["model"] == retired or seat["default_model"] == retired}
        swapped = c.put("/api/agents", json={"seats": assignments}, headers=headers)
        assert swapped.status_code == 200, swapped.text
        removed_default = c.put("/api/models", json={"id": retired, "saved": False}, headers=headers)
        assert removed_default.status_code == 200, removed_default.text
        assert retired not in removed_default.json()["saved_models"]
        refused = c.put("/api/agents", json={"seats": {"market": {"model": retired}}}, headers=headers)
        assert refused.status_code == 409, refused.text
        partial_save = c.put("/api/agents", json={"seats": {}}, headers=headers)
        assert partial_save.status_code == 200, partial_save.text
        agents_after = partial_save.json()
        assert all(seat["model"] == replacement for seat in agents_after["seats"]
                   if seat["id"] in assignments)
        assert retired not in {row["id"] for row in agents_after["models"]}
        print("argus check_offline: ok")
        print(f"  log events {len(log) + 2}, spend {s['spent_usd']} of {s['budget_usd']}")
        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
