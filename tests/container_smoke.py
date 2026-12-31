"""Runs one task inside the submitted image: no network, read-only files, user 65534. Usage: see private/check.sh.
The model is a local server with fixed replies, and the task container is imitated by local commands."""
import asyncio
import json
import os
import shutil
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace as NS

seen = []
CODE = ("import openpyxl\nwb = openpyxl.load_workbook('/app/files/in.xlsx')\nn = wb.active['A1'].value\n"
        "import json\njson.dump({'n': n * 2}, open('/app/output/answer.json', 'w'))\nprint(n)")


class Gateway(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        seen.append((self.path, body["model"]))
        message = {"role": "assistant", "content": None, "tool_calls": [{"id": "c1", "type": "function", "function": {
            "name": "run_shell", "arguments": json.dumps({"command": CODE})}}]}
        if len(seen) > 1:
            message = {"role": "assistant", "content": "Done."}
        data = json.dumps({"id": f"r{len(seen)}", "object": "chat.completion", "created": 1, "model": body["model"],
                           "choices": [{"index": 0, "finish_reason": "tool_calls" if message.get("tool_calls") else "stop", "message": message}],
                           "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


class Task:
    async def exec(self, command, cwd=None, timeout_sec=None, **kwargs):
        p = await asyncio.create_subprocess_exec("sh", "-c", command, cwd=cwd, stdout=-1, stderr=asyncio.subprocess.STDOUT)
        out, _ = await asyncio.wait_for(p.communicate(), timeout_sec)
        return NS(return_code=p.returncode, stdout=out.decode(), stderr=None)

    async def upload_dir(self, source, target):
        shutil.copytree(source, target)


def main():
    from harbor.models.agent.context import AgentContext
    from tomtit.agent import TomtitAgent
    import zipfile
    server = HTTPServer(("127.0.0.1", 0), Gateway)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    for folder in ("files", "output"):
        Path("/app", folder).mkdir()
    with zipfile.ZipFile("/app/files/in.xlsx", "w") as z:  # the smallest workbook with 21 in A1
        ns = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
        rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
        pkg = "http://schemas.openxmlformats.org/package/2006"
        kind = "application/vnd.openxmlformats-officedocument.spreadsheetml"
        z.writestr("[Content_Types].xml", f'<Types xmlns="{pkg}/content-types"><Default Extension="rels" ContentType='
                   f'"application/vnd.openxmlformats-package.relationships+xml"/><Override PartName="/xl/workbook.xml" '
                   f'ContentType="{kind}.sheet.main+xml"/><Override PartName="/xl/s.xml" ContentType="{kind}.worksheet+xml"/></Types>')
        z.writestr("_rels/.rels", f'<Relationships xmlns="{pkg}/relationships"><Relationship Id="r1" Type="{rel}/officeDocument" Target="xl/workbook.xml"/></Relationships>')
        z.writestr("xl/workbook.xml", f'<workbook {ns} xmlns:r="{rel}"><sheets><sheet name="S" sheetId="1" r:id="r1"/></sheets></workbook>')
        z.writestr("xl/_rels/workbook.xml.rels", f'<Relationships xmlns="{pkg}/relationships"><Relationship Id="r1" Type="{rel}/worksheet" Target="s.xml"/></Relationships>')
        z.writestr("xl/s.xml", f'<worksheet {ns}><sheetData><row r="1"><c r="A1"><v>21</v></c></row></sheetData></worksheet>')
    prefix = "vnptai-hackathon-2026/"
    os.environ["VNPTAI_MODELS"] = ",".join(prefix + n for n in ("v-flash", "v-swift", "v-pro"))
    os.environ["SMOKE_KEY"] = "synthetic-secret-key"
    logs = Path("/logs/agent")
    logs.mkdir()
    agent = TomtitAgent(logs_dir=logs, model_name="openai/" + prefix + "v-flash", model_api_key_name="SMOKE_KEY",
                        base_url=f"http://127.0.0.1:{server.server_port}/v1", model_api_format="openai_chat_completions")
    env = Task()
    started = time.monotonic()
    asyncio.run(agent.setup(env))
    asyncio.run(agent.run("Read /app/files/in.xlsx and write /app/output/answer.json with twice the number in A1 as n.",
                          env, AgentContext()))
    saved = (logs / "trajectory.json").read_text()
    assert json.loads(Path("/app/output/answer.json").read_text()) == {"n": 42}
    assert {m for _, m in seen} == {prefix + os.environ.get("TOMTIT_MODEL", "v-swift")} and {p for p, _ in seen} == {"/v1/chat/completions"}
    assert "synthetic-secret-key" not in saved
    print("models", json.loads(saved)["extra"]["configuration"])
    print("OK one task in", round(time.monotonic() - started, 1), "s,", len(seen), "model calls, status",
          json.loads(saved)["extra"]["status"])


main()
