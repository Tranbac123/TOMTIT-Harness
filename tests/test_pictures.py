"""Pictures leave the history, what they show stays. Synthetic pictures and scripted replies only."""

import json

from PIL import Image
from test_progress import play, shell

TASK = "Read the pictures in /app/files/ such as /app/files/p1.png and write their totals to /app/output/b.txt"


def pictures(tmp_path, count):
    (tmp_path / "files").mkdir()
    for i in range(1, count + 1):
        Image.new("RGB", (40, 40), (i * 20, 0, 0)).save(tmp_path / "files" / f"p{i}.png")


def shown(messages):
    return [m["content"][0]["text"].split(" page")[0] for m in messages if isinstance(m["content"], list)]


def test_notes_replace_a_picture_and_are_served_again(tmp_path, monkeypatch):
    pictures(tmp_path, 4)
    view = lambda i, **args: ("view_image", {"path": f"/app/files/p{i}.png", **args})
    plan = [view(1), view(2), view(3), view(4), view(1), view(1, original=True),
            shell("open('/app/output/b.txt','w').write('10 20 30 40')"), None,
            shell("print(open('/app/output/b.txt').read())"), None]
    asked = []
    def replies(n, messages, tools):
        if tools is None:  # the side question sees one picture and the task, nothing else
            assert len(messages) == 1 and TASK in messages[0]["content"][0]["text"]
            asked.append(messages[0]["content"][1]["image_url"]["url"])
            return f"Total {len(asked)}0"
        return plan.pop(0)
    script, trace = play(tmp_path, monkeypatch, TASK, replies)
    assert trace["extra"]["status"] == "completed" and not plan
    # Every picture was noted once, although the first one was shown twice.
    assert len(asked) == len(set(asked))
    main = [m for names, m in script.seen if names]
    assert all(len(shown(m)) <= 2 for m in main)
    after = main[4]  # four pictures were viewed
    assert shown(after) == ["Image /app/files/p3.png", "Image /app/files/p4.png"]
    assert "Image /app/files/p1.png page 1" in str(after) and "Notes made from it:]\\nTotal 10" in str(after)
    assert "was viewed before. Notes made from it:\nTotal 10" in main[5][-1]["content"]  # no picture is sent again
    assert shown(main[6])[-1] == "Image /app/files/p1.png"  # the original on request
    notes = [e for s in trace["steps"] for e in (s.get("extra") or {}).get("located", [])]
    assert notes[0]["target"] == "notes of /app/files/p1.png page 1" and notes[0]["answer"] == "Total 10"


def test_two_pictures_need_no_notes(tmp_path, monkeypatch):
    pictures(tmp_path, 2)
    plan = [("view_image", {"path": "/app/files/p1.png"}), ("view_image", {"path": "/app/files/p2.png"}),
            shell("open('/app/output/b.txt','w').write('1 2')"), None, shell("print(open('/app/output/b.txt').read())"), None]
    def replies(n, messages, tools):
        assert tools is not None
        return plan.pop(0)
    script, trace = play(tmp_path, monkeypatch, TASK, replies)
    assert trace["extra"]["status"] == "completed" and len(shown(script.seen[-1][1])) == 2


def test_a_failed_note_leaves_the_picture_available(tmp_path, monkeypatch):
    pictures(tmp_path, 3)
    plan = [("view_image", {"path": f"/app/files/p{i}.png"}) for i in (1, 2, 3, 1)]
    plan += [shell("open('/app/output/b.txt','w').write('1')"), None, shell("print(open('/app/output/b.txt').read())"), None]
    def replies(n, messages, tools):
        if tools is None:
            raise TimeoutError
        return plan.pop(0)
    script, trace = play(tmp_path, monkeypatch, TASK, replies)
    assert trace["extra"]["status"] == "completed"
    assert "View it again if needed" in json.dumps(script.seen[-1][1])
    assert shown([m for names, m in script.seen if names][4])[-1] == "Image /app/files/p1.png"
