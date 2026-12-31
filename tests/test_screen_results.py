"""A pressed button is no result: what counts is what a later screenshot shows. Synthetic records and scripted answers."""

import asyncio
import json
import time

import pytest
from test_decisions import HEAD_ONLY, says
from test_gui import LOCAL, Desk, call
from test_progress import play

from tomtit.agent import AgentState
from tomtit.decisions import Decisions, committing
from tomtit.gui import gui_scope, locate, screen_action
from tomtit.tools import Contract, execute

DECISION = {"record": "R-7", "outcome": "reject OVER_LIMIT", "rule": "Clause 2", "observed": "amount 950"}
PRESS = [{"do": "click", "target": 'button "Reject"'}]
CONFIRM = [{"do": "click", "target": 'button "Confirm"'}]
AWAY = [{"do": "click", "target": 'link "Back"'}]


def shows(*answers):
    left, seen = list(answers), []
    async def look(question):
        if question.startswith("A button is about"):
            return {"done": "unclear", "shown": ""}  # this program has no field for a reason on its form
        seen.append(question)
        done, shown = left.pop(0) if len(left) > 1 else left[0]
        return {"done": done, "shown": shown}
    look.seen = seen
    return look


def gate(task="Decide the requests."):
    found = Decisions(task=task)
    found.keep("rules.pdf", HEAD_ONLY)
    return found


def press(found, actions, decision, look):
    """One step as the loop does it: the check, the press, then a look at the new screenshot."""
    asyncio.run(found.allow(actions, decision, says("yes", "Requests above 900 are rejected with OVER_LIMIT"), look))
    if found.current and any(map(committing, actions)):
        return asyncio.run(found.observe(found.carried_out(), look))
    return ""


def test_a_page_that_asks_again_is_no_result():
    """As recorded: the button led to a question, "back" was pressed instead of "confirm", and the record was taken for done."""
    found = gate()
    text = press(found, PRESS, DECISION, shows(("no", "Really reject R-7?")))
    assert "not done yet. The screen shows: Really reject R-7?" in text and [r["record"] for r in found.open] == ["R-7"]
    press(found, AWAY, None, None)
    assert found.open and found.open[0]["state"] == "not done"  # leaving the page does not settle it
    # It was not carried out, so it may be decided again, and is confirmed by the state on the screen only.
    press(found, PRESS, DECISION, shows(("no", "Really reject R-7?")))
    text = press(found, CONFIRM, None, shows(("yes", "R-7 Rejected (OVER_LIMIT)")))
    assert "Seen on the screen: R-7: R-7 Rejected" in text and not found.open


def test_yes_without_words_on_the_screen_confirms_nothing():
    found = gate()
    assert "the result is not visible" in press(found, PRESS, DECISION, shows(("yes", " ")))
    assert found.open[0]["state"] == "unknown"


def test_what_is_done_or_uncertain_is_not_pressed_again():
    found = gate()
    press(found, PRESS, DECISION, shows(("yes", "R-7 Rejected")))
    with pytest.raises(ValueError, match="Give decision with it"):
        press(found, PRESS, None, shows(("yes", "R-7 Rejected")))
    with pytest.raises(ValueError, match="R-7 is done already, the screen showed: R-7 Rejected"):
        press(found, PRESS, DECISION, shows(("yes", "R-7 Rejected")))
    found, blind = gate(), shows(("unclear", ""))
    press(found, PRESS, DECISION, blind)
    for _ in range(4):  # however often it is tried
        with pytest.raises(ValueError, match="could do it twice"):
            press(found, PRESS, DECISION, blind)
    press(found, PRESS, DECISION, shows(("no", "R-7 waiting"), ("yes", "R-7 Rejected")))  # its old state is visible now
    assert not found.open
    # A result that was seen can be corrected by another decision.
    press(found, [{"do": "click", "target": 'button "Approve"'}], {**DECISION, "outcome": "approve"}, shows(("yes", "R-7 Approved")))
    assert found.results["r 7"]["shown"] == "R-7 Approved"


def test_a_repetition_the_task_asks_for_stays_possible():
    found, seen = gate("Press Send for R-7 two times, one after the other."), shows(("yes", "sent"))
    send = [{"do": "click", "target": 'button "Send"'}]
    decision = {**DECISION, "outcome": "send", "repeat": "Press Send for R-7 two times"}
    press(found, send, decision, seen)
    press(found, send, decision, seen)
    with pytest.raises(ValueError, match="done already"):
        press(found, send, decision, seen)
    with pytest.raises(ValueError, match="repeat must quote"):
        press(found, send, {**decision, "repeat": "please do it three times"}, seen)


def test_without_time_for_a_look_the_page_can_still_be_confirmed():
    found = gate()
    press(found, PRESS, DECISION, None)
    press(found, CONFIRM, DECISION, None)
    assert found.open[0]["state"] == "unknown" and found.open[0]["steps"] == 2


def test_finishing_names_what_was_not_seen():
    state = AgentState(Contract.parse(LOCAL + "Write /app/output/a.json"), [], time.monotonic() + 500)
    state.outputs, state.contract.gui.actions, state.audited = {"/app/output/a.json": ""}, 1, True
    state.decisions = gate()
    press(state.decisions, PRESS, DECISION, shows(("unclear", "")))
    assert "result was not seen: R-7" in state.status_line()
    done = json.dumps({"evidence": "All done", "unresolved": []})
    for _ in range(2):
        text, ok = state.finish(done)
        assert not ok and "R-7 (reject OVER_LIMIT)" in text and state.status == "running"
    assert state.finish(done)[1] and state.status == "completed_unconfirmed_change"
    assert state.report["not_seen"] == ["R-7 (reject OVER_LIMIT)"]


def test_a_place_with_another_label_is_not_clicked(tmp_path):
    env, gui = Desk(tmp_path), gui_scope(LOCAL)
    def answer(**reply):
        async def ask(messages, tools, target):
            from types import SimpleNamespace as N
            return N(choices=[N(message=N(tool_calls=[N(function=N(arguments=json.dumps(reply)))]))])
        return ask
    find = lambda target, **reply: asyncio.run(locate(answer(visible=True, x=400, y=500, **reply), gui, target))
    gui.image = "data:"
    assert find('link "2" below the table', text="2") == find('button "Reject request"', text="Reject") == [400, 500]
    assert find('field "Reason"', text="OVER_LIMIT") == find('link "2"') == find("icon 'gear'", text="x") == [400, 500]
    assert find('tab "Requests of the department"', text="Requests of the dep…") == find('nút "Duyệt"', text="DUYỆT phiếu") == [400, 500]
    for target, text in (('nút "Duyệt"', "Không duyệt"), ('nút "Không duyệt"', "Duyệt"), ('link "2"', "21"), ('link "2"', "1 2 3")):
        with pytest.raises(ValueError, match="says"):
            find(target, text=text)
    with pytest.raises(ValueError, match="says 'R-12 Sales'"):
        find('link "2" below the table', text="R-12 Sales")
    with pytest.raises(ValueError, match="Nothing was done"):
        asyncio.run(screen_action(call("screen", note="n", actions=[{"do": "click", "target": 'link "2"'}]), env, gui,
                                  time.monotonic() + 20, execute, ask=answer(visible=True, x=4, y=5, text="Sales")))
    assert not env.log


def test_the_agent_reports_what_the_screen_showed(tmp_path, monkeypatch):
    """Through the whole loop, with nothing but screenshots, mouse and keyboard."""
    from openai.types.chat import ChatCompletion
    states, asked = iter([("no", "Really reject?"), ("yes", "R-7 Rejected")]), []
    steps = iter([{"note": "look", "actions": []}, {"note": "reject", "actions": PRESS, "decision": DECISION},
                  {"note": "confirm", "actions": CONFIRM}])
    def side(content):
        text = content if isinstance(content, str) else content[0]["text"]
        if text.startswith("Find"):
            return "point", {"visible": True, "x": 5, "y": 5}
        if text.startswith("A button was pressed"):
            assert content[1]["type"] == "image_url"
            asked.append(text)
            done, shown = next(states)
            return "report", {"done": done, "shown": shown}
        return "judge", {"follows": "yes", "clause": "rejected with OVER_LIMIT", "reason": "950 is above 900"}
    def wrap(script):
        async def complete(self, messages, tools, required, deadline):
            if messages[0]["role"] == "system":
                return await script(self, messages, tools, required, deadline)
            name, args = side(messages[0]["content"])
            return ChatCompletion.model_validate(dict(id=f"q{time.monotonic()}", model="m", object="chat.completion", created=1, choices=[
                dict(index=0, finish_reason="tool_calls", message={"role": "assistant", "content": None, "tool_calls": [
                    {"id": f"s{time.monotonic()}", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}]})]))
        return complete
    def replies(n, messages, tools):
        args = next(steps, None)
        return ("screen", args) if args else ("finish", {"evidence": "e", "unresolved": []})
    env = Desk(tmp_path)
    task = LOCAL + "Requests above 900 are rejected with OVER_LIMIT. Decide them in the app."
    script, trace = play(tmp_path, monkeypatch, task, replies, env, wrap)
    after = [str(m[-1]["content"]) for _, m in script.seen]
    assert "not done yet. The screen shows: Really reject?" in after[2] and "Seen on the screen: R-7: R-7 Rejected" in after[3]
    assert len(asked) == 2 and trace["extra"]["status"] == "completed"
    assert trace["extra"]["screen_results"] == [{"times": 1, "steps": 2, "record": "R-7", "outcome": "reject OVER_LIMIT", "code": "OVER_LIMIT",
                                                 "state": "confirmed", "shown": "R-7 Rejected"}]
    assert all(line.split()[1] in ("mousemove", "click") for line in env.log)
