import json
from types import SimpleNamespace

import httpx
import pytest

from prusa_mcp import server
from prusa_mcp.prusalink import PrusaLinkClient

DUMMY_KEY = "dummy-key-for-tests"


def _context(prusa: PrusaLinkClient | None) -> SimpleNamespace:
    app = server.AppContext(db=None, prusa=prusa, db_path=":memory:")
    return SimpleNamespace(request_context=SimpleNamespace(lifespan_context=app))


def _handler(failure: str | None, payload: dict):
    def handler(request: httpx.Request) -> httpx.Response:
        if failure is None:
            return httpx.Response(200, json=payload)
        if failure == "unauthorized":
            return httpx.Response(401, json={"error": "unauthorized"})
        if failure == "timeout":
            raise httpx.ReadTimeout("timed out", request=request)
        raise httpx.ConnectError("connection failed", request=request)

    return handler


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tool_name", "expected_path", "result_key", "payload"),
    [
        ("get_printer_status", "/api/printer", "printer", {"state": "idle"}),
        ("get_current_job", "/api/job", "job", {"id": 42}),
        ("check_printer_online", "/api/version", "online", {"version": "1.0"}),
    ],
)
@pytest.mark.parametrize("failure", [None, "connect", "unauthorized", "timeout"])
async def test_printer_tools_with_mock_transport(
    monkeypatch,
    tool_name: str,
    expected_path: str,
    result_key: str,
    payload: dict,
    failure: str | None,
) -> None:
    def checking_handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == expected_path
        return _handler(failure, payload)(request)

    client = PrusaLinkClient(
        "printer.test",
        DUMMY_KEY,
        transport=httpx.MockTransport(checking_handler),
    )
    monkeypatch.setattr(server.mcp, "get_context", lambda: _context(client))
    monkeypatch.setenv("PRUSA_HOST", "printer.test")

    try:
        result = await getattr(server, tool_name)()
    finally:
        await client.close()

    parsed = json.loads(result)
    assert DUMMY_KEY not in result
    if failure is None:
        expected = True if result_key == "online" else payload
        assert parsed[result_key] == expected
    elif result_key == "online":
        assert parsed == {"online": False, "host": "printer.test"}
    else:
        messages = {
            "connect": "PrusaLink unreachable: printer offline or wrong PRUSA_HOST.",
            "unauthorized": (
                "PrusaLink API key rejected (HTTP 401): check PRUSA_API_KEY."
            ),
            "timeout": (
                "PrusaLink timed out after 10 s: printer busy or network slow."
            ),
        }
        assert parsed == {"error": messages[failure]}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "tool_name",
    ["get_printer_status", "get_current_job", "check_printer_online"],
)
async def test_printer_tools_report_not_configured(monkeypatch, tool_name: str) -> None:
    monkeypatch.setattr(server.mcp, "get_context", lambda: _context(None))

    result = await getattr(server, tool_name)()

    parsed = json.loads(result)
    assert "error" in parsed
    assert parsed["error"].startswith("PrusaLink not configured. ")
    assert DUMMY_KEY not in result
