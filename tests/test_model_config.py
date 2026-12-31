"""One explicit configuration per run. All traffic is replaced."""
import asyncio
import time
from collections import deque
from types import SimpleNamespace as NS

import pytest
from tomtit import model


@pytest.mark.parametrize("name, reasoning, temperature, expected", [
    ("v-swift", "off", "", {}),
    ("v-swift", "on", "1.0", {"temperature": 1.0, "extra_body": {"chat_template_kwargs": {"enable_thinking": True}}}),
    ("v-flash", "on", "", {"extra_body": {"chat_template_kwargs": {"enable_thinking": True}}}),
    ("v-pro", "medium", "", {"reasoning_effort": "medium"})])
def test_documented_settings(name, reasoning, temperature, expected):
    assert model.settings(name, reasoning, temperature) == expected


@pytest.mark.parametrize("name, reasoning", [("v-pro", "on"), ("v-swift", "medium"), ("v-swift", "high"), ("x", "on")])
def test_undocumented_settings_are_errors(name, reasoning):
    with pytest.raises(ValueError, match="no reasoning setting"):
        model.settings(name, reasoning)


def test_configuration_is_sent_and_retries_are_recorded(monkeypatch):
    monkeypatch.setenv("VNPTAI_MODELS", "example/v-flash,example/v-swift,example/v-pro")
    monkeypatch.setattr(model, "MODEL", "v-pro")
    monkeypatch.setattr(model, "REASONING", "medium")
    monkeypatch.setattr(model, "BACKOFF", (0, 0))
    monkeypatch.setattr(model.Model, "window", deque())
    monkeypatch.setattr(model.Model, "closed", {})
    connection = NS(resolved_base_url="https://example.invalid/v1", model_id="example/v-swift", api_key="fixture")
    client, sent = model.Model(connection), []
    assert client.name == "example/v-pro"
    async def create(**options):
        sent.append(options)
        if len(sent) == 1:
            raise TimeoutError
        return NS(usage=None)
    client.client = NS(chat=NS(completions=NS(create=create)))
    asyncio.run(client.complete([{"role": "user", "content": "x"}], None, False, time.monotonic() + 30))
    assert [s["reasoning_effort"] for s in sent] == ["medium"] * 2 and sent[0]["model"] == "example/v-pro"
    assert [r["error"] for r in client.retries] == ["TimeoutError"] and client.recovery["recovered"]


def test_a_model_outside_the_official_list_is_refused(monkeypatch):
    monkeypatch.setenv("VNPTAI_MODELS", "example/v-swift")
    monkeypatch.setattr(model, "MODEL", "other")
    with pytest.raises(ValueError, match="model connection"):
        model.Model(NS(resolved_base_url="https://example.invalid/v1", model_id="other", api_key="fixture"))


def test_default_quota_is_that_of_one_round_2_task():
    # 300,000 tokens and 30 requests per minute for all models together, with a margin.
    assert 200000 < model.TOKENS_PER_MINUTE < 300000 and 20 < model.REQUESTS_PER_MINUTE < 30
