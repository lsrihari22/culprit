FROM python:3.12-slim
RUN pip install --no-cache-dir uv==0.14.*
WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --only-group shop
COPY demo demo
ENV HOST=0.0.0.0
CMD [".venv/bin/python", "demo/shop.py"]
