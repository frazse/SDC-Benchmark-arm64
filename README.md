# SDC Benchmark – ARM64 fork (experimental)

Fork of [SDC Benchmark](https://github.com/Steamdeckchecker/SDC-Benchmark-), by Fabian Petrusky. The original BSD-3-Clause license and report renderer are retained.

**Version 1.8.6** targets ArmadaOS (AYN Thor) and standard x86-64 SteamOS/Gamescope sessions. The backend is architecture-neutral Python with ctypes bindings to system Wayland and X11 libraries. ARM64 Gamescope frame capture and report export were verified on an AYN Thor Max running ArmadaOS. GPU frequency and battery telemetry corrections in 1.8.1 require an additional on-device test.

## Installation

1. Download the `SDC-Benchmark-arm64` artifact from [Actions](https://github.com/frazse/SDC-Benchmark-arm64/actions).
2. Extract the outer artifact ZIP; it contains `SDC-Benchmark.zip` for Decky Loader.
3. Enable Decky Developer Mode and select **Install Plugin from ZIP File**, then choose the inner ZIP. Restart Decky if required.
4. Launch a game. Open SDC Benchmark in the Quick Access Menu, press **Start recording**, and return to the game within five seconds.
5. Play normally, then open the plugin and press **Stop and save**. Wait for report generation. Use **Show last report** to preview the PNG.

No game restart, MangoHud injection or per-game launch options are required. No fixed recording duration; stopping during the countdown cancels the recording. Keep the same game running and avoid opening overlays during the measured interval. Reports are generated after capture; very long sessions may require additional memory for analysis.

## Requirements

- Decky Loader and Steam Game Mode / Gamescope Control protocol v6 with performance stats.
- Native system libraries `libwayland-client.so.0` and `libX11.so.6`.
- Game must be focused when countdown ends. Gamescope supplies presentation intervals, not engine-internal FPS; the numbers may reflect compositor behavior.

The backend searches the Decky user's runtime socket directory and ignores named bottom/secondary Wayland sockets by default. It checks accessible X11 roots for a game app ID. If automatic detection picks the wrong display, environment variables `SDC_GAMESCOPE_DISPLAY` (absolute socket path or basename) and `SDC_X11_DISPLAY` (e.g. `:0`) can explicitly select the capture target in the Decky service environment. Independent dual-screen capture is not implemented yet.

## Outputs

Every session writes files to the Decky user's Downloads folder. The JSON and PNG header include the Steam game window's resolution at capture start if Gamescope graphics-focus properties or a tagged Xwayland window can be resolved. This is the window size, not guaranteed to match internal rendering resolution (e.g. dynamic resolution or FSR); an unavailable value is labeled UNKNOWN rather than substituting the panel size.

- `benchmark_<timestamp>.csv`: individual presented frame intervals and derived FPS.
- `benchmark_<timestamp>.telemetry.csv`: approximately one sample per second of available CPU utilization/frequencies, RAM/swap, GPU utilization/frequency, battery/power and temperatures.
- `benchmark_<timestamp>.json`: game, architecture, kernel, display, count and summary.
- `benchmark_<timestamp>.png`: original SDC report, generated after recording.

Unsupported or inaccessible sensors produce blank values, not artificial zeroes. GPU frequency uses MSM/Adreno `*.gpu/cur_freq` via devfreq when available. GPU utilization uses a readable, unambiguous MSM `perf_now` debugfs percentage if exposed by the kernel; otherwise it remains blank. On MSM/Adreno without a system-wide sensor, SDC samples cumulative DRM fdinfo engine time for Steam game processes discovered at capture start, deduplicating shared DRM client IDs. The estimated game-client GPU percentage is a separate CSV column and JSON/PNG metric, capped at 100%; it excludes unrelated applications and may undercount short-lived clients or processes started after capture begins. This is not a GPU clock-based estimate or a measurement of total system utilization. Average GPU clock is also shown in the PNG when available. Battery power uses the magnitude of `voltage_now * current_now` when both are available (with micro-unit conversion); raw `power_now`, voltage, signed current, temperature and source are also retained for auditing. If either measurement is unavailable, the raw driver power is used and marked unverified. Battery power is whole-device battery power, not APU TDP. The PNG and JSON report average battery discharge in watts and estimated 100–0% battery runtime. The average uses valid voltage/current discharge samples at roughly one-second intervals. Runtime divides reported full energy (Wh), or full charge (Ah) times mean measured battery voltage, by average discharge power. Design capacity is a fallback. Runtime is omitted for incomplete, charging, or unverified readings; estimates assume the same load and are not a measured battery life result. The charge-based estimate can be optimistic at high state of charge. Telemetry plots and comparison UI are future work.

Average FPS is calculated as the inverse of mean frame duration. Low FPS is the inverse of the mean duration of the slowest 1% / 0.1% of recorded frames.

## Benchmark session metadata

The PNG header includes the active performance profile and configured Armada Turnip driver label/version (when available), plus the FEX preset. The JSON includes the source of each value, actual CPU policy frequency limits/governors and GPU devfreq limits, OS build and device model, and the profile observed at the end of the run. On Armada, the profile is queried from Armada's native D-Bus power interface (with SteamOS-compatible property fallback); any saved profile fallback is explicitly labeled non-live. The generic UPower profile is used only on non-Armada systems because it can disagree with Armada's active profile. Armada Control global/per-game driver choices are resolved using the OS configuration, including disabled per-game overrides and custom drivers. This is the configured driver, not proof of what the game loaded. The plugin also records Vulkan manifest overrides, compatibility tool names and known graphics libraries observed in matching game processes when accessible. No arbitrary environment variables or process command lines are saved. Metadata collection is bounded and occurs before recording and after stopping, not in the frame sampling loop. Missing values are omitted or null; no system settings are changed.

## Development

The checked-in frontend bundle is architecture-independent. The source is in `src/index.tsx`; the workflow packages the checked-in bundle. Python tests use mock frame events; additional real device testing is required. The initial ARM64 fork retains upstream branding and license.
