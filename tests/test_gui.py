"""Screen tasks: synthetic instructions, fake input programs, no real application."""

import asyncio
import json
import os
import shlex
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image
from tomtit.constraints import requirements
from tomtit.agent import AgentState, TomtitAgent
from tomtit.gui import gui_scope, plan, screen_action
from tomtit.tools import Contract, execute

LOCAL = "The app is open on DISPLAY=:99, 1280x800. Use xdotool. "
REMOTE = "Use the desktop at http://gui.local:8000, token in /app/.gui_token, 1280x720. "


def call(name, **args):
    return SimpleNamespace(function=SimpleNamespace(name=name, arguments=json.dumps(args)))


class Desk:
    """Runs the driver script in a real process with fake xdotool and import programs."""

    def __init__(self, root):
        self.root = root
        bin_ = root / "bin"
        bin_.mkdir()
        shot = Image.new("RGB", (1280, 800), "white")
        shot.save(root / "shot.png")
        shot.paste("black", (8, 8, 20, 16))  # typed text shows as a small change
        shot.save(root / "typed.png")
        look = f"n=$(grep -c ' type ' {root}/log 2>/dev/null); [ $((${{n:-0}} % 2)) = 1 ] && cat {root}/typed.png || cat {root}/shot.png"
        for name, body in {"xdotool": f'echo "$DISPLAY $*" >> {root}/log', "import": look}.items():
            (bin_ / name).write_text("#!/bin/sh\n" + body + "\n")
            (bin_ / name).chmod(0o755)

    async def exec(self, command, cwd, timeout_sec):
        if "pip --isolated" in command:
            return SimpleNamespace(return_code=0)
        argv = [a.replace("/tmp/tomtit-deps", str(Path(Image.__file__).parents[1])) for a in shlex.split(command)]
        proc = await asyncio.create_subprocess_exec(
            sys.executable, *argv[1:], stdout=-1, stderr=-1,
            env={**os.environ, "PATH": f"{self.root}/bin:{os.environ['PATH']}"})
        out, err = await proc.communicate()
        return SimpleNamespace(return_code=proc.returncode, stdout=out.decode(), stderr=err.decode())

    @property
    def log(self):
        path = self.root / "log"
        return path.read_text().splitlines() if path.exists() else []


def test_scope_needs_a_complete_description():
    assert gui_scope(LOCAL).display == ":99" and not gui_scope(LOCAL).origin
    remote = gui_scope(REMOTE)
    assert remote.origin == "http://gui.local:8000" and remote.height == 720
    for text in ("DISPLAY=:99", "http://gui.local:8000", "Open Chromium", "Read /app/files/a.txt"):
        assert gui_scope(text) is None
    # A screen task can keep its answer in the application. Other tasks still need an output.
    contract = Contract.parse(LOCAL + "Save the answer in the app.")
    assert contract.outputs == () and contract.web is None
    assert {t["function"]["name"] for t in contract.tools()} == {"screen", "finish", "run_shell"}
    assert Contract.parse(REMOTE + "Write /app/output/a.json").outputs == ("/app/output/a.json",)
    with pytest.raises(ValueError):
        Contract.parse("Save the answer.")


@pytest.mark.parametrize("action, reason", [
    ({"do": "click", "x": 1001, "y": 5}, "0 to 1000"), ({"do": "click", "x": 5}, "needs y"), ({"do": "click"}, "needs target"),
    ({"do": "tap", "x": 1, "y": 1}, "one of"), ({"do": "key", "key": "F12"}, "not allowed"),
    ({"do": "key", "key": "ctrl+shift+i"}, "not allowed"), ({"do": "key", "key": "ctrl+u"}, "not allowed"),
    ({"do": "key", "key": "Return; ls"}, "one key"), ({"do": "type", "text": "javascript:alert(1)"}, "not allowed"),
    ({"do": "type", "text": "view-source:http://x"}, "not allowed"), ({"do": "scroll", "amount": 0}, "amount"),
    ({"do": "wait", "seconds": 60}, "seconds")])
def test_refused_actions_say_why(action, reason):
    with pytest.raises(ValueError, match=reason):
        plan(json.dumps({"note": "", "actions": [action]}), gui_scope(LOCAL))


def test_local_driver(tmp_path):
    env, gui = Desk(tmp_path), gui_scope(LOCAL)
    def screen(**args):
        return asyncio.run(screen_action(call("screen", note="n", **args), env, gui, time.monotonic() + 25, execute))
    text, image = screen(actions=[])
    assert image.startswith("data:image/jpeg;base64,") and "only looked" in text and not env.log and not gui.actions
    text, image = screen(actions=[{"do": "click", "x": 10, "y": 20}, {"do": "type", "text": "File: Đã nhận; $(ls)"},
                                  {"do": "key", "key": "Enter"}, {"do": "scroll", "amount": 3}], zoom=[0, 0, 500, 250])
    assert image and gui.actions == 4 and "[0, 0, 500, 250] of the screen, enlarged" in text and "Nothing moved" in text
    assert env.log == [":99 mousemove 13 16", ":99 click 1", ":99 type --delay 20 -- File: Đã nhận; $(ls)",
                       ":99 key -- Return", ":99 mousemove 640 400", ":99 click --repeat 3 --delay 30 5"]
    # Positions refer to the last image, which showed the upper left quarter of the width and height given above.
    text, image = screen(actions=[{"do": "click", "x": 500, "y": 1000}])
    assert env.log[-2:] == [":99 mousemove 320 200", ":99 click 1"] and gui.view == (0, 0, 1000, 1000)
    screen(actions=[{"do": "click", "x": 1000, "y": 1000}])
    assert env.log[-2] == ":99 mousemove 1279 799"
    (tmp_path / "bin" / "import").write_text("#!/bin/sh\nexit 1\n")
    text, image = screen(actions=[{"do": "click", "x": 1, "y": 1}])
    assert image is None and "after 1 actions" in text and "before repeating" in text


def test_typed_text_keeps_the_stated_form(tmp_path):
    env, gui = Desk(tmp_path), gui_scope(LOCAL)
    def typed(text, source):
        required = requirements("`Kỳ: YYYY-MM`", source)
        assert required
        actions = [{"do": "click", "x": 1, "y": 1}, {"do": "type", "text": text}]
        return asyncio.run(screen_action(call("screen", note="n", actions=actions), env, gui,
                                         time.monotonic() + 25, execute, required))
    with pytest.raises(ValueError, match="Nothing was typed.*YYYY-MM"):
        typed("Kỳ: 06/2026", "instruction")
    assert not env.log  # refused before any action of the same call
    assert "Check the typed text" in typed("Kỳ: 06/2026", "/app/a.pdf")[0]
    assert "Check" not in typed("Kỳ: 2026-06", "instruction")[0]


def test_remote_driver(tmp_path):
    """A small local server stands in for the screenshot and action addresses."""
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer
    received, shot = [], (Desk(tmp_path).root / "shot.png").read_bytes()
    typed = (tmp_path / "typed.png").read_bytes()
    class Handler(BaseHTTPRequestHandler):
        def reply(self, status, body):
            self.send_response(status)
            self.end_headers()
            self.wfile.write(body)
        def do_GET(self):
            assert self.path == "/v1/screenshot" and self.headers["Authorization"] == "Bearer secret-token"
            self.reply(200, typed if sum(b["type"] == "type" for b in received) % 2 else shot)
        def do_POST(self):
            assert self.path == "/v1/action" and self.headers["Authorization"] == "Bearer secret-token"
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            received.append(body)
            # The rules the real address reported: keys is a list of strings, dy a whole number up to 10.
            keys, dy = body.get("keys", ["a"]), body.get("dy", 1)
            bad = (body.get("text") == "bad" or not isinstance(keys, list) or {"Prior", "Next"} & set(keys)
                   or not 1 <= abs(dy) <= 10)
            self.reply(400 if bad else 200, b'{"error": "refused secret-token"}' if bad else b"{}")
        def log_message(self, *args):
            pass
    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    (tmp_path / "token").write_text("secret-token")
    env, gui = Desk.__new__(Desk), gui_scope(REMOTE)
    env.root, gui.origin = tmp_path, f"http://127.0.0.1:{server.server_port}"
    class Remote(Desk):
        async def exec(self, command, cwd, timeout_sec):
            return await super().exec(command.replace("/app/.gui_token", str(tmp_path / "token")), cwd, timeout_sec)
    env.__class__ = Remote
    def screen(actions):
        return asyncio.run(screen_action(call("screen", note="n", actions=actions), env, gui, time.monotonic() + 25, execute))
    text, image = screen([{"do": "drag", "x": 100, "y": 200, "to_x": 300, "to_y": 400}, {"do": "double_click", "x": 100, "y": 200},
                          {"do": "type", "text": "Đã nhận"}, {"do": "key", "key": "ctrl+a"},
                          {"do": "key", "key": "pagedown"}, {"do": "scroll", "x": 50, "y": 50, "amount": -12}])
    assert image and "secret-token" not in text
    assert received == [{"type": "drag", "x": 128, "y": 144, "to_x": 384, "to_y": 288}, {"type": "double_click", "x": 128, "y": 144},
                        {"type": "type", "text": "Đã nhận"}, {"type": "key", "keys": ["ctrl", "a"]},
                        {"type": "key", "keys": ["pagedown"]}, {"type": "scroll", "x": 64, "y": 36, "dy": -10},
                        {"type": "scroll", "x": 64, "y": 36, "dy": -2}]
    received.clear()
    async def ask(messages, tools, target):
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(tool_calls=[SimpleNamespace(
            function=SimpleNamespace(arguments='{"visible": true, "x": 500, "y": 500}'))]))])
    act = call("screen", note="n", actions=[{"do": "type", "target": "field Code", "text": "A-1", "replace": True}])
    text, image = asyncio.run(screen_action(act, env, gui, time.monotonic() + 25, execute, ask=ask))
    assert received == [{"type": "click", "x": 640, "y": 400}, {"type": "key", "keys": ["ctrl", "a"]}, {"type": "type", "text": "A-1"}]
    assert "type 'field Code' at 500,500 'A-1'" in text and "changed nothing" not in text
    text, image = screen([{"do": "type", "text": "bad"}])
    assert image is None and "refused action 1" in text and "secret-token" not in text
    server.shutdown()


def test_finish_needs_outputs_actions_and_a_second_check():
    state = AgentState(Contract.parse(LOCAL + "Write /app/output/a.json"), [], time.monotonic() + 500)
    state.outputs = {"/app/output/a.json": "missing"}
    done = json.dumps({"evidence": "Saved is shown", "unresolved": []})
    assert "Missing" in state.finish(done)[0]
    state.outputs = {"/app/output/a.json": ""}
    assert "Nothing has been done" in state.finish(done)[0]
    state.contract.gui.actions = 1
    assert state.finish(done)[1] and not state.report and state.status == "running"
    state.finish(json.dumps({"evidence": "Saved is shown", "unresolved": ["record 3"]}))
    assert state.status == "completed_with_unresolved" and state.report["unresolved"] == ["record 3"]
    assert "not independently verified" in state.report["application_state"]


def test_screen_task_without_output_file(tmp_path, monkeypatch):
    from harbor.models.agent.context import AgentContext
    from openai.types.chat import ChatCompletion
    from tomtit.model import Model
    monkeypatch.setenv("VNPTAI_MODELS", "example/v-swift")
    monkeypatch.setenv("TOMTIT_TEST_KEY", "synthetic-secret")
    agent = TomtitAgent(logs_dir=tmp_path / "logs", model_name="openai/example/v-swift",
                        base_url="https://example.invalid/v1", model_api_key_name="TOMTIT_TEST_KEY",
                        model_api_format="openai_chat_completions")
    (tmp_path / "logs").mkdir()
    done = ("finish", {"evidence": "Saved is shown", "unresolved": []})
    replies = [("screen", {"note": "Name is A", "actions": [{"do": "click", "x": 5, "y": 5}]}), done,
               ("screen", {"note": "Saved is shown", "actions": []}), done]
    seen = []
    async def complete(self, messages, tools, required, deadline):
        seen.append((required, messages[-1]))
        name, args = replies[len(seen) - 1]
        return ChatCompletion.model_validate(dict(
            id=f"r{len(seen)}", model="m", object="chat.completion", created=1,
            choices=[dict(index=0, finish_reason="tool_calls", message={"role": "assistant", "content": None, "tool_calls": [
                {"id": f"c{len(seen)}", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}]})]))
    monkeypatch.setattr(Model, "complete", complete)
    asyncio.run(agent.run(LOCAL + "Save the answer in the app.", Desk(tmp_path), AgentContext()))
    assert len(seen) == 4 and all(required for required, _ in seen)
    assert seen[1][1]["content"][1]["type"] == "image_url"  # the action is followed by an observation
    trace = json.loads((tmp_path / "logs" / "trajectory.json").read_text())
    assert trace["extra"]["status"] == "completed" and not trace["extra"]["outputs_readable"]
    assert trace["extra"]["completion"]["outputs"] == "none required"
    assert "base64" not in json.dumps(trace)


def test_a_changed_screen_is_noticed_but_a_text_cursor_is_not():
    gui = gui_scope(LOCAL)
    blank = bytes([255]) * 16000
    assert not gui.same(blank) and gui.same(blank)
    assert gui.same(bytes([0, 0]) + blank[2:])  # two cells, as a blinking cursor
    assert not gui.same(bytes(40) + blank[40:])


def test_named_targets_are_found_on_the_last_image(tmp_path):
    env, gui, asked = Desk(tmp_path), gui_scope(LOCAL), []
    def answer(arguments):
        async def ask(messages, tools, target):
            asked.append((messages[0]["content"][1]["image_url"]["url"], target))
            tool = SimpleNamespace(function=SimpleNamespace(arguments=arguments))
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(tool_calls=[tool]))])
        return ask
    def screen(reply, **args):
        return asyncio.run(screen_action(call("screen", note="n", **args), env, gui, time.monotonic() + 25, execute,
                                         ask=answer(reply)))
    click = [{"do": "click", "target": "button Save"}]
    with pytest.raises(ValueError, match="Look at the screen first"):
        screen("{}", actions=click)
    text, image = screen("{}", actions=[])
    for reply in ('{"visible": true, "x": 250, "y": 500}', '{"visible": true, "x": "250, 500"}'):  # both forms occur
        assert "'button Save' at 250,500" in screen(reply, actions=click)[0]
        assert env.log[-2:] == [":99 mousemove 320 400", ":99 click 1"]
    assert asked[0] == (image, "button Save")
    done = len(env.log)
    for reply in ('{"visible": false, "x": 1, "y": 1}', "", '{"x": 5}'):
        with pytest.raises(ValueError, match="was not found"):
            screen(reply, actions=click)
    assert len(env.log) == done  # nothing was clicked


def test_a_target_is_not_searched_on_an_outdated_image():
    def steps(*actions):
        return plan(json.dumps({"note": "", "actions": list(actions)}), gui_scope(LOCAL))[0]
    field, text = {"do": "click", "target": "name field"}, {"do": "type", "text": "An"}
    assert len(steps(field, text, {"do": "click", "target": "city field"}, text)) == 4  # filling in a form
    for first in (field, {"do": "scroll", "amount": 3}, {"do": "key", "key": "Return"}):
        with pytest.raises(ValueError, match="Nothing was done"):
            steps(first, {"do": "click", "target": "option TC"})


def test_text_that_goes_nowhere_stops_the_step(tmp_path):
    """A code was typed without a selected field and "reject" was clicked anyway."""
    env, gui = Desk(tmp_path), gui_scope(LOCAL)
    def screen(*actions):
        return asyncio.run(screen_action(call("screen", note="n", actions=list(actions)), env, gui, time.monotonic() + 25, execute))
    text, reject = {"do": "type", "text": "CODE"}, {"do": "click", "x": 500, "y": 900}
    screen({"do": "scroll", "amount": 5})
    with pytest.raises(ValueError, match="No field is selected"):
        screen(text, reject)
    screen({"do": "click", "x": 10, "y": 10})
    assert screen(text)[1]  # the field was clicked in the step before
    for name in ("typed", "shot"):  # from now on the screen never changes
        Image.new("RGB", (1280, 800), "white").save(tmp_path / f"{name}.png")
    answer, image = screen({"do": "click", "x": 10, "y": 10}, {"do": "wait", "seconds": 0.1}, text, reject)
    assert image and "changed nothing on the screen. Not done: click at 500,900" in answer
    assert env.log[-1].endswith("type --delay 20 -- CODE") and "click at 500,900" not in answer.split("typed text")[0]
    with pytest.raises(ValueError, match="No field is selected"):
        screen(text)
    # A blinking cursor is no change, a character is.
    for width, stops in ((2, True), (9, False)):
        gui.deaf = (b"", 0)
        shot = Image.new("RGB", (1280, 800), "white")
        shot.paste("black", (100, 100, 100 + width, 116))
        shot.save(tmp_path / ("typed.png" if sum(" type " in line for line in env.log) % 2 == 0 else "shot.png"))
        answer, _ = screen({"do": "click", "x": 10, "y": 10}, text, reject)
        assert ("changed nothing" in answer) == stops
        for name in ("typed", "shot"):
            Image.new("RGB", (1280, 800), "white").save(tmp_path / f"{name}.png")
