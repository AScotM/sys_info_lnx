# sys_info_lnx

**Version 2.0.0** — a read-only Linux system inventory utility for servers,
virtual machines, workstations and container environments.

The original 2025 program reported basic `platform.uname()` fields and
prompted for an output format. This release adds actual Linux inventory
data and a non-interactive CLI suitable for scripts and automation.

## Requirements

- Linux
- Python 3.9 or later
- No third-party Python packages
- No root privileges required for normal operation

`systemd-detect-virt` and `getenforce` are optional commands. Missing
commands, restricted kernel interfaces or unavailable fields are handled
without inventing measurements.

## Run

```bash
python3 main.py
python3 main.py --version
python3 main.py --json
python3 main.py --section cpu
python3 main.py --section memory --section filesystems --json
python3 main.py --json --no-hostname > inventory.json
```

All sections are collected by default. Repeat `--section` to choose
multiple sections. There is no interactive prompt.

## Sections

| Section | Contents |
| --- | --- |
| `system` | Distribution and release, kernel, architecture, hostname, VM and container detection |
| `cpu` | CPU models, logical processor count, CPU affinity, visible socket/core topology |
| `memory` | RAM total, free and available; estimated used RAM; swap total, free and used |
| `uptime` | System uptime, kernel-reported boot time in UTC and Unix seconds |
| `filesystems` | Supported local mounted filesystems, source, type, access mode, capacity and utilization |
| `security` | Current SELinux status and detection source |

## CLI options

| Option | Description |
| --- | --- |
| `--json` | Emit a structured JSON report on stdout |
| `--section SECTION` | Restrict collection to this section; may be repeated |
| `--no-hostname` | Suppress the hostname value (not complete anonymization) |
| `--version` | Show program version |
| `--help` | Show command usage |

Exit codes: 0 for success, 1 for an execution error, 2 for invalid
arguments, and 130 for an interrupted collection.

## Data sources and interpretation

- Distribution identification reads `/etc/os-release` or
  `/usr/lib/os-release`; it does not execute or source the file.
- CPU details come from `/proc/cpuinfo`, Python's CPU count and
  process CPU affinity. Physical topology is reported only when complete
  socket and core identifiers exist in the observed processor records.
  Some architectures or VMs cannot expose this topology.
- RAM and swap data come from `/proc/meminfo`. The RAM used estimate is
  total minus available, not total minus free. Binary byte conversion uses
  1024 bytes per kernel-reported kB.
- Uptime and boot time are collected from `/proc/uptime` and `/proc/stat`.
- VM and container detection use separate `systemd-detect-virt` probes.
  `none` is a negative detection, not a guarantee of bare-metal operation.
- Filesystems are discovered in the current mount namespace using
  `/proc/self/mountinfo`. Capacity comes from `os.statvfs()`, not
  parsing localized `df` output. The utilization denominator is used
  bytes plus bytes available to an unprivileged user, as with df.
- Filesystem collection covers selected common local filesystems and an
  overlay or tmpfs root. NFS, SMB, autofs, arbitrary FUSE types and most
  pseudo-filesystems are deliberately excluded. Bind mounts and multiple
  mounts can share storage; per-mount capacities are not summed. A stale
  or stalled kernel filesystem may delay `statvfs()`.
- SELinux status is read first from `/sys/fs/selinux/enforce`, then
  optionally from `getenforce`. Absence of either source is reported
  as unknown, not disabled.

In a VM or container the results describe the kernel and interfaces visible
to the invoking process. CPU affinity does not describe CPU quota;
`/proc/meminfo` is not a guaranteed cgroup memory-limit measurement.
Optional probes each have a three-second timeout.

Text reports use IEC units (KiB, MiB, GiB). JSON contains byte counts as
integers, uptime in seconds and UTC ISO-8601 timestamps. Missing numeric
and string values are represented by JSON null; a real zero is retained.

The utility performs no privileged configuration changes, package
installation, network requests or background monitoring.

## Install (optional)

```bash
make check
sudo make install
sys_info_lnx --json
```

For installation under a different prefix:

```bash
make install PREFIX="$HOME/.local"
```

Remove a system-wide installation with `sudo make uninstall`.

## Testing

```bash
python3 -m unittest -v
make check
```

Unit tests use synthetic Linux data and mocked optional probes; they do
not require SELinux, systemd, particular hardware or root privileges.
Live execution can be checked directly on each target distribution.

## License

GNU General Public License, version 3. See [LICENSE](LICENSE).
