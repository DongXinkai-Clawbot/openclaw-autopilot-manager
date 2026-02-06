#!/usr/bin/env python3
"""openclaw-autopilot-manager

A small macOS-only helper CLI for an OpenClaw host. It manages a few launchd
LaunchAgents and prints quick status for OpenClaw gateway/dashboard.

Design goals:
- No external Python dependencies (stdlib only)
- Safe, read-first defaults (status/logs do not mutate)
- Best-effort behavior (queue stats are heuristic; environment differs)

"""

from __future__ import annotations

import argparse
import dataclasses
import glob
import json
import os
import re
import shlex
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Iterable, Optional


@dataclasses.dataclass(frozen=True)
class Service:
    label: str
    plist: Path
    stdout: Optional[Path] = None
    stderr: Optional[Path] = None


HOME = Path.home()
DEFAULT_SERVICES: list[Service] = [
    Service(
        label="ai.openclaw.autopilot",
        plist=HOME / "Library/LaunchAgents/ai.openclaw.autopilot.plist",
        stdout=HOME / ".openclaw/autopilot.launchd.out",
        stderr=HOME / ".openclaw/autopilot.launchd.err",
    ),
    Service(
        label="ai.openclaw.telegram-dispatcher",
        plist=HOME / "Library/LaunchAgents/ai.openclaw.telegram-dispatcher.plist",
        stdout=HOME / ".openclaw/telegram-dispatcher.launchd.out",
        stderr=HOME / ".openclaw/telegram-dispatcher.launchd.err",
    ),
    Service(
        label="ai.openclaw.cron-selfheal",
        plist=HOME / "Library/LaunchAgents/ai.openclaw.cron-selfheal.plist",
        stdout=HOME / ".openclaw/cron-selfheal.launchd.out",
        stderr=HOME / ".openclaw/cron-selfheal.launchd.err",
    ),
]


def eprint(*a: object) -> None:
    print(*a, file=sys.stderr)


def run(cmd: list[str], *, check: bool = False) -> subprocess.CompletedProcess[str]:
    """Run a command and return the CompletedProcess (text mode)."""
    return subprocess.run(cmd, text=True, capture_output=True, check=check)


def is_macos() -> bool:
    return sys.platform == "darwin"


def require_macos() -> None:
    if not is_macos():
        raise SystemExit("This tool is macOS-only (launchd).")


def uid() -> int:
    return os.getuid()


def launchctl_domain() -> str:
    return f"gui/{uid()}"


def launchctl_target(label: str) -> str:
    return f"{launchctl_domain()}/{label}"


_PRINT_PID_RE = re.compile(r"\bpid\s*=\s*(\d+)\b")
_PRINT_STATE_RE = re.compile(r"\bstate\s*=\s*([A-Za-z]+)\b")
_LAST_EXIT_RE = re.compile(r"\blast exit code\s*=\s*(-?\d+)\b")


@dataclasses.dataclass
class LaunchctlInfo:
    loaded: bool
    pid: Optional[int] = None
    state: Optional[str] = None
    last_exit_code: Optional[int] = None
    raw: str = ""


def launchctl_print(label: str) -> LaunchctlInfo:
    cp = run(["launchctl", "print", launchctl_target(label)])
    if cp.returncode != 0:
        return LaunchctlInfo(loaded=False, raw=(cp.stdout or "") + (cp.stderr or ""))

    text = cp.stdout or ""
    pid = None
    m = _PRINT_PID_RE.search(text)
    if m:
        pid = int(m.group(1))

    state = None
    m = _PRINT_STATE_RE.search(text)
    if m:
        state = m.group(1)

    last_exit = None
    m = _LAST_EXIT_RE.search(text)
    if m:
        last_exit = int(m.group(1))

    return LaunchctlInfo(loaded=True, pid=pid, state=state, last_exit_code=last_exit, raw=text)


def fmt_bool(b: bool) -> str:
    return "yes" if b else "no"


def human_time(ts: float) -> str:
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")


def pick_services(services: list[Service], names: list[str]) -> list[Service]:
    if not names or names == ["all"]:
        return services

    # Allow passing either full label or suffix (autopilot / telegram-dispatcher / cron-selfheal)
    out: list[Service] = []
    for name in names:
        matched = [s for s in services if s.label == name or s.label.endswith("." + name) or s.label.endswith("-" + name)]
        if not matched:
            raise SystemExit(f"Unknown service: {name}")
        out.extend(matched)

    # unique preserve order
    seen: set[str] = set()
    uniq: list[Service] = []
    for s in out:
        if s.label not in seen:
            uniq.append(s)
            seen.add(s.label)
    return uniq


def cmd_status(args: argparse.Namespace) -> int:
    require_macos()

    services = pick_services(DEFAULT_SERVICES, args.services)
    print(f"OpenClaw Autopilot Manager\nDomain: {launchctl_domain()}\n")

    for s in services:
        info = launchctl_print(s.label)
        print(f"[{s.label}]")
        print(f"  plist:   {s.plist}")
        print(f"  loaded: {fmt_bool(info.loaded)}")
        if info.loaded:
            print(f"  pid:    {info.pid if info.pid is not None else '-'}")
            print(f"  state:  {info.state or '-'}")
            if info.last_exit_code is not None:
                print(f"  last_exit_code: {info.last_exit_code}")
        if s.stdout and s.stdout.exists():
            st = s.stdout.stat()
            print(f"  stdout: {s.stdout} ({st.st_size} bytes, mtime {human_time(st.st_mtime)})")
        if s.stderr and s.stderr.exists():
            st = s.stderr.stat()
            print(f"  stderr: {s.stderr} ({st.st_size} bytes, mtime {human_time(st.st_mtime)})")
        print()

    if args.gateway:
        print("[openclaw gateway status]")
        cp = run(["openclaw", "gateway", "status"])
        sys.stdout.write(cp.stdout or "")
        if cp.returncode != 0:
            sys.stderr.write(cp.stderr or "")
            return cp.returncode

    return 0


def _bootstrap(plist: Path) -> subprocess.CompletedProcess[str]:
    return run(["launchctl", "bootstrap", launchctl_domain(), str(plist)])


def _bootout(label: str) -> subprocess.CompletedProcess[str]:
    return run(["launchctl", "bootout", launchctl_domain(), label])


def _kickstart(label: str) -> subprocess.CompletedProcess[str]:
    return run(["launchctl", "kickstart", "-k", launchctl_target(label)])


def cmd_start(args: argparse.Namespace) -> int:
    require_macos()
    services = pick_services(DEFAULT_SERVICES, args.services)

    rc = 0
    for s in services:
        info = launchctl_print(s.label)
        if info.loaded:
            cp = _kickstart(s.label)
            action = "kickstart"
        else:
            cp = _bootstrap(s.plist)
            action = "bootstrap"

        if args.verbose or cp.returncode != 0:
            print(f"{s.label}: {action} -> rc={cp.returncode}")
            if cp.stdout:
                print(cp.stdout.rstrip())
            if cp.stderr:
                eprint(cp.stderr.rstrip())
        rc = rc or cp.returncode

    return rc


def cmd_stop(args: argparse.Namespace) -> int:
    require_macos()
    services = pick_services(DEFAULT_SERVICES, args.services)

    rc = 0
    for s in services:
        cp = _bootout(s.label)
        if args.verbose or cp.returncode != 0:
            print(f"{s.label}: bootout -> rc={cp.returncode}")
            if cp.stdout:
                print(cp.stdout.rstrip())
            if cp.stderr:
                eprint(cp.stderr.rstrip())
        rc = rc or cp.returncode

    return rc


def cmd_reload(args: argparse.Namespace) -> int:
    require_macos()
    services = pick_services(DEFAULT_SERVICES, args.services)

    rc = 0
    for s in services:
        cp1 = _bootout(s.label)
        cp2 = _bootstrap(s.plist)
        if args.verbose or cp1.returncode != 0 or cp2.returncode != 0:
            print(f"{s.label}: reload")
            print(f"  bootout   rc={cp1.returncode}")
            if cp1.stderr:
                eprint(cp1.stderr.rstrip())
            print(f"  bootstrap rc={cp2.returncode}")
            if cp2.stderr:
                eprint(cp2.stderr.rstrip())
        rc = rc or cp1.returncode or cp2.returncode

    return rc


def _tail_file(path: Path, n: int) -> int:
    if not path.exists():
        eprint(f"Not found: {path}")
        return 2
    cp = run(["tail", "-n", str(n), str(path)])
    sys.stdout.write(cp.stdout or "")
    if cp.returncode != 0:
        sys.stderr.write(cp.stderr or "")
    return cp.returncode


def _gateway_log_path() -> Optional[Path]:
    cp = run(["openclaw", "gateway", "status"])
    text = (cp.stdout or "") + "\n" + (cp.stderr or "")
    m = re.search(r"^File logs:\s*(.+?)\s*$", text, flags=re.MULTILINE)
    if not m:
        return None
    return Path(m.group(1)).expanduser()


def cmd_logs(args: argparse.Namespace) -> int:
    require_macos()

    # "gateway" is special
    if args.services == ["gateway"]:
        p = _gateway_log_path()
        if not p:
            raise SystemExit("Could not determine gateway log path (openclaw gateway status).")
        return _tail_file(p, args.lines)

    services = pick_services(DEFAULT_SERVICES, args.services)
    rc = 0
    for s in services:
        print(f"==> {s.label} (stdout) <==")
        if s.stdout:
            rc = rc or _tail_file(s.stdout, args.lines)
        else:
            eprint("No stdout path configured")

        print()
        print(f"==> {s.label} (stderr) <==")
        if s.stderr:
            rc = rc or _tail_file(s.stderr, args.lines)
        else:
            eprint("No stderr path configured")
        print()

    return rc


def _extract_dashboard_url(text: str) -> Optional[str]:
    m = re.search(r"^Dashboard:\s*(https?://\S+)\s*$", text, flags=re.MULTILINE)
    if m:
        return m.group(1)
    return None


def cmd_dashboard(_: argparse.Namespace) -> int:
    cp = run(["openclaw", "gateway", "status"])
    text = (cp.stdout or "") + "\n" + (cp.stderr or "")
    url = _extract_dashboard_url(text)
    if url:
        print(url)
        return 0

    # Fallback default
    print("http://127.0.0.1:18789/")
    return 0


def _count_lines(path: Path) -> int:
    # Safe for moderate files; used for stats only.
    try:
        with path.open("rb") as f:
            return sum(1 for _ in f)
    except Exception:
        return -1


def cmd_queues(args: argparse.Namespace) -> int:
    """Best-effort queue stats.

    OpenClaw plugins vary; we heuristically search under ~/.openclaw for files
    that look like outbox/sent queues and report size + line counts.
    """

    base = HOME / ".openclaw"
    if not base.exists():
        raise SystemExit("~/.openclaw not found")

    patterns = [
        str(base / "**/*outbox*"),
        str(base / "**/*sent*"),
        str(base / "**/*queue*"),
    ]

    candidates: list[Path] = []
    for pat in patterns:
        for p in glob.glob(pat, recursive=True):
            pp = Path(p)
            if pp.is_file() and pp.stat().st_size >= 0:
                # avoid huge binaries
                if pp.suffix.lower() in {".json", ".jsonl", ".log", ".txt", ".sqlite", ".db"} or "outbox" in pp.name.lower() or "sent" in pp.name.lower():
                    candidates.append(pp)

    # De-dupe
    uniq: dict[str, Path] = {str(p): p for p in candidates}
    candidates = sorted(uniq.values(), key=lambda p: (str(p)))

    if args.limit:
        candidates = candidates[: args.limit]

    if not candidates:
        print("No obvious queue files found under ~/.openclaw (best-effort scan).")
        print("Tip: if you know the queue paths, open an issue/PR to add a detector.")
        return 0

    print(f"Queue-like files under {base} (best-effort):")
    for p in candidates:
        st = p.stat()
        lines = _count_lines(p) if st.st_size < 25_000_000 else -1
        line_info = f"{lines} lines" if lines >= 0 else "(line count skipped)"
        print(f"- {p} :: {st.st_size} bytes, mtime {human_time(st.st_mtime)}, {line_info}")

    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="ocam", description="Manage OpenClaw autopilot-related launchd jobs (macOS).")
    sub = p.add_subparsers(dest="cmd", required=True)

    ps = sub.add_parser("status", help="Show launchd status for services (and optionally gateway)")
    ps.add_argument("services", nargs="*", default=["all"], help="Service(s): all | autopilot | telegram-dispatcher | cron-selfheal | full label")
    ps.add_argument("--gateway", action="store_true", help="Also print `openclaw gateway status` output")
    ps.set_defaults(func=cmd_status)

    pl = sub.add_parser("logs", help="Tail launchd stdout/stderr logs for services (or gateway log)")
    pl.add_argument("services", nargs="*", default=["all"], help="Service(s): all | autopilot | telegram-dispatcher | cron-selfheal | gateway")
    pl.add_argument("-n", "--lines", type=int, default=80, help="Lines to tail")
    pl.set_defaults(func=cmd_logs)

    pstart = sub.add_parser("start", help="Start/kickstart services")
    pstart.add_argument("services", nargs="*", default=["all"], help="Service(s): all | autopilot | telegram-dispatcher | cron-selfheal")
    pstart.add_argument("-v", "--verbose", action="store_true")
    pstart.set_defaults(func=cmd_start)

    pstop = sub.add_parser("stop", help="Stop services (bootout)")
    pstop.add_argument("services", nargs="*", default=["all"], help="Service(s): all | autopilot | telegram-dispatcher | cron-selfheal")
    pstop.add_argument("-v", "--verbose", action="store_true")
    pstop.set_defaults(func=cmd_stop)

    pre = sub.add_parser("reload", help="Reload services (bootout + bootstrap)")
    pre.add_argument("services", nargs="*", default=["all"], help="Service(s): all | autopilot | telegram-dispatcher | cron-selfheal")
    pre.add_argument("-v", "--verbose", action="store_true")
    pre.set_defaults(func=cmd_reload)

    pd = sub.add_parser("dashboard", help="Print OpenClaw dashboard URL (from openclaw gateway status)")
    pd.set_defaults(func=cmd_dashboard)

    pq = sub.add_parser("queues", help="Show best-effort outbox/sent queue stats under ~/.openclaw")
    pq.add_argument("--limit", type=int, default=50, help="Limit number of files shown")
    pq.set_defaults(func=cmd_queues)

    return p


def main(argv: Optional[list[str]] = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)
    rc = int(args.func(args))
    raise SystemExit(rc)


if __name__ == "__main__":
    main()
