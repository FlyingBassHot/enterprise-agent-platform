from __future__ import annotations

import os
import shutil
import tempfile
import uuid
from pathlib import Path

import pytest
from asgi_lifespan import LifespanManager
from httpx import ASGITransport, AsyncClient

_TEST_DIR = tempfile.mkdtemp(prefix="agent-platform-tests-")
os.environ["APP_DATABASE_URL"] = f"sqlite+aiosqlite:///{_TEST_DIR}/test.db"
os.environ["APP_STORAGE_DIR"] = f"{_TEST_DIR}/files"
os.environ["APP_ENV"] = "test"
os.environ["APP_AUTO_CREATE_TABLES"] = "true"
os.environ["APP_RATE_LIMIT_ENABLED"] = "false"
os.environ["APP_SKILL_ROOT"] = f"{_TEST_DIR}/skills"
os.environ["APP_SKILL_AUTO_SEED"] = "false"
os.environ["APP_SKILL_AUTO_MIGRATE"] = "false"

from app.main import app  # noqa: E402
from app.modules.execution.scheduler import (  # noqa: E402
    ExecutionScheduler,
    configure_scheduler,
    get_scheduler,
)
from app.modules.execution.service import _cancel_all_queue_timers  # noqa: E402

ADMIN = {"username": "admin", "password": "admin-pass-123", "display_name": "Admin"}

TEST_SCHEDULER_LIMIT = 64


def install_test_scheduler() -> None:
    """Large per-test scheduler so executor tests never hit cross-test slots."""

    configure_scheduler(
        ExecutionScheduler(
            global_limit=TEST_SCHEDULER_LIMIT,
            per_user_limit=TEST_SCHEDULER_LIMIT,
        )
    )


_TEMPLATE_DB: Path | None = None


async def _reset_database_engine() -> None:
    from app.infrastructure.database import session as database_session

    if database_session._engine is not None:
        await database_session._engine.dispose()
    database_session._engine = None
    database_session._session_factory = None


@pytest.fixture(autouse=True)
async def _fresh_database():
    """Give every test its own SQLite file so a leaked writer cannot block
    the next test (the suite shares one event loop and process)."""

    global _TEMPLATE_DB
    from app.core.config import get_settings
    from app.infrastructure.database import session as database_session

    settings = get_settings()
    original_url = settings.database_url
    test_dir = Path(_TEST_DIR)
    if _TEMPLATE_DB is None:
        _TEMPLATE_DB = test_dir / "schema-template.db"
        settings.database_url = f"sqlite+aiosqlite:///{_TEMPLATE_DB}"
        await _reset_database_engine()
        await database_session.init_db()
        await _reset_database_engine()
    path = test_dir / f"test-{uuid.uuid4().hex}.db"
    shutil.copyfile(_TEMPLATE_DB, path)
    settings.database_url = f"sqlite+aiosqlite:///{path}"
    await _reset_database_engine()
    try:
        yield
    finally:
        await _reset_database_engine()
        settings.database_url = original_url
        for suffix in ("", "-wal", "-shm"):
            Path(f"{path}{suffix}").unlink(missing_ok=True)


@pytest.fixture(autouse=True)
async def _isolate_execution_scheduler():
    configure_scheduler(None)
    install_test_scheduler()
    yield
    await get_scheduler().cancel_all()
    _cancel_all_queue_timers()
    configure_scheduler(None)


async def admin_headers(client: AsyncClient) -> dict[str, str]:
    response = await client.post("/api/v1/auth/bootstrap", json=ADMIN)
    if response.status_code == 200:
        return {"Authorization": f"Bearer {response.json()['access_token']}"}
    response = await client.post(
        "/api/v1/auth/login",
        json={"username": ADMIN["username"], "password": ADMIN["password"]},
    )
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


@pytest.fixture
async def client() -> AsyncClient:
    async with LifespanManager(app):
        # start_executions() resets the singleton during startup.
        install_test_scheduler()
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as http:
            yield http


@pytest.fixture
async def admin(client: AsyncClient) -> dict[str, str]:
    return await admin_headers(client)


@pytest.fixture
async def db():
    from app.infrastructure.database.session import get_session_factory

    async with get_session_factory()() as session:
        yield session
        await session.rollback()
