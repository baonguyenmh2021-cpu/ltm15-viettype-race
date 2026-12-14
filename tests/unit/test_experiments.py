"""Unit tests verifying network benchmark experiments produce valid metrics and files."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from experiments.run_all import run_all_experiments


class TestExperiments(unittest.TestCase):
    def test_run_all_experiments_writes_json_and_csv_reports(self) -> None:
        with TemporaryDirectory() as tmpdir:
            summary = run_all_experiments(
                Path(tmpdir),
                tcp_clients=(1,),
                tcp_requests=3,
                udp_losses=(0.0,),
                udp_trials=1,
                sync_intervals_ms=(80,),
                sync_players=(2, 8),
            )
            self.assertEqual(len(summary["tcp_rtt"]), 1)
            self.assertEqual(summary["tcp_rtt"][0]["total_requests"], 3)
            self.assertEqual(summary["udp_loss"][0]["successes"], 1)
            self.assertEqual([row["players"] for row in summary["progress_sync"]], [2, 8])
            self.assertGreater(summary["progress_sync"][0]["progress_updates_sent"], 0)
            self.assertGreaterEqual(summary["progress_sync"][1]["go_skew_ms"], 0.0)
            self.assertIn("os", summary["environment"])
            self.assertIn("cpu_count", summary["environment"])
            self.assertIn("python_version", summary["environment"])
            self.assertTrue((Path(tmpdir) / "latest_summary.json").is_file())
            self.assertTrue((Path(tmpdir) / "tcp_rtt_summary.csv").is_file())


if __name__ == "__main__":
    unittest.main()
