# Promoreel as one pod of an ohra cluster: deploy/k8s/promoreel.yaml runs three, see docs/k8s-trial.md.
# Build the design bundle on the host first (it imports ../../cuelay), then:  dev/k8s.sh image
FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:0.13.6 /uv /usr/local/bin/uv
ENV PYTHONUNBUFFERED=1 UV_PROJECT_ENVIRONMENT=/usr/local UV_COMPILE_BYTECODE=1
WORKDIR /app
COPY pyproject.toml uv.lock README.md LICENSE ./
RUN uv sync --frozen --no-install-project   # the locked dependencies, ohra[web,postgres] among them
COPY src ./src
RUN test -f src/promoreel/static/design/screen.js || { echo "No design bundle: npm --prefix design run build" >&2; exit 1; }
COPY deploy/k8s/logging.ini ./
RUN uv sync --frozen   # Promoreel itself, editable: runs from src/, design bundle included
# Not root, and the app's files stay root's: the pod mounts the only writable places, /tmp and /app/media
RUN useradd --uid 10001 --no-create-home --home-dir /nonexistent promoreel
ENV PYTHONDONTWRITEBYTECODE=1
USER 10001
EXPOSE 8140 2551 7626
CMD ["uvicorn", "--factory", "promoreel.app:from_env", "--host", "0.0.0.0", "--port", "8140", "--timeout-graceful-shutdown", "5", "--log-config", "logging.ini"]
