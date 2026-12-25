FROM python:3.12-slim
WORKDIR /app
COPY pyproject.toml README.md ./
COPY hil_runner ./hil_runner
COPY examples ./examples
COPY public ./public
RUN pip install --no-cache-dir ".[api]" && useradd -m hil && mkdir -p /data && chown hil /data
USER hil
# Set MONGODB_URI to use MongoDB; otherwise SQLite on the /data volume.
ENV HIL_DB=/data/hil_runner.db
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=3s CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/api/health')"
CMD ["hil-runner", "serve", "--port", "8000"]
