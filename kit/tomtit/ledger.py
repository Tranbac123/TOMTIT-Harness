"""One log of everything sent to the task site, shared by web_submit and the browser. It lives in the task container and
is written before a request leaves, so a stopped tool or browser cannot forget it. No task knowledge here."""

import re
import unicodedata

# Runs in the task container, in front of both tools. Outcomes: accepted, refused (the site did not take it), unsent,
# failed (an error, and the site itself said that nothing was saved) and unknown. A record that is missing from a page
# never turns unknown into failed: it may be saved later.
LEDGER = r"""
import hashlib, json, os, re, time, unicodedata, urllib.parse as url
from pathlib import Path
SENT = Path('/tmp/tomtit-sent.json')
GUARDS = re.compile(r'csrf|xsrf|^_token$|authenticity|idempoten', re.I)  # differ on every page load, whatever is asked
NOT_SAVED = re.compile(r'(?:chưa|không) (?:hề )?được (?:lưu|ghi|thực hiện|cập nhật|tạo|áp dụng|thay đổi)(?! lại)'
                       r'|không thể (?:lưu|ghi|cập nhật|tạo)(?! lại)|(?:chưa|không) có (?:gì|(?:thay đổi|dữ liệu) nào)\b'
                       r'|\b(?:not|never)(?: been| be)? (?:saved|recorded|created|updated|applied|executed)\b'
                       r"|\b(?:wasn't|weren't|hasn't been|haven't been) (?:saved|recorded|created|updated|applied|executed)\b"
                       r'|\bnothing (?:was|has been) (?:saved|recorded|created|updated|applied|changed)\b'
                       r'|\bno changes? (?:was|were|has been|have been) (?:made|saved|applied)\b|\brolled back\b', re.I)
DOUBT = re.compile(r'(?:không|chưa) (?:rõ|biết|chắc|xác định)|hay (?:chưa|không)|có thể đã|một phần|một số|đang (?:xử lý|chờ|được)'
                   r'|hàng đợi|sẽ được|\b(?:may|might|could|can) (?:not )?have\b|\b(?:may|might)(?: not)? be\b|\bunknown\b|\bunclear\b'
                   r'|\bunsure\b|\bnot (?:sure|known|clear)\b|\bwhether\b|\bpartial|\bsome\b|\bpending\b|\bqueued?\b|\bwill be\b|\?', re.I)
def not_saved(code, text):
    # The site's own words that nothing was saved. A gateway cannot know that, and any doubt in the text counts as doubt.
    text = tidy(text)
    said = [s for s in re.split(r'(?<=[.!;:])\s', text) if NOT_SAVED.search(s) and not re.search(r'\b(?:if|unless|nếu)\b', s, re.I)]
    return bool(500 <= code < 600 and code not in (502, 504) and said and not DOUBT.search(text))
def sent():
    return json.loads(SENT.read_text()) if SENT.exists() else {}
def store(data):
    part = SENT.with_suffix('.part')
    part.touch(mode=0o600)
    part.write_text(json.dumps(data))
    part.replace(SENT)
def book(keys, **entry):
    data = sent()
    for key in keys:
        old, new = data.get(key, {}), dict(entry)
        step = {'unknown': 1, 'refused': -1, 'unsent': -1, 'failed': -1}.get(new.get('outcome'), 0)
        if old.get('resent') and new.get('outcome') in ('refused', 'unsent'):
            new['outcome'] = 'failed'  # the one second copy is used up, so the same request stays blocked
        data[key] = {**old, **new, 'times': old.get('times', 0) + step}  # requests that took effect or may have
    store(data)
def tidy(value):
    if isinstance(value, dict):
        return json.dumps({k: tidy(v) for k, v in sorted(value.items())})
    if isinstance(value, list):
        return json.dumps([tidy(v) for v in value])
    return ' '.join(unicodedata.normalize('NFC', '' if value is None else str(value)).split())
def identity(method, address, pairs):
    # What is asked of the site: spaces, empty fields and the order of fields make no difference.
    pairs = sorted((name, tidy(value)) for name, value in pairs if tidy(value))
    if any(not GUARDS.search(name) for name, _ in pairs):
        pairs = [(name, '*' if GUARDS.search(name) else value) for name, value in pairs]
    return hashlib.sha256(json.dumps([method, url.urldefrag(address)[0], pairs]).encode()).hexdigest()
def pairs_of(kind, body):
    text = (body or b'').decode('utf-8', 'replace')
    if 'urlencoded' in kind:
        return url.parse_qsl(text, keep_blank_values=True)
    if 'boundary=' in kind:
        return [('', text.replace(kind.split('boundary=')[1].split(';')[0].strip('"'), ''))]
    try:
        data = json.loads(text)
    except ValueError:
        return [('', text)]
    return list(data.items()) if isinstance(data, dict) else [('', data)]
def earlier(keys):
    # The same request that took effect, may have done so, or failed with an error.
    order = ('unknown', 'accepted', 'failed')
    found = [e for k, e in sent().items() if k in keys and e.get('outcome') in order]
    return min(found, key=lambda e: order.index(e['outcome']), default=None)
def resend(entry):
    # What to log for a second copy of a request, or nothing if it must not be sent. One copy at most, and only if the site
    # said that the first was not saved. PUT, DELETE or an idempotency key promise nothing: whether the site keeps that
    # promise, and what else it does on each request, cannot be seen from here.
    return {'resent': True} if entry['outcome'] == 'failed' and not entry.get('resent') else {}
def plain(value):
    value = re.sub(r'(?<=\d)[.,\s](?=\d{3}(?!\d))', '', tidy(value).casefold())
    value = re.sub(r'\b(\d{4})-(\d\d)-(\d\d)\b', r'\3/\2/\1', value)
    return re.sub(r'(?<=\d)\s*(?:đ|₫|vnđ|vnd)$', '', value)
def rows_with(values, tables):
    # Rows that hold every value that was sent. Each value is a list of its spellings, such as code and label of an option.
    def holds(cells, value):
        return any(c == v or len(v) > 3 and not v.isdigit() and v in c for v in map(plain, value) for c in cells)
    return sum(all(holds(cells, v) for v in values) for cells in ([plain(c) for c in row] for table in tables for row in table))
def traces(values, pages):
    # How often the lists read before a request already show its values. Few or short values prove nothing.
    values = [v for v in values if any(tidy(s) for s in v)]
    if len({plain(v[0]) for v in values}) < 2 or sum(len(plain(v[0])) for v in values) < 8:
        return {}
    return {'values': values, 'rows': {address: rows_with(values, tables) for address, tables in pages.items() if tables}}
def reconcile(address, tables):
    # A list that was read before the request and now has one more row with all its values: it was saved after all.
    data, found = sent(), False
    for entry in data.values():
        if entry.get('outcome') == 'unknown' and rows_with(entry.get('values', []), tables) > entry.get('rows', {}).get(address, 1e9):
            entry.update(outcome='accepted', found=address)
            found = True
    if found:
        store(data)
    return found
def unresolved():
    return sum(e.get('outcome') == 'unknown' for k, e in sent().items() if re.fullmatch('[0-9a-f]{64}', k))
"""

NUMBERS = {"hai": 2, "ba": 3, "bốn": 4, "two": 2, "twice": 2, "three": 3, "four": 4}


def tidy(text):
    return " ".join(unicodedata.normalize("NFC", text).split())


def times_asked(quote, task):
    """How often the task asks for one and the same submission, taken from its own words. 0 without a quote."""
    if quote is None:
        return 0
    words = tidy(quote).lower() if isinstance(quote, str) else ""
    count = max([int(n) for n in re.findall(r"(?<![\w.,/-])\d{1,2}(?![\w.,/-])", words)]
                + [n for w, n in NUMBERS.items() if re.search(rf"\b{w}\b", words)], default=0)
    if len(words) < 8 or words not in tidy(task).lower() or count < 2:
        raise ValueError("Not sent. repeat must quote the words of the task that ask for the same submission several times, "
                         "with their number. If the task has no such words, do not send it again.")
    return min(count, 20)
