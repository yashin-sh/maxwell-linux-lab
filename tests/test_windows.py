import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from maxwell_lab import windows
from maxwell_lab.cli import main


HEADER = "Application,ProcessID,SwapChainAddress,MsBetweenPresents\n"
FRAMES = "game.exe,8,0x1,10\n" * 98 + "game.exe,8,0x1,20\ngame.exe,8,0x1,50\n"


class WindowsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.path = self.folder / "frames.csv"

    @patch.dict("os.environ", {"SystemRoot": "C:\\Windows"})
    @patch("maxwell_lab.windows._probe")
    def test_adapter_allowlist(self, probe):
        probe.return_value = json.dumps([
            {"Name": "Test GPU", "PNPDeviceID": r"PCI\VEN_ABCD&DEV_1234\PRIVATE",
             "DriverVersion": "1.2", "Serial": "PRIVATE"},
            {"Name": "Virtual", "DriverVersion": "2", "PNPDeviceID": None},
        ])
        cards = windows._adapters()
        self.assertEqual(cards[0]["pci_id"], "abcd:1234")
        self.assertIsNone(cards[1]["pci_id"])
        self.assertNotIn("PRIVATE", json.dumps(cards))

    @patch("maxwell_lab.windows._smi_path", return_value=Path("smi.exe"))
    @patch("maxwell_lab.windows._probe")
    def test_sampling(self, probe, _path):
        probe.return_value = "0, Test GPU, 1.0, P5, 800, 900, 65, 50, 100, 200, [Not Supported]"
        gpu = windows._sample()["gpus"][0]
        self.assertEqual(gpu["temperature_c"], 65)
        self.assertIsNone(gpu["power_w"])
        probe.side_effect = subprocess.TimeoutExpired("smi", 10)
        self.assertIn("error", windows._sample())

    @patch("platform.system", return_value="Windows")
    @patch("maxwell_lab.windows._smi_path", return_value=None)
    @patch("maxwell_lab.windows._adapters", return_value=[{"name": "Test GPU"}])
    def test_inventory_without_smi(self, *_):
        out = self.folder / "inventory.json"
        self.assertEqual(main(["windows-inventory", "--output", str(out)]), 0)
        data = json.loads(out.read_text())
        self.assertIn("error", data["nvidia"])
        self.assertEqual(data["adapters"][0]["name"], "Test GPU")

    @patch("platform.system", return_value="Linux")
    def test_linux_guard(self, _):
        with self.assertRaisesRegex(ValueError, "Windows"):
            windows.inventory()

    def test_intervals(self):
        self.path.write_text(HEADER + "other.exe,7,0x3,1000\ngame.exe,8,0x1,0\n" + FRAMES,
                             encoding="utf-8-sig")
        metrics = windows.summarize(self.path, "GAME.EXE")
        self.assertEqual(metrics["intervals"], 100)
        self.assertEqual(metrics["skipped"], 1)
        self.assertEqual(metrics["one_percent_low_fps"], 20)
        self.assertAlmostEqual(metrics["avg_fps"], 100000 / 1050)
        self.assertEqual(metrics["p95_ms"], 10)
        self.assertEqual(metrics["p99_ms"], 20)

    def test_invalid_captures(self):
        for text in ["bad header\n", HEADER, HEADER + FRAMES + "game.exe,8,0x2,16\n",
                     HEADER + FRAMES + "game.exe,8,0x1,nan\n"]:
            with self.subTest(text=text[:30]):
                self.path.write_text(text, encoding="utf-8")
                with self.assertRaises(ValueError):
                    windows.summarize(self.path, "game.exe")

    @patch("maxwell_lab.windows.inventory", return_value={"adapters": []})
    @patch("maxwell_lab.windows._sample", return_value={"error": "no sensor"})
    @patch("subprocess.run")
    def test_timed_capture(self, run, *_):
        def simulate(command, *, timeout, check):
            self.assertTrue(check)
            self.assertEqual(command[command.index("--timed") + 1], "60")
            self.assertIn("--v1_metrics", command)
            csv = Path(command[command.index("--output_file") + 1])
            csv.write_text(HEADER.replace("MsBetween", "msBetween") + FRAMES, encoding="utf-8")

        run.side_effect = simulate
        exe = self.folder / "PresentMon.exe"
        exe.touch()
        summary = windows.capture(exe, "game.exe", 60, self.folder)
        self.assertEqual(json.loads(summary.read_text())["intervals"], 100)
        self.assertTrue((summary.parent / "inventory.json").exists())
        self.assertTrue((summary.parent / "telemetry.jsonl").exists())
        run.side_effect = subprocess.TimeoutExpired("pm", 95)
        with self.assertRaises(subprocess.TimeoutExpired):
            windows.capture(exe, "game.exe", 60, self.folder)
        self.assertEqual(len(list(self.folder.glob("*/summary.json"))), 1)
