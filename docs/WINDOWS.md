# Windows 10 baseline

Use PowerShell at the repository root with Python 3.11+ and the Python launcher.
The launcher script uses the local source tree. No pip install or GPU driver change is required.

## Identify the adapters

```powershell
py -3 --version
.\windows.cmd windows-inventory
Get-Content .\artifacts\windows\inventory.json
```

Check the Windows build, adapter names, PCI vendor/device IDs and driver versions.
[CIM](https://learn.microsoft.com/en-us/windows/win32/cimwin32prov/win32-videocontroller)
enumerates display controllers. The collector discards the device instance suffix.
A second probe uses [NVIDIA System Management Interface](https://docs.nvidia.com/deploy/nvidia-smi/)
in standard Windows driver locations. It lists all visible NVIDIA GPUs, where supported.
Unavailable numeric readings become null. A missing utility or failed probe is recorded
as an error. If both probes fail the inventory is still saved and the command exits nonzero.
Sampling can wake the discrete GPU, so do not use this workflow to measure idle battery drain.

## Capture the running game

1. Download the standalone x64 [PresentMon console release](https://github.com/GameTechDev/PresentMon/releases/tag/v2.3.0).
   Use the console executable with [v1 CSV support](https://github.com/GameTechDev/PresentMon/blob/v2.3.0/README-ConsoleApplication.md).
   For the example, save it as `C:\Tools\PresentMon.exe`.
2. Connect AC power. Record game build, scene, resolution, quality, frame cap, power plan,
   driver and PresentMon versions. Keep them fixed. Warm up the same scene for five minutes.
3. In Task Manager, check the rendering GPU engine and the game's executable name under Details.
   Replace `game.exe` below with that name. Start the command and return to the game
   during the five-second delay. PresentMon needs ETW trace permissions. If access is
   denied, check the upstream instructions for the Performance Log Users group.

```powershell
.\windows.cmd windows-capture --presentmon "C:\Tools\PresentMon.exe" --process "game.exe" --seconds 60
```

Repeat three times using the same sequence. Check that the measured duration covers
the intended scene. Keep incomplete runs and note the reason for excluding them.
Compare the median and range across runs. Only then consider a separate DXVK series
on a supported title. Keep all other settings unchanged and verify which renderer ran.

## Read the results

Every capture gets a UTC directory under `artifacts/windows/`. Keep its contents private.
The existing Linux public summary command does not sanitize Windows files.

- `inventory.json` and `run.json` record the initial probes and capture settings.
- `telemetry.jsonl` contains UTC probe times, GPU index, clocks in MHz, temperature in °C,
  utilization in percent, memory in MiB, power in watts and performance state where exposed.
  Sampling starts at launch, includes the delay and waits one second between queries.
  It stops on probe failure. Correlation with individual frames is approximate.
- `frames.csv` is the original PresentMon output. Keep it even if analysis fails.
- `summary.json` measures application Present calls, which can include dropped frames.
  Average FPS is 1000 divided by mean interval in ms. The 1% low uses the mean of
  the slowest 1% of intervals, rounding the count up. p95 and p99 use nearest rank.
  Zero and unavailable intervals are counted as skipped. Fewer than 100 valid intervals,
  multiple process IDs or multiple swap chains for the selected name prevent a summary.
  Inspect the CSV for overlays, process restarts or an incorrect executable name.

A failed capture exits nonzero. No command changes GPU clocks, voltage or driver configuration.
