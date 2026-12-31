"""Screen-only access to GUI tasks: screenshots, mouse and keyboard, nothing else.

Two drivers share one tool. The local driver uses the X display inside the task container. The remote
driver uses the screenshot and action addresses given in the instruction.
"""

import base64
import json
import re
from dataclasses import dataclass, field

from .constraints import violations
from .decisions import BUTTON, DOCUMENT, plain

LIMITS = {"text": 1000, "actions": 10, "seconds": 5, "amount": 20}
# Shortcuts and addresses that would leave the screen-only rules: developer tools, page source, local files.
BLOCKED_KEYS = re.compile(r"(f12|(ctrl|control)\+(shift\+[ijck]|u)|alt\+f4|(ctrl|control)\+alt\+.*)", re.I)
BLOCKED_TEXT = re.compile(r"\s*(javascript|view-source|devtools|chrome|file|data|about):(?=\S)", re.I)
KEY_NAMES = {"enter": "Return", "esc": "Escape", "del": "Delete", "pageup": "Prior", "pagedown": "Next",
             "backspace": "BackSpace", "space": "space", "tab": "Tab", "home": "Home", "end": "End",
             "up": "Up", "down": "Down", "left": "Left", "right": "Right", "control": "ctrl"}

SCREEN = {"type": "function", "function": {
    "name": "screen",
    "description": "Use the task's screen. Performs the actions in order and returns a new screenshot. "
                   "Pass an empty actions list to only look. Name each thing to click in target. It is then "
                   "found on the last image you received.",
    "parameters": {"type": "object", "properties": {
        "note": {"type": "string", "description": "Facts just read from the screen that are needed later (codes, amounts, "
                                                  "dates, decisions), then the purpose of this step. Old screenshots are "
                                                  "removed, notes stay."},
        "actions": {"type": "array", "maxItems": LIMITS["actions"], "items": {"type": "object", "properties": {
            "do": {"type": "string", "enum": ["click", "double_click", "drag", "type", "key", "scroll", "wait"]},
            "target": {"type": "string", "description": "click, double_click, drag, type and optionally scroll: the one "
                       "thing meant, with its visible text and its place, such as: button \"Save\" below the form, or: "
                       "status dropdown in the row of A-102. For type it is the field to fill, which is clicked first"},
            "to_target": {"type": "string", "description": "drag only: where to drop"},
            "text": {"type": "string", "description": "type only"},
            "replace": {"type": "boolean", "description": "type only: replace what the field already holds"},
            "key": {"type": "string", "description": "key only, such as Return, Tab, Escape, Next or ctrl+a"},
            "amount": {"type": "integer", "description": "scroll only: wheel steps, positive is down. An open document moves by less than one view, so no line is passed over"},
            "seconds": {"type": "number", "description": "wait only"}}, "required": ["do"]}},
        "zoom": {"type": "array", "items": {"type": "integer"}, "minItems": 4, "maxItems": 4,
                 "description": "Optional [left, top, right, bottom] of the full screen, each 0 to 1000, to return enlarged, "
                                "to read small text or hit a small target."},
        "decision": {"type": "object", "description": "Required with every step that decides about a record: a reason code, or a "
                     "button such as approve, reject, send, save, delete. Repeat it on the page that asks for confirmation.",
                     "properties": {
            "record": {"type": "string", "description": "Number or name of the record."},
            "outcome": {"type": "string", "description": "What is done to it, with the reason code if there is one."},
            "code": {"type": "string", "description": "The complete reason code exactly as the rules write it, never made up. Empty if none is given."},
            "rule": {"type": "string", "description": "The clause that decides this, word for word."},
            "observed": {"type": "string", "description": "Every fact the clause depends on, as the screen shows it, present or missing."},
            "repeat": {"type": "string", "description": "Only if the task asks for the very same action several times: its exact words."}},
            "required": ["record", "outcome", "rule", "observed"]}},
        "required": ["note", "actions"], "additionalProperties": False},
}}
POINT = {"type": "function", "function": {
    "name": "point",
    "description": "Give the center of the target. Positions run from 0 to 1000 across the image: x from its left to its "
                   "right edge, y from its top to its bottom edge.",
    "parameters": {"type": "object", "properties": {
        "visible": {"type": "boolean", "description": "Whether exactly this target is in the image."},
        "x": {"type": "integer"}, "y": {"type": "integer"},
        "text": {"type": "string", "description": "The words written on the target itself, exactly as in the image."}},
        "required": ["visible", "x", "y"]},
}}
FINISH = {"type": "function", "function": {
    "name": "finish",
    "description": "End the task. Call it only when the screen shows that every requested item was handled and saved.",
    "parameters": {"type": "object", "properties": {
        "evidence": {"type": "string", "description": "What the screen shows for each requested item."},
        "unresolved": {"type": "array", "items": {"type": "string"},
                       "description": "Requested items that are not done or not confirmed on the screen. Empty if none."}},
        "required": ["evidence", "unresolved"], "additionalProperties": False},
}}

GUIDE = """
This task is done on a screen. Use only the screen tool for the application: look, click, type, and check the
new screenshot after every step. Never look for its files, addresses or data any other way.
A target must be visible in the last image. In a table, name the row and the column. When a click opens or moves
something, look before the next click. Zoom into small text and stamps before deciding.
Scroll or page through every list and document until you have seen its end. Before an action that cannot be
undone, check on the screen that the right record is open and that the rule applies to it, and do that action
alone in its step. If a step had no visible effect, look again before repeating it.
To fill a field, use type with the field as its target, then check on the image that the text is in it before you save.
Fill every field a decision needs, such as its reason, before you press its button. If the page that asks to confirm lacks a value or
shows a wrong one, do not confirm: leave it with its cancel or back button, correct the form and press the button again.
The text of rules you open on the screen is copied for you word for word when you scroll on or leave the page. Read a document once,
from its top to its end. Decide by these words, not
from memory and not by what the task mentions in passing, and give decision with the step. If the rules cannot be read to their end,
or do not cover a record, leave it undecided and report it as unresolved. Never make up a rule, a code or a fact. Record every fact you need in note. Use run_shell for arithmetic and for output files.
Call finish when everything is saved."""

CHECK = """Not finished yet. Check once more. Compare the screen with each requirement of the task: every record
in scope handled, none outside it, reasons and values exact, answers saved. Look at the lists again and correct
what is wrong, without repeating an action that already took effect. Then call finish again."""


def _differ(one, other):
    return sum(abs(a - b) > 16 for a, b in zip(one, other))


@dataclass
class Gui:
    display: str = ""  # X display of the local driver
    origin: str = ""  # address of the remote driver
    width: int = 1280
    height: int = 800
    actions: int = 0  # accepted mouse and keyboard actions
    image: str = ""  # the last image shown to the model
    view: tuple = (0, 0, 1000, 1000)  # part of the screen in the last image, 0 to 1000
    focused: bool = False  # the last action put the cursor somewhere, so text can follow
    thumb: bytes = b""  # small copy of the last full screen, to notice steps without effect
    acted: list = field(default_factory=list)  # actions of the last step that were carried out
    document: str = ""  # the link or tab that opened the document now on the screen
    ended: bool = False  # the document was scrolled to its end
    deaf: tuple = (b"", 0)  # a screen on which typing changed nothing, and how often
    unseen: bool = False  # the text typed last changed nothing
    still: bool = False  # the screen looks as before the last step
    turned: bool = False  # the last step brought another page or dialog, not only a small change
    lost: int = 0  # times in a row that a view could not be compared with the one before

    def pixel(self, x, y):
        """Screen pixel of a position in the last image."""
        left, top, right, bottom = self.view
        across, down = left + x * (right - left) / 1000, top + y * (bottom - top) / 1000
        return min(self.width - 1, round(across * self.width / 1000)), min(self.height - 1, round(down * self.height / 1000))

    def same(self, thumb):
        """Whether the screen looks as before. A blinking text cursor does not count."""
        before, self.thumb = self.thumb, thumb
        self.turned = not before or _differ(before, thumb) > 0.05 * len(thumb)
        self.still = bool(before) and _differ(before, thumb) <= 3
        return self.still


def gui_scope(instruction):
    """The driver described by the instruction, or None. An incomplete description is not guessed."""
    size = re.search(r"\b(\d{3,4})x(\d{3,4})\b", instruction)
    size = tuple(map(int, size.groups())) if size else ()
    origin = re.search(r"http://gui\.local:\d+", instruction)
    if origin and "/app/.gui_token" in instruction:
        return Gui("", origin[0], *(size or (1280, 720)))
    display = re.search(r"DISPLAY\s*=\s*(:\d+)", instruction)
    if display and "xdotool" in instruction:
        return Gui(display[1], "", *(size or (1280, 800)))
    return None


def _whole(value):
    return type(value) is int or (isinstance(value, float) and value.is_integer())


def plan(arguments, gui):
    """Validated actions, zoom box and note."""
    args = json.loads(arguments)
    if not isinstance(args, dict) or set(args) - {"note", "actions", "zoom", "decision"}:
        raise ValueError("screen takes only note, actions, zoom and decision.")
    raw, zoom, actions = args.get("actions", []), args.get("zoom"), []
    if not isinstance(raw, list) or len(raw) > LIMITS["actions"]:
        raise ValueError(f"actions must be a JSON array of at most {LIMITS['actions']} actions.")
    needs = {"click": "x y", "double_click": "x y", "drag": "x y to_x to_y", "type": "text", "key": "key",
             "scroll": "x y amount", "wait": "seconds"}
    for item in raw:
        do = item.get("do") if isinstance(item, dict) else None
        if do not in needs:
            raise ValueError(f"Each action needs do, one of {', '.join(needs)}.")
        action, names = {"do": do}, needs[do].split()
        if do == "type":
            if item.get("target") is not None:
                names = ["x", "y", "text"]
            if item.get("replace") is True:
                action["replace"] = True
        for name, x, y in (("target", "x", "y"), ("to_target", "to_x", "to_y")):
            if x in names and item.get(name) is not None:
                if not isinstance(item[name], str) or not 1 <= len(item[name].strip()) <= 300:
                    raise ValueError(f"{name} needs a description of 1 to 300 characters.")
                if actions and actions[-1]["do"] != "type":  # it would be searched on an outdated image
                    raise ValueError("Nothing was done. The screen can change after a click, key or scroll. Do that "
                                     "first, look at the new image, then name the next target.")
                action[name] = item[name].strip()
                names = [n for n in names if n not in (x, y)]
            elif x in names and do != "scroll" and item.get(x) is None:
                raise ValueError(f"{do} needs {name}.")
        for name in names:
            value = item.get(name)
            if name in ("x", "to_x", "y", "to_y"):
                if value is None and do == "scroll":
                    value = 500
                if not _whole(value) or not 0 <= value <= 1000:
                    raise ValueError(f"{do} needs {name} as a whole number from 0 to 1000.")
                value = int(value)
            elif name == "text":
                if not isinstance(value, str) or not 1 <= len(value) <= LIMITS["text"] or "\0" in value:
                    raise ValueError(f"type needs text of 1 to {LIMITS['text']} characters.")
                if BLOCKED_TEXT.match(value):
                    raise ValueError("Internal browser addresses are not allowed. Use the application's own controls.")
            elif name == "key":
                if not isinstance(value, str) or not re.fullmatch(r"\w+(\+\w+){0,3}", value):
                    raise ValueError("key needs one key or shortcut, such as Return or ctrl+a.")
                if BLOCKED_KEYS.fullmatch(value):
                    raise ValueError(f"{value} is not allowed. Use the application's own controls.")
                value = "+".join(KEY_NAMES.get(k.lower(), k) for k in value.split("+"))
            elif name == "amount":
                if not _whole(value) or not value:
                    raise ValueError(f"scroll needs amount from 1 to {LIMITS['amount']}, negative for up.")
                value = max(-LIMITS["amount"], min(LIMITS["amount"], int(value)))
            elif not isinstance(value, (int, float)) or isinstance(value, bool) or not 0 < value <= LIMITS["seconds"]:
                raise ValueError(f"wait needs seconds up to {LIMITS['seconds']}.")
            action[name] = value
        before = [a["do"] for a in actions if a["do"] != "wait"][-1:]
        if do == "type" and "target" not in action and not (
                before[0] in ("click", "double_click", "type", "key") if before else gui.focused):
            raise ValueError("Nothing was done. No field is selected for the text. Name the field in target of type.")
        actions.append(action)
    if zoom is not None:
        if (not isinstance(zoom, list) or len(zoom) != 4 or not all(_whole(v) for v in zoom)
                or not (0 <= zoom[0] < zoom[2] <= 1000 and 0 <= zoom[1] < zoom[3] <= 1000)
                or zoom[2] - zoom[0] < 40 or zoom[3] - zoom[1] < 40):
            raise ValueError("zoom must be [left, top, right, bottom], each 0 to 1000, at least 40 apart.")
        zoom = [int(v) for v in zoom]
    return actions, zoom


# Runs inside the task. The token of the remote driver is read here and never printed.
_SCREEN = """
import base64, io, json, os, subprocess, time, urllib.error, urllib.request as http
from PIL import Image, ImageChops, ImageStat
request = json.loads(sys.argv[1])
def xdo(*args):
    subprocess.run(['xdotool', *map(str, args)], check=True, timeout=25, stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL, env={**os.environ, 'DISPLAY': request['display']})
def local(a):
    do = a['do']
    if 'x' in a:
        xdo('mousemove', a['x'], a['y'])
        time.sleep(0.05)
    if do == 'click':
        xdo('click', 1)
    elif do == 'double_click':
        xdo('click', '--repeat', 2, '--delay', 80, 1)
    elif do == 'drag':
        xdo('mousedown', 1); time.sleep(0.1)
        xdo('mousemove', a['to_x'], a['to_y']); time.sleep(0.1)
        xdo('mouseup', 1)
    elif do == 'type':
        if 'x' in a:
            xdo('click', 1)
            time.sleep(0.2)
        if a.get('replace'):
            xdo('key', '--', 'ctrl+a')
        typed(lambda: xdo('type', '--delay', 20, '--', a['text']))
    elif do == 'key':
        xdo('key', '--', a['key'])
    elif do == 'scroll':
        xdo('click', '--repeat', abs(a['amount']), '--delay', 30, 5 if a['amount'] > 0 else 4)
def travel(before, after, down):
    # Pixels the content moved between two screenshots, 0 if it did not, None if the views have nothing in common.
    # Only the middle is compared, because bars and menus around it stay where they are.
    w, h = before.size
    a, b = (i.convert('L').crop((w // 4, h // 5, w * 17 // 20, h * 24 // 25)).resize((64, h * 24 // 25 - h // 5), Image.BOX)
            for i in ((before, after) if down else (after, before)))
    mean = lambda i: ImageStat.Stat(i).mean[0]
    still, h = mean(ImageChops.difference(a, b)), a.height
    if still < 0.3:
        return 0
    best, others = (still, 0), []
    for s in range(2, h * 9 // 10):
        part = a.crop((0, s, 64, h))
        off = mean(ImageChops.difference(part, b.crop((0, 0, 64, h - s))))
        others.append(off)
        if off < best[0] and ImageStat.Stat(part).stddev[0] > 3:
            best = (off, s)
    return best[1] if best[1] and best[0] < 0.18 * sorted(others)[len(others) // 2] else None  # all other shifts fit far worse
def scroll(act, a):
    # A document is moved step by step and stops while the last lines of the view before are still visible. In a list the
    # whole amount is done, and it is reported if something was passed over.
    global moved
    down, left, total, chunk = a['amount'] > 0, abs(a['amount']), 0, 2
    wheel = lambda n, d: act({**a, 'amount': n if d else -n})
    before = grab()
    if not request['paged']:
        wheel(left, down)
        time.sleep(0.4)
        way = travel(before, grab(), down)
        moved = {'ticks': left, 'state': 'still' if way == 0 else 'lost' if way is None else 'moved'}
        return
    view, ticks = before.height * 19 // 25, 0
    moved = {'ticks': 0, 'state': 'moved'}
    while left > 0 and total < 0.5 * view:
        chunk = min(chunk, left)
        wheel(chunk, down)
        time.sleep(0.4)
        after = grab()
        way = travel(before, after, down)
        if way == 0:  # slow programs draw late
            time.sleep(0.6)
            after = grab()
            way = travel(before, after, down)
        if way is None:
            wheel(chunk, not down)
            time.sleep(0.4)
            moved['state'] = 'lost'
            break
        if way == 0:
            moved['state'] = 'still' if not ticks else 'end'
            break
        before, total, ticks, left = after, total + way, ticks + chunk, left - chunk
        chunk = max(1, int((0.65 * view - total) * chunk / way))
    moved['ticks'] = ticks
def grab():
    if request['origin']:
        shot = ask('/v1/screenshot')
    else:
        shot = subprocess.run(['import', '-window', 'root', 'png:-'], check=True, timeout=15, capture_output=True,
                              env={**os.environ, 'DISPLAY': request['display']}).stdout
    return Image.open(io.BytesIO(shot)).convert('RGB')
def typed(enter):
    # Text that went nowhere must not be followed by a click on save. A blinking cursor is no change.
    global unseen
    before = grab()
    enter()
    time.sleep(0.3)
    box = ImageChops.difference(before, grab()).convert('L').point(lambda v: 255 if v > 24 else 0).getbbox()
    unseen = not box or box[2] - box[0] <= 3
def ask(path, body=None):
    token = open('/app/.gui_token').read().strip()
    headers = {'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'}
    req = http.Request(request['origin'] + path, None if body is None else json.dumps(body).encode(), headers)
    try:
        with http.build_opener(http.ProxyHandler({})).open(req, timeout=20) as response:
            return response.read(20000000)
    except urllib.error.HTTPError as error:
        sys.exit(f'Screen refused action {done + 1}: ' + error.read(300).decode('utf-8', 'replace').replace(token, ''))
def remote(a):
    # Field names, key names and the scroll range are those the address itself reported.
    body = {'type': a['do'], **{k: a[k] for k in ('x', 'y', 'to_x', 'to_y', 'text') if k in a}}
    if a['do'] == 'type':
        if 'x' in a:
            ask('/v1/action', {'type': 'click', 'x': body.pop('x'), 'y': body.pop('y')})
            time.sleep(0.2)
        if a.get('replace'):
            ask('/v1/action', {'type': 'key', 'keys': ['ctrl', 'a']})
        return typed(lambda: ask('/v1/action', body))
    if a['do'] == 'scroll':
        left = a['amount']
        while abs(left) > 10:
            ask('/v1/action', {**body, 'dy': 10 if left > 0 else -10})
            left -= 10 if left > 0 else -10
        body['dy'] = left
    elif a['do'] == 'key':
        body['keys'] = [{'Prior': 'pageup', 'Next': 'pagedown', 'Return': 'enter', 'Escape': 'esc'}.get(k, k)
                        for k in a['key'].split('+')]
    ask('/v1/action', body)
done, unseen, moved = 0, False, {}
try:
    for a in request['actions']:
        if a['do'] == 'wait':
            time.sleep(a['seconds'])
        else:
            act = remote if request['origin'] else local
            scroll(act, a) if a['do'] == 'scroll' and abs(a['amount']) > 1 else act(a)
            done += 1
            time.sleep(0.15)
            if unseen:
                break
    if done:
        time.sleep(0.7)
    image = grab()
except SystemExit:
    raise
except Exception as error:
    sys.exit(f'Screen error after {done} actions: {type(error).__name__}')
size = image.size
thumb = base64.b64encode(image.convert('L').resize((160, 100), Image.BOX).tobytes()).decode('ascii')
if request['zoom']:
    image = image.crop(request['zoom'])
    scale = min(3, 1280 / image.width, 960 / image.height)
    image = image.resize((round(image.width * scale), round(image.height * scale)), Image.LANCZOS)
out = io.BytesIO()
image.save(out, 'JPEG', quality=92)
print(json.dumps({'done': done, 'unseen': unseen, 'moved': moved, 'size': size, 'thumb': thumb, 'image': base64.b64encode(out.getvalue()).decode('ascii')}))
"""


def describe(actions):
    words = []
    for a in actions:
        place = (f" {a['target']!r}" if "target" in a else "") + (f" at {a['x']},{a['y']}" if "x" in a else "")
        extra = {"drag": lambda: f" to {a.get('to_target', '')!r} at {a['to_x']},{a['to_y']}", "type": lambda: f" {a['text'][:60]!r}",
                 "key": lambda: " " + a["key"], "scroll": lambda: f" by {a['amount']}",
                 "wait": lambda: f" {a['seconds']}s"}.get(a["do"], lambda: "")()
        words.append(a["do"] + place + extra)
    return "; ".join(words) or "only looked"


def _corner(point, gui):
    return round(point[0] * gui.width / 1000), round(point[1] * gui.height / 1000)


def in_pixels(action, gui):
    action = dict(action)
    for x, y in (("x", "y"), ("to_x", "to_y")):
        if x in action:
            action[x], action[y] = gui.pixel(action[x], action[y])
    return action


LABELLED = re.compile(r"\b(liên kết|link|tab|menu|trang|page|option|mục)\b", re.I)  # targets that carry their label, unlike fields


# Controls of a program that shows a document. They change the view, not what is open.
VIEWER = re.compile(r"\b(zoom|phóng to|thu nhỏ|fit|vừa (khít|khung|chiều|trang)|xoay|rotate|chế độ xem|trang đơn|thanh cuộn|scroll ?bar|sidebar|thanh bên|trang (sau|trước|tiếp)|"
                    r"(next|previous) page)\b|[\"“'][+−–-][\"”']", re.I)


async def locate(ask, gui, target):
    """Position of a named target in the last image, from a call that sees nothing but this image."""
    if not gui.image:
        raise ValueError("Look at the screen first, then name a target that is visible.")
    response = await ask([{"role": "user", "content": [
        {"type": "text", "text": f"Find this target on the screen: {target}"},
        {"type": "image_url", "image_url": {"url": gui.image}}]}], [POINT], target)
    calls = response.choices[0].message.tool_calls or [] if response.choices else []
    text = calls[0].function.arguments if calls else ""
    try:
        written = str(json.loads(text).get("text") or "")
    except (ValueError, AttributeError):
        written = ""
    numbers = [int(n) for n in re.findall(r"\d+", re.sub(r'"text"\s*:\s*"(?:[^"\\]|\\.)*"', "", text))]
    if re.search(r'"visible"\s*:\s*"?false', text, re.I) or len(numbers) != 2 or max(numbers) > 1000:
        raise ValueError(f"The target {target!r} was not found in the last image. Scroll, look again or describe it by "
                         "its visible text and place.")
    label = re.search(r'"([^"]{1,60})"|“([^”]{1,60})”|\'([^\']{1,60})\'', target)
    if label and plain(written) and (BUTTON.search(target) or LABELLED.search(target)):
        wanted, found = plain(next(filter(None, label.groups()))), plain(written)
        # One may be longer than the other, but only at its end: "Approve" stands inside "Do not approve" as well.
        if wanted and not f"{found} ".startswith(f"{wanted} ") and not f"{wanted} ".startswith(found if len(found) > 3 else f"{found} "):
            raise ValueError(f"Nothing was done. The place found for {target!r} says {written[:80]!r}. Scroll until the target is visible, or "
                             "describe it by its text and place.")
    return numbers


def _travelled(gui, state, down, last):
    """What a scroll showed or passed over, in words."""
    gui.lost = gui.lost + 1 if state == "lost" else 0
    if not last:
        return ""
    if gui.document and (state != "lost" or gui.lost < 3):
        if state == "lost":
            return " The view changed while it was scrolled, it was probably still loading. It was put back, so nothing is passed over. Look, then scroll again."
        if down and state in ("still", "end"):
            gui.ended = True
            return (" This is the end of the document. Its text is copied for you when you leave the page, like every part before. Do not scroll "
                    "back to read it again. Go on with the task.")
        return " This is the top." if state == "still" else " The view overlaps the one before, so no line was passed over."
    if state == "still":
        return (" Nothing moved: this is the end. A negative amount goes up." if down else " Nothing moved: this is the top. A positive amount goes down.")
    return (" This view has nothing in common with the one before, so rows between them may not have been shown. If you need all of them, scroll "
            "back by half." if state == "lost" else "")


def leaves(arguments):
    """Whether a step may take the page now shown out of sight."""
    try:
        return any(a.get("do") not in ("wait", None) for a in json.loads(arguments)["actions"])
    except (ValueError, KeyError, TypeError, AttributeError):
        return False


async def screen_action(call, environment, gui, deadline, execute, required=(), ask=None, allow=None):
    actions, zoom = plan(call.function.arguments, gui)
    notes = []
    for a in actions:
        if a["do"] == "type":
            if wrong := violations(a["text"], [r for r in required if r.source == "instruction"]):
                raise ValueError("Nothing was typed. " + "; ".join(wrong))
            notes += violations(a["text"], [r for r in required if r.source != "instruction"])
    gui.acted = []
    shown, times = gui.deaf
    if times >= 2 and any(a["do"] == "type" for a in actions) and _differ(shown, gui.thumb) <= 3:
        raise ValueError(f"Nothing was typed. Typing changed nothing on this very screen {times} times, so what looks like a field here only shows a "
                         "value. Leave this page with its own cancel or back button, or the back button of the browser. Fill the field on the page "
                         "with the form, check on the image that it holds the text, and only then press the button again.")
    if allow:
        await allow(actions, json.loads(call.function.arguments).get("decision"))
    for a in actions:
        for name, x, y in (("target", "x", "y"), ("to_target", "to_x", "to_y")):
            if name in a:
                a[x], a[y] = await locate(ask, gui, a[name])
    if opened := [a.get("target", "") for a in actions if a["do"] in ("click", "double_click")][-1:]:
        if DOCUMENT.search(opened[0]) and not VIEWER.search(opened[0]):
            gui.document, gui.ended, gui.lost = opened[0], False, 0
        elif not (gui.document and VIEWER.search(opened[0])):
            gui.document = ""
    request = {"display": gui.display, "origin": gui.origin, "actions": [in_pixels(a, gui) for a in actions],
               "paged": bool(gui.document) and gui.lost < 2, "zoom": [*_corner(zoom[:2], gui), *_corner(zoom[2:], gui)] if zoom else None}
    gui.actions += sum(a["do"] != "wait" for a in actions)
    try:
        result = await execute(environment, _SCREEN, [json.dumps(request, ensure_ascii=False)], deadline)
    except TimeoutError:
        gui.acted = actions
        return "Timed out. Some actions may have taken effect. Look at the screen before repeating any.", None
    if result.return_code:
        gui.acted = actions
        reason = ((result.stderr or "") + (result.stdout or "")).strip()[-300:]
        return f"{reason or 'Screen error.'} Look at the screen before repeating any action.", None
    shot = json.loads(result.stdout)
    gui.width, gui.height = shot["size"]
    gui.view = tuple(zoom) if zoom else (0, 0, 1000, 1000)
    acted = [a for a in actions if a["do"] != "wait"]
    if shot["unseen"]:
        # Only what was done is reported. Waits are not counted by the driver.
        left = acted[shot["done"]:]
        actions = actions[:next(i for i, a in enumerate(actions) if a is acted[shot["done"] - 1]) + 1]
        acted = acted[:shot["done"]]
    gui.acted, last = acted, acted[-1] if acted else None
    if last:
        gui.focused = last["do"] in ("click", "double_click", "type") or (
            last["do"] == "key" and last["key"].split("+")[-1] not in ("Return", "Escape"))
    moved, scrolls = shot.get("moved") or {}, [a for a in acted if a["do"] == "scroll"]
    if moved and gui.document:
        scrolls[-1]["amount"] = moved["ticks"] * (1 if scrolls[-1]["amount"] > 0 else -1)
    text = f"Did: {describe(actions)}."
    if moved:
        text += _travelled(gui, moved["state"], scrolls[-1]["amount"] >= 0, last is scrolls[-1])
    if shot["unseen"]:
        text += (" The typed text changed nothing on the screen." + (f" Not done: {describe(left)}." if left else "")
                 + " Look at the image: if the field does not hold the text, name the field in target of type.")
        gui.focused = False
    now = base64.b64decode(shot["thumb"])
    if shot["unseen"]:
        gui.deaf = (now, gui.deaf[1] + 1 if gui.deaf[1] and _differ(gui.deaf[0], now) <= 3 else 1)
    gui.unseen = shot["unseen"]
    if gui.same(now) and acted and not shot["unseen"] and not (moved and last["do"] == "scroll"):
        text += (" The screen looks the same as before, so this probably missed or had no effect. Do not repeat it "
                 "unchanged. Describe the target more exactly, zoom in on it first, or try another way.")
    if zoom:
        text += f" The image shows only the part {zoom} of the screen, enlarged. The next targets are searched in this image."
    if notes:
        text += " Check the typed text: " + "; ".join(notes) + "."
    gui.image = "data:image/jpeg;base64," + shot["image"]
    return text, gui.image
