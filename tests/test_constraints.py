"""Requirements stated in an instruction, and the checks made before a form is sent. Synthetic data only."""

import asyncio
import json
import time
from types import SimpleNamespace

import pytest
from test_tomtit import SITE, Site, call
from tomtit.constraints import absent, date_notes, requirements, violations
from tomtit.tools import Contract, web_action

TEXT = """Reply with these lines: `Kết quả: DAT | KHONG_DAT`, `Hạn nộp: <YYYY-MM-DD hoặc Không áp dụng>`,
`Ca: HH:MM-HH:MM`, `Mã phiếu: <PX-...>`, `Ghi chú: <nội dung tự do>`, `Tổng: <số tiền> đ`.
Use `Authorization: Bearer <token>`. For example, ví dụ `Người ký: NGUYEN`. The file is `{"ngay": "YYYY-MM-DD"}`."""


def rules(text=TEXT, source="instruction"):
    return requirements(text, source)


def test_requirements_keep_their_source_and_ignore_examples():
    found = {r.label: r for r in rules()}
    assert set(found) == {"Kết quả", "Hạn nộp", "Ca", "Mã phiếu", "Ghi chú", "Tổng"}
    assert found["Ca"].source == "instruction" and found["Ca"].template == "HH:MM-HH:MM"
    assert not found["Ghi chú"].pattern and not found["Tổng"].pattern  # free text is not restricted
    assert requirements("Read `/app/files/a.pdf` and `http://shop.local:8080/x`", "instruction") == []


@pytest.mark.parametrize("line, valid", [
    ("Hạn nộp: 2027-02-28", True), ("Hạn nộp: Không áp dụng", True), ("Hạn nộp: 28/02/2027", False),
    ("Hạn nộp: 2027-13-01", False), ("Ca: 08:30-17:45", True), ("Ca: 8h30-17h45", False), ("Kết quả: DAT", True),
    ("Kết quả: Đạt", False), ("Mã phiếu: PX-0042", True), ("Mã phiếu: 0042", False), ("Ghi chú: 28/02/2027", True),
    ("Tổng: 5 đ", True), ("Khác: 28/02/2027", True)])
def test_values_are_compared_with_the_stated_form(line, valid):
    problems = violations("Dear all,\n" + line + "\nRegards", rules())
    assert (not problems) == valid
    if not valid:
        assert line.split(": ")[1] in problems[0] and "instruction" in problems[0]


def test_alternative_forms_of_one_label():
    both = rules("Line `Lịch: YYYY/MM/DD` (or `Lịch: DOI_LICH`)")
    assert not violations("Lịch: 2027/01/31", both) and not violations("Lịch: DOI_LICH", both)
    assert "YYYY/MM/DD" in violations("Lịch: 31-01-2027", both)[0]
    assert absent("Lich: DOI_LICH", both) == ["Lịch"]


def test_output_examples_give_advice_only():
    task = 'Write `[{"ngay": "YYYY-MM-DD", "ten": "..."}]`'
    assert date_notes(task, "a.json", [{"ngay": "2027-01-31", "ten": "x", "them": 1}]) == []
    assert "YYYY-MM-DD" in date_notes(task, "a.json", {"rows": [{"ngay": "31/01/2027"}]})[0]


FORM = '<form method="post" action="/send"><input name="to"><input name="ref"><textarea name="body"></textarea></form>'


def site(tmp_path):
    env = Site(tmp_path, {"/list": (0, "<p>From an@example.com, code TH-12</p>" + FORM), "/send": (0, "<p>Sent once</p>")})
    web = Contract.parse(f"Hãy xử lý {SITE}/list with /app/.session and write /app/output/a.json").web
    def act(name="web_submit", **args):
        return asyncio.run(web_action(call(name, **args), env, web, time.monotonic() + 20, rules()))
    assert act("web_read", urls=[SITE + "/list"])[1]
    return env, act


def body(**changes):
    lines = {"Kết quả": "DAT", "Hạn nộp": "2027-02-28", "Ca": "08:30-17:45", "Mã phiếu": "PX-1", "Ghi chú": "không", "Tổng": "5 đ"}
    return "Kính gửi,\n" + "\n".join(f"{k}: {v}" for k, v in {**lines, **changes}.items() if v)


def sent(env):
    return sum(u.endswith("/send") for u in env.requests)


def test_wrong_value_is_never_sent(tmp_path):
    env, act = site(tmp_path)
    fields = {"to": "an@example.com", "ref": "TH-12", "body": body(**{"Hạn nộp": "28/02/2027"})}
    for _ in range(3):  # insisting does not help
        with pytest.raises(ValueError, match="Not sent. Hạn nộp"):
            act(form=1, fields=fields)
    assert sent(env) == 0
    text, ok = act(form=1, fields={**fields, "body": body()})
    assert ok and "Sent once" in text and sent(env) == 1
    with pytest.raises(ValueError, match="already sent"):
        act(form=1, fields={**fields, "body": body()})
    assert sent(env) == 1


def test_doubtful_submission_needs_one_confirmation(tmp_path):
    env, act = site(tmp_path)
    fields = {"to": "an@example.com", "ref": "TH-12", "body": body(Ca="")}
    with pytest.raises(ValueError, match="no line labelled Ca"):
        act(form=1, fields=fields)
    assert sent(env) == 0 and act(form=1, fields=fields)[1] and sent(env) == 1
    # A code may follow from the request, such as another size, so it is sent. The site checks it.
    assert act(form=1, fields={"to": "an@example.com", "ref": "TH-99", "body": body()})[1] and sent(env) == 2
    # An address that no page showed is questioned once.
    fields = {"to": "am@example.com", "ref": "TH-12", "body": body()}
    with pytest.raises(ValueError, match="Not sent yet: am@example.com is not on the pages"):
        act(form=1, fields=fields)
    assert sent(env) == 2 and act(form=1, fields=fields)[1] and sent(env) == 3


def test_short_forms_are_not_questioned(tmp_path):
    env, act = site(tmp_path)
    assert act(form=1, fields={"to": "an@example.com"})[1] and sent(env) == 1


def test_unconfirmed_change_is_reread_before_finishing(tmp_path, monkeypatch):
    from harbor.models.agent.context import AgentContext
    from openai.types.chat import ChatCompletion
    from tomtit.agent import RECHECK, TomtitAgent
    from tomtit.model import Model
    monkeypatch.setenv("VNPTAI_MODELS", "example/v-swift")
    monkeypatch.setenv("TOMTIT_TEST_KEY", "synthetic-secret")
    write = ("run_shell", {"command": "open('/app/output/a.json', 'w').write('{\"ngay\": \"31/01/2027\"}')"})
    read, send = ("web_read", {"urls": [SITE + "/list"]}), ("web_submit", {"form": 1, "fields": {"to": "an@example.com"}})
    def run(name, replies):
        root = tmp_path / name
        for folder in ("logs", "output"):
            (root / folder).mkdir(parents=True)
        env = Site(root, {"/list": (0, "<p>an@example.com</p>" + FORM), "/send": (0, "<p>Sent once</p>")})
        agent = TomtitAgent(logs_dir=root / "logs", model_name="openai/example/v-swift", base_url="https://example.invalid/v1",
                            model_api_key_name="TOMTIT_TEST_KEY", model_api_format="openai_chat_completions")
        prompts = []
        async def complete(self, messages, tools, required, deadline):
            prompts.append(messages[-1]["content"])
            step = replies[len(prompts) - 1]
            message = {"role": "assistant", "content": "done" if step is None else None}
            if step:
                message["tool_calls"] = [{"id": f"c{len(prompts)}", "type": "function", "function": {
                    "name": step[0], "arguments": json.dumps(step[1])}}]
            return ChatCompletion.model_validate(dict(
                id=f"r{len(prompts)}", model="m", object="chat.completion", created=1,
                choices=[dict(index=0, finish_reason="tool_calls" if step else "stop", message=message)]))
        monkeypatch.setattr(Model, "complete", complete)
        asyncio.run(agent.run(f'Hãy xử lý {SITE}/list, /app/.session. Write /app/output/a.json: {{"ngay": "YYYY-MM-DD"}}',
                              env, AgentContext()))
        return prompts, json.loads((root / "logs" / "trajectory.json").read_text())["extra"]["status"]
    prompts, status = run("checked", [read, send, write, None, write, None, read, None])
    assert "a.json: ngay is '31/01/2027'" in prompts[4]  # advice in the audit
    assert prompts[6] == RECHECK and status == "completed"
    prompts, status = run("unchecked", [read, send, write] + [None] * 5)  # text only, so it is asked twice more
    assert prompts[5] == RECHECK and status == "completed_unconfirmed_change"
