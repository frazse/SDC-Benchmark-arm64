"""Low-frequency, best-effort Linux telemetry. Empty fields mean unavailable."""
import glob
import os


def read(path):
    try:
        with open(path, encoding="utf-8") as handle:
            return handle.read().strip()
    except OSError:
        return ""


def num(path):
    try:
        return float(read(path))
    except ValueError:
        return None


def scaled(path, divisor):
    value = num(path)
    return round(value / divisor, 3) if value is not None else ""


class Telemetry:
    fields = [
        "Timestamp_s", "CPU_usage_pct", "CPU_avg_frequency_MHz",
        "RAM_used_MiB", "RAM_total_MiB", "Swap_used_MiB", "GPU_usage_pct",
        "GPU_frequency_MHz", "GPU_sensor", "Battery_pct", "Battery_power_W",
        "Battery_status", "CPU_temperature_C", "GPU_temperature_C",
    ]

    def __init__(self):
        self.previous_cpu = None
        self.clocks = sorted(glob.glob("/sys/devices/system/cpu/cpu[0-9]*/cpufreq/scaling_cur_freq"))
        batteries = sorted(glob.glob("/sys/class/power_supply/*"))
        self.battery = next((p for p in batteries if read(p + "/type") == "Battery"), "")
        self.gpu_busy = next(iter(sorted(glob.glob("/sys/class/drm/card[0-9]*/device/gpu_busy_percent"))), "")
        self.kgsl = "/sys/class/kgsl/kgsl-3d0"
        self.gpu_freq = next(iter(sorted(glob.glob("/sys/class/drm/card[0-9]*/device/pp_dpm_sclk"))), "")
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
            result["GPU_usage_pct"] = scaled(self.gpu_busy, 1)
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

        if self.battery:
            p = self.battery
            result["Battery_pct"] = scaled(p + "/capacity", 1)
            result["Battery_status"] = read(p + "/status")
            power = num(p + "/power_now")
            if power is None:
                current, voltage = num(p + "/current_now"), num(p + "/voltage_now")
                if current is not None and voltage is not None:
                    power = abs(current * voltage) / 1_000_000
            if power is not None:
                result["Battery_power_W"] = round(abs(power) / 1_000_000, 3)
        for group, path in self.temps.items():
            result[group.upper() + "_temperature_C"] = scaled(path, 1000)
        return result
