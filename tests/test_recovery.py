"""Submissions that end in an error. Real local server, synthetic pages. A second copy is sent only if the site said that nothing
was saved. A missing record, the method of the request or an idempotency key are never the reason."""

import json
from types import SimpleNamespace as NS
from urllib.parse import parse_qs

import pytest
from test_web_forms import SITE, Shop, shop  # noqa: F401

from tomtit.agent import AgentState
from tomtit.ledger import LEDGER

SPACE = {}
exec(LEDGER, SPACE)
SLIP = {"code": "KH-204", "amount": "1500000", "why": "2"}
SAID = "Hệ thống bận. Phiếu chưa được lưu, vui lòng thử lại."
UNCLEAR = "Hết thời gian chờ. Không rõ phiếu đã được ghi hay chưa."


class Slips:
    """A list of slips and a form for a new one. `plan` holds one step per request: (saved, status, text)."""

    def __init__(self):
        self.rows, self.late, self.posts, self.plan, self.hidden, self.loads = [], [], [], [], "", 0

    def page(self):
        self.loads += 1
        rows = "".join(f"<tr><td>{r['code']}</td><td>{int(r['amount']):,} đ</td><td>Hàng lỗi</td></tr>".replace(",", ".") for r in self.rows)
        return f"""<nav><a href=/list>Phiếu không được lưu</a></nav><table><tr><th>Code</th><th>Amount</th><th>Why</th></tr>{rows}</table>
            <form method=post action=/new>{self.hidden.format(n=self.loads)}<input name=code><input name=amount>
            <select name=why><option value=1>Đổi ý</option><option value=2>Hàng lỗi</option></select></form>""".encode()

    def post(self, data):
        self.posts.append(data)
        saved, status, text = self.plan.pop(0) if self.plan else ("now", 200, "Đã lưu")
        (self.rows if saved == "now" else self.late if saved == "late" else []).append(data)
        return status, text


@pytest.fixture
def slips(shop, monkeypatch):
    site = Slips()

    def do_post(self):
        data = {k: v[0] for k, v in parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode()).items()}
        status, text = site.post(data)
        body = f"<title>Lỗi</title><p>{text}</p>".encode()
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    monkeypatch.setattr(Shop, "do_GET", lambda self: self.answer(site.page()))
    monkeypatch.setattr(Shop, "do_POST", do_post)
    site.read = lambda: shop("web_read", urls=[SITE + "/list"])[0]
    site.send = lambda form=1, **more: shop("web_submit", form=form, fields=SLIP | more)
    site.web = shop.web
    site.read()
    return site


def blocked(site, words, **more):
    before = len(site.posts)
    with pytest.raises(ValueError, match=words):
        site.send(**more)
    assert len(site.posts) == before


def test_a_missing_record_is_no_proof_and_a_late_save_is_recognized(slips):
    slips.plan = [("late", 500, UNCLEAR)]
    text, ok = slips.send()
    assert not ok and "HTTP 500" in text and "Không rõ" in text and "does not prove" in text
    for _ in range(3):  # however often the list is read without the record
        text = slips.read()
        assert "KH-204" not in text and "1 submission(s) with an unknown outcome" in text
        blocked(slips, "outcome is unknown")
    slips.rows += slips.late
    text = slips.read()
    assert "was saved: its values are in a new row" in text and "unknown outcome. " not in text
    assert slips.web.unresolved == 0
    blocked(slips, "the site accepted it")
    assert len(slips.rows) == len(slips.posts) == 1


def test_saved_in_spite_of_the_error(slips):
    slips.plan = [("now", 504, "Gateway timeout")]
    slips.send()
    assert "was saved" in slips.read()
    blocked(slips, "the site accepted it")
    assert len(slips.rows) == 1


def test_an_equal_older_record_is_not_taken_for_the_new_one(slips):
    slips.rows.append(dict(SLIP))
    slips.read()
    slips.plan = [("no", 500, "")]
    slips.send()
    assert "new row" not in slips.read() and slips.web.unresolved == 1
    blocked(slips, "outcome is unknown")


def test_an_explicit_failure_allows_one_more(slips):
    slips.plan = [("no", 503, SAID)]
    text, ok = slips.send()
    assert not ok and "said that this was not saved" in text and "chưa được lưu" in text and slips.web.outcomes == ["failed"]
    blocked(slips, "Read the page again before")  # first look whether it is there
    slips.read()
    assert slips.send()[1] and len(slips.rows) == 1 and slips.web.unresolved == 0
    slips.read()
    blocked(slips, "the site accepted it")


@pytest.mark.parametrize("second, words", [(("no", 503, SAID), "already sent once more"), (("late", 500, UNCLEAR), "outcome is unknown")])
def test_there_is_never_a_third_copy(slips, second, words):
    slips.plan = [("no", 503, SAID), second]
    slips.send()
    slips.read()
    assert not slips.send()[1]
    for _ in range(2):
        slips.read()
        blocked(slips, words)
    assert len(slips.posts) == 2


def test_an_idempotency_key_alone_opens_no_way(slips):
    """The page offers a key, but nothing shows that the site honours it."""
    slips.hidden = "<input type=hidden name=idempotency_key value=k{n}>"  # a new one on every page, still the same request
    slips.read()
    slips.plan = [("late", 500, UNCLEAR)]
    slips.send()
    for _ in range(2):
        slips.read()
        blocked(slips, "outcome is unknown")
    slips.rows += slips.late
    assert "was saved" in slips.read() and len(slips.rows) == len(slips.posts) == 1


def test_a_refused_second_copy_is_the_last_one(slips):
    slips.plan = [("no", 503, SAID), ("no", 422, "Phiên đã hết hạn")]
    slips.send()
    slips.read()
    assert "refused this submission" in slips.send()[0]
    slips.read()
    blocked(slips, "already sent once more")
    assert slips.send(amount="1600000")[1]  # a corrected request is another request


def test_other_changing_fields_open_no_way(slips):
    """A single-use token and a clock on the page prove nothing about the first request."""
    slips.hidden = "<input type=hidden name=token value=t{n}><input name=clock value=10:0{n}>"
    slips.read()
    slips.plan = [("late", 500, UNCLEAR)]
    slips.send(form=len(slips.web.forms), clock="10:00")
    slips.read()
    blocked(slips, "outcome is unknown", form=len(slips.web.forms), clock="10:00")


@pytest.mark.parametrize("code, text, sure", [
    (500, SAID, True), (503, "Error. The request was not saved.", True), (500, "Nothing was changed. Please try again later.", True),
    (500, "Could not be saved: database is locked. The transaction was rolled back.", True), (500, "Không thể lưu phiếu.", True),
    (504, SAID, False), (502, SAID, False), (408, SAID, False), (500, UNCLEAR, False), (500, "Internal server error", False),
    (500, "Vui lòng không gửi lại. Không được thực hiện lại thao tác này.", False), (500, "Phiếu có thể đã được ghi.", False),
    (500, "The slip was not saved or it may be saved later.", False), (500, "Some lines were not saved.", False),
    (500, "Nếu phiếu chưa được lưu, hãy liên hệ quản trị.", False), (500, "It is unknown whether it was not saved.", False),
    (500, "Phiếu chưa được ghi, đang xử lý.", False), (200, SAID, False)])
def test_only_clear_words_of_the_site_count(code, text, sure):
    assert SPACE["not_saved"](code, text) is sure


def test_rows_are_compared_by_value_not_by_format():
    rows = SPACE["rows_with"]
    sent = [["KH-204"], ["1500000"], ["2", "Hàng lỗi"], ["2026-12-31"]]
    assert rows(sent, [[["1", "KH-204", "1.500.000\xa0đ", "Hàng lỗi", "31/12/2026 10:02"]]]) == 1
    for cell in ("11.500.000 đ", "1.500.00", "150.000"):
        assert rows(sent, [[["1", "KH-204", cell, "Hàng lỗi", "31/12/2026"]]]) == 0
    assert SPACE["traces"]([["250"]], {"u": [[["250"]]]}) == {}  # one short value proves nothing


def test_only_a_clear_failure_can_be_repeated():
    resend = SPACE["resend"]
    assert resend({"outcome": "failed"}) == {"resent": True} and not resend({"outcome": "failed", "resent": True})
    assert not any(resend({"outcome": o, "once": "k", "target": "PUT http://s/x"}) for o in ("unknown", "accepted"))


def test_an_unresolved_submission_is_not_reported_as_plain_success():
    state = AgentState.__new__(AgentState)
    state.unconfirmed, state.contract, state.claimed, state.decisions = False, NS(web=NS(unresolved=1), inputs=[]), {}, NS(results={})
    assert state.done == "completed_unresolved_submission"


def test_the_log_keeps_no_session(slips, shop, tmp_path):
    slips.plan = [("no", 500, "session=synthetic-value synthetic-value")]
    text, _ = slips.send()
    log = (tmp_path / "tt-sent.json").read_text()
    assert "synthetic-value" not in text + log and json.loads(log)
