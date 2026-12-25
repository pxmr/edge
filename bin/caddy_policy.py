#!/usr/bin/env python3
"""Verify compiled Caddy JSON against the expected routing/auth policy.

The policy manifest is caddy-policy.json. The input must be the output of:

    caddy adapt --config /etc/caddy/Caddyfile --adapter caddyfile

This is deliberately a static check over Caddy's compiled config: it fails on
unclassified hosts, unexpected auth modes/upstreams, unsafe redirects, missing
log sinks for app-auth endpoints, or missing TLS automation coverage.
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.parse
from pathlib import Path

AUTH_MODES = {"authelia", "basic_auth", "app_auth", "public", "portal", "custom_domain_tls"}
KINDS = {"proxy", "redirect", "static"}
REDIRECT_SUFFIXES = ("", "{http.request.uri}", "{uri}")


def walk_handlers(node):
    """Yield every Caddy handler object in a route tree."""
    if isinstance(node, dict):
        if isinstance(node.get("handler"), str):
            yield node
        for value in node.values():
            yield from walk_handlers(value)
    elif isinstance(node, list):
        for value in node:
            yield from walk_handlers(value)


def extract_route(route, index, auth_uri, errors):
    """Extract the security-relevant shape of one top-level Caddy route."""
    match = route.get("match")
    if not match:
        hosts = ["*"]
    elif not isinstance(match, list) or len(match) != 1:
        errors.append(f"route {index}: unsupported match shape (expected one host matcher)")
        return None
    else:
        matcher = match[0]
        if not isinstance(matcher, dict) or set(matcher) != {"host"}:
            errors.append(f"route {index}: top-level matcher must be host-only (other matchers require policy support)")
            return None
        hosts = matcher.get("host")
        if not isinstance(hosts, list) or not hosts or not all(isinstance(h, str) and h for h in hosts):
            errors.append(f"route {index}: invalid host matcher")
            return None

    handlers = list(walk_handlers(route))
    forward_auth = []
    proxy_count = 0
    proxy_upstreams = set()
    basic_auth = []
    other_auth = []
    redirects = []
    file_servers = 0

    for handler in handlers:
        kind = handler.get("handler")
        if kind == "reverse_proxy":
            upstreams = [
                u.get("dial")
                for u in handler.get("upstreams", [])
                if isinstance(u, dict) and u.get("dial")
            ]
            if not upstreams:
                errors.append(f"route {index}: reverse_proxy has no static upstream dial")
            rewrite_uri = (handler.get("rewrite") or {}).get("uri")
            if rewrite_uri == auth_uri:
                forward_auth.append({
                    "upstreams": upstreams,
                    "has_handle_response": bool(handler.get("handle_response")),
                })
            else:
                proxy_count += 1
                proxy_upstreams.update(upstreams)
        elif kind == "authentication":
            providers = handler.get("providers") or {}
            if "http_basic" in providers:
                basic_auth.append(providers["http_basic"])
            extra = sorted(set(providers) - {"http_basic"})
            if extra:
                other_auth.extend(extra)
        elif kind == "static_response":
            headers = handler.get("headers") or {}
            location = None
            for key, values in headers.items():
                if key.lower() == "location" and values:
                    location = values[0]
                    break
            status = handler.get("status_code")
            try:
                status = int(status)
            except (TypeError, ValueError):
                pass
            if location is not None or (isinstance(status, int) and 300 <= status < 400):
                redirects.append({"status": status, "location": location})
        elif kind == "redir":
            redirects.append({
                "status": handler.get("status_code", handler.get("status")),
                "location": handler.get("to") or handler.get("location"),
            })
        elif kind == "file_server":
            file_servers += 1

    return {
        "index": index,
        "hosts": hosts,
        "proxy_count": proxy_count,
        "proxy_upstreams": proxy_upstreams,
        "forward_auth": forward_auth,
        "basic_auth": basic_auth,
        "other_auth": other_auth,
        "redirects": redirects,
        "file_servers": file_servers,
    }


def get_log_writers(compiled):
    """Return the Caddy logging writer map."""
    return (compiled.get("logging") or {}).get("logs") or {}


def log_files_for_host(server, writers, host):
    logger_names = ((server.get("logs") or {}).get("logger_names") or {}).get(host, [])
    files = []
    for name in logger_names:
        writer = (writers.get(name) or {}).get("writer") or {}
        if writer.get("output") == "file" and writer.get("filename"):
            files.append(writer["filename"])
    return sorted(files)


def tls_subjects(compiled):
    subjects = set()
    automation = (compiled.get("apps", {}).get("tls", {}) or {}).get("automation", {}) or {}
    for policy in automation.get("policies") or []:
        for subject in policy.get("subjects") or []:
            if isinstance(subject, str):
                subjects.add(subject)
    return subjects


def host_tls_covered(host, subjects):
    if host in subjects:
        return True
    for subject in subjects:
        if subject.startswith("*.") and host.endswith(subject[1:]):
            return True
    return False


def validate_top_level(compiled, policy, errors):
    if not isinstance(policy, dict):
        errors.append("policy: top-level JSON must be an object")
        return None, None, None
    auth = policy.get("authelia")
    if not isinstance(auth, dict) or not auth.get("upstream") or not auth.get("forward_auth_uri"):
        errors.append("policy: authelia.upstream and authelia.forward_auth_uri are required")
        return None, None, None
    hosts = policy.get("hosts")
    if not isinstance(hosts, dict) or not hosts:
        errors.append("policy: hosts must be a non-empty object")
        return None, None, None
    for host, entry in hosts.items():
        if not isinstance(entry, dict):
            errors.append(f"{host}: policy entry must be an object")
            continue
        if entry.get("kind") not in KINDS:
            errors.append(f"{host}: invalid policy kind {entry.get('kind')!r}")
        if entry.get("auth") is not None and entry.get("auth") not in AUTH_MODES:
            errors.append(f"{host}: invalid auth mode {entry.get('auth')!r}")
        if entry.get("kind") == "proxy" and not isinstance(entry.get("upstreams"), list):
            errors.append(f"{host}: proxy policy requires an upstreams list")
        if entry.get("kind") == "redirect":
            if not isinstance(entry.get("target"), str) or not entry["target"].startswith("https://"):
                errors.append(f"{host}: redirect target must be an https URL string")
            if not isinstance(entry.get("status"), int) or entry["status"] not in (301, 302, 307, 308):
                errors.append(f"{host}: redirect status must be 301/302/307/308")
    return hosts, auth, policy.get("on_demand_tls_ask")


def validate_redirect(host, entry, route, policy_hosts, errors):
    prefix = f"{host}: "
    if route["proxy_count"] or route["forward_auth"] or route["basic_auth"] or route["other_auth"] or route["file_servers"]:
        errors.append(prefix + "redirect route must not include handlers other than a single redirect")
    if len(route["redirects"]) != 1:
        errors.append(prefix + f"redirect route must have exactly one redirect, found {len(route['redirects'])}")
        return
    redirect = route["redirects"][0]
    expected_status = entry["status"]
    if redirect["status"] != expected_status:
        errors.append(prefix + f"redirect status {redirect['status']!r} != expected {expected_status}")
    target = entry["target"]
    location = redirect["location"]
    if not isinstance(location, str):
        errors.append(prefix + "redirect has no Location header")
        return
    suffix = location[len(target):] if location.startswith(target) else None
    if suffix not in REDIRECT_SUFFIXES:
        errors.append(prefix + f"redirect Location {location!r} is not target {target!r} with an allowed URI suffix")
    parsed = urllib.parse.urlparse(target)
    if parsed.scheme != "https" or not parsed.netloc:
        errors.append(prefix + f"redirect target {target!r} is not an absolute https URL")
    elif parsed.netloc not in policy_hosts:
        errors.append(prefix + f"redirect target host {parsed.netloc!r} is not a declared policy host")


def validate_host(host, entry, route, server, writers, policy, auth_cfg, policy_hosts,
                  tls_automation, errors):
    prefix = f"{host}: "
    kind = entry.get("kind")
    auth = entry.get("auth")

    if kind == "redirect":
        if auth is not None:
            errors.append(prefix + "redirect policy must not declare an auth mode")
        validate_redirect(host, entry, route, policy_hosts, errors)
        return

    if kind == "static":
        if route["file_servers"] != 1:
            errors.append(prefix + f"static route must have one file_server, found {route['file_servers']}")
        if route["proxy_count"] or route["forward_auth"] or route["redirects"]:
            errors.append(prefix + "static route must not proxy, forward-auth, or redirect")
        if auth == "basic_auth":
            if len(route["basic_auth"]) != 1:
                errors.append(prefix + "basic_auth site must have exactly one http_basic authentication handler")
            elif not route["basic_auth"][0].get("accounts"):
                errors.append(prefix + "http_basic authentication has no accounts")
            if route["forward_auth"]:
                errors.append(prefix + "basic_auth site must not also have forward_auth")
            if route["other_auth"]:
                errors.append(prefix + f"unexpected auth providers: {route['other_auth']}")
        elif auth == "public":
            if route["basic_auth"] or route["forward_auth"] or route["other_auth"]:
                errors.append(prefix + "public site must not have authentication")
        else:
            errors.append(prefix + f"static site has unsupported auth mode {auth!r}")
        return

    if kind == "proxy":
        if route["proxy_count"] < 1:
            errors.append(prefix + "proxy route has no application reverse_proxy handler")
        if route["redirects"]:
            errors.append(prefix + "proxy route must not have a redirect handler")
        if route["file_servers"]:
            errors.append(prefix + "proxy route must not have a file_server handler")

        expected_upstreams = set(entry["upstreams"])
        if route["proxy_upstreams"] != expected_upstreams:
            missing = sorted(expected_upstreams - route["proxy_upstreams"])
            unexpected = sorted(route["proxy_upstreams"] - expected_upstreams)
            errors.append(prefix + f"proxy upstreams {sorted(route['proxy_upstreams'])} != expected {sorted(expected_upstreams)}"
                          + (f" (missing={missing}, unexpected={unexpected})" if missing or unexpected else ""))

        expected_auth_upstream = auth_cfg["upstream"]
        if auth == "authelia":
            if not route["forward_auth"]:
                errors.append(prefix + "authelia site has no forward_auth handler")
            for fwd in route["forward_auth"]:
                if fwd["upstreams"] != [expected_auth_upstream]:
                    errors.append(prefix + f"forward_auth upstreams {fwd['upstreams']} != [{expected_auth_upstream}]")
                if not fwd["has_handle_response"]:
                    errors.append(prefix + "forward_auth handler has no handle_response (auth bypass risk)")
            if route["basic_auth"]:
                errors.append(prefix + "authelia site unexpectedly has http_basic authentication")
            if route["other_auth"]:
                errors.append(prefix + f"unexpected auth providers: {route['other_auth']}")
        elif auth == "basic_auth":
            if len(route["basic_auth"]) != 1 or not route["basic_auth"][0].get("accounts"):
                errors.append(prefix + "basic_auth site must have exactly one populated http_basic provider")
            if route["forward_auth"]:
                errors.append(prefix + "basic_auth site unexpectedly has forward_auth")
            if route["other_auth"]:
                errors.append(prefix + f"unexpected auth providers: {route['other_auth']}")
        elif auth in ("app_auth", "public", "portal", "custom_domain_tls"):
            if route["forward_auth"]:
                errors.append(prefix + f"{auth} site must not have forward_auth")
            if route["basic_auth"]:
                errors.append(prefix + f"{auth} site must not have http_basic")
            if route["other_auth"]:
                errors.append(prefix + f"unexpected auth providers: {route['other_auth']}")
            if auth == "app_auth" and not entry.get("log"):
                errors.append(prefix + "app_auth site must declare its required access log for fail2ban")
            if auth == "custom_domain_tls":
                if host != "*":
                    errors.append(prefix + "custom_domain_tls policy is only valid for the catch-all host '*'")
        else:
            errors.append(prefix + f"proxy site has invalid auth mode {auth!r}")

        # On-demand TLS permission must be explicitly safe.
        if auth == "custom_domain_tls":
            endpoint = ((tls_automation.get("on_demand") or {}).get("permission") or {}).get("endpoint")
            expected_ask = policy.get("on_demand_tls_ask")
            if not expected_ask:
                errors.append(prefix + "policy must set on_demand_tls_ask for custom_domain_tls")
            elif endpoint != expected_ask:
                errors.append(prefix + f"on-demand TLS ask endpoint {endpoint!r} != expected {expected_ask!r}")

    if entry.get("log"):
        files = log_files_for_host(server, writers, host)
        if files != [entry["log"]]:
            errors.append(prefix + f"access log files {files} != expected [{entry['log']}]")


def run_check(compiled_path, policy_path):
    errors = []
    try:
        compiled = json.loads(Path(compiled_path).read_text())
        policy = json.loads(Path(policy_path).read_text())
    except (OSError, json.JSONDecodeError) as exc:
        print(f"Caddy policy check FAILED: {exc}", file=sys.stderr)
        return 1

    hosts_policy, auth_cfg, _ = validate_top_level(compiled, policy, errors)
    if hosts_policy is None or auth_cfg is None:
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        return 1

    servers = ((compiled.get("apps") or {}).get("http") or {}).get("servers") or {}
    if len(servers) != 1:
        errors.append(f"expected exactly one compiled HTTP server, found {len(servers)}")
    if not servers:
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        return 1
    server = next(iter(servers.values()))
    routes = server.get("routes") or []
    auth_uri = auth_cfg["forward_auth_uri"]
    writers = get_log_writers(compiled)

    route_by_host = {}
    for index, raw_route in enumerate(routes):
        route = extract_route(raw_route, index, auth_uri, errors)
        if route is None:
            continue
        if route["hosts"] == ["*"] and index != len(routes) - 1:
            errors.append(f"route {index}: catch-all route must be last")
        for host in route["hosts"]:
            if host in route_by_host:
                errors.append(f"duplicate compiled route for host {host!r}")
            else:
                route_by_host[host] = route

    policy_hosts = set(hosts_policy)
    compiled_hosts = set(route_by_host)
    for host in sorted(compiled_hosts - policy_hosts):
        errors.append(f"{host}: compiled host has no policy classification")
    for host in sorted(policy_hosts - compiled_hosts):
        errors.append(f"{host}: policy host is missing from compiled config")

    # Validate each declared host against its compiled route.
    tls_automation = ((compiled.get("apps") or {}).get("tls") or {}).get("automation") or {}
    for host in sorted(policy_hosts & compiled_hosts):
        validate_host(host, hosts_policy[host], route_by_host[host], server, writers,
                      policy, auth_cfg, policy_hosts, tls_automation, errors)

    subjects = tls_subjects(compiled)
    for host in sorted(policy_hosts):
        if host == "*":
            continue
        if not host_tls_covered(host, subjects):
            errors.append(f"{host}: not covered by compiled TLS automation subjects")

    if errors:
        print("Caddy policy check FAILED:", file=sys.stderr)
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        return 1
    print(f"Caddy policy OK: {len(policy_hosts)} hosts verified "
          f"(auth, upstreams, redirects, logs, TLS automation)")
    return 0


def main():
    default_policy = Path(__file__).resolve().parent.parent / "caddy-policy.json"
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiled", required=True, help="compiled Caddy JSON file (or - for stdin)")
    parser.add_argument("--policy", default=str(default_policy), help="policy manifest JSON path")
    args = parser.parse_args()
    if args.compiled == "-":
        import tempfile

        with tempfile.NamedTemporaryFile("w", delete=False) as tmp:
            tmp.write(sys.stdin.read())
            tmp_path = tmp.name
        try:
            return run_check(tmp_path, args.policy)
        finally:
            Path(tmp_path).unlink(missing_ok=True)
    return run_check(args.compiled, args.policy)


if __name__ == "__main__":
    sys.exit(main())
