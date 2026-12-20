import base64
import csv
import datetime
import glob
import math
import json
import platform
import os
import re
import struct
import sys
import threading
import time
import zlib

import decky

# Decky lädt ``main.py`` per ``spec_from_file_location``. Dadurch befindet sich
# der Plugin-Ordner nicht zuverlässig in ``sys.path``. Nur ``py_modules`` ist
# laut Template für zusätzliche Python-Module vorgesehen. Der explizite Pfad
# hält das Plugin zusätzlich mit älteren Decky-Versionen kompatibel.
PY_MODULES_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "py_modules")
if PY_MODULES_DIR not in sys.path:
    sys.path.insert(0, PY_MODULES_DIR)

from gamescope_metrics import GamescopeMetricsReader
from png_chart import generate_benchmark_png
from telemetry import Telemetry, battery_capacity, battery_summary, gpu_summary
from session_metadata import collect_session_metadata, live_profile


SUPPORTED_LANGUAGES = {"de", "en", "es", "fr"}


def _decode_vdf_string(value):
    """Decodes the escaping used by Steam's text VDF files."""
    return value.replace("\\\\", "\\").replace('\\"', '"').strip()


def _steam_roots(user_home):
    """Returns possible Steam installation roots without requiring Steam APIs."""
    candidates = [
        os.environ.get("STEAM_COMPAT_CLIENT_INSTALL_PATH", ""),
        os.path.join(user_home, ".steam", "steam"),
        os.path.join(user_home, ".local", "share", "Steam"),
    ]
    roots = []
    seen = set()
    for candidate in candidates:
        if not candidate:
            continue
        normalized = os.path.realpath(os.path.expanduser(candidate))
        if normalized not in seen and os.path.isdir(normalized):
            seen.add(normalized)
            roots.append(normalized)
    return roots


def _steamapps_directories(user_home):
    """Discovers internal and external Steam libraries, including microSD cards."""
    directories = []
    seen = set()

    def add(path):
        normalized = os.path.realpath(os.path.expanduser(path))
        if normalized not in seen and os.path.isdir(normalized):
            seen.add(normalized)
            directories.append(normalized)

    for steam_root in _steam_roots(user_home):
        default_steamapps = os.path.join(steam_root, "steamapps")
        add(default_steamapps)
        library_file = os.path.join(default_steamapps, "libraryfolders.vdf")
        try:
            with open(library_file, "r", encoding="utf-8", errors="replace") as handle:
                library_text = handle.read()
            paths = re.findall(r'"path"\s+"((?:\\.|[^"\\])*)"', library_text)
            paths.extend(
                re.findall(
                    r'^\s*"\d+"\s+"((?:\\.|[^"\\])*)"\s*$',
                    library_text,
                    flags=re.MULTILINE,
                )
            )
            for library_path in paths:
                add(os.path.join(_decode_vdf_string(library_path), "steamapps"))
        except OSError:
            pass

    # These fallbacks cover common SteamOS/Bazzite removable-media layouts if
    # libraryfolders.vdf is temporarily unavailable.
    for pattern in (
        "/run/media/*/steamapps",
        "/run/media/*/*/steamapps",
        "/run/media/deck/*/steamapps",
    ):
        for path in glob.glob(pattern):
            add(path)
    return directories


def _manifest_game_name(app_id, user_home):
    for steamapps in _steamapps_directories(user_home):
        manifest_path = os.path.join(steamapps, f"appmanifest_{app_id}.acf")
        try:
            with open(manifest_path, "r", encoding="utf-8", errors="replace") as handle:
                manifest = handle.read()
        except OSError:
            continue
        match = re.search(r'"name"\s+"((?:\\.|[^"\\])*)"', manifest)
        if match:
            name = _decode_vdf_string(match.group(1))
            if name:
                return name
    return ""


def _read_binary_vdf_string(data, offset):
    end = data.find(b"\x00", offset)
    if end < 0:
        raise ValueError("Unterminated binary VDF string")
    return data[offset:end].decode("utf-8", errors="replace"), end + 1


def _read_binary_vdf_object(data, offset=0, depth=0):
    """Reads the small KeyValues subset used by Steam shortcuts.vdf."""
    if depth > 12:
        raise ValueError("Binary VDF nesting is too deep")
    result = {}
    while offset < len(data):
        value_type = data[offset]
        offset += 1
        if value_type == 8:
            return result, offset
        key, offset = _read_binary_vdf_string(data, offset)
        if value_type == 0:
            value, offset = _read_binary_vdf_object(data, offset, depth + 1)
        elif value_type == 1:
            value, offset = _read_binary_vdf_string(data, offset)
        elif value_type == 2:
            if offset + 4 > len(data):
                raise ValueError("Truncated binary VDF integer")
            value = struct.unpack_from("<i", data, offset)[0]
            offset += 4
        elif value_type == 7:
            if offset + 8 > len(data):
                raise ValueError("Truncated binary VDF integer64")
            value = struct.unpack_from("<Q", data, offset)[0]
            offset += 8
        else:
            raise ValueError(f"Unsupported binary VDF type: {value_type}")
        result[key] = value
    return result, offset


def _shortcut_game_name(app_id, user_home):
    for steam_root in _steam_roots(user_home):
        pattern = os.path.join(steam_root, "userdata", "*", "config", "shortcuts.vdf")
        for shortcut_path in glob.glob(pattern):
            try:
                with open(shortcut_path, "rb") as handle:
                    parsed, _offset = _read_binary_vdf_object(handle.read())
            except (OSError, ValueError, struct.error):
                continue
            shortcuts = parsed.get("shortcuts", parsed)
            if not isinstance(shortcuts, dict):
                continue
            for shortcut in shortcuts.values():
                if not isinstance(shortcut, dict):
                    continue
                name = str(shortcut.get("appname", "")).strip()
                executable = str(shortcut.get("exe", ""))
                explicit_id = shortcut.get("appid")
                candidate_ids = set()
                if isinstance(explicit_id, int):
                    candidate_ids.add(explicit_id & 0xFFFFFFFF)
                if name:
                    generated_id = zlib.crc32((executable + name).encode("utf-8"))
                    candidate_ids.add(generated_id | 0x80000000)
                if app_id in candidate_ids and name:
                    return name
    return ""


def _resolve_game_name(app_id, user_home):
    """Resolves a Gamescope app ID locally and always returns a usable label."""
    normalized_id = int(app_id) & 0xFFFFFFFF
    return (
        _manifest_game_name(normalized_id, user_home)
        or _shortcut_game_name(normalized_id, user_home)
        or f"Steam App {normalized_id}"
    )


class BenchmarkRuntimeError(RuntimeError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def _classify_error(error):
    if isinstance(error, BenchmarkRuntimeError):
        return error.code

    message = str(error).lower()
    if "systembibliothek" in message or "system library" in message:
        return "missing_library"
    if "kein spiel fokussiert" in message or "keine fokussierte" in message:
        return "no_focused_game"
    if (
        "keine gamescope-wayland" in message
        or "gamescope-x11-anzeige" in message
        or "gaming-modus" in message
    ):
        return "gaming_mode_required"
    if "zu alt" in message:
        return "gamescope_too_old"
    if "getrennt" in message:
        return "connection_lost"
    if "keine frames" in message:
        return "no_frames"
    if any(
        fragment in message
        for fragment in (
            "gamescope-control",
            "performance-abfragen",
            "gamescope antwortet nicht",
            "gamescope-initialisierung",
            "wayland-registry",
        )
    ):
        return "gamescope_unavailable"
    return "benchmark_failed"


class Plugin:
    def __init__(self):
        self.is_running = False
        self.stop_event = threading.Event()
        self.elapsed = 0
        self.manual = False
        self.last_telemetry_path = ""
        self.last_summary_path = ""
        self.countdown = 0
        self.time_left = 0
        self.benchmark_thread = None
        self.status = "Idle"
        self.last_csv_path = ""
        self.last_png_path = ""
        self.last_error = ""
        self.last_error_code = ""
        self.measurement_source = "Gamescope"
        self.report_language = "de"
        self.game_name = ""
        self.game_resolution = None
        self.session_metadata = {}
        self.sample_count = 0
        self.downloads_dir = os.path.join(decky.DECKY_USER_HOME, "Downloads")
        self.logo_path = os.path.join(
            os.path.dirname(os.path.abspath(__file__)),
            "assets",
            "sdc-benchmark-logo.ppm",
        )

    async def _main(self):
        decky.logger.info("SDC Benchmark ARM64 1.8.4 initialized.")

    async def _unload(self):
        self.stop_event.set()
        if self.benchmark_thread and self.benchmark_thread.is_alive():
            self.benchmark_thread.join(timeout=1.5)
        decky.logger.info("SDC Benchmark entladen.")

    async def start_benchmark(self, duration: int = 0, language: str = "en"):
        if self.is_running or (self.benchmark_thread and self.benchmark_thread.is_alive()):
            return {
                "status": "error",
                "error_code": "already_running",
                "message": "The benchmark is already running.",
            }

        duration = max(0, int(duration))
        self.manual = duration == 0
        self.stop_event.clear()
        self.elapsed = 0
        self.last_telemetry_path = ""
        self.last_summary_path = ""
        language = str(language).lower().split("-")[0]
        if language not in SUPPORTED_LANGUAGES:
            language = "en"
        self.is_running = True
        self.status = "Countdown"
        self.countdown = 5
        self.time_left = duration
        self.last_error = ""
        self.last_error_code = ""
        self.last_csv_path = ""
        self.last_png_path = ""
        self.measurement_source = "Gamescope"
        self.report_language = language
        self.game_name = ""
        self.sample_count = 0

        self.benchmark_thread = threading.Thread(
            target=self._run_benchmark_process,
            args=(duration,),
            daemon=True,
        )
        self.benchmark_thread.start()
        return {"status": "success"}

    async def stop_benchmark(self):
        if self.is_running and self.status not in ("Finalizing", "Finished", "Error"):
            self.stop_event.set()
            self.status = "Stopping"
        return {"status": "stopping"}

    async def get_status(self):
        return {
            "is_running": self.is_running,
            "status": self.status,
            "countdown": self.countdown,
            "time_left": self.time_left,
            "elapsed": self.elapsed,
            "manual": self.manual,
            "last_telemetry": self.last_telemetry_path,
            "last_summary": self.last_summary_path,
            "last_csv": self.last_csv_path,
            "last_png": self.last_png_path,
            "error": self.last_error,
            "error_code": self.last_error_code,
            "source": self.measurement_source,
            "game_name": self.game_name,
            "sample_count": self.sample_count,
        }

    async def get_last_png_preview(self):
        """Liefert das letzte Diagramm als kleine Data-URL für das Decky-Modal."""
        png_path = self.last_png_path
        if not png_path or not os.path.isfile(png_path):
            return {
                "status": "error",
                "error_code": "no_report",
                "message": "No PNG report has been created yet.",
            }

        # Deckys Plugin-Socket ist auf 1 MiB begrenzt. Die stdlib-Berichte sind
        # normalerweise deutlich kleiner; die Grenze verhindert ein Blockieren.
        if os.path.getsize(png_path) > 700_000:
            return {
                "status": "error",
                "error_code": "preview_too_large",
                "message": "The PNG report is too large to preview.",
            }

        with open(png_path, "rb") as png_file:
            encoded = base64.b64encode(png_file.read()).decode("ascii")

        return {
            "status": "success",
            "data_url": f"data:image/png;base64,{encoded}",
            "path": png_path,
        }

    def _run_benchmark_process(self, duration: int):
        metrics_reader = None
        try:
            while self.countdown > 0 and not self.stop_event.wait(1):
                self.countdown -= 1

            if self.stop_event.is_set():
                self.status = "Stopped"
                return

            self.status = "Running"
            self.time_left = duration
            user_home = decky.DECKY_USER_HOME
            app_id = GamescopeMetricsReader.get_focused_app_id()
            self.game_name = _resolve_game_name(app_id, user_home)
            try:
                self.game_resolution = GamescopeMetricsReader.get_game_resolution(app_id)
            except Exception as error:
                decky.logger.warning(f"Game window resolution unavailable: {error}")
            try:
                self.session_metadata = collect_session_metadata(app_id, user_home)
            except Exception as error:
                decky.logger.warning(f"Session metadata unavailable: {error}")
            if self.stop_event.is_set():
                self.status = "Stopped"
                return
            metrics_reader = GamescopeMetricsReader(user_home=user_home)
            metrics_reader.start(app_id)
            self.measurement_source = "Gamescope"
            decky.logger.info(f"Benchmark target: {self.game_name} ({app_id}), {metrics_reader.display_name}")

            now_str = datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S_%f")
            prefix = os.path.join(self.downloads_dir, f"benchmark_{now_str}")
            csv_path = prefix + ".csv"
            telemetry_path = prefix + ".telemetry.csv"
            os.makedirs(self.downloads_dir, exist_ok=True)
            telemetry = Telemetry(app_id, user_home)
            capacity = battery_capacity(telemetry.battery) if telemetry.battery else None
            start_time = time.monotonic()
            next_telemetry = start_time
            self.last_csv_path = csv_path
            self.last_telemetry_path = telemetry_path

            with open(csv_path, "w", newline="", encoding="utf-8") as csv_file, \
                 open(telemetry_path, "w", newline="", encoding="utf-8") as telemetry_file:
                writer = csv.writer(csv_file)
                writer.writerow(["Timestamp_s", "FPS", "Frametime_ms"])
                sensors = csv.DictWriter(telemetry_file, fieldnames=telemetry.fields)
                sensors.writeheader()
                while not self.stop_event.is_set():
                    elapsed_total = time.monotonic() - start_time
                    if duration and elapsed_total >= duration:
                        break
                    samples = metrics_reader.poll(timeout=0.25)
                    for sample_time, fps, frametime_ms in samples:
                        elapsed = sample_time - start_time
                        if elapsed < 0 or (duration and elapsed > duration):
                            continue
                        writer.writerow((round(elapsed, 6), round(fps, 3), round(frametime_ms, 6)))
                        self.sample_count += 1
                    now = time.monotonic()
                    self.elapsed = int(now - start_time)
                    self.time_left = max(0, math.ceil(duration - (now - start_time))) if duration else 0
                    if now >= next_telemetry:
                        sensors.writerow(telemetry.sample(now - start_time))
                        csv_file.flush()
                        telemetry_file.flush()
                        next_telemetry = now + 1
                    if not self.sample_count and now - start_time >= 15:
                        raise BenchmarkRuntimeError("no_frames", "No frame events from Gamescope after 15 seconds. Check game focus and protocol support.")

            metrics_reader.stop()
            self.status = "Finalizing"
            self.time_left = 0
            if not self.sample_count:
                self.status = "Stopped" if self.stop_event.is_set() else "Error"
                if self.status == "Error":
                    raise BenchmarkRuntimeError("no_frames", "No frame events received.")
                return

            try:
                self.session_metadata["performance_profile_end"] = live_profile(
                    self.session_metadata.get("armada_detected", False))
            except Exception:
                pass
            # Do not keep unbounded frame records in RAM while recording.
            # Read the completed CSV only after stopping, for report generation.
            with open(csv_path, newline="", encoding="utf-8") as csv_file:
                rows = csv.reader(csv_file)
                next(rows, None)
                data_points = [tuple(map(float, row)) for row in rows]
            frametimes = sorted(row[2] for row in data_points)
            count = len(frametimes)
            def low(fraction):
                slow = frametimes[-max(1, math.ceil(count * fraction)):]
                return 1000 / (sum(slow) / len(slow))
            self.battery_metrics = battery_summary(telemetry_path, capacity)
            self.gpu_metrics = gpu_summary(telemetry_path)
            summary_path = prefix + ".json"
            summary = {
                "schema_version": 1, "plugin_version": "1.8.6", "game": self.game_name, "app_id": app_id,
                "date": datetime.datetime.now().astimezone().isoformat(),
                "architecture": platform.machine(), "kernel": platform.release(),
                "gamescope_display": metrics_reader.display_name,
                "game_window_resolution": self.game_resolution,
                "session_metadata": self.session_metadata,
                "source": "Gamescope presented-frame events", "duration_s": self.elapsed,
                "frame_count": count, "average_fps": 1000 / (sum(frametimes) / count),
                "1_percent_low_fps": low(.01), "0_1_percent_low_fps": low(.001),
                "max_frametime_ms": frametimes[-1],
                "frames_csv": os.path.basename(csv_path),
                "telemetry_csv": os.path.basename(telemetry_path),
                "battery": self.battery_metrics,
                "gpu": self.gpu_metrics,
            }
            with open(summary_path, "w", encoding="utf-8") as handle:
                json.dump(summary, handle, indent=2)
            self.last_summary_path = summary_path
            png_path = prefix + ".png"
            if self._generate_chart(data_points, png_path):
                self.last_png_path = png_path
            self.status = "Finished"
        except Exception as error:
            self.countdown = 0
            self.time_left = 0
            self.status = "Error"
            self.last_error = str(error)
            self.last_error_code = _classify_error(error)
            decky.logger.exception("Benchmark fehlgeschlagen")
        finally:
            if metrics_reader:
                metrics_reader.close()
            self.countdown = 0
            self.time_left = 0
            self.is_running = False

    def _generate_chart(self, data_points, output_png_path):
        """Erstellt den PNG-Bericht ohne externe Python-Abhängigkeiten."""
        try:
            generate_benchmark_png(
                data_points,
                output_png_path,
                source=self.measurement_source,
                logo_path=self.logo_path,
                language=self.report_language,
                game_name=self.game_name,
                game_resolution=self.game_resolution,
                session_metadata=self.session_metadata,
                battery_metrics=self.battery_metrics,
                gpu_metrics=self.gpu_metrics,
            )
            return True
        except Exception as error:
            decky.logger.warning(f"Diagramm konnte nicht erstellt werden: {error}")
            return False

