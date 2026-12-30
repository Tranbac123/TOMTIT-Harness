"""One log of everything sent to the task site, shared by web_submit and the browser. It lives in the task container and
is written before a request leaves, so a stopped tool or browser cannot forget it. No task knowledge here."""

import re
import unicodedata

# Runs in the task container, in front of both tools. Outcomes: accepted, refused, unsent and unknown.
LEDGER = r"""
import hashlib, json, os, re, time, unicodedata, urllib.parse as url
from pathlib import Path
SENT = Path('/tmp/tomtit-sent.json')
GUARDS = re.compile(r'csrf|xsrf|^_token$|authenticity', re.I)  # differ on every page load, whatever is asked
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
        old = data.get(key, {})
        data[key] = {**old, **entry, 'times': old.get('times', 0)  # requests that took effect or may have
                     + {'unknown': 1, 'refused': -1, 'unsent': -1}.get(entry.get('outcome'), 0)}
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
    # The same request that took effect or may have done so.
    found = [e for k, e in sent().items() if k in keys and e.get('outcome') in ('accepted', 'unknown')]
    return next((e for e in found if e['outcome'] == 'unknown'), found[0] if found else None)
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
