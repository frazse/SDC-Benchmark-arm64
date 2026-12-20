import asyncio
import csv
import importlib
import json
import logging
import os
import pathlib
import stat
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.modules["decky"] = types.SimpleNamespace(DECKY_USER_HOME="", logger=logging.getLogger("test"))
import main
from gamescope_metrics import GamescopeMetricsReader
from telemetry import Telemetry

class FakeReader:
    display_name = "fake-main"
    def __init__(self, **kwargs):
        self.closed = False
    @staticmethod
    def get_focused_app_id():
        return 1030300
    def start(self, app_id):
        pass
    def poll(self, timeout):
        time.sleep(.005)
        return [(time.monotonic(), 50, 20)]
    def stop(self):
        pass
    def close(self):
        self.closed = True

class BenchmarkTests(unittest.TestCase):
    def test_manual_stop_saves_report(self):
        with tempfile.TemporaryDirectory() as home:
            main.decky.DECKY_USER_HOME = home
            plugin = main.Plugin()
            plugin._generate_chart = lambda points, path: pathlib.Path(path).write_bytes(b"test") > 0
            with patch.object(main, "GamescopeMetricsReader", FakeReader):
                result = asyncio.run(plugin.start_benchmark(0, "en"))
                self.assertEqual(result["status"], "success")
                plugin.countdown = 0
                deadline = time.monotonic() + 3
                while plugin.sample_count < 3 and time.monotonic() < deadline:
                    time.sleep(.01)
                self.assertGreater(plugin.sample_count, 0)
                asyncio.run(plugin.stop_benchmark())
                plugin.benchmark_thread.join(3)
                self.assertEqual(plugin.status, "Finished")
                self.assertFalse(plugin.is_running)
                self.assertTrue(pathlib.Path(plugin.last_png_path).exists())
                summary = json.loads(pathlib.Path(plugin.last_summary_path).read_text())
                self.assertAlmostEqual(summary["average_fps"], 50)
                self.assertAlmostEqual(summary["1_percent_low_fps"], 50)
                with open(plugin.last_telemetry_path) as f:
                    self.assertGreaterEqual(len(list(csv.reader(f))), 2)

    def test_cancel_countdown(self):
        with tempfile.TemporaryDirectory() as home:
            main.decky.DECKY_USER_HOME = home
            plugin = main.Plugin()
            asyncio.run(plugin.start_benchmark(0))
            asyncio.run(plugin.stop_benchmark())
            plugin.benchmark_thread.join(2)
            self.assertEqual(plugin.status, "Stopped")
            self.assertFalse(plugin.last_csv_path)
            self.assertFalse(plugin.is_running)

    def test_explicit_wayland_socket(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "gamescope-test")
            reader = GamescopeMetricsReader.__new__(GamescopeMetricsReader)
            reader.user_home = None
            with patch.dict(os.environ, {"SDC_GAMESCOPE_DISPLAY":path}), \
                 patch("gamescope_metrics.os.stat", return_value=types.SimpleNamespace(st_mode=stat.S_IFSOCK)):
                self.assertEqual(reader._display_candidates(), [os.fsencode(path)])

    def test_telemetry(self):
        telemetry = Telemetry()
        row = telemetry.sample(0)
        self.assertEqual(row["Timestamp_s"], 0)
        self.assertTrue(set(row).issubset(telemetry.fields))

if __name__ == "__main__":
    unittest.main()
