"""Steps go to the model that has quota left. Traffic and clock are replaced."""

import asyncio
import collections
import time
from types import SimpleNamespace

import httpx
import pytest
from openai import RateLimitError

from tomtit import model

THREE = "v-swift:61000:off,v-pro:49000:medium,v-flash:74000:off"


class Clock:
    def __init__(self, monkeypatch):
        self.now = 1000.0
        monkeypatch.setattr(model, "time", SimpleNamespace(monotonic=lambda: self.now))
        async def sleep(seconds):
            self.now += seconds
        monkeypatch.setattr(model, "asyncio", SimpleNamespace(sleep=sleep, timeout=asyncio.timeout))


@pytest.fixture
def setup(monkeypatch):
    def make(shares, answer=lambda sent: 0):
        monkeypatch.setattr(model, "SHARES", shares)
        monkeypatch.setattr(model, "REQUESTS_PER_MINUTE", 18)
        monkeypatch.setattr(model.Model, "window", collections.deque())
        monkeypatch.setattr(model.Model, "closed", {})
        monkeypatch.setenv("VNPTAI_MODELS", "x/v-flash,x/v-swift,x/v-pro")
        clock, sent = Clock(monkeypatch), []
        client = model.Model(SimpleNamespace(resolved_base_url="https://example.invalid/v1", api_key="fixture"))
        async def create(**request):
            sent.append((clock.now, request["model"].split("/")[1], request))
            answer(sent)
            clock.now += 2
            tokens = len(str(request["messages"])) // 4
            return SimpleNamespace(usage=SimpleNamespace(prompt_tokens=tokens, completion_tokens=300, total_tokens=tokens + 300))
        monkeypatch.setattr(client.client.chat.completions, "create", create)
        return client, clock, sent
    return make


def ask(client, clock, count, chars=40000, content=None):
    async def run():
        for _ in range(count):
            await client.complete([{"role": "user", "content": content or "x" * chars}], [], True, clock.now + 500)
    asyncio.run(run())


def peaks(sent, clock):
    """Most tokens per model and most requests in any 60 seconds."""
    tokens = lambda r: len(str(r["messages"])) // 4 + 300
    use = collections.Counter()
    for start, _, _ in sent:
        for name in ("v-swift", "v-pro", "v-flash"):
            use[name] = max(use[name], sum(tokens(r) for t, m, r in sent if m == name and start <= t < start + 60))
        use["requests"] = max(use["requests"], sum(start <= t < start + 60 for t, _, _ in sent))
    return use


def test_three_shares_are_used_within_their_limits(setup):
    used = {}
    for shares in ("v-swift:61000:off", THREE):
        client, clock, sent = setup(shares)
        ask(client, clock, 40)
        used[shares] = clock.now - 1000
        use = peaks(sent, clock)
        assert use["v-swift"] <= 61000 and use["v-pro"] <= 49000 and use["v-flash"] <= 74000 and use["requests"] <= 18, use
        assert sent[0][1] == "v-swift"
    assert used[THREE] < 0.45 * used["v-swift:61000:off"], used


def test_every_model_gets_its_own_options(setup):
    client, clock, sent = setup(THREE)
    ask(client, clock, 12)
    for _, name, request in sent:
        assert request.get("reasoning_effort") == ("medium" if name == "v-pro" else None)
    assert {name for _, name, _ in sent} == {"v-swift", "v-pro", "v-flash"} and client.used.startswith("x/")


def test_checks_prefer_a_model_that_reasons(setup):
    client, clock, sent = setup(THREE)
    client.careful = True
    ask(client, clock, 1)
    client.careful = False
    ask(client, clock, 1)
    assert [name for _, name, _ in sent] == ["v-pro", "v-swift"]


def test_only_screen_positions_stay_with_one_model(setup):
    other = "v-pro:49000:medium,v-swift:61000:off,v-flash:74000:off"
    for shares, screen, expected in ((THREE, True, {"v-swift"}), (other, True, {"v-swift"}), (other, False, {"v-swift", "v-pro", "v-flash"})):
        client, clock, sent = setup(shares)
        client.screen = screen
        ask(client, clock, 25, content=[{"type": "text", "text": "x" * 40000}])
        assert {name for _, name, _ in sent} == expected


def test_a_refusal_for_quota_moves_the_step_on(setup):
    def refuse(sent):
        if sent[-1][1] == "v-swift":
            raise RateLimitError("quota", response=httpx.Response(429, request=httpx.Request("POST", "https://example.invalid")), body=None)
    client, clock, sent = setup(THREE, refuse)
    ask(client, clock, 3, chars=4000)
    assert [name for _, name, _ in sent] == ["v-swift", "v-pro", "v-pro", "v-pro"] and clock.now < 1010


def test_switches_and_waits_are_recorded(setup):
    client, clock, sent = setup(THREE)
    routes = []
    for _ in range(25):
        ask(client, clock, 1)
        routes.append((client.used, client.route))
    assert routes[0] == ("x/v-swift", {"at": 1000.0, "first_choice": "x/v-swift", "waited": 0})
    assert all(("skipped" in r) == (used != "x/v-swift") for used, r in routes)
    assert {"x/v-swift": "token limit"} in [r.get("skipped") for _, r in routes] and any(r["waited"] > 5 for _, r in routes)


def test_a_short_outage_is_survived(setup):
    """Every model gets its own retries, so three models do not use them up in two seconds."""
    from openai import APIConnectionError
    def down(sent):
        if sent[-1][0] < 1015:
            raise APIConnectionError(request=httpx.Request("POST", "https://example.invalid"))
    client, clock, sent = setup(THREE, down)
    ask(client, clock, 1, chars=4000)
    assert clock.now < 1040 and len(client.retries) >= 4
    client, clock, sent = setup(THREE, lambda sent: (_ for _ in ()).throw(APIConnectionError(request=httpx.Request("POST", "https://e.invalid"))))
    with pytest.raises(APIConnectionError):
        ask(client, clock, 1, chars=4000)
    assert len(sent) <= 12


@pytest.mark.parametrize("bad", ["v-swift:61000", "v-swift:0:off", "v-swift:1000:off,v-swift:1000:off", "v-swift:1000:low", "other:1000:off"])
def test_invalid_shares_are_errors(setup, bad):
    with pytest.raises(ValueError):
        setup(bad)


def test_without_shares_there_is_one_model(monkeypatch):
    monkeypatch.setattr(model, "SHARES", "")
    assert list(model.shares(model.configuration())) == ["v-swift"]
