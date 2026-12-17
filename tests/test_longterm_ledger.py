from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path[:0] = [str(Path(__file__).resolve().parents[1] / path) for path in ("src", "engine/src")]

from research_dashboard.longterm_ledger import LongTermAccounts
from research_dashboard.longterm_rules import LongTermPolicy, trend_break
from stock_assistant.models import OHLCV
from stock_assistant.repository import StockRepository
from stock_assistant.research_data import ResearchData


def at(day, hour=9):
    return datetime(2026, 11, day, hour, tzinfo=timezone.utc)


def at_kst(day, hour, minute=0):
    return datetime(2026, 11, day, hour, minute, tzinfo=timezone(timedelta(hours=9)))


def row(number, decision="BUY_RECOMMENDATION", **fields):
    return {"symbol": f"{number:06}", "name": f"Issuer {number}", "rank": number,
            "action_decision": decision, **fields}


class LongTermLedgerTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.addCleanup(patch.stopall)
        patch.dict("os.environ", {"STOCK_DATABASE_PATH": "", "STOCK_UNIFIED_RESEARCH_DATABASE": "",
                                  "LONGTERM_LEDGER_PATH": ""}).start()
        self.stock = StockRepository(self.root / ".runtime/stock-assistant.sqlite3")
        self.source = ResearchData(self.root / ".runtime/unified-research-inputs.sqlite3",
                                   source_database=self.stock.database_path)
        self.ledger = LongTermAccounts(self.root)

    def report(self, day, candidates=(), evaluations=None, *, hour=9, observed=None, **fields):
        identifier = f"UR-{day * 24 + hour:024x}"
        timestamp = observed or at(day, hour)
        self.source.put("unified_report", "ALL", {
            "report_id": identifier, "contract": "UNIFIED_RESEARCH_V1", "as_of": timestamp.isoformat(),
            "expected_price_session": at(day).date().isoformat(), "candidates": list(candidates),
            "evaluations": list(candidates if evaluations is None else evaluations), **fields,
        }, observed_at=timestamp)
        return identifier

    def bar(self, day, number, price="100000", volume=1, source="KRX_OPEN_API", observed=None):
        value = Decimal(price)
        self.stock.save_bars([OHLCV(f"{number:06}", date(2026, 11, day), value, value, value, value,
                                   volume, source, observed or at(day, 8))])

    def calendar(self, day, observed):
        close = at_kst(day, 15, 30)
        self.source.put("market_calendar", "KR", {"source": "TOSS_SECURITIES_OPEN_API", "calendar": {
            "today": {"date": close.date().isoformat(),
                      "integrated": {"regularMarket": {"endTime": close.isoformat()}}},
        }}, observed_at=observed)

    def test_forward_start_rank_limit_floor_fees_and_idempotency(self):
        self.report(9, [row(99)])
        identifier = self.report(10, [row(i) for i in (6, 3, 2, 1, 5, 4)])
        self.bar(10, 1)
        self.ledger.initialize(now=at(10))
        self.assertEqual(self.ledger.overview()["pending_count"], 5)
        self.assertEqual(self.ledger.account()["fills"], [])
        for i in range(1, 7):
            self.bar(11, i, "100001")
        result = self.ledger.refresh(now=at(11))
        self.assertEqual([item["report_id"] for item in result["reports"]], [identifier])
        self.assertEqual([item["symbol"] for item in result["fills"]], [f"{i:06}" for i in range(1, 6)])
        self.assertEqual(result["fills"][0]["quantity"], 19)
        self.assertEqual(result["fills"][0]["fee"], "2850")
        self.assertEqual(result["equity"][0]["date"], "2026-11-11")
        self.assertEqual(result, self.ledger.refresh(now=at(11)))
        self.assertEqual(LongTermPolicy().fee(Decimal("1000")), Decimal(2))

    def test_official_close_only_and_missing_mark(self):
        self.report(10, [row(1), row(2)], expected_price_session="2026-11-11")
        self.ledger.initialize(now=at(10))
        self.bar(11, 1)
        self.bar(12, 1, volume=0)
        self.bar(12, 2, source="UNOFFICIAL")
        self.bar(12, 3)
        self.assertEqual(self.ledger.refresh(now=at(12))["fills"], [])
        self.bar(13, 1)
        self.bar(13, 2, observed=at(17, 8))
        result = self.ledger.refresh(now=at(13))
        self.assertEqual([item["symbol"] for item in result["fills"]], ["000001"])
        self.assertEqual(result["pending"][0]["reason"], "PENDING_UNTRADABLE_CLOSE")
        self.bar(16, 2)
        result = self.ledger.refresh(now=at(16))
        self.assertIsNone(result["equity"][-1]["total_assets"])
        self.assertEqual(result["pending"][0]["reason"], "MISSING_POSITION_CLOSE")
        self.assertEqual(result["missing_close_count"], 1)
        self.bar(16, 1)
        result = self.ledger.refresh(now=at(16))
        self.assertEqual(len(result["fills"]), 2)

    def test_overview_uses_first_recommendation_action(self):
        self.report(10, [row(1, risk_penalty="1"), row(2)])
        self.ledger.initialize(now=at(10))
        self.assertEqual(self.ledger.overview()["latest_recommendation_action"], "RISK_BLOCKED")

    def test_risk_cancels_pending_and_exit_funds_buy_with_slot(self):
        self.report(10, [row(i) for i in range(1, 6)])
        self.ledger.initialize(now=at(10))
        for i in range(1, 5):
            self.bar(11, i, "1980000")
        self.ledger.refresh(now=at(11))
        self.report(11, [row(6)], [row(1, "WATCH", risk_penalty="1"), row(2, "EXCLUDED"),
                                    row(3, "VERIFY_PENDING"), row(4, "WATCH"), row(5, "EXCLUDED")])
        result = self.ledger.refresh(now=at(11))
        self.assertEqual([item["side"] for item in result["pending"]], ["SELL", "SELL", "BUY"])
        self.assertEqual((result["pending_sell_count"], result["risk_exit_count"]), (2, 2))
        statuses = {item["symbol"]: item["review_status"] for item in result["positions"]}
        self.assertEqual(statuses["000003"], "REVIEW_REQUIRED")
        self.assertEqual(statuses["000004"], "HOLD_NO_EXIT_TRIGGER")
        self.assertIn("CANCELLED_BY_RISK_OR_EXCLUSION", [item["reason"] for item in result["orders"]])
        for i in range(1, 7):
            self.bar(12, i, "1980000" if i != 5 else "100000")
        result = self.ledger.refresh(now=at(12))
        self.assertEqual([(item["side"], item["symbol"]) for item in result["fills"]][-3:],
                         [("SELL", "000001"), ("SELL", "000002"), ("BUY", "000006")])

    def test_slot_and_cash_defer(self):
        self.report(10, [row(i) for i in range(1, 6)])
        self.ledger.initialize(now=at(10))
        for i in range(1, 7):
            self.bar(11, i)
        self.ledger.refresh(now=at(11))
        self.report(11, [row(6)])
        for i in range(1, 7):
            self.bar(12, i)
        self.assertEqual(self.ledger.refresh(now=at(12))["pending"][0]["reason"], "POSITION_LIMIT")

        self.report(12, [row(7)], [row(1, "EXCLUDED"), row(6)])
        for i in range(1, 8):
            self.bar(13, i, "1" if i == 1 else "100000000")
        result = self.ledger.refresh(now=at(13))
        self.assertEqual([item["reason"] for item in result["pending"]], ["INSUFFICIENT_CASH", "INSUFFICIENT_CASH"])

    def test_pause_resume_and_missing_evaluation(self):
        self.report(10, [row(1), row(2)])
        self.ledger.initialize(now=at(10))
        self.bar(11, 1)
        self.ledger.refresh(now=at(11))
        self.ledger.control("pause", now=at(11))
        self.report(12, [row(3)], [row(2)])
        self.bar(12, 1)
        self.bar(12, 2)
        result = self.ledger.refresh(now=at(12))
        self.assertEqual(result["status"], "PAUSED")
        self.assertEqual(result["positions"][0]["review_status"], "REVIEW_REQUIRED")
        self.assertEqual(len(result["fills"]), 1)
        self.assertEqual([item["symbol"] for item in result["pending"]], ["000002"])
        self.ledger.control("resume", now=at(12))
        self.bar(13, 1)
        self.bar(13, 2)
        fills = self.ledger.refresh(now=at(13))["fills"]
        self.assertEqual(len(fills), 2)
        self.assertEqual(fills[-1]["trade_date"], "2026-11-13")

    def test_stale_initial_report_does_not_replay_old_bars(self):
        self.report(10, [row(1)])
        self.bar(11, 1)
        self.bar(12, 1)
        self.ledger.initialize(now=at(12))
        self.assertEqual(self.ledger.refresh(now=at(12))["fills"], [])
        self.bar(13, 1)
        self.assertEqual(self.ledger.refresh(now=at(13))["fills"][0]["trade_date"], "2026-11-13")

    def test_missed_batch_retains_chronology_and_uses_exchange_close(self):
        self.report(10, [row(1), row(2)])
        self.ledger.initialize(now=at(10))
        self.bar(11, 1)
        self.bar(12, 2, observed=at(12, 7))
        self.bar(12, 1)
        self.bar(13, 1)
        self.bar(13, 2)
        calendar = {"source": "TOSS_SECURITIES_OPEN_API", "calendar": {
            "today": {"date": "2026-11-12", "integrated": {"regularMarket": {
                "endTime": "2026-11-12T16:30:00+09:00",
            }}},
        }}
        self.source.put("market_calendar", "KR", calendar, observed_at=at(12, 0))
        self.report(12, [], [row(1, "WATCH"), row(2)])
        result = self.ledger.refresh(now=at(13))
        self.assertEqual([(item["symbol"], item["trade_date"]) for item in result["fills"]],
                         [("000001", "2026-11-11"), ("000002", "2026-11-13")])
        self.assertEqual([item["review_status"] for item in result["positions"]],
                         ["HOLD_NO_EXIT_TRIGGER", "HOLD_NO_EXIT_TRIGGER"])

    def test_pending_and_deferred_buys_expire_when_not_reconfirmed(self):
        self.report(10, [row(i) for i in range(1, 5)])
        self.ledger.initialize(now=at(10))
        self.bar(11, 1, "3000000")
        before = self.ledger.refresh(now=at(11))
        self.assertEqual([o["status"] for o in before["orders"]], ["DEFER", "PENDING", "PENDING", "PENDING"])
        report_id = self.report(12, [], [row(1, "WATCH"), row(2, "WATCH"), row(3, "VERIFY_PENDING")], hour=4)
        for number in range(1, 5):
            self.bar(12, number)
        result = self.ledger.refresh(now=at(12))
        self.assertEqual(result["pending"], [])
        self.assertEqual(result["fills"], [])
        for order in result["orders"]:
            self.assertEqual(order["status"], "CANCELLED")
            self.assertEqual(order["reason"], "STALE_SIGNAL_NO_LONGER_BUY")
            self.assertEqual(order["cancellation_report_id"], report_id)

    def test_legacy_deferred_buy_is_rechecked_before_fill(self):
        self.report(10, [row(1)])
        self.ledger.initialize(now=at(10))
        self.bar(11, 1, "3000000")
        self.ledger.refresh(now=at(11))
        with self.ledger._write() as db:
            state = self.ledger._load(db)
            state["orders"][0]["latest_evaluation"] = {"decision": "WATCH", "review_status": "HOLD_NO_EXIT_TRIGGER"}
            self.ledger._save(db, state)
        self.bar(12, 1)
        result = LongTermAccounts(self.root).refresh(now=at(12))
        self.assertEqual(result["orders"][0]["reason"], "STALE_SIGNAL_NO_LONGER_BUY")
        self.assertFalse(result["fills"])

    def test_settlement_guard_checks_latest_decision_before_using_cash(self):
        self.report(10, [row(1)])
        self.ledger.initialize(now=at(10))
        with self.ledger._write() as db:
            state = self.ledger._load(db)
        state["orders"][0]["latest_evaluation"] = {"decision": "VERIFY_PENDING"}
        day = "2026-11-11"
        self.ledger._settle(state, day, at_kst(11, 15, 30), {(day, "000001"): Decimal("100000")})
        self.assertEqual(state["orders"][0]["status"], "CANCELLED")
        self.assertEqual(state["cash"], "10000000")
        self.assertFalse(state["fills"])

    def seed_trend(self, entries, *, history=59):
        self.report(10, [row(i) for i in entries])
        self.ledger.initialize(now=at(10))
        bars = []
        for i, entry in entries.items():
            # Older closes at 120k and recent ones at 80k put 90k between the two averages.
            for offset in range(1, history + 1):
                observed = at(11, 8) - timedelta(days=offset)
                value = Decimal("80000" if offset <= 19 else "120000")
                bars.append(OHLCV(f"{i:06}", observed.date(), value, value, value, value,
                                  1, "KRX_OPEN_API", observed))
            self.bar(11, i, entry)
        self.stock.save_bars(bars)
        result = self.ledger.refresh(now=at(11))
        self.assertEqual(result["pending"], [])
        self.assertEqual(len(result["fills"]), len(entries))
        return result

    def test_rebound_holds_above_ma20_then_exits_at_next_close(self):
        entry = self.seed_trend({1: "90000"})
        self.assertIs(entry["positions"][0]["ma60_armed"], False)
        for day in (12, 13):
            self.bar(day, 1, "91000")
            self.report(day, [row(1)])
            result = self.ledger.refresh(now=at(day))
            self.assertEqual(result["pending"], [])
            self.assertEqual(len(result["orders"]), 1)
            self.assertIs(result["positions"][0]["ma60_armed"], False)
        self.bar(14, 1, "75000")
        result = self.ledger.refresh(now=at(14))
        self.assertEqual([o["reason"] for o in result["pending"]], ["MA20_TREND_BREAK"])
        self.assertEqual((result["trend_exit_count"], result["risk_exit_count"]), (1, 0))
        self.assertEqual(result["positions"][0]["review_status"], "EXIT_MA20_BREAK")
        self.assertEqual(self.ledger.refresh(now=at(14)), result)
        self.bar(15, 1, "74000")
        result = self.ledger.refresh(now=at(15))
        self.assertEqual(result["positions"], [])
        sale = result["fills"][-1]
        self.assertEqual((sale["side"], sale["trade_date"], sale["price"], sale["quantity"]),
                         ("SELL", "2026-11-15", "74000", entry["fills"][0]["quantity"]))

    def test_rebound_switches_to_ma60_after_recovery(self):
        self.seed_trend({1: "90000"})
        self.bar(12, 1, "115000")
        recovered = self.ledger.refresh(now=at(12))
        self.assertIs(recovered["positions"][0]["ma60_armed"], True)
        self.assertEqual(recovered["pending"], [])
        self.bar(13, 1, "95000")  # Still above MA20.
        result = LongTermAccounts(self.root).refresh(now=at(13))
        self.assertEqual([o["reason"] for o in result["pending"]], ["MA60_TREND_BREAK"])
        self.assertEqual(result["positions"][0]["review_status"], "EXIT_MA60_BREAK")

    def test_momentum_entry_arms_ma60_and_skips_entry_day_exit(self):
        entry = self.seed_trend({1: "115000", 2: "70000"})
        self.assertEqual([p["ma60_armed"] for p in entry["positions"]], [True, False])
        self.bar(12, 1, "99000")
        self.bar(12, 2, "90000")
        result = self.ledger.refresh(now=at(12))
        self.assertEqual([(o["symbol"], o["reason"]) for o in result["pending"]],
                         [("000001", "MA60_TREND_BREAK")])
        self.assertEqual(result["positions"][0]["review_status"], "EXIT_MA60_BREAK")
        self.bar(13, 1, "88000")
        result = self.ledger.refresh(now=at(13))
        self.assertEqual(result["fills"][-1]["price"], "88000")
        self.assertEqual(result["fills"][-1]["side"], "SELL")

    def test_legacy_positions_use_previous_session_before_todays_break(self):
        self.seed_trend({1: "90000", 2: "115000"})
        with self.ledger._write() as db:
            state = self.ledger._load(db)
            for position in state["positions"].values():
                del position["ma60_armed"]
            self.ledger._save(db, state)
        self.assertEqual([p["ma60_armed"] for p in self.ledger.account()["positions"]], [None, None])
        for i in (1, 2):
            self.bar(12, i, "95000")
        result = self.ledger.refresh(now=at(12))
        self.assertEqual([p["ma60_armed"] for p in result["positions"]], [False, True])
        self.assertEqual([(o["symbol"], o["reason"]) for o in result["pending"]],
                         [("000002", "MA60_TREND_BREAK")])
        self.bar(13, 1, "70000")
        self.bar(13, 2, "90000")
        result = self.ledger.refresh(now=at(13))
        self.assertEqual([(o["symbol"], o["reason"]) for o in result["pending"]],
                         [("000001", "MA20_TREND_BREAK")])

    def test_short_history_does_not_arm_and_invalid_window_does_not_trigger(self):
        result = self.seed_trend({1: "120000"}, history=58)
        self.assertIs(result["positions"][0]["ma60_armed"], False)
        for window in (20, 60):
            prices = [Decimal("100.01")] * window
            self.assertFalse(trend_break(prices, window))
            prices[-1] -= Decimal("0.000000000000001")
            self.assertTrue(trend_break(prices, window))
            self.assertFalse(trend_break(prices[1:], window))
            prices[0] = None
            self.assertFalse(trend_break(prices, window))

    def test_invalid_volume_does_not_demote_armed_position_or_trigger_exit(self):
        self.seed_trend({1: "115000"})
        self.bar(12, 1, "70000", volume=0)
        self.bar(13, 1, "70000")
        result = self.ledger.refresh(now=at(13))
        self.assertIs(result["positions"][0]["ma60_armed"], True)
        self.assertEqual(result["pending"], [])

    def test_rebound_exit_priority_between_rotation_and_risk(self):
        self.seed_trend({1: "90000"})
        with self.ledger._write() as db:
            state = self.ledger._load(db)
        position = state["positions"]["000001"]
        for reason, expected in (
            ("REBALANCE_WATCH_ROTATION", "REBALANCE_WATCH_ROTATION"),
            ("MA20_TREND_BREAK", "MA20_TREND_BREAK"),
            ("MA60_TREND_BREAK", "MA20_TREND_BREAK"),
            ("RISK_SIGNAL", "RISK_SIGNAL"),
            ("MA20_TREND_BREAK", "RISK_SIGNAL"),
        ):
            self.ledger._request_exit(state, position, position["entry_report_id"], "2026-11-12", at(12), reason)
            self.assertEqual([o["signal_reason"] for o in state["orders"] if o["side"] == "SELL"], [expected])

    def seed_rotation(self, count=5):
        self.report(1, [row(i) for i in range(1, count + 1)])
        self.ledger.initialize(now=at(1))
        for day in range(2, 24):
            for i in range(1, count + 1):
                self.bar(day, i, "101000" if day > 2 and i not in (2, 3) else "100000")
        self.bar(23, 6)
        self.bar(23, 7)
        return [row(i, "WATCH") for i in range(1, count + 1)]

    def test_rotation_after_twenty_elapsed_sessions_sells_weakest_first(self):
        watch = self.seed_rotation()
        self.report(21, [row(7)], watch)
        result = self.ledger.refresh(now=at(21))
        self.assertEqual([o["side"] for o in result["pending"]], ["BUY"])
        self.report(22, [], watch, hour=8)
        self.assertEqual(self.ledger.refresh(now=at(22, 8))["pending"], [])
        self.report(22, [row(6)], watch)
        result = self.ledger.refresh(now=at(22))
        self.assertEqual([(o["symbol"], o["reason"]) for o in result["pending"]],
                         [("000002", "REBALANCE_WATCH_ROTATION"), ("000006", "BUY_RECOMMENDATION")])
        self.assertEqual(result["positions"][1]["review_status"], "EXIT_REBALANCE_ROTATION")
        self.assertEqual(result["positions"][1]["held_sessions"], 20)
        for view in (result, self.ledger.overview()):
            self.assertEqual([view[k] for k in ("pending_sell_count", "risk_exit_count", "trend_exit_count",
                                               "rotation_exit_count", "cancelled_buy_count")], [1, 0, 0, 1, 1])
            self.assertEqual(view["latest_recommendation_action"], "BUY_QUEUED")
        sell_id = result["pending"][0]["id"]
        self.assertEqual(self.ledger.refresh(now=at(22)), result)
        result = self.ledger.refresh(now=at(23))
        sale = result["trades"][-2]
        self.assertEqual((sale["order_id"], sale["signal_reason"], sale["signal_date"]),
                         (sell_id, "REBALANCE_WATCH_ROTATION", "2026-11-22"))
        self.assertEqual([(f["side"], f["symbol"]) for f in result["fills"][-2:]],
                         [("SELL", "000002"), ("BUY", "000006")])
        self.assertEqual(result["position_count"], 5)

    def test_rotation_counts_free_slots_and_risk_sales(self):
        watch = self.seed_rotation(count=4)
        watch[0] = row(1, "EXCLUDED")
        self.report(22, [row(6), row(7)], watch)
        result = self.ledger.refresh(now=at(22))
        self.assertEqual([o["reason"] for o in result["pending"] if o["side"] == "SELL"], ["EXCLUDED"])

    def test_pending_exit_keeps_priority_and_original_execution_date(self):
        watch = self.seed_rotation()
        self.report(22, [row(6)], watch)
        self.ledger.refresh(now=at(22))
        self.report(22, [row(6)], watch, hour=10)
        result = self.ledger.refresh(now=at(22, 10))
        self.assertEqual(result["positions"][1]["review_status"], "EXIT_REBALANCE_ROTATION")
        self.report(23, [row(6)], [row(2, "EXCLUDED")], hour=4)
        result = self.ledger.refresh(now=at(23))
        sales = [o for o in result["orders"] if o["side"] == "SELL"]
        self.assertEqual([(o["symbol"], o["reason"], o["status"]) for o in sales],
                         [("000002", "EXCLUDED", "FILLED")])
        self.assertEqual(result["fills"][-2]["trade_date"], "2026-11-23")

    def test_paused_account_does_not_rotate(self):
        watch = self.seed_rotation()
        self.ledger.control("pause", now=at(22, 8))
        self.report(22, [row(6)], watch)
        result = self.ledger.refresh(now=at(22))
        self.assertEqual(result["position_count"], 5)
        self.assertFalse(result["pending"])

    def test_morning_batch_settles_previous_close_before_applying_morning_report(self):
        initial_report = self.report(10, [row(1), row(2)])
        self.ledger.initialize(now=at(10))
        self.bar(11, 1, observed=at_kst(12, 8, 25))
        self.bar(11, 2, observed=at_kst(12, 8, 45))
        self.calendar(12, observed=at_kst(12, 8, 10))
        morning_report = self.report(12, [row(3)], [row(1, "EXCLUDED"), row(2, "WATCH")],
                                     observed=at_kst(12, 8, 47), expected_price_session="2026-11-11")

        result = self.ledger.refresh(now=at_kst(12, 8, 55))

        self.assertEqual([(fill["symbol"], fill["trade_date"], fill["report_id"]) for fill in result["fills"]],
                         [("000001", "2026-11-11", initial_report), ("000002", "2026-11-11", initial_report)])
        self.assertEqual([(point["date"], point["total_assets"]) for point in result["equity"]],
                         [("2026-11-11", "9994300")])
        self.assertEqual(result["latest_report"]["report_id"], morning_report)
        self.assertEqual([(order["side"], order["symbol"], order["report_id"]) for order in result["pending"]],
                         [("SELL", "000001", morning_report), ("BUY", "000003", morning_report)])
        self.assertEqual(result["missing_close_count"], 0)
        self.assertEqual([(position["mark_date"], position["close_missing"]) for position in result["positions"]],
                         [("2026-11-11", False), ("2026-11-11", False)])
        self.assertEqual(result, self.ledger.refresh(now=at_kst(12, 8, 55)))
        later_run = self.ledger.refresh(now=at_kst(12, 9, 5))
        self.assertEqual(later_run["updated_at"], "2026-11-12T00:05:00+00:00")
        self.assertEqual(later_run, {**result, "updated_at": later_run["updated_at"]})
        self.assertEqual(later_run, self.ledger.account())

    def test_morning_batch_recovers_missing_close_and_mark_after_collection(self):
        self.report(10, [row(1), row(2)])
        self.ledger.initialize(now=at(10))
        self.bar(11, 1)
        self.ledger.refresh(now=at(11))
        self.calendar(12, observed=at_kst(12, 8, 10))

        missing = self.ledger.refresh(now=at_kst(12, 20))
        self.assertEqual([(order["symbol"], order["status"], order["reason"]) for order in missing["pending"]],
                         [("000002", "PENDING", "PENDING_UNTRADABLE_CLOSE")])
        self.assertTrue(missing["positions"][0]["close_missing"])
        self.assertEqual(missing["missing_close_count"], 1)
        self.assertIsNone(missing["metrics"]["total_assets"])

        self.bar(12, 1, observed=at_kst(13, 8, 25))
        self.bar(12, 2, observed=at_kst(13, 8, 45))
        self.calendar(13, observed=at_kst(13, 8, 10))
        result = self.ledger.refresh(now=at_kst(13, 8, 55))

        self.assertEqual([(fill["symbol"], fill["trade_date"]) for fill in result["fills"]],
                         [("000001", "2026-11-11"), ("000002", "2026-11-12")])
        self.assertEqual(result["pending"], [])
        self.assertEqual(result["missing_close_count"], 0)
        self.assertEqual([(position["mark_date"], position["close_missing"]) for position in result["positions"]],
                         [("2026-11-12", False), ("2026-11-12", False)])
        self.assertEqual([(point["date"], point["total_assets"]) for point in result["equity"]],
                         [("2026-11-11", "9997150"), ("2026-11-12", "9994300")])

    def test_risk_evidence_cancels_before_close_while_paused_exits_still_settle(self):
        self.report(10, [row(1), row(2)])
        self.ledger.initialize(now=at(10))
        self.bar(11, 1)
        self.ledger.refresh(now=at(11))
        self.ledger.control("pause", now=at(11))
        self.report(12, [], [row(1, "WATCH", warnings=["⚠️ 확인 필요: 사업 훼손(계약해지/거래정지/회생) 관련 기사/공시 1건"]),
                             row(2, "VERIFY_PENDING", risk_signals=[{"category": "MANAGEMENT"}])], hour=5)
        self.bar(12, 1)
        self.bar(12, 2)
        self.bar(13, 1)
        self.bar(13, 2)
        result = self.ledger.refresh(now=at(13))
        self.assertEqual([(fill["side"], fill["symbol"]) for fill in result["fills"]],
                         [("BUY", "000001"), ("SELL", "000001")])
        self.assertEqual(result["fills"][-1]["trade_date"], "2026-11-13")
        self.assertEqual(result["orders"][1]["status"], "CANCELLED")

    def test_concurrent_batches_commit_a_single_fill(self):
        self.report(10, [row(1)])
        self.ledger.initialize(now=at(10))
        self.bar(11, 1)
        stock_before = self.stock.database_path.read_bytes()
        inputs_before = self.source.path.read_bytes()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: self.ledger.refresh(now=at(11)), range(2)))
        self.assertEqual(len(results[0]["fills"]), 1)
        self.assertEqual(results[0], results[1])
        self.assertEqual(self.stock.database_path.read_bytes(), stock_before)
        self.assertEqual(self.source.path.read_bytes(), inputs_before)

    def test_missing_ledger_read_and_output_path_collision_are_safe(self):
        self.assertEqual(self.ledger.overview()["status"], "NO_ACCOUNT")
        self.assertFalse(self.ledger.path.exists())
        original = self.stock.database_path.read_bytes()
        with patch.dict("os.environ", {"LONGTERM_LEDGER_PATH": str(self.stock.database_path)}):
            with self.assertRaises(ValueError):
                LongTermAccounts(self.root).initialize(now=at(10))
        self.assertEqual(original, self.stock.database_path.read_bytes())


class LongTermPaperTimerTests(unittest.TestCase):
    def test_timer_runs_after_weekday_and_saturday_krx_collection(self):
        timer = Path(__file__).resolve().parents[1] / "engine/deploy/dashboard/longterm-paper.timer"
        timer_section = timer.read_text(encoding="utf-8").split("[Timer]", 1)[1].split("[", 1)[0]
        self.assertEqual(timer_section.strip().splitlines(), [
            "OnCalendar=Mon..Fri *-*-* 08:55:00 Asia/Seoul",
            "OnCalendar=Sat *-*-* 12:15:00 Asia/Seoul",
            "Persistent=true",
            "Unit=longterm-paper.service",
        ])


if __name__ == "__main__":
    unittest.main()
