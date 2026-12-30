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
