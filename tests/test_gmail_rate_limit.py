"""A read Gmail refuses for speed waits and retries; nothing else does."""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

import sellbird.integrations.gmail as gmail
from sellbird.integrations.gmail import GmailProvider

QUOTA_403 = {"error": {"code": 403, "message": (
    "Quota exceeded for quota metric 'Total Query Cost' and limit "
    "'Units per minute per user' of service 'gmail.googleapis.com'"),
    "errors": [{"reason": "rateLimitExceeded"}]}}
PERMISSION_403 = {"error": {"code": 403, "message": "Insufficient Permission",
                            "errors": [{"reason": "insufficientPermissions"}]}}


def provider(answers, monkeypatch):
    """A provider whose Gmail answers ``answers`` in order; records waits."""
    calls, waits = [], []
    queue = list(answers)

    def handle(request):
        calls.append(request)
        status, body, headers = queue.pop(0)
        return httpx.Response(status, text=json.dumps(body), headers=headers)

    async def fake_sleep(seconds):
        waits.append(seconds)

    monkeypatch.setattr(gmail, "_sleep", fake_sleep)
    p = GmailProvider(SimpleNamespace(), SimpleNamespace(),
                      transport=httpx.MockTransport(handle))
    p._token = AsyncMock(return_value="synthetic-token")
    return p, calls, waits


@pytest.mark.asyncio
async def test_a_rate_limited_read_waits_and_succeeds(monkeypatch):
    p, calls, waits = provider([
        (403, QUOTA_403, {}),
        (429, {}, {"Retry-After": "7"}),
        (200, {"id": "m1"}, {}),
    ], monkeypatch)
    assert await p._request("GET", "/messages/m1") == {"id": "m1"}
    assert len(calls) == 3
    assert waits == [gmail.RATE_LIMIT_WAITS[0], 7]


@pytest.mark.asyncio
async def test_a_read_still_limited_after_every_wait_fails(monkeypatch):
    tries = len(gmail.RATE_LIMIT_WAITS) + 1
    p, calls, waits = provider([(403, QUOTA_403, {})] * tries, monkeypatch)
    assert await p._request("GET", "/messages/m1") is None
    assert len(calls) == tries
    assert waits == list(gmail.RATE_LIMIT_WAITS)


@pytest.mark.asyncio
async def test_a_permissions_403_is_not_retried(monkeypatch):
    p, calls, waits = provider([(403, PERMISSION_403, {})], monkeypatch)
    assert await p._request("GET", "/messages/m1") is None
    assert len(calls) == 1 and waits == []


@pytest.mark.asyncio
async def test_a_send_is_never_repeated(monkeypatch):
    p, calls, waits = provider([(429, {}, {})], monkeypatch)
    assert await p._request("POST", "/messages/send", sending=True) is None
    assert len(calls) == 1 and waits == []


@pytest.mark.asyncio
async def test_an_unreasonable_retry_after_uses_the_default_wait(monkeypatch):
    p, calls, waits = provider([
        (429, {}, {"Retry-After": "3600"}),
        (200, {"id": "m1"}, {}),
    ], monkeypatch)
    assert await p._request("GET", "/messages/m1") == {"id": "m1"}
    assert waits == [gmail.RATE_LIMIT_WAITS[0]]
