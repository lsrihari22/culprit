# One image for every part of Culprit. The command decides which part runs: setup, ingest, watch, api or replay.

FROM node:22-slim AS web
WORKDIR /app/web
COPY web/package.json web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY bench/results /app/bench/results
COPY web ./
RUN npm run build

FROM python:3.12-slim
RUN pip install --no-cache-dir uv==0.14.*
WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --extra claude --no-install-project
COPY culprit culprit
COPY examples examples
COPY --from=web /app/web/dist web/dist
RUN uv sync --frozen --no-dev --extra claude
RUN useradd --system culprit
USER culprit
ENV PATH=/app/.venv/bin:$PATH HOST=0.0.0.0
EXPOSE 4430
ENTRYPOINT ["culprit"]
CMD ["api"]
