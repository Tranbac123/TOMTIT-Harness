"""The gate before a decision on a screen. Synthetic rules, two of them opposite, and scripted answers of the check."""

import asyncio
import json
import time

import pytest
from test_gui import LOCAL, Desk, call
from test_progress import play

from tomtit.decisions import CHECKED, DOCUMENT, TRIES, Decisions, committing, deciding, gaps, reason_code, stated_codes
from tomtit.gui import gui_scope, leaves, screen_action
from tomtit.tools import execute

HEAD_ONLY = "Clause 2: Requests above 900 are rejected with OVER_LIMIT.\nClause 3: The head of the department has to sign. If the signature is missing: NO_SIGNATURE."
WITH_STAMP = "Clause 3: The head of the department has to sign and the stamp has to be there. If one is missing: NO_SIGNATURE."
SIGNED = "head of the department signed, no stamp, no signature of the director, amount 700"
REJECT = {"record": "R-7", "outcome": "reject NO_SIGNATURE", "rule": "Clause 3 asks for signature and stamp", "observed": SIGNED}
TYPE = [{"do": "type", "target": "field Reason", "text": "NO_SIGNATURE"}]
PRESS = [{"do": "click", "target": 'button "Reject"'}]
SIGN = "The head of the department has to sign"


def gate(rules=HEAD_ONLY, **more):
    found = Decisions(task="Decide the requests of Sales. Check amount, stamp and signature.", **more)
    if rules:
        found.keep("rules.pdf", rules)
    return found


def says(follows, clause="", look=""):
    seen = []
    async def judge(question):
        seen.append(question)
        return {"follows": follows, "clause": clause, "reason": "because", "look": look}
    judge.seen = seen
    return judge


def allow(found, actions, decision=None, judge=None):
    return asyncio.run(found.allow(actions, decision, judge))


def test_only_steps_that_change_a_record_need_a_decision():
    for target in ('button "Reject"', 'nút "Không duyệt"', "nút Xác nhận", "button Save", "option OVER_LIMIT in the list",
                   'nút "Trình duyệt"'):
        assert deciding({"do": "click", "target": target}), target
    for target in ("row R-7 OVER_LIMIT", 'link "R-7"', 'nút "Quay lại"', 'button "2" for page 2', "tab Phiếu chi · Duyệt phiếu chi",
                   "nút back của trình duyệt", 'liên kết "Quay lại danh sách" hoặc nút quay lại trình duyệt'):
        assert not deciding({"do": "click", "target": target}), target
    assert deciding({"do": "type", "text": " OVER_LIMIT "}) and not deciding({"do": "type", "text": "Reason: OVER_LIMIT, see note"})
    assert not deciding({"do": "scroll", "amount": 3})


@pytest.mark.parametrize("target", [
    "nút back ở trình duyệt", "nút back của trình duyệt", "nút quay lại ở góc trên bên trái của trình duyệt", "nút mũi tên trái của trình duyệt",
    "nút tải lại trên thanh công cụ trình duyệt", "nút đóng tab trong trình duyệt", "browser back button", 'button "Back" of the browser',
    'button "back" ở góc trên bên trái', 'nút "Quay lại danh sách duyệt"', "nút quay lại danh sách phiếu duyệt", 'button "Back to approvals"',
    'nút "← Quay lại", không phải nút Duyệt', 'button "Next" below the list of rejected requests', 'button "Close"', 'nút "Trang 2"'])
def test_navigation_is_no_decision(target):
    for do in ("click", "double_click"):
        assert not deciding({"do": do, "target": target}) and not committing({"do": do, "target": target})


@pytest.mark.parametrize("target", [
    'nút "Duyệt" trong trình duyệt', "nút Trình duyệt", 'nút "Trình duyệt" của phiếu', "nút Duyệt ở cuối trang của trình duyệt",
    'nút "Gửi trình duyệt"', 'button "Reject" next to the button "Back"', 'nút "Duyệt" cạnh nút "Quay lại"', "button Approve below the browser bar",
    'nút "Xác nhận" cạnh "Quay lại"', "nút Từ chối, không phải nút quay lại", 'button "OK" to reject the request', "nút Xóa phiếu"])
def test_a_business_button_is_a_decision_wherever_it_stands(target):
    assert deciding({"do": "click", "target": target}) and committing({"do": "click", "target": target})


def test_a_remembered_rule_is_replaced_by_the_written_one():
    """As recorded: the head had signed, the rule asked for nothing else, and the request was to be rejected for the stamp."""
    found, judge = gate(), says("no", "The head of the department has to sign.")
    with pytest.raises(ValueError, match="Nothing was done.*They say: \"The head of the department has to sign"):
        allow(found, TYPE, REJECT, judge)
    question = judge.seen[0]
    assert HEAD_ONLY in question and SIGNED in question and "Check amount, stamp" not in question  # rules only, not the task's words
    assert found.current is None and not found.log
    # The same facts under the opposite rule are a fair rejection. Nothing in the code knows which rule holds.
    other = gate(WITH_STAMP)
    allow(other, TYPE, REJECT, says("yes", "the stamp has to be there"))
    assert other.log[0]["verdict"] == "supported" and other.log[0]["sources"] == ["rules.pdf"]


@pytest.mark.parametrize("follows", ["yes", "no"])
def test_a_check_that_quotes_no_rule_supports_nothing(follows):
    found = gate()
    for clause in ("Requests need three signatures.", ""):
        with pytest.raises(ValueError, match="found no clause of the rules"):
            allow(found, TYPE, {**REJECT, "observed": SIGNED + clause}, says(follows, clause))
    assert not found.log and not found.current and "r 7" in found.undecided


def test_an_invented_code_is_stopped_without_asking():
    found, judge = gate(), says("yes")
    invented = {**REJECT, "outcome": "reject NO_STAMP"}
    for _ in range(6):  # never carried out, however often it is tried
        with pytest.raises(ValueError, match="NO_STAMP stands in no rule read so far.*The rules name NO_SIGNATURE, OVER_LIMIT"):
            allow(found, [{"do": "type", "text": "NO_STAMP"}], invented, judge)
    assert not judge.seen and not found.log and not found.current
    with pytest.raises(ValueError, match="Open the rule document"):
        allow(Decisions(task="Decide."), TYPE, REJECT)


@pytest.mark.parametrize("code", ["M03", "VL", "R-17", "4.2.1", "E/12", "TU CHOI 01", "x7", "QH", "LIMIT_OVER", "05", "Trễ hạn"])
def test_a_code_of_any_form_has_to_stand_in_the_rules_as_a_whole(code):
    step = [{"do": "type", "target": 'field "Mã lý do"', "text": code}]
    stated = {**REJECT, "outcome": "reject", "code": code}
    known = gate(f"Clause 5: The amount is above the limit: reject with code {code}.")
    allow(known, step, stated, says("yes", "The amount is above the limit"))
    assert known.current["code"] == code
    for rules in (HEAD_ONLY, f"Clause 5: reject with code {code}9.", f"Clause 5: reject with code Z{code}.", f"Clause 5: reject with code {code}-A."):
        for decision in (stated, None):
            other = gate(rules)
            for _ in range(4):
                with pytest.raises(ValueError, match="stands in no rule read so far"):
                    allow(other, step, decision, says("yes"))


def test_where_a_reason_code_is_given():
    typed = lambda text, target="": reason_code({"do": "type", "text": text, **({"target": target} if target else {})})
    assert typed("VL", 'field "Reason"') == "VL" and typed("late twice", 'field "Reason"') == ""  # free words are no code
    assert typed("OVER_LIMIT") == "OVER_LIMIT" and typed("SP_001", 'field "Item"') == typed("OVER_LIMIT", "search box") == ""
    chosen = lambda target: reason_code({"do": "click", "target": target})
    assert chosen('option "M03" in the reason dropdown') == "M03" and chosen("mã THIEU_BILL trong dropdown") == "THIEU_BILL"
    assert chosen('option OVER_LIMIT in the dropdown "Reason"') == "OVER_LIMIT"
    assert not any(map(chosen, ('dropdown "Reason code"', "dropdown Mã lý do THIEU_BILL", "ô chọn mã lý do hiện THIEU_BILL", 'option "Approved" in the status filter', "row R-7 OVER_LIMIT", 'button "Reject"')))


@pytest.mark.parametrize("code", ["VL", "M03", "R-17", "QH.2"])
def test_a_made_up_code_is_seen_wherever_it_is_given(code):
    clause = "Requests above 900 are rejected with OVER_LIMIT"
    for typed, more in (([], {"outcome": f"reject - {code}"}), ([], {"outcome": f"Từ chối ({code})"}), ([], {"outcome": "reject", "code": code}),
                        ([{"do": "type", "text": code}], {"outcome": "reject"}), ([{"do": "type", "target": "field below", "text": code}], {"outcome": "reject"})):
        found = gate()
        if typed:
            allow(found, typed)
        for _ in range(4):
            with pytest.raises(ValueError, match="stands in no rule read so far"):
                allow(found, PRESS, {**REJECT, "rule": clause, "observed": "amount 950", **more}, says("yes", clause))
        assert not found.log


def test_words_of_an_outcome_that_are_no_codes():
    found = gate()
    for outcome in ("reject R-7", "REJECT", "TỪ CHỐI", "reject, 1.250.000 above the limit", "Không duyệt phiếu"):
        assert not stated_codes({"record": "R-7", "outcome": outcome}), outcome
    assert stated_codes({"record": "R-7", "outcome": "approve, checked by QA"}) == set()  # only a refusal carries a reason


def test_the_form_of_the_result_is_no_source_of_codes():
    task = 'Decide R-7. Give the code of the policy.\n```json\n{"rejected": {"R-....": "REASON_CODE"}}\n```\nLate requests: LATE_1.'
    found = Decisions(task=task)
    assert found.unknown({"REASON_CODE"}) == ["REASON_CODE"] and not found.unknown({"LATE_1"})
    assert found.unknown({"over_limit"}) == ["over_limit"]


def test_a_number_is_no_code_because_it_stands_somewhere():
    found = gate("Clause 3: Requests above 900 are rejected. Reason code 7: above the limit.\n12 - no stamp")
    assert found.unknown({"3", "900", "7", "12"}) == ["3", "900"]


def test_a_code_typed_after_the_decision_is_checked_as_well():
    found = gate()
    allow(found, PRESS, {**REJECT, "outcome": "reject"}, says("yes", "The head of the department has to sign"))
    with pytest.raises(ValueError, match="VL stands in no rule"):
        allow(found, [{"do": "type", "target": "field Reason code", "text": "VL"}])


def test_step_and_decision_have_to_agree():
    found = gate()
    with pytest.raises(ValueError, match="names OVER_LIMIT, the step uses NO_SIGNATURE"):
        allow(found, TYPE, {**REJECT, "outcome": "reject OVER_LIMIT"})
    for bad in ("text", {"record": "R-7"}, {**REJECT, "observed": " "}):
        with pytest.raises(ValueError, match="needs record, outcome, rule and observed"):
            allow(found, TYPE, bad)
    allow(found, TYPE, json.dumps({**REJECT}), says("yes", SIGN))  # some models send objects as text


def test_one_check_covers_the_pages_of_one_decision():
    found, judge = gate(), says("yes", SIGN)
    allow(found, TYPE, REJECT, judge)
    allow(found, PRESS, None, judge)  # the button, then the page that asks again
    allow(found, [{"do": "scroll", "amount": 2}], None, judge)
    allow(found, [{"do": "click", "target": 'button "Confirm"'}], REJECT, judge)
    assert len(judge.seen) == 1 and len(found.log) == 1
    with pytest.raises(ValueError, match="the step uses OVER_LIMIT"):
        allow(found, [{"do": "type", "text": "OVER_LIMIT"}], None, judge)
    allow(found, [{"do": "click", "target": 'link "R-8"'}], None, judge)
    with pytest.raises(ValueError, match="Give decision with it"):
        allow(found, PRESS, None, judge)
    allow(found, PRESS, {**REJECT, "record": "R-8"}, judge)
    assert len(judge.seen) == 2


@pytest.mark.parametrize("answer", [says("unclear", look="the signature"), says("no", SIGN), says("yes"), None])
def test_a_refused_decision_never_passes_by_repetition(answer):
    found, texts = gate(), []
    for n in range(12):
        # The same words again, then always another account of the facts.
        for decision in (REJECT, {**REJECT, "observed": f"{SIGNED}, look {n}"}):
            with pytest.raises(ValueError, match="Nothing was done") as error:
                allow(found, TYPE, decision, answer)
            texts.append(str(error.value))
    assert not found.log and not found.current and found.undecided["r 7"]["tries"] == 24
    assert "stays undecided" not in texts[1] and all("R-7 stays undecided" in t for t in texts[2:])
    assert answer is None or len(answer.seen) <= TRIES  # the check itself is not repeated without end


def test_new_evidence_settles_an_open_fact():
    found = gate()
    with pytest.raises(ValueError, match="One fact is open: the signature.*zoom in"):
        allow(found, TYPE, REJECT, says("unclear", look="the signature"))
    allow(found, TYPE, {**REJECT, "observed": "zoomed in: the line for the head of the department is empty"}, says("yes", SIGN))
    assert found.log[0]["verdict"] == "supported" and not found.undecided


def test_without_a_check_nothing_is_decided():
    async def silent(question):
        return None
    judge = says("yes", SIGN)
    for found, asked, why in ((gate(checks=CHECKED), judge, "checked several times"), (gate(), silent, "gave no answer"), (gate(), None, "No time")):
        with pytest.raises(ValueError, match=why):
            allow(found, TYPE, REJECT, asked)
        assert not found.log and found.undecided
    assert not judge.seen
    found = gate()
    with pytest.raises(ValueError, match="once more"):
        allow(found, TYPE, REJECT, silent)
    allow(found, TYPE, REJECT, judge)  # an answer that failed is no refusal by the rules
    assert not found.undecided


# Policies of different makers. Each: rules, a right decision with the clause that carries it, and codes that are wrong for it.
POLICIES = {
    "limit": ("Article 2. Payments above 5,000 are refused with code LIM.\nArticle 3. Payments without an invoice are refused with code INV-2.",
              ("reject", "LIM", "Payments above 5,000 are refused with code LIM", "amount 6,200, invoice attached"), ("INV-2", "LIMIT", "lim", "L1")),
    "table": ("Reasons:\n12 - badge expired\n14 - no escort\nA visitor whose badge is expired is turned away.",
              ("deny", "12", "A visitor whose badge is expired is turned away", "badge expired on 3 May"), ("14", "2", "1", "120")),
    "viet": ("Điều 4. Đơn nghỉ nộp sau ngày nghỉ thì không duyệt, mã N.TRE. Đơn thiếu giấy của bác sĩ: mã N.GIAY.",
             ("Không duyệt", "N.TRE", "Đơn nghỉ nộp sau ngày nghỉ thì không duyệt", "nghỉ ngày 3/5, nộp ngày 6/5"), ("N.GIAY", "N", "TRE", "NOP_TRE")),
    "words": ("Returns after 30 days are declined with the reason code TOO LATE. Opened goods are declined with OPENED.",
              ("decline", "TOO LATE", "Returns after 30 days are declined", "bought 45 days ago, sealed"), ("OPENED", "LATE", "TOO", "TOO  LATE 2")),
}


@pytest.mark.parametrize("name", POLICIES)
def test_decisions_under_different_policies(name):
    rules, (outcome, code, clause, facts), wrong = POLICIES[name]
    task = "Decide the open cases as the policy says and give the reason code."
    stated = {"record": "C-5", "outcome": outcome, "code": code, "rule": clause, "observed": facts}
    step = lambda c: [{"do": "type", "target": "field Reason code", "text": c}]
    async def judge(question):  # knows which code belongs to the clause, as the rules say
        fits = f"- reason code: {code}\n" in question
        return {"follows": "yes" if fits else "no", "clause": clause, "reason": "that code is for another case"}
    found = Decisions(task=task)
    with pytest.raises(ValueError, match="have not been read|stands in no rule"):  # not before the policy was read
        allow(found, step(code), stated, judge)
    found.keep("policy", rules)
    allow(found, step(code), stated, judge)
    assert found.log[-1]["verdict"] == "supported" and found.current["code"] == code and not found.undecided
    for other in wrong:
        found = Decisions(task=task)
        found.keep("policy", rules)
        for _ in range(5):
            with pytest.raises(ValueError, match="stands in no rule|do not support this"):  # made up, or real but for another case
                allow(found, step(other), {**stated, "code": other}, judge)
        assert not found.log and found.undecided["c 5"]["record"] == "C-5"


def test_a_rule_nobody_read_carries_no_decision():
    """As recorded: the policy was never readable, and the model made up a rule and a code."""
    found, judge = Decisions(task="Decide the requests as the policy says."), says("yes", "Requests above 100 need a stamp")
    made_up = {"record": "R-7", "outcome": "reject M03", "rule": "Requests above 100 need a stamp", "observed": "no stamp"}
    for step, decision in ((PRESS, made_up), (PRESS, {**made_up, "outcome": "reject"}), ([{"do": "click", "target": 'button "Approve"'}],
                                                                                      {**made_up, "outcome": "approve"})):
        for _ in range(5):
            with pytest.raises(ValueError, match="M03 stands in no rule|have not been read. Open their document"):
                allow(found, step, decision, judge)
    assert not judge.seen and not found.log
    found.keep("policy", HEAD_ONLY)
    allow(found, PRESS, REJECT, says("yes", SIGN))  # once read, it counts, and the record is no longer open
    assert not found.undecided


def test_rules_that_break_off_carry_no_decision():
    """As recorded: the copy ended before the code, and a code was made up."""
    start = "Clause 1. Only requests of your department.\nClause 2. Requests up to 900 are within the limit. Requests above 900 are rejected with the code"
    approve = {"record": "R-8", "outcome": "approve", "rule": "Requests up to 900 are within the limit", "observed": "amount 700"}
    button = [{"do": "click", "target": 'button "Approve"'}]
    found, judge = Decisions(task="Decide as the policy says."), says("yes", "Requests up to 900 are within the limit")
    found.keep("policy", start + "\n\n[?]")
    for _ in range(5):
        with pytest.raises(ValueError, match='break off after "rejected with the code"'):
            allow(found, button, approve, judge)
    found.keep("tab policy", "Requests above 900 are rejected with the code OVER. Clause 3. The head has to sign.")
    allow(found, button, {**approve, "observed": "amount 700, signed"}, judge)  # another view of the page holds the rest
    assert len(judge.seen) == 1 and not found.undecided


def test_which_gaps_matter():
    whole = "Clause 1. Requests above 900 need a second signature of the board."
    assert not gaps([whole]) and not gaps([whole + "\n\nThe director\n[?]"]) and not gaps([whole + " [?]"])  # a stamp, not a rule
    assert gaps([whole + " Requests below 100 are paid by the [?] of the house without any further question or delay."]) == [
        ("are paid by the", False)]
    assert gaps(["Clause 1. The first part\n[More text at offset=6000]"]) and not gaps(["Clause 1. The first part\n[More text at offset=6000]", "The end."])
    # A word that cannot be read in one clause does not stop a decision by another one.
    found = Decisions(task="Decide as the policy says.")
    found.keep("policy", "Late requests are paid by the [?] of the house after a delay of thirty days at most. " + HEAD_ONLY)
    allow(found, TYPE, REJECT, says("yes", SIGN))
    with pytest.raises(ValueError, match="break off after"):
        allow(found, [{"do": "click", "target": 'button "Reject"'}], {**REJECT, "record": "R-9", "rule": "Late requests are paid by the house"}, says("yes", SIGN))


def test_rules_in_the_task_itself_are_enough():
    task = "Reject every request above 900 with the code TOP, approve the others."
    found = Decisions(task=task)
    stated = {"record": "R-7", "outcome": "reject", "code": "TOP", "rule": "Reject every request above 900", "observed": "amount 950"}
    allow(found, PRESS, stated, says("yes", "Reject every request above 900 with the code TOP"))
    assert found.log[0]["verdict"] == "supported"
    # A task that points to rules elsewhere is no rule itself.
    found = Decisions(task=task + " Details are in the policy of the application.")
    with pytest.raises(ValueError, match="have not been read"):
        allow(found, PRESS, stated, says("yes", "Reject every request above 900"))


def test_no_way_around_an_open_decision():
    found = Decisions(task="Decide as the policy says.")
    with pytest.raises(ValueError):
        allow(found, PRESS, {**REJECT, "outcome": "reject"})
    for way in ({"do": "key", "key": "Return"}, {"do": "key", "key": "ctrl+Return"}, {"do": "key", "key": "space"}, {"do": "click", "x": 5, "y": 5}):
        with pytest.raises(ValueError, match="still open, R-7"):
            allow(found, [way])
    for target in ('button "Reject"', 'button "Save"', "nút Xác nhận"):  # without a decision, however often
        for _ in range(4):
            with pytest.raises(ValueError, match="Give decision with it"):
                allow(found, [{"do": "click", "target": target}])
    allow(found, [{"do": "key", "key": "Next"}, {"do": "scroll", "amount": 3}])
    allow(found, [{"do": "click", "target": 'link "Policy (PDF)"'}])


def test_a_button_has_to_do_what_was_decided():
    clause, approve = "Requests above 900 are rejected with OVER_LIMIT", [{"do": "click", "target": 'button "Approve"'}]
    for decision, step in (({**REJECT, "outcome": "reject NO_SIGNATURE"}, approve), ({**REJECT, "outcome": "Không duyệt"}, [{"do": "click", "target": "nút Duyệt"}]),
                           ({**REJECT, "outcome": "approve"}, PRESS), ({**REJECT, "outcome": "reject"}, [{"do": "drag", "target": "card R-7", "to_target": "column Approved"}])):
        for _ in range(3):
            with pytest.raises(ValueError, match="does the opposite"):
                allow(gate(), step, decision, says("yes", clause))
    found = gate()
    allow(found, PRESS, REJECT, says("yes", SIGN))
    with pytest.raises(ValueError, match="does the opposite"):
        allow(found, approve)  # an accepted decision does not cover the other button


def test_verdicts_without_the_word_button():
    for target in ("Không duyệt", '"Approve" below the picture', "'Từ chối' màu đỏ", '"Reject request"'):
        assert deciding({"do": "click", "target": target}), target
    for target in ('row "Approved"', 'status "Từ chối" of R-7', 'mục "Duyệt phiếu chi"', 'tab "Approve"', "Đã duyệt", "the approval policy", '"Requests"'):
        assert not deciding({"do": "click", "target": target}), target
    assert deciding({"do": "drag", "target": "card R-7", "to_target": 'column "Đã duyệt"'})
    assert not deciding({"do": "drag", "target": "card R-7", "to_target": 'column "In work"'})


def test_forms_without_rules_are_not_held_up():
    """Items and places look like codes as well. Without a verdict nothing here depends on rules."""
    found = Decisions(task="Enter 12 pieces of the item from the note for the warehouse in the app and save the form.")
    allow(found, [{"do": "type", "text": "SP_001"}])
    allow(found, [{"do": "type", "target": 'field "Item"', "text": "SP_001"}])
    allow(found, [{"do": "key", "key": "Return"}])
    save = {"record": "form", "outcome": "save SP_001, 12 pieces", "rule": "Enter 12 pieces", "observed": "all fields filled"}
    for button in ('button "Save"', 'button "Submit"'):
        for _ in range(3):
            try:
                allow(found, [{"do": "click", "target": button}], save)
                break
            except ValueError as error:
                assert "stands in no rule" in str(error)
        assert found.current
        found.current = None
    # With rules at hand only their words stop such a step.
    found.keep("rules", "Forms may be saved by the storekeeper only.")
    allow(found, [{"do": "click", "target": 'button "Save"'}], {**save, "outcome": "save"}, says("unclear"))
    assert found.log[-1]["verdict"] == "no objection in the rules"
    with pytest.raises(ValueError, match="speak against this"):
        allow(found, [{"do": "click", "target": 'button "Submit"'}], {**save, "outcome": "submit"}, says("no", "Forms may be saved by the storekeeper only"))


def test_a_code_typed_without_naming_the_field_is_checked_with_the_refusal():
    found = gate()
    allow(found, [{"do": "type", "text": "NO_STAMP"}])
    with pytest.raises(ValueError, match="still open"):
        allow(found, [{"do": "key", "key": "Return"}])
    with pytest.raises(ValueError, match="NO_STAMP stands in no rule"):
        allow(found, PRESS, {**REJECT, "outcome": "reject"}, says("yes", SIGN))
    with pytest.raises(ValueError, match="names NO_SIGNATURE, the step uses NO_STAMP"):
        allow(found, PRESS, REJECT, says("yes", SIGN))
    allow(found, [{"do": "type", "text": "NO_SIGNATURE"}])
    allow(found, PRESS, REJECT, says("yes", SIGN))
    assert found.log[0]["verdict"] == "supported"


def test_nothing_happens_on_the_screen_when_a_decision_is_refused(tmp_path):
    env, gui, found = Desk(tmp_path), gui_scope(LOCAL), gate()
    step = call("screen", note="n", actions=[{"do": "click", "x": 5, "y": 5}, {"do": "type", "text": "NO_SIGNATURE"}], decision=REJECT)
    with pytest.raises(ValueError, match="do not support this"):
        asyncio.run(screen_action(step, env, gui, time.monotonic() + 25, execute, allow=lambda a, d: found.allow(
            a, d, says("no", "The head of the department has to sign"))))
    assert not env.log and not gui.actions


def test_which_pages_are_documents():
    for text in ('link "Approval policy (PDF)"', "liên kết Quy chế duyệt phiếu", "House rules", "tab quy_che.pdf"):
        assert DOCUMENT.search(text), text
    for text in ("tab Requests", 'button "Reject"', "Phiếu chi · Duyệt phiếu chi"):
        assert not DOCUMENT.search(text), text
    assert leaves('{"actions": [{"do": "click"}]}') and not leaves('{"actions": [{"do": "wait", "seconds": 2}]}') and not leaves("{")


def test_rules_on_the_screen_are_copied_before_the_page_is_left(tmp_path, monkeypatch):
    from openai.types.chat import ChatCompletion
    asked, step = [], iter([
        {"note": "look", "actions": []},
        {"note": "open", "actions": [{"do": "click", "target": 'link "Approval policy (PDF)"'}]},
        {"note": "load", "actions": [{"do": "wait", "seconds": 0.1}]},
        {"note": "The policy asks for a signature", "actions": [{"do": "click", "target": 'tab "Requests"'}]},
        {"note": "decide", "actions": [{"do": "click", "target": 'button "Reject"'}], "decision": REJECT}])
    def side(text):
        name = "point" if text.startswith("Find") else "judge" if "The decision:" in text else "report" if text.startswith("A button is about") else ""
        asked.append(name or "copy")
        reply = {"point": {"visible": True, "x": 5, "y": 5}, "judge": {"follows": "no", "clause": "The head of the department has to sign.",
                                                                     "reason": "The head signed."}, "report": {"done": "unclear", "shown": ""}}.get(name)
        return dict(role="assistant", content=None if name else HEAD_ONLY, **({"tool_calls": [
            {"id": f"s{len(asked)}", "type": "function", "function": {"name": name, "arguments": json.dumps(reply)}}]} if name else {}))
    def wrap(script):
        async def complete(self, messages, tools, required, deadline):
            content = messages[0]["content"]
            if messages[0]["role"] == "user":
                message = side(content if isinstance(content, str) else content[0]["text"])
                return ChatCompletion.model_validate(dict(id=f"q{len(asked)}", model="m", object="chat.completion", created=1,
                    choices=[dict(index=0, finish_reason="tool_calls" if message.get("tool_calls") else "stop", message=message)]))
            return await script(self, messages, tools, required, deadline)
        return complete
    def replies(n, messages, tools):
        args = next(step, None)
        return ("screen", args if args else {"note": "look", "actions": []}) if n < 7 else ("finish", {"evidence": "e", "unresolved": []})
    env = Desk(tmp_path)
    script, trace = play(tmp_path, monkeypatch, LOCAL + "Decide the requests in the app.", replies, env, wrap)
    after = [str(m[-1]["content"]) for _, m in script.seen]
    assert asked == ["point", "copy", "point", "report", "judge"]  # the questions come before the button is searched
    assert "copied word for word" in after[4] and HEAD_ONLY.splitlines()[1] in after[4]
    assert "The rules do not support this" in after[5]
    assert sum("click 1" in line for line in env.log) == 2  # the link and the tab, never the button


def test_an_unreadable_policy_leaves_the_record_undecided(tmp_path, monkeypatch):
    """Through the whole loop: a way to the rules is shown, the button is never pressed, and the result says what stayed open."""
    from openai.types.chat import ChatCompletion
    stated = {**REJECT, "outcome": "reject M03", "rule": "Requests above 100 need a stamp"}
    steps = [{"note": "look", "actions": []}, {"note": "open", "actions": [{"do": "click", "target": 'link "Approval policy (PDF)"'}]},
             {"note": "nothing to read", "actions": [{"do": "click", "target": 'tab "Requests"'}]}] + [
             {"note": "reject", "actions": PRESS, "decision": {**stated, "observed": f"no stamp {n}"}} for n in range(4)]
    asked = []
    def wrap(script):
        async def complete(self, messages, tools, required, deadline):
            if messages[0]["role"] == "system":
                return await script(self, messages, tools, required, deadline)
            content = messages[0]["content"]
            text = content if isinstance(content, str) else content[0]["text"]
            point = text.startswith("Find")
            asked.append("point" if point else "copy" if text.startswith("Copy the text") else "other")
            message = {"role": "assistant", "content": None if point else "NONE"}
            if point:
                message["tool_calls"] = [{"id": f"s{len(asked)}", "type": "function", "function": {
                    "name": "point", "arguments": '{"visible": true, "x": 5, "y": 5}'}}]
            return ChatCompletion.model_validate(dict(id=f"q{len(asked)}", model="m", object="chat.completion", created=1,
                choices=[dict(index=0, finish_reason="tool_calls" if point else "stop", message=message)]))
        return complete
    def replies(n, messages, tools):
        return ("screen", steps[n - 1]) if n <= len(steps) else ("finish", {"evidence": "e", "unresolved": []})
    env = Desk(tmp_path)
    script, trace = play(tmp_path, monkeypatch, LOCAL + "Decide the requests in the app as the policy says.", replies, env, wrap)
    after = [str(m[-1]["content"]) for _, m in script.seen]
    assert "showed no readable rules" in after[3] and "scroll up to the first line" in after[3]
    assert "M03 stands in no rule" in after[4] and "R-7 stays undecided" not in after[4]
    assert "R-7 stays undecided" in after[6] and "Undecided for lack of evidence" in after[6]
    assert asked == ["point", "copy", "point"] and sum("click 1" in line for line in env.log) == 2  # the link and the tab only
    assert trace["extra"]["status"] == "completed_with_unresolved" and "decisions" not in trace["extra"]
    assert [(u["record"], u["tries"]) for u in trace["extra"]["undecided"]] == [("R-7", 4)]
    assert trace["extra"]["completion"]["undecided"] == ["R-7"]
