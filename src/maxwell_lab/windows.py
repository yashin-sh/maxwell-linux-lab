"""Read-only Windows probes and timed PresentMon captures."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import csv
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import platform
import re
import subprocess
from threading import Event

from .collect import write_json


def _probe(argv: list[str]) -> str:
    result = subprocess.run(argv, capture_output=True, timeout=10, check=True)
    return result.stdout.decode("utf-8-sig").strip()


def _adapters() -> list[dict]:
    powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    script = (
        "$ErrorActionPreference='Stop'; "
        "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; "
        "$cards = @(Get-CimInstance Win32_VideoController | "
        "Select-Object Name,DriverVersion,PNPDeviceID); "
        "ConvertTo-Json -Compress -InputObject $cards"
    )
    cards = json.loads(_probe([str(powershell), "-NoProfile", "-NonInteractive", "-Command", script]))
    if not isinstance(cards, list) or not cards:
        raise ValueError("No video controllers found")
    adapters = []
    for card in cards:
        match = re.search(r"VEN_([0-9a-f]{4})&DEV_([0-9a-f]{4})", card.get("PNPDeviceID") or "", re.I)
        adapters.append({
            "name": card["Name"],
            "driver_version": card["DriverVersion"],
            "pci_id": ":".join(match.groups()).lower() if match else None,
        })
    return adapters


def _smi_path() -> Path | None:
    for root, relative in [
        ("SystemRoot", "System32/nvidia-smi.exe"),
        ("ProgramW6432", "NVIDIA Corporation/NVSMI/nvidia-smi.exe"),
        ("ProgramFiles", "NVIDIA Corporation/NVSMI/nvidia-smi.exe"),
    ]:
        if root in os.environ:
            path = Path(os.environ[root]) / relative
            if path.is_file():
                return path
    return None


FIELDS = {
    "index": "index", "name": "name", "driver_version": "driver_version",
    "pstate": "pstate", "clocks.gr": "graphics_mhz", "clocks.mem": "memory_mhz",
    "temperature.gpu": "temperature_c", "utilization.gpu": "utilization_pct",
    "memory.used": "used_mib", "memory.total": "total_mib", "power.draw": "power_w",
}


def _sample() -> dict:
    path = _smi_path()
    if not path:
        return {"error": "nvidia-smi not found"}
    try:
        raw = _probe([str(path), "--query-gpu=" + ",".join(FIELDS), "--format=csv,noheader,nounits"])
        rows = []
        for row in csv.reader(raw.splitlines(), skipinitialspace=True):
            gpu = dict(zip(FIELDS.values(), row, strict=True))
            for key, value in gpu.items():
                if key in ("name", "driver_version", "pstate"):
                    gpu[key] = None if value in ("N/A", "[Not Supported]") else value
                else:
                    try:
                        number = float(value)
                        gpu[key] = number if math.isfinite(number) else None
                    except ValueError:
                        gpu[key] = None
            rows.append(gpu)
        if rows:
            return {"gpus": rows}
    except (OSError, ValueError, subprocess.SubprocessError, csv.Error):
        pass
    return {"error": "nvidia-smi query failed or returned no usable rows"}


def inventory() -> dict:
    if platform.system() != "Windows":
        raise ValueError("Windows is required for hardware capture")
    result = {"windows_version": platform.version(), "nvidia": _sample()}
    try:
        result["adapters"] = _adapters()
    except (OSError, ValueError, subprocess.SubprocessError, KeyError, TypeError, AttributeError) as exc:
        result["adapter_error"] = f"CIM query failed ({type(exc).__name__})"
    return result


def summarize(path: Path, process: str) -> dict:
    """Measure application presents for one process and swap chain."""
    times = []
    streams = set()
    skipped = 0
    with path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle, skipinitialspace=True)
        reader.fieldnames = [name.strip().casefold() for name in reader.fieldnames or []]
        required = {"application", "processid", "swapchainaddress", "msbetweenpresents"}
        if not required.issubset(reader.fieldnames or []):
            raise ValueError("Expected PresentMon CSV with --v1_metrics")
        for row in reader:
            if (row["application"] or "").casefold() != process.casefold():
                continue
            streams.add((row["processid"], row["swapchainaddress"]))
            if len(streams) > 1:
                raise ValueError("Multiple processes or swap chains. Inspect the raw CSV separately.")
            value = row["msbetweenpresents"]
            if value in ("", "NA", "N/A"):
                skipped += 1
                continue
            if value is None:
                raise ValueError("Truncated PresentMon row")
            ms = float(value)
            if not math.isfinite(ms) or ms < 0:
                raise ValueError("Invalid frame interval")
            if ms == 0:
                skipped += 1
                continue
            times.append(ms)
    n = len(times)
    if n < 100:
        raise ValueError("Need at least 100 valid intervals. Check the game executable and duration.")
    times.sort()
    slow = times[-math.ceil(n / 100):]
    return {
        "intervals": n, "skipped": skipped,
        "duration_s": sum(times) / 1000,
        "avg_fps": 1000 * n / sum(times),
        "one_percent_low_fps": 1000 * len(slow) / sum(slow),
        "p95_ms": times[math.ceil(0.95 * n) - 1],
        "p99_ms": times[math.ceil(0.99 * n) - 1],
    }


def _monitor(stop: Event, output: Path) -> None:
    with output.open("w", encoding="utf-8") as handle:
        while not stop.is_set():
            sample = {"utc": datetime.now(timezone.utc).isoformat(), **_sample()}
            print(json.dumps(sample, sort_keys=True), file=handle, flush=True)
            if "error" in sample or stop.wait(1):
                return


def capture(exe: Path, process: str, seconds: int, output_dir: Path) -> Path:
    if not 1 <= seconds <= 3600:
        raise ValueError("Duration must be between 1 and 3600 seconds")
    if not re.fullmatch(r'[^/\\:*?"<>|\x00-\x1f-][^/\\:*?"<>|\x00-\x1f]*\.exe', process, re.I):
        raise ValueError("Use the game executable name only, e.g. game.exe")
    if not exe.is_file() or exe.suffix.lower() != ".exe":
        raise ValueError("Provide the path to the PresentMon console executable")
    data = inventory()
    folder = output_dir / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    folder.mkdir(parents=True)
    write_json(folder / "inventory.json", data)
    csv_path = folder / "frames.csv"
    command = [
        str(exe.resolve()), "--process_name", process, "--output_file", str(csv_path.resolve()),
        "--v1_metrics", "--no_console_stats", "--delay", "5", "--timed", str(seconds),
        "--terminate_after_timed",
    ]
    write_json(folder / "run.json", {
        "process": process, "seconds": seconds, "delay_s": 5, "presentmon": exe.name,
    })
    print(f"Capture directory: {folder}\nSwitch to the game now (5 second delay).", flush=True)
    stop = Event()
    with ThreadPoolExecutor(max_workers=1) as pool:
        monitor = pool.submit(_monitor, stop, folder / "telemetry.jsonl")
        try:
            subprocess.run(command, timeout=seconds + 35, check=True)
        finally:
            stop.set()
        monitor.result()
    if not csv_path.is_file():
        raise ValueError("PresentMon wrote no CSV. Check the process name and ETW permissions.")
    write_json(folder / "summary.json", summarize(csv_path, process))
    return folder / "summary.json"
