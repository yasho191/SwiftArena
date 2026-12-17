# The image that trusted task pods run: `swiftarena worker run <task> --role <role>`.
# Build it from a directory that holds one swiftarena wheel:
#   pip wheel --no-deps . -w build/wheel
#   docker build -f infra/images/worker.Dockerfile build/wheel
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016
COPY swiftarena-*.whl /tmp/wheel/
RUN wheel="$(ls /tmp/wheel/swiftarena-*.whl)" \
    && pip install --no-cache-dir "${wheel}[harness]" \
    && rm -rf /tmp/wheel
ENV PYTHONDONTWRITEBYTECODE=1
USER 65534:65534
ENTRYPOINT ["swiftarena"]
