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
import re
import sys
import urllib.parse
from pathlib import Path

AUTH_MODES = {"authelia", "basic_auth", "app_auth", "public", "portal", "custom_domain_tls"}
KINDS = {"proxy", "redirect", "static"}
REDIRECT_SUFFIXES = ("", "{http.request.uri}", "{uri}")
HEADER_NAME_RE = re.compile(r"^[A-Za-z0-9-]+$")
ENV_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")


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


def extract_forward_auth_details(handler):
    """Extract the request/copy headers compiled for a forward_auth handler."""
    request_headers = (handler.get("headers") or {}).get("request") or {}
    request_sets = request_headers.get("set") or {}
    request_deletes = sorted(
        header for header in (request_headers.get("delete") or []) if isinstance(header, str)
    )
    copy_sets = {}
    copy_deletes = set()
    for node in walk_handlers(handler.get("handle_response")):
        if node.get("handler") != "headers":
            continue
        request = node.get("request") or {}
        for header in request.get("delete") or []:
            if isinstance(header, str):
                copy_deletes.add(header)
        for header, values in (request.get("set") or {}).items():
            copy_sets[header] = list(values) if isinstance(values, list) else [values]
    return {
        "request_sets": sorted(request_sets),
        "request_values": {
            header: list(values) if isinstance(values, list) else [values]
            for header, values in request_sets.items()
        },
        "request_deletes": request_deletes,
        "copy_sets": copy_sets,
        "copy_deletes": sorted(copy_deletes),
        "handle_response": handler.get("handle_response"),
    }

def validate_forward_auth_handle_response(handle_response, prefix, errors):
    """Check the forward_auth success branch that resumes the request."""
    if not isinstance(handle_response, list) or len(handle_response) != 1:
        count = len(handle_response) if isinstance(handle_response, list) else 0
        errors.append(prefix + f"forward_auth handle_response must have exactly one success branch, got {count}")
        return
    branch = handle_response[0]
    if not isinstance(branch, dict):
        errors.append(prefix + "forward_auth handle_response branch must be an object")
        return
    if branch.get("match") != {"status_code": [2]}:
        errors.append(prefix + f"forward_auth handle_response matcher {branch.get('match')!r} != {{'status_code': [2]}}")
    routes = branch.get("routes")
    if not isinstance(routes, list) or not routes:
        errors.append(prefix + "forward_auth handle_response has no routes")
        return
    kinds = sorted({node.get("handler") for node in walk_handlers(branch) if isinstance(node.get("handler"), str)})
    unexpected = [kind for kind in kinds if kind not in ("headers", "vars")]
    if unexpected:
        errors.append(prefix + f"forward_auth handle_response has unexpected handlers {unexpected}")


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
                details = extract_forward_auth_details(handler)
                forward_auth.append({
                    "upstreams": upstreams,
                    "has_handle_response": bool(handler.get("handle_response")),
                    **details,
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
        "raw": route,
    }


def match_path_pattern(pattern, path):
    """Match the path matcher subset used by this deployment.

    Caddy's path matcher is richer; unsupported patterns are rejected earlier
    by scan_nested_matches so the checker cannot silently mis-model them.
    """
    if pattern == "*":
        return True
    if pattern.endswith("/*"):
        return path.startswith(pattern[:-1])  # includes the trailing slash
    return path == pattern


def route_matcher_matches(route, path):
    match = route.get("match")
    if not match:
        return True
    if not isinstance(match, list) or len(match) != 1:
        return False
    matcher = match[0]
    if not isinstance(matcher, dict) or set(matcher) != {"path"}:
        return False
    return any(match_path_pattern(p, path) for p in matcher.get("path") or [])


def parse_header_gate_matcher(matcher):
    """Return the header name for a `not header NAME [VALUE]` matcher, or None."""
    if not isinstance(matcher, dict) or set(matcher) != {"not"}:
        return None
    inner = matcher.get("not")
    if not isinstance(inner, list) or len(inner) != 1 or not isinstance(inner[0], dict):
        return None
    if set(inner[0]) != {"header"}:
        return None
    headers = inner[0].get("header")
    if not isinstance(headers, dict) or len(headers) != 1:
        return None
    name, values = next(iter(headers.items()))
    if not isinstance(values, list) or len(values) != 1:
        return None
    if not isinstance(values[0], str) or not values[0]:
        return None
    return name


def scan_nested_matches(node, errors, path="route", allow_trailing_dot_guard=False,
                        allow_header_gate=None):
    """Scan request-path route objects for unsupported matchers/path patterns."""
    if isinstance(node, list):
        for i, item in enumerate(node):
            scan_nested_matches(item, errors, f"{path}[{i}]", allow_trailing_dot_guard,
                                allow_header_gate)
        return
    if isinstance(node, dict):
        if isinstance(node.get("handler"), str):
            typ = node["handler"]
            if typ in ("reverse_proxy",):
                # Do not descend into handle_response (response matchers there
                # are Caddy's forward_auth header-copy machinery, not routing).
                return
        if "match" in node:
            match = node["match"]
            if not isinstance(match, list) or len(match) != 1 or not isinstance(match[0], dict):
                errors.append(f"{path}: unsupported nested match shape")
                return
            matcher = match[0]
            gate_header = parse_header_gate_matcher(matcher)
            if gate_header is not None and allow_header_gate is not None and \
                    gate_header.lower() == allow_header_gate["header"].lower():
                pass
            elif set(matcher) == {"header_regexp"} and allow_trailing_dot_guard:
                header_re = matcher.get("header_regexp")
                host_re = header_re.get("Host") if isinstance(header_re, dict) else None
                if not isinstance(header_re, dict) or set(header_re) != {"Host"} or not isinstance(host_re, dict):
                    errors.append(f"{path}: unsupported header_regexp guard shape")
                    return
                if host_re.get("pattern") != r"\.(:[0-9]+)?$":
                    errors.append(f"{path}: trailing-dot guard must match Host regexp \\.(:[0-9]+)?$")
                    return
            elif set(matcher) != {"path"}:
                errors.append(f"{path}: unsupported nested matcher keys {sorted(matcher)} (only path/trailing-dot guard are modeled)")
                return
            else:
                patterns = matcher.get("path")
                if not isinstance(patterns, list) or not patterns or not all(isinstance(p, str) and p for p in patterns):
                    errors.append(f"{path}: invalid nested path matcher")
                    return
                for pattern in patterns:
                    if pattern == "*":
                        continue
                    if pattern.endswith("/*"):
                        if "*" in pattern[:-2] or not pattern.startswith("/"):
                            errors.append(f"{path}: unsupported path pattern {pattern!r}")
                    elif "*" in pattern or not pattern.startswith("/"):
                        errors.append(f"{path}: unsupported path pattern {pattern!r}")
        for key in ("handle", "routes"):
            child = node.get(key)
            if isinstance(child, list):
                for i, item in enumerate(child):
                    scan_nested_matches(item, errors, f"{path}/{key}[{i}]", allow_trailing_dot_guard,
                                        allow_header_gate)


ROUTING_HANDLERS = {"reverse_proxy", "file_server", "static_response", "redir", "subroute", "authentication"}


def route_can_route(route):
    """Return True if a matched route object can select a response upstream.

    Header/encode-only routes (for example a path-scoped Cache-Control header)
    are not part of the request routing partition.
    """
    for handler in route.get("handle") or []:
        if isinstance(handler, dict) and handler.get("handler") in ROUTING_HANDLERS:
            return True
    return False


def collect_nested_path_patterns(node, patterns):
    """Collect path matcher patterns from routing route objects."""
    if isinstance(node, list):
        for item in node:
            collect_nested_path_patterns(item, patterns)
        return
    if isinstance(node, dict):
        if isinstance(node.get("handler"), str) and node.get("handler") == "reverse_proxy":
            return
        if "match" in node and route_can_route(node):
            for matcher in node.get("match") or []:
                if isinstance(matcher, dict) and "path" in matcher:
                    patterns.update(matcher["path"])
        for key in ("handle", "routes"):
            child = node.get(key)
            if isinstance(child, list):
                for item in child:
                    collect_nested_path_patterns(item, patterns)


def eval_handlers(handlers, path, method, ctx, auth_uri):
    """Evaluate a compiled Caddy handler list for a path/method probe.

    Returns the terminal outcome or None when the handler list is
    non-terminal (headers/rewrite/auth gate only).
    """
    for handler in handlers or []:
        if not isinstance(handler, dict):
            continue
        kind = handler.get("handler")
        if kind in ("headers", "encode", "vars", "variables"):
            continue
        if kind == "rewrite":
            if handler.get("strip_path_prefix"):
                ctx["strip_prefix"].append(handler["strip_path_prefix"])
            if handler.get("uri"):
                ctx["rewrite_uri"].append(handler["uri"])
            continue
        if kind == "authentication":
            providers = handler.get("providers") or {}
            if "http_basic" in providers:
                ctx["basic_auth"] = True
            continue
        if kind == "reverse_proxy":
            rewrite_uri = (handler.get("rewrite") or {}).get("uri")
            if rewrite_uri == auth_uri:
                ctx["forward_auth"] = True
                continue
            upstreams = sorted({
                u.get("dial")
                for u in handler.get("upstreams", [])
                if isinstance(u, dict) and u.get("dial")
            })
            return {
                "type": "proxy",
                "upstreams": upstreams,
                "auth": {"forward_auth": ctx["forward_auth"], "basic_auth": ctx["basic_auth"]},
                "strip_prefix": list(ctx["strip_prefix"]),
                "rewrite_uri": list(ctx["rewrite_uri"]),
            }
        if kind == "static_response":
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
                return {"type": "redirect", "status": status, "location": location}
            return {
                "type": "respond",
                "status": status,
                "auth": {"forward_auth": ctx["forward_auth"], "basic_auth": ctx["basic_auth"]},
            }
        if kind == "file_server":
            return {"type": "static"}
        if kind == "subroute":
            outcome = eval_routes(handler.get("routes") or [], path, method, ctx, auth_uri)
            if outcome is not None:
                return outcome
            continue
        # Ignore purely non-terminal handlers we do not model.
    return None


def eval_routes(routes, path, method, ctx, auth_uri):
    matched_groups = set()
    for route in routes or []:
        if not isinstance(route, dict):
            continue
        if not route_matcher_matches(route, path):
            continue
        group = route.get("group")
        if group is not None:
            if group in matched_groups:
                continue
            matched_groups.add(group)
        outcome = eval_handlers(route.get("handle") or [], path, method, ctx, auth_uri)
        if outcome is not None:
            return outcome
    return None


def generated_probe_paths(rules):
    paths = {"/", "/__policy_probe__"}
    for rule in rules:
        for pattern in rule.get("match") or []:
            if pattern == "*":
                continue
            if pattern.endswith("/*"):
                base = pattern[:-2]
                paths.update({base, base + "/", base + "/x", base + "/nested/y"})
            else:
                paths.update({pattern, pattern + "/", pattern + "/x"})
    return sorted(paths)


def validate_trailing_dot_guard(route, expected_status, errors, host):
    guards = []

    def find(node):
        if isinstance(node, list):
            for item in node:
                find(item)
            return
        if not isinstance(node, dict):
            return
        if node.get("handler") == "reverse_proxy":
            return
        if any(isinstance(m, dict) and "header_regexp" in m for m in node.get("match") or []):
            guards.append(node)
        for key in ("handle", "routes"):
            if isinstance(node.get(key), list):
                find(node[key])

    find(route["raw"].get("handle") or [])
    if not guards:
        errors.append(f"{host}: missing trailing-dot reject guard")
        return
    for guard in guards:
        handlers = list(walk_handlers(guard.get("handle") or []))
        forbidden = [h.get("handler") for h in handlers if h.get("handler") in ("reverse_proxy", "file_server", "authentication")]
        if forbidden:
            errors.append(f"{host}: trailing-dot guard has unsafe handlers {forbidden}")
        statuses = []
        for handler in handlers:
            if handler.get("handler") == "static_response":
                try:
                    statuses.append(int(handler.get("status_code")))
                except (TypeError, ValueError):
                    statuses.append(handler.get("status_code"))
        if statuses != [expected_status]:
            errors.append(f"{host}: trailing-dot guard statuses {statuses} != [{expected_status}]")


def validate_header_gate(host, entry, route, errors):
    prefix = f"{host}: "
    gate = entry.get("header_gate")
    if gate is None:
        return
    expected_header = gate["header"].lower()
    expected_status = gate["status"]
    matched = []

    def contains_proxy(node):
        if isinstance(node, dict):
            if node.get("handler") == "reverse_proxy":
                return True
            return any(contains_proxy(v) for k, v in node.items() if k in ("handle", "routes"))
        if isinstance(node, list):
            return any(contains_proxy(v) for v in node)
        return False

    def visit_routes(node):
        if isinstance(node, dict):
            for value in node.values():
                visit_routes(value)
            return
        if not isinstance(node, list):
            return
        gate_indexes = []
        first_proxy = None
        for i, item in enumerate(node):
            if isinstance(item, dict):
                match = item.get("match")
                matcher = match[0] if isinstance(match, list) and len(match) == 1 else None
                header = parse_header_gate_matcher(matcher) if matcher is not None else None
                if header is not None:
                    if header.lower() != expected_header:
                        errors.append(prefix + f"header gate header {header!r} != expected {expected_header!r}")
                    else:
                        matched.append(item)
                        gate_indexes.append(i)
                        handlers = item.get("handle") or []
                        if len(handlers) != 1 or not isinstance(handlers[0], dict) or \
                                handlers[0].get("handler") != "static_response":
                            errors.append(prefix + "header gate route must contain exactly one static_response")
                        else:
                            status = handlers[0].get("status_code")
                            try:
                                status = int(status)
                            except (TypeError, ValueError):
                                pass
                            if status != expected_status:
                                errors.append(prefix + f"header gate status {status!r} != expected {expected_status}")
                if first_proxy is None and contains_proxy(item):
                    first_proxy = i
            visit_routes(item)
        if gate_indexes and first_proxy is not None and min(gate_indexes) > first_proxy:
            errors.append(prefix + "header gate route must precede the reverse_proxy route")

    visit_routes(route["raw"])
    if len(matched) != 1:
        errors.append(prefix + f"expected exactly one header gate route for {gate['header']!r}, found {len(matched)}")


def validate_paths(host, entry, route, server, auth_cfg, errors):
    """Validate path/method routing and auth inheritance for a proxy host."""
    prefix = f"{host}: "
    kind = entry["kind"]
    auth_mode = entry.get("auth")

    # Scan all request routing matchers: unsupported method/header/expression
    # matchers must fail rather than be silently ignored.
    reject_status = entry.get("reject_trailing_dot_status")
    scan_nested_matches(
        route["raw"].get("handle") or [],
        errors,
        f"{host} route",
        allow_trailing_dot_guard=bool(reject_status),
        allow_header_gate=entry.get("header_gate"),
    )
    if reject_status:
        validate_trailing_dot_guard(route, reject_status, errors, host)
    compiled_patterns = set()
    collect_nested_path_patterns(route["raw"].get("handle") or [], compiled_patterns)

    if kind != "proxy":
        if compiled_patterns:
            errors.append(prefix + f"unexpected path matchers on {kind} route: {sorted(compiled_patterns)}")
        return 0

    rules = entry.get("paths")
    if rules is None:
        rules = [{"upstreams": entry.get("upstreams", [])}]
    if not isinstance(rules, list) or not rules:
        errors.append(prefix + "paths must be a non-empty list when specified")
        return 0
    expected_patterns = set()
    for i, rule in enumerate(rules):
        if not isinstance(rule, dict):
            errors.append(prefix + f"paths[{i}] must be an object")
            continue
        if "respond" in rule:
            if any(key in rule for key in ("upstreams", "strip_prefix", "rewrite_uri")):
                errors.append(prefix + f"paths[{i}]: respond cannot be combined with upstreams, strip_prefix, or rewrite_uri")
            status = rule["respond"]
            if isinstance(status, bool) or not isinstance(status, int) or not 400 <= status < 500:
                errors.append(prefix + f"paths[{i}].respond must be a 4xx integer status")
        else:
            if not isinstance(rule.get("upstreams"), list) or not rule["upstreams"]:
                errors.append(prefix + f"paths[{i}] must be an object with a non-empty upstreams list or a respond status")
                continue
            if "strip_prefix" in rule and not isinstance(rule["strip_prefix"], str):
                errors.append(prefix + f"paths[{i}].strip_prefix must be a string")
            if "rewrite_uri" in rule and not isinstance(rule["rewrite_uri"], str):
                errors.append(prefix + f"paths[{i}].rewrite_uri must be a string")
        match = rule.get("match")
        if match is not None:
            if not isinstance(match, list) or not match or not all(isinstance(p, str) and p for p in match):
                errors.append(prefix + f"paths[{i}].match must be a non-empty list of strings")
                continue
            for pattern in match:
                if pattern == "*":
                    errors.append(prefix + f"paths[{i}]: use a rule without match for catch-all")
                    continue
                if pattern.endswith("/*"):
                    if "*" in pattern[:-2] or not pattern.startswith("/"):
                        errors.append(prefix + f"paths[{i}]: unsupported pattern {pattern!r}")
                        continue
                elif "*" in pattern or not pattern.startswith("/"):
                    errors.append(prefix + f"paths[{i}]: unsupported pattern {pattern!r}")
                    continue
                expected_patterns.add(pattern)

    if compiled_patterns != expected_patterns:
        missing = sorted(expected_patterns - compiled_patterns)
        unexpected = sorted(compiled_patterns - expected_patterns)
        errors.append(prefix + f"path matchers {sorted(compiled_patterns)} != policy {sorted(expected_patterns)}"
                      + (f" (missing={missing}, unexpected={unexpected})" if missing or unexpected else ""))

    probe_count = 0
    for path in generated_probe_paths(rules):
        expected_rule = None
        for rule in rules:
            match = rule.get("match") or []
            if not match or any(match_path_pattern(p, path) for p in match):
                expected_rule = rule
                break
        if expected_rule is None:
            errors.append(prefix + f"no policy route for probe path {path!r}")
            continue
        for method in ("GET", "POST", "HEAD", "OPTIONS"):
            ctx = {"forward_auth": False, "basic_auth": False, "strip_prefix": [], "rewrite_uri": []}
            outcome = eval_handlers(route["raw"].get("handle") or [], path, method, ctx, auth_cfg["forward_auth_uri"])
            probe_count += 1
            label = f"{method} {path}"
            expected_auth = {
                "forward_auth": auth_mode == "authelia",
                "basic_auth": auth_mode == "basic_auth",
            }
            if "respond" in expected_rule:
                if outcome is None or outcome.get("type") != "respond":
                    errors.append(prefix + f"{label}: expected respond {expected_rule['respond']}, got {outcome!r}")
                    continue
                if outcome.get("status") != expected_rule["respond"]:
                    errors.append(prefix + f"{label}: respond status {outcome.get('status')} != {expected_rule['respond']}")
                if outcome.get("auth") != expected_auth:
                    errors.append(prefix + f"{label}: auth {outcome.get('auth')} != expected {expected_auth}")
                continue
            if outcome is None or outcome.get("type") != "proxy":
                errors.append(prefix + f"{label}: expected proxy outcome, got {outcome!r}")
                continue
            expected_upstreams = sorted(set(expected_rule["upstreams"]))
            if sorted(outcome["upstreams"]) != expected_upstreams:
                errors.append(prefix + f"{label}: upstreams {outcome['upstreams']} != expected {expected_upstreams}")
            if outcome["auth"] != expected_auth:
                errors.append(prefix + f"{label}: auth {outcome['auth']} != expected {expected_auth}")
            expected_strip = [expected_rule["strip_prefix"]] if expected_rule.get("strip_prefix") else []
            if outcome["strip_prefix"] != expected_strip:
                errors.append(prefix + f"{label}: strip_prefix {outcome['strip_prefix']} != expected {expected_strip}")
            expected_rewrite = [expected_rule["rewrite_uri"]] if expected_rule.get("rewrite_uri") else []
            if outcome["rewrite_uri"] != expected_rewrite:
                errors.append(prefix + f"{label}: rewrite_uri {outcome['rewrite_uri']} != expected {expected_rewrite}")
    return probe_count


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
    for key in ("copy_headers", "forward_request_headers"):
        value = auth.get(key)
        if not isinstance(value, list) or not value or not all(isinstance(v, str) and v for v in value):
            errors.append(f"policy: authelia.{key} must be a non-empty list of header names")
    forward_values = auth.get("forward_request_values")
    if not isinstance(forward_values, dict) or not forward_values or not all(
        isinstance(k, str) and k and isinstance(v, str) and v for k, v in forward_values.items()
    ):
        errors.append("policy: authelia.forward_request_values must be a non-empty string-to-string object")
    elif isinstance(auth.get("forward_request_headers"), list) and set(auth["forward_request_headers"]) != set(forward_values):
        errors.append("policy: authelia.forward_request_values must have the same headers as forward_request_headers")
    hosts = policy.get("hosts")
    if not isinstance(hosts, dict) or not hosts:
        errors.append("policy: hosts must be a non-empty object")
        return None, None, None
    if "public_ip" in policy and not isinstance(policy["public_ip"], str):
        errors.append("policy: public_ip must be a string")
    probes = policy.get("external_probes")
    if probes is not None:
        if not isinstance(probes, dict):
            errors.append("policy: external_probes must be an object")
            probes = {}
        for host, host_probes in probes.items():
            if host not in hosts:
                errors.append(f"external_probes: host {host!r} is not declared in hosts")
            if not isinstance(host_probes, list) or not host_probes:
                errors.append(f"external_probes.{host}: must be a non-empty list")
                continue
            for i, probe in enumerate(host_probes):
                where = f"external_probes.{host}[{i}]"
                if not isinstance(probe, dict) or not isinstance(probe.get("path"), str) or not probe["path"].startswith("/"):
                    errors.append(f"{where}: path must start with '/'")
                    continue
                status = probe.get("status")
                if not isinstance(status, int) or not 100 <= status <= 599:
                    errors.append(f"{where}: status must be an HTTP status integer")
                for key in ("location_prefix", "body_contains"):
                    if key in probe and not isinstance(probe[key], str):
                        errors.append(f"{where}: {key} must be a string")
                if "headers_contains" in probe:
                    value = probe["headers_contains"]
                    if not isinstance(value, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in value.items()):
                        errors.append(f"{where}: headers_contains must be a string-to-string object")
    for host, entry in hosts.items():
        if host.startswith("*"):
            continue
        if isinstance(entry, dict) and entry.get("kind") == "proxy" and entry.get("auth") != "authelia":
            if not isinstance(probes, dict) or host not in probes:
                errors.append(f"{host}: non-authelia proxy host requires an external_probes entry")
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
        if "reject_trailing_dot_status" in entry:
            if host != "*":
                errors.append(f"{host}: reject_trailing_dot_status is only valid on the catch-all host '*'")
            status = entry["reject_trailing_dot_status"]
            if not isinstance(status, int) or not 400 <= status < 500:
                errors.append(f"{host}: reject_trailing_dot_status must be a 4xx integer")
        if "header_gate" in entry:
            gate = entry["header_gate"]
            if entry.get("kind") != "proxy":
                errors.append(f"{host}: header_gate is only valid on proxy hosts")
            if not isinstance(gate, dict) or set(gate) != {"header", "env", "status"}:
                errors.append(f"{host}: header_gate must have exactly header, env and status")
            else:
                if not isinstance(gate["header"], str) or not HEADER_NAME_RE.match(gate["header"]):
                    errors.append(f"{host}: invalid header_gate.header {gate['header']!r}")
                if not isinstance(gate["env"], str) or not ENV_NAME_RE.match(gate["env"]):
                    errors.append(f"{host}: invalid header_gate.env {gate['env']!r}")
                status = gate["status"]
                if isinstance(status, bool) or not isinstance(status, int) or not 400 <= status < 500:
                    errors.append(f"{host}: header_gate.status must be a 4xx integer")
            if entry.get("paths") is not None:
                errors.append(f"{host}: header_gate requires the default catch-all proxy body")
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
            expected_request_headers = set(auth_cfg.get("forward_request_headers") or [])
            expected_request_values = {
                header: [value]
                for header, value in (auth_cfg.get("forward_request_values") or {}).items()
            }
            expected_strip_headers = set(auth_cfg.get("strip_request_headers") or [])
            expected_copy_headers = set(auth_cfg.get("copy_headers") or [])
            for fwd in route["forward_auth"]:
                if fwd["upstreams"] != [expected_auth_upstream]:
                    errors.append(prefix + f"forward_auth upstreams {fwd['upstreams']} != [{expected_auth_upstream}]")
                if not fwd["has_handle_response"]:
                    errors.append(prefix + "forward_auth handler has no handle_response (auth bypass risk)")
                else:
                    validate_forward_auth_handle_response(fwd.get("handle_response"), prefix, errors)
                if set(fwd["request_sets"]) != expected_request_headers:
                    errors.append(prefix + f"forward_auth request headers {fwd['request_sets']} != expected {sorted(expected_request_headers)}")
                if fwd.get("request_values") != expected_request_values:
                    errors.append(prefix + f"forward_auth request header values {fwd.get('request_values')} != expected {expected_request_values}")
                if set(fwd["request_deletes"]) != expected_strip_headers:
                    errors.append(prefix + f"forward_auth stripped request headers {fwd['request_deletes']} != expected {sorted(expected_strip_headers)}")
                actual_copy = set(fwd["copy_sets"])
                if actual_copy != expected_copy_headers:
                    errors.append(prefix + f"forward_auth copied headers {sorted(actual_copy)} != expected {sorted(expected_copy_headers)}")
                for header in expected_copy_headers:
                    expected_value = [f"{{http.reverse_proxy.header.{header}}}"]
                    if fwd["copy_sets"].get(header) != expected_value:
                        errors.append(prefix + f"forward_auth copy value for {header} is {fwd['copy_sets'].get(header)!r}, expected {expected_value}")
                    if header not in fwd["copy_deletes"]:
                        errors.append(prefix + f"forward_auth does not strip client-supplied {header} before copying")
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
                if not entry.get("reject_trailing_dot_status"):
                    errors.append(prefix + "custom_domain_tls policy must declare reject_trailing_dot_status")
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
    validate_header_gate(host, entry, route, errors)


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
    probe_count = 0
    for host in sorted(policy_hosts & compiled_hosts):
        validate_host(host, hosts_policy[host], route_by_host[host], server, writers,
                      policy, auth_cfg, policy_hosts, tls_automation, errors)
        probe_count += validate_paths(host, hosts_policy[host], route_by_host[host], server,
                                      auth_cfg, errors)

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
          f"(auth, headers, upstreams, paths, redirects, logs, TLS automation; "
          f"{probe_count} host/path/method probes)")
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
