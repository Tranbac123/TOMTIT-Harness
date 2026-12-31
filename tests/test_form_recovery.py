"""Forms are filled before their button is pressed, and a page that takes no text is left again. Synthetic programs."""

import asyncio
import time

import pytest
from PIL import Image
from test_decisions import HEAD_ONLY, says
from test_gui import LOCAL, Desk, call

from tomtit.decisions import Decisions, committing
from tomtit.gui import gui_scope, screen_action
from tomtit.tools import execute

CLAUSE = "Requests above 900 are rejected with OVER_LIMIT"
REJECT = {"record": "R-7", "outcome": "reject", "code": "OVER_LIMIT", "rule": CLAUSE, "observed": "amount 950"}
click = lambda target: [{"do": "click", "target": target}]
PRESS, CONFIRM, TYPE = click('button "Reject"'), click('button "Confirm"'), [{"do": "type", "target": 'field "Reason code"', "text": "OVER_LIMIT"}]


class Program:
    """A form with a field for the reason, then a page that repeats the values and asks. A step runs as in the loop."""

    def __init__(self, place="on the form", task="Decide the requests."):
        self.gate, self.place = Decisions(task=task), place
        self.gate.keep("rules.pdf", HEAD_ONLY)
        self.page, self.reason, self.saved, self.asked = "form", "", [], []
        self.judge = says("yes", CLAUSE)

    async def look(self, question):
        self.asked.append(question.split(" ")[3])
        if question.startswith("A button is about"):
            has = self.page == ("form" if self.place == "on the form" else "confirm") or self.page == "confirm"
            return {"done": "yes" if self.reason else "no", "shown": f"Reason: {self.reason}"} if has else {"done": "unclear", "shown": ""}
        if self.page == "confirm":
            return {"done": "no", "shown": "Confirm: you are about to reject R-7"}
        return {"done": "yes", "shown": "R-7 Rejected"} if self.saved else {"done": "no", "shown": "R-7 waiting"}

    def step(self, actions, decision=None):
        async def run():
            await self.gate.allow(actions, decision, self.judge, self.look)
            before, target = self.page, actions[0].get("target", "")
            unseen = actions[0]["do"] == "type" and self.page != ("form" if self.place == "on the form" else "confirm")
            if actions[0]["do"] == "type" and not unseen:
                self.reason = actions[0]["text"]
            elif "Reject" in target:
                self.page = "confirm"
            elif "Confirm" in target:
                self.page = "done"
                self.saved.append(self.reason)
            elif "Hủy" in target or "Cancel" in target or "Back" in target:
                self.page = "form"
            self.gate.carried(actions, unseen, self.page != before)
            if self.gate.current and any(map(committing, actions)):
                return await self.gate.observe(self.gate.carried_out(), self.look)
            return ""
        return asyncio.run(run())


def test_a_refusal_is_not_pressed_before_its_reason_is_entered():
    program = Program()
    with pytest.raises(ValueError, match="OVER_LIMIT is not entered.*Enter the code first"):
        program.step(PRESS, REJECT)
    assert program.page == "form"
    program.step(TYPE, REJECT)
    assert "The page asks to confirm. Compare every value" in program.step(PRESS, REJECT)
    assert "R-7 Rejected" in program.step(CONFIRM, REJECT)
    assert program.saved == ["OVER_LIMIT"] and not program.gate.open and not program.gate.undecided


@pytest.mark.parametrize("way", ['button "Hủy"', 'nút "Hủy bỏ"', 'button "Cancel"', 'link "Back"'])
def test_a_confirmation_without_the_reason_is_left_and_corrected(way):
    """As recorded: the page that asks showed an empty reason, it took no text, and the run ended there."""
    program = Program()
    program.page, found = "confirm", program.gate
    found.current = REJECT
    asyncio.run(found.observe(found.carried_out(), program.look))
    for _ in range(5):  # never confirmed without the code, however often it is tried
        with pytest.raises(ValueError, match="would record the decision without it. Leave it"):
            program.step(CONFIRM, REJECT)
    assert program.saved == []
    program.step(click(way))  # needs no decision, and takes nothing back
    assert program.page == "form" and not found.undecided
    program.step(TYPE, REJECT)
    program.step(PRESS, REJECT)
    program.step(CONFIRM, REJECT)
    assert program.saved == ["OVER_LIMIT"]
    with pytest.raises(ValueError, match="done already"):  # and only once
        program.step(PRESS, REJECT)


def test_cancel_takes_a_record_back_everywhere_else():
    program = Program()
    with pytest.raises(ValueError, match="Give decision with it"):
        program.step(click('button "Hủy"'))
    program = Program(task="Cancel the orders the rules forbid.")  # here the page asks whether to cancel
    program.gate.results["r 7"] = {"record": "R-7", "outcome": "hủy đơn", "times": 0, "steps": 1, "state": "not done", "shown": ""}
    program.gate.asking = "R-7"
    assert not program.gate.leaving(click('button "Hủy"')) and program.gate.leaving(click('button "Back"')) is False
    program.gate.results["r 7"]["outcome"] = "reject"
    assert program.gate.leaving(click('button "Hủy"')) and not program.gate.leaving(click('button "Hủy đơn"'))
    program.gate.carried(click('link "R-8"'), turned=True)  # another page is on the screen
    assert not program.gate.leaving(click('button "Hủy"'))


def test_programs_that_ask_for_the_reason_afterwards():
    program = Program(place="afterwards")
    program.step(PRESS, REJECT)
    with pytest.raises(ValueError, match="without it"):
        program.step(CONFIRM, REJECT)
    program.step(TYPE, REJECT)
    program.step(CONFIRM, REJECT)
    assert program.saved == ["OVER_LIMIT"]


def test_a_form_that_seems_empty_holds_a_step_up_only_twice():
    program = Program()
    for _ in range(2):
        with pytest.raises(ValueError, match="Enter the code first"):
            program.step(PRESS, REJECT)
    program.step(PRESS, REJECT)  # what the screen was said to show may be wrong. The page that asks is still checked
    with pytest.raises(ValueError, match="without it"):
        program.step(CONFIRM, REJECT)


def test_text_without_effect_does_not_count_as_entered():
    program = Program()
    program.gate.carried(TYPE, unseen=True)
    assert program.gate.entered == ""
    program.gate.carried(TYPE)
    assert program.gate.entered == "OVER_LIMIT"
    program.step(PRESS, REJECT)
    assert program.asked == ["pressed"]  # no question about the form is needed


def test_approvals_and_refusals_without_codes_are_not_asked_about_a_reason():
    for outcome in ("approve", "reject"):
        program = Program()
        program.step(click(f'button "{outcome}"'), {**REJECT, "outcome": outcome, "code": ""})
        assert "about" not in " ".join(program.asked)


def test_the_same_decision_is_checked_against_the_rules_once():
    program, asked = Program(), []
    async def judge(question):
        asked.append(question)
        return {"follows": "yes", "clause": CLAUSE, "reason": "r"}
    program.judge = judge
    program.step(TYPE, REJECT)
    program.step(click('field "Note"'))  # the screen moves on
    program.step(TYPE, REJECT)
    program.step(PRESS, REJECT)
    assert len(asked) == 1
    program.gate.keep("rules.pdf", "Clause 9. Requests of partners are never rejected.")
    program.step(click('field "Note"'))
    program.step(TYPE, REJECT)
    assert len(asked) == 2  # other rules, another check


def test_a_screen_that_takes_no_text_is_not_typed_on_forever(tmp_path):
    env, gui = Desk(tmp_path), gui_scope(LOCAL)
    def screen(*actions):
        return asyncio.run(screen_action(call("screen", note="n", actions=list(actions)), env, gui, time.monotonic() + 25, execute))[0]
    def show(colour):
        for name in ("typed", "shot"):
            Image.new("RGB", (1280, 800), colour).save(tmp_path / f"{name}.png")
    show("white")
    place, text = {"do": "click", "x": 700, "y": 500}, {"do": "type", "text": "OVER_LIMIT"}
    assert "changed nothing" in screen(place, text) and "changed nothing" in screen(place, text)
    before = len(env.log)
    for _ in range(3):
        with pytest.raises(ValueError, match="only shows a value. Leave this page"):
            screen(place, text)
    assert len(env.log) == before
    show("gray")
    screen(place)
    assert gui.turned and "changed nothing" in screen(place, text)  # another page, so it is tried again
