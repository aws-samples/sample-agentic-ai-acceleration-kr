# The machine an app-builder session works in: Node, the React starter with its
# packages already installed, and a headless Chromium for checking the result.
# AgentCore runs harness images on arm64 only.
FROM public.ecr.aws/docker/library/node:26-trixie-slim

# python3, base64 and tar: the harness and the platform server run their own
# small programs in here (server/services/harness_sandbox_scripts.py).
RUN apt-get update \
 && apt-get install -y --no-install-recommends bash ca-certificates curl git python3 tar \
      fonts-noto-cjk \
 && rm -rf /var/lib/apt/lists/*

# Packages live at the root of the filesystem. Node looks for node_modules in
# every parent directory, so a project under /mnt/workspace finds them without
# a copy of its own: a new session starts at once, and the persistent workspace
# holds source code rather than 200 MB of packages.
COPY scaffold/package.json scaffold/package-lock.json /
RUN npm ci --ignore-scripts --no-audit --no-fund && rm -rf /root/.npm

ENV PLAYWRIGHT_BROWSERS_PATH=/opt/browsers
RUN npx playwright install --with-deps --only-shell chromium && rm -rf /var/lib/apt/lists/* /root/.npm

COPY scaffold /opt/app-builder/scaffold
COPY bin /opt/app-builder/bin
RUN chmod 0755 /opt/app-builder/bin/* && ln -s /opt/app-builder/bin/* /usr/local/bin/ \
 # A package the agent adds never runs its install scripts.
 && npm config set --global ignore-scripts true \
 && npm config set --global audit false && npm config set --global fund false \
 && git config --system user.name "App builder" \
 && git config --system user.email "app-builder@localhost" \
 && git config --system init.defaultBranch main \
 && git config --system --add safe.directory '*'

WORKDIR /mnt/workspace
