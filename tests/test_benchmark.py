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
from gamescope_metrics import GamescopeMetricsReader, decode_focus_display
from drm_busy import parse_engine, busy_delta, GameDRMBusy
from telemetry import Telemetry, battery_readings, battery_capacity, battery_summary, gpu_summary
from session_metadata import armada_settings, driver_metadata, live_profile

class FakeReader:
    display_name = "fake-main"
    def __init__(self, **kwargs):
        self.closed = False
    @staticmethod
    def get_focused_app_id():
        return 1030300
    @staticmethod
    def get_game_resolution(app_id):
        return {"width":1920, "height":1080, "x11_display":":1", "source":"focused Steam game window"}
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
            with patch.object(main, "GamescopeMetricsReader", FakeReader), \
                 patch.object(main, "collect_session_metadata", return_value={"armada_detected": True, "performance_profile":{"name":"Eco","live":True}}), \
                 patch.object(main, "live_profile", return_value={"name":"Eco","live":True}):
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
                self.assertEqual(summary["game_window_resolution"]["width"], 1920)
                self.assertEqual(summary["session_metadata"]["performance_profile"]["name"], "Eco")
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

    def test_thor_battery_power(self):
        values = {"voltage_now": "4190189", "current_now": "-1124661",
                  "power_now": "41705394", "capacity": "93", "status": "Discharging", "temp": "330"}
        with patch("telemetry.read", side_effect=lambda path: values.get(os.path.basename(path), "")):
            row = battery_readings("/mock/battery")
        self.assertAlmostEqual(row["Battery_power_W"], 4.713, places=3)
        self.assertAlmostEqual(row["Battery_reported_power_W"], 41.705, places=3)
        self.assertEqual(row["Battery_power_source"], "voltage_now*current_now")
        self.assertEqual(row["Battery_temperature_C"], 33)

    def test_battery_power_fallback(self):
        with patch("telemetry.read", side_effect=lambda path: "7500000" if path.endswith("/power_now") else ""):
            row = battery_readings("/mock/battery")
        self.assertEqual(row["Battery_power_W"], 7.5)
        self.assertEqual(row["Battery_power_source"], "power_now (unverified)")

    def test_battery_summary(self):
        with tempfile.TemporaryDirectory() as directory:
            p = pathlib.Path(directory) / "telemetry.csv"
            rows = [
                {"Battery_status": "Discharging", "Battery_power_W": 4,
                 "Battery_voltage_V": 4, "Battery_power_source": "voltage_now*current_now"},
                {"Battery_status": "Discharging", "Battery_power_W": 6,
                 "Battery_voltage_V": 4, "Battery_power_source": "voltage_now*current_now"},
            ]
            def calculate():
                with p.open("w", newline="") as f:
                    writer = csv.DictWriter(f, fieldnames=rows[0].keys())
                    writer.writeheader()
                    writer.writerows(rows)
                return battery_summary(p, {"value": 6, "source": "charge_full"})
            result = calculate()
            self.assertEqual(result["average_power_W"], 5)
            self.assertEqual(result["estimated_runtime_hours"], 4.8)
            self.assertEqual(result["estimated_full_energy_Wh"], 24)
            rows[1]["Battery_status"] = "Charging"
            self.assertIsNone(calculate()["estimated_runtime_hours"])
            rows[0]["Battery_power_source"] = "power_now (unverified)"
            self.assertIsNone(calculate()["average_power_W"])

    def test_battery_capacity(self):
        with patch("telemetry.read", side_effect=lambda path:
                   {"charge_full": "6784000", "charge_full_design": "5938000"}.get(os.path.basename(path), "")):
            self.assertEqual(battery_capacity("/mock"), {"value": 6.784, "source": "charge_full"})

    def test_msm_devfreq_and_usage(self):
        gpu = "/sys/class/devfreq/3d00000.gpu"
        perf = "/sys/kernel/debug/dri/1/perf_now"
        def paths(pattern):
            if pattern == "/sys/class/devfreq/*":
                return ["/sys/class/devfreq/1d84000.ufshc", gpu]
            if "perf_now" in pattern:
                return [perf]
            return []
        values = {gpu + "/name": "3d00000.gpu", gpu + "/cur_freq": "295000000",
                  perf: "53.2", os.path.dirname(perf) + "/name": "msm"}
        with patch("telemetry.glob.glob", side_effect=paths), \
             patch("telemetry.os.path.exists", side_effect=lambda path: path == gpu + "/cur_freq"), \
             patch("telemetry.read", side_effect=lambda path: values.get(path, "")):
            telemetry = Telemetry()
            row = telemetry.sample(0)
        self.assertEqual(row["GPU_frequency_MHz"], 295)
        self.assertEqual(row["GPU_frequency_sensor"], gpu + "/cur_freq")
        self.assertEqual(row["GPU_usage_pct"], 53.2)
        self.assertEqual(row["GPU_sensor"], perf)

    def test_armada_driver_precedence(self):
        defaults = {"global":{"turnipDriver":"stable","fexProfile":"default"}}
        overrides = {"global":{"turnipDriver":"devel"}, "games":{"1030300":{"turnipDriver":"winnative","fexProfile":"fast"}}}
        settings, source = armada_settings(defaults, overrides, 1030300)
        self.assertEqual(settings["turnipDriver"], "winnative")
        self.assertEqual(settings["fexProfile"], "fast")
        self.assertEqual(source, "per-game")
        overrides["games"]["1030300"]["enabled"] = False
        settings, source = armada_settings(defaults, overrides, 1030300)
        self.assertEqual(settings["turnipDriver"], "devel")
        self.assertEqual(source, "global")

    def test_armada_driver_version(self):
        with patch("session_metadata.object_file", return_value={"label":"Devel","version":"26.3.0"}):
            result = driver_metadata({"turnipDriver":"devel"}, "per-game", "/home/armada")
        self.assertEqual(result["id"], "devel")
        self.assertEqual(result["version"], "26.3.0")
        self.assertIn("configured", result["kind"])

    def test_armada_live_profile(self):
        reply = types.SimpleNamespace(returncode=0, stdout='s "Eco"\n')
        with patch("session_metadata.subprocess.run", return_value=reply) as run:
            result = live_profile(True)
        self.assertEqual(result["name"], "Eco")
        self.assertTrue(result["live"])
        self.assertIn("org.armada.Power", run.call_args.args[0])
        self.assertIn("org.armada.Power1", run.call_args.args[0])
        self.assertEqual(run.call_args.args[0][-1], "Profile")

    def test_armada_profile_fallback_never_uses_unrelated_ppd(self):
        failed = types.SimpleNamespace(returncode=1, stdout="")
        with patch("session_metadata.subprocess.run", return_value=failed) as run, \
             patch("session_metadata.read_text", return_value="profile=eco\n"):
            result = live_profile(True)
        self.assertFalse(result["live"])
        self.assertEqual(result["name"], "Eco")
        self.assertEqual(run.call_count, 2)
        self.assertEqual(run.call_args.args[0][-1], "PerformanceProfile")
        self.assertNotIn("org.freedesktop.UPower.PowerProfiles", run.call_args.args[0])

    def test_focus_display_decode(self):
        self.assertEqual(decode_focus_display(8, b":2\0"), ":2")
        self.assertEqual(decode_focus_display(32, [int.from_bytes(b":1\0\0", sys.byteorder)]), ":1")
        self.assertIsNone(decode_focus_display(8, b"remote:0"))
        self.assertIsNone(decode_focus_display(16, [1]))

    def test_drm_engine_parse_and_delta(self):
        text = "drm-driver: msm\ndrm-client-id: 12\ndrm-engine-gpu: 1500000000 ns\n"
        key, value = parse_engine(text, "/gpu")
        self.assertEqual(value, 1500000000)
        self.assertEqual(key, ("/gpu", "msm", "12"))
        self.assertIsNone(parse_engine(text.replace(" ns", ""), "/gpu"))
        self.assertIsNone(parse_engine(text.replace("msm", "amdgpu"), "/gpu"))
        self.assertEqual(busy_delta({key: 1000000000}, {key: value}, 1), 50)
        self.assertIsNone(busy_delta({key: value}, {key: 0}, 1))
        self.assertEqual(busy_delta({key: 0}, {key: 2000000000}, 1), 100)

    def test_drm_duplicate_descriptors(self):
        with tempfile.TemporaryDirectory() as directory:
            paths = [pathlib.Path(directory) / str(i) for i in range(2)]
            def write(value):
                for path in paths:
                    path.write_text(f"drm-driver: msm\ndrm-client-id: 7\ndrm-engine-gpu: {value} ns\n")
            sampler = GameDRMBusy([])
            sampler.fds = [(str(p), "/gpu") for p in paths]
            sampler.next_refresh = float("inf")
            write(1000000000)
            with patch("drm_busy.time.monotonic", return_value=1):
                self.assertIsNone(sampler.sample())
            write(1400000000)
            with patch("drm_busy.time.monotonic", return_value=2):
                self.assertEqual(sampler.sample(), 40)

    def test_gpu_summary_scope(self):
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / "telemetry.csv"
            path.write_text("GPU_usage_pct,Game_GPU_usage_pct,GPU_frequency_MHz\n,30,220\n,50,475\n")
            data = gpu_summary(path)
            self.assertIsNone(data["system_average_pct"])
            self.assertEqual(data["game_engine_average_pct"], 40)
            self.assertEqual(data["average_clock_MHz"], 347.5)

    def test_telemetry(self):
        telemetry = Telemetry()
        row = telemetry.sample(0)
        self.assertEqual(row["Timestamp_s"], 0)
        self.assertTrue(set(row).issubset(telemetry.fields))

if __name__ == "__main__":
    unittest.main()

