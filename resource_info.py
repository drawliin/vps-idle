#!/usr/bin/env python3
"""Measure local resource usage and optionally add temporary CPU/RAM/network load.

The script is intentionally one file: it is meant to be copied to a VPS with its
config and launched by start.py or a scheduler. Linux reads from /proc. Windows
uses native APIs via ctypes and PowerShell network counters.
"""

import argparse
import ctypes
import ctypes.wintypes
import math
import multiprocessing
import os
import shutil
import subprocess
import threading
import time
import tomllib


DEFAULT_CONFIG = {
    "interval": 1.0,
    "net_capacity_mbps": None,
    "fill": False,
    "fill_under": 20.0,
    "fill_target": 25.0,
    "fill_duration": 120.0,
    "network_fill": False,
    "network_method": "speedtest-cli",
    "speedtest_command": "speedtest-cli",
}


class MemoryStatus(ctypes.Structure):
    """Windows GlobalMemoryStatusEx layout used by ctypes."""

    _fields_ = [
        ("dwLength", ctypes.c_ulong),
        ("dwMemoryLoad", ctypes.c_ulong),
        ("ullTotalPhys", ctypes.c_ulonglong),
        ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong),
        ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong),
        ("ullAvailVirtual", ctypes.c_ulonglong),
        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


def filetime_to_int(filetime):
    """Convert a Windows FILETIME struct to the integer counter used in CPU math."""

    return (filetime.dwHighDateTime << 32) + filetime.dwLowDateTime


def read_cpu():
    """Return cumulative CPU time and idle time for the current OS."""

    if os.name == "nt":
        idle = ctypes.wintypes.FILETIME()
        kernel = ctypes.wintypes.FILETIME()
        user = ctypes.wintypes.FILETIME()
        if not ctypes.windll.kernel32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
            raise OSError("GetSystemTimes failed")
        return filetime_to_int(kernel) + filetime_to_int(user), filetime_to_int(idle)

    with open("/proc/stat", encoding="utf-8") as f:
        fields = f.readline().split()[1:]
    values = [int(x) for x in fields]
    idle = values[3] + values[4]
    return sum(values), idle


def cpu_percent_from_samples(first, second):
    """Calculate CPU busy percent from two cumulative CPU samples."""

    total1, idle1 = first
    total2, idle2 = second
    total = total2 - total1
    idle = idle2 - idle1
    return 0.0 if total <= 0 else (total - idle) / total * 100


def ram_info():
    """Return total and available physical memory in bytes."""

    if os.name == "nt":
        status = MemoryStatus()
        status.dwLength = ctypes.sizeof(status)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            raise OSError("GlobalMemoryStatusEx failed")
        return status.ullTotalPhys, status.ullAvailPhys

    values = {}
    with open("/proc/meminfo", encoding="utf-8") as f:
        for line in f:
            key, value = line.split(":", 1)
            values[key] = int(value.split()[0])
    total = values["MemTotal"] * 1024
    available = values.get("MemAvailable", values.get("MemFree", 0))
    return total, available * 1024


def ram_percent():
    """Return currently used RAM percent."""

    total, available = ram_info()
    return (total - available) / total * 100


def read_network():
    """Return cumulative received+sent bytes for non-loopback network adapters."""

    if os.name == "nt":
        # ponytail: this depends on built-in Windows PowerShell cmdlets; upgrade to IP Helper API if that is too slow.
        command = (
            "(Get-NetAdapterStatistics | Measure-Object ReceivedBytes -Sum).Sum; "
            "(Get-NetAdapterStatistics | Measure-Object SentBytes -Sum).Sum"
        )
        result = subprocess.run(
            ["powershell", "-NoProfile", "-Command", command],
            check=True,
            capture_output=True,
            text=True,
        )
        return sum(int(float(line)) for line in result.stdout.splitlines() if line.strip())

    total = 0
    with open("/proc/net/dev", encoding="utf-8") as f:
        for line in f.readlines()[2:]:
            name, data = line.split(":", 1)
            if name.strip() == "lo":
                continue
            fields = data.split()
            total += int(fields[0]) + int(fields[8])
    return total


def network_usage_from_samples(first, second, interval, capacity_mbps):
    """Convert byte-counter samples into Mbps and optional capacity percent."""

    bytes_per_second = (second - first) / interval
    mbps = bytes_per_second * 8 / 1_000_000
    percent = None if capacity_mbps is None else mbps / capacity_mbps * 100
    return mbps, percent


def load_config(path):
    """Load TOML config, falling back to DEFAULT_CONFIG for missing keys."""

    config = DEFAULT_CONFIG.copy()
    if not os.path.exists(path):
        return config

    with open(path, "rb") as f:
        data = tomllib.load(f)

    config["interval"] = data.get("interval", config["interval"])
    config["net_capacity_mbps"] = data.get("net_capacity_mbps", config["net_capacity_mbps"])

    fill = data.get("fill", {})
    config["fill"] = fill.get("enabled", config["fill"])
    config["fill_under"] = fill.get("under_percent", config["fill_under"])
    config["fill_target"] = fill.get("target_percent", config["fill_target"])
    config["fill_duration"] = fill.get("duration_seconds", config["fill_duration"])

    network_fill = data.get("network_fill", {})
    config["network_fill"] = network_fill.get("enabled", config["network_fill"])
    config["network_method"] = network_fill.get("method", config["network_method"])
    config["speedtest_command"] = network_fill.get("command", config["speedtest_command"])
    return config


def apply_flag_overrides(config, args):
    """Apply non-empty CLI values over config file values."""

    for name in DEFAULT_CONFIG:
        value = getattr(args, name, None)
        if value is not None:
            config[name] = value
    return argparse.Namespace(**config)


def cpu_burn_worker(duty_cycle, stop_at):
    # ponytail: simple duty-cycle loop; upgrade to a feedback controller if you need tight CPU calibration.
    cycle = 0.1
    busy_for = cycle * duty_cycle
    try:
        while time.monotonic() < stop_at:
            start = time.monotonic()
            while time.monotonic() - start < busy_for:
                pass
            time.sleep(cycle - busy_for)
    except KeyboardInterrupt:
        return


def start_cpu_fill(current_percent, target_percent, duration):
    """Start enough CPU workers to approximate the requested target usage."""

    cpus = os.cpu_count() or 1
    needed_cores = max(0.0, (target_percent - current_percent) / 100 * cpus)
    workers = min(cpus, math.ceil(needed_cores))
    if workers == 0:
        return []
    duty_cycle = min(1.0, needed_cores / workers)
    stop_at = time.monotonic() + duration
    processes = [multiprocessing.Process(target=cpu_burn_worker, args=(duty_cycle, stop_at)) for _ in range(workers)]
    for process in processes:
        process.start()
    return processes


def speedtest_worker(command, stop_at, errors):
    """Repeat speedtest-cli runs until the fill window ends."""

    try:
        while time.monotonic() < stop_at:
            remaining = max(1, int(stop_at - time.monotonic()))
            subprocess.run([command, "--simple"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=remaining)
    except subprocess.TimeoutExpired:
        return
    except Exception as error:
        errors.append(error)


def start_network_fill(args):
    """Start speedtest-cli in a thread so CPU/RAM cleanup stays in this process."""

    stop_at = time.monotonic() + args.fill_duration
    errors = []
    target = speedtest_worker
    worker_args = (args.speedtest_command, stop_at, errors)
    thread = threading.Thread(target=target, args=worker_args, daemon=True)
    thread.start()
    return thread, errors


def allocate_ram_fill(target_percent):
    """Allocate enough memory to bring RAM usage up to target_percent."""

    total, available = ram_info()
    used = total - available
    wanted = int(total * target_percent / 100) - used
    return bytearray(max(0, wanted))


def fill_resources(cpu, ram, args):
    """Start requested fillers, hold them for the configured duration, then clean up."""

    cpu_processes = start_cpu_fill(cpu, args.fill_target, args.fill_duration) if args.fill and cpu < args.fill_under else []
    network = start_network_fill(args) if args.network_fill else None
    ram_block = allocate_ram_fill(args.fill_target) if args.fill and ram < args.fill_under else bytearray()
    try:
        if cpu_processes or ram_block or network:
            print(f"Filling resources for {args.fill_duration:.1f}s...")
            time.sleep(args.fill_duration)
    except KeyboardInterrupt:
        print("Interrupted; cleaning up...")
    finally:
        del ram_block
        for process in cpu_processes:
            if process.is_alive():
                process.terminate()
            process.join()
        if network:
            network_thread, network_errors = network
            network_thread.join(timeout=11)
            if network_errors:
                print(f"Network fill stopped: {network_errors[0]}")


def self_test():
    """Small dependency-free checks for the calculations and config fallback."""

    assert cpu_percent_from_samples((100, 20), (200, 60)) == 60.0
    mbps, percent = network_usage_from_samples(0, 125_000, 1, 10)
    assert mbps == 1.0
    assert percent == 10.0
    assert load_config("missing-config.toml") == DEFAULT_CONFIG
    assert len(allocate_ram_fill(0)) == 0


def main():
    """CLI entrypoint."""

    parser = argparse.ArgumentParser(description="Print CPU, RAM, and network usage.")
    parser.add_argument("--config", default="config.toml", help="Config file path, default: config.toml")
    parser.add_argument("--interval", type=float, help="Override config sample seconds")
    parser.add_argument("--net-capacity-mbps", type=float, help="Override config network capacity")
    parser.add_argument("--fill", action=argparse.BooleanOptionalAction, default=None, help="Override config fill enabled")
    parser.add_argument(
        "--network-fill",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Override config network fill enabled",
    )
    parser.add_argument("--fill-under", type=float, help="Override config fill threshold percent")
    parser.add_argument("--fill-target", type=float, help="Override config fill target percent")
    parser.add_argument("--fill-duration", type=float, help="Override config fill runtime seconds")
    parser.add_argument("--speedtest-command", help=argparse.SUPPRESS)
    parser.add_argument("--self-test", action="store_true", help="Run basic calculation checks")
    cli_args = parser.parse_args()

    if cli_args.self_test:
        self_test()
        return

    args = apply_flag_overrides(load_config(cli_args.config), cli_args)

    if args.interval <= 0:
        parser.error("--interval must be greater than 0")
    if args.net_capacity_mbps is not None and args.net_capacity_mbps <= 0:
        parser.error("--net-capacity-mbps must be greater than 0")
    if args.fill_under < 0 or args.fill_target < 0 or args.fill_target > 100:
        parser.error("--fill-under and --fill-target must be valid percentages")
    if args.fill_target < args.fill_under:
        parser.error("--fill-target must be greater than or equal to --fill-under")
    if args.fill_duration <= 0:
        parser.error("--fill-duration must be greater than 0")
    if args.network_method != "speedtest-cli":
        parser.error("[network_fill].method must be 'speedtest-cli'")
    if args.network_fill and not shutil.which(args.speedtest_command):
        parser.error(f"'{args.speedtest_command}' was not found. Run 'python start.py' to install requirements.")

    cpu_start = read_cpu()
    net_start = read_network()
    time.sleep(args.interval)
    cpu_end = read_cpu()
    net_end = read_network()

    cpu = cpu_percent_from_samples(cpu_start, cpu_end)
    ram = ram_percent()
    net_mbps, net_percent = network_usage_from_samples(net_start, net_end, args.interval, args.net_capacity_mbps)

    print(f"CPU used: {cpu:.1f}%")
    print(f"RAM used: {ram:.1f}%")
    print(f"Network used: {net_mbps:.3f} Mbps" + ("" if net_percent is None else f" ({net_percent:.1f}%)"))

    if args.fill or args.network_fill:
        fill_resources(cpu, ram, args)


if __name__ == "__main__":
    main()
