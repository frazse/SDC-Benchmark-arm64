"""Low-frequency, best-effort Linux telemetry. Empty fields mean unavailable."""
import csv
import glob
import math
import os

from drm_busy import GameDRMBusy, matching_game_pids


def read(path):
    try:
        with open(path, encoding="utf-8") as handle:
            return handle.read().strip()
    except OSError:
        return ""


def num(path):
    try:
        value = float(read(path))
        return value if math.isfinite(value) else None
    except ValueError:
        return None


def scaled(path, divisor):
    value = num(path)
    return round(value / divisor, 3) if value is not None else ""


def battery_readings(path):
    """Use instantaneous V*I where available, keeping raw driver power for audit."""
    result = {
        "Battery_pct": scaled(path + "/capacity", 1),
        "Battery_status": read(path + "/status"),
        "Battery_temperature_C": scaled(path + "/temp", 10),
    }
    voltage = num(path + "/voltage_now")
    current = num(path + "/current_now")
    reported = num(path + "/power_now")
    if voltage is not None and voltage > 0:
        result["Battery_voltage_V"] = round(voltage / 1_000_000, 6)
    if current is not None:
        result["Battery_current_A"] = round(current / 1_000_000, 6)
    if reported is not None:
        result["Battery_reported_power_W"] = round(abs(reported) / 1_000_000, 3)
    if voltage is not None and voltage > 0 and current is not None:
        result["Battery_power_W"] = round(abs(voltage * current) / 1_000_000_000_000, 3)
        result["Battery_power_source"] = "voltage_now*current_now"
    elif reported is not None:
        result["Battery_power_W"] = round(abs(reported) / 1_000_000, 3)
        result["Battery_power_source"] = "power_now (unverified)"
    return result


def battery_capacity(path):
    """Prefer fuel-gauge full energy; otherwise use reported full charge."""
    for name in ("energy_full", "charge_full", "energy_full_design", "charge_full_design"):
        value = num(path + "/" + name)
        if value is not None and value > 0:
            return {"value": value / 1_000_000, "source": name}
    return None


def battery_summary(path, capacity):
    """Summarize discharge samples only; no runtime while charging or with unknown power."""
    with open(path, newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    def positive(value):
        try:
            v = float(value)
            return v if math.isfinite(v) and v > 0 else None
        except (ValueError, TypeError):
            return None
    samples = [(positive(r.get("Battery_power_W")), positive(r.get("Battery_voltage_V", "")))
               for r in rows if r.get("Battery_status", "").lower() == "discharging"
               and r.get("Battery_power_source") == "voltage_now*current_now"]
    samples = [(w, v) for w, v in samples if w is not None]
    average = sum(w for w, _ in samples) / len(samples) if samples else None
    energy = None
    basis = None
    if capacity:
        basis = capacity["source"]
        if basis.startswith("energy_"):
            energy = capacity["value"]
        elif samples and all(v is not None for _, v in samples):
            energy = capacity["value"] * sum(v for _, v in samples) / len(samples)
            basis += " * mean measured voltage"
    # Require a meaningful, entirely discharging run for a full-charge estimate.
    runtime = energy / average if energy and average and len(samples) >= 2 and len(samples) == len(rows) else None
    return {
        "average_power_W": round(average, 3) if average is not None else None,
        "estimated_runtime_hours": round(runtime, 4) if runtime is not None else None,
        "estimated_full_energy_Wh": round(energy, 3) if energy is not None else None,
        "capacity_source": basis,
        "valid_discharge_samples": len(samples),
        "total_samples": len(rows),
        "power_source": "voltage_now*current_now",
    }


def gpu_summary(path):
    with open(path, newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    def mean(column):
        values = []
        for row in rows:
            try:
                value = float(row.get(column, ""))
                if math.isfinite(value) and value >= 0:
                    values.append(value)
            except (TypeError, ValueError):
                pass
        return (round(sum(values) / len(values), 2), len(values)) if values else (None, 0)
    system, system_n = mean("GPU_usage_pct")
    game, game_n = mean("Game_GPU_usage_pct")
    clock, clock_n = mean("GPU_frequency_MHz")
    return {"system_average_pct": system, "system_samples": system_n,
            "game_engine_average_pct": game, "game_engine_samples": game_n,
            "average_clock_MHz": clock, "clock_samples": clock_n,
            "game_engine_source": "MSM DRM fdinfo engine-time delta (unique game clients; capped at 100%)" if game_n else None}


def percent(path):
    value = num(path)
    return round(value, 2) if value is not None and 0 <= value <= 100 else None


class Telemetry:
    fields = [
        "Timestamp_s", "CPU_usage_pct", "CPU_avg_frequency_MHz",
        "RAM_used_MiB", "RAM_total_MiB", "Swap_used_MiB", "GPU_usage_pct",
        "GPU_frequency_MHz", "GPU_sensor", "Battery_pct", "Battery_power_W",
        "Battery_status", "CPU_temperature_C", "GPU_temperature_C",
        "Battery_voltage_V", "Battery_current_A", "Battery_reported_power_W",
        "Battery_power_source", "Battery_temperature_C", "GPU_frequency_sensor",
        "Game_GPU_usage_pct", "Game_GPU_usage_source",
    ]

    def __init__(self, app_id=None, user_home=None):
        self.previous_cpu = None
        self.clocks = sorted(glob.glob("/sys/devices/system/cpu/cpu[0-9]*/cpufreq/scaling_cur_freq"))
        batteries = sorted(glob.glob("/sys/class/power_supply/*"))
        self.battery = next((p for p in batteries if read(p + "/type") == "Battery"), "")
        self.gpu_busy = next(iter(sorted(glob.glob("/sys/class/drm/card[0-9]*/device/gpu_busy_percent"))), "")
        self.kgsl = "/sys/class/kgsl/kgsl-3d0"
        self.gpu_freq = next(iter(sorted(glob.glob("/sys/class/drm/card[0-9]*/device/pp_dpm_sclk"))), "")
        # Freedreno/MSM on the Thor exposes the clock through the GPU
        # devfreq device, independent of utilization support. Never pick UFS.
        self.gpu_devfreq = ""
        for path in sorted(glob.glob("/sys/class/devfreq/*")):
            name = read(path + "/name").lower() or os.path.basename(path).lower()
            if name.endswith(".gpu") and os.path.exists(path + "/cur_freq"):
                self.gpu_devfreq = path + "/cur_freq"
                break
        # Some Gamescope-oriented kernels export a system-level MSM percent
        # via debugfs perf_now. Only use it if the node is unambiguous and
        # readable. No debugfs mount or permission changes.
        self.msm_perf = ""
        if self.gpu_devfreq:
            candidates = [p for p in sorted(glob.glob("/sys/kernel/debug/dri/[0-9]*/perf_now"))
                          if percent(p) is not None]
            msm = [p for p in candidates if "msm" in read(os.path.join(os.path.dirname(p), "name")).lower()]
            if len(msm) == 1:
                self.msm_perf = msm[0]
            elif len(candidates) == 1:
                self.msm_perf = candidates[0]
        self.game_gpu = GameDRMBusy(matching_game_pids(app_id, user_home)) if self.gpu_devfreq and not self.msm_perf and app_id else None
        self.temps = {}
        for path in sorted(glob.glob("/sys/class/thermal/thermal_zone*")):
            name = read(path + "/type").lower()
            for group in ("cpu", "gpu"):
                if group in name and group not in self.temps:
                    self.temps[group] = path + "/temp"
        for path in sorted(glob.glob("/sys/class/hwmon/hwmon*")):
            name = read(path + "/name").lower()
            group = "gpu" if name in ("amdgpu", "nouveau") else "cpu" if name in ("k10temp", "coretemp") else ""
            if group and group not in self.temps and os.path.exists(path + "/temp1_input"):
                self.temps[group] = path + "/temp1_input"

    def sample(self, elapsed):
        result = {"Timestamp_s": round(elapsed, 6)}
        try:
            values = [int(x) for x in read("/proc/stat").splitlines()[0].split()[1:9]]
            ticks, idle = sum(values), sum(values[3:5])
            if self.previous_cpu is not None:
                total_diff = ticks - self.previous_cpu[0]
                idle_diff = idle - self.previous_cpu[1]
                if total_diff > 0:
                    result["CPU_usage_pct"] = round(max(0, min(100, 100 * (1 - idle_diff / total_diff))), 2)
            self.previous_cpu = ticks, idle
        except (ValueError, IndexError):
            pass
        clocks = [v for path in self.clocks if (v := num(path)) is not None]
        if clocks:
            result["CPU_avg_frequency_MHz"] = round(sum(clocks) / len(clocks) / 1000, 2)
        mem = {}
        for line in read("/proc/meminfo").splitlines():
            key, _, value = line.partition(":")
            try:
                mem[key] = int(value.split()[0])
            except (ValueError, IndexError):
                continue
        if "MemTotal" in mem and "MemAvailable" in mem:
            result["RAM_total_MiB"] = round(mem["MemTotal"] / 1024, 2)
            result["RAM_used_MiB"] = round((mem["MemTotal"] - mem["MemAvailable"]) / 1024, 2)
        if "SwapTotal" in mem and "SwapFree" in mem:
            result["Swap_used_MiB"] = round((mem["SwapTotal"] - mem["SwapFree"]) / 1024, 2)

        if self.gpu_busy:
            value = percent(self.gpu_busy)
            if value is not None:
                result["GPU_usage_pct"] = value
                result["GPU_sensor"] = self.gpu_busy
            # Read the active AMD DPM level; leave blank if not exposed.
            if self.gpu_freq:
                for line in read(self.gpu_freq).splitlines():
                    if "*" in line:
                        try:
                            result["GPU_frequency_MHz"] = float(line.split()[1].lower().removesuffix("mhz"))
                        except (ValueError, IndexError):
                            pass
                        break
        elif os.path.exists(self.kgsl + "/gpubusy"):
            try:
                busy, total = map(float, read(self.kgsl + "/gpubusy").split()[:2])
                if total > 0 and 0 <= busy <= total:
                    result["GPU_usage_pct"] = round(100 * busy / total, 2)
                    result["GPU_sensor"] = self.kgsl + "/gpubusy"
            except ValueError:
                pass
            result["GPU_frequency_MHz"] = scaled(self.kgsl + "/gpuclk", 1_000_000)
            if result["GPU_frequency_MHz"] != "":
                result["GPU_frequency_sensor"] = self.kgsl + "/gpuclk"

        if self.msm_perf and "GPU_usage_pct" not in result:
            value = percent(self.msm_perf)
            if value is not None:
                result["GPU_usage_pct"] = value
                result["GPU_sensor"] = self.msm_perf
        if self.game_gpu and "GPU_usage_pct" not in result:
            value = self.game_gpu.sample()
            if value is not None:
                result["Game_GPU_usage_pct"] = value
                result["Game_GPU_usage_source"] = "DRM fdinfo game-client engine time"
        if self.gpu_devfreq and result.get("GPU_frequency_MHz", "") == "":
            value = scaled(self.gpu_devfreq, 1_000_000)
            if value != "":
                result["GPU_frequency_MHz"] = value
                result["GPU_frequency_sensor"] = self.gpu_devfreq
        if self.gpu_freq and "GPU_frequency_MHz" in result and "GPU_frequency_sensor" not in result:
            result["GPU_frequency_sensor"] = self.gpu_freq

        if self.battery:
            result.update(battery_readings(self.battery))
        for group, path in self.temps.items():
            result[group.upper() + "_temperature_C"] = scaled(path, 1000)
        return result

