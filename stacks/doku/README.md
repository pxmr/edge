# Doku

Read-only Docker disk usage dashboard served at `doku.prmcn.dynv6.net` behind
Authelia. It shows disk usage for images, containers, volumes, build cache,
container logs, overlay2 layers and container bind mounts.

## What it touches

| path                                  | mode | why |
| ------------------------------------- | ---- | --- |
| `/` → `/hostroot`                     | `ro` | measure log files, overlay2 and bind mounts |
| `/var/run/docker.sock`                | `ro` | read Docker metadata (images, containers, volumes) |
| `/tmp`, `/var/run`, `/usr/src/app/db` | tmpfs | internal supervisor socket and scan cache |
| container root filesystem             | `ro` | no persistent state in the container layer |

Doku only scans and displays. It has no delete, prune or cleanup actions, and
both host mounts are read-only. The container runs as root with
`no-new-privileges` and only `CAP_DAC_OVERRIDE`, which lets it read root-owned
Docker files through the read-only host mount.

> The Docker socket mount is `:ro`, but Docker's API does not enforce
> read-only at the socket level. Treat the container as trusted and keep the
> site behind Authelia; never publish port 9090.

## Deploy

Requires the `doku_default` network created by starting this stack. Start it
before the edge proxy is recreated:

```sh
cd /srv/edge/stacks/doku
docker compose pull
docker compose up -d --wait
```

The route is declared in `caddy-policy.json` and rendered to
`sites/doku.caddyfile`:

- `doku.prmcn.dynv6.net` → `doku:9090`
- Authelia forward-auth, `noindex`, HSTS via `security_headers` when configured

No host port is published; only Caddy joins `doku_default`.

## Verify

```sh
docker compose ps
docker logs --tail 50 doku
docker exec doku python -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:9090/site/').status)"
```

Bind-mount and overlay2 scans are intentionally slower (hourly/daily) because
they walk real host directories. The first scan starts immediately; the
dashboard is usable while scans are still running.
