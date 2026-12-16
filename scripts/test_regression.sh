#!/usr/bin/env bash
# Isolated settings for the test process. No production .env or credentials required.
set -eu
cd "$(dirname "$0")/.."
export POSTGRES_HOST=localhost POSTGRES_PORT=5432 POSTGRES_DB=test
export POSTGRES_USER=test POSTGRES_PASSWORD=test DB_ECHO=false
export DATABASE_URL=postgresql+psycopg://test:test@127.0.0.1:5432/test
export MINIO_ENDPOINT=localhost:9000 MINIO_ACCESS_KEY=test MINIO_SECRET_KEY=test-only
export OPENAI_API_KEY=test-only GEMINI_API_KEY=test-only MESHY_API_KEY=test-only
export LANGSMITH_TRACING=false HF_HUB_OFFLINE=1 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1
exec python -m pytest -q --tb=short "$@"
