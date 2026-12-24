#!/usr/bin/env python3
"""Alert drill: causes a real failure and checks that the alert fires, reaches Alertmanager and turns off.

    python alert_drill.py --alert CheckoutAllFailing \\
        --inject "docker compose stop payments" --restore "docker compose start payments"        # dry-run: only checks
    python alert_drill.py ... --alertmanager http://localhost:9093 --apply                       # really injects

Without --apply nothing is injected: it checks that the alert exists in Prometheus, that its rule evaluates without
errors and that it is not already firing. With --apply: inject → wait for "firing" → wait for Alertmanager → restore →
wait for the alert to turn off. --restore always runs, even on error, timeout or Ctrl+C.

Only for a local or test environment: Prometheus and Alertmanager must be on this machine, unless --allow-shared is given
(ask the owner of the environment first; never production). --inject and --restore run in the shell, as written.
Exit code: 0 the drill passed · 1 it failed · 2 it could not start. References: references/critical-journeys.md
"""
from __future__ import annotations

import argparse
import json
import signal
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from typing import Any, Callable, List, Optional

LOCAL = {"localhost", "127.0.0.1", "::1"}


class DrillError(Exception):
    """The drill cannot start: nothing was injected."""


def get(base: str, path: str) -> Any:
    with urllib.request.urlopen(base.rstrip("/") + path, timeout=10) as resp:
        return json.load(resp)


def find_rule(prometheus: str, alert: str) -> dict:
    groups = get(prometheus, "/api/v1/rules?type=alert")["data"]["groups"]
    found = [r for g in groups for r in g["rules"] if r.get("name") == alert]
    if not found:
        raise DrillError(f"{alert} is not loaded in {prometheus}; check rule_files and reload")
    if found[0].get("health") == "err":
        raise DrillError(f"the rule {alert} does not evaluate: {found[0].get('lastError')}")
    return found[0]


def is_firing(prometheus: str, alert: str) -> bool:
    alerts = get(prometheus, "/api/v1/alerts")["data"]["alerts"]
    return any(a["labels"].get("alertname") == alert and a["state"] == "firing" for a in alerts)


def receivers(alertmanager: str, alert: str) -> List[str]:
    """Who Alertmanager routes the active alert to; empty when it did not arrive, is silenced or is inhibited."""
    query = urllib.parse.urlencode({"filter": f'alertname="{alert}"', "silenced": "false", "inhibited": "false"})
    return sorted({r["name"] for a in get(alertmanager, f"/api/v2/alerts?{query}") for r in a["receivers"]})


def wait_for(check: Callable[[], Any], timeout: float, interval: float) -> Optional[float]:
    """Seconds until check() is true, or None on timeout. A failed read counts as 'not yet': the drill may cause it."""
    start = time.monotonic()
    while True:
        try:
            if check():
                return time.monotonic() - start
        except (OSError, ValueError, KeyError):
            pass
        if time.monotonic() - start >= timeout:
            return None
        time.sleep(interval)


def shell(command: str, timeout: float) -> bool:
    print(f"  $ {command}")
    try:
        return subprocess.run(command, shell=True, timeout=timeout).returncode == 0
    except subprocess.TimeoutExpired:
        print(f"  did not return within {timeout:.0f}s")
        return False


def drill(args: argparse.Namespace) -> bool:
    ok = True
    try:
        print("1. inject the failure")
        if not shell(args.inject, args.command_timeout):
            print("FAIL  the inject command failed; the result would mean nothing")
            return False
        took = wait_for(lambda: is_firing(args.prometheus, args.alert), args.timeout, args.interval)
        if took is None:
            print(f"FAIL  {args.alert} did not fire within {args.timeout:.0f}s: this failure would go unnoticed")
            return False
        print(f"PASS  fired after {took:.0f}s")
        if args.alertmanager:
            took = wait_for(lambda: receivers(args.alertmanager, args.alert), args.timeout, args.interval)
            if took is None:
                print("FAIL  Alertmanager did not receive it (or it is silenced or inhibited): nobody would be told")
                ok = False
            else:
                print(f"PASS  Alertmanager routes it to: {', '.join(receivers(args.alertmanager, args.alert))}")
        else:
            print("SKIP  notification not checked (no --alertmanager)")
    finally:
        print("2. restore")
        restored = shell(args.restore, args.command_timeout)
        if not restored:
            print("FAIL  THE RESTORE COMMAND FAILED: the failure may still be active; undo it by hand")
    if not restored:
        return False
    took = wait_for(lambda: not is_firing(args.prometheus, args.alert), args.timeout, args.interval)
    if took is None:
        print(f"FAIL  {args.alert} is still firing {args.timeout:.0f}s after the restore")
        return False
    print(f"PASS  turned off {took:.0f}s after the restore")
    return ok


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Causes a failure and checks that the alert fires, arrives and turns off.")
    ap.add_argument("--alert", required=True, help="alertname of the rule")
    ap.add_argument("--inject", required=True, help="command that causes the failure (must return)")
    ap.add_argument("--restore", required=True, help="command that undoes it; always runs")
    ap.add_argument("--prometheus", default="http://localhost:9090")
    ap.add_argument("--alertmanager", help="also checks that the alert arrives and to whom, e.g. http://localhost:9093")
    ap.add_argument("--timeout", type=float, default=1800, help="seconds for each wait; more than the rule's window + for")
    ap.add_argument("--interval", type=float, default=5, help="seconds between checks")
    ap.add_argument("--command-timeout", type=float, default=120, help="seconds for --inject and --restore to return")
    ap.add_argument("--apply", action="store_true", help="really inject; without it, only checks")
    ap.add_argument("--allow-shared", action="store_true", help="accept a Prometheus that is not on this machine")
    args = ap.parse_args(argv)

    try:
        for url in filter(None, (args.prometheus, args.alertmanager)):
            if urllib.parse.urlparse(url).hostname not in LOCAL and not args.allow_shared:
                raise DrillError(f"{url} is not on this machine; use --allow-shared only for a test environment, with its "
                                 "owner's OK")
        rule = find_rule(args.prometheus, args.alert)
        if is_firing(args.prometheus, args.alert):
            raise DrillError(f"{args.alert} is already firing: the drill would prove nothing. Fix that first")
        if args.alertmanager:
            get(args.alertmanager, "/api/v2/status")
    except (DrillError, OSError, ValueError, KeyError) as e:
        print(f"could not start: {e}", file=sys.stderr)
        return 2
    print(f"{args.alert}: rule loaded, not firing, for: {rule.get('duration', 0):.0f}s")
    if not args.apply:
        print(f"dry-run, nothing was injected. With --apply it would run:\n  $ {args.inject}\n  $ {args.restore}")
        return 0

    def stop(*_: Any) -> None:
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, stop)     # so that the restore also runs on kill
    try:
        ok = drill(args)
    except KeyboardInterrupt:
        print("interrupted; the restore command was run")
        ok = False
    print("drill passed" if ok else "drill FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
