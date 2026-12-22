# The control plane with every built-in plugin. PR code never runs here, only in sandboxes.
FROM node:24-bookworm-slim AS railway-plugin
WORKDIR /plugin
COPY plugins/sandbox-railway/package.json plugins/sandbox-railway/package-lock.json ./
RUN npm ci
COPY plugins/sandbox-railway/tsconfig.json ./
COPY plugins/sandbox-railway/src ./src
RUN npm run build && npm prune --omit=dev

FROM node:24-bookworm-slim
# git: pushes fixes. claude: small questions that need no sandbox, such as what a reply means.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates git \
    && rm -rf /var/lib/apt/lists/* \
    && npm install -g @anthropic-ai/claude-code@2.1.353 \
    && npm cache clean --force
COPY --from=ghcr.io/astral-sh/uv:0.9 /uv /usr/local/bin/uv
ENV UV_PYTHON_INSTALL_DIR=/opt/python UV_LINK_MODE=copy UV_COMPILE_BYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY . .
RUN uv sync --frozen --no-dev --all-packages
COPY --from=railway-plugin /plugin/dist plugins/sandbox-railway/dist
COPY --from=railway-plugin /plugin/node_modules plugins/sandbox-railway/node_modules
ENV PATH="/app/.venv/bin:$PATH" DATABASE_PATH=/data/reviewer.db
EXPOSE 8000
CMD ["reviewbyrobot"]
