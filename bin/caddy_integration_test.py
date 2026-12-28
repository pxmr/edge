#!/usr/bin/env python3
"""Run the compiled Caddy config against real Caddy + mock upstreams.

This is the behavioral companion to bin/caddy_policy.py: it starts the real
edge-caddy image with the compiled Caddy JSON (adapted from this repo), rewrites
upstream dials to local mock HTTP servers, and verifies routing/auth/header
outcomes for policy-derived host/path/method probes.

Requires Docker and the edge-caddy image (IMAGE env or --image).
"""

from __future__ import annotations

import argparse
import copy
import http.client
import http.server
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from pathlib import Path

from caddy_policy import generated_probe_paths, match_path_pattern

ROOT = Path(__file__).resolve().parent.parent


def docker(*args, **kwargs):
    return subprocess.run(["docker", *args], text=True, capture_output=True, **kwargs)


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class FileRecorder:
    """Read mock request records written by the mock container."""

    def __init__(self, path):
        self.path = path

    def _records(self):
        if not self.path.exists():
            return []
        records = []
        for line in self.path.read_text().splitlines():
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        return records

    def snapshot(self):
        return len(self._records())

    def since(self, index):
        return self._records()[index:]


MOCK_SERVER = r'''
import http.server
import json
import threading
import time
import urllib.parse

PORTS = json.load(open("/mock/ports.json"))
LOG = "/mock/requests.log"
lock = threading.Lock()


def record(entry):
    with lock:
        with open(LOG, "a") as handle:
            handle.write(json.dumps(entry) + "\n")


def make_handler(service):
    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):
            pass

        def _handle(self):
            headers = {k.lower(): v for k, v in self.headers.items()}
            length = int(headers.get("content-length") or 0)
            if length:
                self.rfile.read(length)
            record({
                "service": service,
                "method": self.command,
                "path": self.path,
                "headers": headers,
            })
            path_only = self.path.split("?", 1)[0]
            if service == "authelia:9091" and path_only == "/api/authz/forward-auth":
                mode = headers.get("x-test-auth", "").lower()
                if mode == "deny":
                    self.send(401, {"Content-Type": "application/json"}, b'{"status":"denied"}')
                elif mode == "error":
                    self.send(503, {"Content-Type": "application/json"}, b'{"status":"unavailable"}')
                else:
                    self.send(200, {
                        "Content-Type": "application/json",
                        "Remote-User": "auth-user",
                        "Remote-Email": "auth@example.test",
                        "Remote-Groups": "users,admins",
                        "Remote-Name": "Auth User",
                    }, b'{"ok":true}')
                return
            if headers.get("x-test-upstream", "").lower() == "abort":
                self.close_connection = True
                return
            if headers.get("x-test-login-fail", "").lower() == "yes":
                status = None
                if service == "immich-server:2283" and urllib.parse.unquote(path_only).lower().rstrip("/") == "/api/auth/login":
                    status = 401
                elif service == "seafile:80" and urllib.parse.unquote(path_only) == "/api2/auth-token/":
                    status = 400
                elif service == "seafile:80" and urllib.parse.unquote(path_only) == "/api2/client-login/":
                    status = 403
                elif service == "karakeep:3000" and urllib.parse.unquote(path_only).lower().rstrip("/") == "/api/auth/sign-in/email":
                    status = 401
                elif service == "172.20.0.1:4096":
                    status = 401
                if status is not None:
                    self.send(status, {"Content-Type": "application/json"}, b'{"error":"login failed"}')
                    return
            payload = json.dumps({
                "service": service,
                "method": self.command,
                "path": self.path,
                "headers": headers,
            }).encode()
            self.send(200, {"Content-Type": "application/json"}, payload)

        def do_GET(self):
            self._handle()

        def do_POST(self):
            self._handle()

        def do_HEAD(self):
            self._handle()

        def do_OPTIONS(self):
            self._handle()

        def send(self, code, headers, body):
            self.send_response(code)
            for key, value in headers.items():
                self.send_header(key, value)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if self.command != "HEAD":
                try:
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    pass

    return Handler


servers = []
for port, service in PORTS.items():
    server = http.server.ThreadingHTTPServer(("0.0.0.0", int(port)), make_handler(service))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    servers.append(server)

open("/mock/ready", "w").write("ready\n")
while True:
    time.sleep(3600)
'''


def collect_dials(node, dials):
    if isinstance(node, dict):
        if node.get("handler") == "reverse_proxy":
            for upstream in node.get("upstreams", []):
                if isinstance(upstream, dict) and upstream.get("dial"):
                    dials.add(upstream["dial"])
        for value in node.values():
            collect_dials(value, dials)
    elif isinstance(node, list):
        for value in node:
            collect_dials(value, dials)


def rewrite_dials(node, mapping):
    if isinstance(node, dict):
        if node.get("handler") == "reverse_proxy":
            for upstream in node.get("upstreams", []):
                if isinstance(upstream, dict) and upstream.get("dial") in mapping:
                    upstream["dial"] = mapping[upstream["dial"]]
        for value in node.values():
            rewrite_dials(value, mapping)
    elif isinstance(node, list):
        for value in node:
            rewrite_dials(value, mapping)


def make_test_config(compiled, dial_mapping):
    config = copy.deepcopy(compiled)
    apps = config.setdefault("apps", {})
    apps.pop("tls", None)
    servers = apps.get("http", {}).get("servers") or {}
    if len(servers) != 1:
        raise RuntimeError(f"expected one http server, found {len(servers)}")
    server = next(iter(servers.values()))
    server["listen"] = [":8080"]
    server["automatic_https"] = {"disable": True}
    server.pop("tls_connection_policies", None)
    rewrite_dials(config, dial_mapping)
    return config


def http_request(port, host, path, method="GET", headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
    conn.putrequest(method, path, skip_host=True)
    conn.putheader("Host", host)
    conn.putheader("Connection", "close")
    for key, value in (headers or {}).items():
        conn.putheader(key, value)
    if method in ("POST", "PUT", "PATCH"):
        conn.putheader("Content-Length", "0")
    conn.endheaders()
    response = conn.getresponse()
    body = response.read()
    response_headers = {k.lower(): v for k, v in response.getheaders()}
    status = response.status
    conn.close()
    return status, response_headers, body


def expected_rule(rules, path):
    for rule in rules:
        patterns = rule.get("match") or []
        if not patterns or any(match_path_pattern(p, path) for p in patterns):
            return rule
    return None


def raw_request(port, payload, timeout=3):
    with socket.create_connection(("127.0.0.1", port), timeout=timeout) as sock:
        sock.sendall(payload)
        try:
            sock.shutdown(socket.SHUT_WR)
        except OSError:
            pass
        sock.settimeout(timeout)
        chunks = []
        try:
            while True:
                data = sock.recv(4096)
                if not data:
                    break
                chunks.append(data)
        except (socket.timeout, ConnectionResetError):
            pass
        return b"".join(chunks)


def wait_ready(port, container, timeout=15.0):
    deadline = time.time() + timeout
    last_error = None
    while time.time() < deadline:
        try:
            status, _, _ = http_request(port, "auth.prmcn.dynv6.net", "/")
            if status == 200:
                return
            last_error = f"readiness status {status}"
        except Exception as exc:  # noqa: BLE001
            last_error = repr(exc)
        inspect = docker("inspect", "-f", "{{.State.Running}}", container)
        if inspect.returncode != 0 or inspect.stdout.strip() != "true":
            logs = docker("logs", container)
            raise RuntimeError(f"Caddy test container exited early:\n{logs.stdout}\n{logs.stderr}")
        time.sleep(0.1)
    logs = docker("logs", container)
    raise RuntimeError(f"Caddy test container not ready after {timeout}s ({last_error}):\n{logs.stdout}\n{logs.stderr}")


def run_suite(image, policy_path):
    policy = json.loads(policy_path.read_text())
    hosts = policy["hosts"]
    errors = []
    gate_key = os.environ.get("OPENCODE_GATE_KEY", "integration-test-gate-key")

    # Generate an ephemeral basic-auth hash if the caller did not provide one.
    temp_files = []
    auth_file = Path(os.environ.get("STATS_AUTH_FILE", "/etc/edge/stats-auth"))
    if not auth_file.is_file() or auth_file.stat().st_size == 0:
        hashed = docker("run", "--rm", image, "caddy", "hash-password", "--plaintext", "integration-test")
        if hashed.returncode != 0:
            raise RuntimeError(f"failed to hash test password:\n{hashed.stdout}\n{hashed.stderr}")
        auth_file = Path(tempfile.NamedTemporaryFile("w", delete=False).name)
        auth_file.write(hashed.stdout.strip() + "\n")
        temp_files.append(auth_file)

    log_dir = Path(tempfile.mkdtemp(prefix="caddy-policy-logs-"))
    os.chmod(log_dir, 0o777)
    config_file = Path(tempfile.NamedTemporaryFile("w", suffix=".json", delete=False).name)
    temp_files.append(config_file)

    adapt = docker(
        "run", "--rm",
        "-e", f"OPENCODE_GATE_KEY={gate_key}",
        "-v", f"{auth_file}:/etc/edge/stats-auth:ro",
        "-v", f"{ROOT / 'Caddyfile'}:/etc/caddy/Caddyfile:ro",
        "-v", f"{ROOT / 'sites'}:/etc/caddy/sites:ro",
        "-v", f"{ROOT / 'snippets'}:/etc/caddy/snippets:ro",
        image,
        "caddy", "adapt", "--config", "/etc/caddy/Caddyfile", "--adapter", "caddyfile",
    )
    if adapt.returncode != 0:
        raise RuntimeError(f"caddy adapt failed:\n{adapt.stdout}\n{adapt.stderr}")
    compiled = json.loads(adapt.stdout)

    dials = set()
    collect_dials(compiled, dials)
    sorted_dials = sorted(dials)
    mock_ports = {dial: 18000 + i for i, dial in enumerate(sorted_dials)}
    dial_mapping = {dial: f"mock:{port}" for dial, port in mock_ports.items()}
    config_file.write_text(json.dumps(make_test_config(compiled, dial_mapping)))

    workdir = Path(tempfile.mkdtemp(prefix="caddy-policy-mock-"))
    os.chmod(workdir, 0o777)
    (workdir / "mock_server.py").write_text(MOCK_SERVER)
    (workdir / "ports.json").write_text(json.dumps({str(port): dial for dial, port in mock_ports.items()}))
    (workdir / "requests.log").write_text("")
    recorder = FileRecorder(workdir / "requests.log")

    network = f"caddy-policy-net-{os.getpid()}"
    mock_container = f"caddy-policy-mock-{os.getpid()}"
    mock_image = os.environ.get("MOCK_IMAGE", "python:3.12-alpine")
    container = f"caddy-policy-test-{os.getpid()}"
    port = free_port()
    try:
        created = docker("network", "create", network)
        if created.returncode != 0:
            raise RuntimeError(f"failed to create test network:\n{created.stdout}\n{created.stderr}")
        mock = docker(
            "run", "-d", "--name", mock_container,
            "--network", network, "--network-alias", "mock",
            "-v", f"{workdir}:/mock",
            mock_image, "python", "/mock/mock_server.py",
        )
        if mock.returncode != 0:
            raise RuntimeError(f"failed to start mock upstreams:\n{mock.stdout}\n{mock.stderr}")
        deadline = time.time() + 20
        while not (workdir / "ready").exists():
            inspect = docker("inspect", "-f", "{{.State.Running}}", mock_container)
            if inspect.returncode != 0 or inspect.stdout.strip() != "true":
                logs = docker("logs", mock_container)
                raise RuntimeError(f"mock container exited early:\n{logs.stdout}\n{logs.stderr}")
            if time.time() > deadline:
                logs = docker("logs", mock_container)
                raise RuntimeError(f"mock container not ready:\n{logs.stdout}\n{logs.stderr}")
            time.sleep(0.1)

        started = docker(
            "run", "-d", "--name", container,
            "--network", network,
            "-p", f"127.0.0.1:{port}:8080",
            "-v", f"{config_file}:/etc/caddy/test.json:ro",
            "-v", f"{auth_file}:/etc/edge/stats-auth:ro",
            "-v", f"{log_dir}:/var/log/caddy",
            image,
            "caddy", "run", "--config", "/etc/caddy/test.json",
        )
        if started.returncode != 0:
            raise RuntimeError(f"failed to start Caddy test container:\n{started.stdout}\n{started.stderr}")
        wait_ready(port, container)

        request_count = 0
        auth_path = "/api/authz/forward-auth"
        for host, entry in sorted(hosts.items()):
            wire_host = "policy-probe.invalid" if host == "*" else host.replace("*", "policy-probe", 1)
            kind = entry["kind"]
            prefix = f"{host}: "

            if kind == "redirect":
                for method in ("GET", "POST"):
                    path = "/some/path?x=1"
                    status, headers, _ = http_request(port, wire_host, path, method)
                    request_count += 1
                    expected_location = entry["target"] + path
                    if status != entry["status"]:
                        errors.append(prefix + f"{method} {path}: status {status} != {entry['status']}")
                    if headers.get("location") != expected_location:
                        errors.append(prefix + f"{method} {path}: location {headers.get('location')!r} != {expected_location!r}")
                continue

            if kind == "static":
                before = recorder.snapshot()
                status, _, _ = http_request(port, wire_host, "/", "GET")
                request_count += 1
                if status != 401:
                    errors.append(prefix + f"unauthenticated static request status {status} != 401")
                if recorder.since(before):
                    errors.append(prefix + "static/basic-auth request reached an upstream unexpectedly")
                continue

            # Proxy host: exercise every declared path rule boundary x method.
            rules = entry.get("paths") or [{"upstreams": entry.get("upstreams", [])}]
            methods = ("GET", "POST")
            for path in generated_probe_paths(rules):
                rule = expected_rule(rules, path)
                if rule is None or ("upstreams" not in rule and "respond" not in rule):
                    errors.append(prefix + f"no expected rule for {path!r}")
                    continue
                if "respond" in rule:
                    for method in methods:
                        before = recorder.snapshot()
                        status, _, _ = http_request(port, wire_host, path, method)
                        request_count += 1
                        records = recorder.since(before)
                        if status != rule["respond"]:
                            errors.append(prefix + f"{method} {path}: status {status} != {rule['respond']}")
                        if records:
                            errors.append(prefix + f"{method} {path}: reject rule reached upstream/auth {records}")
                    continue
                expected_upstreams = list(rule["upstreams"])
                for method in methods:
                    before = recorder.snapshot()
                    spoof = {
                        "Remote-User": "attacker",
                        "Remote-Groups": "attacker-group",
                        "Remote-Email": "attacker@example.test",
                        "Remote-Name": "Attacker",
                        "X-Test-Auth": "allow",
                    }
                    if entry.get("header_gate"):
                        spoof[entry["header_gate"]["header"]] = gate_key
                    status, _, body = http_request(port, wire_host, path, method, spoof)
                    request_count += 1
                    records = recorder.since(before)
                    if status != 200:
                        errors.append(prefix + f"{method} {path}: status {status} != 200")
                        continue
                    try:
                        payload = json.loads(body)
                    except json.JSONDecodeError:
                        errors.append(prefix + f"{method} {path}: non-JSON upstream response {body[:120]!r}")
                        continue
                    actual_service = payload.get("service")
                    if actual_service not in expected_upstreams:
                        errors.append(prefix + f"{method} {path}: upstream {actual_service!r} not in expected {expected_upstreams}")
                    auth_hits = [r for r in records if r["service"] == "authelia:9091" and r["path"].split("?", 1)[0] == auth_path]
                    auth_mode = entry.get("auth")
                    if auth_mode == "authelia":
                        if len(auth_hits) != 1:
                            errors.append(prefix + f"{method} {path}: expected 1 forward_auth call, got {len(auth_hits)}")
                        else:
                            auth_headers = auth_hits[0]["headers"]
                            if auth_headers.get("x-forwarded-method") != method:
                                errors.append(prefix + f"{method} {path}: X-Forwarded-Method {auth_headers.get('x-forwarded-method')!r} != {method!r}")
                            if auth_headers.get("x-forwarded-uri") != path:
                                errors.append(prefix + f"{method} {path}: X-Forwarded-Uri {auth_headers.get('x-forwarded-uri')!r} != {path!r}")
                        forwarded = payload.get("headers", {})
                        expected_remote = {
                            "remote-user": "auth-user",
                            "remote-email": "auth@example.test",
                            "remote-groups": "users,admins",
                            "remote-name": "Auth User",
                        }
                        for key, value in expected_remote.items():
                            if forwarded.get(key) != value:
                                errors.append(prefix + f"{method} {path}: upstream {key} {forwarded.get(key)!r} != {value!r}")
                        for key in ("remote-user", "remote-email", "remote-groups", "remote-name"):
                            normalized = "remote-user" if key == "remote-user" else key
                            if forwarded.get(normalized) in ("attacker", "attacker-group", "attacker@example.test", "Attacker"):
                                errors.append(prefix + f"{method} {path}: spoofed {key} leaked to upstream")
                    else:
                        if auth_hits:
                            errors.append(prefix + f"{method} {path}: non-authelia route called forward_auth")

        # Header gate: missing or wrong key must be rejected by Caddy before
        # reaching the upstream, for every gated host.
        for host, entry in hosts.items():
            gate = entry.get("header_gate")
            if not gate:
                continue
            wire_host = host.replace("*", "policy-probe", 1)
            for bad in ({}, {gate["header"]: gate_key + "-wrong"}):
                before = recorder.snapshot()
                status, _, _ = http_request(port, wire_host, "/api/info", "GET", bad)
                request_count += 1
                if status != gate["status"]:
                    errors.append(f"{host}: missing/wrong gate header status {status} != {gate['status']}")
                if recorder.since(before):
                    errors.append(f"{host}: missing/wrong gate header reached upstream")

        # Authelia denial must not reach the upstream.
        deny_host = "analytics.prmcn.dynv6.net"
        before = recorder.snapshot()
        status, _, _ = http_request(port, deny_host, "/", "GET", {"X-Test-Auth": "deny"})
        request_count += 1
        records = recorder.since(before)
        if status != 401:
            errors.append(f"forward_auth deny: status {status} != 401")
        if any(r["service"] != "authelia:9091" for r in records):
            errors.append("forward_auth deny: request reached application upstream instead of failing closed")
        deny_auth_hits = [r for r in records if r["service"] == "authelia:9091" and r["path"].split("?", 1)[0] == auth_path]
        if len(deny_auth_hits) != 1:
            errors.append(f"forward_auth deny: expected 1 auth call, got {len(deny_auth_hits)}")

        # Host normalization: canonical hosts must not fall through to the custom-domain catch-all.
        for wire_host in ("IMMICH.PRMCN.DYNV6.NET", "immich.prmcn.dynv6.net:8080"):
            before = recorder.snapshot()
            status, _, body = http_request(port, wire_host, "/api/server/ping", "GET")
            request_count += 1
            records = recorder.since(before)
            try:
                service = json.loads(body).get("service")
            except (json.JSONDecodeError, AttributeError):
                service = None
            if status != 200 or service != "immich-server:2283":
                errors.append(f"host normalization {wire_host!r}: status={status} service={service!r} (expected immich-server:2283)")
            if any(r["service"] == "authelia:9091" and r["path"].split("?", 1)[0] == auth_path for r in records):
                errors.append(f"host normalization {wire_host!r}: unexpectedly called forward_auth")

        # Trailing-dot Host must fail closed (421), not fall through to nohonu backend.
        for wire_host in (
            "immich.prmcn.dynv6.net.",
            "www.nohonu.com.",
            "immich.prmcn.dynv6.net.:443",
            "www.nohonu.com.:443",
        ):
            before = recorder.snapshot()
            status, _, _ = http_request(port, wire_host, "/", "GET")
            request_count += 1
            records = recorder.since(before)
            if status != 421:
                errors.append(f"trailing-dot host {wire_host!r}: status={status} != 421")
            if records:
                errors.append(f"trailing-dot host {wire_host!r}: reached an upstream ({[r['service'] for r in records]})")

        # Path traversal must not cross a path-routing boundary to another upstream.
        traversal_cases = [
            ("nohonu.com", "/api/../secret", "nohonu-backend:8080"),
            ("unrom.com", "/api/../secret", "unrom-api:3000"),
            ("seafile.prmcn.dynv6.net", "/sdoc-server/../x", "seadoc:80"),
            ("seafile.prmcn.dynv6.net", "/socket.io/../x", "seadoc:80"),
        ]
        for wire_host, path, forbidden_service in traversal_cases:
            status, _, body = http_request(port, wire_host, path, "GET")
            request_count += 1
            try:
                service = json.loads(body).get("service")
            except (json.JSONDecodeError, AttributeError):
                service = None
            if service == forbidden_service:
                errors.append(f"path traversal {wire_host}{path}: unexpectedly reached {forbidden_service}")

        # Authelia-gated hosts must invoke forward_auth on every path shape.
        for path in ("//", "/./", "/api/../x", "/%2e%2e/x", "//api/x", "/x?next=/api/y"):
            before = recorder.snapshot()
            status, _, body = http_request(port, "analytics.prmcn.dynv6.net", path, "GET", {
                "Remote-User": "attacker",
            })
            request_count += 1
            records = recorder.since(before)
            auth_hits = [r for r in records if r["service"] == "authelia:9091" and r["path"].split("?", 1)[0] == auth_path]
            app_hits = [r for r in records if r["service"] != "authelia:9091"]
            if status == 200 and len(auth_hits) != 1:
                errors.append(f"adversarial path {path}: status 200 with {len(auth_hits)} forward_auth calls")
            if app_hits and not auth_hits:
                errors.append(f"adversarial path {path}: application upstream reached without forward_auth")

        # Session cookie must be forwarded to Authelia (not stripped by Caddy).
        before = recorder.snapshot()
        status, _, _ = http_request(port, "analytics.prmcn.dynv6.net", "/", "GET", {
            "Cookie": "authelia_session=test-session",
        })
        request_count += 1
        records = recorder.since(before)
        auth_hits = [r for r in records if r["service"] == "authelia:9091" and r["path"].split("?", 1)[0] == auth_path]
        if status != 200 or len(auth_hits) != 1 or "authelia_session=test-session" not in auth_hits[0]["headers"].get("cookie", ""):
            errors.append("forward_auth did not forward the session cookie to Authelia")

        # An app Authorization header (e.g. PocketBase/Beszel token) must not be
        # sent to Authelia: it would be rejected as bad Basic auth with a
        # browser-native 401 challenge. The app upstream must still receive it.
        before = recorder.snapshot()
        status, _, body = http_request(port, "beszel.prmcn.dynv6.net", "/api/test", "GET", {
            "Authorization": "app-token-123",
        })
        request_count += 1
        records = recorder.since(before)
        auth_hits = [r for r in records if r["service"] == "authelia:9091" and r["path"].split("?", 1)[0] == auth_path]
        app_hits = [r for r in records if r["service"] != "authelia:9091"]
        if status != 200 or len(auth_hits) != 1 or len(app_hits) != 1:
            errors.append("Authorization probe: expected one forward_auth call and one app upstream call")
        elif "authorization" in auth_hits[0]["headers"]:
            errors.append("Authorization probe: forward_auth forwarded the app Authorization header to Authelia")
        elif app_hits[0]["headers"].get("authorization") != "app-token-123":
            errors.append("Authorization probe: app upstream did not receive the original Authorization header")

        # Query strings must not affect path routing.
        query_cases = [
            ("unrom.com", "/api?x=1", "unrom-api:3000"),
            ("unrom.com", "/api/?x=1", "unrom-api:3000"),
            ("unrom.com", "/apiary?x=/api", "unrom-web:3001"),
            ("nohonu.com", "/api?x=1", "nohonu-web:80"),
            ("nohonu.com", "/api/x?next=/secret", "nohonu-backend:8080"),
        ]
        for wire_host, path, expected_service in query_cases:
            status, _, body = http_request(port, wire_host, path, "GET")
            request_count += 1
            try:
                service = json.loads(body).get("service")
            except (json.JSONDecodeError, AttributeError):
                service = None
            if status != 200 or service != expected_service:
                errors.append(f"query routing {wire_host}{path}: status={status} service={service!r} != {expected_service}")

        # WebSocket upgrade requests must reach the correct upstream with Upgrade intact.
        ws_headers = {
            "Connection": "Upgrade",
            "Upgrade": "websocket",
            "Sec-WebSocket-Version": "13",
            "Sec-WebSocket-Key": "dGhlIHNhbXBsZSBub25jZQ==",
        }
        for wire_host, path, expected_service in (
            ("seafile.prmcn.dynv6.net", "/socket.io/?EIO=4&transport=websocket", "seadoc:80"),
            ("immich.prmcn.dynv6.net", "/api/socket.io/?EIO=4&transport=websocket", "immich-server:2283"),
        ):
            status, _, body = http_request(port, wire_host, path, "GET", ws_headers)
            request_count += 1
            try:
                payload = json.loads(body)
                service = payload.get("service")
                headers = payload.get("headers", {})
            except (json.JSONDecodeError, AttributeError):
                service = None
                headers = {}
            if status != 200 or service != expected_service:
                errors.append(f"websocket upgrade {wire_host}{path}: status={status} service={service!r} != {expected_service}")
            if headers.get("upgrade", "").lower() != "websocket":
                errors.append(f"websocket upgrade {wire_host}{path}: Upgrade header not forwarded")

        # Forwarded headers: Caddy must override spoofed X-Forwarded-Host/For/Proto.
        status, _, body = http_request(port, "immich.prmcn.dynv6.net", "/api/server/ping", "GET", {
            "X-Forwarded-Host": "evil.example",
            "X-Forwarded-For": "1.2.3.4",
            "X-Forwarded-Proto": "http",
            "X-Real-IP": "1.2.3.4",
            "Forwarded": "for=1.2.3.4;host=evil.example;proto=http",
        })
        request_count += 1
        try:
            forwarded_headers = json.loads(body).get("headers", {})
        except (json.JSONDecodeError, AttributeError):
            forwarded_headers = {}
            errors.append("forwarded-header probe: mock upstream returned non-JSON")
        if status != 200:
            errors.append(f"forwarded-header probe: status {status}")
        if forwarded_headers.get("x-forwarded-host") != "immich.prmcn.dynv6.net":
            errors.append(f"forwarded-header probe: x-forwarded-host={forwarded_headers.get('x-forwarded-host')!r} not overridden")
        xff = forwarded_headers.get("x-forwarded-for", "")
        if not xff or "1.2.3.4" in xff:
            errors.append(f"forwarded-header probe: spoofed x-forwarded-for leaked: {xff!r}")
        if forwarded_headers.get("x-forwarded-proto") != "http":
            errors.append(f"forwarded-header probe: x-forwarded-proto={forwarded_headers.get('x-forwarded-proto')!r}")
        if forwarded_headers.get("host") != "immich.prmcn.dynv6.net":
            errors.append(f"forwarded-header probe: upstream Host header {forwarded_headers.get('host')!r} changed")

        # Unknown Host must route only to the custom-domain catch-all, never a canonical app.
        before = recorder.snapshot()
        status, _, body = http_request(port, "unverified.example.test", "/", "GET", {"Remote-User": "attacker"})
        request_count += 1
        records = recorder.since(before)
        try:
            service = json.loads(body).get("service")
        except (json.JSONDecodeError, AttributeError):
            service = None
        if status != 200 or service != "nohonu-backend:8080":
            errors.append(f"unknown Host catch-all: status={status} service={service!r}")
        if any(r["service"] == "authelia:9091" for r in records):
            errors.append("unknown Host catch-all: unexpectedly called forward_auth")

        # Open-redirect attempt: Location must stay on the redirect target host.
        status, headers, _ = http_request(port, "www.nohonu.com", "//evil.example/path?x=1", "GET")
        request_count += 1
        location = headers.get("location", "")
        parsed_location = urllib.parse.urlparse(location)
        if status != 301 or parsed_location.netloc != "nohonu.com":
            errors.append(f"open-redirect probe: status={status} location={location!r} did not stay on nohonu.com")

        # Malformed/ambiguous HTTP requests must be rejected before reaching upstreams.
        raw_cases = [
            ("conflicting CL+TE",
             b"POST / HTTP/1.1\r\nHost: hardvoxel.com\r\n"
             b"Content-Length: 5\r\nTransfer-Encoding: chunked\r\n\r\n0\r\n\r\n"),
            ("duplicate Content-Length",
             b"POST / HTTP/1.1\r\nHost: hardvoxel.com\r\n"
             b"Content-Length: 4\r\nContent-Length: 5\r\n\r\nabcd"),
            ("malformed header",
             b"GET / HTTP/1.1\r\nHost: hardvoxel.com\r\nBadHeader\r\n\r\n"),
        ]
        for label, payload in raw_cases:
            before = recorder.snapshot()
            response = raw_request(port, payload)
            request_count += 1
            records = recorder.since(before)
            first_line = response.split(b"\r\n", 1)[0].decode(errors="replace") if response else ""
            rejected = bool(re.search(r"HTTP/1\.[01] [45]\d\d\b", first_line))
            if label == "conflicting CL+TE" and records:
                # Caddy may normalize and forward chunked (stripping
                # Content-Length) instead of rejecting; that is safe as long as
                # the upstream never sees both length framings.
                if len(records) != 1:
                    errors.append(f"malformed request ({label}) produced {len(records)} upstream requests")
                upstream_headers = records[0].get("headers") or {}
                if "content-length" in upstream_headers:
                    errors.append(f"malformed request ({label}) forwarded Content-Length with Transfer-Encoding")
                if upstream_headers.get("transfer-encoding", "").lower() != "chunked":
                    errors.append(f"malformed request ({label}) forwarded unexpected framing headers: {upstream_headers}")
            else:
                if records:
                    errors.append(f"malformed request ({label}) reached an upstream: {[(r.get('headers') or {}) for r in records]}")
                if response and not rejected:
                    errors.append(f"malformed request ({label}) was not rejected: {first_line!r}")

        # Authelia outage must fail closed (no application upstream request).
        before = recorder.snapshot()
        status, _, _ = http_request(port, "analytics.prmcn.dynv6.net", "/", "GET", {"X-Test-Auth": "error"})
        request_count += 1
        records = recorder.since(before)
        if status not in (500, 502, 503):
            errors.append(f"forward_auth outage: status {status} not a 5xx failure")
        if any(r["service"] != "authelia:9091" for r in records):
            errors.append("forward_auth outage: request reached application upstream instead of failing closed")

        # Upstream connection failure must return 502, not fall back to another route.
        before = recorder.snapshot()
        status, _, _ = http_request(port, "hardvoxel.com", "/", "GET", {"X-Test-Upstream": "abort"})
        request_count += 1
        records = recorder.since(before)
        if status != 502:
            errors.append(f"upstream outage: status {status} != 502")
        if any(r["service"] == "authelia:9091" for r in records):
            errors.append("upstream outage: unexpectedly called forward_auth")

        # --- fail2ban / access-log contract checks -------------------------
        opencode_gate = hosts["opencode.prmcn.dynv6.net"]["header_gate"]
        opencode_gate_headers = {opencode_gate["header"]: gate_key}
        login_failures = [
            ("immich.prmcn.dynv6.net", "/api/auth/login", "POST", 401,
             {"X-Test-Login-Fail": "yes", "Content-Type": "application/json"}),
            ("immich.prmcn.dynv6.net", "/API/AUTH/LOGIN", "POST", 401,
             {"X-Test-Login-Fail": "yes", "Content-Type": "application/json"}),
            ("immich.prmcn.dynv6.net", "/api/auth/%6cogin", "POST", 401,
             {"X-Test-Login-Fail": "yes", "Content-Type": "application/json"}),
            ("seafile.prmcn.dynv6.net", "/api2/auth-token/", "POST", 400,
             {"X-Test-Login-Fail": "yes"}),
            ("seafile.prmcn.dynv6.net", "/api2/%61uth-token/", "POST", 400,
             {"X-Test-Login-Fail": "yes"}),
            ("seafile.prmcn.dynv6.net", "/api2/client-login/", "POST", 403,
             {"X-Test-Login-Fail": "yes"}),
            ("seafile.prmcn.dynv6.net", "/api2/client-log%69n/", "POST", 403,
             {"X-Test-Login-Fail": "yes"}),
            ("karakeep.prmcn.dynv6.net", "/api/auth/sign-in/email", "POST", 401,
             {"X-Test-Login-Fail": "yes", "Content-Type": "application/json"}),
            ("opencode.prmcn.dynv6.net", "/api/info", "GET", 401,
             {"X-Test-Login-Fail": "yes", **opencode_gate_headers}),
            ("opencode.prmcn.dynv6.net", "/api/info", "GET", 401,
             {"X-Test-Login-Fail": "yes", "Authorization": "Basic dGVzdDp3cm9uZw==",
              **opencode_gate_headers}),
        ]
        for wire_host, path, method, expected_status, headers in login_failures:
            status, _, _ = http_request(port, wire_host, path, method, headers)
            request_count += 1
            if status != expected_status:
                errors.append(f"login failure probe {wire_host}{path}: status {status} != {expected_status}")

        # Caddy writes access logs as root (0600) in the container bind mount;
        # make them readable by the test runner for the contract assertions.
        docker("exec", container, "chmod", "-R", "a+rX", "/var/log/caddy")

        # Map policy host -> test Caddy log file (using compiled logging config).
        server_logs = ((compiled.get("apps", {}).get("http", {}).get("servers", {}) or {})
                       .get("srv0", {}).get("logs", {}).get("logger_names", {}) or {})
        compiled_logs = (compiled.get("logging", {}) or {}).get("logs", {}) or {}

        def log_path_for(host):
            for logger in server_logs.get(host, []):
                writer = (compiled_logs.get(logger, {}) or {}).get("writer", {}) or {}
                filename = writer.get("filename")
                if writer.get("output") == "file" and filename:
                    return log_dir / Path(filename).name
            return None

        def read_json_lines(path):
            if not path or not path.exists():
                return []
            result = []
            for line in path.read_text().splitlines():
                try:
                    result.append((line, json.loads(line)))
                except json.JSONDecodeError:
                    continue
            return result

        def wait_for_log(path, minimum):
            deadline = time.time() + 5
            while time.time() < deadline:
                rows = read_json_lines(path)
                if len(rows) >= minimum:
                    return rows
                time.sleep(0.05)
            return read_json_lines(path)

        def failregex_from_filter(path):
            patterns = []
            for line in path.read_text().splitlines():
                if line.strip().startswith("failregex"):
                    value = line.split("=", 1)[1].strip()
                    if value:
                        patterns.append(value)
            return patterns

        def compile_filter(path):
            patterns = []
            for pattern in failregex_from_filter(path):
                # fail2ban reads the filter with ConfigParser, where %% is a literal %.
                translated = pattern.replace("%%", "%").replace("<HOST>", r"(?:\d{1,3}\.){3}\d{1,3}")
                patterns.append(re.compile(translated))
            return patterns

        def matches_any(patterns, line):
            return any(pattern.search(line) for pattern in patterns)

        # Wait for each relevant log file to flush, then assert real Caddy lines
        # match the repo fail2ban filters (and negative lines do not).
        contract_checks = [
            ("immich.prmcn.dynv6.net", "caddy-immich.conf", 401, "/api/auth/login", 1),
            ("immich.prmcn.dynv6.net", "caddy-immich.conf", 401, "/API/AUTH/LOGIN", 1),
            ("immich.prmcn.dynv6.net", "caddy-immich.conf", 401, "/api/auth/%6cogin", 1),
            ("seafile.prmcn.dynv6.net", "caddy-seafile.conf", 400, "/api2/auth-token/", 1),
            ("seafile.prmcn.dynv6.net", "caddy-seafile.conf", 400, "/api2/%61uth-token/", 1),
            ("seafile.prmcn.dynv6.net", "caddy-seafile.conf", 403, "/api2/client-login/", 1),
            ("seafile.prmcn.dynv6.net", "caddy-seafile.conf", 403, "/api2/client-log%69n/", 1),
            ("karakeep.prmcn.dynv6.net", "caddy-karakeep.conf", 401, "/api/auth/sign-in/email", 1),
            ("opencode.prmcn.dynv6.net", "caddy-opencode.conf", 401, "/api/info", 2),
        ]
        for host, filter_name, expected_status, expected_uri, expected_min in contract_checks:
            log_path = log_path_for(host)
            if not log_path:
                errors.append(f"fail2ban contract: no access log file for {host}")
                continue
            filter_path = ROOT / "host" / "fail2ban" / "filter.d" / filter_name
            patterns = compile_filter(filter_path)
            deadline = time.time() + 5
            while True:
                rows = read_json_lines(log_path)
                matching_status_uri = [(line, obj) for line, obj in rows
                                       if obj.get("status") == expected_status
                                       and obj.get("request", {}).get("uri") == expected_uri]
                if expected_uri == "/api/info":
                    with_auth = [(l, o) for l, o in matching_status_uri
                                 if (o.get("request", {}).get("headers", {}) or {}).get("Authorization")]
                    ready = len(matching_status_uri) >= 2 and len(with_auth) >= 1
                else:
                    with_auth = []
                    ready = len(matching_status_uri) >= expected_min
                if ready or time.time() > deadline:
                    break
                time.sleep(0.05)
            if expected_uri == "/api/info":
                if gate_key in log_path.read_text():
                    errors.append("opencode access log leaked X-OC-Key value")
                with_auth = [(l, o) for l, o in matching_status_uri
                             if (o.get("request", {}).get("headers", {}) or {}).get("Authorization")]
                if len(with_auth) != 1:
                    errors.append(f"fail2ban contract: expected 1 authenticated 401 line, got {len(with_auth)}")
                for line, _ in with_auth:
                    if not matches_any(patterns, line):
                        errors.append("fail2ban contract: opencode filter did not match authenticated 401 line")
                for line, obj in rows:
                    if (obj.get("status") == 401 and obj.get("request", {}).get("uri") == "/api/info"
                            and not (obj.get("request", {}).get("headers", {}) or {}).get("Authorization")):
                        if matches_any(patterns, line):
                            errors.append("fail2ban contract: opencode filter matched unauthenticated 401 line")
                # 200 success lines must never match.
                for line, obj in rows:
                    if obj.get("status") == 200 and matches_any(patterns, line):
                        errors.append("fail2ban contract: opencode filter matched a 200 line")
            else:
                if len(matching_status_uri) < expected_min:
                    errors.append(f"fail2ban contract: {host} expected >= {expected_min} log lines with status {expected_status} {expected_uri}, got {len(matching_status_uri)}")
                for line, _ in matching_status_uri:
                    if not matches_any(patterns, line):
                        errors.append(f"fail2ban contract: {filter_name} did not match {host} status {expected_status} {expected_uri}")
                for line, obj in rows:
                    if obj.get("status") == 200 and matches_any(patterns, line):
                        errors.append(f"fail2ban contract: {filter_name} matched a 200 line")

            # Jail config must point at this exact access-log volume path.
            jail_file = ROOT / "host" / "fail2ban" / "jail.d" / f"{Path(filter_name).stem.removeprefix('caddy-')}.conf"
            if not jail_file.exists():
                errors.append(f"fail2ban contract: missing jail file {jail_file.name}")
                continue
            jail_text = jail_file.read_text()
            expected_logpath = f"/var/lib/docker/volumes/edge_access-logs/_data/{log_path.name}"
            if f"logpath  = {expected_logpath}" not in jail_text and f"logpath = {expected_logpath}" not in jail_text:
                errors.append(f"fail2ban contract: {jail_file.name} logpath does not match {expected_logpath}")

        # Every repo caddy-* jail filter must exist, with an existing nftables
        # action that hooks the forward chain for TCP and UDP.
        jail_dir = ROOT / "host" / "fail2ban" / "jail.d"
        filter_dir = ROOT / "host" / "fail2ban" / "filter.d"
        action_dir = ROOT / "host" / "fail2ban" / "action.d"
        for jail_file in sorted(jail_dir.glob("*.conf")):
            text = jail_file.read_text()
            if "filter   = caddy-" not in text and "filter = caddy-" not in text:
                continue
            filter_name = None
            action_name = None
            for line in text.splitlines():
                stripped = line.strip()
                if stripped.startswith("filter") and "=" in stripped:
                    filter_name = stripped.split("=", 1)[1].strip()
                if stripped.startswith("action") and "=" in stripped:
                    action_name = stripped.split("=", 1)[1].strip().split("[", 1)[0]
            if not filter_name:
                errors.append(f"fail2ban contract: {jail_file.name} has no filter")
            else:
                filter_file = filter_dir / (filter_name if filter_name.endswith(".conf") else f"{filter_name}.conf")
                if not filter_file.exists():
                    errors.append(f"fail2ban contract: missing filter file {filter_file.name}")
            if not action_name:
                errors.append(f"fail2ban contract: {jail_file.name} has no action")
            else:
                action_file = action_dir / f"{action_name}.conf"
                if not action_file.exists():
                    errors.append(f"fail2ban contract: missing action file {action_name}.conf")
                else:
                    action_text = action_file.read_text()
                    if "chain_hook = forward" not in action_text:
                        errors.append(f"fail2ban contract: {action_name}.conf does not hook forward chain")
                    if "meta l4proto \\{ tcp, udp \\}" not in action_text.replace("\n", " "):
                        errors.append(f"fail2ban contract: {action_name}.conf does not drop both TCP and UDP")

        if errors:
            print("Caddy integration test FAILED:", file=sys.stderr)
            for err in errors:
                print(f"  - {err}", file=sys.stderr)
            return 1
        print(f"Caddy integration OK: {len(hosts)} hosts, {request_count} requests, "
              f"{len(dials)} mock upstreams, routing/auth/header/fail2ban checks passed")
        return 0
    finally:
        docker("rm", "-f", container)
        docker("rm", "-f", mock_container)
        docker("network", "rm", network)
        shutil.rmtree(workdir, ignore_errors=True)
        shutil.rmtree(log_dir, ignore_errors=True)
        for path in temp_files:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", default=os.environ.get("IMAGE", "edge-caddy"))
    parser.add_argument("--policy", default=str(ROOT / "caddy-policy.json"))
    args = parser.parse_args()
    return run_suite(args.image, Path(args.policy))


if __name__ == "__main__":
    sys.exit(main())
