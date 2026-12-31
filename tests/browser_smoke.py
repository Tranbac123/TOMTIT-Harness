"""The browser tool against a synthetic site, with the browser of the official task image and no network.
Run by tests/browser_smoke.sh inside the image. No competition data."""

import asyncio
import json
import shutil
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace as NS
from urllib.parse import parse_qs

from tomtit.tools import Contract, dispatch, page_action, prepare, web_action

SITE = "http://shop.local:8080"
APP = r"""
const app = document.getElementById('app'), api = (p, o) => fetch('/api' + p, o).then(async r => ({ok: r.ok, data: await r.json()}));
let rows = [], timer;
async function list(q = '', from = 0) {
  if (!from) { rows = []; app.innerHTML = `<nav><a href="#/items">Items</a><a href="#/grid">Grid</a><a href="http://other.local/x">Out</a></nav>
    <button id=new>+ New</button><input type=search aria-label=Find><span id=n></span><table><thead><tr><th>Code<th>Name</thead><tbody></tbody></table>
    <button id=more hidden>Load more</button><p style="display:none">SECRET NOTE</p><i aria-hidden=true>ICON</i>`;
    app.querySelector('[type=search]').oninput = e => { clearTimeout(timer); timer = setTimeout(async () => {
      const r = await api('/items?q=' + e.target.value); rows = []; draw(r.data); }, 300); };
    app.querySelector('#more').onclick = async () => draw((await api('/items?from=' + rows.length)).data);
    app.querySelector('#new').onclick = create; }
  draw((await api('/items?from=' + from)).data);
}
function draw(d) { rows.push(...d.rows); app.querySelector('tbody').innerHTML = rows.map(r => `<tr><td><a href="#/items/${r.code}">${r.code}</a><td>${r.name}`).join('');
  app.querySelector('#n').textContent = `Showing ${rows.length} of ${d.total}`; app.querySelector('#more').hidden = rows.length >= d.total; }
function create() { const d = document.createElement('div'); d.setAttribute('role', 'dialog');
  d.style = 'position:fixed;inset:0;background:#fff';
  d.innerHTML = `<h2>New item</h2><label>Name <input id=name></label><label>Reason <select id=why><option value="">- choose -<option value=r1>Broken<option value=r2>Lost</select></label>
    <label>Day <input type=date id=day></label><button id=save>Save</button><p id=msg></p>`;
  document.body.append(d);
  d.querySelector('#save').onclick = async () => { const body = JSON.stringify({name: d.querySelector('#name').value, why: d.querySelector('#why').value, day: d.querySelector('#day').value});
    const r = await api('/items', {method: 'POST', body}); d.querySelector('#msg').textContent = r.ok ? 'Saved ' + r.data.code : 'Error: ' + r.data.error; }; }
async function detail(code) { const r = await api('/items/' + code);
  app.innerHTML = `<h1>${code}</h1><p>State: ${r.data.state}</p><a href="/files/${code}.txt#view" target=_blank>${code}.txt</a>
    <button id=file>Open file</button><button id=lock>Lock</button><button id=free>Unlock</button><button disabled>Void</button>`;
  app.querySelector('#file').onclick = () => window.open('/files/' + code + '.txt');
  app.querySelector('#free').onclick = async () => { await api('/items/' + code, {method: 'PUT', body: '{"state":"open"}'}); detail(code); };
  app.querySelector('#lock').onclick = async () => { if (confirm('Lock ' + code + '?')) { await api('/items/' + code, {method: 'PUT', body: '{"state":"locked"}'}); detail(code); } }; }
function grid() { app.innerHTML = `<table><tr><td>A1</td><td tabindex=0 id=c>10</td></tr></table><button id=s>Save</button>`;
  const c = app.querySelector('#c'); c.ondblclick = () => { c.innerHTML = '<input value="' + c.textContent + '">'; const i = c.firstChild; i.focus();
    i.onblur = () => { c.textContent = i.value; }; };
  app.querySelector('#s').onclick = () => api('/grid', {method: 'POST', body: c.textContent}); }
function route() { const h = location.hash; h.startsWith('#/items/') ? detail(h.slice(8)) : h === '#/grid' ? grid() : list(); }
addEventListener('hashchange', route); route(); fetch('http://other.local/track').catch(() => {}); fetch('/api/ping', {method: 'POST', body: 'x'}).catch(() => {});
"""


class Shop(BaseHTTPRequestHandler):
    items = {f"I-{n:03}": {"name": f"Item {n}", "state": "open"} for n in range(60)}
    writes, hosts, orders = [], set(), []
    trouble = []  # for the next writes: carried out or not, status, text

    def send(self, body, kind="application/json", status=200):
        body = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self.hosts.add(self.headers["Host"])
        path, _, query = self.path.partition("?")
        if self.headers["Cookie"] != "session=synthetic-value":
            return self.send({"error": "login"}, status=401)
        if path in ("/", "/app.js"):
            return self.send(b"<!doctype html><title>Shop</title><div id=app>Loading</div><script src=/app.js></script>" if path == "/"
                             else APP.encode(), "text/html" if path == "/" else "text/javascript")
        if path == "/plain":
            return self.send(b"<a href=/plain?x=1>Next</a><form><input name=q placeholder=Filter><button>Apply</button></form>" + query.encode(), "text/html")
        if path == "/order":
            return self.send(f"<p>Orders: {len(self.orders)}</p><table>{''.join(self.rows())}</table><form method=post action=/order><input type=hidden name=csrf value={time.time()}>"
                             "<input name=what placeholder=What><input name=count value=1><button>Send order</button></form>".encode(), "text/html")
        if path.startswith("/files/"):
            return self.send(b"Attachment of " + path.encode(), "text/plain")
        if path == "/api/items":
            time.sleep(0.4)  # after the page itself is loaded
            key, _, value = query.partition("=")
            rows = [{"code": c, **v} for c, v in self.items.items() if key != "q" or value in c]
            start = int(value) if key == "from" else 0
            return self.send({"rows": rows[start:start + 25], "total": len(rows)})
        self.send(self.items[path.rsplit("/", 1)[-1]])

    def rows(self):
        for order in map(parse_qs, self.orders):
            yield f"<tr><td>{order['what'][0]}</td><td>{order.get('count', [''])[0]}</td></tr>"

    def write(self):
        body = self.rfile.read(int(self.headers["Content-Length"])).decode()
        self.writes.append((self.command, self.path, body))
        if self.trouble and "ping" not in self.path:
            done, status, text = self.trouble.pop(0)
            if done:
                self.items[self.path.rsplit("/", 1)[-1]].update(json.loads(body))
            return self.send(text.encode(), "text/plain; charset=utf-8", status)
        if self.path == "/api/items":
            data = json.loads(body)
            if not data["why"]:
                return self.send({"error": "Reason is missing"}, status=422)
            code = f"I-{len(self.items):03}"
            self.items[code] = {"name": data["name"], "state": "open"}
            return self.send({"code": code})
        if self.path == "/order":
            self.orders.append(body)
            return self.send(b"<p>Ordered</p>", "text/html")
        if self.command == "PUT":
            self.items[self.path.rsplit("/", 1)[-1]].update(json.loads(body))
        self.send({})

    do_POST = do_PUT = write

    def log_message(self, *args):
        pass


class Task:
    async def exec(self, command, cwd=None, timeout_sec=None, **kwargs):
        p = await asyncio.create_subprocess_exec("sh", "-c", command, cwd=cwd, stdout=-1, stderr=asyncio.subprocess.STDOUT)
        out, _ = await asyncio.wait_for(p.communicate(), timeout_sec)
        return NS(return_code=p.returncode, stdout=out.decode(), stderr=None)

    async def upload_dir(self, source, target):
        shutil.copytree(source, target, dirs_exist_ok=True)


def number(text, words):
    """Number of the one control that contains these words."""
    found = [part.split(" ", 1)[0] for part in text.split("[")[1:] if words in part.split("]")[0] and part[0].isdigit()]
    assert len(found) == 1, (words, found, text)
    return int(found[0])


def names(contract):
    return [t["function"]["name"] for t in contract.tools()]


async def main():
    server = ThreadingHTTPServer(("127.0.0.1", 8080), Shop)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    Path("/app/output").mkdir(parents=True, exist_ok=True)
    Path("/app/.session").write_text("session=synthetic-value")
    env = Task()

    async def start(words):
        contract = await prepare(env, Contract.parse(f"{words} {SITE}/ with /app/.session and write /app/output/a.json"), time.monotonic() + 60)
        async def act(name, **args):
            tool = page_action if name == "web_page" else web_action
            began = time.monotonic()
            answer = await tool(NS(function=NS(name=name, arguments=json.dumps(args))), env, contract.web, time.monotonic() + 60)
            print(f"  {name} {time.monotonic() - began:.1f}s")
            return answer
        return contract, contract.web, act

    async def refused(step, words):
        try:
            text, ok = await step
        except ValueError as error:
            text, ok = str(error), False
        assert not ok and words in text, text
        return text

    # Read only: the page is shown, and nothing can be changed.
    contract, web, act = await start("Chỉ đọc")
    assert "web_page" not in names(contract)
    text, ok = await act("web_read", urls=[SITE + "/"])
    assert ok and "web_page" in names(contract) and "Showing 25 of 60" in text and SITE + "/#/items/I-003" in text, text
    assert "SECRET" not in text and "ICON" not in text and "other.local" not in text.replace("Out [http://other.local/x]", ""), text
    assert not any("other.local" in link for link in web.links)
    text, _ = await act("web_page", url=SITE + "/#/grid")
    text, _ = await act("web_page", actions=[{"do": "click", "control": number(text, "Save")}])
    assert "blocked" in text and web.changed == 0 and not Shop.writes, text

    # Lists: search and load more, then details in a batch, tables for scripts.
    contract, web, act = await start("Hãy xử lý")
    text, _ = await act("web_read", urls=[SITE + "/"])
    await refused(act("web_page", url=SITE + "/#/admin"), "did not appear as a link")
    await refused(act("web_page", actions=[{"do": "click", "control": 99}]), "not on the page any more")
    text, _ = await act("web_page", actions=[{"do": "fill", "control": number(text, "Find"), "text": "I-05"}])
    assert "Showing 10 of 10" in text and "I-051" in text and "I-003" not in text, text
    text, _ = await act("web_read", urls=[SITE + "/"])
    text, _ = await act("web_page", actions=[{"do": "click", "control": number(text, "Load more"), "times": 20}])
    assert "Showing 60 of 60" in text and "Load more" not in text, text
    code = f"print(len(web_pages['{SITE}/']['tables'][0]))"
    text, ok = await dispatch(NS(function=NS(name="run_shell", arguments=json.dumps({"command": code}))), env, contract, time.monotonic() + 20)
    assert ok and "61" in text, text
    text, ok = await act("web_read", urls=[SITE + "/"], follow="#/items/")
    assert ok and "State: open" in text and "I-003" in text, text
    await refused(act("web_page", actions=[{"do": "click", "control": 1}]), "Open the page first")

    # A form in a dialog: refused by the site, corrected, saved once.
    text, _ = await act("web_read", urls=[SITE + "/"])
    text, _ = await act("web_page", actions=[{"do": "click", "control": number(text, "+ New")}])
    assert text.index("OPEN DIALOG") < text.index("New item") < text.index("BEHIND THE DIALOG"), text
    name, why, day, save = (number(text.split("BEHIND")[0], w) for w in ("Name", "Reason", "Day", "Save"))
    text, _ = await act("web_page", actions=[{"do": "fill", "control": name, "text": "Lamp é"}, {"do": "click", "control": save}])
    assert "refused by the site (422)" in text and "Reason is missing" in text and web.changed == 0, text
    await refused(act("web_page", actions=[{"do": "select", "control": why, "text": "Stolen"}]), "Broken | Lost")
    await refused(act("web_page", actions=[{"do": "fill", "control": day, "text": "31/12/2026"}]), "YYYY-MM-DD")
    fill = [{"do": "select", "control": why, "text": "Lost"}, {"do": "fill", "control": day, "text": "2026-12-31"}]
    text, ok = await act("web_page", actions=[*fill, {"do": "click", "control": save}])
    assert ok and "Sent: POST /api/items accepted (200)" in text and "Saved I-060" in text and web.changed == 1, text
    text, ok = await act("web_page", actions=[{"do": "click", "control": save}])
    assert "already sent with web_page and accepted" in text and web.changed == 0, text
    assert [json.loads(b)["day"] for m, p, b in Shop.writes] == ["", "2026-12-31"]

    # A question in a dialog box, a new tab, and a file with a fragment in its link.
    text, ok = await act("web_read", urls=[SITE + "/#/items/I-003"])
    lock = number(text, "Lock")
    text, _ = await act("web_page", actions=[{"do": "click", "control": lock}])
    assert "Lock I-003?" in text and "declined" in text and "State: open" in text, text
    text, _ = await act("web_page", actions=[{"do": "click", "control": lock, "confirm": True}])
    assert "State: locked" in text and web.changed == 1, text
    await refused(act("web_page", actions=[{"do": "click", "control": number(text, "Void")}]), "disabled")
    text, _ = await act("web_page", actions=[{"do": "click", "control": number(text, "Open file")}])
    assert f"new tab was opened with {SITE}/files/I-003.txt" in text, text
    text, ok = await act("web_read", urls=[SITE + "/files/I-003.txt#view"])
    assert ok and "Attachment of" in text and "/tmp/tomtit-files/I-003.txt" in text, text

    # A cell that becomes a field on a double click.
    text, _ = await act("web_page", url=SITE + "/#/grid")
    text, _ = await act("web_page", actions=[{"do": "fill", "control": number(text, "10"), "text": "12"}, {"do": "click", "control": number(text, "Save")}])
    assert Shop.writes[-1] == ("POST", "/api/grid", "12"), (text, Shop.writes[-1])

    # A page without scripts that has a filter outside a POST form.
    web.links.add(SITE + "/plain")
    text, _ = await act("web_read", urls=[SITE + "/plain"])
    assert "web_page can use them" in text, text
    text, _ = await act("web_page", url=SITE + "/plain")
    text, _ = await act("web_page", actions=[{"do": "fill", "control": number(text, "Filter"), "text": "abc"}, {"do": "click", "control": number(text, "Apply")}])
    assert text.rstrip().endswith("q=abc"), text

    # One form through both tools: whatever one has sent, the other does not send again, not even in a new browser process.
    web.links.add(SITE + "/order")
    async def order(what):
        text, _ = await act("web_page", url=SITE + "/order")
        return await act("web_page", actions=[{"do": "fill", "control": number(text, "What"), "text": what},
                                              {"do": "click", "control": number(text, "Send order")}])
    await act("web_read", urls=[SITE + "/order"])
    form = next(i for i, f in enumerate(web.forms, 1) if f[2].endswith("/order"))
    assert (await act("web_submit", form=form, fields={"what": "Lamp"}))[1]
    text, _ = await order("Lamp ")
    assert "already sent with web_submit and accepted" in text and web.changed == 0 and len(Shop.orders) == 1, text
    text, ok = await order("Desk")
    assert ok and web.changed == 1 and len(Shop.orders) == 2, text
    await refused(act("web_submit", form=form, fields={"what": " Desk"}), "already sent with web_page")
    Path("/tmp/tomtit-browser/socket").rename("/tmp/tomtit-browser/old-socket")  # the next step starts a new browser
    text, _ = await order("Desk")
    assert "already sent with web_page" in text and len(Shop.orders) == 2, text

    # The site says that nothing was saved: once more after a new look at the page, and never a third time.
    said, n = "Hệ thống bận. Đơn chưa được lưu.", len(Shop.orders)
    Shop.trouble = [(False, 503, said)]
    text, _ = await order("Bookshelf")
    assert "said that it was not saved (503): Hệ thống bận" in text and web.outcomes[-1] == "failed", text
    text, ok = await order("Bookshelf")  # order() opens the page again first
    assert ok and len(Shop.orders) == n + 1 and web.outcomes[-1] == "accepted", text
    text, _ = await order("Bookshelf")
    assert "already sent" in text and len(Shop.orders) == n + 1, text
    Shop.trouble = [(False, 503, said), (False, 503, said)]
    for words in ("said that it was not saved", "said that it was not saved", "was sent once more already"):
        text, _ = await order("Wardrobe")
        assert words in text, text
    assert not Shop.trouble and len(Shop.orders) == n + 1

    # An unclear error: a missing record changes nothing, and a record that appears later settles it.
    Shop.trouble = [(False, 500, "Unknown whether it was saved")]
    text, ok = await order("Long table")
    assert not ok and "its outcome is unknown (500): Unknown whether" in text and web.unresolved == 1, text
    for _ in range(2):
        text, _ = await order("Long table")
        assert "outcome is unknown" in text and len(Shop.orders) == n + 1, text
    Shop.orders.append("what=Long+table&count=1")
    text, _ = await act("web_page", url=SITE + "/order")
    assert "was saved: its values are in a new row" in text and web.unresolved == 0, text
    text, _ = await order("Long table")
    assert "already sent with web_page and accepted" in text and len(Shop.orders) == n + 2, text

    # PUT promises nothing about what the site does on each request: an unclear one is never sent again.
    async def lock(code):
        web.links.add(f"{SITE}/#/items/{code}")
        text, _ = await act("web_page", url=f"{SITE}/#/items/{code}")
        return await act("web_page", actions=[{"do": "click", "control": number(text, "Lock"), "confirm": True}])
    Shop.trouble = [(False, 500, "Error")]
    assert not (await lock("I-007"))[1] and web.unresolved == 1
    for _ in range(2):
        text, _ = await lock("I-007")
        assert "was blocked" in text and "State: open" in text and web.unresolved == 1, text
    assert sum(w[1] == "/api/items/I-007" for w in Shop.writes) == 1
    text, ok = await act("web_page", actions=[{"do": "click", "control": number(text, "Unlock")}])
    assert ok and web.outcomes[-1] == "accepted", text
    assert "was blocked" in (await lock("I-007"))[0]  # another accepted value does not settle the unclear one
    assert sum(w[1] == "/api/items/I-007" for w in Shop.writes) == 2
    Shop.trouble = [(False, 503, said)]  # the site says it was not saved
    await lock("I-008")
    text, ok = await lock("I-008")
    assert ok and "State: locked" in text and sum(w[1] == "/api/items/I-008" for w in Shop.writes) == 2, text

    assert Shop.hosts == {"shop.local:8080"} and not any("ping" in p for _, p, _ in Shop.writes), (Shop.hosts, Shop.writes)
    assert "synthetic-value" not in Path("/tmp/tomtit-pages.json").read_text()
    screen = Contract.parse("Dùng màn hình DISPLAY=:1 với xdotool, trình duyệt đang mở")
    assert screen.web is None and "web_page" not in names(screen)
    print("OK")


asyncio.run(main())
