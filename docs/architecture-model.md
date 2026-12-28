# Architecture structural model

`bin/architecture_model.py` is a finite-state audit model for the parts of the
edge deployment that sit outside Caddyfile routing: compose network reachability,
fail2ban ban enforcement, and deploy rollback behavior. It runs in
`bin/validate.sh` (CI + deploy gate) and needs only Python 3 and PyYAML.

This is intentionally not a replacement for `bin/caddy_policy.py`,
`bin/caddy_render.py`, or the real-Caddy integration suite. It is also not an
Alloy/TLA+ specification: an executable exhaustive state model keeps the checks
in the same CI/deploy path with no JVM or external solver dependency.

## What it checks

1. **Topology / reachability**
   - Parses `compose.yaml` and `stacks/*/compose.yaml`, merging sibling
     `compose.override.yaml` / `compose.override.yml` files with Compose
     override semantics (including `!override` and `!reset` tags).
   - Only the `caddy` service may publish host ports; no service may use
     `network_mode: host`. Caddy must publish `80/tcp`, `443/tcp` and
     `443/udp`. No service other than `caddy` may join the shared `edge`
     network; apps use their own per-app networks.
   - Every upstream in `caddy-policy.json` (including Authelia) is mapped to a
     compose service/alias and must share at least one network with Caddy.
     Services from the separate app repositories are reported as external; the
     Authelia upstream must be in this repository.
   - Any IP upstream (none currently; all apps including opencode are
     versioned compose services) must be the gateway of the same `/16` as
     Caddy's static `edge` address.
   - Every fail2ban jail's `logpath` must correspond to an `app_auth` host log
     declared in `caddy-policy.json`.

2. **Fail2ban invariants**
   - Each enabled jail resolves to an existing filter with `failregex` and an
     existing action.
   - Action must be an nftables `filter` chain hooked on `forward` (Docker NAT
     traffic does not traverse `input`), match allports covering both TCP and
     UDP (HTTP/3 cannot bypass a ban), drop/reject traffic, and use a unique
     nftables table per jail.
   - `ignoreip` must cover loopback and Caddy's edge IP, and must not ignore the
     public test address.
   - For each `maxretry`/`findtime`/`bantime` triple, the model exhaustively
     explores the finite state graph of `(failure-window bitmask,
     ban-remaining-minutes)` and checks witness traces: below-threshold
     failures do not ban, the threshold failure bans for `bantime`, idle time
     expires the ban after exactly `bantime` minutes, and failures spaced
     beyond `findtime` never accumulate.

3. **Deploy rollback state machine**
   - Checks `bin/deploy.sh` still contains the flock lock, dirty-worktree
     refusal, `PREV` capture, validate-before-apply ordering, rollback on both
     validation and apply failure, and no rollback in the smoke/health warning
     paths.
   - Exhaustively explores all nondeterministic validate/apply/rollback and
     smoke/health outcomes and asserts that an unvalidated config never goes
     live, failed deploys leave the work tree at `PREV`, and successful
     deploys leave the new validated config live.
   - This model caught a real gap: validation failure previously exited under
     `set -e` without rolling the work tree back to `PREV`.

## Run

```sh
python3 bin/architecture_model.py
```

The model has intentionally small finite bounds (`findtime <= 60`,
`maxretry <= 50`, `bantime <= 1440`) so exhaustive exploration stays fast; a
config outside those bounds fails closed.
