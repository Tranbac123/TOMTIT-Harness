"""Pictures leave the history, what they show stays. Synthetic pictures and scripted replies only."""

import json

from PIL import Image
from test_progress import WRITE, play, shell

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


def test_several_pictures_are_read_in_one_step(tmp_path, monkeypatch):
    """Small separate calls, one bad path among them, and the text is there again without another call."""
    pictures(tmp_path, 4)
    paths = [f"/app/files/p{i}.png" for i in (1, 2, 3)]
    plan = [("read_images", {"paths": paths + ["/app/files/none.png", paths[0]]}), ("view_image", {"path": paths[1]}),
            ("read_images", {"paths": [paths[0], "/app/files/p4.png#x"]}), ("read_images", {"paths": paths[:1], "look_for": "stamps"}),
            shell("open('/app/output/b.txt','w').write('6')"), None, shell("print(open('/app/output/b.txt').read())"),
            ("view_image", {"path": "/app/files/p4.png"}), None]
    def replies(n, messages, tools):
        return "Total 10" if tools is None else plan.pop(0)
    script, trace = play(tmp_path, monkeypatch, TASK, replies)
    notes = [m for names, m in script.seen if not names]
    assert len(notes) == 4 and all(len(m) == 1 for m in notes)  # three pictures, then one again with a special question
    assert "attention to: stamps" in str(notes[-1]) and "attention to" not in str(notes[0])
    main = [m for names, m in script.seen if names]
    first = main[1][-1]["content"]
    assert first.count("Total 10") == 3 and "none.png ===\nNot read: view_image needs the exact path" in first
    assert "viewed before" in main[2][-1]["content"] and "must be a number" in main[3][-1]["content"]
    located = trace["steps"][2]["extra"]["located"]
    assert len(located) == 3 and trace["extra"]["status"] == "completed"


def test_read_images_arguments(tmp_path, monkeypatch):
    pictures(tmp_path, 1)
    plan = [("read_images", {"paths": bad}) for bad in ("/app/files/p1.png", [], ["/app/files/p1.png"] * 9, [1])]
    script, trace = play(tmp_path, monkeypatch, TASK, lambda n, m, t: plan.pop(0) if plan else None if n > 5 else WRITE)
    assert all("read_images takes paths" in str(m) for _, m in script.seen[1:5])
