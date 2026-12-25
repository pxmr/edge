# Beszel

Lightweight server monitoring at `beszel.prmcn.dynv6.net` behind Authelia. It
reports host CPU/memory, disk usage and inodes for the host root and `/boot`,
disk I/O, Docker container stats, history and alerts. Doku remains the
directory-level storage breakdown.

## Topology

- `beszel` — hub + PocketBase UI/API, port 8090 on its private network.
- `beszel-agent` — local agent, behind the `agent` Compose profile.
- `beszel_socket` — shared Unix socket volume; the hub dials the agent at
  `/beszel_socket/beszel.sock`, so no agent port is exposed.
- `beszel_data` — hub database and settings.
- `beszel_agent_data` — agent state/fingerprint.

The agent sees the host root and `/boot` through read-only mounts
(`/extra-filesystems/root`, `/extra-filesystems/boot`) and Docker metadata
through a read-only Docker socket. It has no host-network mode and no
capabilities. Only Caddy joins `beszel_default`.

## First start

Start the hub first:

```sh
cd /srv/edge/stacks/beszel
docker compose pull
docker compose up -d --wait
```

Then:

1. Open `https://beszel.prmcn.dynv6.net` through Authelia and create the admin
   account in Beszel.
2. Click **Add System**. Set **Name** to e.g. `edge`, set **Host / IP** to
   `/beszel_socket/beszel.sock` (a Unix socket path — the Port field hides),
   and copy the **Public Key** shown.
3. Save it as `/etc/edge/beszel-agent.env` (mode 600, owned by the deploy
   user so Compose can read it):

   ```sh
   sudo install -d -m 755 /etc/edge
   printf "KEY='%s'\n" '<public-key-from-hub>' | sudo tee /etc/edge/beszel-agent.env >/dev/null
   sudo chown "$USER":"$(id -gn)" /etc/edge/beszel-agent.env
   sudo chmod 600 /etc/edge/beszel-agent.env
   ```

4. Start the agent and add/finish the system in the hub:

   ```sh
   cd /srv/edge/stacks/beszel
   docker compose --profile agent up -d --wait
   ```

The token shown in the Add System dialog is only needed for WebSocket agents.
A local agent with `HUB_URL` unset runs in SSH-over-socket mode and needs only
`KEY`.

## Verify

```sh
docker compose ps
docker logs --tail 50 beszel beszel-agent
docker exec beszel /beszel health --url http://127.0.0.1:8090
docker exec beszel-agent /agent health
```

The agent log should include `Starting SSH server addr=/beszel_socket/beszel.sock`
and `Detected disk ... mount=/extra-filesystems/root ... root=true`.
