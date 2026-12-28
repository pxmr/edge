#!/usr/bin/env python3
"""Executable structural model for the edge architecture.

This is a finite-state audit model, not a replacement for the compiled Caddy
policy checker or the real-Caddy integration suite. It checks three areas that
are easy to break while still compiling/running:

1. Network/auth topology derived from compose files + caddy-policy.json:
   - only the proxy publishes host ports; no service uses host networking;
   - every repo-managed upstream resolves to a service on a network the proxy
     joins (plus the explicit edge-gateway exception for opencode);
   - the proxy's static edge IP exists and the host-gateway upstream is the
     gateway of that same subnet;
   - the Authelia upstream resolves on a proxy network;
   - every jail's log path belongs to an app-auth host in the manifest.

2. Fail2ban configuration + bounded state exploration:
   - every action hooks the forward chain as an nftables filter, drops both
     TCP and UDP (so Docker DNAT and HTTP/3 cannot bypass a ban), and uses a
     unique table per jail;
   - each jail has an existing filter with failregex, valid timings, and
     ignores loopback and the proxy's edge IP;
   - exhaustive reachable-state exploration for the configured
     maxretry/findtime/bantime proves bans only trigger at the threshold,
     last bantime, and expire; witness runs cover below-threshold, threshold,
     spaced attacks and expiry.

3. Deploy state machine + script contract:
   - bin/deploy.sh must keep its lock, dirty-tree refusal, validate-before-apply
     ordering, and rollback on both validation and apply failure;
   - exhaustive nondeterministic outcomes of validate/apply/rollback/smoke/
     health never leave an unvalidated config live, and any failure leaves the
     work tree back at the previous commit. Smoke/health failures warn only.

Requires PyYAML (`python3-yaml` / `pyyaml`) for compose parsing.
"""

from __future__ import annotations

import ipaddress
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

try:
    import yaml
except ImportError:  # pragma: no cover - environment guard
    print("Architecture model FAILED: python package pyyaml is required", file=sys.stderr)
    sys.exit(2)

ROOT = Path(__file__).resolve().parent.parent
POLICY = ROOT / "caddy-policy.json"
EDGE_COMPOSE = ROOT / "compose.yaml"
FAIL2BAN = ROOT / "host" / "fail2ban"
DEPLOY_SH = ROOT / "bin" / "deploy.sh"

class _OverrideValue:
    def __init__(self, value):
        self.value = value

class _ResetValue:
    pass

class _ComposeLoader(yaml.SafeLoader):
    pass

def _construct_override(loader, node):
    if isinstance(node, yaml.MappingNode):
        value = loader.construct_mapping(node, deep=True)
    elif isinstance(node, yaml.SequenceNode):
        value = loader.construct_sequence(node, deep=True)
    else:
        value = loader.construct_scalar(node)
    return _OverrideValue(value)

def _construct_reset(loader, node):
    if isinstance(node, yaml.MappingNode):
        loader.construct_mapping(node, deep=True)
    elif isinstance(node, yaml.SequenceNode):
        loader.construct_sequence(node, deep=True)
    else:
        loader.construct_scalar(node)
    return _ResetValue()

_ComposeLoader.add_constructor("!override", _construct_override)
_ComposeLoader.add_constructor("!reset", _construct_reset)

def _plain(value):
    if isinstance(value, _OverrideValue):
        return _plain(value.value)
    if isinstance(value, _ResetValue):
        return None
    if isinstance(value, dict):
        return {key: _plain(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_plain(item) for item in value]
    return value

_MISSING = object()

def _merge_compose(base, override):
    """Merge one Compose override fragment into a base mapping."""
    if isinstance(override, _ResetValue):
        return _MISSING
    if isinstance(override, _OverrideValue):
        return _plain(override.value)
    if isinstance(override, dict):
        if not isinstance(base, dict):
            base = {}
        out = _plain(base)
        for key, value in override.items():
            if isinstance(value, _ResetValue):
                out.pop(key, None)
                continue
            if isinstance(value, _OverrideValue):
                out[key] = _plain(value.value)
                continue
            current = out.get(key)
            if isinstance(value, dict) and isinstance(current, dict):
                merged = _merge_compose(current, value)
                if merged is not _MISSING:
                    out[key] = merged
            elif isinstance(value, list) and isinstance(current, list):
                out[key] = current + _plain(value)
            elif isinstance(value, dict):
                out[key] = _plain(_merge_compose({}, value))
            else:
                out[key] = _plain(value)
        return out
    if isinstance(override, list):
        if isinstance(base, list):
            return _plain(base) + _plain(override)
        return _plain(override)
    return _plain(override)


def fail(errors, message):
    errors.append(message)


# ---------------------------------------------------------------------------
# Topology model
# ---------------------------------------------------------------------------

def resolve_network_name(project, key, top_networks):
    cfg = top_networks.get(key) or {}
    if isinstance(cfg, dict):
        if cfg.get("name"):
            return str(cfg["name"])
        if cfg.get("external"):
            return key
    if key == "default":
        return f"{project}_default"
    return f"{project}_{key}"


def service_attachments(service_cfg):
    if service_cfg.get("network_mode"):
        return {}
    raw = service_cfg.get("networks")
    if raw is None:
        return {"default": {}}
    if isinstance(raw, list):
        return {str(key): {} for key in raw}
    if isinstance(raw, dict):
        return raw
    return {}


def published_ports(service_cfg):
    """Return set of (container_port, protocol) for published host ports."""
    result = set()
    for entry in service_cfg.get("ports") or []:
        if isinstance(entry, dict):
            target = str(entry.get("target", ""))
            proto = str(entry.get("protocol", "tcp"))
            if entry.get("published") is not None or target:
                result.add((target, proto))
            continue
        text = str(entry)
        proto = "tcp"
        if "/" in text:
            text, proto = text.rsplit("/", 1)
        parts = text.split(":")
        target = parts[-1]
        if "-" in target:
            target = target.split("-", 1)[0]
        result.add((target, proto))
    return result


def load_compose_topology(errors):
    files = [EDGE_COMPOSE] + sorted((ROOT / "stacks").glob("*/compose.yaml"))
    for override in sorted(
        [*ROOT.glob("compose.override.y*ml"), *(ROOT / "stacks").glob("*/compose.override.y*ml")]
    ):
        if not (override.parent / "compose.yaml").is_file():
            fail(errors, f"{override.relative_to(ROOT)}: compose override has no compose.yaml")
    endpoints = defaultdict(list)
    caddy_networks = set()
    caddy_edge_ip = None
    published = []  # (file, service, ports)
    service_networks = {}  # (project, service) -> set(actual network)

    for path in files:
        overrides = [
            candidate
            for candidate in (
                path.parent / "compose.override.yaml",
                path.parent / "compose.override.yml",
            )
            if candidate.is_file()
        ]
        label = str(path.relative_to(ROOT))
        if overrides:
            label += " (+" + ", ".join(str(item.relative_to(ROOT)) for item in overrides) + ")"
        try:
            data = _plain(yaml.load(path.read_text(), Loader=_ComposeLoader) or {})
            for override in overrides:
                override_data = yaml.load(override.read_text(), Loader=_ComposeLoader) or {}
                data = _plain(_merge_compose(data, override_data))
        except Exception as exc:  # noqa: BLE001
            fail(errors, f"{label}: cannot parse compose YAML: {exc}")
            continue
        project = (data.get("name") or path.parent.name) if path != EDGE_COMPOSE else (data.get("name") or "edge")
        top_networks = data.get("networks") or {}
        for svc_name, cfg in (data.get("services") or {}).items():
            if not isinstance(cfg, dict):
                continue
            if cfg.get("network_mode") == "host":
                fail(errors, f"{label}:{svc_name}: network_mode host is forbidden")
            ports = published_ports(cfg)
            if ports and svc_name != "caddy":
                fail(errors, f"{label}:{svc_name}: non-proxy service publishes host ports {sorted(ports)}")
            if ports:
                published.append((path, svc_name, ports))
            attachments = service_attachments(cfg)
            nets = set()
            for net_key, attach in attachments.items():
                net_name = resolve_network_name(project, net_key, top_networks)
                nets.add(net_name)
                aliases = {svc_name}
                if isinstance(attach, dict):
                    aliases.update(str(a) for a in attach.get("aliases") or [])
                for alias in aliases:
                    endpoints[alias].append({
                        "file": str(path.relative_to(ROOT)),
                        "project": project,
                        "service": svc_name,
                        "network": net_name,
                    })
                if path == EDGE_COMPOSE and svc_name == "caddy" and net_key == "edge":
                    caddy_edge_ip = (attach or {}).get("ipv4_address") if isinstance(attach, dict) else None
            if "edge" in nets and svc_name != "caddy":
                fail(errors, f"{label}:{svc_name}: joins the shared edge network; use its per-app network")
            service_networks[(project, svc_name)] = nets
            if path == EDGE_COMPOSE and svc_name == "caddy":
                caddy_networks = nets

    if not caddy_networks:
        fail(errors, "compose.yaml: caddy service has no networks")
    published_ports_all = set()
    for _, svc, ports in published:
        if svc == "caddy":
            published_ports_all |= ports
    for needed in {("80", "tcp"), ("443", "tcp"), ("443", "udp")}:
        if needed not in published_ports_all:
            fail(errors, f"compose.yaml: caddy must publish {needed[0]}/{needed[1]}")

    edge_ip = None
    if not caddy_edge_ip:
        fail(errors, "compose.yaml: caddy needs a static ipv4_address on the edge network")
    else:
        try:
            edge_ip = ipaddress.IPv4Address(caddy_edge_ip)
        except ValueError as exc:
            fail(errors, f"compose.yaml: invalid caddy edge ipv4_address {caddy_edge_ip!r}: {exc}")

    return {
        "endpoints": endpoints,
        "caddy_networks": caddy_networks,
        "edge_ip": edge_ip,
        "service_networks": service_networks,
    }


def check_policy_topology(policy, topo, errors):
    endpoints = topo["endpoints"]
    caddy_networks = topo["caddy_networks"]
    edge_ip = topo["edge_ip"]
    hosts = policy.get("hosts") or {}
    needed = set()

    for host, entry in hosts.items():
        if entry.get("kind") != "proxy":
            continue
        for upstream in entry.get("upstreams") or []:
            needed.add(upstream)
        for rule in entry.get("paths") or []:
            for upstream in rule.get("upstreams") or []:
                needed.add(upstream)
    auth_upstream = (policy.get("authelia") or {}).get("upstream")
    if not auth_upstream:
        fail(errors, "policy: authelia.upstream is missing")
    else:
        needed.add(auth_upstream)

    resolved = 0
    unversioned = set()
    for dial in sorted(needed):
        if not isinstance(dial, str) or ":" not in dial:
            fail(errors, f"topology: invalid upstream dial {dial!r}")
            continue
        host, port_text = dial.rsplit(":", 1)
        try:
            port = int(port_text)
            if not 1 <= port <= 65535:
                raise ValueError
        except ValueError:
            fail(errors, f"topology: invalid port in upstream {dial!r}")
            continue

        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            ip = None
        if ip is not None:
            if not isinstance(ip, ipaddress.IPv4Address):
                fail(errors, f"topology: only IPv4 host gateways are modeled, got {dial!r}")
                continue
            if edge_ip is None:
                continue  # already reported missing edge IP
            network = ipaddress.ip_network(f"{edge_ip}/16", strict=False)
            expected_gateway = network.network_address + 1
            if ip not in network or ip != expected_gateway:
                fail(errors, f"topology: upstream {dial!r} is not the edge-subnet gateway "
                             f"{expected_gateway} for proxy IP {edge_ip}")
            continue

        matches = endpoints.get(host) or []
        if not matches:
            # Services hosted in the separate app repos are not in this repo's
            # compose files; keep them visible in the summary.
            unversioned.add(host)
            continue
        matched_nets = {m["network"] for m in matches}
        if not (matched_nets & caddy_networks):
            fail(errors, f"topology: upstream {host!r} resolves on {sorted(matched_nets)} "
                         f"but the proxy only joins {sorted(caddy_networks)}")
        else:
            resolved += 1

    if auth_upstream and auth_upstream.rsplit(":", 1)[0] not in endpoints:
        fail(errors, f"topology: Authelia upstream {auth_upstream!r} is not in the versioned compose stacks")

    return {
        "resolved_upstreams": resolved,
        "unversioned_upstreams": sorted(unversioned),
    }


# ---------------------------------------------------------------------------
# Fail2ban model
# ---------------------------------------------------------------------------

def parse_ini_file(path):
    """Parse a fail2ban-style INI file into section -> key/value."""
    sections = defaultdict(dict)
    section = ""
    for raw in path.read_text().splitlines():
        line = raw.rstrip()
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or stripped.startswith(";"):
            continue
        if stripped.startswith("[") and "]" in stripped:
            section = stripped[1:stripped.index("]")].strip()
            continue
        if "=" in line:
            key, value = line.split("=", 1)
            sections[section][key.strip()] = value.strip()
    return sections


def parse_duration_minutes(text):
    match = re.fullmatch(r"(\d+)\s*([smhd]?)", str(text).strip())
    if not match:
        raise ValueError(f"invalid duration {text!r}")
    value = int(match.group(1))
    unit = match.group(2) or "s"
    if unit == "s":
        if value % 60:
            raise ValueError(f"sub-minute duration unsupported: {text!r}")
        return value // 60
    return value * {"m": 1, "h": 60, "d": 1440}[unit]


def parse_action_spec(text):
    text = text.strip()
    match = re.fullmatch(r"([A-Za-z0-9_.-]+)(?:\[(.*)\])?", text)
    if not match:
        raise ValueError(f"unsupported action syntax {text!r}")
    name, params_text = match.group(1), match.group(2) or ""
    params = {}
    if params_text.strip():
        for part in params_text.split(","):
            if "=" not in part:
                raise ValueError(f"invalid action parameter {part!r}")
            key, value = part.split("=", 1)
            params[key.strip()] = value.strip()
    return name, params


def is_ignored_ip(ip_address, ignore_networks):
    try:
        ip = ipaddress.ip_address(ip_address)
    except ValueError:
        return False
    return any(ip in network for network in ignore_networks)


def explore_fail2ban_states(maxretry, findtime, bantime, cache=None):
    """Exhaustively explore the abstract per-IP failure/ban state graph.

    State = (failure_minute_bitmask, ban_remaining_minutes). One event per
    minute: failure or no failure. Returns (states, transitions, witnesses).
    """
    key = (maxretry, findtime, bantime)
    if cache is not None and key in cache:
        return cache[key]

    mask_limit = (1 << findtime) - 1

    def step(state, failure):
        ages, ban_remaining = state
        ages = (ages << 1) & mask_limit
        if failure:
            ages |= 1
        next_ban = max(ban_remaining - 1, 0)
        if failure and ages.bit_count() >= maxretry:
            next_ban = bantime
        return (ages, next_ban)

    start = (0, 0)
    seen = {start}
    stack = [start]
    transitions = 0
    while stack:
        state = stack.pop()
        for failure in (False, True):
            nxt = step(state, failure)
            transitions += 1
            if nxt[1] < 0 or nxt[1] > bantime:
                raise ValueError(f"ban_remaining out of range: {nxt}")
            if nxt not in seen:
                seen.add(nxt)
                stack.append(nxt)

    witnesses = {}

    # maxretry-1 failures inside findtime must not ban.
    state = start
    for _ in range(maxretry - 1):
        state = step(state, True)
    if state[1] != 0:
        raise ValueError(f"banned after only {maxretry - 1} failures")
    witnesses["below_threshold_failures"] = state

    # The maxretry-th failure inside findtime bans for bantime.
    state = step(state, True)
    if state[1] != bantime:
        raise ValueError(f"threshold failure did not set ban to {bantime}: {state}")
    witnesses["threshold_ban"] = state

    # Ban expires after exactly bantime idle minutes.
    state = (0, 0)
    for _ in range(maxretry):
        state = step(state, True)
    if state[1] != bantime:
        raise ValueError("threshold failure did not ban")
    for i in range(bantime - 1):
        state = step(state, False)
        if state[1] != bantime - 1 - i:
            raise ValueError(f"ban countdown off at minute {i}: {state}")
    state = step(state, False)
    if state[1] != 0:
        raise ValueError(f"ban did not expire after {bantime} minutes: {state}")
    witnesses["ban_expiry"] = state

    # Failures spaced more than findtime apart never accumulate to a ban.
    state = (0, 0)
    for _ in range(maxretry + 2):
        state = step(state, True)
        if state[1] != 0:
            raise ValueError("spaced failures unexpectedly banned")
        for _ in range(findtime):
            state = step(state, False)
    witnesses["spaced_failures"] = state

    result = (len(seen), transitions, witnesses)
    if cache is not None:
        cache[key] = result
    return result


def check_fail2ban(policy, topo, errors):
    jail_files = sorted((FAIL2BAN / "jail.d").glob("*.conf"))
    filter_dir = FAIL2BAN / "filter.d"
    action_dir = FAIL2BAN / "action.d"
    manifest_logs = {}
    for host, entry in (policy.get("hosts") or {}).items():
        if entry.get("log"):
            manifest_logs[entry["log"]] = (host, entry.get("auth"))
    edge_ip = topo["edge_ip"]

    tables = {}
    state_cache = {}
    explored_states = 0
    jails_checked = 0
    for jail_path in jail_files:
        sections = parse_ini_file(jail_path)
        if not sections:
            fail(errors, f"fail2ban: {jail_path.name}: empty jail file")
            continue
        for jail_name, values in sections.items():
            if not jail_name:
                continue
            if values.get("enabled", "false").lower() != "true":
                continue
            jails_checked += 1
            where = f"fail2ban.{jail_name}"
            if not values.get("filter"):
                fail(errors, f"{where}: missing filter")
                continue
            filter_name = values["filter"]
            filter_path = filter_dir / (filter_name if filter_name.endswith(".conf") else f"{filter_name}.conf")
            if not filter_path.exists():
                fail(errors, f"{where}: missing filter file {filter_path.name}")
            else:
                filter_text = filter_path.read_text()
                if not any(line.strip().startswith("failregex") and "=" in line and line.split("=", 1)[1].strip()
                           for line in filter_text.splitlines()):
                    fail(errors, f"{where}: filter {filter_path.name} has no failregex")
            logpath = values.get("logpath", "")
            prefix = "/var/lib/docker/volumes/edge_access-logs/_data/"
            if not logpath.startswith(prefix):
                fail(errors, f"{where}: logpath {logpath!r} is not on the Caddy access-log volume")
            else:
                manifest_path = "/var/log/caddy/" + logpath[len(prefix):]
                if manifest_path not in manifest_logs:
                    fail(errors, f"{where}: logpath {logpath!r} has no matching caddy-policy.json log {manifest_path!r}")
                elif manifest_logs[manifest_path][1] != "app_auth":
                    fail(errors, f"{where}: logpath belongs to {manifest_logs[manifest_path][0]} "
                                 f"(auth={manifest_logs[manifest_path][1]}), expected app_auth")
            try:
                maxretry = int(values.get("maxretry", "0"))
                findtime = parse_duration_minutes(values.get("findtime", "0"))
                bantime = parse_duration_minutes(values.get("bantime", "0"))
                if maxretry <= 0 or findtime <= 0 or bantime <= 0:
                    raise ValueError("timings must be positive")
                if findtime > 60 or maxretry > 50 or bantime > 1440:
                    raise ValueError("parameters exceed finite model bounds")
            except ValueError as exc:
                fail(errors, f"{where}: invalid timing parameters: {exc}")
                continue

            try:
                ignore_networks = [ipaddress.ip_network(tok, strict=False)
                                   for tok in values.get("ignoreip", "").split()]
            except ValueError as exc:
                fail(errors, f"{where}: invalid ignoreip: {exc}")
                ignore_networks = []
            if edge_ip is not None and not is_ignored_ip(str(edge_ip), ignore_networks):
                fail(errors, f"{where}: ignoreip does not cover the proxy edge IP {edge_ip}")
            if not is_ignored_ip("127.0.0.1", ignore_networks) or not is_ignored_ip("::1", ignore_networks):
                fail(errors, f"{where}: ignoreip must cover loopback")
            if is_ignored_ip("203.0.113.10", ignore_networks):
                fail(errors, f"{where}: ignoreip unexpectedly ignores public test address 203.0.113.10")

            action_text = values.get("action", "").strip()
            if not action_text:
                fail(errors, f"{where}: missing action")
                continue
            try:
                action_name, action_params = parse_action_spec(action_text)
            except ValueError as exc:
                fail(errors, f"{where}: {exc}")
                continue
            action_file = action_dir / f"{action_name}.conf"
            if not action_file.exists():
                fail(errors, f"{where}: missing action file {action_file.name}")
                continue
            action_sections = parse_ini_file(action_file)
            action_vals = {}
            for section in ("Definition", "Init"):
                action_vals.update(action_sections.get(section, {}))
            params = {**action_vals, **action_params}
            raw_action = action_file.read_text()
            if "chain_hook" not in params or params["chain_hook"] != "forward":
                fail(errors, f"{where}: action {action_name} does not hook the forward chain")
            if params.get("chain_type") != "filter":
                fail(errors, f"{where}: action {action_name} is not a filter chain")
            if params.get("type") != "allports":
                fail(errors, f"{where}: action {action_name} must use allports matching")
            if "tcp" not in params.get("rule_match-allports", "") or "udp" not in params.get("rule_match-allports", ""):
                fail(errors, f"{where}: action {action_name} does not match both TCP and UDP")
            if params.get("blocktype", "").split()[0:1] not in (["drop"], ["reject"]):
                fail(errors, f"{where}: action {action_name} blocktype {params.get('blocktype')!r} is not drop/reject")
            if "add element" not in raw_action or "delete element" not in raw_action:
                fail(errors, f"{where}: action {action_name} does not add/delete set elements for bans")
            for required in ("[Init?family=inet6]", "addr_family = ip6", "addr_type = ipv6_addr", "addr6-set-<name>"):
                if required not in raw_action:
                    fail(errors, f"{where}: action {action_name} lacks IPv6 conditional family support ({required})")
            table = params.get("table")
            if not table:
                fail(errors, f"{where}: action {action_name} has no nftables table name")
            elif table in tables:
                fail(errors, f"{where}: nftables table {table!r} also used by jail {tables[table]}")
            else:
                tables[table] = jail_name

            try:
                states, transitions, _ = explore_fail2ban_states(
                    maxretry, findtime, bantime, cache=state_cache)
            except ValueError as exc:
                fail(errors, f"{where}: state model failed: {exc}")
                continue
            del transitions
            explored_states += states
            # An ignored IP never reaches actionban; modeled by the ignore
            # check above. The state exploration is for non-ignored clients.

    return jails_checked, len(state_cache), explored_states


# ---------------------------------------------------------------------------
# Deploy state-machine model
# ---------------------------------------------------------------------------

def check_deploy_contract(errors):
    text = DEPLOY_SH.read_text()
    active = "\n".join(line for line in text.splitlines()
                       if not line.lstrip().startswith("#"))
    checks = [
        ("deploy lock", r"\bflock\s+-n\s+9\b"),
        ("dirty tree refusal", r"git\s+status\s+--porcelain"),
        ("previous commit capture", r'PREV="\$\(git rev-parse HEAD\)"'),
    ]
    for label, pattern in checks:
        if not re.search(pattern, active):
            fail(errors, f"deploy contract: missing {label} ({pattern})")

    rollback_def = re.search(r"rollback\(\)\s*\{(.*?)\n\}", active, re.S)
    if not rollback_def:
        fail(errors, "deploy contract: missing rollback() function")
    else:
        body = rollback_def.group(1)
        if 'git reset --hard --quiet "$PREV"' not in body:
            fail(errors, "deploy contract: rollback() does not reset --hard to $PREV")
        if not re.search(r"(?m)^\s*apply\s*$", body):
            fail(errors, "deploy contract: rollback() does not re-apply the previous config")

    validate_block = re.search(r"if\s+!\s+\./bin/validate\.sh;\s+then(.*?)\nfi", active, re.S)
    if not validate_block:
        fail(errors, "deploy contract: validation is not guarded by an if-failure branch")
    elif not re.search(r"(?m)^\s*rollback\b", validate_block.group(1)) or "exit 1" not in validate_block.group(1):
        fail(errors, "deploy contract: validation failure does not rollback and exit non-zero")

    apply_block = re.search(r"if\s+!\s+apply;\s+then(.*?)\nfi", active, re.S)
    if not apply_block:
        fail(errors, "deploy contract: apply is not guarded by an if-failure branch")
    elif not re.search(r"(?m)^\s*rollback\b", apply_block.group(1)) or "exit 1" not in apply_block.group(1):
        fail(errors, "deploy contract: apply failure does not rollback and exit non-zero")

    if validate_block and apply_block and validate_block.start() > apply_block.start():
        fail(errors, "deploy contract: apply is called before validation")

    if apply_block:
        tail = active[apply_block.end():]
        if re.search(r"(?m)^\s*rollback\b", tail):
            fail(errors, "deploy contract: smoke/health failures must not roll back a valid config")


def check_deploy_state_machine(errors):
    # States: phase, repo commit, live commit, live_valid, validated_new, result.
    start = ("start", "old", "old", True, False, None)
    seen = {start}
    stack = [start]
    transitions = 0

    def enqueue(state):
        nonlocal transitions
        transitions += 1
        if state not in seen:
            seen.add(state)
            stack.append(state)

    while stack:
        state = stack.pop()
        phase, repo, live, live_valid, validated_new, result = state

        # Safety invariants over every reachable state.
        if live == "new" and not validated_new:
            fail(errors, f"deploy model: new config went live without validation: {state}")
        if live is not None and live_valid is not True:
            fail(errors, f"deploy model: live config is marked invalid: {state}")
        if phase == "done" and result == "failure":
            if repo != "old" or live == "new":
                fail(errors, f"deploy model: failed deploy left repo/live unsafe: {state}")
        if phase == "done" and result == "success":
            if live != "new" or repo != "new" or not validated_new:
                fail(errors, f"deploy model: successful deploy did not leave new validated config live: {state}")

        if phase == "start":
            enqueue(("done", "old", "old", True, False, "noop"))
            enqueue(("validate", "new", "old", True, False, None))
        elif phase == "validate":
            enqueue(("apply", "new", "old", True, True, None))  # validation passes
            enqueue(("rollback", "new", "old", True, False, None))  # validation fails
        elif phase == "apply":
            enqueue(("smoke", "new", "new", True, True, None))  # apply succeeds
            enqueue(("rollback", "new", "old", True, True, None))  # apply fails, old still live
        elif phase == "rollback":
            # rollback resets repo, then re-applies; re-apply can fail too.
            enqueue(("done", "old", "old", True, validated_new, "failure"))
            enqueue(("done", "old", None, False, validated_new, "failure"))
        elif phase == "smoke":
            enqueue(("health", repo, live, live_valid, validated_new, None))
        elif phase == "health":
            enqueue(("done", repo, live, live_valid, validated_new, "success"))

    return len(seen), transitions


def main():
    errors = []
    policy = json.loads(POLICY.read_text())
    topo = load_compose_topology(errors)
    policy_topo = check_policy_topology(policy, topo, errors)
    jails, models, states = check_fail2ban(policy, topo, errors)
    check_deploy_contract(errors)
    deploy_states, deploy_transitions = check_deploy_state_machine(errors)

    if errors:
        print("Architecture model FAILED:", file=sys.stderr)
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        return 1
    unversioned = ", ".join(policy_topo["unversioned_upstreams"]) or "none"
    print(f"Architecture model OK: {policy_topo['resolved_upstreams']} versioned upstreams "
          f"reachable by proxy (external repos: {unversioned}); "
          f"{jails} fail2ban jails, {models} timing model(s), {states} reachable states; "
          f"deploy {deploy_states} states/{deploy_transitions} transitions")
    return 0


if __name__ == "__main__":
    sys.exit(main())
