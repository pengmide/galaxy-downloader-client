# Build on a Linux x64 Docker host, from the repository root.
ARG NODE_IMAGE=node:22.23.5-trixie-slim
ARG PYTHON_IMAGE=python:3.12.13-slim-trixie
FROM ${NODE_IMAGE} AS node
FROM ${PYTHON_IMAGE} AS build
COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/lib/node_modules/npm /usr/local/lib/node_modules/npm
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm && npm install -g pnpm@11.8.0 --ignore-scripts
WORKDIR /opt/xhs
COPY package.json pnpm-lock.yaml pnpm-workspace.yaml .npmrc vite.xhs.config.ts ./
RUN pnpm install --frozen-lockfile --ignore-scripts --store-dir /tmp/pnpm && rm -rf /tmp/pnpm
COPY bin/xhs-download.mjs ./bin/xhs-download.mjs
COPY electron ./electron
COPY shared ./shared

COPY engine/main.py engine/requirements.txt ./engine/
COPY scripts/prepare-ffmpeg.py ./scripts/prepare-ffmpeg.py
COPY deploy/xhs/prepare.py /opt/prepare.py
# Only validated names enter the build; .dockerignore excludes every other vendor file.
COPY deploy/xhs/vendor/ /opt/vendor/
RUN python3 -m venv .venv && .venv/bin/pip install --no-cache-dir -r engine/requirements.txt && python3 -I /opt/prepare.py && pnpm build:xhs && rm -rf engine-build .cache
FROM ${PYTHON_IMAGE} AS runtime
RUN apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    xvfb xauth x11-utils openbox xdotool x11vnc socat procps ca-certificates fonts-noto-cjk fonts-liberation fontconfig \
    libgtk-3-0 libnotify4 libnss3 libxss1 libxtst6 libatspi2.0-0 libgbm1 libasound2 \
    libdrm2 libxkbcommon0 libxcomposite1 libxdamage1 libxrandr2 libxfixes3 libxi6 \
    libcups2 libdbus-1-3 libsecret-1-0 libuuid1 libexpat1 libglib2.0-0 libatk1.0-0 \
    libatk-bridge2.0-0 libpango-1.0-0 libcairo2 libgdk-pixbuf-2.0-0 libx11-6 libxcb1 \
    libxext6 libfontconfig1 libfreetype6 libxshmfence1 libudev1 && rm -rf /var/lib/apt/lists/*
COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=build /opt/xhs /opt/xhs
COPY LICENSE LICENSING.md THIRD_PARTY_NOTICES.md /opt/xhs/
COPY deploy/xhs/runtime.py /opt/runtime.py
COPY deploy/xhs/fonts.conf /etc/fonts/conf.d/99-xhs-cjk.conf
RUN chown root:root /opt/xhs/node_modules/electron/dist/chrome-sandbox && chmod 4755 /opt/xhs/node_modules/electron/dist/chrome-sandbox && fc-cache -f
ARG SOURCE_REVISION=uncommitted
LABEL org.galaxy.xhs.image="1" org.opencontainers.image.revision="${SOURCE_REVISION}" org.opencontainers.image.licenses="AGPL-3.0-only"
ENV HOME=/tmp/home DISPLAY=:99 XDG_RUNTIME_DIR=/tmp/runtime XDG_CACHE_HOME=/tmp/home/.cache PYTHONUNBUFFERED=1
WORKDIR /opt/xhs
USER 1000:1000
ENTRYPOINT ["python3", "-I", "/opt/runtime.py"]
