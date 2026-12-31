"""Runs the finished image for a Harbor task the way Round 2 does, so a whole task can be graded with the packaged files.

The image runs unchanged and without a network, read-only, as user 65534, with 2 CPUs and 4 GB. Two things reach it, both
over its standard input and output: the task environment, and a model connection on 127.0.0.1 that only takes
POST /v1/chat/completions and GET /v1/models. The real key stays outside of the container.

    TOMTIT_IMAGE=tomtit-harness:v1 track2 run -p <tasks> --agent-import-path image_agent:ImageAgent ...
TOMTIT_* settings are passed on. Without them the defaults of the image apply. TOMTIT_FAKE=1 answers with fixed replies."""
import asyncio
import base64
import io
import json
import os
import tarfile
import tempfile
import time
import uuid

import httpx
from harbor.agents.base import AgentCapabilities, BaseAgent
from harbor.agents.terminus_2.terminus_2 import Terminus2

ORDER = ("v-flash", "v-swift", "v-pro")  # as Round 2 lists them
LIMITS = ("--rm -i --platform linux/amd64 --network none --read-only --user 65534:65534 --tmpfs /tmp:size=1g --tmpfs /work:size=1g "
          "--tmpfs /logs:mode=1777 -e HOME=/work --cap-drop ALL --security-opt no-new-privileges --memory 4g --cpus 2 "
          "-e LITELLM_LOCAL_MODEL_COST_MAP=True").split()
INSIDE = r'''
import asyncio, base64, importlib, io, json, os, sys, tarfile, traceback
from pathlib import Path
from types import SimpleNamespace as NS
pipe, sys.stdout = sys.stdout, sys.stderr
start, waiting, turn = json.loads(sys.stdin.readline()), {}, iter(range(10**9))
async def ask(**what):
    n = next(turn); waiting[n] = asyncio.get_running_loop().create_future()
    pipe.write(json.dumps({"n": n, **what}) + "\n"); pipe.flush()
    answer = await waiting[n]
    if "error" in answer: raise (TimeoutError if answer["error"] == "TimeoutError" else RuntimeError)(answer["error"])
    return answer
def packed(path):
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w") as t: t.add(path, arcname=".")
    return base64.b64encode(raw.getvalue()).decode()
class Task:
    async def exec(self, command, cwd=None, env=None, timeout_sec=None, user=None):
        r = await ask(do="exec", command=command, cwd=cwd, env=env, timeout_sec=timeout_sec, user=user)
        return NS(return_code=r["return_code"], stdout=r["stdout"], stderr=r["stderr"])
    async def upload_dir(self, source_dir, target_dir): await ask(do="upload_dir", tar=packed(source_dir), target=str(target_dir))
async def gateway(reader, writer):
    try:
        while line := await reader.readline():
            method, path, _ = line.decode().split(); size = 0
            while (h := (await reader.readline()).decode().strip()):
                if h.lower().startswith("content-length:"): size = int(h.split(":")[1])
            body = (await reader.readexactly(size)).decode()
            r = await ask(do="http", method=method, path=path, body=body)
            data = r["body"].encode()
            extra = "".join(f"{k}: {v}\r\n" for k, v in r["headers"].items())
            writer.write(f"HTTP/1.1 {r['status']} X\r\nContent-Type: application/json\r\n{extra}Content-Length: {len(data)}\r\n\r\n".encode() + data); await writer.drain()
    except (ConnectionError, asyncio.IncompleteReadError): pass
    finally: writer.close()
async def main():
    loop, reader = asyncio.get_running_loop(), asyncio.StreamReader(limit=2**28)
    await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(reader), sys.stdin)
    async def answers():
        while line := await reader.readline():
            a = json.loads(line); waiting.pop(a["n"]).set_result(a)
    listening = asyncio.create_task(answers())
    server = await asyncio.start_server(gateway, "127.0.0.1", 8099, limit=2**28)
    from harbor.models.agent.context import AgentContext
    module, name = start["agent"].split(":"); logs = Path("/logs/agent"); logs.mkdir()
    agent = getattr(importlib.import_module(module), name)(logs_dir=logs, model_name="openai/" + os.environ["VNPTAI_MODELS"].split(",")[0],
        base_url="http://127.0.0.1:8099/v1", model_api_key_name="ROUND2_KEY", model_api_format="openai_chat_completions")
    context, task, error, begun = AgentContext(), Task(), "", loop.time()
    try: await agent.setup(task); await agent.run(start["instruction"], task, context)
    except BaseException as e: error = type(e).__name__; traceback.print_exc()
    from importlib.metadata import version
    await ask(do="done", error=error, logs=packed(logs), tokens=[context.n_input_tokens, context.n_output_tokens], seconds=loop.time() - begun,
              facts={"uid": os.getuid(), "cwd": os.getcwd(), "python": sys.version.split()[0], "harbor": version("harbor"), "module": sys.modules[module].__file__,
                     "agent": agent.version(), "root_writable": os.access("/", os.W_OK) or os.access(os.getcwd(), os.W_OK), "interfaces": sorted(os.listdir("/sys/class/net")),
                     "settings": sorted(k for k in os.environ if k.startswith("TOMTIT"))})
    listening.cancel()
asyncio.run(main())
'''


class ImageAgent(BaseAgent):
    MODEL_CONNECTION = Terminus2.MODEL_CONNECTION
    capabilities = AgentCapabilities(base_url=True)

    @staticmethod
    def name():
        return "tomtit-image"

    def version(self):
        return os.environ["TOMTIT_IMAGE"]

    async def setup(self, environment):
        self.logs_dir.mkdir(parents=True, exist_ok=True)

    async def answer(self, m, environment, client):
        if m["do"] == "exec":
            r = await environment.exec(m["command"], cwd=m["cwd"], env=m["env"], timeout_sec=m["timeout_sec"], **({"user": m["user"]} if m["user"] else {}))
            return {"return_code": r.return_code, "stdout": r.stdout, "stderr": r.stderr}
        if m["do"] == "upload_dir":
            with tempfile.TemporaryDirectory() as folder:
                tarfile.open(fileobj=io.BytesIO(base64.b64decode(m["tar"]))).extractall(folder, filter="data")
                await environment.upload_dir(folder, m["target"])
            return {}
        if (m["method"], m["path"]) not in (("POST", "/v1/chat/completions"), ("GET", "/v1/models")):
            return {"status": 403, "body": "{}", "headers": {}}
        if os.environ.get("TOMTIT_FAKE"):
            return {"status": 200, "headers": {}, "body": json.dumps(fake(json.loads(m["body"])))}
        base = self.model_connection.resolved_base_url.rstrip("/")
        try:
            r = await client.request(m["method"], base + m["path"].removeprefix("/v1"), content=m["body"],
                                     headers={"Authorization": f"Bearer {self.model_connection.api_key}", "Content-Type": "application/json"})
        except httpx.HTTPError:
            return {"status": 502, "body": "{}", "headers": {}}
        return {"status": r.status_code, "body": r.text, "headers": {k: v for k, v in r.headers.items() if k == "retry-after"}}

    async def run(self, instruction, environment, context):
        image, name = os.environ["TOMTIT_IMAGE"], "tomtit-e2e-" + uuid.uuid4().hex[:8]
        prefix = os.environ["VNPTAI_MODELS"].split(",")[0].rsplit("/", 1)[0]
        own = [x for k, v in os.environ.items() if k.startswith("TOMTIT_") and k not in ("TOMTIT_IMAGE", "TOMTIT_FAKE", "TOMTIT_PATH") for x in ("-e", f"{k}={v}")]
        process = await asyncio.create_subprocess_exec(
            "docker", "run", "--name", name, *LIMITS, *own, "-e", "VNPTAI_MODELS=" + ",".join(f"{prefix}/{n}" for n in ORDER), "-e", "ROUND2_KEY=not-the-real-key",
            "--entrypoint", "python", image, "-c", INSIDE, stdin=-1, stdout=-1, stderr=-1, limit=2**28)
        lock, tasks, done = asyncio.Lock(), set(), None

        async def say(what):
            async with lock:
                process.stdin.write((json.dumps(what) + "\n").encode())
                await process.stdin.drain()

        async def serve(m):
            try:
                reply = await self.answer(m, environment, client)
            except Exception as e:  # the harness decides what a failed command means
                reply = {"error": "TimeoutError" if isinstance(e, TimeoutError) or "timed out" in str(e) else f"{type(e).__name__}: {e}"}
            await say({"n": m["n"], **reply})

        errors = asyncio.create_task(process.stderr.read())
        try:
            async with httpx.AsyncClient(timeout=130) as client:
                await say({"agent": os.environ.get("TOMTIT_PATH", "tomtit.agent:TomtitAgent"), "instruction": instruction})
                while line := await process.stdout.readline():
                    m = json.loads(line)
                    if m["do"] == "done":
                        done = m
                        tarfile.open(fileobj=io.BytesIO(base64.b64decode(m["logs"]))).extractall(self.logs_dir, filter="data")
                        context.n_input_tokens, context.n_output_tokens = m["tokens"]
                        await say({"n": m["n"]})
                        break
                    job = asyncio.create_task(serve(m))
                    tasks.add(job)
                    job.add_done_callback(tasks.discard)
                await asyncio.wait_for(process.wait(), 20)
        finally:
            if process.returncode is None:
                await (await asyncio.create_subprocess_exec("docker", "kill", name, stdout=-3, stderr=-3)).wait()
            text = (await errors).decode(errors="replace")
            (self.logs_dir / "image.json").write_text(json.dumps({"image": image, "error": (done or {}).get("error", "ended early"), "seconds": (done or {}).get("seconds"),
                                                                  "facts": (done or {}).get("facts"), "stderr": text[-3000:]}, ensure_ascii=False, indent=1))
        if not done or done["error"]:
            raise RuntimeError("The harness in the image failed: " + ((done or {}).get("error") or text[-300:]))


# Fixed replies for the check without a model: they solve the synthetic spreadsheet and otherwise only look around.
SHEET = r"""
import openpyxl, re, datetime
wb = openpyxl.load_workbook('/app/files/so_lieu.xlsx'); month = MONTH
num = lambda v: v if isinstance(v, int) else int(re.sub(r'\D', '', v))
mon = lambda v: v.month if isinstance(v, datetime.datetime) else int(v.split('/')[1])
last = {r[0]: r for r in wb['Hóa đơn'].iter_rows(min_row=2, values_only=True)}
tiers = list(wb['Bậc'].iter_rows(min_row=2, values_only=True))
for row in wb['Hoa hồng'].iter_rows(min_row=2):
    t = 0
    for _, when, who, kind, amount, note in last.values():
        if who.strip().upper() == row[0].value and mon(when) == month and not re.match('đã hủy|hủy', note or '', re.I):
            t += num(amount) * (1 if kind == 'Bán' else -1)
    rate = [r for low, r in tiers if t >= low][-1] if t > 0 else 0
    row[2].value, row[3].value = t, int(t * rate / 100 + 0.5) if t > 0 else 0
wb.save('/app/output/so_lieu.xlsx'); print('saved')
"""


def fake(request):
    import re
    text, turns = json.dumps(request["messages"], ensure_ascii=False), sum(m["role"] == "assistant" for m in request["messages"])
    names = [t["function"]["name"] for t in request.get("tools") or []]
    if "screen" in names:
        call = ("screen", {"note": "look", "actions": []}) if turns < 2 else ("finish", {"evidence": "nothing done", "unresolved": ["all"]})
    elif "so_lieu.xlsx" in text and turns == 0:
        call = ("run_shell", {"command": SHEET.replace("MONTH", str(int(re.search(r"kỳ tháng (\d\d)", text)[1])))})
    elif "so_lieu.xlsx" in text:
        call = None if turns != 2 else ("run_shell", {"command": "import openpyxl\nw=openpyxl.load_workbook('/app/output/so_lieu.xlsx')\nprint([[c.value for c in r] for r in w['Hoa hồng'].iter_rows()], openpyxl.load_workbook('/app/files/so_lieu.xlsx')['Hóa đơn'].max_row)"})
    elif "review" in names or not names:
        call = None
    else:
        call = ("run_shell", {"command": "print(input_files)"})
    message = {"role": "assistant", "content": None if call else "Done."}
    if call:
        message["tool_calls"] = [{"id": "c" + uuid.uuid4().hex[:8], "type": "function", "function": {"name": call[0], "arguments": json.dumps(call[1])}}]
    return {"id": "fake-" + uuid.uuid4().hex[:8], "object": "chat.completion", "created": int(time.time()), "model": request["model"],
            "choices": [{"index": 0, "finish_reason": "tool_calls" if call else "stop", "message": message}],
            "usage": {"prompt_tokens": 1000, "completion_tokens": 50, "total_tokens": 1050}}
