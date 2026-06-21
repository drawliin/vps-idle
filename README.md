# VPS Idle Resource Filler

Reports CPU, RAM, and network usage, then optionally adds temporary load. The script works on Linux and Windows.

Network load uses `speedtest-cli` from `requirements.txt`. It is useful for creating real traffic, but it does not throttle to an exact percentage.

## Files

- `resource_info.py`: reads usage and runs CPU/RAM/network fillers.
- `config.toml`: runtime and schedule settings.
- `start.py`: cross-platform launcher; installs requirements if needed.
- `start.sh`: Linux shell wrapper for `start.py`.
- `schedule.py`: installs a cron or Task Scheduler entry from `config.toml`.
- `requirements.txt`: Python dependencies.

## Run

Cross-platform:

```bash
python start.py
```

Linux shell wrapper:

```bash
chmod +x start.sh
./start.sh
```

Run without fillers:

```bash
python start.py --no-fill --no-network-fill
```

Run checks:

```bash
python resource_info.py --self-test
python schedule.py --dry-run
```

## Config

`config.toml` is the only file you normally edit.

Behavior rule:

- CPU/RAM fill runs only when current CPU or RAM usage is below `under_percent`.
- Network fill ignores `under_percent`; when enabled, it runs every script run.

```toml
interval = 1.0
net_capacity_mbps = 4000.0
```

- `interval`: seconds used to sample usage before printing.
- `net_capacity_mbps`: connection capacity used for network percent. For 4 Gbps, use `4000.0`; 10% is `400 Mbps`.

```toml
[fill]
enabled = true
under_percent = 20.0
target_percent = 50.0
duration_seconds = 300.0
```

- `enabled`: enables CPU/RAM fill.
- `under_percent`: CPU/RAM fill only starts below this usage.
- `target_percent`: CPU/RAM target.
- `duration_seconds`: how long fillers run before cleanup and exit.

RAM fill allocates the actual memory needed to reach `target_percent`.

```toml
[network_fill]
enabled = true
method = "speedtest-cli"
command = "speedtest-cli"
```

- `enabled`: runs network fill every script run.
- `method`: must be `speedtest-cli`.
- `command`: executable name or path.

`speedtest-cli` can use much more than 10% while active. The script reports percent using `net_capacity_mbps`; it does not shape bandwidth.

## Schedule

Set a standard 5-field cron expression:

```toml
[schedule]
cron = "0 0 * * 0"
```

Format:

```text
minute hour day month weekday
```

Examples:

```toml
cron = "0 0 * * 0"      # every Sunday at midnight
cron = "0 3 * * *"      # every day at 03:00
cron = "*/30 * * * *"   # every 30 minutes
cron = "0 3 1 * *"      # first day of each month at 03:00
```

Install:

```bash
python schedule.py
```

Preview:

```bash
python schedule.py --dry-run
```

Linux installs the cron expression directly. Windows translates common cron forms to Task Scheduler:

- `*/N * * * *`
- `M H * * *`
- `M H * * W`
- `M H D * *`

The scheduled command uses the folder containing these scripts as the working directory, so `config.toml`, `requirements.txt`, and `start.py` resolve correctly.

## Cleanup

After `duration_seconds`, the script stops CPU workers, releases RAM, waits briefly for network fill, and exits. Ctrl+C runs the same cleanup path.

Output is appended to `vps-idle.log` when installed through `schedule.py`.
