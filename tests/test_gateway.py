"""Gateway failures in Round 2: no second run of a task, so the harness waits, recovers or ends with what is saved."""

import json
from collections import deque

import httpx
import openai
import pytest
from test_progress import TASK, WRITE, play, shell
from test_shares import THREE, ask, setup  # noqa: F401 (fixture)
from test_web_forms import SITE, Shop, shop  # noqa: F401 (fixture)

from tomtit import model
from tomtit.model import asked_wait, backoff, transient

URL = httpx.Request("POST", "https://example.invalid")
LOST = openai.APIConnectionError(request=URL)
ONE = "v-swift:270000:off"


def refused(status, kind, **headers):
    return kind("body", response=httpx.Response(status, request=URL, headers={k.replace("_", "-"): v for k, v in headers.items()}), body=None)


def until(moment, error):
    def answer(sent):
        if sent[-1][0] < moment:
            raise error
    return answer


def test_only_passing_failures_are_repeated(setup):  # noqa: F811
    down = refused(503, openai.InternalServerError)
    quota = refused(429, openai.RateLimitError)
    assert all(map(transient, (LOST, down, quota, TimeoutError(), openai.APITimeoutError(URL), refused(408, openai.APIStatusError))))
    for status, kind in ((400, openai.BadRequestError), (401, openai.AuthenticationError), (404, openai.NotFoundError)):
        error = refused(status, kind)
        client, clock, sent = setup(ONE, until(9e9, error))
        with pytest.raises(kind):
            ask(client, clock, 1, chars=400)
        assert not transient(error) and len(sent) == 1 and client.recovery["recovered"] is False
        assert client.retries[0]["status"] == status and client.retries[0]["wait"] is None


@pytest.mark.parametrize("shares", [ONE, THREE])
def test_an_outage_of_90_seconds_is_survived(setup, shares):  # noqa: F811
    client, clock, sent = setup(shares, until(1090, LOST))
    ask(client, clock, 1, chars=4000)
    assert clock.now < 1090 + 45 and client.recovery["recovered"] and client.recovery["seconds"] >= 88
    waits = [r["wait"] for r in client.retries if r["model"] == "v-swift"]
    assert all(r["error"] == "APIConnectionError" for r in client.retries)
    assert waits[0] < 3 and waits[3] > 10 and max(waits) <= 37.5 and len(sent) < 25  # growing, and bounded


def test_waiting_ends_early_enough_to_write_the_outputs(setup):  # noqa: F811
    for shares in (ONE, THREE):
        client, clock, sent = setup(shares, until(9e9, LOST))
        with pytest.raises(openai.APIConnectionError):
            ask(client, clock, 1, chars=4000)  # the deadline is at 1500
        assert 1420 < sent[-1][0] <= 1500 - model.RESERVE and client.recovery["recovered"] is False
        gaps = [b[0] - a[0] for a, b in zip(sent, sent[1:])]
        assert max(sum(t <= u < t + 60 for u, _, _ in sent) for t, _, _ in sent) <= 18 and sum(g > 0 for g in gaps) > 5


def test_the_gateway_says_how_long(setup):  # noqa: F811
    error = refused(429, openai.RateLimitError, retry_after="42")
    client, clock, sent = setup(ONE, lambda sent: (_ for _ in ()).throw(error) if len(sent) == 1 else None)
    ask(client, clock, 1, chars=4000)
    assert 42 <= sent[1][0] - sent[0][0] <= 44 and client.retries[0]["asked"] == 42
    for text in ("soon", "", "nan", "inf"):
        assert asked_wait(refused(429, openai.RateLimitError, retry_after=text)) is None
    assert asked_wait(refused(429, openai.RateLimitError, retry_after="-3")) == 0
    # A wait that does not fit is not cut short.
    client, clock, sent = setup(ONE, until(9e9, refused(429, openai.RateLimitError, retry_after="3600")))
    with pytest.raises(openai.RateLimitError):
        ask(client, clock, 1, chars=4000)
    assert len(sent) == 1


def test_waits_differ_and_stay_bounded():
    waits = [[backoff(error, n) for n in range(1, 40)] for error in (LOST, refused(429, openai.RateLimitError)) for _ in range(20)]
    assert len({w[0] for w in waits}) == 40 and max(map(max, waits)) <= 75 and min(map(min, waits)) >= 1.5


def behind_a_gateway(monkeypatch, failures):
    """Scripted answers behind the real retry code. failures: number of the request -> error instead of an answer."""
    real, count = model.Model.complete, iter(range(1, 1000))
    monkeypatch.setattr(model, "BACKOFF", (0.01, 0.02))
    monkeypatch.setattr(model.Model, "window", deque())
    monkeypatch.setattr(model.Model, "closed", {})

    def wrap(script):
        async def complete(self, *args):
            async def create(**request):
                if error := failures.get(next(count)):
                    raise error
                return await script(self, *args)
            self.client.chat.completions.create = create
            return await real(self, *args)
        return complete
    return wrap


def test_a_run_goes_on_and_records_the_recovery(tmp_path, monkeypatch):
    replies = [WRITE, None, shell("print(open('/app/output/b.txt').read())"), None]
    _, trace = play(tmp_path, monkeypatch, TASK, replies, wrap=behind_a_gateway(monkeypatch, {2: LOST, 3: TimeoutError()}))
    assert trace["extra"]["status"] == "completed" and "gateway" not in trace["extra"]
    step = next(s for s in trace["steps"] if "retries" in s.get("extra", {}))
    assert [r["error"] for r in step["extra"]["retries"]] == ["APIConnectionError", "TimeoutError"]
    assert step["extra"]["recovery"]["recovered"] and "synthetic-secret" not in json.dumps(trace)


@pytest.mark.parametrize("fail, status", [(1, "gateway_error"), (2, "gateway_error_after_outputs")])
def test_a_lasting_error_ends_the_run_normally(tmp_path, monkeypatch, fail, status):
    wrap = behind_a_gateway(monkeypatch, {fail: refused(400, openai.BadRequestError)})
    _, trace = play(tmp_path, monkeypatch, TASK, [WRITE], wrap=wrap)  # nothing is raised, so what is saved is graded
    assert trace["extra"]["status"] == status and (tmp_path / "output" / "b.txt").exists() == (fail == 2)
    assert trace["extra"]["gateway"] | {"seconds": 0} == {"error": "BadRequestError", "recovered": False, "seconds": 0, "retries": [
        {"model": "v-swift", "error": "BadRequestError", "status": 400, "wait": None, "asked": None}]}


def test_a_change_is_not_sent_again_after_a_gateway_error(tmp_path, monkeypatch, shop):  # noqa: F811
    """Only the question to the model is repeated. The form went out before, and goes out once."""
    task = f"Phê duyệt yêu cầu tại {SITE}/list với phiên /app/.session. Ghi /app/output/report.json"
    replies = [("web_read", {"urls": [SITE + "/list"]}), ("web_submit", {"form": 1, "fields": {"act": "approve"}}),
               shell("open('/app/output/report.json','w').write('{}')")]
    failures = {3: LOST, 4: refused(502, openai.InternalServerError), 6: refused(400, openai.BadRequestError)}
    _, trace = play(tmp_path, monkeypatch, task, replies, env=shop.env, wrap=behind_a_gateway(monkeypatch, failures))
    assert [path for path, _ in Shop.posts] == ["/decide"], trace["steps"][-1]
    assert trace["extra"]["status"] == "gateway_error_after_outputs" and trace["extra"]["submissions"] == {"accepted": 1}
