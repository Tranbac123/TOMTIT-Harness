"""Step budget, completion and loops. Synthetic tasks and scripted replies only."""

import asyncio
import json
import time

import pytest
from test_tomtit import Fixture

from tomtit.progress import CEILING, REVIEWS, STEPS, Progress, open_items


class Script:
    """A model with fixed replies. A reply is a tool call, None for a text answer, or a function of the messages."""

    def __init__(self, replies):
        self.replies, self.seen = replies, []

    async def __call__(self, model, messages, tools, required, deadline):
        from openai.types.chat import ChatCompletion
        self.seen.append(([t["function"]["name"] for t in tools or []], json.loads(json.dumps(messages))))
        n = len(self.seen)
        reply = self.replies(n, messages, tools) if callable(self.replies) else self.replies[n - 1]
        message = {"role": "assistant", "content": reply if isinstance(reply, str) else None if reply else "done"}
        if reply and not isinstance(reply, str):
            message["tool_calls"] = [{"id": f"c{n}", "type": "function", "function": {
                "name": reply[0], "arguments": json.dumps(reply[1])}}]
        return ChatCompletion.model_validate(dict(
            id=f"r{n}", model="m", object="chat.completion", created=1,
            choices=[dict(index=0, finish_reason="tool_calls" if message.get("tool_calls") else "stop", message=message)]))


def play(tmp_path, monkeypatch, instruction, replies, env=None):
    """Run the agent with scripted replies. Returns the script and the trajectory."""
    from harbor.models.agent.context import AgentContext
    from tomtit.agent import TomtitAgent
    from tomtit.model import Model
    monkeypatch.setenv("VNPTAI_MODELS", "example/v-swift")
    monkeypatch.setenv("TOMTIT_TEST_KEY", "synthetic-secret")
    for name in ("files", "output", "logs"):
        (tmp_path / name).mkdir(exist_ok=True)
    (tmp_path / "files" / "a.txt").write_text("5")
    agent = TomtitAgent(logs_dir=tmp_path / "logs", model_name="openai/example/v-swift", base_url="https://example.invalid/v1",
                        model_api_key_name="TOMTIT_TEST_KEY", model_api_format="openai_chat_completions")
    script = Script(replies)
    monkeypatch.setattr(Model, "complete", lambda self, *args: script(self, *args))
    asyncio.run(agent.run(instruction, env or Fixture(tmp_path), AgentContext()))
    return script, json.loads((tmp_path / "logs" / "trajectory.json").read_text())


def shell(command):
    return "run_shell", {"command": command}


def review(*items, doubts=()):
    return "review", {"requirements": [{"requirement": r, "shown_by": s, "met": m} for r, s, m in items], "doubts": list(doubts)}


TASK = "Copy /app/files/a.txt to /app/output/b.txt"
WRITE = shell("open('/app/output/b.txt','w').write(open('/app/files/a.txt').read())")


def test_steps_are_extended_only_while_useful_and_affordable():
    useful = Progress()
    for i in range(300):
        if useful.extend(1000 - i, 5) <= 0:
            break
        useful.taken += 1
        useful.record(f"new {i}", True)
    assert useful.taken == CEILING
    for text, remaining in (("same", 1000), ("new", 20)):  # going in circles, or no time for more
        p = Progress()
        while p.extend(remaining, 5) > 0:
            p.taken += 1
            p.record(text if text == "same" else f"{text} {p.taken}", True)
        assert p.taken == STEPS


def test_a_result_is_new_again_after_a_change():
    p = Progress()
    assert not p.record("exit=0\nA\n[Not kept: wb (Workbook)]", True)
    assert p.record("exit=0\nA", True) and p.repeated == 1
    p.changed()
    assert not p.record("exit=0\nA", True) and p.repeated == 0
    p.record("exit=0\nA", True), p.record("exit=0\nA", True)
    assert p.stuck()


def test_a_claim_without_evidence_stays_open():
    args = review(("a", "row 3", True), ("b", " ", True), ("c", "row 4", False))[1]
    assert open_items(json.dumps(args)) == ["b", "c"]
    args = {"requirements": json.dumps(args["requirements"])[1:-1], "doubts": ["None.", "row 9 has 12, the output says 10"]}
    assert open_items(json.dumps(args)) == ["b", "c", "explain or correct: row 9 has 12, the output says 10"]
    for bad in ('{"requirements": []}', '[]', '{"requirements": ["a"]}'):
        with pytest.raises(ValueError):
            open_items(bad)


def test_endless_checking_ends_with_a_review(tmp_path, monkeypatch):
    def replies(n, messages, tools):
        if tools[0]["function"]["name"] == "review":
            return review(("b.txt equals a.txt", "5", True))
        return WRITE if n == 1 else shell(f"print({n}, open('/app/output/b.txt').read())")
    script, trace = play(tmp_path, monkeypatch, TASK, replies)
    # Five checks, a review, one audit that needs a tool, and more checks until the second review ends it.
    assert trace["extra"]["status"] == "completed" and len(script.seen) == sum(REVIEWS[:2]) + 1
    assert sum("One independent check is left" in str(m[-1]["content"]) for _, m in script.seen) == 1
    assert trace["extra"]["completion"]["requirements"][0]["shown_by"] == "5"


def test_a_review_names_the_open_work(tmp_path, monkeypatch):
    reviews = 0
    def replies(n, messages, tools):
        nonlocal reviews
        if tools[0]["function"]["name"] == "review":
            reviews += 1
            return review(("copy", "5", True), ("add a line X", "X" if reviews > 1 else "", True))
        if "Still open: add a line X" in str(messages[-1]["content"]):
            return shell("open('/app/output/b.txt','w').write('5X')")
        return WRITE if n == 1 else shell(f"print({n}, open('/app/output/b.txt').read())")
    script, trace = play(tmp_path, monkeypatch, TASK, replies)
    assert trace["extra"]["status"] == "completed" and reviews == 3  # open, then met, then met after the audit
    assert (tmp_path / "output" / "b.txt").read_text() == "5X"


def test_saving_the_same_workbook_again_is_no_change(tmp_path):
    from tomtit.tools import Contract, output_state
    import openpyxl
    (tmp_path / "output").mkdir()
    contract, env = Contract.parse("Write /app/output/a.xlsx and /app/output/set/"), Fixture(tmp_path)
    def digest(value, name="x"):
        wb = openpyxl.Workbook()
        wb.active["A1"] = value
        wb.properties.title = name
        wb.save(tmp_path / "output" / "a.xlsx")
        return asyncio.run(output_state(env, contract, time.monotonic() + 20))[1]
    first = digest(1)
    assert first == digest(1, "y") != digest(2)
    (tmp_path / "output" / "set").mkdir()
    before = digest(1)
    (tmp_path / "output" / "set" / "f.txt").write_text("1")
    assert digest(1) != before


def test_a_loop_is_broken_off_and_forgotten(tmp_path, monkeypatch):
    """The same empty search, worded differently each time, as in runs that ended without a result."""
    def replies(n, messages, tools):
        if "Choose something else" in str(messages[-1]["content"]):
            return WRITE
        return None if (tmp_path / "output" / "b.txt").exists() else shell(f"x = [v for v in 'abc' if v == '{n}']\nfor v in x: print(v)")
    script, trace = play(tmp_path, monkeypatch, TASK, replies)
    assert (tmp_path / "output" / "b.txt").read_text() == "5"
    broken = next(m for _, m in script.seen if "Choose something else" in str(m[-1]["content"]))
    calls = [m for m in broken if m.get("tool_calls")]
    assert len(calls) == 2  # the first step kept x, the last one is left of three
    ids = [c["id"] for m in broken for c in m.get("tool_calls") or []]
    assert ids == [m["tool_call_id"] for m in broken if m["role"] == "tool"]


def test_a_loop_after_saving_leads_to_the_review(tmp_path, monkeypatch):
    def replies(n, messages, tools):
        if tools[0]["function"]["name"] == "review":
            return review(("copy", "5", True))
        return WRITE if n == 1 else shell("print(open('/app/output/b.txt').read())")
    script, trace = play(tmp_path, monkeypatch, TASK, replies)
    assert trace["extra"]["status"] == "completed" and len(script.seen) <= 9


def test_a_hopeless_run_writes_what_it_has(tmp_path, monkeypatch):
    def replies(n, messages, tools):
        if "Write the missing outputs now" in str(messages[-1]["content"]):
            return WRITE
        return None if (tmp_path / "output" / "b.txt").exists() else ("read_pdf", {"path": "/app/files/a.txt"})
    script, trace = play(tmp_path, monkeypatch, TASK, replies)
    assert (tmp_path / "output" / "b.txt").read_text() == "5" and len(script.seen) < 20


def test_quota_refusals_follow_the_gateway(monkeypatch):
    from types import SimpleNamespace as NS
    from tomtit.model import QUOTA_WAITS, quota_wait
    assert quota_wait(NS(response=NS(headers={"retry-after": "7"})), 0) == 8
    assert quota_wait(NS(response=NS(headers={"retry-after": "900"})), 0) == 61
    assert [quota_wait(NS(response=NS(headers={})), i) for i in range(3)] == list(QUOTA_WAITS)
