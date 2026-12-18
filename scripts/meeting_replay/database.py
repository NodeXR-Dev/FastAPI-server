"""테스트 전용 PostgreSQL 스키마 및 고정 실행 설정."""

from contextlib import contextmanager
from uuid import uuid4

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.model import Base

FIXED_SETTINGS = {
    "AGENT_ASYNC_DISPATCH_ENABLED": False,
    "AGENT_WAKE_WORD_REQUIRED": True,
    "AGENT_GUARD_GATING_MODE": "llm",
    "TOPIC_ROUTING_MODE": "embedding",
    "TOPIC_SIMILARITY_THRESHOLD": 0.25,
    "AGENT_RETRIEVAL_TOP_K": 5,
    "AGENT_RETRIEVAL_MIN_SIMILARITY": 0.0,
    "AGENT_RETRIEVAL_FALLBACK_ENABLED": False,
    "MEMORY_GUARD_ALERT_THRESHOLD": 0.8,
    "BATCH_TOPIC_RESEGMENT_ENABLED": False,
    "LANGSMITH_TRACING": False,
}

URL = "postgresql+psycopg://test:test@127.0.0.1:5432/test"


@contextmanager
def isolated_sessions():
    # The scheduler needs its own advisory-lock connection while the next speaker commits.
    schema = f"replay_{uuid4().hex}"
    admin = create_engine(URL)
    engine = create_engine(
        URL, connect_args={"options": f"-csearch_path={schema},public"}
    )
    try:
        with admin.begin() as conn:
            conn.exec_driver_sql("CREATE EXTENSION IF NOT EXISTS vector")
            conn.exec_driver_sql(f"CREATE SCHEMA {schema}")
        try:
            Base.metadata.create_all(engine, checkfirst=False)
            yield sessionmaker(bind=engine, autoflush=False)
        finally:
            engine.dispose()
            with admin.begin() as conn:
                conn.exec_driver_sql(f"DROP SCHEMA {schema} CASCADE")
    finally:
        admin.dispose()
