"""Required outputs: found in the task, saved in time, never invented and never called complete while parts are open."""

import asyncio
import json
import time

import pytest
from test_progress import TASK, WRITE, play, shell
from test_tomtit import Fixture

from tomtit import agent
from tomtit.agent import DRAFT, INVENTED, SAVE, UNNAMED, AgentState
from tomtit.constraints import codes, shown_fields, typed_codes
from tomtit.tools import Contract, output_state

REPORT = "Read /app/files/a.txt. Write /app/output/b.json as\n```json\n{\"total\": 0, \"names\": [\"A-...\"], \"by_id\": {\"A-1\": {\"code\": \"X\"}}}\n```"


def asked(script, text):
    return [i for i, (_, m) in enumerate(script.seen) if text[:30] in str(m[-1]["content"])]


def hurry(monkeypatch, phases):
    """Phases as if the time had passed, by number of steps taken. The rule for missing outputs stays the real one."""
    def phase(self):
        return next((name for limit, name in phases if self.progress.taken >= limit), "explore") if self.missing else "explore"
    monkeypatch.setattr(AgentState, "phase", phase)


def test_the_rules_for_deliverables_reach_the_model(tmp_path, monkeypatch):
    script, _ = play(tmp_path, monkeypatch, TASK, [WRITE, None, shell("print(open('/app/output/b.txt').read(), text_file('/app/files/a.txt'))"), None])
    system = " ".join(script.seen[0][1][0]["content"].split())
    assert ("Required deliverables are mandatory completion criteria. Identify required output paths and formats before execution. "
            "Persist verified results before the deadline. Never claim completion when required outputs are missing or invalid. "
            "Never fabricate missing results.") in system


def test_every_named_file_is_a_required_output():
    contract = Contract.parse("Read /app/files/a.txt. Write /app/output/report.md, /app/output/plan.ics and /app/output/a.json.")
    assert contract.outputs == ("/app/output/report.md", "/app/output/plan.ics", "/app/output/a.json")
    with pytest.raises(ValueError):
        Contract.parse("Write something to /app/output/")


def test_existence_and_format_are_checked(tmp_path):
    folder = tmp_path / "output"
    folder.mkdir()
    for name, data in {"a.md": b"# ok", "b.md": b" ", "c.pdf": b"%PDF-1.7 x", "d.pdf": b"text", "e.json": b"{", "f.png": b"\x89PNG....",
                       "g.docx": b"no"}.items():
        (folder / name).write_bytes(data)
    names = [*sorted(p.name for p in folder.iterdir()), "none.md"]
    contract = Contract((), tuple("/app/output/" + n for n in names))
    found, _ = asyncio.run(output_state(Fixture(tmp_path), contract, time.monotonic() + 20))
    assert list(found.values()) == ["", "empty", "", "not a pdf file", "unreadable", "", "not a docx file", "missing"]


def test_the_shown_form_gives_fields_but_no_schema(tmp_path, monkeypatch):
    assert shown_fields(REPORT) == ["total", "names", "by_id"]
    assert shown_fields(REPORT + "\n" + REPORT) == [] and shown_fields("no form") == []
    write = shell("json.dump({'total': 5, 'extra': 1}, open('/app/output/b.json', 'w'))")
    script, trace = play(tmp_path, monkeypatch, REPORT, [write, None, shell("print(open('/app/output/b.json').read(), text_file('/app/files/a.txt'))"), None])
    advice = script.seen[2][1][-1]["content"]
    assert "has no field names" in advice and "no field by_id" in advice and "no field total" not in advice
    assert trace["extra"]["status"] == "completed"  # advice only, the model decides


def test_proven_parts_are_saved_and_never_called_complete(tmp_path, monkeypatch):
    """The model keeps reading. The save step makes it write what it knows, and the rest stays open."""
    hurry(monkeypatch, [(3, "compute")])
    draft = shell("open('/app/output/b.txt', 'w').write('q1=5')\nprint('OPEN: q2, q3')")
    def replies(n, messages, tools):
        if "Save step" in str(messages[-1]["content"]):
            assert [t["function"]["name"] for t in tools] == ["run_shell"]
            return draft
        return shell(f"print({n})") if n < 6 else None
    script, trace = play(tmp_path, monkeypatch, TASK, replies)
    assert len(asked(script, SAVE)) == 1 and (tmp_path / "output" / "b.txt").read_text() == "q1=5"
    assert "The saved result is a draft. Open: q2, q3." in script.seen[4][1][-1]["content"]
    assert len(asked(script, DRAFT)) == agent.CHECKS
    assert trace["extra"]["status"] == "partial_outputs" and trace["extra"]["open_parts"] == "q2, q3"


def test_a_completed_draft_counts_as_complete(tmp_path, monkeypatch):
    hurry(monkeypatch, [(1, "compute")])
    full = shell("open('/app/output/b.txt', 'w').write('5')\nprint('OPEN: none')")
    read = shell("print(open('/app/output/b.txt').read(), text_file('/app/files/a.txt'))")
    script, trace = play(tmp_path, monkeypatch, TASK, [
        shell("open('/app/output/b.txt', 'w').write('?')\nprint('OPEN: value')"), full, None, read, None])
    assert trace["extra"]["status"] == "completed" and "open_parts" not in trace["extra"]


def test_silence_after_a_save_step_is_no_completion(tmp_path, monkeypatch):
    hurry(monkeypatch, [(1, "compute")])
    script, trace = play(tmp_path, monkeypatch, TASK, lambda n, m, t: WRITE if n == 1 else None)
    assert trace["extra"]["status"] == "partial_outputs" and trace["extra"]["open_parts"] == "not stated"


def test_nothing_proven_means_nothing_written(tmp_path, monkeypatch):
    hurry(monkeypatch, [(1, "finalize")])
    script, trace = play(tmp_path, monkeypatch, TASK, lambda n, m, t: shell(f"print('OPEN: all')\nprint({n})"))
    assert not list((tmp_path / "output").iterdir()) and len(asked(script, SAVE)) == 1
    assert not trace["extra"]["status"].startswith("completed")
    assert trace["extra"]["missing_outputs"] == {"/app/output/b.txt": "missing"}


def test_a_last_script_has_to_write_the_output(tmp_path, monkeypatch):
    hurry(monkeypatch, [(1, "finalize")])
    script, trace = play(tmp_path, monkeypatch, TASK, lambda n, m, t: shell(f"print({n})") if n < 5 else WRITE if n == 5 else None)
    refused = [i for i in range(1, 5) if "This script does not write it" in str(script.seen[i][1][-1]["content"])]
    assert refused == [1, 2] and "/app/output/b.txt" in script.seen[1][1][-1]["content"]  # twice at most, then it may go on
    assert (tmp_path / "output" / "b.txt").read_text() == "5"


def test_on_a_screen_only_the_end_is_used_for_saving():
    state = AgentState(Contract.parse("DISPLAY=:99, xdotool, 1280x800. Write /app/output/a.json"), [], time.monotonic() + 300)
    state.outputs, state.started = {"/app/output/a.json": "missing"}, time.monotonic() - 265
    assert state.phase() == "compute" and not state.save_due()
    state.deadline = time.monotonic() + 100
    assert state.phase() == "finalize" and state.save_due() and not state.save_due()


def test_a_screen_task_with_a_draft_does_not_finish_as_complete():
    state = AgentState(Contract.parse("DISPLAY=:99, xdotool, 1280x800. Write /app/output/a.json"), [], time.monotonic() + 50)
    state.outputs, state.contract.gui.actions = {"/app/output/a.json": ""}, 1
    state.wrote("exit=0\nOPEN: A-2", True, True)
    assert state.finish(json.dumps({"evidence": "x", "unresolved": []}))[1] and state.status == "partial_outputs"


def test_which_texts_are_codes_of_records():
    assert codes("AB-7201, PC-2026-0012 and CD/77.120") == {"AB-7201", "PC-2026-0012", "CD/77.120"}
    assert not codes("UTF-8 ISO-8859-1 SHA-256 Q3-2026 T09/2026 A4-1 2026-10-05 v1.250 my-AB-7201x")
    assert typed_codes("# AB-1111\nx = {'AB-2222': f'AB-{3333}'}\nprint('see AB-4444')") == {"AB-2222", "AB-4444"}
    assert typed_codes("broken (") == set()


def test_a_code_nobody_saw_does_not_pass_as_a_result(tmp_path, monkeypatch):
    """The model fills a gap with codes that look right. The saved result stays open until the data shows where they come from."""
    invented = shell("open('/app/output/b.txt', 'w').write('AB-7201, AB-7202')")
    again = shell("print(open('/app/output/b.txt').read())")
    script, trace = play(tmp_path, monkeypatch, TASK, lambda n, m, t: invented if n == 1 else again if n == 2 else None)
    told = str(script.seen[1][1][-1]["content"])
    assert INVENTED.format(codes="AB-7201, AB-7202").strip()[:60] in told and "draft. Open: the origin of AB-7201" in told
    assert trace["extra"]["status"] == "partial_outputs" and "AB-7202" in trace["extra"]["open_parts"]


def test_a_code_from_the_data_is_no_invention(tmp_path, monkeypatch):
    (tmp_path / "files").mkdir()
    (tmp_path / "files" / "list.csv").write_text("AB-7310;AB-7311")
    task = TASK + " The branch is CN-1001."
    shown = shell("print(open('/app/files/list.csv').read())")
    typed = shell("open('/app/output/b.txt', 'w').write('AB-7310 CN-1001')")
    computed = shell("open('/app/output/b.txt', 'w').write(open('/app/files/list.csv').read())")
    for replies in ([shown, typed, None, shown, None], [computed, None, shown, None]):
        script, trace = play(tmp_path, monkeypatch, task, replies + [None] * 4)
        assert "open_parts" not in trace["extra"] and "no result above shows" not in str(script.seen)


def test_a_corrected_or_confirmed_code_closes_the_gap(tmp_path, monkeypatch):
    (tmp_path / "files").mkdir()
    (tmp_path / "files" / "list.csv").write_text("AB-7310")
    guess = shell("open('/app/output/b.txt', 'w').write('AB-7310 AB-9999')")
    right = shell("open('/app/output/b.txt', 'w').write(open('/app/files/list.csv').read())")
    look = shell("print(open('/app/files/list.csv').read())")
    script, trace = play(tmp_path, monkeypatch, TASK, [guess, right, look] + [None] * 5)
    assert "open_parts" not in trace["extra"]
    only = shell("open('/app/output/b.txt', 'w').write('AB-7310')")
    (tmp_path / "output" / "b.txt").unlink()  # a new run starts without results
    script, trace = play(tmp_path, monkeypatch, TASK, [only, look] + [None] * 5)
    assert "no result above shows" in str(script.seen[1][1][-1]["content"]) and "open_parts" not in trace["extra"]


@pytest.mark.parametrize("shown", ["AB-7310", "ab-7310", "AB 7310", "AB7310", "AB - 7310", "AB-\n7310", "AB|7310", "PO-2026-0012-AB-7310"])
def test_a_valid_code_is_accepted_however_the_data_writes_it(shown):
    for before in (True, False):  # seen before it is typed, or confirmed by the data afterwards
        state = AgentState(Contract.parse("Write /app/output/a.json"), [], time.monotonic() + 300)
        if before:
            state.calls["x"] = shown
        state.names("save('AB-7310')")
        assert bool(state.typed) is not before
        state.shows(shown, "print(rows)")
        assert not state.typed


@pytest.mark.parametrize("shown", ["phone 0912 7310", "PC-7310", "7310", "AB-73101", "AB-17310", "MAB-7310", "AB-07310", "AB-7319 for 7310", "AB, number 7310"])
def test_a_number_alone_or_another_code_is_no_proof(shown):
    state = AgentState(Contract.parse("Write /app/output/a.json"), [], time.monotonic() + 300)
    state.calls["x"] = shown
    state.names("save('AB-7310')")
    state.shows(shown, "print(rows)")
    assert state.typed == {"AB-7310"}


def test_a_script_does_not_prove_its_own_codes():
    state = AgentState(Contract.parse("Write /app/output/a.json"), [], time.monotonic() + 300)
    state.names("print('AB-7201')")
    state.shows("AB-7201", "print('AB-7201')")
    state.shows("AB-7201", "print(open('/app/output/a.json').read())")
    assert set(state.typed) == {"AB-7201"}


def test_after_a_picture_nothing_is_called_invented():
    state = AgentState(Contract.parse("Read /app/files/a.png. Write /app/output/a.json"), [], time.monotonic() + 300)
    state.pictures = {"/app/files/a.png": None}
    state.names("x = 'AB-7201'")
    assert not state.typed


def test_malformed_arguments_do_not_end_the_run():
    state = AgentState(Contract.parse("Write /app/output/a.json"), [], time.monotonic() + 300)
    state.outputs = {"/app/output/a.json": "missing"}
    assert not any(state.writes_missing(a) for a in ("[]", "{}", '{"command": null, "use": 3}', '{"command": "x", "use": [{}]}'))
