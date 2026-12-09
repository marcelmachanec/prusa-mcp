import httpx
import pytest

from prusa_mcp.prusalink import REQUEST_TIMEOUT_S, PrusaLinkClient, describe_error

DUMMY_KEY = "dummy-key-for-tests"
UNREACHABLE = "PrusaLink unreachable: printer offline or wrong PRUSA_HOST."
TIMED_OUT = "PrusaLink timed out after 10 s: printer busy or network slow."


def _request() -> httpx.Request:
    return httpx.Request(
        "GET", "http://printer.test/api/printer", headers={"X-Api-Key": DUMMY_KEY}
    )


def _status_error(code: int) -> httpx.HTTPStatusError:
    request = _request()
    response = httpx.Response(code, request=request)
    return httpx.HTTPStatusError("x", request=request, response=response)


@pytest.mark.parametrize("exc_type", [httpx.ReadTimeout, httpx.ConnectTimeout])
def test_describe_error_timeout(exc_type: type[httpx.TimeoutException]) -> None:
    result = describe_error(exc_type("timed out", request=_request()))

    assert REQUEST_TIMEOUT_S == 10.0
    assert result == TIMED_OUT
    assert DUMMY_KEY not in result


@pytest.mark.parametrize("code", [401, 403])
def test_describe_error_auth_rejected(code: int) -> None:
    assert describe_error(_status_error(code)) == (
        f"PrusaLink API key rejected (HTTP {code}): check PRUSA_API_KEY."
    )


def test_describe_error_unreachable() -> None:
    exc = httpx.ConnectError("connection failed", request=_request())

    assert describe_error(exc) == UNREACHABLE


def test_describe_error_other_status() -> None:
    assert describe_error(_status_error(500)) == "PrusaLink returned HTTP 500."


def test_describe_error_unexpected_hides_text() -> None:
    result = describe_error(ValueError(f"boom {DUMMY_KEY}"))

    assert result == "PrusaLink error: unexpected ValueError."
    assert DUMMY_KEY not in result


@pytest.mark.asyncio
async def test_get_printer_failures_give_distinct_safe_messages() -> None:
    def connect(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection failed", request=request)

    def unauthorized(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": "unauthorized"})

    def timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    messages = []
    for handler in (connect, unauthorized, timeout):
        client = PrusaLinkClient(
            "printer.test", DUMMY_KEY, transport=httpx.MockTransport(handler)
        )
        try:
            with pytest.raises(httpx.HTTPError) as caught:
                await client.get_printer()
        finally:
            await client.close()
        messages.append(describe_error(caught.value))

    assert len(set(messages)) == 3
    assert all(DUMMY_KEY not in message for message in messages)
    assert "PRUSA_HOST" in messages[0]
    assert "API key rejected" in messages[1]
    assert "timed out after 10 s" in messages[2]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method_name", "expected_path", "payload"),
    [
        ("get_printer", "/api/printer", {"state": "idle"}),
        ("get_job", "/api/job", {"id": 42}),
        ("get_version", "/api/version", {"version": "1.0"}),
    ],
)
async def test_get_methods_send_expected_request_and_return_json(
    method_name: str, expected_path: str, payload: dict
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.scheme == "http"
        assert request.url.host == "printer.test"
        assert request.url.path == expected_path
        assert request.headers["X-Api-Key"] == DUMMY_KEY
        return httpx.Response(200, json=payload)

    client = PrusaLinkClient(
        "printer.test",
        DUMMY_KEY,
        transport=httpx.MockTransport(handler),
    )
    try:
        result = await getattr(client, method_name)()
    finally:
        await client.close()

    assert result == payload


@pytest.mark.asyncio
async def test_get_printer_raises_for_server_error() -> None:
    transport = httpx.MockTransport(lambda request: httpx.Response(500))
    client = PrusaLinkClient("printer.test", DUMMY_KEY, transport=transport)
    try:
        with pytest.raises(httpx.HTTPStatusError):
            await client.get_printer()
    finally:
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(("status_code", "expected"), [(200, True), (503, False)])
async def test_is_online_reflects_status(status_code: int, expected: bool) -> None:
    transport = httpx.MockTransport(
        lambda request: httpx.Response(status_code, request=request)
    )
    client = PrusaLinkClient("printer.test", "test-key", transport=transport)
    try:
        result = await client.is_online()
    finally:
        await client.close()

    assert result is expected


@pytest.mark.asyncio
async def test_is_online_returns_false_on_connection_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection failed", request=request)

    client = PrusaLinkClient(
        "printer.test",
        DUMMY_KEY,
        transport=httpx.MockTransport(handler),
    )
    try:
        result = await client.is_online()
    finally:
        await client.close()

    assert result is False


@pytest.mark.asyncio
async def test_client_can_be_created_without_transport() -> None:
    client = PrusaLinkClient("printer.test", DUMMY_KEY)
    await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("overwrite", [False, True])
async def test_upload_file_request_shape(overwrite: bool) -> None:
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["method"] = request.method
        seen["path"] = request.url.path
        seen["headers"] = dict(request.headers)
        seen["body"] = request.content
        return httpx.Response(201)

    client = PrusaLinkClient(
        "printer.test", DUMMY_KEY, transport=httpx.MockTransport(handler)
    )
    try:
        await client.upload_file("usb", "a.gcode", b"G1 X1\n", overwrite=overwrite)
    finally:
        await client.close()

    assert seen["method"] == "PUT"
    assert seen["path"] == "/api/v1/files/usb/a.gcode"
    assert seen["headers"]["content-type"] == "application/octet-stream"
    assert seen["headers"]["overwrite"] == ("?1" if overwrite else "?0")
    assert seen["headers"]["print-after-upload"] == "?0"
    assert seen["headers"]["x-api-key"] == DUMMY_KEY
    assert seen["body"] == b"G1 X1\n"


@pytest.mark.asyncio
async def test_upload_file_raises_on_conflict() -> None:
    client = PrusaLinkClient(
        "printer.test",
        DUMMY_KEY,
        transport=httpx.MockTransport(lambda r: httpx.Response(409, request=r)),
    )
    try:
        with pytest.raises(httpx.HTTPStatusError):
            await client.upload_file("usb", "a.gcode", b"x")
    finally:
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("method_name", ["get_printer", "get_job", "get_version"])
@pytest.mark.parametrize(
    ("failure", "expected_exception"),
    [
        ("unauthorized", httpx.HTTPStatusError),
        ("timeout", httpx.TimeoutException),
        ("connect", httpx.ConnectError),
    ],
)
async def test_get_methods_raise_for_request_failures(
    method_name: str,
    failure: str,
    expected_exception: type[httpx.HTTPError],
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if failure == "unauthorized":
            return httpx.Response(401, json={"error": "unauthorized"})
        if failure == "timeout":
            raise httpx.ReadTimeout("timed out", request=request)
        raise httpx.ConnectError("connection failed", request=request)

    client = PrusaLinkClient(
        "printer.test",
        DUMMY_KEY,
        transport=httpx.MockTransport(handler),
    )
    try:
        with pytest.raises(expected_exception):
            await getattr(client, method_name)()
    finally:
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["unauthorized", "timeout"])
async def test_is_online_returns_false_for_http_failures(failure: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if failure == "unauthorized":
            return httpx.Response(401, json={"error": "unauthorized"})
        raise httpx.ReadTimeout("timed out", request=request)

    client = PrusaLinkClient(
        "printer.test",
        DUMMY_KEY,
        transport=httpx.MockTransport(handler),
    )
    try:
        result = await client.is_online()
    finally:
        await client.close()

    assert result is False
