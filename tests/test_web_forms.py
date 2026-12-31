"""Attachments, confirmation pages and forms against a real local server with synthetic pages."""

import asyncio
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from urllib.parse import parse_qs, urlsplit

import openpyxl
import pytest
from PIL import Image
from test_tomtit import Fixture, call

from tomtit.tools import Contract, dispatch, view_image, web_action


class Shop(BaseHTTPRequestHandler):
    """Prices change in two steps. The second page only exists as the answer to the first submission."""
    prices, tokens, posts, files = {}, set(), [], {}

    def answer(self, body, kind="text/html; charset=utf-8", **headers):
        self.send_response(200)
        for name, value in {"Content-Type": kind, "Content-Length": str(len(body)), **headers}.items():
            self.send_header(name.replace("_", "-"), value)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        parts, query = urlsplit(self.path), parse_qs(urlsplit(self.path).query)
        if parts.path == "/item":
            item = query["id"][0]
            return self.answer(f"""<h1>{item}: {self.prices[item]}</h1><form method=post action=/price>
                <input type=hidden name=id value={item}><input name=price></form>""".encode())
        if parts.path == "/list":
            links = "".join(f"<a href='/item?id={i}'>{i}</a>" for i in self.prices)
            links += "".join(f"<a href='{path}'>file</a>" for path in self.files)
            return self.answer(f"""{links}<form method=post action=/decide><input type=hidden name=id value=7>
                <button name=act value=approve>Yes</button><button name=act value=reject>No</button></form>""".encode())
        if self.path in self.files:
            body, kind, headers = self.files[self.path]
            return self.answer(body, kind, **headers)
        self.send_error(405)

    def do_POST(self):
        data = {k: v[0] for k, v in parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode()).items()}
        self.posts.append((self.path, data))
        if self.path == "/price" and "token" not in data:
            token = f"t{len(self.posts)}"
            self.tokens.add(token)
            return self.answer(f"""<p>Change {data['id']} to {data['price']}?</p><form method=post action=/price>
                <input type=hidden name=id value={data['id']}><input type=hidden name=price value={data['price']}>
                <input type=hidden name=token value={token}><button>Confirm</button></form>""".encode())
        if self.path == "/price" and data["token"] in self.tokens:
            self.tokens.remove(data["token"])
            self.prices[data["id"]] = data["price"]
        # Saved. The page still has a form with only a button, which is no confirmation.
        self.answer(b"<p>Saved</p><form method=post action=/lock><input type=hidden name=id value=1><button>Lock</button></form>")

    def log_message(self, *args):
        pass


class Local(Fixture):
    """Runs the tools with the site address replaced by the local server."""

    def __init__(self, root, port):
        super().__init__(root)
        self.port = port
        (root / ".session").write_text("session=synthetic-value")

    async def exec(self, command, cwd, timeout_sec):
        for name in ("pages.json", "posted", "files", "sent"):
            command = command.replace(f"/tmp/tomtit-{name}", str(self.root / f"tt-{name}"))
        result = await super().exec(command.replace("shop.local:8080", f"127.0.0.1:{self.port}"), cwd, timeout_sec)
        result.stdout = result.stdout.replace(f"127.0.0.1:{self.port}", "shop.local:8080").replace(
            str(self.root / "tt-files"), "/tmp/tomtit-files")
        return result


SITE = "http://shop.local:8080"


@pytest.fixture
def shop(tmp_path):
    Shop.prices, Shop.tokens, Shop.posts, Shop.files = {"A": "1", "B": "1"}, set(), [], {}
    server = ThreadingHTTPServer(("127.0.0.1", 0), Shop)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    contract = Contract.parse(f"Hãy xử lý {SITE}/list with /app/.session and write /app/output/report.json")
    env = Local(tmp_path, server.server_port)
    (tmp_path / "output").mkdir()
    def act(name, **args):
        return asyncio.run(web_action(call(name, **args), env, contract.web, time.monotonic() + 30))
    act.env, act.contract, act.web = env, contract, contract.web
    yield act
    server.shutdown()


def test_confirmation_page_is_submitted_from_the_answer(shop):
    shop("web_read", urls=[SITE + "/list"])
    for n, item in enumerate("AB"):  # the second record has a confirmation with the same address and no fields
        shop("web_read", urls=[f"{SITE}/item?id={item}"])
        form = len(shop.web.forms)
        text, ok = shop("web_submit", form=form, fields={"price": "250"})
        assert ok and shop.web.pending == form + 1 and f"form {form + 1} to confirm" in text
        assert Shop.prices[item] == "1" and "token" not in text
        text, ok = shop("web_submit", form=form + 1, fields={})
        assert ok and Shop.prices[item] == "250" and not shop.web.pending and "to confirm" not in text
        with pytest.raises(ValueError, match="already sent"):
            shop("web_submit", form=form + 1, fields={})
    assert len(Shop.posts) == 4


def test_scripts_cannot_read_hidden_fields_of_an_answer(shop, tmp_path):
    shop("web_read", urls=[SITE + "/list"])
    shop("web_read", urls=[SITE + "/item?id=A"])
    shop("web_submit", form=2, fields={"price": "250"})
    stored, = (tmp_path / "tt-posted").iterdir()
    assert b"token" in stored.read_bytes()
    script = call("run_shell", command=f"print(open('{stored}').read())")
    text, ok = asyncio.run(dispatch(script, shop.env, shop.contract, time.monotonic() + 20))
    assert not ok and "outside task contract" in text and "token" not in text


def test_buttons_with_one_name_are_all_shown(shop):
    text, _ = shop("web_read", urls=[SITE + "/list"])
    assert "{'act': ['approve', 'reject']}" in text
    shop("web_submit", form=1, fields={"act": "reject"})
    assert Shop.posts == [("/decide", {"id": "7", "act": "reject"})]
    with pytest.raises(ValueError, match="No form 0. Forms seen so far: 1 on .* with act"):
        shop("web_submit", form=0, fields={})


def test_forms_are_part_of_the_cached_pages(shop):
    shop("web_read", urls=[SITE + "/list"])
    script = call("run_shell", command="for p in web_pages.values(): print(p['forms'])")
    text, ok = asyncio.run(dispatch(script, shop.env, shop.contract, time.monotonic() + 20))
    assert ok and "/decide" in text and "approve" in text and "hidden" not in text


def test_attachments_keep_name_type_and_bytes(shop, tmp_path):
    def file(make):
        buf = BytesIO()
        make(buf)
        return buf.getvalue()
    book = openpyxl.Workbook()
    book.active["A1"] = 5
    xlsx, png = file(book.save), file(lambda b: Image.new("RGB", (20, 20)).save(b, "PNG"))
    plain, raw = "text/plain", "application/octet-stream"
    Shop.files = {"/get?name=DN-1.xlsx": (xlsx, raw, {}), "/get?name=DN-2.xlsx": (xlsx + b"\0", raw, {}),
                  "/d/8": (png, raw, {}), "/d/9": (xlsx, raw, {}), "/d/10": (b"a,b\n", "text/csv", {}),
                  "/d/11": (b"x", plain, {"Content_Disposition": 'attachment; filename="note v2.txt"'}),
                  "/dir/old.bin.csv": (b"\xff\xfe1", raw, {})}
    shop("web_read", urls=[SITE + "/list"])
    text, _ = shop("web_read", urls=[SITE + p for p in Shop.files])
    assert "note_v2.txt (named note v2.txt on the site)" in text
    saved = {p: shop.web.files[SITE + p].rsplit("/", 1)[-1] for p in Shop.files}
    assert saved == {"/get?name=DN-1.xlsx": "DN-1.xlsx", "/get?name=DN-2.xlsx": "DN-2.xlsx", "/d/8": "8.png",
                     "/d/9": "9.xlsx", "/d/10": "10.csv", "/d/11": "note_v2.txt", "/dir/old.bin.csv": "old.bin.csv"}
    for path, name in saved.items():
        assert (tmp_path / "tt-files" / name).read_bytes() == Shop.files[path][0]
    from tomtit.tools import observed_attachment
    assert observed_attachment(shop.contract, "/app/files/DN-2.xlsx") == SITE + "/get?name=DN-2.xlsx"


def test_linked_files_are_named_until_they_are_opened(shop):
    Shop.files = {"/d/list.csv": (b"a,b\n", "text/csv", {}), "/get?name=DN-1.pdf": (b"x", "text/plain", {})}
    text, _ = shop("web_read", urls=[SITE + "/list"])
    assert f"not opened yet, read them with web_read if the task needs them: {SITE}/d/list.csv {SITE}/get?name=DN-1.pdf]" in text
    shop("web_read", urls=[SITE + "/d/list.csv"])
    text, _ = shop("web_read", urls=[SITE + "/list", SITE + "/item?id=A"])
    assert f"needs them: {SITE}/get?name=DN-1.pdf]" in text


def test_reading_the_session_file_points_to_the_right_tool(shop):
    script = call("run_shell", command="print(open('/app/.session').read())")
    text, ok = asyncio.run(dispatch(script, shop.env, shop.contract, time.monotonic() + 20))
    assert not ok and "web_read opens the pages" in text and f"starting at {SITE}/list" in text and "synthetic" not in text
