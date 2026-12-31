import asyncio, json, shlex, sys
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock
from pathlib import Path
import pytest
from harbor.agents.factory import AgentFactory
from harbor.models.agent.context import AgentContext
from harbor.models.trajectories.trajectory import Trajectory
from openai.types.chat import ChatCompletion
from tomtit.agent import TomtitAgent, AgentState
from tomtit.tools import validate, dispatch, verify, Contract, execute
from tomtit.model import Model
import time

def call(cmd):
    return NS(function=NS(name="run_shell",arguments=json.dumps({"command":cmd})))

@pytest.mark.parametrize("bad", ["not json","[]",'{"command":42}','{"command":"ls", "other":true}']+
    [call(s).function.arguments for s in ["","docker ps","cat /etc/passwd","python3 -c 'print(1)' ; env",
    "python3 -c 'import socket'","python3 -c 'import os'","python3 -c 'exec(x)'","python3 -c 'print(x.__class__)'","x"*12001]])
def test_validate(bad):
    with pytest.raises((ValueError,SyntaxError)):
        validate(bad)

@pytest.mark.parametrize("s",["DISPLAY=:99","http://gui.local:8000","http://mail.local","Chromium","/app/.session"])
def test_no_access(s):
    with pytest.raises(ValueError):
        Contract.parse(s+" /app/output/example.txt")

def test_deadline():
    env=NS(exec=AsyncMock())
    with pytest.raises(TimeoutError): asyncio.run(execute(env,"",[],time.monotonic()-1))
    assert env.exec.await_count==0
    async def slow(**kwargs):
        assert kwargs["timeout_sec"]==1
        await asyncio.sleep(4)
    with pytest.raises(TimeoutError): asyncio.run(execute(NS(exec=slow),"",[],time.monotonic()+1.8))

def test_retry(monkeypatch):
    monkeypatch.setenv("VNPTAI_MODELS","example/v-swift")
    m=Model(NS(resolved_base_url="https://example.invalid/v1",model_id="example/v-swift",api_key="fixture"))
    fake=AsyncMock(side_effect=TimeoutError)
    monkeypatch.setattr(m.client.chat.completions,"create",fake)
    monkeypatch.setattr("tomtit.model.RESERVE",6)
    monkeypatch.setattr(Model,"closed",{})
    with pytest.raises(TimeoutError):
        asyncio.run(m.complete([],[],True,time.monotonic()+10))
    assert fake.await_count==2
    m.closed.clear()
    with pytest.raises(TimeoutError):
        asyncio.run(m.complete([],[],True,time.monotonic()+0.5))
    assert fake.await_count==3

class Synthetic:
    # Only execute our own fixed test cases, never model output, in this fixture.
    def __init__(self,root): self.root=root
    async def exec(self,command,cwd,timeout_sec):
        assert cwd=="/app" and 0<timeout_sec<=30
        parts=shlex.split(command)
        assert parts[:4]==["python3","-I","-B","-c"]
        parts=[s.replace("/app/",str(self.root)+"/").replace("/tmp/tomtit-",str(self.root)+"/tomtit-") for s in parts[1:]]
        p=await asyncio.create_subprocess_exec(sys.executable,*parts,stdout=-1,stderr=-1)
        out,err=await p.communicate()
        return NS(return_code=p.returncode,stdout=out.decode(),stderr=err.decode())

def test_dispatch_and_verify(tmp_path):
    e=Synthetic(tmp_path)
    c=Contract.parse("Create /app/output/example.xlsx")
    (tmp_path/"output").mkdir()
    assert not asyncio.run(verify(e,c,time.monotonic()+5))
    a=call("python3 <<'PY'\nimport openpyxl\nw=openpyxl.Workbook()\nw.active.append(['sample'])\nw.save('/app/output/example.xlsx')\nPY")
    s,ok=asyncio.run(dispatch(a,e,c,time.monotonic()+10))
    assert ok,s
    assert asyncio.run(verify(e,c,time.monotonic()+5))
    (tmp_path/"output"/"example.xlsx").write_bytes(b"broken")
    assert not asyncio.run(verify(e,c,time.monotonic()+5))
    a=call("python3 <<'PY'\nopen('/app/output/forbidden','w')\nPY")
    s,ok=asyncio.run(dispatch(a,e,c,time.monotonic()+5))
    assert not ok and not (tmp_path/"output"/"forbidden").exists(),s

def test_import():
    a=AgentFactory.create_agent_from_import_path("tomtit.agent:TomtitAgent",logs_dir=Path("."),model_name="openai/example/v-swift")
    assert isinstance(a,TomtitAgent) and a.capabilities.base_url

@pytest.mark.skip(reason="superseded in 0.4.0: history is no longer dropped after ten messages. "
                         "See test_compaction_keeps_short_history_and_instructions")
def test_compact():
    s=AgentState(None,[{"role":"system"},{"role":"user"}]+[{"role":"assistant"},{"role":"tool"}]*10,0)
    s.compact()
    assert [m["role"] for m in s.messages]==["system","user"]+["assistant","tool"]*4

def test_loop(tmp_path, monkeypatch):
    monkeypatch.setenv("VNPTAI_MODELS","example/v-swift")
    monkeypatch.setenv("TOMTIT_TEST_KEY","synthetic-secret")
    agent=TomtitAgent(logs_dir=tmp_path,model_name="openai/example/v-swift",base_url="https://example.invalid/v1",model_api_key_name="TOMTIT_TEST_KEY",model_api_format="openai_chat_completions")
    e=Synthetic(tmp_path)
    (tmp_path/"output").mkdir()
    ctx=AgentContext()
    count=0
    async def mock_complete(self,messages,tools,required,deadline):
        nonlocal count
        count+=1
        assert required==(count==1)
        if count==2:
            assert messages[-1]["tool_call_id"]=="fixture-action"
            assert json.loads((tmp_path/"trajectory.json").read_text())["steps"][-1]["observation"]
        action={"type":"function","id":"fixture-action","function":{"name":"run_shell","arguments":call("python3 <<'PY'\nwith open('/app/output/example.txt','w') as f: f.write('sample')\nPY").function.arguments}}
        return ChatCompletion.model_validate(dict(id=f"fixture-{count}",model=self.name,object="chat.completion",created=1,usage=dict(prompt_tokens=3,completion_tokens=2,total_tokens=5),choices=[dict(index=0,finish_reason="tool_calls" if count==1 else "stop",message=dict(role="assistant",content=None if count==1 else "done",tool_calls=[action] if count==1 else None))]))
    monkeypatch.setattr(Model,"complete",mock_complete)
    asyncio.run(agent.setup(e))
    asyncio.run(agent.run("Create /app/output/example.txt",e,ctx))
    raw=(tmp_path/"trajectory.json").read_text()
    trace=Trajectory.model_validate_json(raw)
    assert trace.extra["status"]=="completed" and trace.extra["outputs_readable"]
    assert [s.extra["response_id"] for s in trace.steps if s.source=="agent"]==["fixture-1","fixture-2"]
    assert "synthetic-secret" not in raw
    assert (ctx.n_input_tokens,ctx.n_output_tokens)==(6,4)
    assert not (tmp_path/"trajectory.json.tmp").exists()

def test_log_before_execution(tmp_path,monkeypatch):
    monkeypatch.setenv("VNPTAI_MODELS","example/v-swift")
    monkeypatch.setenv("TOMTIT_TEST_KEY","synthetic-secret")
    agent=TomtitAgent(logs_dir=tmp_path,model_name="openai/example/v-swift",base_url="https://example.invalid/v1",model_api_key_name="TOMTIT_TEST_KEY",model_api_format="openai_chat_completions")
    async def run(self,*args):
        fn={"name":"run_shell","arguments":call("python3 -c 'print(42)'").function.arguments}
        action={"id":"fixture-act","type":"function","function":fn}
        return ChatCompletion.model_validate(dict(id="fixture-early",model=self.name,object="chat.completion",created=1,choices=[dict(index=0,finish_reason="tool_calls",message=dict(role="assistant",content="synthetic-secret",tool_calls=[action]))]))
    monkeypatch.setattr(Model,"complete",run)
    async def fake_exec(**kwargs):
        raw=(tmp_path/"trajectory.json").read_text()
        trace=Trajectory.model_validate_json(raw)
        assert trace.steps[-1].extra["response_id"]=="fixture-early"
        assert trace.steps[-1].tool_calls[0].arguments=={"command":"python3 -c 'print(42)'"}
        assert "synthetic-secret" not in raw
        raise asyncio.CancelledError
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(agent.run("Make /app/output/item.csv",NS(exec=fake_exec),AgentContext()))
    assert Trajectory.model_validate_json((tmp_path/"trajectory.json").read_text()).extra["status"]=="interrupted"

def test_no_fake_ids(tmp_path,monkeypatch):
    monkeypatch.setenv("VNPTAI_MODELS","example/v-swift")
    monkeypatch.setenv("TOMTIT_TEST_KEY","synthetic-secret")
    agent=TomtitAgent(logs_dir=tmp_path,model_name="openai/example/v-swift",base_url="https://example.invalid/v1",model_api_key_name="TOMTIT_TEST_KEY",model_api_format="openai_chat_completions")
    monkeypatch.setattr(Model,"complete",AsyncMock(return_value=NS(id="",choices=[])))
    with pytest.raises(ValueError,match="response ID"):
        asyncio.run(agent.run("Make /app/output/item.csv",NS(exec=AsyncMock()),AgentContext()))
    raw=(tmp_path/"trajectory.json").read_text()
    assert "response_id" not in raw
    assert Trajectory.model_validate_json(raw).extra["status"]=="interrupted"

def test_source_read_only(tmp_path):
    e=Synthetic(tmp_path)
    c=Contract.parse("Read /app/files/sample.csv, write /app/output/example.csv")
    (tmp_path/"files").mkdir()
    p=tmp_path/"files"/"sample.csv"
    p.write_text("x,y")
    a=call("python3 <<'PY'\nopen('/app/files/sample.csv','w').write('bad')\nPY")
    s,ok=asyncio.run(dispatch(a,e,c,time.monotonic()+5))
    assert not ok and p.read_text()=="x,y"

def test_dependency_scope():
    from tomtit.tools import prepare
    e=NS(exec=AsyncMock(return_value=NS(return_code=0)))
    asyncio.run(prepare(e,Contract.parse("/app/output/a.txt"),time.monotonic()+10))
    assert not e.exec.called
    asyncio.run(prepare(e,Contract.parse("/app/output/a.xlsx"),time.monotonic()+10))
    assert e.exec.await_count==1 and "openpyxl==3.1.5" in e.exec.await_args.kwargs["command"]
