import unittest
from dataclasses import replace
from decimal import Decimal

from stock_assistant.chart_analysis import compute_full_chart_analysis, trading_value, summarize_for_committee
from tests.helpers import make_bars


def analysis(prices):
    bars = make_bars(count=len(prices))
    return compute_full_chart_analysis([
        replace(bar, open=Decimal(price), close=Decimal(price), high=Decimal(price+1), low=Decimal(price-1))
        for bar, price in zip(bars, prices)
    ])


class ChartReadingsTests(unittest.TestCase):
    def test_patterns(self):
        examples = {
            "ASCENDING_CHANNEL": list(range(100, 161)),
            "FALLING_WEDGE": [150]*30 + [150, 120]*5 + [140, 118]*5 + [130, 116]*5 + [120],
            "PULLBACK": [90]*41 + [105]*10 + [118]*3 + [106]*6 + [108],
            "BULL_FLAG": [100]*53 + [120, 119, 118, 117, 116, 115, 114, 121],
            "ROUNDING_BOTTOM": [120]*11 + [p for p in (120, 110, 103, 100, 103, 110, 120) for _ in range(7)] + [123],
        }
        wave = [100, 102, 104, 106, 108, 110, 108, 106, 104, 102]
        examples["TRIPLE_BOTTOM"] = [105]*28 + wave*3 + [100, 104, 111, 112]
        shoulders = [210-p for p in wave*3]
        shoulders[10] = 125
        examples["HEAD_AND_SHOULDERS"] = [105]*33 + shoulders[:26] + [98, 97]
        for code, prices in examples.items():
            with self.subTest(code=code):
                summary = summarize_for_committee(analysis(prices))
                self.assertIn(code, [p["code"] for p in summary["detected_patterns"]])
        self.assertFalse(analysis([100]*61)["patterns"]["detected"])

    def test_three_candles(self):
        for sign, code in [(1, "THREE_WHITE_SOLDIERS"), (-1, "THREE_BLACK_CROWS")]:
            bars = make_bars()
            for i in range(3):
                o = Decimal(100 + i*3*sign)
                c = o + 4*sign
                bars[i-3] = replace(bars[i-3], open=o, close=c, low=min(o,c), high=max(o,c))
            self.assertEqual(compute_full_chart_analysis(bars)["candle"]["pattern"], code)

    def test_prior_sessions_only(self):
        bars = make_bars(count=61, step=0)
        result = compute_full_chart_analysis(bars[::-1])
        periods = summarize_for_committee(result)["trading_value"]["periods"]
        self.assertEqual([(p["days"], p["ratio"]) for p in periods], [(5, 3), (20, 3), (60, 3)])
        self.assertIsNone(trading_value(bars[:5])["periods"][0]["average"])
        self.assertIsNone(trading_value([replace(b, volume=0) for b in bars])["periods"][0]["ratio"])
