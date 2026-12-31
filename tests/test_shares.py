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
        use["all"] = max(use["all"], sum(tokens(r) for t, _, r in sent if start <= t < start + 60))
        use["requests"] = max(use["requests"], sum(start <= t < start + 60 for t, _, _ in sent))
    return use


def test_three_shares_are_used_within_their_limits(setup):
    used = {}
    for shares in ("v-swift:61000:off", THREE):
        client, clock, sent = setup(shares)
        ask(client, clock, 40)
        used[shares] = clock.now - 1000
        use = peaks(sent, clock)
        assert use["v-swift"] <= 61000 and use["v-pro"] <= 49000 and use["v-flash"] <= 74000 and use["requests"] <= 18 and use["all"] <= 184000, use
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


@pytest.mark.parametrize("bad", ["v-swift:61000", "v-swift:0:off", "v-swift:1000:off,v-swift:1000:off", "v-swift:1000:low", "other:1000:off"])
def test_invalid_shares_are_errors(setup, bad):
    with pytest.raises(ValueError):
        setup(bad)


ROLES = {"A": ("v-swift", "off", ""), "B": ("v-swift", "off", "v-pro:medium"), "C": ("v-pro", "medium", "")}


@pytest.mark.parametrize("quota, tpm, rpm, share", [("private", 270000, 27, 270000), ("public", 184000, 18, None)])
@pytest.mark.parametrize("roles", ROLES)
def test_every_role_keeps_its_model_and_the_quota(setup, monkeypatch, quota, tpm, rpm, share, roles):
    """Fixed roles never move to another model because a share is full. They wait instead."""
    name, reasoning, checks = ROLES[roles]
    for key, value in dict(QUOTA=quota, TOKENS_PER_MINUTE=tpm, MODEL=name, REASONING=reasoning, CHECKS=checks).items():
        monkeypatch.setattr(model, key, value)
    client, clock, sent = setup("")
    monkeypatch.setattr(model, "REQUESTS_PER_MINUTE", rpm)
    limits = {"v-swift": 61000, "v-pro": 49000}
    for role in ("step", "step", "check", "screen") * 12:
        client.careful, client.screen = role == "check", role == "screen"
        ask(client, clock, 1)
        used = sent[-1][1]
        assert used == {"step": name, "check": checks.split(":")[0] or name, "screen": "v-swift"}[role]
        assert sent[-1][2].get("reasoning_effort") == ("medium" if used == "v-pro" else None)
    use = peaks(sent, clock)
    assert all(use[n] <= (share or limits[n]) for n in limits) and use["all"] <= tpm and use["requests"] <= rpm


def test_another_model_of_the_run_steps_in_during_an_outage(setup, monkeypatch):
    def pro_is_down(sent):
        if sent[-1][1] == "v-pro":
            raise RateLimitError("quota", response=httpx.Response(429, request=httpx.Request("POST", "https://example.invalid"),
                                                                  headers={"retry-after": "1"}), body=None)
    monkeypatch.setattr(model, "CHECKS", "v-pro:medium")
    client, clock, sent = setup("", pro_is_down)
    client.careful = True
    ask(client, clock, 1)
    assert [n for _, n, _ in sent] == ["v-pro"] * 3 + ["v-swift"] and client.recovery["recovered"]


def test_the_run_says_which_quota_it_had(monkeypatch):
    for key, value in dict(SHARES="", QUOTA="public", TOKENS_PER_MINUTE=184000, REQUESTS_PER_MINUTE=18, CHECKS="v-pro:medium").items():
        monkeypatch.setattr(model, key, value)
    assert model.setup() == {"models": "v-swift:61000:off,v-pro:49000:medium", "steps": "v-swift", "checks": "v-pro:medium",
                             "temperature": "default", "quota": "public", "tokens_per_minute": 184000, "requests_per_minute": 18}
    monkeypatch.setattr(model, "CHECKS", "v-swift:on")
    with pytest.raises(ValueError, match="two reasoning settings"):
        model.configuration()


def test_the_public_limits_stay_below_the_documented_ones():
    total, requests, shares = model.QUOTAS["public"]
    assert total < 200000 and requests < 20 and all(shares[n] < limit for n, limit in {"v-flash": 80000, "v-swift": 66700, "v-pro": 53300}.items())
    total, requests, shares = model.QUOTAS["private"]
    assert total < 300000 and requests < 30 and not shares


def test_without_settings_there_is_one_model_with_the_private_quota():
    assert model.QUOTA == "private" and model.configuration() == "v-swift:270000:off"
