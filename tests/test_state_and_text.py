"""Variables kept between scripts, text encodings, PDF limits, and time and quota budgets. Synthetic data only."""

import asyncio
import collections
import datetime
import decimal
import json
import time
import unicodedata
from types import SimpleNamespace

import pytest
from reportlab.pdfgen.canvas import Canvas
from test_tomtit import Fixture, call
from tomtit.agent import AgentState
from tomtit.textcodec import _TABLES, _vni, decode_text, page_problems
from tomtit.tools import Contract, dispatch, read_pdf
from tomtit.variables import dump_variables, load_variables

SAMPLE = "Công ty Cổ phần Vật tư Đông Đô, bà Nguyễn Thị Thúy Quỳnh, phường Trúc Bạch, đã nhận đủ hàng"


def script(env, contract, code, seconds=20):
    return asyncio.run(dispatch(call("run_shell", command=code), env, contract, time.monotonic() + seconds))


def test_values_survive_with_their_types():
    values = {
        "rows": [{"id": 1, "ok": True, "note": None}, ("a", 2.5)], "seen": {"x", "y"}, "by_month": {(2026, 7): 33},
        "count": collections.Counter("aab"), "groups": collections.defaultdict(list, {"k": [1]}),
        "price": decimal.Decimal("10.50"), "day": datetime.date(2026, 7, 1), "at": datetime.datetime(2026, 7, 1, 8, 30),
        "raw": b"\xff\x00", "limit": float("inf"), "tagged": {"tuple": [1]}, "text": "Đã giao"}
    text, kept, left = dump_variables(values, {})
    again, warning = load_variables(text)
    assert again == values and not warning and not left and kept == list(values)
    assert {k: type(v) for k, v in again.items()} == {k: type(v) for k, v in values.items()}
    again["groups"]["new"].append(1)


def test_unsupported_large_and_secret_values_are_left_out():
    class Custom:
        pass
    cycle = []
    cycle.append(cycle)
    values = {"f": lambda: 1, "obj": Custom(), "cycle": cycle, "big": "x" * 1_100_000, "cookie": ["abc-token-xyz"],
              "aware": datetime.datetime.now(datetime.UTC), "_hidden": 1, "module": json, "fixed": 1, "fine": 1}
    text, kept, left = dump_variables(values, {"fixed"}, ["token"])
    assert kept == ["fine"] and "token" not in text and len(left) == 6
    assert "too large" in " ".join(left) and "credential" in " ".join(left)
    # Damaged or foreign text never raises and never runs anything.
    for bad in ('{"a": [1, ', '{"a": {"os.system": "ls"}}', '[1]', '{"a": {"defaultdict": [], "factory": "eval"}}'):
        assert load_variables(bad)[0] == {} and "lost" in load_variables(bad)[1]


def test_scripts_build_on_earlier_data(tmp_path):
    (tmp_path / "output").mkdir()
    env, contract = Fixture(tmp_path), Contract.parse("Write /app/output/report.json")
    text, ok = script(env, contract, "rows = [{'id': i} for i in range(3)]\ndef twice(x): return 2 * x\ntotal = twice(4)")
    assert ok and "Kept for later calls: rows, total" in text and "twice (function)" in text
    # A failed script keeps what it had assigned, and standard modules need no import.
    text, ok = script(env, contract, "rows.append({'id': 3})\nmissing_name")
    assert not ok and "NameError" in text
    text, ok = script(env, contract, "json.dump([len(rows), total], open('/app/output/report.json', 'w'))\nprint(len(rows))")
    assert ok and "4" in text and json.loads((tmp_path / "output" / "report.json").read_text()) == [4, 8]
    # A timed-out script leaves the earlier values intact.
    text, ok = script(env, contract, "rows = []\nwhile True: pass", 5.5)
    assert not ok and "Timed out" in text
    assert "4" in script(env, contract, "print(len(rows))")[0]
    # Scripts cannot reach the stored file, and another task starts empty.
    assert not script(env, contract, f"open('{tmp_path}/variables.json', 'w')")[1]
    other = tmp_path / "other"
    other.mkdir()
    assert "NameError" in script(Fixture(other), contract, "print(rows)")[0]


def encoded(text, name):
    if name == "CP1258":
        out = b""
        for c in text:
            parts = unicodedata.normalize("NFD", c)
            tone = "".join(p for p in parts if p in "\u0300\u0301\u0303\u0309\u0323")
            out += unicodedata.normalize("NFC", "".join(p for p in parts if p not in tone)).encode("cp1258") + tone.encode("cp1258")
        return out
    if name == "VNI-Windows":
        table = {v: k for k, v in _vni().items()}
    else:
        low, high = _TABLES[name]
        table = {c: bytes([b]) for b, c in low.items()} | {c: bytes([0x80 + i]) for i, c in enumerate(high)}
    return b"".join(table.get(c) or c.encode("ascii") for c in text)


@pytest.mark.parametrize("name", ["TCVN3", "VNI-Windows", "VISCII", "CP1258"])
def test_legacy_encodings_are_recognised_and_reported(name):
    text, report = decode_text(encoded(SAMPLE, name))
    assert text == SAMPLE and "Decoded as " + name in report


def test_known_bytes():
    # Fixed byte strings, independent of the module's own tables.
    assert decode_text(b"C\xabng ty C\xe6 ph\xc7n Th\xad\xacng m\xb9i, H\xe5 Th\xde Th\xf1y")[0] == "Công ty Cổ phần Thương mại, Hồ Thị Thủy"
    vni = "Coâng ty Coå phaàn Thöông maïi, ñaõ nhaän ñuû haøng".encode("cp1252")
    assert decode_text(vni)[0] == "Công ty Cổ phần Thương mại, đã nhận đủ hàng"


def test_unclear_or_damaged_text_is_not_guessed():
    assert decode_text("Tiếng Việt".encode())[1] == "Encoding: UTF-8."
    assert decode_text("Tiếng Việt".encode("utf-16"))[0] == "Tiếng Việt"
    for raw in ("Café au lait".encode("latin-1"), b"\x81\x82 abc \xfe", b"PK\x00\x01\xff"):
        text, report = decode_text(raw)
        assert text is None and report
    text, report = decode_text(encoded(SAMPLE, "TCVN3") + b"\nKH-9,H\x9d\x00ng".replace(b"\x00", b"\x03"))
    assert "lines: 2" in report and "not repaired" in report


def test_document_reader_reports_encoding_and_pdf_limits(tmp_path):
    files = tmp_path / "files"
    files.mkdir()
    (files / "old.csv").write_bytes(encoded("ma,ten\n1," + SAMPLE, "TCVN3"))
    (files / "odd.txt").write_bytes(b"\x81\x82 abc \xfe")
    (files / "bad.pdf").write_bytes(b"%PDF-1.4 broken")
    pdf = Canvas(str(files / "scan.pdf"))
    pdf.drawString(10, 100, "Page one")
    pdf.showPage()
    pdf.rect(10, 10, 50, 50)
    pdf.showPage()
    pdf.save()
    contract = Contract.parse(" ".join(f"/app/files/{n}" for n in ("old.csv", "odd.txt", "bad.pdf", "scan.pdf"))
                              + " Write /app/output/report.json")
    def read(name):
        return asyncio.run(read_pdf(call("read_pdf", path="/app/files/" + name), Fixture(tmp_path), contract,
                                    time.monotonic() + 20))
    text, ok = read("old.csv")
    assert ok and "Decoded as TCVN3" in text and SAMPLE in text
    text, ok = read("odd.txt")
    assert "encoding is unclear" in text and "First bytes" in text
    text, ok = read("bad.pdf")
    assert not ok and "damaged" in text
    text, ok = read("scan.pdf")
    assert ok and "Page one" in text and "No text layer on page 2" in text
    # Scripts get the same text, with the same report.
    text, ok = script(Fixture(tmp_path), contract, "print(text_file('/app/files/old.csv')[-20:])")
    assert ok and SAMPLE[-20:] in text and "Decoded as TCVN3" in text


def test_font_problems_are_told_apart():
    assert page_problems([SAMPLE]) == []
    assert "No text layer on page 2" in page_problems([SAMPLE, " "])[0]
    assert "character map" in page_problems(["\ue001\ue002\ue003\ue004\ue005 total"])[0]
    old_font = encoded(SAMPLE, "TCVN3").decode("latin-1")
    assert "does not look like Vietnamese" in page_problems([old_font])[0]


def connection(name):
    return SimpleNamespace(resolved_base_url="https://example.invalid/v1", model_id=name, api_key="fixture")


def test_requests_in_flight_count_towards_the_limit(monkeypatch):
    from tomtit import model
    monkeypatch.setattr(model.Model, "window", collections.deque())
    monkeypatch.setenv("VNPTAI_MODELS", "example/v-swift")
    clients = [model.Model(connection("example/v-swift")) for _ in range(3)]
    assert clients[0].limit < 66700  # documented limit of this model
    sent = []
    async def create(**kwargs):
        sent.append(sum(n for _, n in model.Model.window))
        await asyncio.sleep(0.2)
        return SimpleNamespace(usage=None)
    for client in clients:
        monkeypatch.setattr(client.client.chat.completions, "create", create)
    async def burst():
        text = [{"role": "user", "content": "x" * 60000}]  # about 25k tokens each
        return await asyncio.gather(*(c.complete(text, [], True, time.monotonic() + 3) for c in clients),
                                    return_exceptions=True)
    results = asyncio.run(burst())
    # Two fit. The third would exceed the limit and cannot wait a minute, so it is never sent.
    assert len(sent) == 2 and max(sent) <= clients[0].limit
    assert sum(isinstance(r, TimeoutError) for r in results) == 1


def test_time_kept_for_the_outputs_follows_the_pace():
    state = AgentState(None, [], time.monotonic() + 200)
    state.outputs = {"/app/output/a.json": "missing"}
    assert state.reserve() == 150 and state.phase() != "finalize"
    state.pace = [70, 70, 70]
    assert state.reserve() == 210 and state.phase() == "finalize"
    state.pace = [300] * 4
    assert state.reserve() == 240
