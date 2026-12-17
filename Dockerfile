# caddy:2 plus the OVH DNS provider, needed for the *.nohonu.com wildcard
# certificate (ACME DNS-01). Everything else uses Caddy's default HTTP-01.
#
# Pinned by tag + digest so builds are reproducible and tamper-proof.
# Bump deliberately (Renovate PR + CI), never by floating.
FROM caddy:2.11.9-builder@sha256:409a9e515de42fb07fda78ac23b0c37f75d6a039858c399cad3de5c1c97eeeeb AS builder
RUN xcaddy build v2.11.9 \
	--with github.com/caddy-dns/ovh@v1.1.0

FROM caddy:2.11.9-alpine@sha256:003a97808e781aa9f7e75cc2f43d34d461099031faf5e20faefb9f61126836f0
COPY --from=builder /usr/bin/caddy /usr/bin/caddy
