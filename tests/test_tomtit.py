"""Synthetic fixtures only. No Docker, VNPT credentials or competition data."""

import asyncio
import json
import shlex
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image
from reportlab.pdfgen.canvas import Canvas

from tomtit.tools import Contract, dispatch, prepare, read_pdf, view_image, web_action, _WEB


class Fixture:
    """Run fixed test commands in a throwaway directory with synthetic data."""

    def __init__(self, root):
        self.root = root
        self.deps = str(Path(Image.__file__).parents[1])

    async def exec(self, command, cwd, timeout_sec):
        assert cwd == "/app"
        if "pip --isolated" in command:
            return SimpleNamespace(return_code=0, stdout="", stderr=None)
        argv = shlex.split(command)
        assert argv[:4] == ["python3", "-I", "-B", "-c"]
        params = [a.replace("/app/", str(self.root) + "/").replace("/tmp/tomtit-deps", self.deps)
                  .replace("/tmp/tomtit-variables", str(self.root / "variables"))
                  .replace("/tmp/tomtit-sent", str(self.root / "sent"))
                  for a in argv[1:]]
        proc = await asyncio.create_subprocess_exec(sys.executable, *params, stdout=-1, stderr=-2)
        out, _ = await proc.communicate()  # like the real environment, which returns errors inside stdout
        return SimpleNamespace(return_code=proc.returncode, stdout=out.decode().replace(
            str(self.root) + "/", "/app/"), stderr=None)


def call(name, **args):
    return SimpleNamespace(function=SimpleNamespace(name=name, arguments=json.dumps(args)))


def test_directory_and_pdf(tmp_path):
    root = tmp_path / "inputs"
    root.mkdir()
    f = Canvas(str(root / "sample.pdf"))
    f.drawString(10, 100, "Fixture 123")
    f.save()
    (root / ".private").write_text("hidden")
    (root / "link").symlink_to(root / "sample.pdf")
    env = Fixture(tmp_path)
    deadline = time.monotonic() + 20
    contract = Contract.parse("Read /app/inputs/ and write /app/output/out.txt")
    contract = asyncio.run(prepare(env, contract, deadline))
    assert contract.inputs == ("/app/inputs/sample.pdf",)
    cmd = call("run_shell", command="python3 -c 'print(pdf_text(input_files[0]))'")
    text, ok = asyncio.run(dispatch(cmd, env, contract, deadline))
    assert ok and "Fixture 123" in text, text
    pdf = call("view_image", path=contract.inputs[0], page=1)
    _, data = asyncio.run(view_image(pdf, env, contract, deadline))
    assert data.startswith("data:image/jpeg;base64,")
    text, ok = asyncio.run(read_pdf(call("read_pdf", path=contract.inputs[0]), env, contract, deadline))
    assert ok and "Fixture 123" in text
    assert not asyncio.run(read_pdf(call("read_pdf", path="/app/inputs/other.pdf"),
                                    env, contract, deadline))[1]


def test_image_and_scope(tmp_path):
    (tmp_path / "pics").mkdir()
    Image.new("RGB", (32, 32)).save(tmp_path / "pics" / "test.png")
    contract = Contract.parse("Use /app/pics/test.png for /app/output/new.csv")
    env = Fixture(tmp_path)
    deadline = time.monotonic() + 10
    args = call("view_image", path=contract.inputs[0])
    label, data = asyncio.run(view_image(args, env, contract, deadline))
    assert "base64" not in label and data.startswith("data:image/jpeg;base64,")
    for path in ("/app/.session", "/app/pics/../test.png", "/app/output/new.csv"):
        with pytest.raises(ValueError):
            asyncio.run(view_image(call("view_image", path=path), env, contract, deadline))


def test_reusable_blocks(tmp_path):
    env = Fixture(tmp_path)
    contract = Contract.parse("Save /app/output/result.txt")
    deadline = time.monotonic() + 10
    blocks = {}
    first = call("run_shell", command="python3 -c 'value = 3'", save_as="part")
    second = call("run_shell", command="python3 -c 'print(value + 1)'", use=["part"])
    assert asyncio.run(dispatch(first, env, contract, deadline, blocks))[1]
    assert asyncio.run(dispatch(second, env, contract, deadline, blocks))[0].startswith("exit=0\n4\n")
    with pytest.raises(ValueError):
        asyncio.run(dispatch(second, env, contract, deadline, {}))
    raw = call("run_shell", command="import csv\nfrom itertools import product\nprint(42)")
    assert asyncio.run(dispatch(raw, env, contract, deadline))[0] == "exit=0\n42\n"
    with pytest.raises(ValueError):
        asyncio.run(dispatch(call("run_shell", command="import os"), env, contract, deadline))


def test_web_scope_and_submissions():
    url = "http://shop.local:8080/home"
    instruction = f"Use {url} with /app/.session and write /app/output/report.json"
    readonly = Contract.parse(instruction)
    # Attachments of a site can be documents or images.
    assert {t["function"]["name"] for t in readonly.tools()} == {"run_shell", "web_read", "read_pdf", "view_image", "read_images"}
    with pytest.raises(ValueError):
        Contract.parse(instruction + " via Chromium")
    web = Contract.parse("Hãy xử lý " + instruction).web
    form = [url, 0, url + "/change", {"id": "123"}]
    page = {"url": url, "links": [url + "/detail"], "text": "Page", "forms": [form]}
    from unittest.mock import AsyncMock
    env = SimpleNamespace(exec=AsyncMock(return_value=SimpleNamespace(
        return_code=0, stdout=json.dumps([page]))))
    deadline = time.monotonic() + 10
    submit = call("web_submit", form=1, fields={"id": "123"})
    for invalid in (call("web_read", urls=["http://other.local:8080/"]),
                    call("web_read", urls=[url + "/unknown"]), submit):
        with pytest.raises(ValueError):
            asyncio.run(web_action(invalid, env, web, deadline))
    assert not env.exec.called
    text, ok = asyncio.run(web_action(call("web_read", urls=[url]), env, web, deadline))
    assert ok and "POST form 1" in text and url + "/detail" in web.links
    with pytest.raises(ValueError):
        asyncio.run(web_action(submit, env, readonly.web, deadline))
    with pytest.raises(ValueError):
        asyncio.run(web_action(call("web_submit", form=1, fields={"hidden": "x"}), env, web, deadline))
    assert asyncio.run(web_action(submit, env, web, deadline))[1]  # a repetition is refused in the task, see test_ledger.py
    assert env.exec.await_count == 2
    asyncio.run(web_action(call("web_read", urls=[url], follow='"/home/"'), env, web, deadline))
    request = json.loads(shlex.split(env.exec.await_args.kwargs["command"])[-1])
    assert request["follow"] == "/home/"
    asyncio.run(web_action(call("web_read", urls=[url], follow=url + "/detail"), env, web, deadline))
    request = json.loads(shlex.split(env.exec.await_args.kwargs["command"])[-1])
    assert request["follow"] == "/home/detail"
    with pytest.raises(ValueError):
        asyncio.run(web_action(call("web_read", urls=[url], follow="http://other.local:8080/home"),
                               env, web, deadline))
    from tomtit.tools import validate
    assert validate(json.dumps({"command":"python3 -c 'from pprint import pprint'"}))


def test_html_parser_keeps_session_in_task(tmp_path, monkeypatch, capsys):
    import urllib.request as http
    from email.message import Message
    from io import BytesIO
    url = "http://shop.local:8080/home"
    session = tmp_path / "session"
    session.write_text("session=synthetic-value")
    html = b"""<a href="/ok">Visible</a><a href="http://other.local/">Outside</a>
    <form method="post" action="/confirm"><input type="hidden" name="csrf" value="hidden-data">
    <input name="choice" value="yes"></form>"""
    class Response(BytesIO):
        headers = Message()
        headers["Content-Type"] = "text/html"
        def geturl(self):
            return url
    def fetch(req, timeout):
        assert req.get_header("Cookie") == "session=synthetic-value"
        assert req.full_url == url
        return Response(html)
    monkeypatch.setattr(http, "build_opener", lambda *args: SimpleNamespace(open=fetch))
    monkeypatch.setattr(sys, "argv", ["fixture", json.dumps({"urls": [url]})])
    exec(_WEB.replace("/app/.session", str(session)).replace(
        "/tmp/tomtit-pages.json", str(tmp_path / "pages.json")).replace(
        "/tmp/tomtit-sent.json", str(tmp_path / "sent.json")), {})
    output = capsys.readouterr().out
    assert "synthetic-value" not in output and "hidden-data" not in output
    page, = json.loads(output)
    assert page["links"] == ["http://shop.local:8080/ok"]
    assert page["forms"][0][3] == {"choice": "yes"}
    assert "hidden-data" not in (tmp_path / "pages.json").read_text()


def test_linked_pdf_requires_observed_url(tmp_path, monkeypatch, capsys):
    import urllib.request as http
    from email.message import Message
    from io import BytesIO
    from unittest.mock import AsyncMock
    address = "http://mail.local:8080/inbox"
    attachment = address + "/linked.pdf"
    contract = Contract.parse(f"{address} /app/.session /app/files/policy.pdf /app/output/out.json")
    env = SimpleNamespace(exec=AsyncMock())
    args = call("read_pdf", path=attachment)
    assert not asyncio.run(read_pdf(args, env, contract, time.monotonic()+10))[1]
    assert not env.exec.called
    contract.web.links.add(attachment)
    session = tmp_path / "session"
    session.write_text("session=synthetic-value")
    buf = BytesIO()
    pdf = Canvas(buf)
    pdf.drawString(10, 100, "Linked fixture")
    pdf.save()
    class Response(BytesIO):
        headers = Message()
        headers["Content-Type"] = "application/pdf"
        def geturl(self):
            return attachment
    def fetch(req, timeout):
        assert req.full_url == attachment
        assert req.get_header("Cookie") == "session=synthetic-value"
        return Response(buf.getvalue())
    monkeypatch.setattr(http, "build_opener", lambda *args: SimpleNamespace(open=fetch))
    async def execute_web(**kwargs):
        request = shlex.split(kwargs["command"])[-1]
        monkeypatch.setattr(sys, "argv", ["fixture", request])
        exec(_WEB.replace("/app/.session", str(session)).replace(
            "/tmp/tomtit-pages.json", str(tmp_path / "pages.json")).replace(
            "/tmp/tomtit-files/", str(tmp_path / "saved")), {})
        return SimpleNamespace(return_code=0, stdout=capsys.readouterr().out)
    env.exec = execute_web
    text, ok = asyncio.run(read_pdf(args, env, contract, time.monotonic()+10))
    assert ok and "Linked fixture" in text and "synthetic-value" not in text


def test_text_reader(tmp_path):
    (tmp_path / "files").mkdir()
    (tmp_path / "files" / "rules.txt").write_text("Synthetic rule", encoding="utf-8")
    contract = Contract.parse("Read /app/files/rules.txt. Write /app/output/report.json")
    args = call("read_pdf", path=contract.inputs[0])
    result = asyncio.run(read_pdf(args, Fixture(tmp_path), contract, time.monotonic()+10))
    assert result == ("Synthetic rule", True)


def history(count, chars, tool="run_shell"):
    messages = [{"role": "system", "content": "Rules"}, {"role": "user", "content": "Task"}]
    for i in range(count):
        fn = {"name": tool, "arguments": "{}"}
        messages += [{"role": "assistant", "content": None,
                      "tool_calls": [{"id": f"c{i}", "type": "function", "function": fn}]},
                     {"role": "tool", "tool_call_id": f"c{i}", "content": f"start{i} " + "x" * chars}]
    return messages


def test_compaction_keeps_short_history_and_instructions():
    from tomtit.agent import COMPACT_ABOVE, AgentState
    from tomtit.model import size
    small = history(20, 100)
    state = AgentState(None, list(small), 0)
    state.compact()
    assert state.messages == small  # no evidence is lost while the history is small
    messages = history(1, 5000, "read_pdf") + history(12, 5000)[2:]
    messages[3]["tool_call_id"] = messages[2]["tool_calls"][0]["id"] = "rules"
    state = AgentState(None, messages, 0, steps=[{"message": "Rules"}])
    state.documents.add("/app/files/policy.pdf")
    state.compact()
    assert size(state.messages) <= COMPACT_ABOVE
    assert state.messages[1]["content"] == "Task"
    assert len(state.messages[3]["content"]) > 5000  # documents outlive command output
    assert len(state.messages[-1]["content"]) > 5000
    state = AgentState(None, history(200, 900), 0, steps=[{"message": "Rules"}])
    state.documents.add("/app/files/policy.pdf")
    state.compact()
    state.compact()
    assert state.messages[0]["content"].count("policy.pdf") == 1
    calls = [c["id"] for m in state.messages for c in m.get("tool_calls") or []]
    assert calls == [m["tool_call_id"] for m in state.messages if m["role"] == "tool"]


def test_phase_and_status():
    from tomtit.agent import BUDGET, AgentState
    now = time.monotonic()
    state = AgentState(None, [], now + BUDGET, outputs={"/app/output/a.json": "missing"})
    assert state.phase() == "explore" and "/app/output/a.json missing" in state.status_line()
    state.started, state.deadline = now - BUDGET / 2, now + BUDGET / 2
    assert state.phase() == "compute"
    state.deadline = now + 100
    assert state.phase() == "finalize" and "FINAL PHASE" in state.status_line()
    state.outputs = {"/app/output/a.json": ""}
    assert state.phase() == "explore"


def test_unused_blocked_import_is_dropped():
    from tomtit.tools import validate
    code = validate(json.dumps({"command": "import sys, json\nfrom subprocess import run\nprint(json.dumps(1))"}))
    assert "sys" not in code and "subprocess" not in code and "import json" in code
    for bad in ("import sys\nsys.exit()", "import os as o\no.system('x')", "from os import *\nprint(1)",
                "import shutil\nshutil.os.getcwd()", "import zipfile\nzipfile.importlib.reload(1)"):
        with pytest.raises(ValueError):
            validate(json.dumps({"command": bad}))


def test_output_folder(tmp_path):
    from tomtit.tools import inspect_outputs
    (tmp_path / "config").mkdir()
    (tmp_path / "output").mkdir()
    (tmp_path / "secret").mkdir()
    (tmp_path / "secret" / "x").write_text("x")
    (tmp_path / "config" / "a.env").write_text("A=1")
    contract = Contract.parse("Read /app/config/. Write `/app/output/config/<name>` and /app/output/answer.json")
    assert contract.outputs == ("/app/output/config/", "/app/output/answer.json")
    env, deadline = Fixture(tmp_path), time.monotonic() + 60
    contract = asyncio.run(prepare(env, contract, deadline))
    def run(code):
        return asyncio.run(dispatch(call("run_shell", command=code), env, contract, deadline))
    text, ok = run("import shutil\nfrom pathlib import Path\n"
                   "Path('/app/output/config/sub').mkdir(parents=True, exist_ok=True)\n"
                   "for p in Path('/app/config').iterdir(): shutil.copy2(p, '/app/output/config/sub')\n"
                   "Path('/app/output/config/old').write_text('x')\n"
                   "Path('/app/output/config/old').rename('/app/output/config/new')\n"
                   "shutil.rmtree('/app/output/config/sub')\n"
                   "shutil.copy('/app/config/a.env', '/app/output/config/a.env')")
    assert ok, text
    assert sorted(p.name for p in (tmp_path / "output" / "config").iterdir()) == ["a.env", "new"]
    assert asyncio.run(inspect_outputs(env, contract, deadline)) == {
        "/app/output/config/": "", "/app/output/answer.json": "missing"}
    for bad in ("Path('/app/config/a.env').write_text('changed')", "Path('/app/config/a.env').unlink()",
                "Path('/app/config/a.env').rename('/app/output/config/b')", "Path('/app/config/a.env').touch()",
                "Path('/app/config/a.env').chmod(0)", "Path('/app/config/new').mkdir()",
                "Path('/app/output/stray.txt').write_text('x')", "print(list(Path('/app/secret').iterdir()))",
                "print(Path('/app/secret/x').read_text())",
                "Path('/app/output/config/l').symlink_to('/app/secret/x')"):
        text, ok = run("from pathlib import Path\n" + bad)
        assert not ok and "PermissionError" in text, (bad, text)
    assert (tmp_path / "config" / "a.env").read_text() == "A=1"


def test_named_input_makes_folder_readable(tmp_path):
    (tmp_path / "files").mkdir()
    for name in ("rules.txt", "annex.txt"):
        (tmp_path / "files" / name).write_text(name)
    contract = Contract.parse("Read /app/files/rules.txt. Write /app/output/report.json")
    contract = asyncio.run(prepare(Fixture(tmp_path), contract, time.monotonic() + 20))
    assert contract.inputs == ("/app/files/annex.txt", "/app/files/rules.txt")


def test_attachment_is_saved(tmp_path, monkeypatch, capsys):
    import urllib.request as http
    from email.message import Message
    from io import BytesIO
    url = "http://mail.local:8080/files/bill 1.xml"
    session = tmp_path / "session"
    session.write_text("session=synthetic-value")
    class Response(BytesIO):
        headers = Message()
        headers["Content-Type"] = "application/xml"
        def geturl(self):
            return url
    monkeypatch.setattr(http, "build_opener", lambda *args: SimpleNamespace(
        open=lambda req, timeout: Response(b"<total>42</total>")))
    async def run(**kwargs):
        monkeypatch.setattr(sys, "argv", ["fixture", shlex.split(kwargs["command"])[-1]])
        exec(_WEB.replace("/app/.session", str(session)).replace("/tmp/tomtit-pages.json", str(
            tmp_path / "pages.json")).replace("/tmp/tomtit-files/", str(tmp_path / "saved")), {})
        return SimpleNamespace(return_code=0, stdout=capsys.readouterr().out)
    contract = Contract.parse("http://mail.local:8080/mail /app/.session /app/output/out.json")
    contract.web.links.add(url)
    text, ok = asyncio.run(web_action(call("web_read", urls=[url]), SimpleNamespace(exec=run),
                                      contract.web, time.monotonic() + 10))
    assert ok and "<total>42</total>" in text
    assert contract.web.files[url] == str(tmp_path / "saved" / "bill_1.xml")
    assert (tmp_path / "saved" / "bill_1.xml").read_bytes() == b"<total>42</total>"


def test_audit_runs_once_and_gui_leaves_trajectory(tmp_path, monkeypatch):
    from harbor.models.agent.context import AgentContext
    from openai.types.chat import ChatCompletion
    from tomtit.agent import AUDIT, TomtitAgent
    from tomtit.model import Model
    monkeypatch.setenv("VNPTAI_MODELS", "example/v-swift")
    monkeypatch.setenv("TOMTIT_TEST_KEY", "synthetic-secret")
    for name in ("files", "output", "logs"):
        (tmp_path / name).mkdir()
    (tmp_path / "files" / "a.txt").write_text("5")
    agent = TomtitAgent(logs_dir=tmp_path / "logs", model_name="openai/example/v-swift",
                        base_url="https://example.invalid/v1", model_api_key_name="TOMTIT_TEST_KEY",
                        model_api_format="openai_chat_completions")
    code = "open('/app/output/b.txt','w').write(open('/app/files/a.txt').read())"
    replies, seen = [code, None, "print(open('/app/output/b.txt').read())", None], []
    async def complete(self, messages, tools, required, deadline):
        seen.append((required, str(messages[-1]["content"]).startswith(AUDIT)))
        command = replies[len(seen) - 1]
        message = {"role": "assistant", "content": None if command else "done"}
        if command:
            message["tool_calls"] = [{"id": f"c{len(seen)}", "type": "function", "function": {
                "name": "run_shell", "arguments": json.dumps({"command": command})}}]
        return ChatCompletion.model_validate(dict(
            id=f"r{len(seen)}", model="m", object="chat.completion", created=1,
            choices=[dict(index=0, finish_reason="tool_calls" if command else "stop", message=message)]))
    monkeypatch.setattr(Model, "complete", complete)
    asyncio.run(agent.run("Copy /app/files/a.txt to /app/output/b.txt", Fixture(tmp_path), AgentContext()))
    assert seen == [(True, False), (False, False), (True, True), (False, False)]
    trace = json.loads((tmp_path / "logs" / "trajectory.json").read_text())
    assert trace["extra"]["status"] == "completed"
    with pytest.raises(ValueError):
        asyncio.run(agent.run("Use DISPLAY=:99", Fixture(tmp_path), AgentContext()))
    trace = json.loads((tmp_path / "logs" / "trajectory.json").read_text())
    assert trace["extra"]["status"] == "interrupted"


def test_quota_window_is_shared(monkeypatch):
    from collections import deque
    from tomtit import model
    monkeypatch.setattr(model.Model, "window", deque())
    monkeypatch.setenv("VNPTAI_MODELS", "example/v-swift")
    connection = SimpleNamespace(resolved_base_url="https://example.invalid/v1",
                                 model_id="example/v-swift", api_key="fixture")
    first, second = model.Model(connection), model.Model(connection)
    async def scenario():
        await first._reserve(first.limit - 10, time.monotonic() + 5)
        await second._reserve(5, time.monotonic() + 5)
        with pytest.raises(TimeoutError):
            await second._reserve(100, time.monotonic() + 5)
    asyncio.run(scenario())


def test_timed_out_command_is_stopped(tmp_path):
    from tomtit.tools import execute, inspect_outputs
    env = Fixture(tmp_path)
    contract = Contract.parse("Write /app/output/report.json")
    (tmp_path / "output").mkdir()
    late = tmp_path / "late"
    script = f"import time\ntime.sleep(3)\nopen({str(late)!r}, 'w').write('x')"
    with pytest.raises(TimeoutError):
        asyncio.run(execute(env, script, [], time.monotonic() + 3.5))
    time.sleep(2.5)
    assert not late.exists()  # nothing happens after the caller gave up
    # A half-written file is reported, so it can never count as verified.
    slow = call("run_shell", command="f = open('/app/output/report.json', 'w')\nf.write('{\"a\": ')\nf.flush()\n"
                                     "while True: pass")
    text, ok = asyncio.run(dispatch(slow, env, contract, time.monotonic() + 5.5))
    assert not ok and "only part of its files" in text
    assert asyncio.run(inspect_outputs(env, contract, time.monotonic() + 9)) == {"/app/output/report.json": "unreadable"}


def test_environment_timeout_and_uncertain_submission():
    from tomtit.tools import execute
    async def expired(**kwargs):
        raise RuntimeError("Command timed out after 1 seconds")
    env = SimpleNamespace(exec=expired)
    with pytest.raises(TimeoutError):
        asyncio.run(execute(env, "", [], time.monotonic() + 5))
    url = "http://shop.local:8080/home"
    web = Contract.parse(f"Hãy xử lý {url} with /app/.session and write /app/output/report.json").web
    web.forms.append([url, 0, url + "/change", {"id": ""}])
    submit = call("web_submit", form=1, fields={"id": "123"})
    text, ok = asyncio.run(web_action(submit, env, web, time.monotonic() + 5))
    assert not ok and "outcome unknown" in text
    with pytest.raises(ValueError):  # never sent twice
        asyncio.run(web_action(submit, env, web, time.monotonic() + 5))


class Site(Fixture):
    """Runs the web script in a real process against synthetic pages: path -> (seconds, html)."""

    def __init__(self, root, pages):
        super().__init__(root)
        self.pages = pages
        (root / ".session").write_text("session=synthetic-value")

    async def exec(self, command, cwd, timeout_sec):
        stub = ("class Stub:\n"
                "    def open(self, req, timeout):\n"
                "        from io import BytesIO\n"
                "        from email.message import Message\n"
                f"        delay, html = json.loads(Path({str(self.root / 'site.json')!r}).read_text())[url.urlsplit(req.full_url).path]\n"
                "        time.sleep(delay)\n"
                "        response = BytesIO(html.encode()); response.headers = Message()\n"
                "        response.headers['Content-Type'] = 'text/html'; response.geturl = lambda: req.full_url\n"
                f"        open({str(self.root / 'requests')!r}, 'a').write(req.full_url + '\\n')\n"
                "        return response\n"
                "opener = Stub()\n")
        (self.root / "site.json").write_text(json.dumps(self.pages))
        command = shlex.join(a.replace("opener = http.build_opener(http.ProxyHandler({}), Redirect)\n", stub)
                             .replace("/tmp/tomtit-pages.json", str(self.root / "pages.json"))
                             for a in shlex.split(command))
        return await super().exec(command, cwd, timeout_sec)

    @property
    def requests(self):
        path = self.root / "requests"
        return path.read_text().split() if path.exists() else []


SITE = "http://shop.local:8080"


def site_contract():
    return Contract.parse(f"Read {SITE}/list with /app/.session and write /app/output/report.json")


def test_links_survive_a_timeout(tmp_path):
    rows = "".join(f'<tr><td><a href="/item/{i}">Item {i}</a></td><td>{i * 10}</td></tr>' for i in range(5000))
    env = Site(tmp_path, {"/list": (0, f"<table>{rows}</table><a href='http://other.local/x'>Out</a>"),
                          "/slow": (30, "Never"), "/item/4321": (0, "<p>Detail 4321</p>")})
    contract = site_contract()
    web = contract.web
    web.links.add(SITE + "/slow")
    text, ok = asyncio.run(web_action(call("web_read", urls=[SITE + "/list", SITE + "/slow"]), env, web,
                                      time.monotonic() + 9.5))
    assert "Timed out" in text
    assert ok and "Not read in this call: " + SITE + "/slow" in text
    # Observed links stay usable, others stay blocked.
    text, ok = asyncio.run(web_action(call("web_read", urls=[SITE + "/item/4321"]), env, web, time.monotonic() + 20))
    assert ok and "Detail 4321" in text
    for unseen in (SITE + "/item/5000", SITE + "/admin", "http://other.local/x"):
        with pytest.raises(ValueError):
            asyncio.run(web_action(call("web_read", urls=[unseen]), env, web, time.monotonic() + 20))
    # The whole table is available to scripts, and scripts cannot change the cache.
    count = call("run_shell", command=f"print(len(web_pages['{SITE}/list']['tables'][0]))")
    text, ok = asyncio.run(dispatch(count, env, contract, time.monotonic() + 20))
    assert ok and "5000" in text
    forge = call("run_shell", command=f"open('{tmp_path}/pages.json', 'a').write('x')")
    assert not asyncio.run(dispatch(forge, env, contract, time.monotonic() + 20))[1]


def test_one_failed_page_keeps_the_others(tmp_path):
    env = Site(tmp_path, {"/list": (0, '<a href="/a">A</a><a href="/gone">Gone</a>'), "/a": (0, "<p>Page A</p>")})
    web = site_contract().web
    asyncio.run(web_action(call("web_read", urls=[SITE + "/list"]), env, web, time.monotonic() + 20))
    text, ok = asyncio.run(web_action(call("web_read", urls=[SITE + "/gone", SITE + "/a"]), env, web,
                                      time.monotonic() + 20))
    assert ok and "Page A" in text and "Could not be read: " + SITE + "/gone" in text


def test_batches_of_observed_links(tmp_path):
    from tomtit.tools import MAX_PAGES
    pages = {f"/item/{i}": (0, f"<p>Detail {i}</p>") for i in range(100)}
    env = Site(tmp_path, {"/list": (0, "".join(f'<a href="/item/{i}">{i}</a>' for i in range(100))), **pages})
    web = site_contract().web
    url = SITE + "/list"
    def read(**args):
        return asyncio.run(web_action(call("web_read", **args), env, web, time.monotonic() + 50))
    assert read(urls=[url])[1]
    chosen = [f"{SITE}/item/{i}" for i in range(50, 50 + MAX_PAGES)]
    text, ok = read(urls=chosen)
    assert ok and all(f"Detail {i}" in text for i in range(50, 50 + MAX_PAGES))
    with pytest.raises(ValueError):
        read(urls=[f"{SITE}/item/{i}" for i in range(MAX_PAGES + 1)])
    # follow continues with unread links and does not fetch the cached list again.
    text, ok = read(urls=[url], follow="/item/")
    assert ok and "Detail 39" in text and "20 more unread links" in text
    text, ok = read(urls=[url], follow="/item/")
    assert ok and "Detail 99" in text and "more unread" not in text
    assert env.requests.count(url) == 1 and len(env.requests) == 101
    assert "No unread links" in read(urls=[url], follow="/item/")[0]
    web.submitted.add("change")
    read(urls=[url], follow="/item/")
    assert env.requests.count(url) == 2  # a changed site is read again


def test_batch_reports_unread_urls(tmp_path):
    env = Site(tmp_path, {"/list": (0, '<a href="/a">A</a><a href="/b">B</a><a href="/c">C</a>'),
                          "/a": (6, "<p>Page A</p>"), "/b": (0, "<p>Page B</p>"), "/c": (0, "<p>Page C</p>")})
    web = site_contract().web
    asyncio.run(web_action(call("web_read", urls=[SITE + "/list"]), env, web, time.monotonic() + 20))
    text, ok = asyncio.run(web_action(call("web_read", urls=[SITE + p for p in ("/a", "/b", "/c")]), env, web,
                                      time.monotonic() + 15))
    assert ok and "Page A" in text and f"Request these again: {SITE}/b {SITE}/c" in text


def refusal(run):
    from tomtit.agent import _reason
    with pytest.raises((ValueError, SyntaxError)) as error:
        run()
    return _reason(error.value)


def test_refused_scripts_say_why():
    from tomtit.tools import validate
    def reason(command):
        return refusal(lambda: validate(json.dumps({"command": command})))
    assert "only comments" in reason("# I will read the page next")
    assert "Import not available: requests" in reason("import requests\nrequests.get('x')")
    assert "getattr is not available" in reason("getattr(x, 'y')")
    assert "line 2" in reason("x = 1\nif x print(x)")
    assert "no effect" in reason("42")
    assert "24000" in reason("x = 1\n" * 5000)
    assert "not valid JSON" in refusal(lambda: validate('{"command": '))


def test_refused_web_calls_say_why():
    contract = Contract.parse(f"Hãy xử lý {SITE}/list with /app/.session and write /app/output/report.json")
    web = contract.web
    def reason(name, **args):
        return refusal(lambda: asyncio.run(web_action(call(name, **args), None, web, time.monotonic() + 9)))
    shape = reason("web_read", urls=f'["{SITE}/list"], follow="/item/"')
    assert "JSON array" in shape and "separate arguments" in shape
    assert "1 to 40 URLs per call, not 41" in reason("web_read", urls=[SITE + "/list"] * 41)
    unseen = reason("web_read", urls=[SITE + "/list", SITE + "/other"])
    assert "1 of 2" in unseen and SITE + "/other" in unseen
    assert "No form 1" in reason("web_submit", form=1, fields={})
    web.forms.append([SITE + "/list", 0, SITE + "/save", {"code": "", "note": ""}])
    assert "no field price" in reason("web_submit", form=1, fields={"price": "1"})
    assert "must be strings: code" in reason("web_submit", form=1, fields={"code": ["1"]})
    web.writable = False
    assert "does not allow changes" in reason("web_submit", form=1, fields={"code": "1"})


def test_lost_variable_gets_a_hint(tmp_path):
    text, ok = asyncio.run(dispatch(call("run_shell", command="print(rows)"), Fixture(tmp_path),
                                    Contract.parse("Write /app/output/report.json"), time.monotonic() + 20))
    assert not ok and "NameError" in text and "is kept between calls" in text


def test_attachment_named_like_a_file_is_found_by_its_observed_link(tmp_path):
    page = ("<p>See the attached list.</p><a href='/files/busy_1.txt'>busy_1.txt</a><a href='/a/same.txt'>1</a>"
            "<a href='/b/same.txt'>2</a><a href='http://other.local/files/out.txt'>out</a>")
    env = Site(tmp_path, {"/list": (0, page), "/files/busy_1.txt": (0, "Busy 08:30"), "/a/same.txt": (0, "A"),
                          "/b/same.txt": (0, "B"), "/files/hidden.txt": (0, "Secret")})
    contract = site_contract()
    def read(path):
        return asyncio.run(read_pdf(call("read_pdf", path=path), env, contract, time.monotonic() + 20))
    assert not read("/app/files/busy_1.txt")[1] and not env.requests  # no page was read yet, so nothing is known
    asyncio.run(web_action(call("web_read", urls=[SITE + "/list"]), env, contract.web, time.monotonic() + 20))
    for guess in ("/app/files/busy_1.txt", "/tmp/tomtit-files/busy_1.txt", "busy_1.txt"):
        text, ok = read(guess)
        assert ok and "Busy 08:30" in text and f"{guess} is not an input file" in text and SITE + "/files/busy_1.txt" in text
    done = len(env.requests)
    with pytest.raises(ValueError, match="2 attachments are named same.txt.*/a/same.txt.*/b/same.txt"):
        read("same.txt")
    for path in ("/app/files/hidden.txt", "out.txt", "usy_1.txt", SITE + "/files/hidden.txt", "http://other.local/files/out.txt",
                 "http://other.local/files/busy_1.txt"):
        text, ok = read(path)
        assert not ok and "Not an input file" in text
    assert len(env.requests) == done  # none of these was requested
    with pytest.raises(ValueError, match="web_read first"):
        asyncio.run(view_image(call("view_image", path="same.png"), env, replace_links(contract, "/x/same.png"),
                               time.monotonic() + 20))


def replace_links(contract, path):
    contract.web.links.add(SITE + path)
    return contract


def test_rejected_failed_and_uncertain_submissions_differ(tmp_path):
    form = "<form method='post' action='/save'><input name='ref'><button>Save</button></form>"
    env = Site(tmp_path, {"/list": (0, form), "/save": (0, "Saved")})
    contract = Contract.parse(f"Hãy xử lý {SITE}/list with /app/.session and write /app/output/report.json")
    def act(name, **args):
        return asyncio.run(web_action(call(name, **args), env, contract.web, time.monotonic() + 20))
    act("web_read", urls=[SITE + "/list"])
    posts = lambda: sum(u.endswith("/save") for u in env.requests)
    with pytest.raises(ValueError, match="Not sent yet"):  # refused before sending, may be sent later
        act("web_submit", form=1, fields={"ref": "xy@example.com"})
    assert posts() == 0 and not contract.web.submitted
    assert act("web_submit", form=1, fields={"ref": "xy@example.com"})[1] and posts() == 1
    del env.pages["/save"]  # the script now fails after the request was started
    text, ok = act("web_submit", form=1, fields={"ref": "plain"})
    assert not ok and "outcome unknown" in text
    with pytest.raises(ValueError, match="already sent"):  # never repeated blindly
        act("web_submit", form=1, fields={"ref": "plain"})
    text, ok = act("web_read", urls=[SITE + "/list"])
    assert ok
    env.pages["/list"] = (0, form)
    contract.web.links.add(SITE + "/gone")
    text, ok = act("web_read", urls=[SITE + "/gone"])  # a failed read is neither
    assert not ok and "outcome unknown" not in text and "already sent" not in text
