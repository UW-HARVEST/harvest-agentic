"""Child processes of the tool. Every one runs under supervise.py, so that stopping the tool,
or the end of a test, leaves no process behind."""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
from pathlib import Path
from typing import Optional

SUPERVISOR = [sys.executable, "-I", "-S", str(Path(__file__).resolve().parent / "supervise.py")]

_lock = threading.Lock()
_running = set()
_stopping = False


class Stopping(Exception):
    """The tool is being stopped; no new process may start."""


def run(cmd: list, *, timeout: Optional[float] = None, limit_as: Optional[int] = None,
        **popen) -> tuple:
    """Run cmd to its end, including every process it starts. Returns (exit status as
    subprocess gives it, whether the timeout ended it)."""
    prefix = SUPERVISOR + (["--limit-as", str(limit_as)] if limit_as else []) + ["--"]
    popen.setdefault("stdin", subprocess.DEVNULL)
    with _lock:
        if _stopping:
            raise Stopping()
        # A session of its own: Ctrl+C in the terminal reaches only the tool, which then
        # stops its children in order.
        proc = subprocess.Popen(prefix + [str(c) for c in cmd], start_new_session=True, **popen)
        _running.add(proc)
    timed_out = False
    try:
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            proc.terminate()
            proc.wait()
    except BaseException:
        proc.terminate()
        proc.wait()
        raise
    finally:
        with _lock:
            _running.discard(proc)
    return proc.returncode, timed_out


def stop_all() -> None:
    """Refuse new processes, stop the running ones, and wait until all have exited."""
    global _stopping
    with _lock:
        _stopping = True
        running = list(_running)
    for proc in running:
        proc.terminate()
    for proc in running:
        proc.wait()


def allow() -> None:
    """Let processes start again after stop_all."""
    global _stopping
    with _lock:
        _stopping = False


def users_of(directory: Path) -> list:
    """Process ids that have a file of the directory mapped or open."""
    prefix = str(directory.resolve()) + "/"
    found = []
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        try:
            with open("/proc/%s/maps" % name, errors="replace") as f:
                used = any(prefix in line for line in f)
            if not used:
                fds = "/proc/%s/fd" % name
                used = any(os.readlink("%s/%s" % (fds, fd)).startswith(prefix)
                           for fd in os.listdir(fds))
        except OSError:
            continue  # another user's process, or it ended
        if used:
            found.append(int(name))
    return found


def exit_on_sigterm() -> None:
    """SIGTERM ends the tool like Ctrl+C."""
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
