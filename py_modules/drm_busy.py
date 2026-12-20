"""Low-overhead, game-scoped Adreno DRM engine-time fallback.

DRM fdinfo counters are cumulative per client, not per file descriptor.
Deduplicate shared descriptors, and do not call the result system-wide load.
"""
import glob
import os
import time


def matching_game_pids(app_id, user_home):
    if not app_id or not user_home:
        return []
    try:
        uid = os.stat(user_home).st_uid
    except OSError:
        return []
    wanted = str(app_id).encode()
    markers = {key + b"=" + wanted for key in
               (b"SteamAppId", b"SteamGameId", b"STEAM_COMPAT_APP_ID")}
    pids = []
    deadline = time.monotonic() + 0.75
    for proc in glob.glob("/proc/[0-9]*"):
        if time.monotonic() > deadline:
            break
        try:
            if os.stat(proc).st_uid != uid:
                continue
            with open(proc + "/environ", "rb") as handle:
                if markers.intersection(handle.read(256 * 1024).split(b"\0")):
                    pids.append(proc)
        except OSError:
            pass
    return pids


def parse_engine(text, device):
    fields = {}
    for line in text.splitlines():
        key, sep, val = line.partition(":")
        if sep:
            fields[key] = val.strip()
    driver = fields.get("drm-driver", "").lower()
    client = fields.get("drm-client-id", "")
    engine = fields.get("drm-engine-gpu", "").split()
    if not driver.startswith("msm") or not client.isdigit():
        return None
    if len(engine) != 2 or engine[1] != "ns" or not engine[0].isdigit():
        return None
    return (device, driver, client), int(engine[0])


def busy_delta(previous, current, seconds):
    if seconds <= 0:
        return None
    deltas = [v - previous[k] for k, v in current.items()
              if k in previous and v >= previous[k]]
    if not deltas:
        return None
    # Sum active time of the game's unique clients; execution can overlap.
    return round(min(100.0, sum(deltas) / (seconds * 1e9) * 100), 2)


class GameDRMBusy:
    def __init__(self, pids):
        self.pids = pids
        self.fds = []
        self.previous = {}
        self.previous_time = None
        self.next_refresh = 0.0
        self._refresh(time.monotonic(), initial=True)

    def _refresh(self, now, initial=False):
        # Game processes are selected before recording; avoid a system-wide
        # proc scan during gameplay. Recheck only their DRM descriptors.
        deadline = time.monotonic() + (0.25 if initial else 0.02)
        found = []
        complete = True
        for proc in self.pids:
            try:
                for entry in os.scandir(proc + "/fd"):
                    if time.monotonic() > deadline or len(found) >= 256:
                        complete = False
                        break
                    try:
                        node = os.readlink(entry.path)
                    except OSError:
                        continue
                    if node.startswith("/dev/dri/"):
                        device = os.path.realpath("/sys/class/drm/" + os.path.basename(node) + "/device")
                        found.append((proc + "/fdinfo/" + entry.name, device))
            except OSError:
                continue
            if not complete:
                break
        if complete:
            self.fds = found
        else:
            self.fds = list(dict.fromkeys(found + self.fds))[:256]
        self.next_refresh = now + 10

    def sample(self):
        now = time.monotonic()
        if now >= self.next_refresh:
            self._refresh(now)
        current = {}
        for path, device in self.fds:
            try:
                with open(path, encoding="utf-8", errors="replace") as handle:
                    parsed = parse_engine(handle.read(8192), device)
            except OSError:
                continue
            if parsed:
                key, value = parsed
                current[key] = max(current.get(key, 0), value)
        result = busy_delta(self.previous, current, now - self.previous_time) if self.previous_time is not None else None
        self.previous, self.previous_time = current, now
        return result
