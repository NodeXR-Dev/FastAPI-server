"""Run through the real routers and repositories without starting the Agent."""

import os
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.api import feature, generation, history, room, utterance, ws_room_event
from app.core import ws_utils
from app.core.response.exception_handler import (
    custom_exception_handler,
    validation_exception_handler,
)
from app.core.response.exceptions import BaseCustomException
from app.db.session import get_db
from app.model import Base, Room, User


@pytest.fixture
def sessions(tmp_path, monkeypatch):
    # Never take the database URL from the developer's .env.
    if os.getenv("NODEXR_CI_POSTGRES") == "1":
        engine = create_engine("postgresql+psycopg://test:test@127.0.0.1:5432/test")
    else:
        engine = create_engine(f"sqlite:///{tmp_path / 'test.db'}")

    with engine.connect() as conn, conn.begin() as transaction:
        if engine.dialect.name == "postgresql":
            conn.exec_driver_sql("CREATE EXTENSION IF NOT EXISTS vector")
            schema = f"test_{uuid4().hex}"
            conn.exec_driver_sql(f"CREATE SCHEMA {schema}")
            conn.exec_driver_sql(f"SET LOCAL search_path TO {schema}, public")
        Base.metadata.create_all(conn)
        factory = sessionmaker(bind=conn, autoflush=False, join_transaction_mode="create_savepoint")
        monkeypatch.setattr(ws_utils, "SessionLocal", factory)
        yield factory
        transaction.rollback()
    engine.dispose()


@pytest.fixture
def client(sessions):
    app = FastAPI()
    for module in (room, feature, generation, history, utterance):
        app.include_router(module.router, prefix="/api")
    app.include_router(ws_room_event.router, prefix="/ws")
    app.add_exception_handler(BaseCustomException, custom_exception_handler)
    app.add_exception_handler(RequestValidationError, validation_exception_handler)

    def database():
        with sessions() as db:
            yield db

    app.dependency_overrides[get_db] = database
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def ids(sessions):
    first, second, user = uuid4(), uuid4(), uuid4()
    with sessions.begin() as db:
        db.add_all(
            [
                Room(room_id=first, topic="chair"),
                Room(room_id=second, topic="desk"),
                User(user_id=user, nickname="host"),
            ]
        )
    return first, second, user
