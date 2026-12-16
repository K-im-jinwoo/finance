"""Run the host shell with fake Docker/renderer; never call external services."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "deploy/jobs/run_stock_cycle.sh"
GIT_SH = Path("C:/Program Files/Git/bin/bash.exe")
SHELL = str(GIT_SH) if os.name == "nt" and GIT_SH.exists() else (shutil.which("sh") if os.name != "nt" else None)
REPORT_ID = "UR-" + "a" * 24
USER_REPORT = "📊 장기투자 후보 1종목\n1. 후보 픽스처 (005930)\n이 보고서는 실제 주문을 실행하지 않습니다."
DELIVERY = json.dumps({"report_id": REPORT_ID, "text": USER_REPORT}, ensure_ascii=False)


@unittest.skipUnless(SHELL, "POSIX shell is unavailable")
class CandidateChartCycleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.calls = self.root / "chart-calls.txt"
        self.cycle_calls = self.root / "cycle-calls.txt"
        self.envfile = self.root / "candidate.env"
        self.envfile.write_text("# offline fixture\n", encoding="utf-8")
        docker = self.bin / "docker"
        docker.write_text("""#!/bin/sh
printf '%s\\n' "$*" >> "$CYCLE_TEST_CALLS"
case "$* " in
  *refresh-daily*) exit "${FAKE_DAILY_EXIT:-0}" ;;
  *refresh-unified*" --format delivery-json "*) printf '%s\\n' "$FAKE_REPORT" ;;
  *evaluate-all-performance*) printf 'performance fixture\\n' ;;
  *) exit 33 ;;
esac
""", encoding="utf-8", newline="\n")
        renderer = self.bin / "chart-python"
        renderer.write_text("""#!/bin/sh
printf '%s\\n' "$*" > "$CHART_TEST_CALLS"
if [ "${FAKE_CHART_EXIT:-0}" != 0 ]; then exit "$FAKE_CHART_EXIT"; fi
printf 'MEDIA:/fixture/candidate.png\\n'
""", encoding="utf-8", newline="\n")
        docker.chmod(0o755)
        renderer.chmod(0o755)
        self.env = {**os.environ, "PATH": str(self.bin) + os.pathsep + os.environ.get("PATH", ""),
                    "STOCK_CANDIDATE_ENV_FILE": self.envfile.as_posix(), "STOCK_UNIFIED_ENABLED": "true",
                    "STOCK_NEWS_ENABLED": "false", "STOCK_CHART_PYTHON": renderer.as_posix(),
                    "CHART_TEST_CALLS": self.calls.as_posix(), "FAKE_REPORT": DELIVERY,
                    "CYCLE_TEST_CALLS": self.cycle_calls.as_posix(),
                    "STOCK_COMMITTEE_BRIEF": "false",
                    "STOCK_CANDIDATE_CHARTS": "false"}

    def run_cycle(self, *args, **env):
        return subprocess.run([SHELL, SCRIPT.as_posix(), *(args or ("morning",))], env={**self.env, **env},
                              capture_output=True, text=True, encoding="utf-8", timeout=15)

    def assert_user_report(self, result):
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, f"[장기]\n{USER_REPORT}\n")
        self.assertNotIn("UR-", result.stdout)
        self.assertNotIn("MEDIA:", result.stdout)

    def test_opt_in_off_preserves_the_existing_report_and_does_not_call_renderer(self):
        result = self.run_cycle("evening")
        self.assert_user_report(result)
        self.assertFalse(self.calls.exists())

    def test_morning_skips_enabled_renderer(self):
        result = self.run_cycle("morning", STOCK_CANDIDATE_CHARTS="true")
        self.assert_user_report(result)
        self.assertFalse(self.calls.exists())

    def test_enabled_passes_the_exact_generated_report_id_to_the_host_renderer(self):
        result = self.run_cycle("evening", STOCK_CANDIDATE_CHARTS="true")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, f"[장기]\n{USER_REPORT}\nMEDIA:/fixture/candidate.png\n")
        self.assertNotIn("UR-", result.stdout)
        args = self.calls.read_text(encoding="utf-8").split()
        self.assertEqual(args.count("--report-id"), 1)
        self.assertEqual(args[args.index("--report-id") + 1], REPORT_ID)

    def test_chart_failure_does_not_discard_the_report_or_claim_an_attachment(self):
        result = self.run_cycle("evening", STOCK_CANDIDATE_CHARTS="true", FAKE_CHART_EXIT="7")
        self.assert_user_report(result)
        self.assertTrue(self.calls.exists())
        self.assertIn("기술적 차트 첨부 실패", result.stderr)

    def test_invalid_delivery_fails_before_display_or_rendering(self):
        invalid = ("not json", json.dumps({"report_id": "UR-123", "text": USER_REPORT}),
                   json.dumps({"report_id": REPORT_ID, "text": "  "}),
                   json.dumps({"report_id": REPORT_ID, "text": USER_REPORT + "\n" + REPORT_ID}),
                   json.dumps({"report_id": REPORT_ID, "text": USER_REPORT + "\nMEDIA:/fixture"}))
        for args in (("morning",), ("morning-window", str(int(time.time()) + 120)), ("weekly",), ("evening",)):
            for raw in invalid:
                with self.subTest(mode=args[0], raw=raw):
                    result = self.run_cycle(*args, STOCK_CANDIDATE_CHARTS="true", FAKE_REPORT=raw)
                    self.assertEqual(result.returncode, 1, result.stderr)
                    self.assertIn("Invalid unified delivery", result.stderr)
                    self.assertIn("stage=VALIDATE_DELIVERY exit=1", result.stderr)
                    self.assertEqual(result.stdout, "")
                    self.assertFalse(self.calls.exists())
        self.assertNotIn("evaluate-all-performance", self.cycle_calls.read_text(encoding="utf-8"))

    def test_failed_price_refresh_cannot_attach_a_chart_from_an_older_report(self):
        result = self.run_cycle("evening", STOCK_CANDIDATE_CHARTS="true", FAKE_DAILY_EXIT="9")
        self.assertEqual(result.returncode, 9)
        self.assertNotIn("MEDIA:", result.stdout)
        self.assertIn("stage=DAILY_REFRESH", result.stderr)
        self.assertFalse(self.calls.exists())

    def test_morning_window_bounds_refresh_and_requires_all_daily_data(self):
        deadline = str(int(time.time()) + 120)
        result = self.run_cycle("morning-window", deadline, STOCK_CANDIDATE_CHARTS="true")
        self.assert_user_report(result)
        self.assertFalse(self.calls.exists())
        refresh, report = self.cycle_calls.read_text(encoding="utf-8").splitlines()
        self.assertIn("timeout -k 1s ", refresh)
        self.assertIn("refresh-daily", refresh)
        self.assertIn("--include-completed-today", refresh)
        self.assertNotIn("--allow-unpublished-latest", refresh)
        self.assertIn("refresh-unified", report)
        self.assertIn("--format delivery-json", report)

    def test_weekly_keeps_performance_evaluation_out_of_user_report(self):
        result = self.run_cycle("weekly", STOCK_CANDIDATE_CHARTS="true")
        self.assert_user_report(result)
        self.assertFalse(self.calls.exists())
        _, report, performance = self.cycle_calls.read_text(encoding="utf-8").splitlines()
        self.assertIn("--format delivery-json", report)
        self.assertIn("evaluate-all-performance", performance)

    def test_closed_morning_window_does_not_refresh_or_report(self):
        result = self.run_cycle("morning-window", "1")
        self.assertEqual(result.returncode, 124)
        self.assertEqual(result.stdout, "")
        self.assertFalse(self.cycle_calls.exists())


if __name__ == "__main__":
    unittest.main()
