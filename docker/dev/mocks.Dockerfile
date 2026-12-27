# syntax=docker/dockerfile:1
# Demo/acceptance mock servers (dev tooling, never published). Reuses the app image's venv for FastAPI/uvicorn.
ARG APP_IMAGE=arrjanitor:dev
FROM ${APP_IMAGE}
COPY backend/mocks /opt/mocks
ENV PYTHONPATH=/opt/mocks
HEALTHCHECK NONE
USER 65534:65534
WORKDIR /opt/mocks
ENTRYPOINT ["python", "-m", "arrjanitor_mocks"]
