#!/usr/bin/env python3
"""Verify the running Caddy config matches the compiled repo config + policy.

Run on the edge host (uses the local Docker socket). Exits non-zero with a
diagnostic if the live admin config differs from the Caddyfile in this repo or
if the live config violates caddy-policy.json.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONTAINER = os.environ.get("EDGE_CADDY_CONTAINER", "edge-caddy-1")


def docker_exec(*args):
    return subprocess.run(
        ["docker", "exec", CONTAINER, *args],
        capture_output=True,
        text=True,
    )


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"))


def main():
    live = docker_exec("wget", "-qO-", "http://127.0.0.1:2019/config/")
    if live.returncode != 0:
        print(f"Caddy live config unavailable:\n{live.stderr.strip()}", file=sys.stderr)
        return 1
    try:
        live_cfg = json.loads(live.stdout)
    except json.JSONDecodeError as exc:
        print(f"Caddy live config is not valid JSON: {exc}", file=sys.stderr)
        return 1

    adapted = docker_exec("caddy", "adapt", "--config", "/etc/caddy/Caddyfile", "--adapter", "caddyfile")
    if adapted.returncode != 0:
        print(f"Caddyfile adapt failed:\n{adapted.stderr.strip()}", file=sys.stderr)
        return 1
    try:
        repo_cfg = json.loads(adapted.stdout)
    except json.JSONDecodeError as exc:
        print(f"adapted repo config is not valid JSON: {exc}", file=sys.stderr)
        return 1

    if canonical(live_cfg) != canonical(repo_cfg):
        print("Caddy live admin config differs from the compiled repo Caddyfile "
              "(reload failed, partial config, or drift from the repo).", file=sys.stderr)
        return 1

    policy = subprocess.run(
        [sys.executable, str(ROOT / "bin" / "caddy_policy.py"),
         "--compiled", "-", "--policy", str(ROOT / "caddy-policy.json")],
        input=live.stdout,
        capture_output=True,
        text=True,
    )
    if policy.returncode != 0:
        print("Caddy live config violates caddy-policy.json:", file=sys.stderr)
        if policy.stderr:
            print(policy.stderr.strip(), file=sys.stderr)
        if policy.stdout:
            print(policy.stdout.strip(), file=sys.stderr)
        return 1

    print("Caddy live config matches compiled repo config and policy")
    return 0


if __name__ == "__main__":
    sys.exit(main())
