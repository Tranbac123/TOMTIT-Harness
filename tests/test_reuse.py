"""Reuse of kept data and recovery from errors. Synthetic data only."""

import asyncio
import json
import shlex
import time

import pytest
from test_progress import TASK, play, shell
from test_state_and_text import SAMPLE, encoded
from test_tomtit import Fixture, call

from tomtit.agent import _reason
from tomtit.progress import Progress
from tomtit.tools import SCRIPT, SCRIPT_BYTES, SCRIPT_TOTAL, Contract, dispatch, read_pdf, validate


def runner(root):
    env, contract, blocks = Fixture(root), Contract.parse("Write /app/output/report.json"), {}
    return blocks, lambda command, **more: asyncio.run(
        dispatch(call("run_shell", command=command, **more), env, contract, time.monotonic() + 20, blocks))


def test_a_kept_variable_named_in_use_is_no_reason_to_refuse(tmp_path):
    blocks, run = runner(tmp_path)
    run("all_rows = [1, 2, 3]")
    run("def twice(x):\n    return 2 * x", save_as="tools")
    text, ok = run("print(twice(len(all_rows)))", use=["tools", "all_rows"])
    assert ok and "\n6\n" in text and "all_rows: kept data" in text
    with pytest.raises(ValueError, match="No saved block named nothing. Saved: tools. Kept variables .*all_rows"):
        run("print(1)", use=["nothing", "all_rows"])
    # A block wins over a variable of the same name.
    run("both = 1")
    run("both = 2", save_as="both")
    assert run("both = 3")[1] and "2" in run("print(both)", use=["both"])[0].splitlines()[1]


def test_nothing_is_kept_for_another_task(tmp_path):
    runner(tmp_path)[1]("all_rows = [1]")
    other = tmp_path / "other"
    other.mkdir()
    with pytest.raises(ValueError, match="No saved block named all_rows"):
        runner(other)[1]("print(1)", use=["all_rows"])


def test_decoded_text_is_offered_to_scripts(tmp_path):
    (tmp_path / "files").mkdir()
    (tmp_path / "files" / "old.csv").write_bytes(encoded("a,b\n" + SAMPLE + ",1\n", "TCVN3"))
    (tmp_path / "files" / "new.csv").write_text(SAMPLE)
    env = Fixture(tmp_path)
    contract = Contract(("/app/files/old.csv", "/app/files/new.csv"), ("/app/output/a.json",))
    read = lambda path: asyncio.run(read_pdf(call("read_pdf", path=path), env, contract, time.monotonic() + 20))
    text, ok = read("/app/files/old.csv")
    assert ok and "text_file('/app/files/old.csv') returns this decoded text" in text
    assert "text_file" not in read("/app/files/new.csv")[0]
    text, ok = asyncio.run(dispatch(call("run_shell", command="print(text_file('/app/files/old.csv'))"), env, contract,
                                    time.monotonic() + 20, {}))
    assert ok and SAMPLE in text


def test_limits_are_stated_and_fit_the_command_line(tmp_path):
    fits = "x = '" + "a" * (SCRIPT - 6) + "'"
    assert len(fits) == SCRIPT and validate(json.dumps({"command": fits})) == fits
    with pytest.raises(ValueError, match=f"has {SCRIPT + 1} characters, {SCRIPT} are possible.*text_file"):
        validate(json.dumps({"command": fits + " "}))
    blocks, run = runner(tmp_path)
    blocks.update(a=fits, b=fits)
    with pytest.raises(ValueError, match=f"{SCRIPT_TOTAL} are possible"):
        run("print(1)", use=["a", "b"])
    with pytest.raises(ValueError, match=f"{SCRIPT_BYTES} are possible"):
        run('x = "' + "'" * 23000 + '"')
    # The longest script that is let through still fits into one argument of 131072 bytes, quoted by the environment again.
    sent = []
    class Seen(Fixture):
        async def exec(self, command, cwd, timeout_sec):
            sent.append(command)
            return await super().exec(command, cwd, timeout_sec)
    text = "x = '" + "ữ" * (SCRIPT - 200) + "'\nprint(len(x))"
    assert len(shlex.quote(text).encode()) < SCRIPT_BYTES
    asyncio.run(dispatch(call("run_shell", command=text), Seen(tmp_path), Contract.parse("Write /app/output/report.json"),
                         time.monotonic() + 20, {}))
    assert len(sent[0].encode()) + SCRIPT_BYTES - len(shlex.quote(text).encode()) < 131072


def test_the_line_of_an_error_is_shown(tmp_path):
    blocks, run = runner(tmp_path)
    run("def key(row):\n    return int(row['missing'])", save_as="keys")
    text, ok = run("rows = [{'a': 1}]\nrows.sort(key=lambda r: key(r))", use=["keys"])
    assert not ok and "KeyError: 'missing'" in text and "Line 2 is: return int(row['missing'])" in text
    assert "Line 2 is: open('/etc/passwd')" in run("x = 1\nopen('/etc/passwd')")[0]
    with pytest.raises(SyntaxError) as error:
        validate(json.dumps({"command": "a = 1\nmap = {'a': 1, 'b'}"}))
    assert "line 2" in _reason(error.value) and "The line is: map = {'a': 1, 'b'}" in _reason(error.value)


def test_code_that_a_saved_block_holds_is_pointed_out(tmp_path):
    blocks, run = runner(tmp_path)
    table = "\n".join(f"letters_{i} = 'value number {i}'" for i in range(12))
    run(table, save_as="table")
    assert 'pass use: ["table"]' in run(table + "\nprint(letters_3)")[0]
    assert "pass use" not in run("print(letters_3)", use=["table"])[0]


def test_the_same_error_is_noticed_whatever_else_was_printed():
    p = Progress()
    assert not p.same_error("exit=1\nrows: 3\nTraceback ...\nKeyError: 'no'\n")
    assert not p.same_error("exit=1\nTraceback ...\nKeyError: 'name'\n")  # another cause
    assert p.same_error("exit=1\nTraceback ...\nKeyError: 'no'\nrows: 5, other output") == "KeyError: 'no'"
    assert not p.same_error("Rejected, nothing ran. Python syntax error at line 5: bad.")
    assert p.same_error("Rejected, nothing ran. Python syntax error at line 9: bad.")
    assert not p.same_error("exit=1\nnothing known")


def test_a_repeated_error_is_named_in_the_result(tmp_path, monkeypatch):
    bad = [shell(f"print('try {i}')\nrow = {{'a': 1}}\nrow['no']") for i in range(2)]
    script, _ = play(tmp_path, monkeypatch, TASK, lambda n, m, t: bad[n - 1] if n < 3 else shell(f"print({n})"))
    first, second = (script.seen[i][1][-1]["content"] for i in (1, 2))
    assert "This error came before" not in first and "This error came before: KeyError: 'no'" in second
    assert "Line 3 is: row['no']" in first
