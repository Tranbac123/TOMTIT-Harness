"""What the instructions and the final check say about work that is easily left out. Synthetic tasks, scripted replies."""

import time

from test_pictures import TASK as SLIPS
from test_pictures import pictures
from test_progress import TASK, WRITE, play, shell
from test_web_forms import Shop, shop  # noqa: F401

from tomtit.agent import NO_CHANGE, PICTURES, UNREAD, AgentState
from tomtit.tools import Contract

READ = shell("print(open('/app/output/b.txt').read())")


def check_text(script):
    """The request for the final check, as the model saw it."""
    return next(str(m[-1]["content"]) for _, m in script.seen if "audit once" in str(m[-1]["content"]))


def test_typed_notes_are_judged_by_meaning(tmp_path, monkeypatch):
    """The advised way of working stops at a value nobody judged. A keyword search would let it pass."""
    judge = "kinds = {'paid back': 'keep', 'not cancelled': 'keep'}\nfor note in %r: print(note, kinds[note])"
    plan = [shell(judge % ["paid back", "waiting for the money"]), shell(judge % ["paid back", "not cancelled"]), WRITE, None, READ, None]
    script, _ = play(tmp_path, monkeypatch, TASK, plan)
    assert "every distinct value" in script.seen[0][1][0]["content"]
    assert "KeyError: 'waiting for the money'" in script.seen[1][1][-1]["content"]
    assert "exit=0\npaid back keep\nnot cancelled keep" in script.seen[2][1][-1]["content"]


def state_for(instruction, **web):
    contract = Contract.parse(instruction)
    for name, value in web.items():
        setattr(contract.web, name, value)
    return AgentState(contract, [], time.monotonic() + 300)


SITE = "http://shop.local:8080"
WORK = f"Hãy xử lý {SITE}/list with /app/.session and write /app/output/report.json"


def test_claimed_work_without_an_accepted_change_is_questioned():
    assert NO_CHANGE in state_for(WORK).gaps()
    for outcomes, asked in ((["refused", "unsent"], True), (["refused", "accepted"], False), (["unknown"], False)):
        assert (NO_CHANGE in state_for(WORK, outcomes=outcomes).gaps()) is asked, outcomes
    lookup = f"Tra cứu trên {SITE}/list with /app/.session, không tạo, sửa gì. Write /app/output/report.json"
    assert not state_for(lookup).gaps() and not state_for(TASK).gaps()  # nothing to change, or no site at all


def test_the_status_line_says_that_nothing_was_changed():
    state = state_for(WORK)
    assert "Site changes accepted" not in state.status_line()
    state.verified = True  # the output is saved
    assert "Site changes accepted: 0." in state.status_line()


def test_a_rightful_refusal_still_ends_normally(shop, monkeypatch):  # noqa: F811
    """The reminder comes once and costs no step of its own. Nothing is submitted, and the run is complete."""
    root = shop.env.root
    async def ready(environment, contract, deadline):  # the packages are there already
        return contract
    monkeypatch.setattr("tomtit.agent.prepare", ready)
    save, look = (shell(f"p = '/app/output/report.json'\n{c}") for c in ("open(p, 'w').write('{\"state\": \"refused\"}')", "print(open(p).read())"))
    plan = [("web_read", {"urls": [SITE + "/list"]}), save, None, look, None]
    script, trace = play(root, monkeypatch, WORK, plan, shop.env)
    assert trace["extra"]["status"] == "completed" and len(script.seen) == 5
    assert NO_CHANGE.strip() in check_text(script) and not Shop.posts


def test_menu_pages_that_were_never_read_are_named():
    """A rule may depend on a list that nobody opened. Details, files and the way out are not named."""
    state = state_for(WORK)
    web, menu = state.contract.web, [SITE + p for p in ("/list", "/returns", "/logout", "/rules.pdf")]
    web.files[SITE + "/rules.pdf"] = "/tmp/tomtit-files/rules.pdf"
    read = lambda path, *links: web.saw({"url": SITE + path, "links": [*menu, *(SITE + l for l in links)]})
    read("/list", "/item?id=1", "/item?id=2", "/item?id=3")
    read("/item?id=1", "/list?sort=a")
    read("/item?id=1", "/list?sort=a")  # read again, which does not count twice
    assert web.unread_menu() == []  # too little seen to know what the menu is
    read("/item?id=2")
    web.saw({"url": SITE + "/saved", "links": []})  # a page without a menu
    assert web.unread_menu() == [SITE + "/returns"]
    assert UNREAD.format(pages=SITE + "/returns") in state.gaps()
    read("/returns")
    assert web.unread_menu() == [] and SITE + "/item?id=3" in web.links - web.visited


def test_pages_read_by_the_tools_count_for_the_menu(shop, monkeypatch):  # noqa: F811
    def do_get(self):
        self.answer(f"<nav><a href='/list'>L</a><a href='/returns'>R</a></nav><a href='/item?id={len(self.path)}'>x</a>"
                    "<a href='/a'>a</a><a href='/b'>b</a>".encode())
    monkeypatch.setattr(Shop, "do_GET", do_get)
    for path in ("/list", "/a", "/b"):
        shop("web_read", urls=[SITE + path])
    assert shop.web.unread_menu() == [SITE + "/returns"]


def test_every_picture_has_to_be_accounted_for(tmp_path, monkeypatch):
    """One of three slips was left out. The final check shows the notes of all of them, and the run can still correct it."""
    pictures(tmp_path, 3)
    notes = iter(["No. 7, total 10", "No. 8, total 20"])  # the third is still shown when the check comes
    plan = [("view_image", {"path": f"/app/files/p{i}.png"}) for i in (1, 2, 3)]
    plan += [shell("open('/app/output/b.txt','w').write('7 9')"), None, shell("open('/app/output/b.txt','w').write('7 8 9')"), None, READ, None]
    script, trace = play(tmp_path, monkeypatch, SLIPS, lambda n, messages, tools: next(notes) if tools is None else plan.pop(0))
    text = check_text(script)
    assert PICTURES.strip() in text and "- /app/files/p1.png page 1: No. 7, total 10" in text
    assert "- /app/files/p3.png page 1: no notes" in text
    assert trace["extra"]["status"] == "completed" and (tmp_path / "output" / "b.txt").read_text() == "7 8 9"


def test_the_list_of_pictures_stays_short():
    state = state_for(TASK)
    state.outputs = {"/app/output/b.txt": ""}
    state.pictures["one page 1"] = True
    assert not state.gaps()  # a single picture needs no list
    for i in range(50):
        state.pictures[f"p{i} page 1"], state.notes[f"p{i} page 1"] = True, "word " * 1000
    assert 1000 < len(state.gaps()) < 9000
