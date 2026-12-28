#!/usr/bin/env python3
"""External black-box conformance probes for the public edge host.

Run from outside the host (laptop/CI) to verify DNS, TLS certificates, auth
gates, redirects, app fingerprints, headers and host normalization using the
real public endpoints and default certificate verification.

Expectations come from caddy-policy.json (host routing policy + external_probes).
"""

from __future__ import annotations

import argparse
import http.client
import json
import socket
import ssl
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_POLICY = ROOT / "caddy-policy.json"


def resolve_ipv4(host):
    infos = socket.getaddrinfo(host, 443, family=socket.AF_INET, type=socket.SOCK_STREAM)
    return sorted({info[4][0] for info in infos})


def tls_expiry_days(host, ctx, timeout=10):
    with socket.create_connection((host, 443), timeout=timeout) as raw:
        with ctx.wrap_socket(raw, server_hostname=host) as tls:
            cert = tls.getpeercert()
    not_after = cert.get("notAfter")
    if not not_after:
        return 0
    return (ssl.cert_time_to_seconds(not_after) - time.time()) / 86400


def https_request(host, path, method="GET", headers=None, ctx=None, timeout=10):
    conn = http.client.HTTPSConnection(host, 443, timeout=timeout, context=ctx)
    try:
        conn.putrequest(method, path, skip_host=True)
        conn.putheader("Host", (headers or {}).get("Host", host))
        conn.putheader("Connection", "close")
        for key, value in (headers or {}).items():
            if key.lower() == "host":
                continue
            conn.putheader(key, value)
        conn.endheaders()
        response = conn.getresponse()
        body = response.read()
        response_headers = {k.lower(): v for k, v in response.getheaders()}
        return response.status, response_headers, body
    finally:
        conn.close()


def http_request(host, path, timeout=10):
    conn = http.client.HTTPConnection(host, 80, timeout=timeout)
    try:
        conn.request("GET", path, headers={"Host": host, "Connection": "close"})
        response = conn.getresponse()
        body = response.read()
        headers = {k.lower(): v for k, v in response.getheaders()}
        return response.status, headers, body
    finally:
        conn.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--policy", default=str(DEFAULT_POLICY))
    parser.add_argument("--expected-ip", default=None)
    parser.add_argument("--min-cert-days", type=float, default=14.0)
    parser.add_argument("--timeout", type=float, default=10.0)
    args = parser.parse_args()

    policy = json.loads(Path(args.policy).read_text())
    hosts = policy["hosts"]
    probes_by_host = policy.get("external_probes") or {}
    expected_ip = args.expected_ip or policy.get("public_ip") or "54.37.84.33"
    ctx = ssl.create_default_context()

    errors = []
    checked = 0
    portal = [h for h, e in hosts.items() if e.get("kind") == "proxy" and e.get("auth") == "portal"]
    auth_portal = portal[0] if len(portal) == 1 else None

    def check_dns_tls(host):
        nonlocal checked
        try:
            ips = resolve_ipv4(host)
        except OSError as exc:
            errors.append(f"{host}: DNS resolution failed: {exc}")
            return False
        if ips != [expected_ip]:
            errors.append(f"{host}: DNS A={ips}, expected [{expected_ip}]")
            return False
        try:
            days = tls_expiry_days(host, ctx, timeout=args.timeout)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{host}: TLS verification failed: {exc}")
            return False
        if days < args.min_cert_days:
            errors.append(f"{host}: certificate expires in {days:.1f}d (< {args.min_cert_days}d)")
        checked += 1
        return True

    for host, entry in sorted(hosts.items()):
        if host == "*":
            continue
        wire_host = host.replace("*", "edge-conformance-probe", 1) if host.startswith("*.") else host
        if not check_dns_tls(wire_host):
            continue
        kind = entry.get("kind")
        auth = entry.get("auth")

        if host.startswith("*."):
            # Wildcard: DNS/TLS coverage only; do not send traffic to arbitrary tenant hosts.
            continue

        # Plain HTTP must redirect to HTTPS.
        try:
            status, headers, _ = http_request(wire_host, "/conformance-probe")
            if status not in (301, 302, 307, 308) or not headers.get("location", "").startswith("https://"):
                errors.append(f"{host}: HTTP :80 status={status} location={headers.get('location')!r} (expected HTTPS redirect)")
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{host}: HTTP :80 probe failed: {exc}")

        if kind == "redirect":
            path = "/conformance-probe?x=1"
            try:
                status, headers, _ = https_request(wire_host, path, ctx=ctx, timeout=args.timeout)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{host}: redirect probe failed: {exc}")
                continue
            checked += 1
            expected_location = entry["target"] + path
            if status != entry["status"]:
                errors.append(f"{host}: redirect status {status} != {entry['status']}")
            if headers.get("location") != expected_location:
                errors.append(f"{host}: redirect location {headers.get('location')!r} != {expected_location!r}")
            continue

        if kind == "static":
            try:
                status, headers, _ = https_request(
                    wire_host, "/",
                    headers={"Accept": "text/html"} if auth == "authelia" else None,
                    ctx=ctx, timeout=args.timeout,
                )
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{host}: static probe failed: {exc}")
                continue
            checked += 1
            if auth == "authelia":
                if auth_portal is None:
                    errors.append("policy: cannot identify Authelia portal host")
                else:
                    location = headers.get("location", "")
                    prefix = f"https://{auth_portal}/?rd="
                    if status != 302 or not location.startswith(prefix):
                        errors.append(f"{host}: expected 302 -> {prefix}..., got {status} {location!r}")
                if "noindex" not in headers.get("x-robots-tag", "").lower():
                    errors.append(f"{host}: missing noindex header")
            elif auth == "basic_auth":
                if status != 401:
                    errors.append(f"{host}: static status {status} != 401")
                if "basic" not in headers.get("www-authenticate", "").lower():
                    errors.append(f"{host}: missing Basic WWW-Authenticate challenge")
                if "noindex" not in headers.get("x-robots-tag", "").lower():
                    errors.append(f"{host}: missing noindex header")
            elif status >= 500:
                errors.append(f"{host}: static status {status}")
            continue

        if kind == "proxy" and auth == "authelia":
            try:
                status, headers, _ = https_request(
                    wire_host, "/", headers={"Accept": "text/html"}, ctx=ctx, timeout=args.timeout
                )
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{host}: authelia probe failed: {exc}")
                continue
            checked += 1
            if auth_portal is None:
                errors.append("policy: cannot identify Authelia portal host")
            else:
                location = headers.get("location", "")
                prefix = f"https://{auth_portal}/?rd="
                if status != 302 or not location.startswith(prefix):
                    errors.append(f"{host}: expected 302 -> {prefix}..., got {status} {location!r}")
            if "noindex" not in headers.get("x-robots-tag", "").lower():
                errors.append(f"{host}: missing noindex header")
            continue

        # app_auth/public/portal proxies need explicit fingerprints.
        probes = probes_by_host.get(host)
        if not probes:
            errors.append(f"{host}: missing external_probes policy entry")
            continue
        for probe in probes:
            path = probe["path"]
            method = probe.get("method", "GET")
            try:
                status, headers, body = https_request(wire_host, path, method=method, ctx=ctx, timeout=args.timeout)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{host}{path}: probe failed: {exc}")
                continue
            checked += 1
            if status != probe["status"]:
                errors.append(f"{host}{path}: status {status} != {probe['status']}")
            if "location_prefix" in probe and not headers.get("location", "").startswith(probe["location_prefix"]):
                errors.append(f"{host}{path}: location {headers.get('location')!r} does not start with {probe['location_prefix']!r}")
            if "body_contains" in probe and probe["body_contains"].encode() not in body:
                errors.append(f"{host}{path}: body does not contain {probe['body_contains']!r}")
            if "json_equals" in probe:
                try:
                    parsed = json.loads(body)
                except json.JSONDecodeError:
                    errors.append(f"{host}{path}: response is not JSON")
                else:
                    if parsed != probe["json_equals"]:
                        errors.append(f"{host}{path}: JSON {parsed!r} != {probe['json_equals']!r}")
            for header, needle in (probe.get("headers_contains") or {}).items():
                if needle.lower() not in headers.get(header.lower(), "").lower():
                    errors.append(f"{host}{path}: header {header} {headers.get(header.lower())!r} does not contain {needle!r}")

    # Unverified custom-domain SNI must not receive a certificate (on-demand TLS ask gate).
    try:
        tls_expiry_days("unverified-conformance.invalid", ctx, timeout=args.timeout)
        errors.append("on-demand TLS: issued a certificate for an unverified domain")
    except (ssl.SSLError, OSError):
        pass
    checked += 1

    # Trailing-dot Host (with or without an explicit port) must fail closed.
    for trailing_host in ("immich.prmcn.dynv6.net.", "immich.prmcn.dynv6.net.:443"):
        try:
            status, _, _ = https_request(
                "immich.prmcn.dynv6.net", "/",
                headers={"Host": trailing_host}, ctx=ctx, timeout=args.timeout,
            )
            checked += 1
            if status != 421:
                errors.append(f"trailing-dot Host {trailing_host!r}: status {status} != 421")
        except Exception as exc:  # noqa: BLE001
            errors.append(f"trailing-dot Host {trailing_host!r} probe failed: {exc}")

    if errors:
        print("Public conformance FAILED:", file=sys.stderr)
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        return 1
    print(f"Public conformance OK: {len([h for h in hosts if h != '*'])} hosts, {checked} checks "
          f"(DNS, TLS, HTTP->HTTPS, redirects, auth gates, app fingerprints, headers)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
