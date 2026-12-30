"""Lists that are split into numbered pages. Real local server, synthetic pages."""

from urllib.parse import parse_qs, urlsplit

import pytest
from test_web_forms import SITE, Shop, shop  # noqa: F401

from tomtit.tools import list_pages


@pytest.fixture
def site(shop, monkeypatch):
    """24 pages of 5 rows. A page links to its neighbours, the first and the last one only, as real lists do."""
    read = []
    def do_get(self):
        parts, query = urlsplit(self.path), {k: v[0] for k, v in parse_qs(urlsplit(self.path).query).items()}
        read.append(self.path)
        if parts.path != "/orders" or query.get("p") == site.broken:
            return self.answer(b"<a href='/orders?state=open'>Orders</a>") if parts.path == "/list" else self.send_error(500)
        page = int(query.get("p", 1))
        rows = "".join(f"<tr><td>O-{page * 100 + i}</td><td><a href='/order?id={page * 100 + i}'>open</a></td></tr>" for i in range(5))
        near = {1, page - 1, page + 1, 24} & set(range(1, 25))
        links = "".join(f"<a href='/orders?state=open&p={n}'>{n}</a>" for n in sorted(near))
        self.answer(f"<table><tr><th>Code</th><th>State</th></tr>{rows}</table>{links}<a href='/orders?state=closed'>Closed</a>"
                    f"<a href='/orders?state=open&size=50&p=1'>50</a><p>Page {page}</p>".encode())
    monkeypatch.setattr(Shop, "do_GET", do_get)
    shop.read, site.broken = read, ""
    shop("web_read", urls=[SITE + "/list"])
    return shop


site.broken = ""


def test_all_pages_are_read_along_their_links(site):
    text, ok = site("web_read", urls=[SITE + "/orders?state=open"])
    assert ok and "up to number 24" in text and "all_pages" in text
    del site.read[:]
    text, ok = site("web_read", urls=[SITE + "/orders?state=open"], all_pages=True)
    assert ok and "['Code', 'State']" in text and len(text) < 2500, text
    numbers = {parse_qs(urlsplit(p).query).get("p", ["1"])[0] for p in site.read}
    assert numbers == {str(n) for n in range(1, 25)} and len(site.read) <= 25  # page 1 has two addresses
    assert "Read 24 pages" in text and "144 table rows" in text and SITE + "/orders?state=open&p=1" not in site.web.visited
    assert not any("closed" in p or "size" in p for p in site.read)
    assert SITE + "/order?id=1203" in site.web.links and SITE + "/orders?state=open&p=12" in site.web.visited


def test_pages_that_fail_are_named(site, monkeypatch):
    fixture = globals()["site"]
    fixture.broken = "2"
    text, ok = site("web_read", urls=[SITE + "/orders?state=open"], all_pages=True)
    fixture.broken = ""
    assert ok and "Not read: " + SITE + "/orders?state=open&p=2" in text
    assert SITE + "/orders?state=open&p=3" in site.web.visited  # reached from the other end


def test_arguments(site):
    shop = site
    for args in ({"urls": [SITE + "/list", SITE + "/orders?state=open"]}, {"urls": [SITE + "/list"], "follow": "/order"}):
        with pytest.raises(ValueError, match="exactly one url"):
            shop("web_read", all_pages=True, **args)


def test_what_belongs_to_a_list():
    base = "http://s/x?m=stock"
    assert list_pages(base, [base + "&p=2", base + "&p=9", "http://s/x?m=other&p=2", "http://s/y?m=stock&p=2", base + "&q=a",
                             "http://s/x?m=7"]) == {base + "&p=2": 2, base + "&p=9": 9}
    assert list_pages("http://s/item?id=A1", ["http://s/item?id=7"]) == {}
