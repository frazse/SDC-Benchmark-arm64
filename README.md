# SDC Benchmark – ARM64 fork (experimental)

Fork of [SDC Benchmark](https://github.com/Steamdeckchecker/SDC-Benchmark-), by Fabian Petrusky. The original BSD-3-Clause license and report renderer are retained.

**Version 1.8.0** targets ArmadaOS (AYN Thor) and standard x86-64 SteamOS/Gamescope sessions. The backend is architecture-neutral Python with ctypes bindings to system Wayland and X11 libraries. Actual ARM64 Gamescope capture has not yet been verified.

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

Every session writes files to the Decky user's Downloads folder:

- `benchmark_<timestamp>.csv`: individual presented frame intervals and derived FPS.
- `benchmark_<timestamp>.telemetry.csv`: approximately one sample per second of available CPU utilization/frequencies, RAM/swap, GPU utilization/frequency, battery/power and temperatures.
- `benchmark_<timestamp>.json`: game, architecture, kernel, display, count and summary.
- `benchmark_<timestamp>.png`: original SDC report, generated after recording.

Unsupported or inaccessible sensors produce blank values, not artificial zeroes. GPU utilization on the Thor's Freedreno driver is not guaranteed. Battery power is whole-device power, not APU TDP. The original PNG is frame-focused; telemetry plots and comparison UI are future work.

Average FPS is calculated as the inverse of mean frame duration. Low FPS is the inverse of the mean duration of the slowest 1% / 0.1% of recorded frames.

## Development

The checked-in frontend bundle is architecture-independent. The source is in `src/index.tsx`; the workflow packages the checked-in bundle. Python tests use mock frame events; real device testing is required. The initial ARM64 fork retains upstream branding and license.
