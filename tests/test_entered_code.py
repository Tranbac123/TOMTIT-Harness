"""A refusal is checked with the code that was really entered for its record, whether or not the decision names it. Synthetic programs."""

import asyncio

import pytest
from test_form_recovery import CLAUSE, CONFIRM, PRESS, REJECT, TYPE, Program, click

BARE = {k: v for k, v in REJECT.items() if k != "code"}  # as recorded: the right rule and facts, and no code
OTHER = {**BARE, "record": "R-8", "observed": "amount 990"}
FIELD = click('field "Reason code"')


def strict(program):
    """A check that supports a refusal only with the code of the rules, as the real one did."""
    seen = []
    async def judge(question):
        code = next(line for line in question.splitlines() if line.startswith("- reason code:")).split(": ")[1]
        seen.append(code)
        return {"follows": "yes" if code == "OVER_LIMIT" else "no", "clause": CLAUSE, "reason": f"the code is {code}"}
    program.judge = judge
    return seen


def test_a_code_the_decision_does_not_name_is_taken_from_the_screen_step():
    """As recorded: the code was typed, the decision left its field empty, and the check refused "no code" six times."""
    program = Program()
    seen = strict(program)
    program.step(TYPE, BARE)
    program.step(PRESS, BARE)
    assert "R-7 Rejected" in program.step(CONFIRM, BARE)
    assert set(seen) == {"OVER_LIMIT"} and program.saved == ["OVER_LIMIT"] and not program.gate.undecided
    assert program.gate.results["r 7"]["code"] == "OVER_LIMIT"  # the report is compared with it


def test_a_code_typed_into_a_selected_field_counts_as_well():
    program = Program()
    seen = strict(program)
    program.step(FIELD)
    program.step([{"do": "type", "text": "OVER_LIMIT"}], BARE)
    program.step(PRESS, BARE)
    assert set(seen) == {"OVER_LIMIT"} and program.page == "confirm"


def test_text_that_never_showed_is_no_code():
    program = Program()
    seen = strict(program)
    program.gate.carried(TYPE, unseen=True)
    with pytest.raises(ValueError, match="The check knew of no reason code"):
        program.step(PRESS, BARE)
    assert seen == ["none"] and program.page == "form"


def test_a_code_of_another_record_is_not_taken():
    program = Program()
    seen = strict(program)
    program.step(TYPE, BARE)
    assert program.gate.held(BARE) == "OVER_LIMIT" and program.gate.held(OTHER) == ""
    with pytest.raises(ValueError, match="do not support this"):
        program.step(PRESS, OTHER)
    assert seen == ["OVER_LIMIT", "none"]


@pytest.mark.parametrize("step, turned, stays", [
    (click('link "R-8"'), True, False), (click('link "Requests"'), True, False), ([{"do": "key", "key": "alt+Left"}], True, False),
    ([{"do": "key", "key": "BackSpace"}], False, False), ([{"do": "key", "key": "ctrl+Delete"}], False, False),
    ([{"do": "scroll", "x": 5, "y": 5, "amount": 5}], True, True), (click('field "Note"'), False, True), (PRESS, True, True)])
def test_when_an_entered_code_is_forgotten(step, turned, stays):
    program = Program()
    program.gate.carried(TYPE)
    program.gate.carried(step, turned=turned)
    assert (program.gate.entered == "OVER_LIMIT") == stays


def test_a_confirmed_or_left_decision_leaves_no_code_behind():
    program = Program()
    program.step(TYPE, BARE)
    program.step(PRESS, BARE)
    program.step(click('button "Hủy"'))
    assert program.gate.entered == ""
    program.step(TYPE, BARE)
    program.step(PRESS, BARE)
    program.step(CONFIRM, BARE)
    assert (program.gate.entered, program.gate.entered_for, program.gate.entered_as) == ("", "", False)


def test_codes_that_contradict_each_other_stop_the_step():
    program = Program()
    program.gate.keep("rules.pdf", "Clause 8. Requests without a date are rejected with NO_DATE.")
    program.step(TYPE, REJECT)
    with pytest.raises(ValueError, match="names NO_DATE, but OVER_LIMIT was entered for this record"):
        program.step(PRESS, {**REJECT, "code": "NO_DATE"})
    both = [*TYPE, {"do": "type", "target": 'field "Reason code"', "text": "NO_DATE"}]
    with pytest.raises(ValueError, match="several reason codes: NO_DATE, OVER_LIMIT"):
        program.step(both, BARE)
    with pytest.raises(ValueError, match="names NO_DATE, the step uses OVER_LIMIT"):
        program.step(TYPE, {**REJECT, "code": "NO_DATE"})
    assert program.page == "form" and program.saved == []


def test_a_corrected_code_replaces_the_one_before():
    program = Program()
    program.gate.keep("rules.pdf", "Clause 8. Requests without a date are rejected with NO_DATE.")
    seen = strict(program)
    program.gate.carried([{**TYPE[0], "text": "NO_DATE"}])
    program.step(TYPE, BARE)
    program.step(PRESS, BARE)
    assert program.gate.entered == "OVER_LIMIT" and set(seen) == {"OVER_LIMIT"}


def test_an_entered_code_is_still_checked():
    """What stands in a field is no proof that it is right: it has to be in the rules, and the rules have to give it for this case."""
    program = Program()
    for text in ("MADE_UP", "Q17"):
        with pytest.raises(ValueError, match=f"{text} stands in no rule"):
            program.step([{**TYPE[0], "text": text}], BARE)
    async def judge(question):
        return {"follows": "no", "clause": CLAUSE, "reason": "the amount is below the limit"}
    program.judge = judge
    for _ in range(4):
        with pytest.raises(ValueError, match="Nothing was done"):
            program.step(TYPE, BARE)
    assert program.reason == "" and "r 7" in program.gate.undecided


def test_an_approval_takes_no_code_along():
    program = Program()
    program.gate.carried(TYPE)
    program.gate.keep("rules.pdf", "Clause 1. Requests up to 900 are approved.")
    asyncio.run(program.gate.allow(click('button "Approve"'), {**BARE, "outcome": "approve"}, program.judge, program.look))
    assert "code" not in program.gate.current
