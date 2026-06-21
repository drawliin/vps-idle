#!/usr/bin/env python3
"""Install the project as a cron job or Windows Scheduled Task.

The schedule comes from [schedule].cron in config.toml. Linux receives the cron
expression directly. Windows supports the common cron shapes documented in the
README and converts them to schtasks arguments.
"""

import argparse
import os
import platform
import shlex
import subprocess
import sys
import tomllib


MARKER_PREFIX = "# vps-idle"
DEFAULT_CRON = "0 0 * * 0"


def script_dir():
    """Return the folder containing this script, used as the scheduled cwd."""

    return os.path.dirname(os.path.abspath(__file__))


def load_schedule_config(path):
    """Read [schedule].cron from TOML, using DEFAULT_CRON when missing."""

    if not os.path.exists(path):
        return DEFAULT_CRON
    with open(path, "rb") as f:
        data = tomllib.load(f)
    return data.get("schedule", {}).get("cron", DEFAULT_CRON)


def parse_cron(cron):
    """Split and minimally validate a 5-field cron expression."""

    fields = cron.split()
    if len(fields) != 5:
        raise ValueError("cron must have 5 fields: minute hour day month weekday")
    return fields


def linux_cron_line(directory, python_exe, cron, marker):
    """Build the exact crontab line that launches start.py from this folder."""

    parse_cron(cron)
    command = (
        f"cd {shlex.quote(directory)} && "
        f"{shlex.quote(python_exe)} start.py >> {shlex.quote(os.path.join(directory, 'vps-idle.log'))} 2>&1"
    )
    return f"{cron} {command} {marker}"


def install_linux(name, cron, dry_run):
    """Install or replace this project's marked crontab entry."""

    marker = f"{MARKER_PREFIX} {name}"
    line = linux_cron_line(script_dir(), sys.executable, cron, marker)

    if dry_run:
        print(line)
        return

    current = subprocess.run(["crontab", "-l"], capture_output=True, text=True)
    existing = [] if current.returncode else current.stdout.splitlines()
    kept = [item for item in existing if marker not in item]
    updated = "\n".join([*kept, line, ""])
    subprocess.run(["crontab", "-"], input=updated, text=True, check=True)
    print(f"Installed cron job for {name}: {line}")


def windows_task_command(directory, python_exe):
    """Build the command stored in Task Scheduler, including cwd and logging."""

    log = os.path.join(directory, "vps-idle.log")
    start_py = os.path.join(directory, "start.py")
    return f'cmd /c cd /d "{directory}" && "{python_exe}" "{start_py}" >> "{log}" 2>&1'


def cron_number(field, label, low, high):
    """Parse a numeric cron field for Windows schedule translation."""

    if not field.isdigit():
        raise ValueError(f"Windows schedule needs a numeric {label}, got {field!r}")
    value = int(field)
    if not low <= value <= high:
        raise ValueError(f"{label} must be between {low} and {high}")
    return value


def cron_weekday_name(value):
    """Map cron weekday number to schtasks weekday name."""

    names = ["SUN", "MON", "TUE", "WED", "THU", "FRI", "SAT"]
    return names[value % 7]


def windows_args_from_cron(name, cron, command):
    """Translate supported cron forms into schtasks /Create arguments."""

    minute, hour, day, month, weekday = parse_cron(cron)
    base = ["schtasks", "/Create", "/TN", name, "/TR", command, "/F"]

    if minute.startswith("*/") and hour == "*" and day == "*" and month == "*" and weekday == "*":
        every = cron_number(minute[2:], "minute interval", 1, 1439)
        return [*base, "/SC", "MINUTE", "/MO", str(every)]

    minute_value = cron_number(minute, "minute", 0, 59)
    hour_value = cron_number(hour, "hour", 0, 23)
    start_time = f"{hour_value:02d}:{minute_value:02d}"

    if day == "*" and month == "*" and weekday == "*":
        return [*base, "/SC", "DAILY", "/ST", start_time]

    if day == "*" and month == "*" and weekday != "*":
        weekday_value = cron_number(weekday, "weekday", 0, 7)
        return [*base, "/SC", "WEEKLY", "/D", cron_weekday_name(weekday_value), "/ST", start_time]

    if day != "*" and month == "*" and weekday == "*":
        day_value = cron_number(day, "day", 1, 31)
        return [*base, "/SC", "MONTHLY", "/D", str(day_value), "/ST", start_time]

    raise ValueError("Windows supports cron forms like '*/30 * * * *', '0 3 * * *', '0 3 * * 0', or '0 3 1 * *'")


def install_windows(name, cron, dry_run):
    """Install or replace the Windows Scheduled Task."""

    command = windows_task_command(script_dir(), sys.executable)
    args = windows_args_from_cron(name, cron, command)

    if dry_run:
        print(subprocess.list2cmdline(args))
        return

    subprocess.run(args, check=True)
    print(f"Installed scheduled task: {name}")


def main():
    """CLI entrypoint."""

    parser = argparse.ArgumentParser(description="Install a vps-idle schedule from config.toml.")
    parser.add_argument("--config", default="config.toml", help="Config file path, default: config.toml")
    parser.add_argument("--name", default="vps-idle", help="Cron/task name marker, default: vps-idle")
    parser.add_argument("--dry-run", action="store_true", help="Print the schedule command without installing it")
    args = parser.parse_args()

    cron = load_schedule_config(args.config)
    if platform.system() == "Windows":
        install_windows(args.name, cron, args.dry_run)
    else:
        install_linux(args.name, cron, args.dry_run)


if __name__ == "__main__":
    main()
