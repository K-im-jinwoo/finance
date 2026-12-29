"""Build a market briefing from existing local databases."""
import argparse
from datetime import datetime
import json
from pathlib import Path

from bootstrap import ROOT
from research_dashboard.daytrade_bridge import daytrade_state_path
from research_dashboard.phase_b_db import DB_ERRORS, research_database_path, stock_database_path
from stock_assistant.market_briefing import build_market_briefing, normalize_phase, publish_market_briefing
from stock_assistant.validation import validate_analysis_time


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--phase", required=True, help="pre-market, intraday or close")
    parser.add_argument("--as-of", help="ISO 8601 timestamp with UTC offset")
    parser.add_argument("--ai-mode", choices=("auto", "hermes", "off"), default="auto")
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
        result = run(phase, stock_db=stock, research_db=research, as_of=cutoff, ai_mode=args.ai_mode,
                     daytrade_root=daytrade_state_path(args.root))
        print(json.dumps(result, ensure_ascii=True))
    except DB_ERRORS + (ArithmeticError,) as exc:
        parser.exit(1, f"Market briefing unavailable ({type(exc).__name__}). Check database format and permissions.\n")


if __name__ == "__main__":
    main()
