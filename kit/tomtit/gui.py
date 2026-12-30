"""Screen-only access to GUI tasks: screenshots, mouse and keyboard, nothing else.

Two drivers share one tool. The local driver uses the X display inside the task container. The remote
driver uses the screenshot and action addresses given in the instruction.
"""

import base64
import json
import re
from dataclasses import dataclass

from .constraints import violations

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
            "amount": {"type": "integer", "description": "scroll only: wheel steps, positive is down"},
            "seconds": {"type": "number", "description": "wait only"}}, "required": ["do"]}},
        "zoom": {"type": "array", "items": {"type": "integer"}, "minItems": 4, "maxItems": 4,
                 "description": "Optional [left, top, right, bottom] of the full screen, each 0 to 1000, to return enlarged, "
                                "to read small text or hit a small target."}},
        "required": ["note", "actions"], "additionalProperties": False},
}}
POINT = {"type": "function", "function": {
    "name": "point",
    "description": "Give the center of the target. Positions run from 0 to 1000 across the image: x from its left to its "
                   "right edge, y from its top to its bottom edge.",
    "parameters": {"type": "object", "properties": {
        "visible": {"type": "boolean", "description": "Whether exactly this target is in the image."},
        "x": {"type": "integer"}, "y": {"type": "integer"}}, "required": ["visible", "x", "y"]},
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
Record every fact you need in note. Use run_shell for arithmetic and for output files.
Call finish when everything is saved."""

CHECK = """Not finished yet. Check once more. Compare the screen with each requirement of the task: every record
in scope handled, none outside it, reasons and values exact, answers saved. Look at the lists again and correct
what is wrong, without repeating an action that already took effect. Then call finish again."""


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

    def pixel(self, x, y):
        """Screen pixel of a position in the last image."""
        left, top, right, bottom = self.view
        across, down = left + x * (right - left) / 1000, top + y * (bottom - top) / 1000
        return min(self.width - 1, round(across * self.width / 1000)), min(self.height - 1, round(down * self.height / 1000))

    def same(self, thumb):
        """Whether the screen looks as before. A blinking text cursor does not count."""
        before, self.thumb = self.thumb, thumb
        return bool(before) and sum(abs(a - b) > 16 for a, b in zip(before, thumb)) <= 3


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
    if not isinstance(args, dict) or set(args) - {"note", "actions", "zoom"}:
        raise ValueError("screen takes only note, actions and zoom.")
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
                if not _whole(value) or not 1 <= abs(value) <= LIMITS["amount"]:
                    raise ValueError(f"scroll needs amount from 1 to {LIMITS['amount']}, negative for up.")
                value = int(value)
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
from PIL import Image, ImageChops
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
done, unseen = 0, False
try:
    for a in request['actions']:
        if a['do'] == 'wait':
            time.sleep(a['seconds'])
        else:
            (remote if request['origin'] else local)(a)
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
print(json.dumps({'done': done, 'unseen': unseen, 'size': size, 'thumb': thumb, 'image': base64.b64encode(out.getvalue()).decode('ascii')}))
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


async def locate(ask, gui, target):
    """Position of a named target in the last image, from a call that sees nothing but this image."""
    if not gui.image:
        raise ValueError("Look at the screen first, then name a target that is visible.")
    response = await ask([{"role": "user", "content": [
        {"type": "text", "text": f"Find this target on the screen: {target}"},
        {"type": "image_url", "image_url": {"url": gui.image}}]}], [POINT], target)
    calls = response.choices[0].message.tool_calls or [] if response.choices else []
    text = calls[0].function.arguments if calls else ""
    numbers = [int(n) for n in re.findall(r"\d+", text)]
    if re.search(r'"visible"\s*:\s*"?false', text, re.I) or len(numbers) != 2 or max(numbers) > 1000:
        raise ValueError(f"The target {target!r} was not found in the last image. Scroll, look again or describe it by "
                         "its visible text and place.")
    return numbers


async def screen_action(call, environment, gui, deadline, execute, required=(), ask=None):
    actions, zoom = plan(call.function.arguments, gui)
    notes = []
    for a in actions:
        if a["do"] == "type":
            if wrong := violations(a["text"], [r for r in required if r.source == "instruction"]):
                raise ValueError("Nothing was typed. " + "; ".join(wrong))
            notes += violations(a["text"], [r for r in required if r.source != "instruction"])
    for a in actions:
        for name, x, y in (("target", "x", "y"), ("to_target", "to_x", "to_y")):
            if name in a:
                a[x], a[y] = await locate(ask, gui, a[name])
    request = {"display": gui.display, "origin": gui.origin, "actions": [in_pixels(a, gui) for a in actions],
               "zoom": [*_corner(zoom[:2], gui), *_corner(zoom[2:], gui)] if zoom else None}
    gui.actions += sum(a["do"] != "wait" for a in actions)
    try:
        result = await execute(environment, _SCREEN, [json.dumps(request, ensure_ascii=False)], deadline)
    except TimeoutError:
        return "Timed out. Some actions may have taken effect. Look at the screen before repeating any.", None
    if result.return_code:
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
    last = acted[-1] if acted else None
    if last:
        gui.focused = last["do"] in ("click", "double_click", "type") or (
            last["do"] == "key" and last["key"].split("+")[-1] not in ("Return", "Escape"))
    text = f"Did: {describe(actions)}."
    if shot["unseen"]:
        text += (" The typed text changed nothing on the screen." + (f" Not done: {describe(left)}." if left else "")
                 + " Look at the image: if the field does not hold the text, name the field in target of type.")
        gui.focused = False
    if gui.same(base64.b64decode(shot["thumb"])) and acted and not shot["unseen"]:
        text += (" The screen looks the same as before, so this probably missed or had no effect. Do not repeat it "
                 "unchanged. Describe the target more exactly, zoom in on it first, or try another way.")
    if zoom:
        text += f" The image shows only the part {zoom} of the screen, enlarged. The next targets are searched in this image."
    if notes:
        text += " Check the typed text: " + "; ".join(notes) + "."
    gui.image = "data:image/jpeg;base64," + shot["image"]
    return text, gui.image
