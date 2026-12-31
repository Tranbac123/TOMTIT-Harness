"""A saved result reports only what the screen confirmed. Synthetic records, results in the forms tasks ask for."""

import json
import time

import pytest
from test_decisions import HEAD_ONLY
from test_gui import LOCAL, Desk
from test_progress import play

from tomtit.agent import AgentState
from tomtit.reports import Seen, claims, decides, family, revise, state
from tomtit.tools import Contract

YES = {"record": "R-2", "outcome": "approve", "state": "confirmed"}
NO = {"record": "request R-1", "outcome": "reject OVER_LIMIT", "code": "OVER_LIMIT", "state": "confirmed"}


def after(result, *results, **more):
    found = revise("a.json", json.dumps(result), Seen(list(results), **more))
    return (json.loads(found[0]), found[1]) if found else (result, {"false": []})  # nothing in it speaks of decisions


FORMS = {  # what is written, and what may stay if nothing was confirmed
    "lists and reasons": ({"da_duyet": ["R-2"], "tu_choi": {"R-1": "OVER_LIMIT"}, "tong_tien_duyet": 700}, {"da_duyet": [], "tu_choi": {}, "tong_tien_duyet": 0}),
    "rows": ([{"id": "R-1", "status": "rejected", "reason": "OVER_LIMIT"}, {"id": "R-2", "status": "Approved"}, {"id": "R-3", "status": "pending"}],
             [{"id": "R-3", "status": "pending"}]),
    "by record": ({"R-1": "Từ chối", "R-2": "đã duyệt", "R-3": "chờ duyệt"}, {"R-3": "chờ duyệt"}),
    "yes and no": ({"items": [{"number": "R-2", "approved": True}, {"number": "R-3", "approved": False}]}, {"items": [{"number": "R-3", "approved": False}]}),
    "nested": ({"summary": {"approved": {"count": 1, "ids": ["R-2"]}}}, {"summary": {"approved": {"count": 0, "ids": []}}}),
    "one text": ({"approvedIds": "R-2", "approved_by": "An"}, {"approvedIds": "", "approved_by": "An"}),
    "counts": ({"so_don_duyet": 1, "so_don_tu_choi": 1}, {"so_don_duyet": 0, "so_don_tu_choi": 0})}


@pytest.mark.parametrize("form", FORMS)
def test_what_nobody_saw_is_taken_out_and_what_was_seen_stays(form):
    """As recorded: the result said that a record was refused, although it had never been opened."""
    written, left = FORMS[form]
    kept, notes = after(written)
    assert kept == left and notes["false"] and not notes["stuck"]
    kept, notes = after(written, YES, NO)
    assert kept == written and not notes["false"] and not notes["absent"] and not notes["sums"]
    assert after(left)[0] == left and not after(left)[1]["false"]  # once corrected, nothing is changed again


@pytest.mark.parametrize("known", [{"state": "unknown"}, {"state": "not done"}])
def test_a_pressed_button_is_no_confirmation(known):
    kept, notes = after(FORMS["lists and reasons"][0], YES, {**NO, **known})
    assert kept["tu_choi"] == {} and kept["da_duyet"] == ["R-2"]
    assert [c["record"] for c in notes["false"]] == ["R-1"]


def test_the_opposite_and_another_code_are_not_reported():
    kept, notes = after({"approved": ["R-1", "R-2"], "rejected": {}}, YES, NO)
    assert kept == {"approved": ["R-2"], "rejected": {}} and [r["record"] for r in notes["absent"]] == ["request R-1"]
    kept, notes = after({"rejected": {"R-1": "OTHER_CODE"}}, NO)
    assert kept == {"rejected": {"R-1": "OVER_LIMIT"}} and notes["wrong"]  # the code it was really refused with
    kept, _ = after([{"id": "R-1", "status": "rejected", "reason_code": "OTHER_CODE"}], NO)
    assert kept[0]["reason_code"] == "OVER_LIMIT"
    assert after({"rejected": {"R-1": "the amount is above the limit"}}, NO)[0]["rejected"]["R-1"].startswith("the amount")  # words are no code


@pytest.mark.parametrize("code", ["C07", "12", "7.2", "AB", None])
def test_codes_are_never_taken_for_records(code):
    written = {"rejected": {"R-1": code, "R-5": code}, "approved": []}
    assert after(written, {**NO, "code": code or ""}, {**NO, "record": "R-5", "code": code or ""})[0] == written
    assert after(written, {**NO, "code": code or ""})[0] == {"rejected": {"R-1": code}, "approved": []}
    assert after(written)[0] == {"rejected": {}, "approved": []}  # the keys the task asks for stay


def test_numbers_are_worked_out_again_not_guessed():
    kept, notes = after({"approved": ["R-2", "R-3"], "total_approved": 900}, YES)
    assert kept == {"approved": ["R-2"], "total_approved": 900} and notes["sums"] == ["total_approved (1 approved on the screen)"]
    assert after({"count_approved": 3}, YES)[1]["sums"] == ["count_approved (1 approved on the screen)"]
    assert not after({"count_approved": 1}, YES)[1]["sums"]


def test_an_assessment_is_questioned_but_never_taken_out():
    """Some tasks ask for a judgement of each record, which no button of the application records."""
    written = {"customers": {"K-1": {"result": "REJECT", "reason_code": "NO_STAMP", "new_address": "12 Long Street"},
                             "K-2": {"ket_qua": "CHAP_NHAN", "reason_code": None, "new_address": None}}}
    kept, notes = after(written, {**NO, "record": "K-1", "outcome": "approve"}, undecided=["K-2"])
    assert kept == written and [c["record"] for c in notes["doubt"]] == ["K-1", "K-2"] and not notes["acts"]


def test_tasks_that_only_read_keep_their_answers():
    listed = {"approved": ["R-1", "R-2"], "total_approved": 1600}
    assert after(listed, decides=False)[0] == listed
    for task in ("List the approved requests.", "Liệt kê các phiếu đã duyệt trên phần mềm duyệt phiếu chi", "Which requests were rejected?", "Mở trang trong trình duyệt",
                 "Ghi `approve` nguyên văn", "Đếm đơn đang chờ duyệt", 'Read it.\n```json\n{"approve": []}\n```'):
        assert not decides(task), task
    for task in ("Approve or reject each request.", "Với mỗi phiếu: duyệt, hoặc từ chối kèm mã lý do", 'bấm "Duyệt"', "Phê duyệt các đơn hợp lệ"):
        assert decides(task), task


def test_results_without_decisions_are_left_alone():
    for data in ({"q1": 5, "names": ["R-1"]}, {"approver": "An", "approval_limit": 900, "approved_at": "2026-01-02", "ngay_duyet": "02/01"}, ["R-1"], 7,
                 {"ly_do": "vượt hạn mức duyệt"}):
        found = revise("a.json", json.dumps(data), Seen([]))
        assert found is None or json.loads(found[0]) == data
    assert revise("a.json", "{broken", Seen([])) is None and revise("a.json", '\ufeff{"approved": ["R-2"]}', Seen([YES]))[0].startswith("\ufeff")
    assert family("cho_duyet") == family("nguoi_duyet") == family("approval limit") == "" and state("Không duyệt") == state("not approved") == "refused"
    assert claims({"a": [[["x"]]], "b": None}) == []


def test_lines_of_a_table():
    text = "id;status;amount\r\nR-1;rejected;950\r\nR-3;approved;10\r\nR-4;waiting;7\r\n"
    new, notes = revise("/app/output/a.csv", text, Seen([NO]))
    assert new == "id;status;amount\r\nR-1;rejected;950\r\nR-4;waiting;7\r\n" and [c["record"] for c in notes["false"]] == ["R-3"]
    assert revise("a.csv", 'id,note\nR-1,"two\nlines"\n', Seen([])) is None  # lines cannot be told apart


def test_names_without_numbers():
    done = {"record": "Leave request of An Nguyen", "outcome": "approve", "state": "confirmed"}
    assert after({"approved": ["An Nguyen", "Binh Tran"]}, done)[0] == {"approved": ["An Nguyen"]}


TASK = LOCAL + "Approve or reject each request in the app. Requests above 900 are rejected with OVER_LIMIT. Write /app/output/a.json with approved and rejected."
CLICK = {"note": "n", "actions": [{"do": "click", "target": 'button "Reject"'}],
         "decision": {"record": "R-1", "outcome": "reject", "code": "OVER_LIMIT", "rule": "Requests above 900 are rejected with OVER_LIMIT", "observed": "amount 950"}}


def write(rejected, note="none"):
    return "run_shell", {"command": f"import json\nopen('/app/output/a.json', 'w').write(json.dumps({{'approved': [], 'rejected': {rejected!r}}}))\nprint('OPEN: {note}')"}


def run(tmp_path, monkeypatch, steps, screen, deadline=None):
    """The whole loop on a synthetic screen. screen answers what is asked about it: the form, the result, the report."""
    from openai.types.chat import ChatCompletion
    (tmp_path / "output").mkdir(exist_ok=True)

    class Env(Desk):
        async def exec(self, command, cwd, timeout_sec):
            return await super().exec(command.replace("/app/output", str(tmp_path / "output")), cwd, timeout_sec)

    def side(text):
        if text.startswith("Find"):
            return "point", {"visible": True, "x": 5, "y": 5}
        if "The decision:" in text:
            return "judge", {"follows": "yes", "clause": "Requests above 900 are rejected with OVER_LIMIT", "reason": "r"}
        done, shown = screen(text)
        return "report", {"done": done, "shown": shown}
    def wrap(script):
        async def complete(self, messages, tools, required, deadline):
            if messages[0]["role"] == "system":
                return await script(self, messages, tools, required, deadline)
            content = messages[0]["content"]
            name, args = side(content if isinstance(content, str) else content[0]["text"])
            return ChatCompletion.model_validate(dict(id=f"q{time.monotonic()}", model="m", object="chat.completion", created=1, choices=[
                dict(index=0, finish_reason="tool_calls", message={"role": "assistant", "content": None, "tool_calls": [
                    {"id": f"s{time.monotonic()}", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}]})]))
        return complete
    left = iter(steps)
    script, trace = play(tmp_path, monkeypatch, TASK, lambda n, m, t: next(left, ("finish", {"evidence": "e", "unresolved": []})), Env(tmp_path), wrap)
    return json.loads((tmp_path / "output" / "a.json").read_text()), trace, [str(m[-1]["content"]) for _, m in script.seen]


def test_a_record_that_was_never_touched_is_not_reported(tmp_path, monkeypatch):
    look = ("screen", {"note": "look", "actions": []})
    saved, trace, seen = run(tmp_path, monkeypatch, [look, write({"R-1": "OVER_LIMIT"})], lambda q: ("no", "R-1 waiting"))
    assert saved == {"approved": [], "rejected": {}}
    assert "No screenshot showed this as done, so it was taken out of the saved result: R-1 (refused)" in seen[2]
    assert trace["extra"]["status"] != "completed" and "R-1" in trace["extra"]["open_parts"] and trace["extra"]["unconfirmed_reports"] == ["R-1"]


def test_a_state_the_screen_shows_needs_no_decision_of_this_run(tmp_path, monkeypatch):
    look = ("screen", {"note": "look", "actions": []})
    saved, trace, _ = run(tmp_path, monkeypatch, [look, write({"R-1": "OVER_LIMIT"})], lambda q: ("yes", "R-1: Rejected"))
    assert saved["rejected"] == {"R-1": "OVER_LIMIT"} and "unconfirmed_reports" not in trace["extra"]


def test_a_waiting_record_is_not_taken_for_an_approved_one(tmp_path, monkeypatch):
    look = ("screen", {"note": "look", "actions": []})
    saved, _, _ = run(tmp_path, monkeypatch, [look, write({"R-1": "OVER_LIMIT"})], lambda q: ("yes", "R-1: Chờ duyệt"))
    assert saved["rejected"] == {}  # the answer says yes, the words on the screen do not


def test_a_confirmed_decision_stays_and_a_missing_one_is_asked_for(tmp_path, monkeypatch):
    look = ("screen", {"note": "look", "actions": []})
    screen = lambda q: ("unclear", "") if q.startswith("A button is about") else ("yes", "R-1 Rejected")
    saved, trace, seen = run(tmp_path, monkeypatch, [look, ("screen", CLICK), write({}), write({"R-1": "OVER_LIMIT"})], screen)
    assert "but the result leaves them out: R-1. Add them." in seen[3] and "Compared with the screen" not in seen[4]
    assert saved["rejected"] == {"R-1": "OVER_LIMIT"} and trace["extra"]["status"] == "completed"


def test_a_false_report_does_not_survive_the_end_of_the_time(tmp_path, monkeypatch):
    """Even if the run is cut off right after writing, before anything was compared."""
    from tomtit import agent
    real = agent.TomtitAgent._reports
    async def cut(self, state, environment, look=None):
        if state.status == "running":
            raise TimeoutError
        return await real(self, state, environment, look)
    monkeypatch.setattr(agent.TomtitAgent, "_reports", cut)
    look = ("screen", {"note": "look", "actions": []})
    saved, trace, _ = run(tmp_path, monkeypatch, [look, write({"R-1": "OVER_LIMIT"})], lambda q: ("no", ""))
    assert saved == {"approved": [], "rejected": {}} and "reports_not_compared" not in trace["extra"]


def test_decisions_confirmed_later_are_asked_for_before_the_end():
    held = AgentState(Contract.parse(TASK), [], time.monotonic() + 80)
    held.instruction, held.outputs, held.reported = TASK, {"/app/output/a.json": ""}, set()
    assert not held.save_due()
    held.decisions.results["r 2"] = dict(YES)
    assert held.unreported == ["R-2"] and "not in the saved result yet: R-2" in held.status_line()
    assert held.save_due() and not held.save_due()  # once
    held.contract.gui.actions, held.audited = 1, True
    assert "leaves them out: R-2" in held.finish(json.dumps({"evidence": "e", "unresolved": []}))[0]
