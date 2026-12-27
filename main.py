#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-only
"""Read-only Linux system inventory using the Python standard library."""

import argparse
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys

VERSION = "2.0.0"
SECTIONS = ("system", "cpu", "memory", "uptime", "filesystems", "security")

# Deliberately exclude network mounts, autofs and arbitrary FUSE filesystems.
LOCAL_FILESYSTEMS = frozenset({
    "ext2", "ext3", "ext4", "xfs", "btrfs", "f2fs", "jfs", "reiserfs",
    "nilfs2", "zfs", "vfat", "msdos", "exfat", "ntfs", "ntfs3", "hfs",
    "hfsplus", "ufs", "bcachefs", "overlay", "squashfs", "erofs",
})
MOUNT_ESCAPE = re.compile(r"\\([0-7]{3})")


def read_text(path):
    """Read a kernel or distribution text file; None means unavailable."""
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def parse_os_release(text):
    """Parse standard os-release assignments without sourcing shell code."""
    values = {}
    if not text:
        return values
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        if not re.fullmatch(r"[A-Z][A-Z0-9_]*", key):
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] == "'":
            value = value[1:-1]
        elif len(value) >= 2 and value[0] == value[-1] == '"':
            # Shell-style escaping of special characters in double quotes.
            value = re.sub(r'\\(["\\`$])', r"\1", value[1:-1])
        values[key] = value
    return values


def get_os_release():
    text = read_text("/etc/os-release")
    if text is None:
        text = read_text("/usr/lib/os-release")
    os_release = parse_os_release(text)
    return {
        "id": os_release.get("ID"),
        "name": os_release.get("NAME"),
        "pretty_name": os_release.get("PRETTY_NAME"),
        "version_id": os_release.get("VERSION_ID"),
        "version_codename": os_release.get("VERSION_CODENAME"),
    }


def run_probe(*args):
    """Run an optional, read-only system probe with a short deadline."""
    executable = shutil.which(args[0])
    if not executable:
        return None
    try:
        return subprocess.run(
            [executable, *args[1:]], capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=3, check=False,
            env={**os.environ, "LC_ALL": "C"},
        )
    except (OSError, subprocess.TimeoutExpired):
        return None


def detect_virtualization(mode):
    """Return a systemd-detect-virt ID, 'none', or None (unknown)."""
    result = run_probe("systemd-detect-virt", mode)
    if result is None:
        return None
    value = result.stdout.strip()
    if result.returncode == 0 and value:
        return value
    if result.returncode == 1 and value == "none":
        return "none"
    return None


def get_system_info(include_hostname=True):
    """Return OS and kernel metadata plus separately detected VM/container."""
    uname = platform.uname()
    return {
        "system": uname.system,
        "hostname": uname.node if include_hostname else None,
        "kernel_release": uname.release,
        "kernel_version": uname.version,
        "architecture": uname.machine,
        "distribution": get_os_release(),
        "virtualization": {
            "vm": detect_virtualization("--vm"),
            "container": detect_virtualization("--container"),
        },
    }


def parse_cpuinfo(text):
    """Parse /proc/cpuinfo into dictionaries, supporting multiple architectures."""
    blocks = []
    if not text:
        return blocks
    block = {}
    for line in text.splitlines():
        if not line.strip():
            if block:
                blocks.append(block)
                block = {}
        elif ":" in line:
            key, value = line.split(":", 1)
            key = key.strip()
            if key:
                block[key] = value.strip()
    if block:
        blocks.append(block)
    return blocks


def cpu_models(blocks):
    """Collect distinct CPU model labels, not numeric processor indices."""
    for key in ("model name", "cpu model", "Processor", "Hardware", "machine",
                "uarch", "Model Name"):
        values = list(dict.fromkeys(
            block[key] for block in blocks
            if block.get(key) and not block[key].isdigit()
        ))
        if values:
            return values
    return []


def cpu_topology(blocks):
    """Count complete socket/core identifiers visible in cpuinfo."""
    processors = [block for block in blocks if block.get("processor", "").isdigit()]
    if not processors:
        return None, None, None
    sockets = {block["physical id"] for block in processors
               if block.get("physical id") is not None}
    cores = {(block["physical id"], block["core id"]) for block in processors
             if "physical id" in block and "core id" in block}
    socket_count = len(sockets) if all("physical id" in b for b in processors) else None
    core_count = len(cores) if all("physical id" in b and "core id" in b
                                  for b in processors) else None
    return len(processors), socket_count, core_count


def get_cpu_info():
    blocks = parse_cpuinfo(read_text("/proc/cpuinfo"))
    visible, sockets, cores = cpu_topology(blocks)
    try:
        affinity = len(os.sched_getaffinity(0))
    except (AttributeError, OSError):
        affinity = None
    models = cpu_models(blocks)
    return {
        "models": models,
        "architecture": platform.machine(),
        "logical_online": os.cpu_count(),
        "logical_visible_in_cpuinfo": visible,
        "logical_available_by_affinity": affinity,
        "sockets_visible": sockets,
        "physical_cores_visible": cores,
    }


def parse_meminfo(text):
    """Read numeric fields; Linux /proc/meminfo kB values are KiB."""
    values = {}
    if not text:
        return values
    for line in text.splitlines():
        key, sep, remainder = line.partition(":")
        fields = remainder.split()
        if sep and len(fields) == 2 and fields[1] == "kB":
            try:
                number = int(fields[0])
            except ValueError:
                continue
            if number >= 0:
                values[key] = number * 1024
    return values


def get_memory_info():
    values = parse_meminfo(read_text("/proc/meminfo"))
    total = values.get("MemTotal")
    available = values.get("MemAvailable")
    swap_total = values.get("SwapTotal")
    swap_free = values.get("SwapFree")

    def difference(a, b):
        if a is None or b is None or b > a:
            return None
        return a - b

    return {
        "ram_total_bytes": total,
        "ram_available_bytes": available,
        "ram_used_estimate_bytes": difference(total, available),
        "ram_free_bytes": values.get("MemFree"),
        "swap_total_bytes": swap_total,
        "swap_free_bytes": swap_free,
        "swap_used_bytes": difference(swap_total, swap_free),
    }


def utc_timestamp(epoch):
    """Serialize a Unix timestamp as UTC ISO 8601."""
    try:
        return datetime.fromtimestamp(epoch, timezone.utc).isoformat(timespec="seconds")
    except (ValueError, OverflowError, OSError, TypeError):
        return None


def get_uptime_info():
    contents = read_text("/proc/uptime")
    uptime = None
    if contents:
        try:
            candidate = float(contents.split()[0])
            if math.isfinite(candidate) and candidate >= 0:
                uptime = candidate
        except (ValueError, IndexError):
            pass

    boot_epoch = None
    for line in (read_text("/proc/stat") or "").splitlines():
        fields = line.split()
        if len(fields) == 2 and fields[0] == "btime":
            try:
                candidate = int(fields[1])
                if candidate >= 0:
                    boot_epoch = candidate
            except ValueError:
                pass
            break
    return {
        "uptime_seconds": uptime,
        "boot_time_epoch": boot_epoch,
        "boot_time_utc": utc_timestamp(boot_epoch),
    }


def unescape_mount(value):
    """Decode mountinfo octal escapes in a single pass."""
    return MOUNT_ESCAPE.sub(lambda match: chr(int(match.group(1), 8)), value)


def parse_mountinfo(text):
    """Parse the mountinfo fields needed for filesystem inventory."""
    mounts = {}
    if not text:
        return []
    for line in text.splitlines():
        before, sep, after = line.partition(" - ")
        left, right = before.split(), after.split()
        if not sep or len(left) < 6 or len(right) < 3:
            continue
        mountpoint = unescape_mount(left[4])
        if not mountpoint.startswith("/"):
            continue
        # A mountpoint can appear multiple times due to stacked mounts.
        mounts[mountpoint] = {
            "mountpoint": mountpoint,
            "source": unescape_mount(right[1]),
            "filesystem": right[0],
            "device": left[2],
            "read_only": "ro" in left[5].split(","),
        }
    return list(mounts.values())


def filesystem_capacity(stats):
    """Calculate df-style capacity, distinguishing free and available bytes."""
    size = stats.f_frsize or stats.f_bsize
    total = stats.f_blocks * size
    free = stats.f_bfree * size
    available = max(0, stats.f_bavail * size)
    if size <= 0 or total < 0 or free < 0 or free > total:
        raise ValueError("invalid filesystem capacity counters")
    used = total - free
    denom = used + available
    return {
        "total_bytes": total,
        "used_bytes": used,
        "free_bytes": free,
        "available_bytes": available,
        "used_percent": round(100 * used / denom, 1) if denom else None,
    }


def get_filesystems():
    contents = read_text("/proc/self/mountinfo")
    if contents is None:
        return None
    records = []
    for mount in parse_mountinfo(contents):
        fs_type = mount["filesystem"]
        path = mount["mountpoint"]
        # Root can be tmpfs in a live/container environment.
        if fs_type not in LOCAL_FILESYSTEMS and not (path == "/" and fs_type == "tmpfs"):
            continue
        record = dict(mount)
        try:
            record["capacity"] = filesystem_capacity(os.statvfs(path))
            record["error"] = None
        except (OSError, ValueError) as error:
            record["capacity"] = None
            record["error"] = str(error)
        records.append(record)
    return sorted(records, key=lambda mount: mount["mountpoint"])


def get_selinux_info():
    enforce = read_text("/sys/fs/selinux/enforce")
    if enforce is not None:
        value = enforce.strip()
        if value in ("0", "1"):
            return {"status": "enforcing" if value == "1" else "permissive",
                    "source": "selinuxfs"}
    result = run_probe("getenforce")
    if result is not None and result.returncode == 0:
        value = result.stdout.strip().lower()
        if value in {"enforcing", "permissive", "disabled"}:
            return {"status": value, "source": "getenforce"}
    # Not seeing the selinuxfs mount or command is not proof SELinux is disabled.
    return {"status": "unknown", "source": None}


def collect_inventory(sections=None, include_hostname=True):
    """Build the selected report; unavailable individual fields remain null."""
    if sections is None:
        sections = SECTIONS
    collectors = {
        "system": lambda: get_system_info(include_hostname),
        "cpu": get_cpu_info,
        "memory": get_memory_info,
        "uptime": get_uptime_info,
        "filesystems": get_filesystems,
        "security": lambda: {"selinux": get_selinux_info()},
    }
    inventory = {
        "version": VERSION,
        "collected_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    for section in SECTIONS:
        if section in sections:
            inventory[section] = collectors[section]()
    return inventory


def format_bytes(value):
    if value is None:
        return "N/A"
    units = ("B", "KiB", "MiB", "GiB", "TiB", "PiB", "EiB")
    if value < 1024:
        return f"{value} B"
    scaled = float(value)
    index = 0
    while scaled >= 1024 and index < len(units) - 1:
        scaled /= 1024
        index += 1
    return f"{scaled:.1f} {units[index]}"


def format_duration(seconds):
    if seconds is None:
        return "N/A"
    days, rest = divmod(int(seconds), 86400)
    hours, rest = divmod(rest, 3600)
    minutes, seconds = divmod(rest, 60)
    return f"{days}d {hours:02}h {minutes:02}m {seconds:02}s"


def display(value):
    """Avoid raw terminal escape/control characters in text reports."""
    if value is None or value == "":
        return "N/A"
    return "".join(char if char.isprintable() else " " for char in str(value))


def print_inventory(inventory, out=None):
    """Render a concise, terminal-friendly report."""
    if out is None:
        out = sys.stdout

    def heading(title):
        print(f"\n{title}", file=out)
        print("-" * len(title), file=out)

    def field(label, value):
        print(f"{label:<24} {display(value)}", file=out)

    print(f"Linux System Inventory {VERSION}", file=out)
    field("Collected (UTC):", inventory["collected_at_utc"])

    if "system" in inventory:
        data = inventory["system"]
        distro = data["distribution"]
        virt = data["virtualization"]
        heading("System")
        field("Distribution:", distro["pretty_name"] or distro["name"])
        field("Distribution ID:", distro["id"])
        field("Version:", distro["version_id"])
        field("Hostname:", data["hostname"])
        field("Kernel release:", data["kernel_release"])
        field("Kernel version:", data["kernel_version"])
        field("Architecture:", data["architecture"])
        field("Virtual machine:", virt["vm"])
        field("Container:", virt["container"])

    if "cpu" in inventory:
        data = inventory["cpu"]
        heading("CPU")
        field("Model:", ", ".join(data["models"]) or None)
        field("Logical CPUs online:", data["logical_online"])
        field("Logical CPUs visible:", data["logical_visible_in_cpuinfo"])
        field("CPU affinity count:", data["logical_available_by_affinity"])
        field("Sockets visible:", data["sockets_visible"])
        field("Physical cores visible:", data["physical_cores_visible"])

    if "memory" in inventory:
        data = inventory["memory"]
        heading("Memory")
        fields = (
            ("RAM total:", "ram_total_bytes"),
            ("RAM available:", "ram_available_bytes"),
            ("RAM used (estimate):", "ram_used_estimate_bytes"),
            ("RAM free:", "ram_free_bytes"),
            ("Swap total:", "swap_total_bytes"),
            ("Swap used:", "swap_used_bytes"),
            ("Swap free:", "swap_free_bytes"),
        )
        for label, key in fields:
            field(label, format_bytes(data[key]))

    if "uptime" in inventory:
        data = inventory["uptime"]
        heading("Uptime")
        field("Uptime:", format_duration(data["uptime_seconds"]))
        field("Boot time (UTC):", data["boot_time_utc"])

    if "filesystems" in inventory:
        heading("Filesystems")
        mounts = inventory["filesystems"]
        if mounts is None:
            print("Mount information unavailable.", file=out)
        elif not mounts:
            print("No supported local filesystems found.", file=out)
        else:
            for mount in mounts:
                capacity = mount["capacity"]
                access = "ro" if mount["read_only"] else "rw"
                print(f"{display(mount['mountpoint'])} "
                      f"({display(mount['filesystem'])}, {access})", file=out)
                field("  Source:", mount["source"])
                if capacity is None:
                    field("  Unavailable:", mount["error"])
                    continue
                percent = capacity["used_percent"]
                field("  Total:", format_bytes(capacity["total_bytes"]))
                field("  Used:", format_bytes(capacity["used_bytes"]))
                field("  Available:", format_bytes(capacity["available_bytes"]))
                field("  Utilization:", f"{percent:.1f}%" if percent is not None else None)

    if "security" in inventory:
        heading("Security")
        field("SELinux:", inventory["security"]["selinux"]["status"])
        field("Detection source:", inventory["security"]["selinux"]["source"])


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="Read-only Linux system inventory; text or JSON.",
    )
    parser.add_argument("--version", action="version", version=f"sys_info_lnx {VERSION}")
    parser.add_argument("--json", action="store_true", help="emit structured JSON")
    parser.add_argument("--section", action="append", choices=SECTIONS,
                        help="report only this section (repeatable)")
    parser.add_argument("--no-hostname", action="store_true",
                        help="omit the hostname value from the report")
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    if platform.system() != "Linux":
        print("error: sys_info_lnx requires Linux.", file=sys.stderr)
        return 1
    try:
        inventory = collect_inventory(args.section, not args.no_hostname)
        if args.json:
            print(json.dumps(inventory, indent=2, allow_nan=False))
        else:
            print_inventory(inventory)
        return 0
    except BrokenPipeError:
        # A consumer such as head closed the output pipe.
        return 0
    except KeyboardInterrupt:
        print("Interrupted.", file=sys.stderr)
        return 130
    except OSError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
