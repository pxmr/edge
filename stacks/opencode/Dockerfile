# OpenCode runs in a hardened container with its existing /home/opencode data
# bind-mounted in. The toolchains and the opencode binary live in that home, so
# the image only supplies Debian runtime/CLI basics and the matching non-root
# user id (1001 = opencode on the host).
FROM debian:13-slim@sha256:faa19aad47c2bab02ff384beff2e98af8a452d6a089015a639b502e123d48979

ENV LANG=C.UTF-8

RUN apt-get update \
	&& apt-get install -y --no-install-recommends \
		bash ca-certificates curl file git jq less openssh-client \
		pkg-config procps python3 python3-pip python3-venv ripgrep \
		sqlite3 unzip xz-utils zip \
		build-essential libffi-dev libssl-dev zlib1g-dev \
	&& rm -rf /var/lib/apt/lists/*

RUN groupadd -g 1001 opencode \
	&& useradd -u 1001 -g 1001 -d /home/opencode -s /bin/bash -M opencode

USER 1001:1001
WORKDIR /home/opencode
