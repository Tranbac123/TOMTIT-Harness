"""Reading a document on the screen: steps overlap, what was passed over is noticed, nothing is read twice. Synthetic pages."""

import asyncio
import base64
import io
import json
import time

import pytest
from PIL import Image, ImageDraw
from test_gui import LOCAL, Desk, call

from tomtit.agent import COMPACT_ABOVE, COPIED, AgentState, size
from tomtit.gui import gui_scope, plan, screen_action
from tomtit.tools import Contract, execute

DOCUMENT = 'link "Rules (PDF)"'


class Reader(Desk):
    """A program window under a fixed bar, whose content moves by some pixels with every wheel step."""

    def __init__(self, root, height=2600, pixels=90, bars=140, loading=0):
        super().__init__(root)
        page = Image.new("RGB", (1280, height), "white")
        draw = ImageDraw.Draw(page)
        for n, y in enumerate(range(20, height - 40, 46)):
            draw.text((250 + n * 37 % 90, y), f"Line {n}: " + " ".join(f"word{n * k * 7919 % 997}" for k in range(1, 9 + n % 4)), "black", font_size=24)
        self.height, self.bars = height, bars
        last = max(0, height - (800 - bars))
        places = sorted({*range(0, last, pixels), last})
        for i, y in enumerate(places):
            shot = Image.new("RGB", (1280, 800), "gray")
            shot.paste(page.crop((0, y, 1280, y + 800 - bars)), (0, bars))
            shot.save(root / f"at{i}.png")
        self.places, self.last = places, last
        Image.new("RGB", (1280, 800), "gray").save(root / "loading.png")
        (root / "at").write_text("0")
        (root / "shots").write_text("0")
        (root / "bin" / "import").write_text(
            f"#!/bin/sh\ncd {root}\nn=$(($(cat shots) + 1)); echo $n > shots\n[ $n -le {loading} ] && exec cat loading.png\ncat at$(cat at).png\n")
        (root / "bin" / "xdotool").write_text(
            f'#!/bin/sh\ncd {root}\necho "$*" >> log\n[ "$2" = --repeat ] || exit 0\nn=$(cat at)\n'
            f'[ "$6" = 5 ] && n=$((n + $3)) || n=$((n - $3))\n[ $n -lt 0 ] && n=0\n[ $n -gt {len(places) - 1} ] && n={len(places) - 1}\necho $n > at\n')

    @property
    def top(self):
        """First line of pixels of the page that is in view."""
        return self.places[int((self.root / "at").read_text())]


def reading(env, document=DOCUMENT):
    gui = gui_scope(LOCAL)
    gui.document = document
    def scroll(amount):
        return asyncio.run(screen_action(call("screen", note="n", actions=[{"do": "scroll", "amount": amount}]), env, gui,
                                         time.monotonic() + 28, execute))[0]
    return gui, scroll


@pytest.mark.parametrize("pixels", [40, 90, 210])
def test_every_line_of_a_document_comes_into_view(tmp_path, pixels):
    """As recorded: steps of 15 to 20 jumped from the first lines to the last, and the clauses between were never seen."""
    env = Reader(tmp_path, pixels=pixels)
    gui, scroll = reading(env)
    seen, view = env.top, 800 - env.bars
    for _ in range(14):
        text = scroll(20)
        assert env.top < seen + view, "a part was passed over"
        assert env.top > seen - view or gui.ended
        seen = env.top
        if gui.ended:
            break
        assert "no line was passed over" in text
    assert env.top == env.last and "This is the end of the document" in text and "Do not scroll back" in text


def test_a_view_that_was_still_loading_is_not_scrolled_away(tmp_path):
    env = Reader(tmp_path, loading=1)
    gui, scroll = reading(env)
    assert "still loading" in scroll(20) and env.top == 0
    assert "no line was passed over" in scroll(20) and env.top > 0


def test_a_document_that_cannot_be_compared_is_still_readable(tmp_path):
    env = Reader(tmp_path, height=9000, pixels=700)  # one wheel step is more than a view
    gui, scroll = reading(env)
    assert "put back" in scroll(3) and "put back" in scroll(3) and env.top == 0
    text = scroll(1)
    assert env.top == 700 and "passed over" not in text
    assert "may not have been shown" in scroll(3)  # done as asked, and not hidden


def test_lists_move_as_far_as_asked_and_gaps_are_named(tmp_path):
    env = Reader(tmp_path)
    gui, scroll = reading(env, "")
    assert "may not have been shown" in scroll(12) and env.top == 1080
    assert "may not have been shown" not in scroll(-3) and env.top == 810
    scroll(-20)
    assert env.top == 0
    text = scroll(-5)
    assert "this is the top. A positive amount goes down" in text and "looks the same" not in text


def test_large_amounts_are_shortened_not_refused():
    for amount, used in ((50, 20), (-30, -20), (7, 7)):
        actions, _ = plan(json.dumps({"note": "", "actions": [{"do": "scroll", "amount": amount}]}), gui_scope(LOCAL))
        assert actions[0]["amount"] == used


@pytest.mark.parametrize("target, stays", [
    ('button "+" to zoom in', True), ('nút "+" tăng zoom', True), ("nút phóng to ở góc trên", True), ('button "Fit to page"', True),
    ('button "-"', True), ('tab "Requests"', False), ('link "R-7" in the table', False), ('nút "Duyệt"', False), ('link "Phiếu vừa mở"', False)])
def test_a_document_stays_open_while_its_view_is_changed(tmp_path, target, stays):
    """As recorded: after a click on zoom the document was forgotten, and nothing of it was copied any more."""
    from types import SimpleNamespace as N
    async def ask(messages, tools, what):
        return N(choices=[N(message=N(tool_calls=[N(function=N(arguments='{"visible": true, "x": 5, "y": 5}'))]))])
    env, gui = Desk(tmp_path), gui_scope(LOCAL)
    gui.document, gui.image = DOCUMENT, "data:"
    asyncio.run(screen_action(call("screen", note="n", actions=[{"do": "click", "target": target}]), env, gui, time.monotonic() + 20, execute, ask=ask))
    assert bool(gui.document) == stays


def test_copied_rules_stay_whole_when_the_history_is_shortened():
    state = AgentState(Contract.parse(LOCAL + "Write /app/output/a.json"), [{"role": "system", "content": "s"}, {"role": "user", "content": "t"}],
                       time.monotonic() + 500)
    state.steps = [{"message": "s"}]
    for n in range(24):
        text = f"[rules, {COPIED}:]\n" + "clause " * 400 if n == 3 else f"{n} " + "row " * 900
        state.messages += [{"role": "assistant", "content": None, "tool_calls": [{"id": f"c{n}", "function": {"name": "screen", "arguments": "{}"}}]},
                           {"role": "tool", "tool_call_id": f"c{n}", "content": text}]
    assert size(state.messages) > COMPACT_ABOVE
    state.compact()
    kept = [m["content"] for m in state.messages if m["role"] == "tool"]
    assert any(k.count("clause ") == 400 for k in kept) and any("shortened" in k for k in kept)
