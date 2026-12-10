"""Shared fixtures.

Tests never contact an upstream: the client gets a mock transport, the gate gets a fake clock,
and sleeps are recorded instead of performed. The one exception is the cross-process spacing
proof, which runs real child processes against real time because that is what it proves.
"""

from collections.abc import Callable
from pathlib import Path

import httpx2
import pytest

from osrs_lookup.cache import Cache
from osrs_lookup.config import Settings
from osrs_lookup.service import Gateway
from tests.shapes import Router

TEST_USER_AGENT = "osrs-lookup/0.1.0 (https://example.com/osrs-lookup; Contact: tester@example.com)"
WIKI_API = "https://oldschool.runescape.wiki/api.php"
PRICES_API = "https://prices.runescape.wiki/api/v1/osrs"


class Clock:
    """A clock a test can advance, so time-based rules can be proved without waiting."""

    def __init__(self, start: float = 1_800_000_000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class FakeUpstream:
    """Stands in for the allowed hosts. Records every request and answers from a queue."""

    def __init__(self, *responses: httpx2.Response | Callable) -> None:
        self.responses: list[httpx2.Response | Callable] = list(responses)
        self.requests: list[httpx2.Request] = []

    def enqueue(self, response: httpx2.Response | Callable) -> None:
        self.responses.append(response)

    def transport(self) -> httpx2.MockTransport:
        return httpx2.MockTransport(self.handle)

    def handle(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        if not self.responses:
            return httpx2.Response(200, json={})
        item = self.responses.pop(0)
        return item(request) if callable(item) else item

    @property
    def urls(self) -> list[str]:
        return [str(request.url) for request in self.requests]

    def header(self, index: int, name: str) -> str | None:
        return self.requests[index].headers.get(name)


def make_settings(cache_path: Path, **overrides) -> Settings:
    base = {
        "user_agent": TEST_USER_AGENT,
        "cache_path": cache_path,
        "max_requests": 20,
        "window_minutes": 15,
        "session": "default",
        "min_interval": 1.0,
        "api_token": None,
    }
    base.update(overrides)
    return Settings(**base)


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return make_settings(tmp_path / "cache.db")


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def upstream() -> FakeUpstream:
    return FakeUpstream()


@pytest.fixture
def make_gateway(tmp_path: Path):
    """Build a Gateway wired to the fake upstream.

    Returns (gateway, clock, backoff_sleeps). ``backoff_sleeps`` records only the waits for
    429 and 503 responses; waits for a rate-limiter slot go to ``slot_sleeps`` instead.
    """

    def make(
        fake: FakeUpstream | None = None,
        *,
        settings: Settings | None = None,
        clock: Clock | None = None,
        cache: Cache | None = None,
        slot_sleeps: list[float] | None = None,
        transport: httpx2.BaseTransport | None = None,
    ) -> tuple[Gateway, Clock, list[float]]:
        """``transport`` replaces ``fake`` for upstreams that answer by request URL."""
        resolved = settings or make_settings(tmp_path / "cache.db")
        tick = clock or Clock()
        backoff_sleeps: list[float] = []
        slots = slot_sleeps if slot_sleeps is not None else []
        gateway = Gateway(
            resolved,
            cache=cache if cache is not None else Cache(resolved.cache_path),
            transport=transport or (fake or FakeUpstream()).transport(),
            clock=tick,
            sleep=slots.append,
            backoff_sleep=backoff_sleeps.append,
        )
        return gateway, tick, backoff_sleeps

    return make


@pytest.fixture
def make_routed(make_gateway, tmp_path):
    """Build a Gateway whose upstream answers by request URL. See ``tests.shapes.Router``.

    Returns (gateway, router, clock). Register answers on the router before the first lookup.
    """

    def start(**overrides: object) -> tuple[Gateway, Router, Clock]:
        router = Router()
        settings = make_settings(tmp_path / "cache.db", **overrides)
        gateway, clock, _ = make_gateway(transport=httpx2.MockTransport(router), settings=settings)
        return gateway, router, clock

    return start
