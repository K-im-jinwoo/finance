"""Batch market briefing. Historical runs and previews use saved inputs only."""
import argparse
from datetime import datetime
import json
import logging
import os
from pathlib import Path
from time import time
from urllib.request import build_opener

from bootstrap import ROOT
from shared_toss_auth import SharedTokenCache
from toss_intraday_probe import NoRedirect, ProbeStopped
from research_dashboard.daytrade_bridge import daytrade_state_path
from research_dashboard.phase_b_db import DB_ERRORS, research_database_path, stock_database_path
from stock_assistant.market_briefing import build_market_briefing, normalize_phase, publish_market_briefing
from stock_assistant.providers.http import AuthenticationError, get_json
from stock_assistant.providers.toss import TOSS_BASE_URL
from stock_assistant.validation import validate_analysis_time


def _unavailable(reason):
    logging.getLogger("stock_assistant.briefing_feeds").info(
        "toss_cache reason=%s", reason, extra={"stage": "token_cache", "reason": reason})
    return None


def _toss_reader():
    """Reuse the atomic, client-bound cache without locking, renewing or invalidating it."""
    directory = os.getenv("DAYTRADE_TOKEN_CACHE") or os.getenv("STOCK_TOSS_AUTH_CACHE_DIR")
    client_file = os.getenv("DAYTRADE_CLIENT_ID_FILE")
    if not directory or not client_file:
        return _unavailable("missing_token")
    try:
        client = Path(client_file)
        if not client.is_file() or client.stat().st_size > 4096:
            return _unavailable("invalid_cache")
        client_id = client.read_text(encoding="utf-8").strip()
        cache = SharedTokenCache(directory, client_id)
        if (not client_id or cache.directory.resolve() != cache.directory or cache.path.is_symlink()
                or not cache.path.is_file() or (os.name != "nt" and cache.directory.stat().st_mode & 0o077)):
            return _unavailable("invalid_cache")
        value = cache.read()
        if value and value["valid_until"] < time() + 90:
            return _unavailable("expired_token")
        if not value or not value["token"].isprintable():
            return _unavailable("invalid_cache")
    except (OSError, ValueError, RuntimeError, OverflowError):
        return _unavailable("unreadable_cache")
    opener = build_opener(NoRedirect())

    def fetch(url, *, query, timeout_seconds):
        if url not in (TOSS_BASE_URL + "/api/v1/prices", TOSS_BASE_URL + "/api/v1/candles"):
            raise ValueError("unsupported market data endpoint")
        try:
            return get_json(url, query=query, timeout_seconds=timeout_seconds, opener=opener.open,
                            headers={"Authorization": "Bearer " + value["token"]})
        except ProbeStopped:
            raise AuthenticationError("market data redirect refused") from None
    return fetch


def main():
    logging.basicConfig(level=logging.INFO, format="%(name)s %(message)s")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--phase", required=True, help="pre-market, intraday or close")
    parser.add_argument("--as-of", help="ISO 8601 timestamp with UTC offset")
    parser.add_argument("--ai-mode", choices=("auto", "hermes", "off"), default="auto")
    parser.add_argument("--news-mode", choices=("auto", "off"), default="off",
                        help="opt in to one budgeted Naver batch for current publications")
    parser.add_argument("--live-feeds", choices=("auto", "off"), default="off",
                        help="collect optional market feeds for current publications only")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    try:
        phase = normalize_phase(args.phase)
        cutoff = validate_analysis_time(datetime.fromisoformat(args.as_of)) if args.as_of is not None else None
    except (ValueError, ArithmeticError):
        parser.exit(1, "Use --phase pre-market|intraday|close and a non-future --as-of with timezone.\n")
    try:
        stock = stock_database_path(args.root)
        research = research_database_path(args.root)
        for path, name in ((stock, "stock"), (research, "research")):
            if not path.is_file():
                parser.exit(1, f"Missing {name} database. Check --root and the configured database paths.\n")
        run = build_market_briefing if args.dry_run else publish_market_briefing
        mode = args.live_feeds if not args.dry_run and cutoff is None else "off"
        result = run(phase, stock_db=stock, research_db=research, as_of=cutoff, ai_mode=args.ai_mode,
                     live_feeds=mode, toss_fetch=_toss_reader() if mode == "auto" else None,
                     fetch_live_news=args.news_mode == "auto" and not args.dry_run and cutoff is None,
                     daytrade_root=daytrade_state_path(args.root))
        print(json.dumps(result, ensure_ascii=True))
    except DB_ERRORS + (ArithmeticError,) as exc:
        parser.exit(1, f"Market briefing unavailable ({type(exc).__name__}). Check database format and permissions.\n")


if __name__ == "__main__":
    main()
