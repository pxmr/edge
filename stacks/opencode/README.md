# OpenCode

`opencode.prmcn.dynv6.net` runs the coding agent in a hardened container on
`metal`, with `opencode_default` joined only by Caddy.

- The existing `/home/opencode` directory is bind-mounted read-write into the
  container (mode 700, uid/gid 1001); it holds the repos, toolchains, session
  DB and OpenCode model-provider auth. The GitHub PAT and SSH client keys were
  intentionally removed, so the VPS has no GitHub push/pull credentials.
- `/etc/edge/opencode.env` is read as an env file; startup fails closed if
  `OPENCODE_PASSWORD` is missing.
- The container is non-root (`1001:1001`), `cap_drop: ALL`,
  `no-new-privileges`, read-only root with tmpfs `/tmp` and `/dev/shm`, no
  Docker socket, no host PID/network namespaces and no host paths outside the
  home volume.
- `opencode.service` on the host must stay stopped/disabled; two OpenCode
  processes on one SQLite database corrupt it.

Deploy/restart (manual, because the SQLite state is live):

```sh
cd /srv/edge/stacks/opencode
sudo docker compose up -d --build --wait
```

The container is not managed by `edge-apps.timer`.
