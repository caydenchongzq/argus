"""
Argus — local dashboard for TradingAgents.
Reads TradingAgents data; never modifies TradingAgents source.
Binds to 127.0.0.1 only. Never exposes .env values.
"""
from __future__ import annotations

import json
import math
import hashlib
import os
import re
import sys
import secrets
import subprocess
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.base import BaseHTTPMiddleware

if os.name == "nt":
    import msvcrt
else:
    import fcntl

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------

ROOT = Path(__file__).resolve().parent
STATIC = ROOT / "static"
DEFAULT_TA = Path(r"D:\software development\trading\TradingAgents") if os.name == "nt" else ROOT.parent / "TradingAgents"
TA_ROOT = Path(os.environ.get("TRADINGAGENTS_ROOT", str(DEFAULT_TA))).resolve()
DATA = TA_ROOT / "data"
BOOK = DATA / "my_book.json"
TARGETS = DATA / "targets.json"
WATCHLIST = DATA / "watchlist.json"
ADDONS = TA_ROOT / "addons"
if str(ADDONS) not in sys.path:
    sys.path.insert(0, str(ADDONS))
import agent_config  # noqa: E402
from run_inputs import fingerprint as _fingerprint_run_inputs, research_profile_paths  # noqa: E402
REPORTS_DIR = DATA / "logs" / "reports"
FUND_DIR = DATA / "fund_manager"
STOCK_PROFILES_DIR = DATA / "stock_profiles"
RUNNER = ROOT / "run_analysis.py"
RUNS_DIR = Path(os.environ.get("DASHBOARD_RUNS_DIR", str(ROOT / "runs"))).resolve()
RUNS_DIR.mkdir(parents=True, exist_ok=True)

RATING_RE = re.compile(r"(?im)^-\s*Rating:\s*(.+?)\s*$")
REPORT_DIR_RE = re.compile(r"^(.+)_(\d{8})_(\d{6})$")
LEGACY_AGENT_MODELS = (
    "openai/gpt-6.1-sol", "openai/gpt-6-luna", "anthropic/claude-opus-5.5",
    "deepseek/deepseek-v4.1-flash-1017", "moonshotai/kimi-k3", "moonshotai/kimi-k3.1-pro",
    "google/gemini-4-argon", "openai/gpt-6.1-terra", "openai/gpt-6-astra",
)
_MODEL_REFRESH_LOCK = threading.Lock()
_STOCK_PROFILE_LOCKS: dict[str, threading.Lock] = {}
_STOCK_PROFILE_LOCKS_GUARD = threading.Lock()
_STOCK_PROFILE_TIMEOUT_SECONDS = 180
_STOCK_PROFILE_OPENBB_UNAVAILABLE_EXIT = 3

app = FastAPI(title="Argus", docs_url=None, redoc_url=None)

DEFAULT_MAX_CANDIDATES = 100
DEFAULT_MAX_STOCKS_PER_SECTOR = 10


@app.on_event("startup")
def recover_watchlist_transaction_on_startup():
    if _watchlist_txn_path().is_file():
        with _data_write_lock():
            _recover_watchlist_transaction()

# Per-process confirm token. The page reads it from GET /api/session (same origin only)
# and must send it back as X-Argus-Confirm on POST /api/runs. A foreign page cannot
# read it, and the host check below rejects a DNS-rebinding Host.
CONFIRM_TOKEN = secrets.token_urlsafe(32)
_ALLOWED_HOSTS = {"127.0.0.1", "localhost", "::1"}
_BIND_HOST = os.environ.get("ARGUS_HOST", "127.0.0.1").strip()
if _BIND_HOST in ("0.0.0.0", "::", ""):
    raise RuntimeError("ARGUS_HOST must be a specific interface address; wildcard binding is disabled")
_ALLOWED_HOSTS.add(_BIND_HOST.lower())


class _LocalHostMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        host = (request.headers.get("host") or "").strip().lower()
        if host.startswith("["):
            name = host.split("]")[0].strip("[]")
        else:
            name = host.split(":")[0]
        if name not in _ALLOWED_HOSTS:
            return JSONResponse({"detail": "Host not allowed"}, status_code=400)
        if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
            origin = request.headers.get("origin")
            if origin:
                expected = f"{request.url.scheme}://{host}"
                if origin.rstrip("/").lower() != expected.lower():
                    return JSONResponse({"detail": "Origin not allowed"}, status_code=403)
        return await call_next(request)


app.add_middleware(_LocalHostMiddleware)


def _require_confirm_token(request: Request) -> None:
    got = request.headers.get("x-argus-confirm") or ""
    if len(got) != len(CONFIRM_TOKEN) or not secrets.compare_digest(got, CONFIRM_TOKEN):
        raise HTTPException(401, "This action requires the X-Argus-Confirm token from GET /api/session")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _read_json(path: Path) -> Any:
    if not path.exists():
        raise HTTPException(404, f"Not found: {path.name}")
    return json.loads(path.read_text(encoding="utf-8"))


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)


def _write_watchlist_items(items: list[dict]) -> None:
    """Replace rows while retaining an existing JSON wrapper and its metadata."""
    payload: Any = items
    if WATCHLIST.is_file():
        raw = _read_json(WATCHLIST)
        if isinstance(raw, dict):
            key = next((name for name in ("items", "candidates", "watchlist", "tickers")
                        if isinstance(raw.get(name), list)), "items")
            payload = {**raw, key: items}
    _write_json(WATCHLIST, payload)


def _watchlist_txn_path() -> Path:
    return DATA / ".watchlist_transaction.json"


def _recover_watchlist_transaction() -> None:
    """Finish a prepared watchlist replacement and its event group after a crash."""
    journal = _watchlist_txn_path()
    if not journal.is_file():
        return
    state = _read_json(journal)
    current = _saved_watchlist_items()
    encode = lambda rows: json.dumps(rows, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    current_state = encode(current)
    before_state = encode(state["before"])
    after_state = encode(state["after"])
    if current_state not in {before_state, after_state}:
        raise HTTPException(409, "A pending watchlist transaction conflicts with the saved list; resolve it before making changes")
    if current_state == before_state:
        _write_watchlist_items(state["after"])
    import watchlist_log
    events = watchlist_log.read_events(DATA)
    present = {(row.get("transaction_id"), row.get("transaction_index")) for row in events}
    for index, event in enumerate(state.get("events") or []):
        key = (state["transaction_id"], index)
        if key in present:
            continue
        watchlist_log.append_event(DATA, {**event, "transaction_id": key[0], "transaction_index": index})
    journal.unlink(missing_ok=True)


def _commit_watchlist_transaction(before: list[dict], after: list[dict], events: list[dict], transaction_id: str) -> None:
    _write_json(_watchlist_txn_path(), {"transaction_id": transaction_id, "before": before,
                                       "after": after, "events": events})
    _recover_watchlist_transaction()


@contextmanager
def _data_write_lock():
    """Coordinate short portfolio-data writes with the long-running analysis runner."""
    path = DATA / ".argus-run.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as lock:
        if os.name == "nt":
            lock.seek(0)
            if lock.read(1) == b"":
                lock.write(b"0")
                lock.flush()
            lock.seek(0)
            try:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise HTTPException(409, "An analysis is running; try again after it finishes") from exc
        else:
            try:
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise HTTPException(409, "An analysis is running; try again after it finishes") from exc
        try:
            _recover_watchlist_transaction()
            yield
        finally:
            if os.name == "nt":
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def _safe_ticker(t: str) -> str:
    t = (t or "").strip().upper()
    if not re.fullmatch(r"[A-Z0-9.\-]{1,12}", t):
        raise HTTPException(400, f"Invalid ticker: {t!r}")
    return t


def _stock_profile_ticker(value: str) -> str:
    ticker = _safe_ticker(value)
    if ticker.startswith("-"):
        raise HTTPException(400, "Invalid ticker")
    return ticker.replace(".", "-")


def _stock_profile_path(ticker: str) -> Path:
    return STOCK_PROFILES_DIR / f"{ticker}.json"


def _reject_stock_profile_constant(value: str):
    raise ValueError(f"Invalid JSON numeric constant: {value}")


def _stock_profile_json_float(value: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("Non-finite JSON number")
    return number


def _stock_profile_json_object(pairs: list[tuple[str, Any]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON object key")
        result[key] = value
    return result


def _validate_stock_profile(profile: Any, ticker: str) -> dict:
    required = {"schema_version", "ticker", "refreshed_at", "status", "company", "quote",
                "metrics", "annual_facts", "scores", "sources"}
    if not isinstance(profile, dict) or not required.issubset(profile):
        raise ValueError("Stock Profile snapshot is incomplete")
    version = profile["schema_version"]
    if type(version) is not int or version not in {1, 2} or profile["ticker"] != ticker:
        raise ValueError("Stock Profile snapshot has an invalid schema or ticker")
    valid_statuses = {"partial", "complete"} if version == 1 else {
        "scored", "out_of_scope", "insufficient_data"
    }
    if not isinstance(profile["status"], str) or profile["status"] not in valid_statuses:
        raise ValueError("Stock Profile snapshot has an invalid status")
    try:
        timestamp = datetime.fromisoformat(profile["refreshed_at"].replace("Z", "+00:00"))
    except (AttributeError, TypeError, ValueError) as exc:
        raise ValueError("Stock Profile snapshot has an invalid refresh time") from exc
    if timestamp.tzinfo is None:
        raise ValueError("Stock Profile refresh time must include a timezone")
    company = profile["company"]
    company_keys = {"name", "exchange", "currency", "quote_type", "eligible", "scope_message"}
    if version == 1:
        company_keys.add("sec_identity")
    if (not isinstance(company, dict) or not company_keys.issubset(company)
            or not isinstance(company.get("name"), str)
            or not isinstance(company.get("eligible"), bool)
            or not isinstance(company.get("scope_message"), str)):
        raise ValueError("Stock Profile snapshot lacks verified company identity")
    if version == 1:
        sec_identity = company.get("sec_identity")
        if not isinstance(sec_identity, dict) or not {"domestic", "security_title", "ticker_count", "jurisdiction"}.issubset(sec_identity):
            raise ValueError("Stock Profile snapshot lacks SEC identity evidence")
    else:
        reason = profile.get("status_reason")
        if not isinstance(reason, str) or (not company["eligible"] and not reason.strip()):
            raise ValueError("Stock Profile snapshot lacks a status reason")
        if ((profile["status"] == "scored" and not company["eligible"])
                or (profile["status"] == "out_of_scope" and company["eligible"])):
            raise ValueError("Stock Profile status conflicts with eligibility")
        if not isinstance(company.get("multi_class"), bool):
            raise ValueError("Stock Profile snapshot has invalid multi-class status")
        if "cik" in company and company["cik"] is not None and not isinstance(company["cik"], str):
            raise ValueError("Stock Profile snapshot has an invalid CIK")
    if not all(isinstance(profile[key], dict) for key in ("quote", "metrics", "annual_facts", "scores")):
        raise ValueError("Stock Profile snapshot has invalid data sections")
    if not {"price", "currency", "as_of"}.issubset(profile["quote"]):
        raise ValueError("Stock Profile snapshot lacks quote fields")
    if not {"market_cap", "revenue_cagr_3y"}.issubset(profile["metrics"]):
        raise ValueError("Stock Profile snapshot lacks metric fields")
    if not isinstance(profile["sources"], list):
        raise ValueError("Stock Profile snapshot has invalid sources")
    annual_keys = {"revenue", "net_income", "gross_profit", "operating_cash_flow",
                   "investing_cash_flow", "capital_expenditure", "free_cash_flow"}
    if not annual_keys.issubset(profile["annual_facts"]):
        raise ValueError("Stock Profile snapshot lacks annual facts sections")
    if any(not isinstance(profile["annual_facts"][key], list) for key in annual_keys):
        raise ValueError("Stock Profile annual facts must be lists")
    if version == 2:
        v2_annual_keys = {"operating_income", "interest_expense", "diluted_eps",
                          "dividends_per_share", "diluted_shares"}
        if not v2_annual_keys.issubset(profile["annual_facts"]):
            raise ValueError("Stock Profile v2 snapshot lacks annual facts sections")
        for key, facts in profile["annual_facts"].items():
            if not isinstance(key, str) or not isinstance(facts, list):
                raise ValueError("Stock Profile v2 annual facts must be named lists")
            for fact in facts:
                if (not isinstance(fact, dict)
                        or not isinstance(fact.get("source"), str)
                        or not fact["source"].strip()
                        or type(fact.get("fiscal_year")) is not int):
                    raise ValueError("Stock Profile v2 annual facts require a source and fiscal year")
    scores = profile["scores"]
    if version == 2:
        _validate_stock_profile_v2_scores(scores, company["eligible"])
        return profile
    for name, denominator in (("growth", 19), ("dividend", 12)):
        score = scores.get(name)
        if not isinstance(score, dict) or score.get("denominator") != denominator:
            raise ValueError("Stock Profile snapshot lacks complete checklist coverage")
        if not isinstance(score.get("criteria"), list) or len(score["criteria"]) != denominator:
            raise ValueError("Stock Profile snapshot lacks complete checklist criteria")
        criterion_keys = {"id", "status", "value", "unit", "periods", "source", "source_url", "reason"}
        if any(not isinstance(row, dict) or not criterion_keys.issubset(row) for row in score["criteria"]):
            raise ValueError("Stock Profile snapshot has incomplete checklist evidence")
        if any(type(score.get(field)) is not int for field in ("supported", "refuted", "unresolved", "assessed")):
            raise ValueError("Stock Profile snapshot has invalid checklist counts")
        if score["supported"] + score["refuted"] + score["unresolved"] != denominator:
            raise ValueError("Stock Profile checklist counts do not match its denominator")
        if score["assessed"] != score["supported"] + score["refuted"]:
            raise ValueError("Stock Profile assessed count does not match its criteria")
        if not company["eligible"] and (score["supported"] or score["refuted"] or score["unresolved"] != denominator):
            raise ValueError("An ineligible instrument cannot receive a company score")
    return profile


_STOCK_PROFILE_CHECKS = {
    "growth": (19, {"G2", "G3", "G6", "G9", "G11", "G12", "G16", "G19"}, 13),
    "dividend": (12, {"D2", "D3", "D4", "D5", "D6", "D7", "D8", "D10", "D11", "D12"}, 7),
}
_STOCK_PROFILE_NOT_COUNTED_REASONS = {
    "not_applicable", "missing_data", "mixed_result", "judgement", "peer"
}
_STOCK_PROFILE_UNSCORED_IDS = {
    "judgement": {"D1", "D9", "G1", "G4", "G13", "G14", "G15", "G17", "G18"},
    "peer": {"G5", "G7", "G8", "G10"},
}


def _validate_stock_profile_v2_scores(scores: dict, eligible: bool) -> None:
    if not isinstance(scores, dict):
        raise ValueError("Stock Profile snapshot has invalid scores")
    for name, (denominator, automated, target) in _STOCK_PROFILE_CHECKS.items():
        score = scores.get(name)
        if not isinstance(score, dict) or not isinstance(score.get("criteria"), list):
            raise ValueError("Stock Profile snapshot lacks track criteria")
        criteria = score["criteria"]
        if len(criteria) != denominator:
            raise ValueError("Stock Profile snapshot has an invalid criterion count")
        ids = [item.get("id") if isinstance(item, dict) else None for item in criteria]
        if any(not isinstance(identifier, str) for identifier in ids):
            raise ValueError("Stock Profile snapshot has invalid criterion identifiers")
        expected_ids = {f"{name[0].upper()}{index}" for index in range(1, denominator + 1)}
        if len(set(ids)) != denominator or set(ids) != expected_ids:
            raise ValueError("Stock Profile snapshot has invalid criterion identifiers")
        passed = evaluable = not_applicable = 0
        for item in criteria:
            criterion_keys = {"id", "status", "value", "unit", "periods", "source",
                              "source_url", "reason", "reason_category"}
            if not isinstance(item, dict) or not criterion_keys.issubset(item):
                raise ValueError("Stock Profile snapshot has incomplete criterion status")
            if not isinstance(item["periods"], list):
                raise ValueError("Stock Profile criterion periods must be a list")
            status = item["status"]
            reason = item["reason_category"]
            identifier = item["id"]
            if not isinstance(status, str):
                raise ValueError("Stock Profile snapshot has an invalid criterion status")
            if reason is not None and not isinstance(reason, str):
                raise ValueError("Not-counted criterion has an invalid reason")
            if not isinstance(item["reason"], str) or not item["reason"].strip():
                raise ValueError("Stock Profile criterion lacks a reason")
            expected_unscored = next(
                (category for category, identifiers in _STOCK_PROFILE_UNSCORED_IDS.items()
                 if identifier in identifiers), None
            )
            if expected_unscored:
                if status != "not_counted" or reason != expected_unscored:
                    raise ValueError("Unscored criterion has an invalid status or category")
                continue
            if status in {"pass", "fail"}:
                if reason is not None:
                    raise ValueError("Evaluated criteria cannot have a not-counted reason")
                evaluable += identifier in automated
                passed += status == "pass" and identifier in automated
            elif status == "not_counted":
                if reason not in _STOCK_PROFILE_NOT_COUNTED_REASONS:
                    raise ValueError("Not-counted criterion has an invalid reason")
                if reason == "not_applicable" and identifier in automated:
                    not_applicable += 1
                if identifier not in automated and reason not in {"judgement", "peer"}:
                    raise ValueError("Unscored criterion has an invalid category")
                if identifier in automated and reason in {"judgement", "peer"}:
                    raise ValueError("Automated criterion has an invalid category")
                if not eligible and identifier in automated and reason != "missing_data":
                    raise ValueError("Ineligible snapshots cannot evaluate automated criteria")
            else:
                raise ValueError("Stock Profile snapshot has an invalid criterion status")
        applicable = len(automated) - not_applicable
        if not eligible and evaluable:
            raise ValueError("Ineligible instruments cannot receive a score")
        expected_applicable = score.get("applicable")
        expected_evaluable = score.get("evaluable")
        expected_passed = score.get("passed")
        if any(type(value) is not int for value in (expected_applicable, expected_evaluable, expected_passed)):
            raise ValueError("Stock Profile snapshot has invalid track counts")
        if (expected_applicable, expected_evaluable, expected_passed) != (applicable, evaluable, passed):
            raise ValueError("Stock Profile track counts do not match its criteria")
        threshold = target / denominator
        ratio = passed / evaluable if evaluable else None
        coverage = evaluable / applicable if applicable else None
        verdict = ("Insufficient data" if not eligible or applicable == 0 or evaluable * 5 < applicable * 4
                   else "Good" if passed * denominator >= evaluable * target else "Below target")
        fractions = (("threshold", threshold), ("ratio", ratio), ("coverage", coverage))
        for field, expected in fractions:
            actual = score.get(field)
            if expected is None:
                valid = actual is None
            else:
                valid = (type(actual) in {int, float} and math.isfinite(actual)
                         and actual == expected)
            if not valid:
                raise ValueError("Stock Profile score ratios do not match its criteria")
        if score.get("verdict") != verdict or score.get("label") != "Automated screen, not a buy signal":
            raise ValueError("Stock Profile verdict does not match its criteria")


def _stock_profile_lock(ticker: str) -> threading.Lock:
    with _STOCK_PROFILE_LOCKS_GUARD:
        return _STOCK_PROFILE_LOCKS.setdefault(ticker, threading.Lock())


def _read_stock_profile(ticker: str) -> dict | None:
    path = _stock_profile_path(ticker)
    if not path.is_file():
        return None
    try:
        profile = json.loads(path.read_text(encoding="utf-8"), parse_constant=_reject_stock_profile_constant,
                             parse_float=_stock_profile_json_float,
                             object_pairs_hook=_stock_profile_json_object)
    except (OSError, ValueError) as exc:
        raise HTTPException(500, "Saved Stock Profile snapshot is unreadable") from exc
    try:
        return _validate_stock_profile(profile, ticker)
    except ValueError as exc:
        raise HTTPException(500, "Saved Stock Profile snapshot is invalid")


def _stock_profile_python() -> Path:
    override = os.environ.get("TRADINGAGENTS_PYTHON", "").strip()
    if override:
        return Path(override)
    candidates = (
        TA_ROOT / ".venv" / "Scripts" / "python.exe",
        TA_ROOT / ".venv" / "bin" / "python",
    )
    return next((candidate for candidate in candidates if candidate.is_file()), Path(sys.executable))


def _stock_profile_environment() -> dict[str, str]:
    allowed = {
        "PATH", "HOME", "USERPROFILE", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "TMPDIR",
        "LANG", "LC_ALL", "TZ", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
        "http_proxy", "https_proxy", "all_proxy", "no_proxy", "SSL_CERT_FILE", "SSL_CERT_DIR",
        "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE", "OPENBB_API_URL",
    }
    environment = {key: value for key, value in os.environ.items() if key in allowed}
    environment["TRADINGAGENTS_ROOT"] = str(TA_ROOT)
    environment["TRADINGAGENTS_CACHE_DIR"] = str(DATA / "stock_profile_cache")
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    return environment


def _refresh_stock_profile(ticker: str) -> dict:
    STOCK_PROFILES_DIR.mkdir(parents=True, exist_ok=True)
    output = STOCK_PROFILES_DIR / f".{ticker}.{uuid.uuid4().hex}.tmp.json"
    command = [str(_stock_profile_python()), "-m", "tradingagents.stock_profile", ticker,
               "--output", str(output)]
    try:
        result = subprocess.run(command, cwd=TA_ROOT, capture_output=True, text=True,
                                timeout=_STOCK_PROFILE_TIMEOUT_SECONDS, check=False,
                                env=_stock_profile_environment())
        if result.returncode:
            detail = (result.stderr or "").lower()
            if (result.returncode == _STOCK_PROFILE_OPENBB_UNAVAILABLE_EXIT
                    and ("timed out" in detail or "timeout" in detail)):
                raise RuntimeError("Public data source timed out. Try again later.")
            if result.returncode == _STOCK_PROFILE_OPENBB_UNAVAILABLE_EXIT:
                raise RuntimeError("OpenBB is unavailable. Try again later.")
            if "429" in detail or "rate limit" in detail or "too many requests" in detail:
                raise RuntimeError("Public data source is rate limited. Try again later.")
            if "timed out" in detail or "timeout" in detail:
                raise RuntimeError("Public data source timed out. Try again later.")
            raise RuntimeError("Public data refresh failed. The saved snapshot remains available.")
        try:
            profile = json.loads(output.read_text(encoding="utf-8"), parse_constant=_reject_stock_profile_constant,
                                 parse_float=_stock_profile_json_float,
                                 object_pairs_hook=_stock_profile_json_object)
        except (OSError, ValueError) as exc:
            raise RuntimeError("Stock Profile worker returned no valid snapshot") from exc
        try:
            _validate_stock_profile(profile, ticker)
        except ValueError as exc:
            raise RuntimeError("Stock Profile worker returned an incomplete snapshot") from exc
        os.replace(output, _stock_profile_path(ticker))
        return profile
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("Stock Profile refresh timed out") from exc
    finally:
        output.unlink(missing_ok=True)


def _first_file(folder: Path, names: list[str]) -> Optional[Path]:
    for name in names:
        p = folder / name
        if p.is_file():
            return p
    return None


def _newest_file(folder: Path, names: list[str]) -> Optional[Path]:
    existing = [folder / name for name in names if (folder / name).is_file()]
    if not existing:
        return None
    return max(existing, key=lambda p: p.stat().st_mtime)


def _fm_runs() -> list[dict]:
    """Legacy date folders and timestamped date/HHMMSS_id folders, newest file first."""
    if not FUND_DIR.exists():
        return []
    found = []
    for date_dir in FUND_DIR.iterdir():
        if not date_dir.is_dir() or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date_dir.name):
            continue
        folders = [date_dir]
        for child in date_dir.iterdir():
            if child.is_dir() and re.fullmatch(r"\d{6}_[A-Za-z0-9]+", child.name):
                folders.append(child)
        for folder in folders:
            report = _first_file(folder, ["portfolio_report.json", "portfolio_snapshot.json"])
            md = _first_file(folder, ["portfolio_report.md", "portfolio_snapshot.md"])
            stats = _newest_file(folder, ["portfolio_stats.json", "snapshot_portfolio_stats.json"])
            mtimes = [p.stat().st_mtime for p in (report, md, stats) if p is not None]
            if not mtimes:
                continue
            rel = str(folder.relative_to(FUND_DIR)).replace("\\", "/")
            found.append({
                "rel": rel,
                "date": date_dir.name,
                "folder": folder,
                "report_json": report,
                "markdown_path": md,
                "stats_path": stats,
                "mtime": max(mtimes),
                "kind": "report" if report is not None and report.name == "portfolio_report.json" else "snapshot",
            })
    found.sort(key=lambda r: r["mtime"], reverse=True)
    return found


def _load_run_view(run: dict) -> dict:
    out: dict[str, Any] = {"date": run["date"], "path": run["rel"], "kind": run["kind"]}
    if run["report_json"] is not None:
        try:
            out["json"] = _read_json(run["report_json"])
        except Exception:
            out["json"] = None
    if run["markdown_path"] is not None:
        out["markdown"] = run["markdown_path"].read_text(encoding="utf-8", errors="replace")
    return out


def _decision_bundle(js: Optional[dict]) -> dict:
    """The add-on writes final/draft and final_check, not a decision key."""
    js = js or {}
    decision = js.get("final") or js.get("draft") or js.get("decision")
    check = None
    if js.get("final") is not None:
        check = js.get("final_check") or {}
    elif js.get("draft") is not None:
        check = js.get("draft_check") or {}
    else:
        check = js.get("final_check") or js.get("draft_check") or {}
    if isinstance(check, dict) and "trades" in check:
        trades = check.get("trades") or []
    else:
        trades = (decision or {}).get("trades") or []
    contract_source = js if isinstance(js, dict) else {}
    decision_source = decision if isinstance(decision, dict) else {}
    return {
        # These fields are producer-owned contract metadata. Legacy reports do
        # not imply a profile, coverage claim, or position-state assessment.
        "decision_contract_version": contract_source.get("decision_contract_version", decision_source.get("decision_contract_version")),
        "decision_context": contract_source.get("decision_context", decision_source.get("decision_context")),
        "candidate_coverage": contract_source.get("candidate_coverage", decision_source.get("candidate_coverage")) or [],
        "position_results": contract_source.get("position_results", decision_source.get("position_results")) or [],
        "decision": decision,
        "trades": trades,
        "warnings": (check or {}).get("warnings") or [],
        "cash_decision": (decision or {}).get("cash_decision") if isinstance(decision, dict) else None,
        "ending_cash": (check or {}).get("ending_cash"),
        "ending_cash_pct": (check or {}).get("ending_cash_pct"),
        "post_trade_risk": (check or {}).get("post_trade_risk"),
        "fees_usd": (check or {}).get("fees_usd"),
        "accounts_after": (check or {}).get("accounts_after"),
        "trade_policy": (check or {}).get("trade_policy"),
        "execution_assumption": (check or {}).get("execution_assumption"),
        "validated": (check or {}).get("validated") if isinstance(check, dict) and "validated" in check else None,
    }


def _fund_review_outcome(js: Optional[dict], kind: str) -> dict:
    """Expose current and legacy model-review completion without trusting prose as a plan."""
    js = js if isinstance(js, dict) else {}
    outcome = js.get("review_outcome")
    attempts = js.get("response_attempts") or []
    raw = js.get("unvalidated_outputs")
    raw = list(raw) if isinstance(raw, list) else []
    for attempt in attempts if isinstance(attempts, list) else []:
        if not isinstance(attempt, dict) or not isinstance(attempt.get("content"), str) or not attempt["content"].strip():
            continue
        if attempt.get("parse_status") in ("parsed", "valid") or attempt.get("schema_valid") is True:
            continue
        if any(existing.get("content") == attempt["content"] for existing in raw if isinstance(existing, dict)):
            continue
        raw.append({
            "label": attempt.get("label") or attempt.get("stage") or "Model response",
            "mode": attempt.get("mode") or "raw",
            "content": attempt["content"],
            "reason": attempt.get("parse_error") or attempt.get("error") or "Response did not produce a validated structured result.",
        })
    for content in js.get("raw_text_fallbacks") or []:
        if isinstance(content, str) and content.strip() and not any(x.get("content") == content for x in raw if isinstance(x, dict)):
            raw.append({"label": "Fund manager response", "mode": "text", "content": content,
                        "reason": "Legacy text response was not parsed into a validated decision."})
    if outcome not in ("complete", "incomplete", "snapshot"):
        if kind == "snapshot" or js.get("no_llm") is True:
            outcome = "snapshot"
        elif (attempts or raw or js.get("llm_calls")) and not (js.get("draft") or js.get("final")):
            outcome = "incomplete"
        elif js.get("final") or js.get("draft"):
            outcome = "complete"
        else:
            outcome = "unknown"
    return {
        "review_outcome": outcome,
        "incomplete_stage": js.get("incomplete_stage"),
        "incomplete_error": js.get("incomplete_error"),
        "unvalidated_outputs": [x for x in raw if isinstance(x, dict) and isinstance(x.get("content"), str) and x["content"].strip()],
    }


def _latest_stats() -> Optional[dict]:
    for run in _fm_runs():
        if run["stats_path"] is None:
            continue
        try:
            return {"date": run["date"], "path": str(run["stats_path"]), "run": run["rel"], **_read_json(run["stats_path"])}
        except Exception:
            continue
    return None


def _latest_fund_report() -> Optional[dict]:
    runs = _fm_runs()
    chosen = next((r for r in runs if r["kind"] == "report"), None)
    if chosen is None and runs:
        chosen = runs[0]
    return _load_run_view(chosen) if chosen else None


def _script_flags() -> dict[str, bool]:
    """Capabilities of the Argus-owned native runner."""
    flags = {
        "RunAgents": True,
        "NoLLM": True,
        "AnalysisDate": True,
        "Tickers": True,
        "IncludeRisk": True,
        "NoMacro": True,
        "Since": True,
        "IncludeWatchlist": False,
        "Analysts": True,
        "Model": True,
        "ReasoningEffort": True,
    }
    flags["IncludeWatchlist"] = RUNNER.exists()
    return flags


def _parse_report_meta(dirname: str, report_path: Path) -> dict:
    m = REPORT_DIR_RE.match(dirname)
    ticker, ymd, hms = (m.group(1), m.group(2), m.group(3)) if m else (dirname, "", "")
    rating = None
    analysis_date = None
    generated = None
    try:
        head = report_path.read_text(encoding="utf-8", errors="replace")[:4000]
        rm = RATING_RE.search(head)
        if rm:
            rating = rm.group(1).strip()
        ad = re.search(r"(?im)^-\s*Analysis date:\s*(.+?)\s*$", head)
        if ad:
            analysis_date = ad.group(1).strip()
        gd = re.search(r"(?im)^-\s*Generated:\s*(.+?)\s*$", head)
        if gd:
            generated = gd.group(1).strip()
    except Exception:
        pass
    stamp = f"{ymd}_{hms}" if ymd else ""
    generated_at = _aware_iso(generated)
    return {
        "id": dirname,
        "ticker": ticker,
        "stamp": stamp,
        "ymd": ymd,
        "hms": hms,
        "rating": rating,
        "analysis_date": analysis_date,
        "generated": generated,
        "generated_at": generated_at,
        "path": str(report_path),
        "mtime": report_path.stat().st_mtime if report_path.exists() else None,
    }


def _aware_iso(value: Any) -> Optional[str]:
    """Return a normalized UTC timestamp only when the source declares a timezone."""
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _list_reports() -> list[dict]:
    if not REPORTS_DIR.exists():
        return []
    items = []
    for d in REPORTS_DIR.iterdir():
        if not d.is_dir():
            continue
        md = d / "complete_report.md"
        if not md.exists():
            continue
        items.append(_parse_report_meta(d.name, md))
    items.sort(key=lambda x: (x.get("ymd") or "", x.get("hms") or ""), reverse=True)
    return items


def _current_report_themes() -> dict[str, list[str]]:
    """Current theme memberships for report filtering, independent of saved reports."""
    themes_by_ticker: dict[str, set[str]] = {}
    themes_path = ADDONS / "fund_manager" / "themes.json"
    try:
        payload = json.loads(themes_path.read_text(encoding="utf-8"))
        groups = payload.get("themes", {}) if isinstance(payload, dict) else {}
        if isinstance(groups, dict):
            for theme, tickers in groups.items():
                if not isinstance(theme, str) or not theme.strip() or not isinstance(tickers, list):
                    continue
                for ticker in tickers:
                    if isinstance(ticker, str) and ticker.strip():
                        themes_by_ticker.setdefault(ticker.strip().upper(), set()).add(theme.strip())
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        pass

    try:
        watchlist = _saved_watchlist_items()
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, HTTPException):
        watchlist = []
    for row in watchlist:
        ticker = str(row.get("ticker") or "").strip().upper()
        theme = row.get("theme")
        if ticker and isinstance(theme, str) and theme.strip():
            themes_by_ticker.setdefault(ticker, set()).add(theme.strip())

    return {ticker: sorted(themes) for ticker, themes in themes_by_ticker.items()}


def _run_meta_path(run_id: str) -> Path:
    return RUNS_DIR / run_id / "meta.json"


def _run_log_path(run_id: str) -> Path:
    return RUNS_DIR / run_id / "output.log"


def _load_run(run_id: str) -> dict:
    p = _run_meta_path(run_id)
    if not p.exists():
        raise HTTPException(404, f"Run not found: {run_id}")
    return _reconcile_run(json.loads(p.read_text(encoding="utf-8")))


def _save_run(meta: dict) -> None:
    rid = meta["id"]
    d = RUNS_DIR / rid
    d.mkdir(parents=True, exist_ok=True)
    target = _run_meta_path(rid)
    tmp = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
    try:
        tmp.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
        tmp.replace(target)
    finally:
        tmp.unlink(missing_ok=True)


def _list_runs() -> list[dict]:
    if not RUNS_DIR.exists():
        return []
    out = []
    for d in RUNS_DIR.iterdir():
        if not d.is_dir():
            continue
        mp = d / "meta.json"
        if mp.exists():
            try:
                out.append(_reconcile_run(json.loads(mp.read_text(encoding="utf-8"))))
            except Exception:
                continue
    out.sort(key=lambda x: x.get("started_at") or "", reverse=True)
    return out


def _reconcile_run(meta: dict) -> dict:
    """After a web restart, retain a live child and mark an exited child interrupted."""
    if meta.get("status") != "running":
        return meta
    result_path = RUNS_DIR / str(meta["id"]) / "result.json"
    try:
        result = json.loads(result_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        result = None
    if isinstance(result, dict) and result.get("status") in ("succeeded", "failed", "skipped"):
        meta.update(result)
        meta.setdefault("finished_at", datetime.now(timezone.utc).isoformat())
        _save_run(meta)
        return meta
    if not meta.get("pid"):
        return meta
    pid = int(meta["pid"])
    try:
        os.kill(pid, 0)
    except OSError:
        alive = False
    else:
        alive = True
        if sys.platform.startswith("linux"):
            try:
                cmdline = Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ")
                alive = str(RUNNER).encode() in cmdline
            except OSError:
                alive = False
    if not alive:
        meta["status"] = "interrupted"
        meta["finished_at"] = datetime.now(timezone.utc).isoformat()
        meta["error"] = "Analysis process exited before completion was recorded; inspect its log before retrying."
        _save_run(meta)
    return meta


# ---------------------------------------------------------------------------
# API models
# ---------------------------------------------------------------------------

class WatchlistItem(BaseModel):
    ticker: str
    sector: str = "Other"
    type: str = "stock"


class WatchlistAdd(BaseModel):
    ticker: str
    sector: str = "Other"
    type: str = Field(default="stock", pattern="^(stock|etf)$")


class ReportPDFRequest(BaseModel):
    kind: str = Field(pattern="^(fund|themes|stock)$")
    markdown: str = Field(min_length=1, max_length=2_000_000)


@app.post("/api/report-pdf")
def report_pdf(body: ReportPDFRequest):
    from report_pdf import render_report_pdf
    title = {"fund": "Fund Manager Report", "themes": "Theme Scout Report", "stock": "Stock Report"}[body.kind]
    content = render_report_pdf(body.markdown, title)
    filename = {"fund": "fund-manager-report.pdf", "themes": "theme-scout-report.pdf", "stock": "stock-report.pdf"}[body.kind]
    return Response(content, media_type="application/pdf", headers={"Content-Disposition": f'attachment; filename="{filename}"'})


class ScoutRequest(BaseModel):
    mode: str = "screen"  # screen | weekly
    include_llm: bool = False
    confirm: bool = False
    sectors: list[str] = Field(default_factory=list)
    single_call: bool = False
    manifest_sha256: str = ""


class WatchlistProposalApply(BaseModel):
    date: str
    base_watchlist_version: str
    proposal_sha256: str
    add: list[str] = Field(default_factory=list)
    drop: list[str] = Field(default_factory=list)
    confirm: bool = False


class AgentSeatIn(BaseModel):
    model: str
    effort: Optional[str] = None
    temperature: Optional[float] = None
    max_tokens: Optional[int] = None
    system: str = ""


class AgentConfigIn(BaseModel):
    seats: dict[str, AgentSeatIn]
    unlock: list[str] = Field(default_factory=list)


class AgentModelMembershipIn(BaseModel):
    id: str = Field(min_length=1, max_length=240)
    saved: bool


class DashboardSettingsIn(BaseModel):
    weekly_budget_enabled: bool = False
    weekly_budget_usd: float = Field(ge=0, le=1_000_000)
    max_candidates: int | None = Field(default=None, ge=1, le=10_000)
    max_stocks_per_sector: int | None = Field(default=None, ge=1, le=1000)


class RunRequest(BaseModel):
    run_agents: bool = False
    analysis_only: bool = False
    no_llm: bool = False
    include_risk: bool = False
    no_macro: bool = False
    include_watchlist: bool = False
    analysis_date: str = ""
    since: str = ""
    tickers: list[str] = Field(default_factory=list)
    manifest_sha256: str = ""
    confirm: bool = False


class TigerPreviewRequest(BaseModel):
    account_key: str
    replace_legacy: bool | None = None


class TigerApplyRequest(BaseModel):
    preview_id: str
    confirm: bool = False
    confirm_empty: bool = False
    confirm_stock_only: bool = False
    replace_legacy: bool | None = None


_TIGER_ACCOUNTS: dict[str, dict[str, str]] = {}
_TIGER_ACCOUNTS_LOCK = threading.Lock()
_MOOMOO_ACCOUNTS: dict[str, dict[str, str]] = {}
_MOOMOO_ACCOUNTS_LOCK = threading.Lock()


def _book_document() -> dict:
    if not BOOK.exists():
        return {}
    value = _read_json(BOOK)
    return value if isinstance(value, dict) else {}


def _has_legacy_account() -> bool:
    if not BOOK.exists():
        return False
    book = _book_document()
    if book.get("schema_version") != 2:
        return True
    accounts = book.get("accounts")
    return isinstance(accounts, list) and any(
        isinstance(account, dict) and account.get("account_id") == "legacy"
        for account in accounts)


def _bound_legacy_choice(record: dict, requested: bool | None) -> bool:
    """Return the previewed choice and reject any apply-time change."""
    previewed = record.get("replace_legacy")
    if previewed is None and requested is False and not _has_legacy_account():
        return False
    if requested is not None and requested != previewed:
        raise HTTPException(409, "Legacy replacement choice changed after preview; review a fresh preview")
    if _has_legacy_account() and previewed is None:
        raise HTTPException(400, "Choose replace legacy or add a separate account in a fresh preview")
    return bool(previewed)


def _existing_account_label(account_id: str | None) -> str | None:
    if not account_id:
        return None
    book = _book_document()
    accounts = book.get("accounts") if book.get("schema_version") == 2 else []
    if isinstance(accounts, list):
        for account in accounts:
            if isinstance(account, dict) and account.get("account_id") == account_id:
                return str(account.get("label") or account.get("broker") or "Existing account")
    return None


def _close_broker_context(client) -> None:
    close = getattr(client, "close", None)
    if callable(close):
        try:
            close()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Routes — meta / health
# ---------------------------------------------------------------------------

@app.get("/api/health")
def health():
    return {
        "ok": True,
        "app": "Argus",
        "tradingagents_root": str(TA_ROOT),
        "data_ok": BOOK.exists(),
        "script_ok": RUNNER.exists(),
        "flags": _script_flags(),
    }


@app.get("/api/config")
def config():
    return {
        "app": "Argus",
        "tradingagents_root": str(TA_ROOT),
        "flags": _script_flags(),
        "minutes_per_ticker": 3,
        "fund_manager_calls": 5,
        "models_note": "Fund manager and aggressive: openai/gpt-6.1-sol. Conservative: anthropic/claude-opus-5.5. Neutral: openai/gpt-6-luna.",
    }


@app.get("/api/session")
def session():
    return {"token": CONFIRM_TOKEN, "header": "X-Argus-Confirm"}


def _dashboard_settings(targets: dict | None = None) -> dict:
    if targets is None:
        targets = _read_json(TARGETS) if TARGETS.is_file() else {}
    raw_watch = targets.get("watchlist_curator") or {}
    raw_budget = targets.get("budget") or {}
    import cost_ledger
    budget = cost_ledger.budget_policy(targets)
    return {
        "weekly_budget_enabled": budget["enabled"],
        "weekly_budget_usd": budget["weekly_usd"],
        "cooldown_days": 14,
        "max_candidates": raw_watch.get("max_candidates", DEFAULT_MAX_CANDIDATES),
        "max_stocks_per_sector": raw_watch.get("max_stocks_per_sector", DEFAULT_MAX_STOCKS_PER_SECTOR),
        "supported_sectors": [{"ticker": ticker, "name": name}
                               for ticker, name in SCOUT_SECTOR_LABELS.items()],
    }


@app.get("/api/settings")
def settings_view():
    return _dashboard_settings()


@app.put("/api/settings")
def settings_save(body: DashboardSettingsIn, request: Request):
    _require_confirm_token(request)
    with _data_write_lock():
        current = _read_json(TARGETS) if TARGETS.is_file() else {}
        if not isinstance(current, dict):
            raise HTTPException(400, "Targets policy must be a JSON object")
        budget = dict(current.get("budget") or {})
        curator = dict(current.get("watchlist_curator") or {})
        budget.update({"enabled": body.weekly_budget_enabled,
                       "weekly_usd": body.weekly_budget_usd})
        curator.update({
            "max_candidates": body.max_candidates,
            "max_stocks_per_sector": body.max_stocks_per_sector,
        })
        updated = {**current, "budget": budget,
                   "weekly_budget_usd": body.weekly_budget_usd,
                   "watchlist_curator": curator}
        _write_json(TARGETS, updated)
        return _dashboard_settings(updated)


@app.get("/api/agents")
def agents_view():
    return _agents_payload()


def _agents_payload() -> dict:
    try:
        snapshot = _catalog_snapshot()
        payload = agent_config.public_payload(snapshot=snapshot)
        saved = _saved_agent_models(snapshot)
        payload["models"] = _available_agent_model_rows(payload, saved, snapshot)
        payload["saved_models"] = saved
        payload["catalog"] = _model_catalog_status(snapshot)
        return payload
    except agent_config.AgentConfigError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.put("/api/agents")
def agents_save(body: AgentConfigIn, request: Request):
    """Persist seat overrides. Requires the same confirm token as a run. No model call."""
    _require_confirm_token(request)
    payload = {"unlock": body.unlock, "seats": {k: v.model_dump() for k, v in body.seats.items()}}
    try:
        with _data_write_lock():
            _validate_agent_assignments(payload)
            agent_config.validate_and_save(payload)
            return _agents_payload()
    except agent_config.AgentConfigError as exc:
        raise HTTPException(400, str(exc)) from exc


def _model_inventory_module():
    try:
        import model_inventory
        return model_inventory
    except ImportError:
        return None


def _catalog_snapshot() -> dict:
    module = _model_inventory_module()
    if module is not None:
        return module.load_snapshot()
    return agent_config.load_models()


def _catalog_rows(snapshot: dict | None = None) -> list[dict]:
    data = snapshot if snapshot is not None else _catalog_snapshot()
    rows = data.get("models") or []
    return [row for row in rows if isinstance(row, dict) and isinstance(row.get("id"), str)]


def _model_membership_path() -> Path:
    return DATA / "agent_models.json"


def _model_ids(values) -> list[str]:
    return sorted({str(value) for value in values if isinstance(value, str) and value.strip()})


def _legacy_agent_model_ids(snapshot: dict | None = None) -> list[str]:
    ids = set(LEGACY_AGENT_MODELS)
    try:
        for seat in agent_config.public_payload(snapshot=snapshot).get("seats") or []:
            value = seat.get("model")
            if isinstance(value, str) and value:
                ids.add(value)
    except agent_config.AgentConfigError:
        pass
    return sorted(ids)


def _saved_agent_models(snapshot: dict | None = None) -> list[str]:
    path = _model_membership_path()
    if path.is_file():
        value = _read_json(path)
        if not isinstance(value, dict) or value.get("schema_version") != 1 or not isinstance(value.get("models"), list):
            raise HTTPException(500, "Saved model list is invalid")
        return _model_ids(value["models"])
    return _legacy_agent_model_ids(snapshot)


def _model_catalog_status(snapshot: dict | None = None) -> dict:
    data = snapshot if snapshot is not None else _catalog_snapshot()
    return {key: data.get(key) for key in ("source", "fetched_at", "stale", "unavailable", "pricing_note")} | {
        "refreshing": _MODEL_REFRESH_LOCK.locked()
    }


def _placeholder_model(model_id: str, seat_ids: list[str]) -> dict:
    return {"id": model_id, "label": model_id, "availability": "unavailable",
            "usd_per_mtok_in": None, "usd_per_mtok_out": None, "compatible_seats": seat_ids,
            "compatibility_unknown": True}


def _available_agent_model_rows(payload: dict, saved: list[str], snapshot: dict | None = None) -> list[dict]:
    rows = {row["id"]: dict(row) for row in _catalog_rows(snapshot)}
    seats = payload.get("seats") or []
    assigned: dict[str, list[str]] = {}
    for seat in seats:
        seat_id = str(seat.get("id") or "")
        value = seat.get("model")
        if isinstance(value, str):
            assigned.setdefault(value, []).append(seat_id)
    selected = set(saved) | set(assigned)
    seat_labels = {str(seat.get("id") or ""): str(seat.get("label") or seat.get("id") or "")
                   for seat in seats}
    out = []
    module = _model_inventory_module()
    for model_id in sorted(selected):
        row = rows.get(model_id) or _placeholder_model(model_id, assigned.get(model_id, []))
        if module is not None and "compatible_seats" not in row:
            try:
                row["compatible_seats"] = module.compatible_seats(row)
            except Exception:
                row["compatible_seats"] = []
                row["compatibility_unknown"] = True
        row["saved"] = model_id in saved
        row["assigned_seats"] = [seat_labels.get(seat_id, seat_id) for seat_id in assigned.get(model_id, [])]
        _model_row_for_ui(row)
        out.append(row)
    return out


def _model_row_for_ui(row: dict) -> dict:
    row.setdefault("availability", "available" if row.get("available") is not False else "unavailable")
    row.setdefault("is_preview", bool(row.get("preview")))
    row.setdefault("tiers", [{**tier, "prompt_tokens": tier.get("min_prompt_tokens")}
                              for tier in row.get("price_tiers", []) if isinstance(tier, dict)])
    return row


def _validate_agent_assignments(payload: dict) -> None:
    snapshot = _catalog_snapshot()
    current = agent_config.public_payload(snapshot=snapshot)
    current_by_id = {seat["id"]: seat for seat in current.get("seats") or []}
    saved = set(_saved_agent_models(snapshot))
    catalog = {row["id"]: row for row in _catalog_rows(snapshot)}
    module = _model_inventory_module()
    incoming_seats = payload["seats"]
    for seat_id, seat in current_by_id.items():
        if seat_id not in incoming_seats and seat.get("default_model") not in saved:
            # A partial save would otherwise drop the override and restore the retired model.
            incoming_seats[seat_id] = {key: seat.get(key) for key in (
                "model", "effort", "temperature", "max_tokens", "system",
            )}
    for seat_id, incoming in incoming_seats.items():
        seat = current_by_id.get(seat_id)
        if seat is None:
            continue  # The config writer reports unknown seat IDs.
        prior = seat.get("model")
        model_id = incoming["model"].strip() or prior
        incoming["model"] = model_id
        if model_id == prior:
            continue
        if model_id not in saved:
            raise HTTPException(409, f"Add {model_id} to Settings → Models before assigning it")
        row = catalog.get(model_id)
        if row is None or module is None:
            raise HTTPException(400, f"{model_id} is unavailable in the OpenRouter catalog and cannot be newly assigned")
        try:
            compatible = module.compatible_seats(row)
        except Exception:
            compatible = []
        if not compatible or seat_id not in compatible:
            raise HTTPException(400, f"{model_id} is not compatible with {seat_id}")


@app.get("/api/models")
def models_view(q: str = Query(default="", max_length=200)):
    snapshot = _catalog_snapshot()
    payload = agent_config.public_payload(snapshot=snapshot)
    saved = _saved_agent_models(snapshot)
    rows = [dict(row) for row in _catalog_rows(snapshot)]
    module = _model_inventory_module()
    seats = payload.get("seats") or []
    assigned: dict[str, list[str]] = {}
    seat_labels = {str(seat.get("id") or ""): str(seat.get("label") or seat.get("id") or "")
                   for seat in seats}
    for seat in seats:
        seat_id = str(seat.get("id") or "")
        if seat.get("model"):
            assigned.setdefault(seat["model"], []).append(seat_labels.get(seat_id, seat_id))
    for row in rows:
        row["saved"] = row.get("id") in saved
        row.setdefault("assigned_seats", assigned.get(row.get("id"), []))
    needle = q.strip().casefold()
    matches = [row for row in rows if needle and needle in " ".join(
        str(row.get(key) or "") for key in ("id", "label", "name", "publisher", "description")
    ).casefold()]
    matches.sort(key=lambda row: (str(row.get("label") or row["id"]).casefold(), row["id"]))
    matches = matches[:100]
    for row in matches:
        if "compatible_seats" not in row and module is not None:
            try:
                row["compatible_seats"] = module.compatible_seats(row)
            except Exception:
                row["compatible_seats"] = []
                row["compatibility_unknown"] = True
        _model_row_for_ui(row)
    saved_rows = [row for row in _available_agent_model_rows(payload, saved, snapshot)]
    return {"results": matches[:100], "saved_models": saved, "saved_rows": saved_rows,
            **_model_catalog_status(snapshot)}


@app.post("/api/models/refresh")
def models_refresh(request: Request):
    _require_confirm_token(request)
    module = _model_inventory_module()
    if module is None or not hasattr(module, "refresh"):
        raise HTTPException(503, "OpenRouter model refresh is unavailable")
    try:
        with _MODEL_REFRESH_LOCK, module.refresh_guard():
            candidate = module.fetch_openrouter()
            with _data_write_lock():
                module.write_snapshot(agent_config.models_path(), candidate)
        status = _model_catalog_status(candidate)
        status["refreshing"] = False
        return {"ok": True, **status}
    except HTTPException:
        raise
    except Exception as exc:
        snapshot = _catalog_snapshot()
        message = str(exc)
        return JSONResponse({"ok": False, "detail": message, "error": message,
                             **_model_catalog_status(snapshot)}, status_code=502)


@app.put("/api/models")
def models_membership_save(body: AgentModelMembershipIn, request: Request):
    _require_confirm_token(request)
    module = _model_inventory_module()
    try:
        with _data_write_lock():
            snapshot = _catalog_snapshot()
            current = _saved_agent_models(snapshot)
            known = {row["id"]: row for row in _catalog_rows(snapshot)}
            if body.id not in known and body.id not in current:
                raise HTTPException(404, "Model is not present in the cached OpenRouter catalog")
            if body.saved:
                if body.id not in current:
                    if module is not None and known:
                        compatible = module.compatible_seats(known[body.id])
                        if not compatible:
                            raise HTTPException(400, "Model is not compatible with an Argus agent workflow")
                    current.append(body.id)
            else:
                payload = agent_config.public_payload(snapshot=snapshot)
                assigned = [seat for seat in payload.get("seats") or [] if seat.get("model") == body.id]
                if assigned:
                    labels = ", ".join(str(seat.get("label") or seat.get("id")) for seat in assigned)
                    raise HTTPException(409, f"Reassign {labels} before removing this model.")
                current = [model_id for model_id in current if model_id != body.id]
            _write_json(_model_membership_path(), {"schema_version": 1, "models": sorted(set(current))})
        return {"ok": True, "saved_models": _saved_agent_models(snapshot)}
    except HTTPException:
        raise


# ---------------------------------------------------------------------------
# Portfolio
# ---------------------------------------------------------------------------

# Same set as fund_manager.KNOWN_ETFS. Any quote type "etf" also counts.
_ETF_TICKERS = {
    "SPY", "QQQ", "SMH", "IWM", "XLE", "XLF", "GLD", "XLV", "XLP", "XLU", "TLT", "DRAM", "DISK",
}
_CORE_ETF_WARN_PCT = 30.0
_CORE_ETF_BREACH_PCT = 32.0


def _instrument_type(ticker: str, info: dict | None) -> str:
    """Describe what an instrument is, independently of its portfolio role."""
    kind = str((info or {}).get("type") or "").strip().upper()
    if kind == "ETN":
        return "ETN"
    if kind == "ETF" or str(ticker or "").strip().upper() in _ETF_TICKERS:
        return "ETF"
    if kind in {"EQUITY", "STOCK"} or str(ticker or "").strip().upper() == "BRK-B":
        return "Stock"
    return f"Unknown ({kind})" if kind else "Unknown"


def _approved_target_weights(targets: dict) -> dict:
    raw = targets.get("approved_targets_pct") if isinstance(targets, dict) else None
    if not isinstance(raw, dict):
        return {}
    return {str(ticker): value for ticker, value in raw.items()
            if isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(float(value)) and 0 <= float(value) <= 100}


def _sleeve(ticker: str, info: dict | None) -> str:
    instrument = _instrument_type(ticker, info)
    if instrument == "ETF":
        return "core_etf"
    if instrument == "Stock":
        return "swing"
    return "unclassified"


def _portfolio_account_rows(accounts: list[dict], price_map: dict[str, dict]) -> list[dict]:
    rows = []
    for account in accounts:
        priced_value = 0.0
        all_priced = True
        for position in account.get("positions") or []:
            if str(position.get("currency") or account.get("currency") or "").upper() != "USD":
                all_priced = False
                continue
            price = (price_map.get(position.get("ticker")) or {}).get("price")
            try:
                numeric_price = float(price)
                quantity = float(position.get("quantity"))
                if not math.isfinite(numeric_price) or numeric_price <= 0 or not math.isfinite(quantity):
                    raise ValueError()
            except (TypeError, ValueError):
                all_priced = False
                continue
            priced_value += quantity * numeric_price
        cash_known = account.get("cash") is not None
        cash = float(account["cash"]) if cash_known else None
        total = priced_value + cash if all_priced and cash_known else None
        rows.append({
            "account_id": account.get("account_id"),
            "broker": account.get("broker"),
            "label": account.get("label"),
            "scope": account.get("scope"),
            "currency": account.get("currency"),
            "holdings_value": round(priced_value, 2),
            "holdings_value_complete": all_priced,
            "cash": cash,
            "cash_known": cash_known,
            "available_cash": account.get("available_cash"),
            "total_market_value": round(total, 2) if total is not None else None,
            "fetched_at": account.get("fetched_at"),
            "position_count": len(account.get("positions") or []),
        })
    return rows


@app.get("/api/portfolio")
def portfolio():
    # A missing book is a valid first-import state. Keep GET read-only; the
    # Tiger replacement path creates it only after preview and confirmation.
    book = _read_json(BOOK) if BOOK.exists() else {"cash": 0, "currency": "USD", "positions": []}
    try:
        from portfolio_book import normalize_book
        book = normalize_book(book)
    except (ImportError, ValueError) as exc:
        raise HTTPException(500, f"Portfolio book is invalid: {exc}") from exc
    targets = _read_json(TARGETS) if TARGETS.exists() else {}
    approved_targets = _approved_target_weights(targets)
    stats = _latest_stats()
    price_map: dict[str, dict] = {}
    if stats:
        for p in stats.get("positions") or []:
            price_map[p["ticker"]] = p

    rows = []
    invested_cost = 0.0
    cost_complete = True
    positions_complete = True
    invested_mv = 0.0
    for pos in book.get("positions") or []:
        t = pos["ticker"]
        qty = float(pos.get("quantity") or 0)
        avg_raw = pos.get("average_price")
        avg = float(avg_raw) if avg_raw is not None else None
        cost = qty * avg if avg is not None else None
        if cost is None:
            cost_complete = False
        else:
            invested_cost += cost
        st = price_map.get(t) or {}
        price = st.get("price")
        # Value is today's quantity times the latest stats price. The stored
        # market_value and weight belong to whatever quantity the book had then.
        try:
            numeric_price = float(price)
            valid_price = math.isfinite(numeric_price) and numeric_price > 0
        except (TypeError, ValueError):
            numeric_price = None
            valid_price = False
        if valid_price and str(pos.get("currency") or "USD").upper() == "USD":
            price = numeric_price
            mv = qty * numeric_price
            invested_mv += mv
            pnl = mv - cost if cost is not None else None
            pnl_pct = ((numeric_price / avg - 1) * 100) if avg else None
        else:
            positions_complete = False
            price = None
            mv = pnl = pnl_pct = None
        rows.append({
            "ticker": t,
            "quantity": qty,
            "currency": pos.get("currency", "USD"),
            "average_price": avg,
            "cost_basis": cost,
            "price": price,
            "market_value": mv,
            "unrealized_pnl": pnl,
            "unrealized_pnl_pct": pnl_pct,
            "weight_pct": None,
            "sector": st.get("sector"),
            "name": st.get("name"),
            "target_pct": approved_targets.get(t),
            "instrument_type": _instrument_type(t, st),
            "sleeve": _sleeve(t, st),
            "accounts": pos.get("account_positions") or [],
        })

    cash = (float(book["cash"])
            if book.get("cash") is not None and book.get("currency") == "USD" else None)
    known_cash_values = [float(a["cash"]) for a in book.get("accounts") or []
                         if a.get("cash") is not None and str(a.get("currency") or "").upper() == "USD"]
    known_cash_subtotal = sum(known_cash_values)
    known_cash_complete = (len(known_cash_values) == len(book.get("accounts") or [])
                           and book.get("currency") == "USD")
    total_cost = invested_cost + cash if cost_complete and cash is not None and book.get("currency") == "USD" else None
    priced = [r for r in rows if r["market_value"] is not None]
    total_mv = (invested_mv + cash) if positions_complete and cash is not None and book.get("currency") == "USD" else None
    cash_pct = (100.0 * cash / total_mv) if total_mv else None
    if total_mv:
        for r in rows:
            if r["market_value"] is not None:
                r["weight_pct"] = 100.0 * float(r["market_value"]) / total_mv
    weights_current = [
        {"ticker": r["ticker"], "weight_pct": r["weight_pct"], "target_pct": r["target_pct"]}
        for r in rows
    ]
    book_newer = False
    stats_path = stats.get("path") if stats else None
    if stats_path and BOOK.exists():
        try:
            book_newer = BOOK.stat().st_mtime > Path(stats_path).stat().st_mtime + 1
        except OSError:
            book_newer = False
    sleeves = {
        "core_etf": {"label": "Core ETF", "weight_pct": 0.0, "market_value": 0.0, "unrealized_pnl": 0.0},
        "swing": {"label": "Swing", "weight_pct": 0.0, "market_value": 0.0, "unrealized_pnl": 0.0},
        "unclassified": {"label": "Unclassified", "weight_pct": 0.0, "market_value": 0.0, "unrealized_pnl": 0.0},
    }
    if total_mv:
        for r in rows:
            bucket = sleeves[r.get("sleeve") or "unclassified"]
            bucket["market_value"] += r["market_value"] or 0
            bucket["unrealized_pnl"] += r["unrealized_pnl"] or 0
            bucket["weight_pct"] += r["weight_pct"] or 0
        sleeves["swing"]["market_value"] += cash
        sleeves["swing"]["weight_pct"] += cash_pct or 0
        for bucket in sleeves.values():
            bucket["weight_pct"] = round(bucket["weight_pct"], 1)
            bucket["market_value"] = round(bucket["market_value"], 2)
            bucket["unrealized_pnl"] = round(bucket["unrealized_pnl"], 2)
    else:
        for bucket in sleeves.values():
            bucket["weight_pct"] = None
            bucket["market_value"] = None
            bucket["unrealized_pnl"] = None
    unrealized = (sum(r["unrealized_pnl"] or 0 for r in rows)
                  if positions_complete and cost_complete else None)
    account_out = {
        "total_value": round(total_mv, 2) if total_mv is not None else None,
        "invested": round(invested_mv, 2) if positions_complete else None,
        "priced_holdings_subtotal": round(invested_mv, 2),
        "holdings_value": round(invested_mv, 2),
        "holdings_value_complete": positions_complete,
        "known_cash_subtotal": round(known_cash_subtotal, 2),
        "known_cash_complete": known_cash_complete,
        "partial": not positions_complete or cash is None or book.get("currency") != "USD",
        "partial_note": "Priced US holdings and known USD cash subtotals may be partial; total equity is unavailable until every included account has verified USD cash and prices.",
        "cash": cash,
        "known_cash_subtotal": round(known_cash_subtotal, 2),
        "known_cash_complete": known_cash_complete,
        "holdings_value": round(invested_mv, 2),
        "holdings_value_complete": positions_complete,
        "cash_pct": round(cash_pct, 1) if cash_pct is not None else None,
        "unrealized_pnl": round(unrealized, 2) if unrealized is not None else None,
    }

    return {
        "currency": book.get("currency", "USD"),
        "cash": cash,
        "known_cash_subtotal": round(known_cash_subtotal, 2),
        "known_cash_complete": known_cash_complete,
        "holdings_value": round(invested_mv, 2),
        "holdings_value_complete": positions_complete,
        "partial": account_out["partial"],
        "partial_note": account_out["partial_note"],
        "cash_pct": round(cash_pct, 1) if cash_pct is not None else None,
        "cash_target_pct": approved_targets.get("cash"),
        "positions": rows,
        "weights": weights_current,
        "targets": approved_targets,
        "account": account_out,
        "total_cost": round(total_cost, 2) if total_cost is not None else None,
        "total_market_value": account_out["total_value"],
        "stats_date": stats.get("date") if stats else None,
        "stats_run": stats.get("run") if stats else None,
        "prices_as_of": (stats.get("as_of_prices") if stats else None),
        "book_newer_than_stats": book_newer,
        "ai_sleeve_cap_pct": float((targets.get("ai_sleeve") or {}).get("cap_pct") or 50),
        "sleeves": sleeves,
        "accounts": _portfolio_account_rows(book.get("accounts") or [], price_map),
        "core_etf_warn_pct": _CORE_ETF_WARN_PCT,
        "core_etf_breach_pct": _CORE_ETF_BREACH_PCT,
    }


# ---------------------------------------------------------------------------
# Watchlist
# ---------------------------------------------------------------------------

def _saved_watchlist_items() -> list[dict]:
    if not WATCHLIST.exists():
        return []
    data = _read_json(WATCHLIST)
    items = next((data.get(key) for key in ("items", "candidates", "watchlist", "tickers")
                  if isinstance(data.get(key), list)), []) if isinstance(data, dict) else data
    cleaned = []
    for item in items:
        row = {"ticker": item} if isinstance(item, str) else item
        if not isinstance(row, dict):
            continue
        ticker = str(row.get("ticker") or "").upper()
        if ticker:
            cleaned.append({**{key: value for key, value in row.items() if key != "sub_theme"}, "ticker": ticker})
    return cleaned


def _canonical_watchlist(items: list[dict]) -> list[dict]:
    """Fields the scout reads, normalized exactly like its load_watchlist helper."""
    rows = []
    seen = set()
    for item in items:
        ticker = str(item.get("ticker") or "").strip().upper()
        if not ticker or ticker in seen:
            continue
        seen.add(ticker)
        row = {"ticker": ticker, "sector": item.get("sector"), "type": item.get("type") or "stock"}
        for key in ("theme", "note"):
            if item.get(key):
                row[key] = item[key]
        rows.append(row)
    return rows


def _watchlist_version(items: list[dict]) -> str:
    payload = json.dumps(_canonical_watchlist(items), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


SCOUT_SECTOR_LABELS = {
    "XLK": "Information Technology",
    "XLY": "Consumer Cyclical",
    "XLV": "Healthcare",
    "XLP": "Consumer Defensive",
    "XLU": "Utilities",
    "XLE": "Energy",
    "XLF": "Financial Services",
    "SMH": "Semiconductors",
}
SCOUT_SECTOR_ALIASES = {
    "XLK": {"information technology", "technology"},
    "XLY": {"consumer cyclical", "consumer discretionary"},
    "XLV": {"healthcare", "health care"},
    "XLP": {"consumer defensive", "consumer staples"},
    "XLU": {"utilities", "utility"},
    "XLE": {"energy"},
    "XLF": {"financial services", "financials"},
    "SMH": {"semiconductors", "technology"},
}
MAX_SCOUT_SECTORS = len(SCOUT_SECTOR_LABELS)


def _watchlist_settings() -> dict:
    return _dashboard_settings()


def _validate_scout_sectors(sectors: list[str]) -> list[str]:
    selected = list(dict.fromkeys(str(s).strip().upper() for s in sectors if str(s).strip()))
    unknown = sorted(set(selected) - set(SCOUT_SECTOR_LABELS))
    if unknown:
        raise HTTPException(400, "Unknown discovery sector(s): " + ", ".join(unknown))
    if not selected:
        raise HTTPException(400, "Choose at least one discovery sector")
    if len(selected) > MAX_SCOUT_SECTORS:
        raise HTTPException(400, f"Choose at most {MAX_SCOUT_SECTORS} discovery sectors")
    return selected


def _sector_stock_tickers(sector: str) -> set[str]:
    """Unique confirmed stock instruments in a sector across holdings and candidates."""
    counts = {}
    for row in get_watchlist()["items"]:
        name = _canonical_sector_key(row.get("sector"))
        if name != _canonical_sector_key(sector):
            continue
        instrument = row.get("instrument_type")
        saved_type = str(row.get("type") or "").strip().lower()
        if instrument == "Stock" or (not instrument or instrument == "Unknown") and saved_type == "stock":
            counts.setdefault(name, set()).add(row["ticker"])
    return counts.get(_canonical_sector_key(sector), set())


def _held_tickers() -> set[str]:
    held = set()
    if BOOK.is_file():
        try:
            held = {str(p.get("ticker") or "").upper()
                    for p in (_read_json(BOOK).get("positions") or [])}
        except Exception:
            held = set()
    return held


def _candidate_count(items: list[dict] | None = None) -> int:
    rows = items if items is not None else _saved_watchlist_items()
    held = _held_tickers()
    return len({str(row.get("ticker") or "").upper() for row in rows
                if row.get("ticker") and str(row.get("ticker")).upper() not in held})


def _candidate_sector_tickers(sector: str, items: list[dict] | None = None) -> set[str]:
    """Saved non-held stock candidates in a sector, excluding automatic holdings."""
    rows = items if items is not None else _saved_watchlist_items()
    held = set()
    if BOOK.is_file():
        try:
            held = {str(p.get("ticker") or "").upper()
                    for p in (_read_json(BOOK).get("positions") or [])}
        except Exception:
            held = set()
    sector_key = _canonical_sector_key(sector)
    names = set()
    for row in rows:
        ticker = str(row.get("ticker") or "").upper()
        kind = str(row.get("type") or "stock").lower()
        if (ticker and ticker not in held and kind == "stock"
                and _canonical_sector_key(row.get("sector")) == sector_key):
            names.add(ticker)
    return names


def _validate_watchlist_add(row: dict, items: list[dict]) -> None:
    settings = _watchlist_settings()
    ticker = str(row.get("ticker") or "").upper()
    is_held = ticker in _held_tickers()
    existing = _candidate_sector_tickers(str(row.get("sector") or "Other"), items)
    if (not is_held and str(row.get("type") or "stock").lower() == "stock"
            and settings["max_stocks_per_sector"] is not None
            and ticker not in existing
            and len(existing) >= settings["max_stocks_per_sector"]):
        raise HTTPException(400, f"{row.get('sector') or 'Other'} already has {settings['max_stocks_per_sector']} active stock names")
    maximum = settings["max_candidates"]
    if (maximum is not None and ticker not in {str(item.get("ticker") or "").upper() for item in items}
            and not is_held and _candidate_count(items) >= maximum):
        raise HTTPException(400, f"Saved candidate limit ({maximum}) reached; existing names are kept. Raise the limit or remove a candidate first.")


def _canonical_sector_key(sector: Any) -> str:
    raw = str(sector or "").strip().casefold()
    for code, aliases in SCOUT_SECTOR_ALIASES.items():
        if raw == code.casefold() or raw in aliases:
            return SCOUT_SECTOR_LABELS[code].casefold()
    return raw


def _staged_tickers() -> set[str]:
    base = FUND_DIR
    reports = [path for path in base.glob("*/*/portfolio_report.json") if path.is_file()] if base.is_dir() else []
    if not reports:
        return set()
    try:
        data = _read_json(max(reports, key=lambda path: path.stat().st_mtime))
    except Exception:
        return set()
    staged = set()
    for key in ("final", "draft"):
        for trade in (data.get(key) or {}).get("trades") or []:
            try:
                has_shares = int(trade.get("shares") or 0) != 0
            except (TypeError, ValueError):
                has_shares = False
            if str(trade.get("order_type") or "").lower() == "staged" and has_shares:
                staged.add(str(trade.get("ticker") or "").upper())
    return staged


@app.get("/api/watchlist")
def get_watchlist():
    stats = _latest_stats() or {}
    market = {}
    for p in (stats.get("positions") or []) + (stats.get("watchlist") or []):
        ticker = str(p.get("ticker") or "").upper()
        if ticker:
            market.setdefault(ticker, {}).update(p)
    report_by_ticker = {}
    for report in _list_reports():
        report_by_ticker.setdefault(str(report.get("ticker") or "").upper(), report)

    def enrich(row: dict) -> dict:
        stats_row = market.get(row["ticker"], {})
        earnings = stats_row.get("earnings") or {}
        last_details = earnings.get("last_event") or {
            "date": earnings.get("last"), "datetime": earnings.get("last_datetime"),
            "reported_eps": earnings.get("reported_eps"), "estimated_eps": None,
            "surprise_percent": earnings.get("surprise_percent"),
        }
        next_details = earnings.get("next_event") or {
            "date": earnings.get("date"), "datetime": earnings.get("next_datetime"),
            "reported_eps": None, "estimated_eps": earnings.get("estimated_eps"),
            "surprise_percent": None,
        }
        last_event = _aware_iso(earnings.get("last_datetime"))
        next_event = _aware_iso(earnings.get("next_datetime"))
        now = datetime.now(timezone.utc)
        next_event_passed = False
        date_only_completed = False
        date_only_today = False
        if next_event:
            next_dt = datetime.fromisoformat(next_event.replace("Z", "+00:00"))
            if next_dt <= now and (not last_event or next_dt > datetime.fromisoformat(last_event.replace("Z", "+00:00"))):
                # A cached upcoming event can become completed between fund-manager runs.
                last_event = next_event
                next_event = None
                next_event_passed = True
                last_details = {**next_details, "datetime": last_event}
                next_details = None
        upcoming_date = earnings.get("date")
        if not next_event and not next_event_passed and upcoming_date:
            if str(upcoming_date) < now.date().isoformat():
                # Preserve a date-only event that passed after the snapshot; its
                # unknown time means report freshness cannot be decided.
                last_details = {**next_details, "datetime": None}
                last_event = None
                next_details = None
                upcoming_date = None
                date_only_completed = True
            elif str(upcoming_date) == now.date().isoformat():
                date_only_today = True
        if next_event_passed:
            upcoming_date = None
        days_until = None
        if upcoming_date:
            try:
                days_until = (datetime.fromisoformat(str(upcoming_date)).date() - now.date()).days
            except ValueError:
                pass
        report = report_by_ticker.get(row["ticker"])
        report_at = _aware_iso((report or {}).get("generated_at"))
        earnings_fetched_at = _aware_iso(earnings.get("fetched_at"))
        source_age_days = None
        if earnings_fetched_at:
            age_seconds = (now - datetime.fromisoformat(earnings_fetched_at.replace("Z", "+00:00"))).total_seconds()
            source_age_days = max(0, int(age_seconds // 86400))
        row["earnings_last_datetime"] = last_event
        row["earnings_next_datetime"] = next_event
        row["earnings_data"] = {
            "last": {**last_details, "datetime": last_event} if last_details.get("date") or last_event else None,
            "next": {**next_details, "datetime": next_event} if next_details and (next_details.get("date") or next_event) and upcoming_date else None,
            "reported_eps": last_details.get("reported_eps"),
            "estimated_eps": next_details.get("estimated_eps") if next_details else None,
            "surprise_percent": last_details.get("surprise_percent"),
            "last_date": ((last_event[:10] if last_event else None) or last_details.get("date") or earnings.get("last")),
            "next_date": upcoming_date,
            "calendar_days": days_until,
            "as_of": earnings.get("as_of"),
            "fetched_at": earnings_fetched_at,
            "source_age_days": source_age_days,
            "timing": earnings.get("timing"),
            "error": earnings.get("error"),
        }
        row["report_generated_at"] = report_at
        row["report_generation_unknown"] = bool(report and report_at is None)
        has_completed_event = bool(last_details.get("date") or earnings.get("last"))
        comparable_event = bool(last_event) and not date_only_completed and not date_only_today
        if report is None:
            if comparable_event:
                row["earnings_status"] = "stale"
                row["earnings_stale"] = True
            elif has_completed_event or date_only_today:
                row["earnings_status"] = "unknown"
                row["earnings_stale"] = None
            else:
                row["earnings_status"] = "missing"
                row["earnings_stale"] = False
        elif not comparable_event or report_at is None:
            row["earnings_status"] = "unknown"
            row["earnings_stale"] = None
        elif last_event and report_at:
            stale = datetime.fromisoformat(last_event.replace("Z", "+00:00")) > datetime.fromisoformat(report_at.replace("Z", "+00:00"))
            row["earnings_status"] = "stale" if stale else "updated"
            row["earnings_stale"] = stale
        else:
            row["earnings_status"] = "updated"
            row["earnings_stale"] = False
        return row

    candidates = {}
    for item in _saved_watchlist_items():
        row = {key: value for key, value in item.items() if key != "sub_theme"}
        ticker = str(row.get("ticker") or "").upper()
        if not ticker:
            continue
        row["ticker"] = ticker
        row["origin"] = "candidate"
        row["origins"] = ["candidate"]
        row["held"] = False
        info = market.get(ticker)
        saved_type = str(row.get("type") or "").lower()
        live_type = _instrument_type(ticker, info) if info else "Unknown"
        row["instrument_type"] = live_type if live_type.startswith(("ETF", "Stock")) else (
            "ETF" if saved_type == "etf" else "Stock" if saved_type == "stock" else "Unknown")
        candidates[ticker] = enrich(row)

    book = _read_json(BOOK) if BOOK.exists() else {"positions": []}
    held_rows = []
    for position in book.get("positions") or []:
        ticker = str(position.get("ticker") or "").upper()
        if not ticker:
            continue
        info = market.get(ticker) or {}
        row = dict(candidates.get(ticker) or {
            "ticker": ticker, "sector": info.get("sector"), "type": None,
        })
        row.update({
            "held": True,
            "origin": "held and candidate" if ticker in candidates else "held",
            "origins": ["held", "candidate"] if ticker in candidates else ["held"],
            "instrument_type": (_instrument_type(ticker, info)
                                if _instrument_type(ticker, info).startswith(("ETF", "Stock"))
                                else row.get("instrument_type", "Unknown")),
            "sleeve": (_sleeve(ticker, info)
                       if _instrument_type(ticker, info).startswith(("ETF", "Stock")) else None),
        })
        held_rows.append(enrich(row))
    held_tickers = {row["ticker"] for row in held_rows}
    cleaned = held_rows + [row for ticker, row in candidates.items() if ticker not in held_tickers]
    return {"items": cleaned}


def _watch_log(action: str, ticker: str, row: dict, reason: str = "") -> None:
    import watchlist_log
    watchlist_log.append_event(DATA, {
        "as_of": datetime.now().strftime("%Y-%m-%d"),
        "action": action,
        "ticker": ticker,
        "reason": reason,
        "source": "argus",
        "row": row,
    })


@app.post("/api/watchlist")
def add_watchlist(item: WatchlistAdd, request: Request):
    _require_confirm_token(request)
    with _data_write_lock():
        ticker = _safe_ticker(item.ticker)
        current = _saved_watchlist_items()
        for it in current:
            if str(it.get("ticker", "")).upper() == ticker:
                raise HTTPException(409, f"{ticker} already on watchlist")
        entry = {"ticker": ticker, "sector": item.sector.strip() or "Other", "type": item.type}
        _validate_watchlist_add(entry, current)
        current.append(entry)
        _write_watchlist_items(current)
        _watch_log("add", ticker, entry, "added in Argus")
        return {"ok": True, "items": get_watchlist()["items"]}


@app.delete("/api/watchlist/{ticker}")
def remove_watchlist(ticker: str, request: Request):
    _require_confirm_token(request)
    with _data_write_lock():
        ticker = _safe_ticker(ticker)
        if not WATCHLIST.exists():
            raise HTTPException(404, "Watchlist empty")
        current = _saved_watchlist_items()
        removed = next((it for it in current if str(it.get("ticker", "")).upper() == ticker), None)
        new = [it for it in current if str(it.get("ticker", "")).upper() != ticker]
        if removed is None:
            raise HTTPException(404, f"{ticker} not on watchlist")
        _write_watchlist_items(new)
        _watch_log("drop", ticker, removed, "removed in Argus")
        return {"ok": True, "items": get_watchlist()["items"]}


@app.post("/api/watchlist/undo")
def undo_watchlist(request: Request):
    _require_confirm_token(request)
    with _data_write_lock():
        import watchlist_log
        events = watchlist_log.read_events(DATA)
        event = watchlist_log.last_undoable(events)
        if event is None:
            raise HTTPException(404, "Nothing to undo")
        current = _saved_watchlist_items()
        group = event.get("transaction_events") if isinstance(event.get("transaction_events"), list) else [event]
        updated = current
        for source_event in reversed(group):
            updated = watchlist_log.undo_items(updated, source_event)
        undo_events = []
        for source_event in group:
            undo_events.append({
                "as_of": datetime.now().strftime("%Y-%m-%d"),
                "action": "undo",
                "ticker": source_event.get("ticker"),
                "reason": f"undo {source_event.get('action')}",
                "source": "argus",
                "undo_of": source_event.get("id"),
                "row": source_event.get("row"),
            })
        undo_transaction_id = uuid.uuid4().hex
        _commit_watchlist_transaction(current, updated, undo_events, undo_transaction_id)
        undone = [row for row in watchlist_log.read_events(DATA)
                  if row.get("transaction_id") == undo_transaction_id]
        return {"ok": True, "undone": undone, "items": get_watchlist()["items"]}


@app.get("/api/spend")
def spend():
    import cost_ledger
    targets = _read_json(TARGETS) if TARGETS.exists() else {}
    return _weekly_spend_after_reconciliation(cost_ledger, targets, datetime.now(timezone.utc).date())


def _weekly_spend_after_reconciliation(cost_ledger, targets: dict, today) -> dict:
    """Keep dashboard totals and run previews aligned with the runner's budget gate."""
    try:
        spend = cost_ledger.weekly_spend(DATA, today, targets)
    except Exception as exc:
        print(f"Weekly spend reconciliation failed: {exc}", flush=True)
        raise HTTPException(503, "Could not reconcile recent model response costs; paid spending totals are unavailable.") from exc
    if not isinstance(spend, dict):
        print("Weekly spend reconciliation failed: invalid result", flush=True)
        raise HTTPException(503, "Could not reconcile recent model response costs; paid spending totals are unavailable.")
    failures = spend.get("reconciliation_failures") or []
    if failures:
        failure_list = failures if isinstance(failures, (list, tuple)) else [failures]
        print("Weekly spend reconciliation failed: " + "; ".join(map(str, failure_list)), flush=True)
        raise HTTPException(503, "Could not reconcile recent model response costs; paid spending totals are unavailable.")
    return spend


@app.get("/api/tiger/accounts")
def tiger_accounts():
    """List authorized account aliases; never return account identifiers to the browser."""
    from tiger_import import TigerImportError, oauth_trade_client, read_accounts
    client = None
    try:
        client = oauth_trade_client()
        records = read_accounts(client)
    except TigerImportError as exc:
        raise HTTPException(503, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(502, "Tiger account lookup failed; check OAuth authorization and retry") from exc
    finally:
        if client is not None:
            _close_broker_context(client)
    out = []
    aliases: dict[str, dict[str, str]] = {}
    for index, record in enumerate(records, 1):
        key = secrets.token_urlsafe(18)
        label = f"Account {index}"
        aliases[key] = {**record, "label": label}
        out.append({"account_key": key, "label": label,
                    "account_type": record["type"], "status": record["status"]})
    with _TIGER_ACCOUNTS_LOCK:
        _TIGER_ACCOUNTS.clear()
        _TIGER_ACCOUNTS.update(aliases)
    return {"accounts": out}


@app.post("/api/tiger/preview")
def tiger_preview(body: TigerPreviewRequest, request: Request):
    _require_confirm_token(request)
    from portfolio_import import account_identity, book_version
    from tiger_import import (TigerImportError, normalize_snapshot, oauth_trade_client,
                              read_snapshot)
    with _TIGER_ACCOUNTS_LOCK:
        account = _TIGER_ACCOUNTS.get(body.account_key)
    if account is None:
        raise HTTPException(400, "Refresh the Tiger account list and select an account")
    try:
        client = oauth_trade_client()
        snapshot = read_snapshot(client, account["id"], account["type"])
        normalized = normalize_snapshot(
            snapshot,
            account_id=account_identity("tiger", account["id"]),
            account_label=account["label"],
        )
    except TigerImportError as exc:
        raise HTTPException(502, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(502, "Tiger positions or assets query failed; no portfolio changes were made") from exc
    finally:
        if "client" in locals():
            _close_broker_context(client)
    preview_id = secrets.token_urlsafe(24)
    record = {
        "id": preview_id,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "book_version": book_version(BOOK),
        "snapshot": normalized,
        "replace_legacy": body.replace_legacy,
    }
    preview_dir = RUNS_DIR / "tiger-previews"
    preview_dir.mkdir(parents=True, exist_ok=True)
    (preview_dir / f"{preview_id}.json").write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    return {"preview_id": preview_id, "created_at": record["created_at"],
            "account_key": body.account_key, "account_label": account["label"],
            "scope": normalized["scope"],
            "fetched_at": normalized["fetched_at"], "currency": normalized["currency"],
            "position_count": normalized["position_count"],
            "positions": normalized.get("account", {}).get("positions", normalized["book"]["positions"]),
            "cash": normalized["book"]["cash"], "rejected": normalized["rejected"],
            "excluded": normalized["excluded"], "warnings": normalized["warnings"],
            "issues": normalized["issues"], "can_apply": normalized["can_apply"],
            "account_id": normalized.get("account", {}).get("account_id"),
            "existing_account": _existing_account_label(normalized.get("account", {}).get("account_id")),
            "has_legacy_account": _has_legacy_account(),
            "replaces_existing_account": _existing_account_label(normalized.get("account", {}).get("account_id")) is not None,
            "replaces_existing_legacy": bool(body.replace_legacy),
            "replace_legacy_choice_required": _has_legacy_account() and body.replace_legacy is None,
            "replaces_existing_positions": True,
            "empty_positions_require_confirmation": not normalized["book"]["positions"]}


@app.post("/api/tiger/apply")
def tiger_apply(body: TigerApplyRequest, request: Request):
    _require_confirm_token(request)
    if not body.confirm:
        raise HTTPException(400, "Set confirm=true after reviewing the replacement preview")
    if not re.fullmatch(r"[A-Za-z0-9_-]{20,80}", body.preview_id):
        raise HTTPException(400, "Invalid preview id")
    from portfolio_import import PortfolioImportError, apply_account
    preview_path = RUNS_DIR / "tiger-previews" / f"{body.preview_id}.json"
    if not preview_path.is_file():
        raise HTTPException(404, "Preview not found; fetch a fresh Tiger snapshot")
    try:
        record = json.loads(preview_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise HTTPException(400, "Preview is unreadable; fetch a fresh Tiger snapshot") from exc
    created = datetime.fromisoformat(record["created_at"])
    if (datetime.now(timezone.utc) - created).total_seconds() > 1800:
        raise HTTPException(409, "Preview expired; fetch a fresh Tiger snapshot")
    snapshot = record["snapshot"]
    if snapshot.get("scope") == "stocks_only" and not body.confirm_stock_only:
        raise HTTPException(400, "Confirm explicitly that this replacement imports stocks only")
    if not snapshot.get("can_apply"):
        raise HTTPException(400, {"message": "Snapshot contains unsupported or incomplete data", "issues": snapshot.get("issues"),
                                  "rejected": snapshot.get("rejected")})
    if not snapshot["book"]["positions"] and not body.confirm_empty:
        raise HTTPException(400, "Confirm explicitly to replace the portfolio with zero positions")
    account = snapshot.get("account")
    if not isinstance(account, dict):
        raise HTTPException(400, "Preview lacks the account snapshot; fetch a fresh preview")
    replace_legacy = _bound_legacy_choice(record, body.replace_legacy)
    try:
        with _data_write_lock():
            backup = apply_account(BOOK, account, record["book_version"], replace_legacy=bool(replace_legacy))
    except PortfolioImportError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"ok": True, "backup": backup.name if backup else None, "positions": len(account["positions"]),
            "currency": account["currency"], "account_id": account["account_id"]}


@app.get("/api/moomoo/accounts")
def moomoo_accounts():
    """List authorized real Moomoo Singapore account aliases only."""
    from moomoo_import import MoomooImportError, oauth_trade_client, read_accounts
    client = None
    try:
        client = oauth_trade_client()
        records = read_accounts(client)
    except MoomooImportError as exc:
        raise HTTPException(503, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(502, "Moomoo account lookup failed; check OpenD and account authorization") from exc
    finally:
        if client is not None:
            _close_broker_context(client)
    aliases: dict[str, dict[str, str]] = {}
    out = []
    for index, record in enumerate(records, 1):
        key = secrets.token_urlsafe(18)
        label = f"Moomoo account {index}"
        aliases[key] = {**record, "label": label}
        out.append({"account_key": key, "label": label, "account_type": record["type"], "status": record["status"]})
    with _MOOMOO_ACCOUNTS_LOCK:
        _MOOMOO_ACCOUNTS.clear()
        _MOOMOO_ACCOUNTS.update(aliases)
    return {"accounts": out}


@app.post("/api/moomoo/preview")
def moomoo_preview(body: TigerPreviewRequest, request: Request):
    _require_confirm_token(request)
    from moomoo_import import MoomooImportError, normalize_snapshot, oauth_trade_client, read_snapshot
    from portfolio_import import account_identity, book_version
    with _MOOMOO_ACCOUNTS_LOCK:
        account = _MOOMOO_ACCOUNTS.get(body.account_key)
    if account is None:
        raise HTTPException(400, "Refresh the Moomoo account list and select an account")
    client = None
    try:
        client = oauth_trade_client()
        raw = read_snapshot(client, account["id"], account["type"])
        normalized = normalize_snapshot(raw)
    except MoomooImportError as exc:
        raise HTTPException(502, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(502, "Moomoo positions refresh failed; no portfolio changes were made") from exc
    finally:
        if client is not None:
            _close_broker_context(client)
    account_snapshot = {
        "account_id": account_identity("moomoo", account["id"]),
        "broker": "moomoo_sg", "label": account["label"], "scope": "US_STOCKS",
        "currency": normalized["currency"], "cash": normalized["cash"], "available_cash": None,
        "fetched_at": normalized["fetched_at"], "positions": normalized["positions"],
    }
    normalized["account"] = account_snapshot
    preview_id = secrets.token_urlsafe(24)
    record = {"id": preview_id, "created_at": datetime.now(timezone.utc).isoformat(),
              "book_version": book_version(BOOK), "snapshot": normalized,
              "replace_legacy": body.replace_legacy}
    preview_dir = RUNS_DIR / "broker-previews"
    preview_dir.mkdir(parents=True, exist_ok=True)
    (preview_dir / f"{preview_id}.json").write_text(json.dumps(record, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    existing = _existing_account_label(account_snapshot["account_id"])
    return {"preview_id": preview_id, "created_at": record["created_at"],
            "account_key": body.account_key, "account_label": account["label"],
            "scope": normalized["scope"], "fetched_at": normalized["fetched_at"],
            "currency": "USD", "position_count": normalized["position_count"],
            "positions": normalized["positions"], "cash": normalized["cash"],
            "rejected": normalized["rejected"], "excluded": normalized["excluded"],
            "warnings": normalized["warnings"], "issues": normalized["issues"],
            "can_apply": normalized["can_apply"], "account_id": account_snapshot["account_id"],
            "existing_account": existing, "has_legacy_account": _has_legacy_account(),
            "replaces_existing_account": existing is not None,
            "replaces_existing_legacy": bool(body.replace_legacy),
            "replace_legacy_choice_required": _has_legacy_account() and body.replace_legacy is None,
            "replaces_existing_positions": True,
            "empty_positions_require_confirmation": not normalized["positions"]}


@app.post("/api/moomoo/apply")
def moomoo_apply(body: TigerApplyRequest, request: Request):
    _require_confirm_token(request)
    if not body.confirm:
        raise HTTPException(400, "Set confirm=true after reviewing the replacement preview")
    if not re.fullmatch(r"[A-Za-z0-9_-]{20,80}", body.preview_id):
        raise HTTPException(400, "Invalid preview id")
    from portfolio_import import PortfolioImportError, apply_account
    preview_path = RUNS_DIR / "broker-previews" / f"{body.preview_id}.json"
    if not preview_path.is_file():
        raise HTTPException(404, "Preview not found; fetch a fresh Moomoo snapshot")
    try:
        record = json.loads(preview_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise HTTPException(400, "Preview is unreadable; fetch a fresh Moomoo snapshot") from exc
    try:
        created = datetime.fromisoformat(record["created_at"])
        if (datetime.now(timezone.utc) - created).total_seconds() > 1800:
            raise HTTPException(409, "Preview expired; fetch a fresh Moomoo snapshot")
    except (KeyError, ValueError) as exc:
        raise HTTPException(400, "Preview timestamp is invalid; fetch a fresh Moomoo snapshot") from exc
    snapshot = record.get("snapshot") or {}
    if not body.confirm_stock_only:
        raise HTTPException(400, "Confirm explicitly that this replacement imports US stocks only")
    if not snapshot.get("can_apply"):
        raise HTTPException(400, {"message": "Snapshot contains unsupported or incomplete data",
                                  "issues": snapshot.get("issues"), "rejected": snapshot.get("rejected")})
    account = snapshot.get("account")
    if not isinstance(account, dict):
        raise HTTPException(400, "Preview lacks the account snapshot; fetch a fresh preview")
    if not account["positions"] and not body.confirm_empty:
        raise HTTPException(400, "Confirm explicitly to replace the account with zero positions")
    replace_legacy = _bound_legacy_choice(record, body.replace_legacy)
    try:
        with _data_write_lock():
            backup = apply_account(BOOK, account, record["book_version"], replace_legacy=bool(replace_legacy))
    except PortfolioImportError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"ok": True, "backup": backup.name if backup else None,
            "positions": len(account["positions"]), "currency": account["currency"],
            "account_id": account["account_id"]}


# ---------------------------------------------------------------------------
# Reports
# ---------------------------------------------------------------------------

@app.get("/api/stock-profile/{ticker}")
def stock_profile(ticker: str):
    canonical = _stock_profile_ticker(ticker)
    profile = _read_stock_profile(canonical)
    if profile is None:
        raise HTTPException(404, "No saved Stock Profile snapshot")
    return profile


@app.post("/api/stock-profile/{ticker}/refresh")
def stock_profile_refresh(ticker: str, request: Request):
    _require_confirm_token(request)
    canonical = _stock_profile_ticker(ticker)
    with _stock_profile_lock(canonical):
        try:
            profile = _refresh_stock_profile(canonical)
        except (RuntimeError, OSError) as exc:
            saved = _read_stock_profile(canonical)
            detail = str(exc).strip() or "Stock Profile refresh failed"
            if saved is None:
                raise HTTPException(502, detail) from exc
            return {"profile": saved, "refresh": {"ok": False, "error": detail}}
        return {"profile": profile, "refresh": {
            "ok": True, "completed_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}}


@app.get("/api/reports")
def reports(ticker: Optional[str] = None):
    items = _list_reports()
    themes_by_ticker = _current_report_themes()
    for item in items:
        item["current_themes"] = themes_by_ticker.get(item["ticker"].upper(), [])
    if ticker:
        t = _safe_ticker(ticker)
        items = [i for i in items if i["ticker"].upper() == t]
    # latest rating per ticker
    latest: dict[str, dict] = {}
    for i in items:
        tk = i["ticker"]
        if tk not in latest:
            latest[tk] = i
    return {"reports": items, "latest_by_ticker": latest}


@app.get("/api/reports/{report_id}")
def report_detail(report_id: str):
    if not re.fullmatch(r"[A-Za-z0-9.\-_]+", report_id):
        raise HTTPException(400, "Invalid report id")
    d = REPORTS_DIR / report_id
    md = d / "complete_report.md"
    if not md.exists():
        raise HTTPException(404, "Report not found")
    meta = _parse_report_meta(report_id, md)
    text = md.read_text(encoding="utf-8", errors="replace")
    return {"meta": meta, "markdown": text}


# ---------------------------------------------------------------------------
# Fund manager
# ---------------------------------------------------------------------------

def _history_row(run: dict) -> dict:
    row = {
        "date": run["date"],
        "path": run["rel"],
        "kind": run["kind"],
        "has_report": run["kind"] == "report",
        "has_json": run["report_json"] is not None,
        "has_stats": run["stats_path"] is not None,
    }
    if run.get("report_json") is not None:
        try:
            payload = _read_json(run["report_json"])
            bundle = _decision_bundle(payload)
            row.update({key: bundle[key] for key in (
                "fees_usd", "accounts_after", "trade_policy", "execution_assumption", "validated")})
            review = _fund_review_outcome(payload, run["kind"])
            row["review_outcome"] = review["review_outcome"]
            if review["incomplete_stage"]:
                row["incomplete_stage"] = review["incomplete_stage"]
            if review["incomplete_error"]:
                row["incomplete_error"] = review["incomplete_error"]
        except Exception:
            pass
    elif run["kind"] == "snapshot":
        row["review_outcome"] = "snapshot"
    return row


def _fund_payload(run: Optional[dict]) -> dict:
    history = [_history_row(r) for r in _fm_runs()]
    if run is None:
        return {"date": None, "path": None, "markdown": None, "decision": None, "trades": [],
                "decision_contract_version": None, "decision_context": None,
                "candidate_coverage": [], "position_results": [],
                "warnings": [], "validated": None, "fees_usd": None,
                "accounts_after": None, "trade_policy": None, "execution_assumption": None,
                "history": history}
    view = _load_run_view(run)
    bundle = _decision_bundle(view.get("json"))
    review = _fund_review_outcome(view.get("json"), run["kind"])
    return {
        "date": view.get("date"),
        "path": view.get("path"),
        "kind": view.get("kind"),
        "markdown": view.get("markdown"),
        "decision_contract_version": bundle["decision_contract_version"],
        "decision_context": bundle["decision_context"],
        "candidate_coverage": bundle["candidate_coverage"],
        "position_results": bundle["position_results"],
        "decision": bundle["decision"],
        "trades": bundle["trades"],
        "warnings": bundle["warnings"],
        "cash_decision": bundle["cash_decision"],
        "ending_cash": bundle["ending_cash"],
        "ending_cash_pct": bundle["ending_cash_pct"],
        "post_trade_risk": bundle["post_trade_risk"],
        "fees_usd": bundle["fees_usd"],
        "accounts_after": bundle["accounts_after"],
        "trade_policy": bundle["trade_policy"],
        "execution_assumption": bundle["execution_assumption"],
        "validated": bundle["validated"],
        **review,
        "history": history,
    }


@app.get("/api/fund-manager")
def fund_manager():
    runs = _fm_runs()
    chosen = next((r for r in runs if r["kind"] == "report"), None)
    if chosen is None and runs:
        chosen = runs[0]
    return _fund_payload(chosen)


@app.get("/api/fund-manager/at")
def fund_manager_at(path: str):
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}(?:/\d{6}_[A-Za-z0-9]+)?", path):
        raise HTTPException(400, "Invalid path")
    run = next((r for r in _fm_runs() if r["rel"] == path), None)
    if run is None:
        raise HTTPException(404, "No fund manager run at that path")
    return _fund_payload(run)


@app.get("/api/fund-manager/{date}")
def fund_manager_date(date: str):
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
        raise HTTPException(400, "Invalid date")
    runs = [r for r in _fm_runs() if r["date"] == date]
    if not runs:
        raise HTTPException(404, "No fund manager run for that date")
    chosen = next((r for r in runs if r["kind"] == "report"), runs[0])
    return _fund_payload(chosen)


# ---------------------------------------------------------------------------
# Runs
# ---------------------------------------------------------------------------

def _spawn_run(meta: dict, args: list[str]) -> None:
    """Background worker: run native pipeline, stream stdout to log."""
    rid = meta["id"]
    log_path = _run_log_path(rid)
    meta["status"] = "running"
    meta["pid"] = None
    _save_run(meta)

    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0

    try:
        with open(log_path, "w", encoding="utf-8", errors="replace") as log:
            log.write(f"# Argus run {rid}\n# cmd: {' '.join(args)}\n# started {meta['started_at']}\n\n")
            log.flush()
            run_env = os.environ.copy()
            run_env["ARGUS_RUN_RESULT_FILE"] = str(RUNS_DIR / rid / "result.json")
            proc = subprocess.Popen(
                args,
                cwd=str(TA_ROOT),
                env=run_env,
                stdout=log,
                stderr=subprocess.STDOUT,
                text=True,
                creationflags=creationflags,
            )
            meta["pid"] = proc.pid
            _save_run(meta)
            code = proc.wait()
            meta["exit_code"] = code
            meta["status"] = "succeeded" if code == 0 else ("skipped" if code == 75 else "failed")
            meta["finished_at"] = datetime.now(timezone.utc).isoformat()
            _save_run(meta)
            log.write(f"\n# finished status={meta['status']} exit={code}\n")
    except Exception as e:
        meta["status"] = "failed"
        meta["error"] = str(e)
        meta["finished_at"] = datetime.now(timezone.utc).isoformat()
        _save_run(meta)
        try:
            with open(log_path, "a", encoding="utf-8") as log:
                log.write(f"\n# ERROR: {e}\n")
        except Exception:
            pass


@app.get("/api/runs")
def runs_list():
    return {"runs": _list_runs(), "flags": _script_flags()}


@app.get("/api/runs/{run_id}")
def runs_get(run_id: str):
    meta = _load_run(run_id)
    log_path = _run_log_path(run_id)
    log_tail = ""
    if log_path.exists():
        text = log_path.read_text(encoding="utf-8", errors="replace")
        log_tail = text[-20000:]
    return {"meta": meta, "log_tail": log_tail}


@app.get("/api/runs/{run_id}/log")
def runs_log_stream(run_id: str, from_byte: int = Query(0, ge=0)):
    """SSE-ish plain text stream: returns new log bytes (poll-friendly)."""
    _load_run(run_id)
    log_path = _run_log_path(run_id)
    if not log_path.exists():
        return {"offset": 0, "chunk": "", "done": False}

    data = log_path.read_bytes()
    chunk = data[from_byte:].decode("utf-8", errors="replace")
    meta = _load_run(run_id)
    done = meta.get("status") in ("succeeded", "failed", "skipped", "interrupted")
    return {"offset": len(data), "chunk": chunk, "done": done, "status": meta.get("status")}


SCOUT_SCRIPT = TA_ROOT / "addons" / "theme_scout" / "run_theme_scout.ps1"
SCOUT_DIR = DATA / "theme_scout"


def _latest_theme_scout() -> dict:
    if not SCOUT_DIR.exists():
        return {"report": None, "screen": None, "markdown": "", "date": None}
    dates = sorted([p for p in SCOUT_DIR.iterdir() if p.is_dir()], key=lambda p: p.name, reverse=True)
    chosen = None
    for folder in dates:
        if (folder / "report.json").exists() or (folder / "screen.json").exists():
            chosen = folder
            break
    if chosen is None:
        return {"report": None, "screen": None, "markdown": "", "date": None}
    report = _read_json(chosen / "report.json") if (chosen / "report.json").exists() else None
    screen = _read_json(chosen / "screen.json") if (chosen / "screen.json").exists() else None
    md_path = chosen / "report.md"
    if not md_path.exists():
        md_path = chosen / "screen.md"
    markdown = md_path.read_text(encoding="utf-8", errors="replace") if md_path.exists() else ""
    return {
        "date": chosen.name,
        "report": report,
        "screen": screen.get("ranked") if isinstance(screen, dict) else None,
        "tier_candidates": (screen or {}).get("tier_candidates") if isinstance(screen, dict) else None,
        "markdown": markdown,
        "relative_strength": (report or {}).get("relative_strength") if isinstance(report, dict) else None,
        "changes": (report or {}).get("changes") if isinstance(report, dict) else None,
        "model_skipped": (report or {}).get("model_skipped") if isinstance(report, dict) else True,
    }


@app.get("/api/theme-scout")
def theme_scout_view():
    return _latest_theme_scout()


def _latest_watchlist_proposal() -> Path | None:
    if not SCOUT_DIR.is_dir():
        return None
    folders = sorted((p for p in SCOUT_DIR.iterdir() if p.is_dir() and re.fullmatch(r"\d{4}-\d{2}-\d{2}", p.name)),
                     key=lambda p: p.name, reverse=True)
    return next((folder / "watchlist_proposals.json" for folder in folders
                 if (folder / "watchlist_proposals.json").is_file()), None)


def _proposal_payload_hash(proposal: dict) -> str:
    payload = json.dumps(proposal, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


@app.get("/api/watchlist/proposal")
def watchlist_proposal_view():
    path = _latest_watchlist_proposal()
    if path is None:
        return {"proposal": None, "applicable": False, "reason": "No scout proposal is available."}
    proposal = _read_json(path)
    coverage = {key: proposal.get(key) for key in (
        "ranking_status", "ranking_count", "ranking_expected_count",
        "ranking_missing_tickers", "ranking_warnings") if key in proposal}
    saved = _saved_watchlist_items()
    current_version = _watchlist_version(saved)
    base_version = proposal.get("base_watchlist_version")
    book = _read_json(BOOK) if BOOK.exists() else {"positions": []}
    held = {str(row.get("ticker") or "").upper() for row in book.get("positions") or []}
    staged = _staged_tickers()
    saved_by = {row["ticker"]: row for row in saved}
    proposed_by = {str(row.get("ticker") or "").upper(): row for row in proposal.get("proposed") or []
                   if isinstance(row, dict)}
    review_changes = []
    for change in proposal.get("changes") or []:
        if not isinstance(change, dict) or change.get("action") not in {"add", "drop"}:
            continue
        ticker = str(change.get("ticker") or "").upper()
        row = proposed_by.get(ticker) if change["action"] == "add" else saved_by.get(ticker)
        blocked = ""
        if change["action"] == "drop" and ticker in held:
            blocked = "This instrument is currently held."
        elif change["action"] == "drop" and ticker in staged:
            blocked = "This instrument has a staged order."
        review_changes.append({**change, "sector": (row or {}).get("sector"),
                               "type": (row or {}).get("type"), "blocked_reason": blocked})
    if not base_version:
        return {"proposal": proposal, "review_changes": review_changes, "coverage": coverage,
                "date": path.parent.name, "base_watchlist_version": None,
                "current_watchlist_version": current_version, "applicable": False,
                "reason": "This proposal predates watchlist versioning. Run the scout again to review it safely."}
    stale = base_version != current_version
    proposal_sha256 = _proposal_payload_hash(proposal)
    return {"proposal": proposal, "review_changes": review_changes, "coverage": coverage,
            "date": path.parent.name,
            "base_watchlist_version": base_version, "current_watchlist_version": current_version,
            "proposal_sha256": proposal_sha256,
            "applicable": not stale,
            "reason": "The watchlist changed after this proposal was generated." if stale else ""}


@app.post("/api/watchlist/proposal/apply")
def apply_watchlist_proposal(body: WatchlistProposalApply, request: Request):
    _require_confirm_token(request)
    if not body.confirm:
        raise HTTPException(400, "Set confirm=true after reviewing the selected proposal changes")
    try:
        proposal_date = datetime.strptime(body.date, "%Y-%m-%d").date().isoformat()
    except ValueError as exc:
        raise HTTPException(400, "date must be YYYY-MM-DD") from exc
    adds = [_safe_ticker(t) for t in body.add]
    drops = [_safe_ticker(t) for t in body.drop]
    if len(set(adds)) != len(adds) or len(set(drops)) != len(drops) or set(adds) & set(drops):
        raise HTTPException(400, "Proposal selections must be unique and cannot add and drop the same ticker")

    with _data_write_lock():
        path = SCOUT_DIR / proposal_date / "watchlist_proposals.json"
        if not path.is_file():
            raise HTTPException(404, "Scout proposal not found")
        proposal = _read_json(path)
        proposal_version = proposal.get("base_watchlist_version")
        current = _saved_watchlist_items()
        current_version = _watchlist_version(current)
        if not proposal_version or proposal_version != body.base_watchlist_version or current_version != proposal_version:
            raise HTTPException(409, "The watchlist changed after this proposal was generated. Rerun the scout before applying it.")
        if not re.fullmatch(r"[0-9a-f]{64}", body.proposal_sha256) or _proposal_payload_hash(proposal) != body.proposal_sha256:
            raise HTTPException(409, "The scout proposal changed after review. Review the current proposal before applying it.")
        sectors = _validate_scout_sectors(proposal.get("sectors") or [])
        changes = {(str(row.get("action") or ""), str(row.get("ticker") or "").upper()): row
                   for row in proposal.get("changes") or [] if isinstance(row, dict)}
        if any(("add", ticker) not in changes for ticker in adds):
            raise HTTPException(400, "An add selection is not part of this proposal")
        if any(("drop", ticker) not in changes for ticker in drops):
            raise HTTPException(400, "A drop selection is not part of this proposal")
        if not adds and not drops:
            raise HTTPException(400, "Select at least one proposal change to apply")

        book = _read_json(BOOK) if BOOK.exists() else {"positions": []}
        held = {str(row.get("ticker") or "").upper() for row in book.get("positions") or []}
        staged = _staged_tickers()
        protected = (set(drops) & held) | (set(drops) & staged)
        if protected:
            raise HTTPException(409, "Held or staged names cannot be removed: " + ", ".join(sorted(protected)))

        proposed = {str(row.get("ticker") or "").upper(): row for row in proposal.get("proposed") or []
                    if isinstance(row, dict) and row.get("ticker")}
        current_by_ticker = {row["ticker"]: row for row in current}
        missing_drops = set(drops) - set(current_by_ticker)
        if missing_drops:
            raise HTTPException(409, "Proposal drops are no longer on the watchlist: " + ", ".join(sorted(missing_drops)))
        if any(ticker not in proposed for ticker in adds):
            raise HTTPException(400, "An add selection has no proposed candidate row")
        updated = [row for row in current if row["ticker"] not in set(drops)]
        updated_tickers = {row["ticker"] for row in updated}
        for ticker in adds:
            if ticker in updated_tickers:
                raise HTTPException(409, f"{ticker} is already on the watchlist")
            row = dict(proposed[ticker])
            row["ticker"] = _safe_ticker(ticker)
            sector = str(row.get("sector") or "").strip()
            if not sector:
                raise HTTPException(400, f"{ticker} has no sector classification")
            if row.get("type", "stock") not in ("stock", "etf"):
                raise HTTPException(400, f"{ticker} has an unsupported instrument type")
            sector_key = _canonical_sector_key(sector)
            selected_group = next((code for code in sectors
                                   if sector_key == _canonical_sector_key(code)), None)
            if selected_group is None:
                raise HTTPException(400, f"{ticker} is outside the selected discovery sectors")
            _validate_watchlist_add(row, updated)
            updated.append(row)
            updated_tickers.add(ticker)

        import watchlist_log
        event_group = []
        for ticker in drops:
            event_group.append({
                "as_of": datetime.now().strftime("%Y-%m-%d"), "action": "drop", "ticker": ticker,
                "reason": changes[("drop", ticker)].get("reason") or "approved from scout proposal",
                "source": "scout_review", "row": current_by_ticker[ticker],
            })
        for ticker in adds:
            event_group.append({
                "as_of": datetime.now().strftime("%Y-%m-%d"), "action": "add", "ticker": ticker,
                "reason": changes[("add", ticker)].get("reason") or "approved from scout proposal",
                "source": "scout_review", "row": proposed[ticker],
            })
        _commit_watchlist_transaction(current, updated, event_group, uuid.uuid4().hex)
        return {"ok": True, "items": get_watchlist()["items"],
                "watchlist_version": _watchlist_version(updated), "added": adds, "dropped": drops}


@app.post("/api/theme-scout")
def theme_scout_run(body: ScoutRequest, request: Request):
    _require_confirm_token(request)
    if not body.confirm:
        raise HTTPException(400, "Set confirm=true after acknowledging the screen or the weekly configured model call")
    if body.mode not in ("screen", "weekly"):
        raise HTTPException(400, "mode must be screen or weekly")
    preview = _build_scout_manifest(body)
    if (not body.manifest_sha256 or
            not secrets.compare_digest(body.manifest_sha256, preview["manifest_sha256"])):
        raise HTTPException(409, "Scout inputs or configuration changed after review. Review the current scout manifest and confirm again.")
    sectors = preview["manifest"]["sectors"]
    if not RUNNER.exists():
        raise HTTPException(500, f"Native runner missing: {RUNNER}")
    args = [sys.executable, str(RUNNER), "--ta-root", str(TA_ROOT), "--data-root", str(DATA),
            "--scout-mode", body.mode, "--manifest-input-fingerprint",
            preview["manifest"]["input_fingerprint"]["sha256"]]
    if body.include_llm:
        args.append("--scout-llm")
    if body.single_call:
        args.append("--scout-single-call")
    args.extend(["--scout-sectors", *sectors])
    est_min = 3 if body.mode == "screen" or not body.include_llm else 6
    rid = datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex[:6]
    meta = {
        "id": rid,
        "status": "queued",
        "started_at": datetime.now(timezone.utc).isoformat(),
        "finished_at": None,
        "exit_code": None,
        "pid": None,
        "args": args,
        "options": body.model_dump(),
        "estimate_minutes": est_min,
        "ticker_count": 0,
        "kind": "theme_scout",
    }
    (RUNS_DIR / rid).mkdir(parents=True, exist_ok=True)
    _save_run(meta)
    _run_log_path(rid).write_text("", encoding="utf-8")
    threading.Thread(target=_spawn_run, args=(meta, args), daemon=True).start()
    return {"run": meta}


def _build_scout_manifest(body: ScoutRequest) -> dict:
    if body.mode not in ("screen", "weekly"):
        raise HTTPException(400, "mode must be screen or weekly")
    if body.include_llm and body.mode != "weekly":
        raise HTTPException(400, "A paid scout call is available only in weekly mode")
    sectors = _validate_scout_sectors(body.sectors or list(SCOUT_SECTOR_LABELS)[:MAX_SCOUT_SECTORS])
    model_snapshot = _catalog_snapshot()
    seat_payload = agent_config.public_payload(snapshot=model_snapshot)
    scout_seat = next((seat for seat in seat_payload.get("seats", []) if seat.get("id") == "theme_scout"), None)
    if body.include_llm and scout_seat is None:
        raise HTTPException(409, "Theme scout model configuration is unavailable")
    targets = _read_json(TARGETS) if TARGETS.is_file() else {}
    effective_trade_policy = None
    if body.include_llm:
        try:
            from fund_manager.trade_validation import parse_trade_policy
            effective_trade_policy = parse_trade_policy(targets)
        except (ImportError, ValueError) as exc:
            raise HTTPException(400, f"Trade policy is invalid: {exc}") from exc
    input_fingerprint = _execution_input_fingerprint(
        model_ids=[scout_seat.get("model")] if body.include_llm and scout_seat else [],
        snapshot=model_snapshot)
    book = _read_json(BOOK) if BOOK.is_file() else {"positions": []}
    holdings = list(dict.fromkeys(str(row.get("ticker") or "").upper()
                                  for row in book.get("positions") or [] if row.get("ticker")))
    held = set(holdings)
    candidates = list(dict.fromkeys(str(row.get("ticker") or "").upper()
                                    for row in _saved_watchlist_items()
                                    if row.get("ticker") and str(row.get("ticker")).upper() not in held))
    sector_etfs = [{"ticker": ticker, "sector": SCOUT_SECTOR_LABELS[ticker]}
                   for ticker in sectors]
    estimate = ((float(scout_seat["est_cost_usd"])
                 if scout_seat.get("est_cost_usd") is not None else None)
                if body.include_llm else 0.0)
    import cost_ledger
    cost_policy = cost_ledger.budget_policy(targets)
    weekly_spend = _weekly_spend_after_reconciliation(cost_ledger, targets, datetime.now(timezone.utc).date())
    manifest = {
        "mode": body.mode,
        "sectors": sectors,
        "include_llm": body.include_llm,
        "trade_policy": effective_trade_policy,
        "single_call": bool(body.include_llm and body.single_call),
        "model": ({key: scout_seat.get(key) for key in
                   ("id", "label", "model", "effort", "max_tokens", "temperature", "est_cost_usd")}
                  if body.include_llm and scout_seat else None),
        "retry_policy": "zero automatic retries" if body.include_llm and body.single_call else "configured runtime retry policy",
        "model_scope": {
            "holdings": holdings,
            "saved_candidates": candidates,
            "selected_sector_etfs": sector_etfs,
            "dynamic_discovery": {
                "source": "Yahoo sector screener plus free market-data screen",
                "max_stock_tickers_per_sector": 20,
                "maximum_stock_tickers": 20 * len(sectors),
                "actual_tickers_known_before_run": False,
                "note": "The free screen selects discovered stock symbols before the scout model request; the exact discovered symbols appear in the run report.",
            },
            "fixed_market_context": ["SPY", "QQQ", "SMH"],
        },
        "input_fingerprint": input_fingerprint,
        "cost_estimate": {
            "amount_usd": estimate,
            "is_hard_ceiling": False,
            "verified_current": False,
            "source": "local_model_price_and_token_estimate" if estimate is not None and body.include_llm
                      else "unavailable" if body.include_llm else "no_paid_model_call",
            "note": ("Local model-based estimate only; rates are not verified current and this is not a spending cap. Check actual provider cost after the call."
                     if body.include_llm and estimate is not None
                     else "Unavailable: the configured scout model has no local price and token estimate. Check actual provider cost after the call."
                     if body.include_llm
                     else "No paid model call is included."),
        },
        "spending_controls": {
            "weekly_budget_enabled": cost_policy.get("enabled", True),
            "weekly_budget_usd": cost_policy["weekly_usd"],
            "spent_usd": weekly_spend["spent_usd"],
            "note": ("Weekly spending check is disabled; usage is still recorded."
                     if not cost_policy.get("enabled", True)
                     else "Runner checks the weekly allowance before this request; the local estimate is not a provider-side cap."),
        },
    }
    request_values = body.model_dump()
    request_values.pop("confirm", None)
    request_values.pop("manifest_sha256", None)
    manifest["request"] = request_values
    digest = hashlib.sha256(json.dumps(manifest, sort_keys=True, separators=(",", ":"),
                                              ensure_ascii=False).encode("utf-8")).hexdigest()
    return {"manifest": manifest, "manifest_sha256": digest}


def _execution_input_fingerprint(*, include_research_profile: bool = False,
                                 model_ids: list[str] | None = None,
                                 snapshot: dict | None = None) -> dict:
    config_paths = {
        "agent_config": Path(agent_config.config_path()),
        "model_rates": Path(agent_config.models_path()),
        "argus_runner": RUNNER,
        "argus_run_inputs": ROOT / "run_inputs.py",
    }
    rate_inventory = _effective_model_rates(model_ids or [], snapshot=snapshot)
    return _fingerprint_run_inputs(DATA, TA_ROOT, config_paths,
                                   include_research_profile=include_research_profile,
                                   model_rate_inventory=rate_inventory)


def _effective_model_rates(model_ids: list[str], snapshot: dict | None = None) -> list[dict]:
    module = _model_inventory_module()
    if module is not None and hasattr(module, "effective_rates"):
        return module.effective_rates(model_ids, snapshot=snapshot if snapshot is not None else _catalog_snapshot())
    wanted = set(model_ids)
    return [{key: row.get(key) for key in ("id", "usd_per_mtok_in", "usd_per_mtok_out")}
            for row in _catalog_rows() if row.get("id") in wanted]


@app.post("/api/theme-scout/manifest")
def theme_scout_manifest(body: ScoutRequest):
    return _build_scout_manifest(body)


def _build_run_manifest(body: RunRequest) -> dict:
    if body.no_llm and body.analysis_only:
        raise HTTPException(400, "ANL-only requires paid ticker analysis; use snapshot mode for a no-LLM run")
    if body.analysis_date and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", body.analysis_date):
        raise HTTPException(400, "analysis_date must be YYYY-MM-DD")
    if body.since and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", body.since):
        raise HTTPException(400, "since must be YYYY-MM-DD")
    requested = list(dict.fromkeys(_safe_ticker(t) for t in body.tickers))
    book = _read_json(BOOK) if BOOK.is_file() else {"positions": []}
    holdings = list(dict.fromkeys(str(row.get("ticker") or "").upper()
                                  for row in book.get("positions") or [] if row.get("ticker")))
    saved = _saved_watchlist_items()
    candidates = list(dict.fromkeys(str(row.get("ticker") or "").upper() for row in saved
                                    if row.get("ticker") and str(row.get("ticker")).upper() not in holdings))
    eligible = (holdings if body.run_agents else []) + (candidates if body.include_watchlist else [])
    eligible = list(dict.fromkeys(eligible))
    if requested:
        invalid = sorted(set(requested) - set(eligible))
        if invalid and not body.no_llm:
            raise HTTPException(400, "Selected tickers are outside the enabled ANL scope: " + ", ".join(invalid))
        analysis_tickers = [ticker for ticker in eligible if ticker in requested]
    else:
        analysis_tickers = eligible
    if body.analysis_only and not requested:
        raise HTTPException(400, "ANL-only requires explicit ticker selection")
    if body.analysis_only and not analysis_tickers:
        raise HTTPException(400, "ANL-only has no eligible selected tickers")
    if not body.no_llm and (body.run_agents or body.include_watchlist) and not analysis_tickers and not body.analysis_only:
        raise HTTPException(400, "The enabled ANL scope has no eligible tickers")

    if body.no_llm:
        mode = "snapshot"
    elif body.analysis_only:
        mode = "ANL"
    elif analysis_tickers:
        mode = "ANL+REV"
    else:
        mode = "REV"
    if mode == "snapshot":
        # Snapshot runs execute no fresh LLM ticker analysis even when the form
        # retains ticker selections from a prior paid run.
        analysis_tickers = []

    portfolio_tickers = holdings + candidates
    model_snapshot = _catalog_snapshot()
    seat_payload = agent_config.public_payload(snapshot=model_snapshot)
    safe_fields = ("id", "label", "pipeline", "model", "max_tokens", "est_input_tokens", "est_output_tokens", "est_cost_usd")
    all_seats = [{**{key: seat.get(key) for key in safe_fields},
                  "max_tokens_setting": seat.get("max_tokens") if seat.get("max_tokens") is not None
                  else "not explicitly set; runtime default"}
                 for seat in seat_payload.get("seats") or []]
    native_seats = [seat for seat in all_seats if seat.get("pipeline") == "native"]
    fund_seats_by_id = {seat.get("id"): seat for seat in all_seats if seat.get("pipeline") == "fund"}
    stages = []
    if mode == "snapshot":
        stages = [
            {"id": "SCR", "name": "Market data preflight and screen", "paid": False},
            {"id": "REV-SNAPSHOT", "name": "No-LLM portfolio snapshot", "paid": False},
        ]
    if mode in {"ANL", "ANL+REV"}:
        stages.extend({"id": f"ANL:{ticker}", "name": f"Fresh ticker analysis: {ticker}", "paid": True,
                       "workflow": ["market", "sentiment", "news", "fundamentals", "bull/bear research",
                                    "research manager", "trader", "ticker risk committee", "portfolio manager"],
                       "configured_seats": native_seats}
                      for ticker in analysis_tickers)
    if mode in {"REV", "ANL+REV"}:
        stages.extend([
            {"id": "REV:DRAFT", "name": "Portfolio review draft", "paid": True,
             "seat": fund_seats_by_id.get("fm_manager")},
            {"id": "REV:RISK:1", "name": "Portfolio risk committee, round 1", "paid": True,
             "seats": [fund_seats_by_id.get(key) for key in
                       ("fm_aggressive", "fm_conservative", "fm_neutral")]},
            {"id": "REV:FINAL", "name": "Portfolio review final", "paid": True,
             "seat": fund_seats_by_id.get("fm_manager")},
        ])
    if body.include_risk:
        # This selects existing ticker risk notes as context; it is not another run stage.
        for stage in stages:
            if stage["id"] == "REV:DRAFT":
                stage["include_existing_ticker_risk_notes"] = True

    targets = _read_json(TARGETS) if TARGETS.is_file() else {}
    try:
        from fund_manager.trade_validation import parse_trade_policy
        effective_trade_policy = parse_trade_policy(targets)
    except (ImportError, ValueError) as exc:
        raise HTTPException(400, f"Trade policy is invalid: {exc}") from exc
    import cost_ledger
    cost_policy = cost_ledger.budget_policy(targets)
    expected_paid = len(analysis_tickers) if mode in {"ANL", "ANL+REV"} else 0
    include_rev = mode in {"REV", "ANL+REV"}
    cost_estimate = (expected_paid * cost_policy["native_run_estimate_usd"]
                     + (cost_policy["fund_manager_estimate_usd"] if include_rev else 0))
    spend = _weekly_spend_after_reconciliation(cost_ledger, targets, datetime.now(timezone.utc).date())
    report_sources = {}
    report_date_anchor = body.analysis_date or datetime.now(timezone.utc).date().isoformat()
    for ticker in portfolio_tickers:
        latest = None
        if REPORTS_DIR.is_dir():
            for folder in REPORTS_DIR.iterdir():
                match = re.fullmatch(r"(.+)_(\d{8}_\d{6})", folder.name)
                if folder.is_dir() and match and match.group(1).upper() == ticker and (folder / "complete_report.md").is_file():
                    if latest is None or match.group(2) > latest[0]:
                        latest = (match.group(2), folder)
        if latest is None:
            report_sources[ticker] = {"status": "missing", "analysis_date": None}
            continue
        stamp, folder = latest
        text_header = (folder / "complete_report.md").read_text(encoding="utf-8", errors="replace")[:1500]
        match_date = re.search(r"Analysis date:\s*(\S+)", text_header)
        source_date = match_date.group(1) if match_date else f"{stamp[:4]}-{stamp[4:6]}-{stamp[6:8]}"
        if ticker in holdings and body.since and stamp[:8] < body.since.replace("-", ""):
            status = "excluded_by_since"
        else:
            try:
                age = (datetime.strptime(report_date_anchor, "%Y-%m-%d").date()
                       - datetime.strptime(source_date, "%Y-%m-%d").date()).days
            except ValueError:
                age = None
            status = "unknown" if age is None else "future" if age < 0 else "current" if age == 0 else "reused" if age <= 7 else "stale"
        report_sources[ticker] = {"status": status, "analysis_date": source_date,
                                  "report_dir": folder.name}
    paid_seats = (native_seats if analysis_tickers else [])
    if include_rev:
        paid_seats += list(fund_seats_by_id.values())
    model_ids = list(dict.fromkeys(str(seat.get("model")) for seat in paid_seats if seat.get("model")))
    price_models = _effective_model_rates(model_ids, snapshot=model_snapshot)
    input_fingerprint = _execution_input_fingerprint(
        include_research_profile=bool(analysis_tickers), model_ids=model_ids,
        snapshot=model_snapshot)
    research_sources = research_profile_paths(TA_ROOT) if analysis_tickers else {}
    manifest = {
        "mode": mode,
        "stock_analysis_profile": "research_only_v1" if analysis_tickers else None,
        "stock_analysis_prompt_policy": "native profile prompts; custom stock seat text suppressed; seat settings retained"
        if analysis_tickers else None,
        "trade_policy": effective_trade_policy,
        "request": {key: value for key, value in body.model_dump().items()
                    if key not in {"confirm", "manifest_sha256"}},
        "analysis_date": body.analysis_date or "auto (resolved by market preflight)",
        "since": body.since or None,
        "fresh_analysis_tickers": analysis_tickers,
        "portfolio_review_context_tickers": portfolio_tickers if include_rev else [],
        "portfolio_report_inputs": report_sources if include_rev else {},
        "stages": stages,
        "portfolio_context": {"holdings": holdings, "cash": book.get("cash"),
                              "saved_candidates": candidates} if include_rev or mode == "snapshot" else None,
        "input_fingerprint": input_fingerprint,
        "stock_analysis_profile_fingerprint": {
            "files": {key: input_fingerprint["files"].get(key) for key in research_sources},
            "sha256": hashlib.sha256(json.dumps(
                {key: input_fingerprint["files"].get(key) for key in research_sources},
                sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")).hexdigest()
            if research_sources else None,
        } if analysis_tickers else None,
        "cost_estimate": {
            "amount_usd": round(cost_estimate, 4),
            "kind": "configured_budget_planning_placeholder",
            "assumptions": {"per_native_ticker_usd": cost_policy["native_run_estimate_usd"],
                            "per_fund_manager_run_usd": cost_policy["fund_manager_estimate_usd"],
                            "native_ticker_count": expected_paid, "fund_manager_runs": int(include_rev)},
            "is_hard_ceiling": False,
            "note": "Configured budget-planning placeholder from local weekly-ledger settings, not a model-priced estimate or provider price quote. Actual provider cost depends on model rates, tokens, tools, retries, and scope; check after the call.",
        },
        "spending_controls": {
            "weekly_budget_usd": cost_policy["weekly_usd"],
            "weekly_budget_enabled": cost_policy.get("enabled", True),
            "spent_usd": spend["spent_usd"],
            "unpriced_runs": spend.get("unpriced_runs", 0),
            "gate": "Runner checks allowance before every native ticker and before the fund-manager stage. It does not impose a provider-side hard ceiling.",
        },
        "model_price_inventory": {
            "rates": price_models,
            "pricing_note": seat_payload.get("pricing_note") or "No local model pricing note.",
            "verified_current": False,
            "warning": "Local rates are inventory only and have not been independently verified as current provider prices.",
        },
        "outputs": {"ticker_reports": "data/logs/reports/<ticker>_<date>_<time>/",
                    "portfolio_report": "data/fund_manager/<analysis-date>/<run-id>/",
                    "run_log": "Argus run history and log"},
    }
    digest = hashlib.sha256(json.dumps(manifest, sort_keys=True, separators=(",", ":"),
                                      ensure_ascii=False).encode("utf-8")).hexdigest()
    return {"manifest": manifest, "manifest_sha256": digest}


@app.post("/api/runs/manifest")
def runs_manifest(body: RunRequest):
    return _build_run_manifest(body)


@app.post("/api/runs")
def runs_start(body: RunRequest, request: Request):
    _require_confirm_token(request)
    if not body.confirm:
        raise HTTPException(400, "Set confirm=true after acknowledging cost/time warning")
    if not RUNNER.exists():
        raise HTTPException(500, f"Native runner missing: {RUNNER}")
    approved_manifest = _build_run_manifest(body)
    if not body.manifest_sha256 or not secrets.compare_digest(body.manifest_sha256, approved_manifest["manifest_sha256"]):
        raise HTTPException(409, "The run scope or configuration changed after review. Review the current manifest and confirm again.")
    flags = _script_flags()
    manifest = approved_manifest["manifest"]
    tickers = manifest["fresh_analysis_tickers"]
    n = len(tickers)
    est_min = 0 if body.no_llm else (int(round(n * 2.5)) + (9 if manifest["mode"] in {"REV", "ANL+REV"} else 0))

    args = [sys.executable, str(RUNNER), "--ta-root", str(TA_ROOT), "--data-root", str(DATA),
            "--manifest-input-fingerprint", manifest["input_fingerprint"]["sha256"],
            "--manifest-analysis-tickers-json", json.dumps(tickers, separators=(",", ":"))]
    if body.run_agents:
        args.append("--run-agents")
    if body.analysis_only:
        args.append("--anl-only")
    if body.no_llm:
        args.append("--no-llm")
    if body.include_risk:
        args.append("--include-risk")
    if body.no_macro:
        args.append("--no-macro")
    if body.include_watchlist:
        args.append("--include-watchlist")
    if body.analysis_date:
        args.extend(["--analysis-date", body.analysis_date])
    if body.since:
        args.extend(["--since", body.since])
    if tickers:
        args.extend(["--tickers", *tickers])

    rid = datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex[:6]
    meta = {
        "id": rid,
        "status": "queued",
        "started_at": datetime.now(timezone.utc).isoformat(),
        "finished_at": None,
        "exit_code": None,
        "pid": None,
        "args": args,
        "options": body.model_dump(),
        "estimate_minutes": est_min,
        "ticker_count": n,
        "manifest": manifest,
        "manifest_sha256": approved_manifest["manifest_sha256"],
        "estimated_cost_usd": manifest["cost_estimate"]["amount_usd"],
    }
    (RUNS_DIR / rid).mkdir(parents=True, exist_ok=True)
    _save_run(meta)
    _run_log_path(rid).write_text("", encoding="utf-8")

    t = threading.Thread(target=_spawn_run, args=(meta, args), daemon=True)
    t.start()
    return {"ok": True, "run": meta}


# ---------------------------------------------------------------------------
# Static frontend
# ---------------------------------------------------------------------------

@app.get("/")
@app.get("/portfolio")
@app.get("/watchlist")
@app.get("/stocks")
@app.get("/reports")
@app.get("/fund")
@app.get("/themes")
@app.get("/runs")
@app.get("/settings")
@app.get("/settings/models")
@app.get("/settings/watchlist")
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/agents")
def agents_legacy_route():
    return RedirectResponse("/settings", status_code=307)


app.mount("/static", StaticFiles(directory=str(STATIC)), name="static")


if __name__ == "__main__":
    import uvicorn
    port = int(os.environ.get("ARGUS_PORT", "8788"))
    uvicorn.run(app, host=_BIND_HOST, port=port)
