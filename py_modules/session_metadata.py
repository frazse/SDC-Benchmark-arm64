"""Read-only, best-effort session metadata; not part of the frame sampling loop."""
import glob
import json
import os
import pathlib
import shlex
import stat
import subprocess
import time


def read_text(path, limit=65536):
    try:
        # Never follow user-supplied symlinks or block on special files.
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC | os.O_NOFOLLOW)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                return ""
            with os.fdopen(os.dup(fd), "rb") as handle:
                return handle.read(limit).decode("utf-8", errors="replace").strip("\x00\n ")
        finally:
            os.close(fd)
    except OSError:
        return ""


def object_file(path):
    try:
        data = json.loads(read_text(path, 1024 * 1024))
        return data if isinstance(data, dict) else {}
    except (ValueError, RecursionError):
        return {}


def live_profile(armada):
    requests = []
    if armada:
        requests.extend([
            ("org.armada.Power", "/org/armada/Power", "org.armada.Power1", "Profile"),
            ("org.armada.Power", "/org/armada/Power",
             "com.steampowered.SteamOSManager1.PerformanceProfile1", "PerformanceProfile"),
        ])
    else:
        requests.append(("org.freedesktop.UPower.PowerProfiles", "/org/freedesktop/UPower/PowerProfiles",
                         "org.freedesktop.UPower.PowerProfiles", "ActiveProfile"))
    for service, path, interface, prop in requests:
        try:
            result = subprocess.run(["busctl", "--system", "--timeout=1s", "get-property",
                                     service, path, interface, prop],
                                    capture_output=True, text=True, timeout=1.5, check=False)
            parts = shlex.split(result.stdout)
            if result.returncode == 0 and len(parts) == 2 and parts[0] == "s":
                value = parts[1]
                if armada and value == "power-saver":
                    value = "Eco"
                elif value.lower() in ("eco", "balanced", "performance", "power-saver"):
                    value = value.replace("-", " ").title()
                return {"name": value, "source": service + "." + prop, "live": True}
        except (OSError, ValueError, subprocess.SubprocessError):
            continue
    if armada:
        for line in read_text("/var/lib/armada/powerd.state").splitlines():
            if line.startswith("profile=") and line[8:] in ("eco", "balanced", "performance"):
                return {"name": line[8:].title(), "source": "saved Game Mode profile", "live": False}
    return None


def armada_settings(defaults, overrides, appid):
    # Match Armada's global merge and per-game enabled semantics.
    global_settings = defaults.get("global")
    settings = dict(global_settings) if isinstance(global_settings, dict) else {}
    if isinstance(overrides.get("global"), dict):
        settings.update(overrides["global"])
    games = overrides.get("games") if isinstance(overrides.get("games"), dict) else defaults.get("games", {})
    game = games.get(str(appid)) if isinstance(games, dict) else None
    driver_source = "global"
    if isinstance(game, dict) and game.get("enabled") is not False:
        if "turnipDriver" in game:
            driver_source = "per-game"
        settings.update(game)
    return settings, driver_source


def driver_metadata(settings, source, user_home):
    selected = settings.get("turnipDriver")
    if not isinstance(selected, str) or not selected:
        selected = "stable"
        source = "default"
    label, version = selected, ""
    if selected.startswith("user:"):
        name = selected[5:]
        if name and len(name) <= 100 and not name.startswith(".") and "/" not in name and ":" not in name:
            data = object_file(os.path.join(user_home, ".local/share/armada/turnip", name, "meta.json"))
            label = str(data.get("name") or name)[:100]
            version = str(data.get("mesaVersion") or "")[:100]
    elif selected and len(selected) <= 100 and not selected.startswith(".") and "/" not in selected and ":" not in selected:
        data = object_file("/usr/share/armada/turnip/" + selected + "/variant.json")
        label = str(data.get("label") or selected.title())[:100]
        version = str(data.get("version") or "")[:100]
    return {"id": selected[:100], "label": label[:100], "version": version,
            "source": "Armada Control " + source, "kind": "configured, not proof of loaded driver"}


def game_process_metadata(appid, user_home):
    """Only collect whitelisted launch metadata and known graphics mappings.
    No general process environment, command lines or unrelated memory maps in reports.
    """
    try:
        uid = os.stat(user_home).st_uid
    except OSError:
        return {}
    wanted = str(appid).encode()
    id_keys = (b"STEAM_COMPAT_APP_ID", b"SteamAppId", b"SteamGameId")
    manifests, tools, mapped = set(), set(), set()
    deadline = time.monotonic() + 0.75
    for proc in glob.glob("/proc/[0-9]*"):
        if time.monotonic() > deadline:
            break
        try:
            if os.stat(proc).st_uid != uid:
                continue
            with open(proc + "/environ", "rb") as handle:
                env = dict(item.split(b"=", 1) for item in handle.read(256 * 1024).split(b"\x00") if b"=" in item)
            if not any(env.get(key) == wanted for key in id_keys):
                continue
            for key in (b"VK_DRIVER_FILES", b"VK_ICD_FILENAMES"):
                for path in env.get(key, b"").split(b":"):
                    if path.startswith(b"/") and path.endswith(b".json"):
                        manifests.add(os.fsdecode(path)[:512])
            for path in env.get(b"STEAM_COMPAT_TOOL_PATHS", b"").split(b":"):
                if path:
                    tools.add(os.path.basename(os.fsdecode(path).rstrip("/"))[:160])
            with open(proc + "/maps", encoding="utf-8", errors="replace") as handle:
                for line in handle:
                    if time.monotonic() > deadline:
                        break
                    fields = line.rstrip().split(maxsplit=5)
                    if len(fields) == 6 and fields[5].startswith("/") and any(
                        name in fields[5] for name in ("libvulkan_freedreno.so", "libvulkan_radeon.so",
                        "libvulkan_intel.so", "libvulkan_panfrost.so", "libGLX_nvidia.so")
                    ):
                        mapped.add(fields[5][:512])
        except (OSError, ValueError):
            continue
    return {"observed_vulkan_manifests": sorted(manifests)[:20],
            "observed_compatibility_tools": sorted(tools)[:10],
            "observed_graphics_libraries": sorted(mapped)[:20]}


def clock_limits():
    cpu = []
    for path in sorted(glob.glob("/sys/devices/system/cpu/cpufreq/policy*")):
        row = {"policy": os.path.basename(path), "governor": read_text(path + "/scaling_governor")}
        for key in ("scaling_min_freq", "scaling_max_freq"):
            value = read_text(path + "/" + key)
            if value.isdigit():
                row[key + "_mhz"] = int(value) / 1000
        cpu.append(row)
    gpu = {}
    for path in sorted(glob.glob("/sys/class/devfreq/*.gpu")):
        for key in ("min_freq", "max_freq"):
            value = read_text(path + "/" + key)
            if value.isdigit():
                gpu[key + "_mhz"] = int(value) / 1_000_000
        governor = read_text(path + "/governor")
        if governor:
            gpu["governor"] = governor
        break
    return {"cpu_policies": cpu, "gpu_limits": gpu}


def collect_session_metadata(appid, user_home):
    armada = os.path.isfile("/usr/share/armada/game-tweaks.json") or os.path.isfile("/etc/armada/game-tweaks.json")
    result = {"armada_detected": armada, "performance_profile": live_profile(armada)}
    try:
        release = platform_release()
        result["os"] = release
    except (OSError, ValueError):
        pass
    model = read_text("/sys/firmware/devicetree/base/model") or read_text("/sys/class/dmi/id/product_name")
    if model:
        result["device_model"] = model[:160]
    result.update(clock_limits())
    if armada:
        settings, source = armada_settings(object_file("/usr/share/armada/game-tweaks.json"),
                                            object_file("/etc/armada/game-tweaks.json"), appid)
        result["configured_gpu_driver"] = driver_metadata(settings, source, user_home)
        for key in ("fexProfile", "scheduler", "hdr"):
            if isinstance(settings.get(key), str):
                result[key] = settings[key][:100]
    result.update(game_process_metadata(appid, user_home))
    return result


def platform_release():
    # os-release may be a symlink; read its canonical system-owned target.
    data = {}
    for line in read_text("/usr/lib/os-release").splitlines() or read_text("/etc/os-release").splitlines():
        key, sep, value = line.partition("=")
        if sep and key in ("PRETTY_NAME", "ID", "VERSION_ID", "BUILD_ID", "VARIANT_ID"):
            parts = shlex.split(value)
            data[key] = " ".join(parts)[:160]
    return data
