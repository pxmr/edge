#!/usr/bin/env python3
"""Render sites/*.caddyfile from the declarative policy manifest.

caddy-policy.json is the source of truth for host routing, auth modes,
upstreams, path rules, access logs, redirects and per-site response headers.
This renderer turns those declarations into Caddyfile site blocks so the
compiled Caddy config cannot drift from the reviewed policy.

Usage:
  bin/caddy_render.py [--policy caddy-policy.json] [--output sites]
  bin/caddy_render.py --check   # fail if sites/ is missing/stale/edited
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_POLICY = ROOT / "caddy-policy.json"
DEFAULT_OUTPUT = ROOT / "sites"

HEADER = "# Generated from caddy-policy.json by bin/caddy_render.py; do not edit.\n"
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
HEADER_NAME_RE = re.compile(r"^[A-Za-z0-9-]+$")
ENV_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")
AUTH_MODES = {"authelia", "basic_auth", "app_auth", "public", "portal", "custom_domain_tls"}
HEADERS_PROFILES = {"security_headers", "customer_headers"}
TLS_MODES = {"dns_ovh", "on_demand"}
KINDS = {"proxy", "redirect", "static"}


def quote(value):
    """Quote a Caddyfile string argument."""
    if not isinstance(value, str) or "\n" in value or "\r" in value:
        raise ValueError(f"invalid Caddyfile string value: {value!r}")
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def host_address(host):
    return "https://" if host == "*" else host


def validate_manifest(policy):
    errors = []
    hosts = policy.get("hosts")
    sites = policy.get("sites")
    if not isinstance(hosts, dict) or not hosts:
        return ["policy: hosts must be a non-empty object"]
    if not isinstance(sites, dict) or not sites:
        return ["policy: sites must be a non-empty object"]
    seen = {}
    for site, site_hosts in sites.items():
        if not isinstance(site, str) or not SLUG_RE.match(site):
            errors.append(f"sites: invalid site name {site!r}")
            continue
        if not isinstance(site_hosts, list) or not site_hosts:
            errors.append(f"sites.{site}: must be a non-empty list of hosts")
            continue
        for host in site_hosts:
            if host not in hosts:
                errors.append(f"sites.{site}: unknown host {host!r}")
                continue
            if host in seen:
                errors.append(f"sites.{site}: host {host!r} already listed in site {seen[host]!r}")
                continue
            seen[host] = site
    for host in hosts:
        if host not in seen:
            errors.append(f"sites: host {host!r} is not listed in any site")

    for host, entry in hosts.items():
        if not isinstance(entry, dict):
            errors.append(f"{host}: entry must be an object")
            continue
        kind = entry.get("kind")
        if kind not in KINDS:
            errors.append(f"{host}: unsupported kind {kind!r}")
            continue
        auth = entry.get("auth")
        if auth is not None and auth not in AUTH_MODES:
            errors.append(f"{host}: unsupported auth {auth!r}")
        if "encode" in entry and not isinstance(entry["encode"], bool):
            errors.append(f"{host}: encode must be a boolean")
        if "headers_profile" in entry and entry["headers_profile"] not in HEADERS_PROFILES:
            errors.append(f"{host}: invalid headers_profile {entry.get('headers_profile')!r}")
        expected_profile = "customer_headers" if host == "*" else "security_headers"
        if entry.get("headers_profile") != expected_profile:
            errors.append(f"{host}: headers_profile must be {expected_profile}")
        if "headers" in entry:
            headers = entry["headers"]
            if not isinstance(headers, dict) or not headers:
                errors.append(f"{host}: headers must be a non-empty object")
            else:
                for name, value in headers.items():
                    if not isinstance(name, str) or not HEADER_NAME_RE.match(name):
                        errors.append(f"{host}: invalid header name {name!r}")
                    if not isinstance(value, str):
                        errors.append(f"{host}: header {name} value must be a string")
        if "path_headers" in entry:
            items = entry["path_headers"]
            if not isinstance(items, list) or not items:
                errors.append(f"{host}: path_headers must be a non-empty list")
            else:
                for i, item in enumerate(items):
                    where = f"{host}.path_headers[{i}]"
                    if not isinstance(item, dict) or not isinstance(item.get("match"), list) or not item["match"]:
                        errors.append(f"{where}: match must be a non-empty list")
                        continue
                    for pattern in item["match"]:
                        if not isinstance(pattern, str) or not pattern.startswith("/"):
                            errors.append(f"{where}: invalid path pattern {pattern!r}")
                    headers = item.get("headers")
                    if not isinstance(headers, dict) or not headers:
                        errors.append(f"{where}: headers must be a non-empty object")
                    else:
                        for name, value in headers.items():
                            if not isinstance(name, str) or not HEADER_NAME_RE.match(name):
                                errors.append(f"{where}: invalid header name {name!r}")
                            if not isinstance(value, str):
                                errors.append(f"{where}: header {name} value must be a string")
        if "flush_interval" in entry:
            value = entry["flush_interval"]
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                errors.append(f"{host}: flush_interval must be a number")
        if "header_gate" in entry:
            gate = entry["header_gate"]
            if kind != "proxy":
                errors.append(f"{host}: header_gate is only valid on proxy hosts")
            if not isinstance(gate, dict) or set(gate) != {"header", "env", "status"}:
                errors.append(f"{host}: header_gate must have exactly header, env and status")
            else:
                if not isinstance(gate["header"], str) or not HEADER_NAME_RE.match(gate["header"]):
                    errors.append(f"{host}: header_gate.header is invalid")
                if not isinstance(gate["env"], str) or not ENV_NAME_RE.match(gate["env"]):
                    errors.append(f"{host}: header_gate.env is invalid")
                status = gate["status"]
                if isinstance(status, bool) or not isinstance(status, int) or not 400 <= status < 500:
                    errors.append(f"{host}: header_gate.status must be a 4xx integer")
            if entry.get("paths") is not None:
                errors.append(f"{host}: header_gate requires the default catch-all proxy body")
        if "tls_mode" in entry and entry["tls_mode"] not in TLS_MODES:
            errors.append(f"{host}: invalid tls_mode {entry.get('tls_mode')!r}")
        if kind == "proxy":
            if not isinstance(entry.get("upstreams"), list) or not entry["upstreams"]:
                errors.append(f"{host}: proxy requires upstreams")
            rules = entry.get("paths")
            if rules is not None:
                if not isinstance(rules, list) or not rules:
                    errors.append(f"{host}: paths must be a non-empty list")
                else:
                    catchalls = [i for i, rule in enumerate(rules) if not isinstance(rule, dict) or not rule.get("match")]
                    if len(catchalls) != 1:
                        errors.append(f"{host}: paths requires exactly one catch-all rule")
                    elif catchalls[0] != len(rules) - 1:
                        errors.append(f"{host}: catch-all path rule must be last")
                    for i, rule in enumerate(rules):
                        if not isinstance(rule, dict):
                            errors.append(f"{host}.paths[{i}]: must be an object")
                            continue
                        if "respond" in rule:
                            if any(key in rule for key in ("upstreams", "strip_prefix", "rewrite_uri")):
                                errors.append(f"{host}.paths[{i}]: respond cannot be combined with upstreams, strip_prefix, or rewrite_uri")
                            status = rule["respond"]
                            if isinstance(status, bool) or not isinstance(status, int) or not 400 <= status < 500:
                                errors.append(f"{host}.paths[{i}]: respond must be a 4xx integer status")
                        else:
                            if not isinstance(rule.get("upstreams"), list) or not rule["upstreams"]:
                                errors.append(f"{host}.paths[{i}]: upstreams must be non-empty")
                            if "strip_prefix" in rule and not isinstance(rule["strip_prefix"], str):
                                errors.append(f"{host}.paths[{i}]: strip_prefix must be a string")
                            if "rewrite_uri" in rule and not isinstance(rule["rewrite_uri"], str):
                                errors.append(f"{host}.paths[{i}]: rewrite_uri must be a string")
        if "log" in entry:
            log_path = entry["log"]
            if not isinstance(log_path, str) or not re.match(r"^/var/log/caddy/[a-z0-9_-]+\.log$", log_path):
                errors.append(f"{host}: log must be /var/log/caddy/<slug>.log")
        if kind == "static":
            auth_cfg = entry.get("basic_auth")
            if auth == "basic_auth":
                if not isinstance(auth_cfg, dict) or not auth_cfg.get("username") or not auth_cfg.get("password_file"):
                    errors.append(f"{host}: basic_auth requires username and password_file")
                else:
                    if not isinstance(auth_cfg["username"], str) or not SLUG_RE.match(auth_cfg["username"]):
                        errors.append(f"{host}: invalid basic_auth username")
                    if not isinstance(auth_cfg["password_file"], str) or not auth_cfg["password_file"].startswith("/"):
                        errors.append(f"{host}: basic_auth password_file must be an absolute path")
            if "root" in entry and (not isinstance(entry["root"], str) or not entry["root"].startswith("/")):
                errors.append(f"{host}: root must be an absolute path")
        if kind == "redirect":
            if "headers_profile" in entry and entry["headers_profile"] != "security_headers":
                errors.append(f"{host}: redirects may only use security_headers profile")
    return errors


def render_header_block(lines, indent, headers):
    if len(headers) == 1:
        name, value = next(iter(headers.items()))
        lines.append(f"{indent}header {name} {quote(value)}")
        return
    lines.append(f"{indent}header {{")
    for name, value in headers.items():
        lines.append(f"{indent}\t{name} {quote(value)}")
    lines.append(f"{indent}}}")


def render_proxy_directive(lines, indent, upstreams, flush_interval=None):
    upstream_text = " ".join(upstreams)
    if flush_interval is None:
        lines.append(f"{indent}reverse_proxy {upstream_text}")
        return
    lines.append(f"{indent}reverse_proxy {upstream_text} {{")
    lines.append(f"{indent}\tflush_interval {flush_interval}")
    lines.append(f"{indent}}}")


def render_proxy_body(lines, entry):
    indent = "\t"
    flush_interval = entry.get("flush_interval")
    rules = entry.get("paths")
    if rules is None:
        rules = [{"upstreams": entry["upstreams"]}]
    explicit = [rule for rule in rules if rule.get("match")]
    catchall = rules[-1]

    def render_rule_body(rule, rule_indent):
        if "respond" in rule:
            lines.append(f"{rule_indent}respond {rule['respond']}")
            return
        if rule.get("rewrite_uri"):
            lines.append(f"{rule_indent}rewrite * {rule['rewrite_uri']}")
        render_proxy_directive(lines, rule_indent, rule["upstreams"],
                               rule.get("flush_interval", flush_interval if len(rules) == 1 else None))

    for index, rule in enumerate(explicit):
        patterns = " ".join(rule["match"])
        matcher = patterns
        if len(rule["match"]) > 1:
            matcher = f"@path_rule{index}"
            lines.append(f"{indent}{matcher} path {patterns}")
        if "strip_prefix" in rule:
            for pattern in rule["match"]:
                if not pattern.endswith("/*") or pattern[:-2] != rule["strip_prefix"]:
                    raise ValueError(f"unsupported strip_prefix {rule['strip_prefix']!r} for pattern {pattern!r}")
            lines.append(f"{indent}handle_path {matcher} {{")
        else:
            lines.append(f"{indent}handle {matcher} {{")
        render_rule_body(rule, indent + "\t")
        lines.append(f"{indent}}}")

    if explicit or "reject_trailing_dot_status" in entry or "respond" in catchall:
        lines.append(f"{indent}handle {{")
        render_rule_body(catchall, indent + "\t")
        lines.append(f"{indent}}}")
    else:
        render_rule_body(catchall, indent)


def render_host(host, entry):
    lines = []
    lines.append(f"# {host}: {entry['kind']}"
                 + (f", auth={entry['auth']}" if entry.get("auth") else ""))
    lines.append(f"{host_address(host)} {{")
    indent = "\t"

    if entry.get("encode"):
        lines.append(f"{indent}encode zstd gzip")
    if entry.get("headers_profile"):
        lines.append(f"{indent}import {entry['headers_profile']}")
    if entry.get("log"):
        log_name = Path(entry["log"]).stem
        lines.append(f"{indent}import logging {log_name}")

    tls_mode = entry.get("tls_mode")
    if tls_mode == "dns_ovh":
        lines.extend([
            f"{indent}tls {{",
            f"{indent}\tdns ovh {{",
            f"{indent}\t\tendpoint {{$OVH_ENDPOINT}}",
            f"{indent}\t\tapplication_key {{$OVH_APPLICATION_KEY}}",
            f"{indent}\t\tapplication_secret {{$OVH_APPLICATION_SECRET}}",
            f"{indent}\t\tconsumer_key {{$OVH_CONSUMER_KEY}}",
            f"{indent}\t}}",
            f"{indent}}}",
        ])
    elif tls_mode == "on_demand":
        lines.extend([f"{indent}tls {{", f"{indent}\ton_demand", f"{indent}}}"])

    if entry.get("reject_trailing_dot_status") is not None:
        status = entry["reject_trailing_dot_status"]
        lines.extend([
            f"{indent}@trailing_dot header_regexp Host `\\.(:[0-9]+)?$`",
            f"{indent}handle @trailing_dot {{",
            f"{indent}\trespond {status}",
            f"{indent}}}",
        ])

    if entry.get("headers"):
        render_header_block(lines, indent, entry["headers"])

    for i, item in enumerate(entry.get("path_headers") or []):
        matcher = f"@path_header{i}"
        lines.append(f"{indent}{matcher} path {' '.join(item['match'])}")
        for name, value in item["headers"].items():
            lines.append(f"{indent}header {matcher} {name} {quote(value)}")

    gate = entry.get("header_gate")
    if gate:
        slug = re.sub(r"[^a-z0-9]+", "_", host.lower()).strip("_")
        matcher = f"@gate_missing_{slug}"
        lines.append(f"{indent}{matcher} not header {gate['header']} {{${gate['env']}}}")
        lines.append(f"{indent}respond {matcher} {gate['status']}")

    kind = entry["kind"]
    auth = entry.get("auth")
    if kind == "redirect":
        suffix = "permanent" if entry["status"] == 301 else str(entry["status"])
        lines.append(f"{indent}redir {entry['target']}{{uri}} {suffix}")
    elif kind == "static":
        if auth == "basic_auth":
            basic = entry["basic_auth"]
            file_ref = "{file." + basic["password_file"] + "}"
            lines.extend([
                f"{indent}basic_auth {{",
                f"{indent}\t{basic['username']} {file_ref}",
                f"{indent}}}",
            ])
        if entry.get("root"):
            lines.append(f"{indent}root * {entry['root']}")
        lines.append(f"{indent}file_server")
    elif kind == "proxy":
        if auth == "authelia":
            lines.append(f"{indent}import auth_gate")
        elif auth == "basic_auth":
            basic = entry.get("basic_auth")
            if not basic:
                raise ValueError(f"{host}: proxy basic_auth requires basic_auth config")
            file_ref = "{file." + basic["password_file"] + "}"
            lines.extend([
                f"{indent}basic_auth {{",
                f"{indent}\t{basic['username']} {file_ref}",
                f"{indent}}}",
            ])
        render_proxy_body(lines, entry)

    lines.append("}")
    return "\n".join(lines) + "\n"


def render_sites(policy):
    errors = validate_manifest(policy)
    if errors:
        raise ValueError("\n".join(errors))
    rendered = {}
    for site, site_hosts in policy["sites"].items():
        parts = [HEADER]
        for host in site_hosts:
            parts.append(render_host(host, policy["hosts"][host]))
            parts.append("\n")
        text = "".join(parts)
        text = re.sub(r"\n{3,}", "\n\n", text).rstrip() + "\n"
        rendered[f"{site}.caddyfile"] = text
    return rendered


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--policy", default=str(DEFAULT_POLICY))
    parser.add_argument("--output", default=str(DEFAULT_OUTPUT))
    parser.add_argument("--check", action="store_true",
                        help="verify output directory matches rendered config")
    args = parser.parse_args()

    policy = json.loads(Path(args.policy).read_text())
    output = Path(args.output)
    try:
        rendered = render_sites(policy)
    except ValueError as exc:
        print("Caddy render FAILED:", file=sys.stderr)
        for line in str(exc).splitlines():
            print(f"  - {line}", file=sys.stderr)
        return 1

    if args.check:
        problems = []
        existing = {p.name: p for p in output.glob("*.caddyfile")}
        for name in sorted(set(rendered) | set(existing)):
            if name not in existing:
                problems.append(f"{name}: missing (run bin/caddy_render.py)")
            elif name not in rendered:
                problems.append(f"{name}: unexpected site file not in caddy-policy.json")
            elif existing[name].read_text() != rendered[name]:
                problems.append(f"{name}: differs from rendered caddy-policy.json output")
        if problems:
            print("Caddy render check FAILED:", file=sys.stderr)
            for problem in problems:
                print(f"  - {problem}", file=sys.stderr)
            return 1
        print(f"Caddy render OK: {len(rendered)} site files match caddy-policy.json")
        return 0

    output.mkdir(parents=True, exist_ok=True)
    for stale in output.glob("*.caddyfile"):
        if stale.name not in rendered:
            stale.unlink()
    for name, text in rendered.items():
        (output / name).write_text(text)
    print(f"Rendered {len(rendered)} site files into {output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
