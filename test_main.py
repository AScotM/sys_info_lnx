# SPDX-License-Identifier: GPL-3.0-only
"""Offline tests for Linux system inventory."""

from contextlib import redirect_stdout, redirect_stderr
from io import StringIO
import json
import subprocess
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import main


CPUINFO = """processor : 0
model name : Example CPU
physical id : 0
core id : 0

processor : 1
model name : Example CPU
physical id : 0
core id : 0

processor : 2
model name : Example CPU
physical id : 1
core id : 0
"""

MEMINFO = """MemTotal: 1048576 kB
MemFree: 131072 kB
MemAvailable: 524288 kB
SwapTotal: 0 kB
SwapFree: 0 kB
HugePages_Total: 0
Malformed: other kB
"""

MOUNTINFO = r"""31 20 253:0 / / rw,relatime - ext4 /dev/mapper/root rw
32 31 8:1 / /boot ro,relatime - xfs /dev/sda1 ro
33 31 8:2 / /data\040set rw - btrfs /dev/sda2 rw
34 31 0:7 / /proc rw - proc proc rw
35 31 0:8 / /net rw - nfs server:/share rw
36 31 0:9 / /dev rw - tmpfs tmpfs rw
broken mountinfo
"""


class ParserTests(unittest.TestCase):
    def test_os_release(self):
        text = 'ID=fedora\nVERSION_ID=45\nPRETTY_NAME="Fedora Server 45"\n# comment\nBAD KEY=x'
        values = main.parse_os_release(text)
        self.assertEqual(values["ID"], "fedora")
        self.assertEqual(values["PRETTY_NAME"], "Fedora Server 45")
        self.assertNotIn("BAD KEY", values)

    def test_os_release_quoting(self):
        data = main.parse_os_release(r'''NAME="A \"quoted\" value"
ID='example'
PRETTY_NAME="$(literal)"''')
        self.assertEqual(data["NAME"], 'A "quoted" value')
        self.assertEqual(data["ID"], "example")
        self.assertEqual(data["PRETTY_NAME"], "$(literal)")

    @patch("main.read_text", side_effect=[None, "ID=debian\nNAME=Debian"])
    def test_os_release_fallback(self, read):
        self.assertEqual(main.get_os_release()["id"], "debian")
        self.assertEqual(read.call_count, 2)

    def test_cpu_topology(self):
        blocks = main.parse_cpuinfo(CPUINFO)
        self.assertEqual(main.cpu_models(blocks), ["Example CPU"])
        self.assertEqual(main.cpu_topology(blocks), (3, 2, 2))

    def test_cpu_without_topology(self):
        blocks = main.parse_cpuinfo("processor: 0\n\nprocessor: 1\n")
        self.assertEqual(main.cpu_topology(blocks), (2, None, None))
        self.assertEqual(main.cpu_models(blocks), [])

    def test_cpu_heterogeneous_models(self):
        blocks = main.parse_cpuinfo("processor: 0\nmodel name: Big\n\nprocessor: 1\nmodel name: Little")
        self.assertEqual(main.cpu_models(blocks), ["Big", "Little"])

    def test_meminfo(self):
        values = main.parse_meminfo(MEMINFO)
        self.assertEqual(values["MemTotal"], 1024 ** 3)
        self.assertEqual(values["SwapTotal"], 0)
        self.assertNotIn("HugePages_Total", values)
        self.assertNotIn("Malformed", values)

    @patch("main.read_text", return_value=MEMINFO)
    def test_memory_accounting(self, _read):
        data = main.get_memory_info()
        self.assertEqual(data["ram_used_estimate_bytes"], 512 * 1024 ** 2)
        self.assertEqual(data["swap_used_bytes"], 0)

    @patch("main.read_text", return_value="MemTotal: 1024 kB\n")
    def test_memory_missing_available(self, _read):
        data = main.get_memory_info()
        self.assertIsNone(data["ram_available_bytes"])
        self.assertIsNone(data["ram_used_estimate_bytes"])
        self.assertIsNone(data["swap_total_bytes"])

    @patch("main.read_text", side_effect=["300.75 0.1", "cpu 0 0 0\nbtime 1700000000\n"])
    def test_uptime(self, _read):
        data = main.get_uptime_info()
        self.assertEqual(data["uptime_seconds"], 300.75)
        self.assertEqual(data["boot_time_epoch"], 1700000000)
        self.assertEqual(data["boot_time_utc"], "2023-11-14T22:13:20+00:00")

    @patch("main.read_text", side_effect=["nan 0.1", "btime bad"])
    def test_invalid_uptime(self, _read):
        data = main.get_uptime_info()
        self.assertIsNone(data["uptime_seconds"])
        self.assertIsNone(data["boot_time_utc"])

    def test_mountinfo_decoding(self):
        mounts = main.parse_mountinfo(MOUNTINFO)
        self.assertEqual(len(mounts), 6)
        self.assertEqual(mounts[2]["mountpoint"], "/data set")
        self.assertTrue(mounts[1]["read_only"])
        self.assertEqual(main.unescape_mount(r"a\134040"), r"a\040")

    def test_stacked_mounts(self):
        data = """1 0 8:1 / /data rw - ext4 /dev/a rw
2 1 8:2 / /data ro - xfs /dev/b ro
"""
        mounts = main.parse_mountinfo(data)
        self.assertEqual(len(mounts), 1)
        self.assertEqual(mounts[0]["source"], "/dev/b")


class InventoryTests(unittest.TestCase):
    @staticmethod
    def statvfs():
        return SimpleNamespace(
            f_frsize=1024, f_bsize=4096, f_blocks=100,
            f_bfree=40, f_bavail=30,
        )

    def test_capacity(self):
        data = main.filesystem_capacity(self.statvfs())
        self.assertEqual(data["total_bytes"], 102400)
        self.assertEqual(data["used_bytes"], 61440)
        self.assertEqual(data["available_bytes"], 30720)
        self.assertEqual(data["used_percent"], 66.7)

    @patch("main.read_text", return_value=MOUNTINFO)
    @patch("main.os.statvfs")
    def test_local_filesystems_only(self, stat, _read):
        stat.return_value = self.statvfs()
        mounts = main.get_filesystems()
        self.assertEqual([m["mountpoint"] for m in mounts], ["/", "/boot", "/data set"])
        self.assertEqual(stat.call_count, 3)

    @patch("main.read_text", return_value=MOUNTINFO)
    @patch("main.os.statvfs", side_effect=PermissionError("unavailable"))
    def test_inaccessible_mount(self, _stat, _read):
        mounts = main.get_filesystems()
        self.assertIsNone(mounts[0]["capacity"])
        self.assertIn("unavailable", mounts[0]["error"])

    @patch("main.read_text", return_value="1\n")
    def test_selinux_enforcing(self, _read):
        self.assertEqual(main.get_selinux_info()["status"], "enforcing")

    @patch("main.read_text", return_value="0\n")
    def test_selinux_permissive(self, _read):
        self.assertEqual(main.get_selinux_info()["status"], "permissive")

    @patch("main.read_text", return_value=None)
    @patch("main.run_probe", return_value=SimpleNamespace(returncode=0, stdout="Disabled\n"))
    def test_selinux_disabled(self, _probe, _read):
        self.assertEqual(main.get_selinux_info()["status"], "disabled")

    @patch("main.read_text", return_value=None)
    @patch("main.run_probe", return_value=None)
    def test_selinux_unknown_not_disabled(self, _probe, _read):
        self.assertEqual(main.get_selinux_info()["status"], "unknown")

    @patch("main.run_probe", return_value=SimpleNamespace(returncode=1, stdout="none"))
    def test_virtualization_none(self, _probe):
        self.assertEqual(main.detect_virtualization("--vm"), "none")

    @patch("main.shutil.which", return_value="/usr/bin/probe")
    @patch("main.subprocess.run", side_effect=subprocess.TimeoutExpired("probe", 3))
    def test_probe_timeout(self, _run, _which):
        self.assertIsNone(main.run_probe("probe"))

    def test_human_formatting(self):
        self.assertEqual(main.format_bytes(1024), "1.0 KiB")
        self.assertEqual(main.format_bytes(None), "N/A")
        self.assertEqual(main.format_bytes(0), "0 B")
        self.assertEqual(main.format_duration(90061), "1d 01h 01m 01s")
        self.assertEqual(main.display("bad\x1b[31m"), "bad [31m")


class CLITests(unittest.TestCase):
    @patch("main.platform.system", return_value="Linux")
    @patch("main.get_memory_info", return_value={"ram_total_bytes": 2048})
    def test_json_selected_section(self, _memory, _system):
        stdout = StringIO()
        with redirect_stdout(stdout):
            self.assertEqual(main.main(["--json", "--section", "memory"]), 0)
        result = json.loads(stdout.getvalue())
        self.assertEqual(result["memory"]["ram_total_bytes"], 2048)
        self.assertNotIn("cpu", result)
        self.assertNotIn("system", result)
        self.assertEqual(result["version"], "2.0.0")

    @patch("main.detect_virtualization", return_value=None)
    @patch("main.get_os_release", return_value={})
    def test_no_hostname(self, _os, _virt):
        self.assertIsNone(main.get_system_info(False)["hostname"])

    @patch("main.platform.system", return_value="OtherOS")
    def test_non_linux(self, _system):
        stderr = StringIO()
        with redirect_stderr(stderr):
            self.assertEqual(main.main([]), 1)
        self.assertIn("requires Linux", stderr.getvalue())

    def test_invalid_section(self):
        with redirect_stderr(StringIO()), self.assertRaises(SystemExit) as error:
            main.parse_args(["--section", "invalid"])
        self.assertEqual(error.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
