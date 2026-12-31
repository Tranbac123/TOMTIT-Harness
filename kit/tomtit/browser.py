"""Pages of the task site that need JavaScript, shown by the browser that is installed in the task container.

Only for tasks that give a web session. Screen tasks never get this tool. The model sees what a visitor sees: the
visible text with numbered controls. The browser stays on the task site, and every request that changes something is
checked before it is sent, sent once, and reported.
"""

import json
import time

from .ledger import LEDGER

ACTIONS = 8
SITE_PAGE = {"type": "function", "function": {
    "name": "web_page",
    "description": "Use a page of the task site in a browser, for pages that need JavaScript or have controls outside a POST "
                   "form. Opens url if given, performs the actions in order and returns the visible text with numbered "
                   "controls, such as [7 button \"Save\"]. Numbers belong to the last page shown.",
    "parameters": {"type": "object", "properties": {
        "url": {"type": "string", "description": "Page to open first, seen as a link before. Omit it to stay on the current page."},
        "actions": {"type": "array", "maxItems": ACTIONS, "items": {"type": "object", "properties": {
            "do": {"type": "string", "enum": ["click", "fill", "select", "press"]},
            "control": {"type": "integer", "description": "Number of the control on the last page shown."},
            "text": {"type": "string", "description": "fill: the whole new value. select: the option as shown. "
                                                      "press: a key such as Enter or Control+s."},
            "times": {"type": "integer", "description": "click only: repeat while the control is there, for \"load more\"."},
            "confirm": {"type": "boolean", "description": "Accept a question the site asks in a dialog box after this "
                                                          "action. Without it the question is declined and reported."}},
            "required": ["do", "control"]}},
        "repeat": {"type": "string", "description": "Only if the task asks for the very same change several times: the exact "
                                                    "words of the task that say so."}},
        "additionalProperties": False},
}}
HINT = """
Some pages of this site need a browser. For them use web_page: it shows the page with numbered controls and can click,
fill and select. Search fields and "load more" buttons find records that a list does not show at first. After a click
that saves, check the requests it reports and open the record again to confirm it. Never repeat a save that was accepted."""

# Text of the visible page. Controls are numbered in the order they appear and kept for the next actions.
_SHOW = """() => {
  const els = [], links = [], tables = [], controls = [];
  const SKIP = new Set(['SCRIPT','STYLE','NOSCRIPT','TEMPLATE','SVG','CANVAS','IFRAME']);
  const ROLES = new Set(['button','option','tab','checkbox','menuitem','combobox','radio','switch','textbox','spinbutton','searchbox','gridcell']);
  const clean = s => (s || '').replace(/\\s+/g, ' ').trim();
  const seen = e => e.checkVisibility({visibilityProperty: true, contentVisibilityAuto: true});
  const label = e => {
    const by = (e.getAttribute('aria-labelledby') || '').split(' ').map(i => i && document.getElementById(i)).filter(Boolean);
    let text = e.getAttribute('aria-label') || by.map(x => x.innerText).join(' ');
    if (!text && e.labels && e.labels.length) {
      const copy = e.labels[0].cloneNode(true);
      copy.querySelectorAll('select,textarea,input').forEach(x => x.remove());
      text = copy.textContent;
    }
    return clean(text || e.getAttribute('placeholder') || e.getAttribute('title') || e.getAttribute('name') || '').slice(0, 80);
  };
  const add = (e, words) => {
    els.push(e);
    const line = '[' + els.length + ' ' + words + (e.disabled || e.getAttribute('aria-disabled') === 'true' ? ' (disabled)' : '') + ']';
    controls.push(line);
    return ' ' + line + ' ';
  };
  const q = s => JSON.stringify(clean(s).slice(0, 200));
  const control = e => {
    const tag = e.tagName, type = (e.type || '').toLowerCase(), role = e.getAttribute('role');
    if (tag === 'SELECT') {
      const now = e.selectedOptions.length ? e.selectedOptions[0].text : '';
      const all = [...e.options].map(o => clean(o.text));
      return add(e, 'choice ' + q(label(e)) + ' = ' + q(now) + ' of ' + all.slice(0, 40).join(' | ') + (all.length > 40 ? ' | ...' : ''));
    }
    if (tag === 'TEXTAREA' || (tag === 'INPUT' && !['button','submit','reset','image','checkbox','radio','file','password','hidden'].includes(type)))
      return add(e, (type && type !== 'text' && tag === 'INPUT' ? type + ' ' : '') + 'field ' + q(label(e)) + ' = ' + q(e.value) + (e.readOnly ? ' (read only)' : ''));
    if (tag === 'INPUT' && (type === 'checkbox' || type === 'radio')) return add(e, type + ' ' + q(label(e)) + (e.checked ? ' on' : ' off'));
    if (tag === 'INPUT' && ['button','submit','reset','image'].includes(type)) return add(e, 'button ' + q(e.value || label(e)));
    if (tag === 'INPUT') return '';
    if (tag === 'BUTTON' || tag === 'SUMMARY') return add(e, 'button ' + q(e.innerText || label(e)));
    if (e.isContentEditable && !(e.parentElement && e.parentElement.isContentEditable)) return add(e, 'field ' + q(label(e)) + ' = ' + q(e.innerText));
    if (tag === 'A' && !e.getAttribute('href') || ROLES.has(role) || e.hasAttribute('onclick')
        || (tag !== 'A' && e.hasAttribute('tabindex') && e.tabIndex >= 0 && !e.querySelector('a,button,input,select,textarea,[tabindex]')))
      return add(e, (role || 'button') + ' ' + q(e.innerText || label(e)) + (e.getAttribute('aria-checked') === 'true' || e.getAttribute('aria-selected') === 'true' ? ' on' : ''));
    return null;
  };
  const walk = node => {
    if (node.nodeType === 3) return node.nodeValue.replace(/\\s+/g, ' ');
    if (node.nodeType !== 1 || SKIP.has(node.tagName.toUpperCase()) || node.getAttribute('aria-hidden') === 'true') return '';
    if (node.tagName === 'BR') return '\\n';
    if (!seen(node)) return '';
    const own = control(node);
    if (own !== null) return own;
    const inner = [...(node.shadowRoot || node).childNodes].map(walk).join('');
    if (node.tagName === 'A') {
      links.push(node.href);
      return inner + ' [' + node.href + '] ';
    }
    if (node.tagName === 'TD' || node.tagName === 'TH') return clean(inner) + ' | ';
    const show = getComputedStyle(node).display;
    return show.startsWith('inline') || show === 'contents' ? inner + (show === 'inline' ? '' : ' ') : '\\n' + inner + '\\n';
  };
  // An open dialog comes first, because it covers the rest.
  const boxes = [...document.querySelectorAll('dialog[open],[role=dialog],[role=alertdialog],[aria-modal=true]')].filter(seen)
    .filter((e, i, all) => !all.some(o => o !== e && o.contains(e)));
  const front = boxes.map(walk).join('\\n');
  const hidden = boxes.map(e => [e, e.getAttribute('aria-hidden')]);
  boxes.forEach(e => e.setAttribute('aria-hidden', 'true'));
  const back = document.body ? walk(document.body) : '';
  hidden.forEach(([e, v]) => v === null ? e.removeAttribute('aria-hidden') : e.setAttribute('aria-hidden', v));
  for (const t of document.querySelectorAll('table')) if (seen(t))
    tables.push([...t.rows].filter(seen).map(r => [...r.cells].map(c => {
      const f = c.querySelector('input,select,textarea');
      return clean(c.innerText) || (f ? f.value : '');
    })));
  window.__tomtit = els;
  const tidy = s => s.split('\\n').map(clean).filter(Boolean).join('\\n');
  return {url: location.href, title: document.title, links, tables, controls,
          text: (front ? 'OPEN DIALOG:\\n' + tidy(front) + '\\nBEHIND THE DIALOG:\\n' : '') + tidy(back)};
}"""

# Lives in the task container until the task ends. Commands come from the harness through a socket.
_SERVER = LEDGER + """
import socket, sys
from playwright.sync_api import sync_playwright, Error
SHOW = sys.argv[1]
base = Path('/tmp/tomtit-browser')
session = Path('/app/.session').read_text().strip().partition('=')[2]
FORM = 'The field did not take this text. A date field needs YYYY-MM-DD, a time field HH:MM.'
class Refused(Exception):
    pass
class Site:
    def __init__(self, play, origin):
        self.origin, self.writable, self.outcomes, self.notes, self.changes, self.repeat = origin, False, [], [], [], 0
        self.waiting, self.agree, self.extra, self.uncertain, self.active = set(), False, [], False, False
        self.reread, self.found, self.tables = False, [], {}
        self.context = play.chromium.launch().new_context(accept_downloads=True, viewport={'width': 1400, 'height': 1000})
        self.context.set_default_timeout(4000)
        self.context.add_cookies([{'name': 'session', 'value': session, 'url': origin}])
        self.context.route('**/*', self.check)
        self.page = self.context.new_page()
        self.context.on('page', self.popup)
        self.page.on('dialog', self.dialog)
        self.page.on('download', self.download)
        self.context.on('request', lambda r: self.waiting.add(r))
        self.context.on('requestfinished', self.done)
        self.context.on('requestfailed', self.failed)
    def allowed(self, address):
        return url.urlsplit(address)[:2] == url.urlsplit(self.origin)[:2]
    def check(self, route, request):
        if request.url.startswith(('data:', 'blob:')):
            return route.continue_()
        if not self.allowed(request.url):
            return route.abort()
        if request.method not in ('GET', 'HEAD', 'OPTIONS'):
            name = request.method + ' ' + url.urlsplit(request.url).path
            key = self.key(request)
            if not self.writable:
                self.notes.append(name + ' was blocked: this task does not allow changes on the site')
                return route.abort()
            if not self.active:
                self.notes.append(name + ' was blocked: it did not come from an action of this step')
                return route.abort()
            before, target = earlier([key]), request.method + ' ' + url.urldefrag(request.url)[0]
            pairs = self.pairs(request)
            more = resend(before) if before and self.reread else {}
            if before and not more:
                # Setting a value again is right after another value was set in between. Anything else needs the task to ask.
                other = before['outcome'] == 'accepted' and request.method in ('PUT', 'PATCH') and any(e.get('target') == target and e.get('outcome') == 'accepted'
                    and e.get('at', 0) > before.get('at', 0) for k, e in sent().items() if k != key)
                if not other and not (before['outcome'] == 'accepted' and before.get('times', 1) < self.repeat):
                    self.notes.append(name + ' was blocked: the same was already sent with ' + before.get('tool', 'a tool') + ' and '
                        + {'accepted': 'accepted', 'unknown': 'its outcome is unknown'}.get(before['outcome'], 'the site said that it was not saved. '
                           + ('It was sent once more already' if before.get('resent') else 'Open the page again before you send it once more')))
                    return route.abort()
            if not before:
                more = traces([[v] for name, v in pairs if not GUARDS.search(name)], self.tables)
            elif not more:
                more = {'rows': {}}  # sent before, so a row with its values proves nothing
            book([key], outcome='unknown', tool='web_page', target=target, at=time.time(), **more)
        route.continue_()
    def pairs(self, request):
        return pairs_of(request.headers.get('content-type', ''), request.post_data_buffer)
    def key(self, request):
        return identity(request.method, request.url, self.pairs(request))
    def done(self, request):
        self.waiting.discard(request)
        if request.method in ('GET', 'HEAD', 'OPTIONS'):
            return
        response = request.response()
        status = response.status if response else 0
        name = request.method + ' ' + url.urlsplit(request.url).path
        key = self.key(request)
        if 200 <= status < 400:
            book([key], outcome='accepted')
            self.outcomes.append('accepted')
            self.changes.append(name + ' accepted (' + str(status) + ')')
        else:
            refused = 400 <= status < 500 and status != 408  # it may be corrected or tried again
            text = ''
            try:
                text = re.sub(r'<(script|style|nav|a)\\b.*?</\\1>|<[^>]+>', ' ', response.text() if response else '', flags=re.S | re.I)
            except Error:
                pass
            outcome = 'refused' if refused else 'failed' if not_saved(status, text) else 'unknown'
            if outcome != 'unknown':
                book([key], outcome=outcome)
            self.uncertain = self.uncertain or outcome == 'unknown'
            self.outcomes.append(outcome)
            self.notes.append(name + {'refused': ' refused by the site (', 'unknown': ' failed, its outcome is unknown (',
                                      'failed': ' failed, and the site said that it was not saved ('}[outcome] + str(status) + ')'
                              + (': ' + tidy(text)[:300] if tidy(text) and outcome != 'refused' else ''))
    def failed(self, request):
        self.waiting.discard(request)
        if request.method not in ('GET', 'HEAD', 'OPTIONS') and not any('was blocked' in n for n in self.notes):
            self.uncertain = True
            self.outcomes.append('unknown')
            self.notes.append(request.method + ' ' + url.urlsplit(request.url).path + ' failed, its outcome is unknown')
    def popup(self, page):
        address = page.url
        try:
            page.wait_for_load_state('commit', timeout=1500)
            address = page.url
        except Error:
            pass
        page.close()
        if self.allowed(address):
            self.extra.append(address)
            self.notes.append('a new tab was opened with ' + address + ', read it with web_read')
    def dialog(self, box):
        self.notes.append('the site asked: ' + json.dumps(box.message[:300], ensure_ascii=False) + (' and it was accepted'
            if self.agree or box.type == 'alert' else '. It was declined. To accept it, repeat the action with confirm true'))
        box.accept() if self.agree or box.type == 'alert' else box.dismiss()
    def download(self, item):
        name = re.sub(r'[^\\w.-]', '_', item.suggested_filename).lstrip('.') or 'download'
        Path('/tmp/tomtit-files').mkdir(exist_ok=True)
        item.save_as('/tmp/tomtit-files/' + name)
        self.notes.append('a file was saved as /tmp/tomtit-files/' + name)
    def settle(self, limit=6):
        # Quiet means no open request and the same text for a moment.
        end, before, quiet = time.monotonic() + limit, None, 0
        while time.monotonic() < end and quiet < 3:
            self.page.wait_for_timeout(100)
            try:
                now = self.page.evaluate('() => document.body ? document.body.innerText.length + document.body.innerHTML.length : 0')
            except Error:  # the page is changing
                now = None
            busy = any(not r.url.startswith(('data:', 'blob:')) for r in self.waiting)
            quiet = quiet + 1 if now is not None and now == before and not busy else 0
            before = now
        if quiet < 3:
            self.waiting.clear()
    def show(self):
        for attempt in range(3):
            try:
                shown = self.page.evaluate(SHOW)
                break
            except Error:
                self.settle(2)
        else:
            raise Refused('The page could not be shown.')
        shown['links'] = [l for l in dict.fromkeys(shown['links']) if self.allowed(l)]
        return shown
    def open(self, address):
        self.page.goto('about:blank')  # otherwise a new fragment keeps old data on the page
        self.waiting.clear()
        response = self.page.goto(address, wait_until='load', timeout=12000)
        self.settle()
        if response and response.status >= 400:
            raise Refused('The site answered with ' + str(response.status) + '.')
        return self.show()
    def act(self, a):
        handle = self.page.evaluate_handle('n => (window.__tomtit || [])[n - 1]', a['control']).as_element()
        if not handle or not handle.evaluate('e => e.isConnected'):
            raise Refused('Control ' + str(a['control']) + ' is not on the page any more. Use the numbers of the page below.')
        self.agree = a.get('confirm') is True
        do = a['do']
        if do == 'click':
            for _ in range(a.get('times', 1)):
                handle.click()
                self.settle()
                try:
                    again = handle.evaluate('e => e.isConnected && e.checkVisibility() && !e.disabled')
                except Error:  # the click opened another page, so it worked
                    again = False
                if not again or time.monotonic() > self.stop:
                    break
        elif do == 'fill':
            try:
                handle.fill(a['text'])
            except Error as error:
                if 'not an <input>' not in str(error):
                    if 'Malformed' in str(error):
                        raise Refused(FORM)
                    raise
                handle.dblclick()  # a cell that becomes a field
                self.page.keyboard.press('Control+a')
                self.page.keyboard.type(a['text'])
            now = handle.evaluate("e => e.isConnected ? (e.querySelector('input,textarea') || e).value ?? e.innerText : null")
            if now is not None and a['text'].strip() and not now.strip():
                raise Refused(FORM)  # stops the step before a save
            if now is not None and now.strip() != a['text'].strip():
                self.notes.append('control ' + str(a['control']) + ' now holds ' + json.dumps(now[:200], ensure_ascii=False))
        elif do == 'select':
            names = handle.evaluate("e => e.options ? [...e.options].map(o => [o.text.replace(/\\\\s+/g, ' ').trim(), o.value]) : null")
            if names is None:
                raise Refused('Control ' + str(a['control']) + ' is no list. Click it, then click the option.')
            want = a['text'].strip()
            found = [i for i, (text, value) in enumerate(names) if want == text] or [i for i, (text, value) in enumerate(names) if want == value]
            if len(found) != 1:
                raise Refused('No single option ' + json.dumps(want, ensure_ascii=False) + '. Options: ' + ' | '.join(t for t, _ in names)[:600])
            handle.select_option(index=found[0])
        elif do == 'press':
            handle.focus()
            self.page.keyboard.press(a['text'])
        self.settle()
    def run(self, command):
        self.writable, self.notes, self.changes, self.extra, self.uncertain = command['writable'], [], [], [], False
        self.outcomes, self.repeat, self.reread, self.found = [], command.get('repeat', 0), command.get('reread', False), []
        self.stop = time.monotonic() + command['budget']
        pages, unread, failed, problem, did = [], [], [], '', 0
        self.active = bool(command['actions'])
        try:
            for address in command['urls']:
                if time.monotonic() > self.stop:
                    unread.append(address)
                    continue
                try:
                    self.active = False
                    pages.append({**self.open(address), 'url': address})
                    self.tables[address] = pages[-1]['tables']
                    self.found += [address] * reconcile(address, pages[-1]['tables'])
                except (Error, Refused):
                    failed.append(address)
            self.active = bool(command['actions'])
            if command['actions']:
                if failed:
                    raise Refused('The page could not be opened, so nothing was done.')
                for a in command['actions']:
                    if time.monotonic() > self.stop:
                        raise Refused('Out of time.')
                    self.act(a)
                    did += 1
        except Refused as error:
            problem = str(error)
        except Error as error:
            text = str(error)
            problem = ('Something covers this control, such as an open dialog.' if 'intercepts pointer' in text else
                       'The control is disabled.' if 'not enabled' in text else 'The control cannot be edited.' if 'not editable' in text
                       else 'The browser could not do this.')
        if command['actions'] or not command['urls']:
            pages = [self.show()]
        self.active = False
        return {'pages': pages, 'unread': unread, 'failed': failed, 'problem': problem, 'did': did, 'notes': self.notes,
                'changes': self.changes, 'extra': self.extra, 'uncertain': self.uncertain, 'outcomes': self.outcomes,
                'found': self.found, 'unresolved': unresolved()}
server = socket.socket(socket.AF_UNIX)
server.bind(str(base / 'socket'))
os.chmod(base / 'socket', 0o600)
server.listen(1)
with sync_playwright() as play:
    site = None
    while True:
        connection, _ = server.accept()
        with connection:
            try:
                command = json.loads(connection.makefile().readline())
                site = site or Site(play, command['origin'])
                answer = site.run(command)
            except Exception as error:
                answer = {'error': type(error).__name__ + ': ' + str(error)[:200]}
            try:
                connection.sendall(json.dumps(answer, ensure_ascii=False).replace(session, '[redacted]').encode() + b'\\n')
            except OSError:  # nobody waits for the answer any more
                pass
"""

_CLIENT = """
import json, os, socket, subprocess, sys, time
from pathlib import Path
base, command = Path('/tmp/tomtit-browser'), json.loads(sys.argv[1])
def connect():
    link = socket.socket(socket.AF_UNIX)
    link.connect(str(base / 'socket'))
    return link
try:
    link = connect()
except OSError:
    base.mkdir(mode=0o700, exist_ok=True)
    (base / 'socket').unlink(missing_ok=True)
    log = open(base / 'log', 'w')
    server = subprocess.Popen(['python3', '-I', '-B', '-c', sys.argv[2], sys.argv[3]], stdin=subprocess.DEVNULL, stdout=log,
                              stderr=log, start_new_session=True, cwd='/tmp')
    for _ in range(150):
        time.sleep(0.1)
        try:
            link = connect()
            break
        except OSError:
            if server.poll() is not None:
                sys.exit('NO BROWSER ' + (base / 'log').read_text()[-300:])
    else:
        sys.exit('NO BROWSER')
link.sendall(json.dumps(command).encode() + b'\\n')
answer = json.loads(link.makefile().readline())
if 'error' in answer:
    sys.exit('BROWSER ERROR ' + answer['error'])
with open('/tmp/tomtit-pages.json', 'a', encoding='utf-8') as cache:
    for page in answer['pages']:
        cache.write('\\n' + json.dumps({k: page[k] for k in ('url', 'text', 'links', 'tables')}, ensure_ascii=False) + '\\n')
        page.pop('tables')
print(json.dumps(answer, ensure_ascii=False))
"""


def actions_of(raw):
    """Checked actions of one call."""
    if not isinstance(raw, list) or len(raw) > ACTIONS or not all(isinstance(a, dict) for a in raw):
        raise ValueError(f"actions must be a JSON array of at most {ACTIONS} objects.")
    for a in raw:
        do, times = a.get("do"), a.get("times", 1)
        if do not in ("click", "fill", "select", "press") or set(a) - {"do", "control", "text", "times", "confirm"}:
            raise ValueError("Each action needs do (click, fill, select or press) and control, and text where it applies.")
        if type(a.get("control")) is not int or a["control"] < 1:
            raise ValueError("control must be the number shown for it on the last page, such as 7.")
        if do != "click" and not isinstance(a.get("text"), str) or len(a.get("text") or "") > 8000:
            raise ValueError(f"{do} needs text of at most 8000 characters.")
        if type(times) is not int or not 1 <= times <= 60:
            raise ValueError("times must be from 1 to 60.")
    return raw


async def browse(environment, execute, web, urls, actions, deadline, repeat=0):
    """Run one step in the browser. Returns its answer, or None if it did not come in time."""
    limit = min(60, deadline - time.monotonic())
    command = {"origin": web.start, "writable": web.writable, "urls": urls, "actions": actions, "budget": max(5, limit - 25),
               "repeat": repeat, "reread": web.reread}
    result = await execute(environment, _CLIENT, [json.dumps(command), _SERVER, _SHOW], deadline, cap=60)
    if result.return_code:
        message = ((result.stdout or "") + (getattr(result, "stderr", None) or "")).strip().splitlines() or ["no message"]
        raise ValueError(f"The browser is not available for this page: {message[-1][-200:]}")
    return json.loads(result.stdout)
