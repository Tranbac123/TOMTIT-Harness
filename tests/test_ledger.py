"""The same request is never sent twice, whichever tool sends it. Real local server, synthetic pages."""

import asyncio
import json
import time
from http.server import BaseHTTPRequestHandler

import pytest
from test_tomtit import call
from test_web_forms import SITE, Shop, shop  # noqa: F401

from tomtit import tools
from tomtit.ledger import LEDGER, times_asked
from tomtit.tools import page_action, web_action


def open_item(shop, item="A"):
    shop("web_read", urls=[SITE + "/list"])
    shop("web_read", urls=[f"{SITE}/item?id={item}"])
    return next(i for i, f in enumerate(shop.web.forms, 1) if f[0].endswith("id=" + item))


@pytest.mark.parametrize("value", ["250", " 250", "250  ", "\t250\n"])
def test_spaces_do_not_make_a_new_submission(shop, value):
    form = open_item(shop)
    assert shop("web_submit", form=form, fields={"price": "250"})[1]
    with pytest.raises(ValueError, match="already sent with web_submit, and the site accepted it"):
        shop("web_submit", form=form, fields={"price": value})
    assert len(Shop.posts) == 1 and shop.web.outcomes == ["accepted"]
    assert shop("web_submit", form=form, fields={"price": "2500"})[1]  # another value is another submission


def test_a_value_can_be_set_back_after_another_one(shop, monkeypatch):
    """250, then 300, then 250 again: the record holds 300, so this is no repetition."""
    def do_get(self):
        item = "A"
        self.answer((f"<form method=post action=/set><input type=hidden name=id value={item}>"
                     f"<input name=price value={self.prices[item]}></form>").encode())
    def do_post(self):
        data = dict(p.split("=") for p in self.rfile.read(int(self.headers["Content-Length"])).decode().split("&"))
        self.posts.append(data)
        self.prices["A"] = data["price"]
        self.answer(b"<p>Saved</p>")
    monkeypatch.setattr(Shop, "do_GET", do_get)
    monkeypatch.setattr(Shop, "do_POST", do_post)
    shop("web_read", urls=[SITE + "/list"])
    for price in ("250", "300", "250"):
        assert shop("web_submit", form=1, fields={"price": price})[1]
        with pytest.raises(ValueError, match="already sent"):
            shop("web_submit", form=1, fields={"price": price})
    assert [p["price"] for p in Shop.posts] == ["250", "300", "250"]


@pytest.mark.parametrize("status, outcome, again", [(422, "refused", True), (500, "unknown", False)])
def test_outcomes_are_told_apart(shop, monkeypatch, status, outcome, again):
    form, normal = open_item(shop), Shop.do_POST
    def fail(self):
        self.posts.append(self.path)
        self.rfile.read(int(self.headers["Content-Length"]))
        self.send_error(status, "Synthetic reason")
    monkeypatch.setattr(Shop, "do_POST", fail)
    text, ok = shop("web_submit", form=form, fields={"price": "250"})
    assert not ok and shop.web.outcomes == [outcome] and ("Synthetic reason" in text) == again
    monkeypatch.setattr(Shop, "do_POST", normal)
    if again:
        assert shop("web_submit", form=form, fields={"price": "250"})[1]
    else:
        with pytest.raises(ValueError, match="outcome is unknown"):
            shop("web_submit", form=form, fields={"price": "250"})
    assert len(Shop.posts) == 1 + again


def test_nothing_sent_is_not_an_unknown_outcome(shop, monkeypatch):
    form = open_item(shop)
    normal = Shop.do_GET
    monkeypatch.setattr(Shop, "do_GET", lambda self: self.answer(b"<form method=post action=/other></form>"))
    text, ok = shop("web_submit", form=form, fields={"price": "250"})
    assert not ok and "Nothing changed on the site" in text and shop.web.outcomes == ["unsent"]
    monkeypatch.setattr(Shop, "do_GET", normal)
    assert shop("web_submit", form=form, fields={"price": "250"})[1] and len(Shop.posts) == 1


def test_a_repetition_the_task_asks_for(shop):
    form = open_item(shop)
    shop.web.task = "Hãy xử lý: gửi phiếu này 2 lần, không hơn."
    shop("web_submit", form=form, fields={"price": "250"})
    for quote in ("gửi phiếu này 3 lần", "không hơn.", "2 lần"):  # not in the task, no number, too short to be a reason
        with pytest.raises(ValueError, match="must quote"):
            shop("web_submit", form=form, fields={"price": "250"}, repeat=quote)
    assert shop("web_submit", form=form, fields={"price": "250"}, repeat="gửi phiếu này 2 lần")[1]
    with pytest.raises(ValueError, match="already sent"):
        shop("web_submit", form=form, fields={"price": "250"}, repeat="gửi phiếu này 2 lần")
    assert len(Shop.posts) == 2


def test_numbers_that_are_no_count():
    for quote in ("ngày 09/11/2026", "giá 442.600 đồng", "đơn hàng số A-22"):
        with pytest.raises(ValueError):
            times_asked(quote, f"Hãy xử lý {quote} ngay")


def test_a_request_has_one_identity_for_both_tools():
    space = {}
    exec(LEDGER, space)
    same = space["identity"]("POST", "http://s/x#top", [("a", " 1  2"), ("note", ""), ("csrf_token", "p"), ("b", "ế")])
    raw = b"b=e%CC%82%CC%81&csrf_token=q&a=1+2"
    assert same == space["identity"]("POST", "http://s/x", space["pairs_of"]("application/x-www-form-urlencoded", raw))
    for pairs in ([("a", "1 2")], [("a", "12"), ("b", "ế"), ("csrf_token", "p")], [("a", "1 2"), ("b", "Ế"), ("csrf_token", "p")]):
        assert same != space["identity"]("POST", "http://s/x", pairs)
    # A form whose only content is its token is told apart by it: every record can have such a confirmation.
    one, two = ([("csrf_token", v)] for v in "pq")
    assert space["identity"]("POST", "http://s/x", one) != space["identity"]("POST", "http://s/x", two)
    parsed = space["pairs_of"]("application/json", b'{"n": 250, "lines": [{"q": " 2 "}]}')
    assert space["identity"]("PUT", "u", parsed) == space["identity"]("PUT", "u", [("lines", [{"q": "2"}]), ("n", "250")])


def test_browser_steps_report_their_outcomes(shop, monkeypatch):
    async def browse(environment, execute, web, urls, actions, deadline, repeat=0):
        assert repeat == 0
        return {"pages": [{"url": web.start, "links": [], "text": "", "controls": []}], "unread": [], "failed": [], "problem": "",
                "did": 1, "notes": [], "changes": ["POST /x accepted (200)"], "extra": [], "uncertain": False, "outcomes": ["accepted"]}
    monkeypatch.setattr(tools, "browse", browse)
    shop.web.browser, shop.web.shown = True, shop.web.start
    asyncio.run(page_action(call("web_page", actions=[{"do": "click", "control": 1}]), shop.env, shop.web, time.monotonic() + 20))
    assert shop.web.outcomes == ["accepted"] and shop.web.changed == 1
