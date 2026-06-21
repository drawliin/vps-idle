#!/usr/bin/env python3
"""Cross-platform launcher for resource_info.py.

This is the preferred entrypoint for manual and scheduled runs. It makes the
Python user scripts directory visible, installs requirements if speedtest-cli is
missing, then passes the resolved speedtest executable to resource_info.py.
"""

import os
import shutil
import subprocess
import sys
import sysconfig


def add_user_scripts_to_path():
    """Expose executables installed by `pip install --user` for this process."""

    installed = sysconfig.get_path("scripts", scheme="nt_user" if os.name == "nt" else "posix_user")
    os.environ["PATH"] = installed + os.pathsep + os.environ.get("PATH", "")


def install_requirements():
    """Install runtime dependencies into the current user's Python environment."""

    subprocess.check_call([sys.executable, "-m", "pip", "install", "--user", "-r", "requirements.txt"])


def speedtest_command():
    """Return a usable speedtest executable, installing requirements if needed."""

    command = shutil.which("speedtest-cli") or shutil.which("speedtest")
    if command:
        return command

    print("speedtest-cli not found; installing requirements with pip...")
    install_requirements()

    command = shutil.which("speedtest-cli") or shutil.which("speedtest")
    if not command:
        raise SystemExit("speedtest-cli installed, but its executable was not found.")
    return command


def main():
    """Run resource_info.py from this folder with dependencies prepared."""

    os.chdir(os.path.dirname(os.path.abspath(__file__)))
    add_user_scripts_to_path()
    command = speedtest_command()
    args = [sys.executable, "resource_info.py", "--speedtest-command", command, *sys.argv[1:]]
    raise SystemExit(subprocess.call(args))


if __name__ == "__main__":
    main()
