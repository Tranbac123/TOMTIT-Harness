"""The final check takes place, covers what is saved last, and never runs in circles. Scripted replies only."""

import json
import time

import pytest
from test_progress import TASK, WRITE, play, review, shell

from tomtit.agent import CHECK_AGAIN, CHECKS, UNCHECKED, AgentState
from tomtit.tools import Contract

READ = shell("print(open('/app/output/b.txt').read())")
FIX = shell("open('/app/output/b.txt','w').write('6')")


def asked(script, text):
    return [i for i, (_, m) in enumerate(script.seen) if text[:40] in str(m[-1]["content"])]


@pytest.mark.parametrize("plan, status, again, unchecked, calls", [
    ([WRITE, None, READ, None], "completed", 0, 0, 4),  # the normal case costs no extra call
    ([WRITE, None, None, READ, None], "completed", 0, 1, 5),  # text instead of the required tool
    ([WRITE, None, shell("print(1)"), None, READ, None], "completed", 0, 1, 6),  # a tool, but not on the outputs
    ([WRITE, None, FIX, None, READ, None], "completed", 1, 0, 6),  # a correction is read again, once
    ([WRITE, None] + [None] * 9, "completed_unchecked", 0, CHECKS, 3 + CHECKS),  # never checked: said so, no endless loop
    ([WRITE, None] + [FIX, None, WRITE, None] * 5, "completed_unchecked", CHECKS, 0, 4 + 2 * CHECKS),  # changed every time
])
def test_final_check(tmp_path, monkeypatch, plan, status, again, unchecked, calls):
    script, trace = play(tmp_path, monkeypatch, TASK, plan)
    assert (trace["extra"]["status"], len(asked(script, CHECK_AGAIN)), len(asked(script, UNCHECKED)), len(script.seen)) == (
        status, again, unchecked, calls)


def test_a_review_does_not_skip_the_second_look(tmp_path, monkeypatch):
    def replies(n, messages, tools):
        if tools[0]["function"]["name"] == "review":
            return review(("copy", "5", True))
        last = str(messages[-1]["content"])
        return WRITE if n == 1 else FIX if "independent check is left" in last else shell(
            f"print({n}, open('/app/output/b.txt').read())")
    script, trace = play(tmp_path, monkeypatch, TASK, replies)
    assert trace["extra"]["status"] == "completed" and len(asked(script, CHECK_AGAIN)) == 1


def test_little_time_is_not_spent_on_more_checks():
    state = AgentState(Contract.parse(TASK), [], time.monotonic() + 30)
    state.audited = True
    state.ask_check()
    assert not state.open_check() and state.done == "completed_unchecked"


def test_short_documents_stand_in_the_first_message(tmp_path, monkeypatch):
    """The rules are there from the start, stay there, and the final check goes back to them."""
    long = [shell(f"print('{c}' * 7000)") for c in "abc"]
    plan = [("read_pdf", {"path": "/app/files/a.txt"}), WRITE, *long, None, READ, None]
    script, trace = play(tmp_path, monkeypatch, TASK, plan)
    first = script.seen[0][1][0]["content"]
    assert "=== /app/files/a.txt ===\n5" in first and first in script.seen[-1][1][0]["content"]
    assert "stands in full in the first message" in script.seen[1][1][-1]["content"]
    audit = next(m[-1]["content"] for _, m in script.seen if "audit once" in str(m[-1]["content"]))
    assert "clause by clause: /app/files/a.txt" in audit and trace["steps"][0]["message"] == first


def test_many_or_long_documents_are_left_to_the_model(tmp_path, monkeypatch):
    for name, count, text in (("many", 5, "5"), ("long", 1, "x" * 7000)):
        root = tmp_path / name
        (root / "files").mkdir(parents=True)
        for i in range(count):
            (root / "files" / f"f{i}.txt").write_text(text)
        script, _ = play(root, monkeypatch, TASK, [WRITE, None, READ, None])
        given = [f for f in ("a.txt", *(f"f{i}.txt" for i in range(count))) if f"=== /app/files/{f} ===" in script.seen[0][1][0]["content"]]
        assert given == ([] if name == "many" else ["a.txt"])
