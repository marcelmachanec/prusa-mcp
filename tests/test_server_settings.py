"""Regression tests for update_setting value validation."""

import json
from types import SimpleNamespace

import aiosqlite
import pytest
import pytest_asyncio

from prusa_mcp import db, server


@pytest_asyncio.fixture
async def conn():
    c = await aiosqlite.connect(":memory:")
    await db.init_db(c)
    yield c
    await c.close()


@pytest.fixture(autouse=True)
def _ctx(monkeypatch, conn) -> None:
    app = SimpleNamespace(db=conn, prusa=None)
    ctx = SimpleNamespace(request_context=SimpleNamespace(lifespan_context=app))
    monkeypatch.setattr(server.mcp, "get_context", lambda: ctx)


def _err(key: str) -> dict:
    return {"error": f"Invalid value for {key}: must be a finite number >= 0"}


@pytest.mark.asyncio
async def test_update_setting_rejects_negative(conn) -> None:
    out = json.loads(await server.update_setting("labor_czk_h", -5.0))
    assert out == _err("labor_czk_h")
    assert await db.get_setting(conn, "labor_czk_h") == 250


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
async def test_update_setting_rejects_non_finite(conn, bad) -> None:
    out = json.loads(await server.update_setting("failure_rate_pct", bad))
    assert out == _err("failure_rate_pct")
    assert await db.get_setting(conn, "failure_rate_pct") == 10


@pytest.mark.asyncio
@pytest.mark.parametrize("v", [300.0, 0.0])
async def test_update_setting_accepts_valid_value(conn, v) -> None:
    out = json.loads(await server.update_setting("labor_czk_h", v))
    assert out == {"updated": {"labor_czk_h": v}}
    assert await db.get_setting(conn, "labor_czk_h") == v


@pytest.mark.asyncio
async def test_update_setting_unknown_key_unchanged() -> None:
    out = json.loads(await server.update_setting("nope", 1.0))
    assert out == {"error": "Unknown setting: nope"}
