"""What a saved result says was done to records, compared with what the screen showed. No task knowledge here.

Where a task asks to approve or refuse records, a result may only report as approved or refused what a screenshot confirmed. The words
of the result's own keys and values say what it reports, so any form the task asks for is read: lists under a key, a reason per
record, rows with a state, counts. An assessment ("result: refused") is no report of an action, so it is questioned but never taken out.
"""

import csv
import io
import json
import re
from dataclasses import dataclass, field

from .decisions import CODE, fold, plain, subject

FAMILIES = {  # refusals first, because "not approved" contains an approval
    "refused": re.compile(r"\b(khong (phe |duoc )?duyet|khong chap (thuan|nhan)|khong dong y|tu choi|bac bo|reject(ed|s|ion|ions)?|decline[ds]?|refuse[ds]?|refusals?|"
                          r"den(y|ied)|not approved?|disapproved?)\b"),
    "approved": re.compile(r"\b(duyet|chap thuan|chap nhan|dong y|approve[ds]?|approvals?|accept(ed|s)?)\b"),
    "removed": re.compile(r"\b(xoa|huy|delete[ds]?|remove[ds]?|cancel(led|ed|s)?)\b"),
    "paid": re.compile(r"\b(thanh toan|hoan tien|chuyen tien|pay|paid|refund(ed|s)?)\b")}
CLAIMED = """A result is about to report this as done:
- record: {record}
- outcome: {outcome}

What does this screen show? done is yes only if words on it say that this very record has this state now. It is no if they give it another
state, such as waiting. It is unclear if this record or its state is not in the image. In shown give these words exactly."""
# A record that waits, or who, when and up to which limit: none of these says that something was done.
OTHER = re.compile(r"\b(cho|dang|chua|can|se|nguoi|ngay|gio|han muc|quy che|quy trinh|pending|await(ing)?|waiting|to be|not yet|yet to|by|date|time|at|limit|policy)\b")
ASSESSED = re.compile(r"\b(ket qua|ket luan|danh gia|de xuat|quyet dinh|kien nghi|results?|conclusion|assessment|decision|recommend(ed|ation)?|verdict|finding)\b")
COUNT = re.compile(r"\b(so (don|phieu|luong|ho so|yeu cau|ban ghi|muc)|count|number of|how many|quantity)\b")
WHY = re.compile(r"\b(ly do|ma tu choi|reason|code|ghi chu|note|comment)\b")
NAME = re.compile(r"\b(id|ma|so|code|number|no|ten|name|record|ref|reference)\b")
TIMES = 12  # looks at the screen for reports without an action, per task


def words(text):
    """A key as plain words: approved_ids, approvedIds and "Approved IDs" are the same."""
    return fold(re.sub(r"(?<=[a-z])(?=[A-Z])", " ", str(text)).replace("_", " ").replace("-", " "))


def family(text):
    """What a key or a state says was done, or an empty text."""
    text = words(text)
    return "" if OTHER.search(text) else next((name for name, found in FAMILIES.items() if found.search(text)), "")


def done_as(outcome):
    """The same for the outcome of a decision, which may name codes and limits as well."""
    text = words(CODE.sub(" ", outcome))
    return next((name for name, found in FAMILIES.items() if found.search(text)), "")


def state(value):
    """What a value says if it is nothing but a state, such as "Rejected" or "đã duyệt"."""
    return family(value) if isinstance(value, str) and len(words(value).split()) <= 4 and not re.search(r"\d", value) else ""


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _named(row):
    """The record a row is about: a value under a key like id or number, otherwise the first text with a digit."""
    texts = [(k, v) for k, v in row.items() if isinstance(v, (str, int)) and not isinstance(v, bool) and str(v).strip()
             and not state(v) and not WHY.search(words(k)) and not family(k)]
    return next((str(v) for k, v in texts if NAME.search(words(k)) and re.search(r"\d", str(v))),
                next((str(v) for k, v in texts if isinstance(v, str) and re.search(r"\d", v)),
                     next((str(v) for k, v in texts if NAME.search(words(k))), "")))


def claims(node, box=None, at=None, said=""):
    """Everything a result reports as done, as dicts with record, family, the code if there is one, and where it stands. Entries
    without a record are numbers about a family, such as a sum of what was approved, or the empty place for its records."""
    if isinstance(node, dict):
        does, by = next(((f, k) for k, v in node.items() if (f := state(v)) and not WHY.search(words(k)) or v is True and (f := family(k))), ("", ""))
        by_record = said and any(re.search(r"\d", str(k)) for k in node)  # {"R-7": "CODE"}, where the keys are the records
        name = at if isinstance(at, str) and re.search(r"\d", at) else "" if by_record else _named(node)  # {"R-7": {"status": ...}}
        if name and (does or said):
            code = next((v for k, v in node.items() if isinstance(v, str) and v.strip() and WHY.search(words(k)) and not (str(v) == name)), "")
            return [{"record": name, "family": does or said, "code": code, "box": box, "at": at,
                     "assessed": bool(not said and ASSESSED.search(words(by)))}]
        found = []
        for key, value in node.items():
            here = family(key) if isinstance(value, (dict, list)) or not WHY.search(words(key)) else ""
            if state(value) and re.search(r"\d", str(key)):
                found.append({"record": str(key), "family": state(value), "code": "", "box": node, "at": key})
            elif said and not here and (value is None or isinstance(value, str)):
                found.append({"record": str(key), "family": said, "code": value or "", "box": node, "at": key})
            elif here and isinstance(value, (dict, list)):
                found += [{"record": "", "family": here, "box": node, "at": key, "value": None}, *claims(value, node, key, here)]
            elif said and not here and _number(value) and re.search(r"\d", str(key)):
                found.append({"record": str(key), "family": said, "code": "", "box": node, "at": key})
            elif (here := here or said) and _number(value):
                found.append({"record": "", "family": here, "box": node, "at": key, "value": value})
            elif here and isinstance(value, str) and re.search(r"\d", value):
                found += [{"record": r, "family": here, "code": "", "box": node, "at": key, "text": True}
                          for r in re.findall(r"[^\W_][\w./-]*\d[\w-]*|\d[\w-]*", value)]
            elif isinstance(value, (dict, list)):
                found += claims(value, node, key, said if re.search(r"\d", str(key)) or not here else here)
        return found
    if isinstance(node, list):
        found = []
        for i, value in enumerate(node):
            if isinstance(value, (dict, list)):
                found += claims(value, node, i, said)
            elif said and isinstance(value, (str, int)) and not isinstance(value, bool) and str(value).strip():
                found.append({"record": str(value), "family": said, "code": "", "box": node, "at": i})
        return found
    return []


def decides(task):
    """Whether a task asks to approve or refuse records. If it only asks what the records say, a result reports states and no actions."""
    text = fold(re.sub(r"```.*?```|`[^`\n]*`", " ", task, flags=re.S))
    text = re.sub(r"\b(trinh|da|cho|dang|chua|duoc|bi|phan mem|ung dung|he thong|quy che|quy trinh|quy dinh|nguoi|muc|tab|been|was|were|is|are|already|"
                  r"get|gets|got) (phe )?(duyet|tu choi|approved|rejected)\b", " ", text)
    return bool(re.search(r"\b(duyet|phe duyet|tu choi|bac bo|approve|reject|decline|refuse|deny)\b", text))


def same(claim, result):
    """Whether a reported record is the one of a decision. A name may be part of a longer description."""
    name = fold(claim["record"])
    return subject(claim["record"]) == subject(result["record"]) or not re.search(r"\d", name) and len(name) > 3 and f" {name} " in f" {fold(result['record'])} "


@dataclass
class Seen:
    """What is known of the records when a result is read."""
    results: list  # decisions carried out, each with the state the screen showed
    undecided: list = field(default_factory=list)  # records whose decision was stopped
    decides: bool = True  # the task asks to approve or refuse


def acts(found):
    """Whether a result reports what was done, and not only what the model thinks of the records."""
    return any(not c.get("assessed") for c in found)


def judge(found, seen):
    """Split what a result reports into (false, doubtful, wrong codes with the right one, confirmed decisions it leaves out)."""
    sure = [r for r in seen.results if r["state"] == "confirmed" and done_as(r["outcome"])]
    named = [c for c in found if c["record"]]
    of = lambda c: [r for r in sure if same(c, r) and done_as(r["outcome"]) == c["family"]]
    against = lambda c: any(same(c, r) and (done_as(r["outcome"]) == c["family"] if r["state"] != "confirmed" else c["family"] in ("approved", "refused")
                                            and done_as(r["outcome"]) in ("approved", "refused")) for r in seen.results) or any(
        same(c, {"record": u}) for u in seen.undecided)
    asked = lambda c: seen.decides and c["family"] in ("approved", "refused")
    false = [c for c in named if not of(c) and not c.get("assessed") and (against(c) or asked(c))]
    doubt = [c for c in named if not of(c) and c.get("assessed") and (against(c) or asked(c))]
    wrong = [(c, r["code"]) for c in named for r in of(c)[:1] if r.get("code") and c.get("code") and not re.search(r"\s", c["code"].strip())
             and plain(c["code"]) != plain(r["code"])]
    places = {c["family"] for c in found if not c.get("assessed") and (c["record"] or c["value"] is None)}  # a count names no records
    absent = [r for r in sure if done_as(r["outcome"]) in places and not any(r in of(c) for c in named)]
    return false, doubt, wrong, absent


def correct(data, seen):
    """Take out of a result what no screenshot confirmed, and put in the code a decision was really carried out with. Returns
    what was false, what could not be taken out, what is left out, and which numbers have to be worked out again."""
    found = claims(data)
    false, doubt, wrong, absent = judge(found, seen)
    stuck, lists = [], {}
    for c, code in wrong:
        row = c["box"][c["at"]] if isinstance(c["box"][c["at"]], dict) else None
        if row is not None:
            row[next(k for k, v in row.items() if v == c["code"])] = code
        else:
            c["box"][c["at"]] = code
    for c in false:
        if c["box"] is None:
            stuck.append(c)
        elif c.get("text"):
            parts = [p for p in re.split(r"\s*[,;\n]\s*", c["box"][c["at"]]) if fold(c["record"]) not in fold(p)]
            c["box"][c["at"]] = ", ".join(parts)
        elif isinstance(c["box"], dict):
            c["box"].pop(c["at"], None)
        else:
            lists.setdefault(id(c["box"]), (c["box"], set()))[1].add(c["at"])
    for box, gone in lists.values():
        box[:] = [v for i, v in enumerate(box) if i not in gone]
    sums = []
    for c in found:  # numbers about what was approved or refused
        if c["record"] or not c.get("value") or not seen.decides or c["family"] not in ("approved", "refused"):
            continue
        held = [r for r in seen.results if done_as(r["outcome"]) == c["family"] and r["state"] != "not done"]
        sure = sum(r["state"] == "confirmed" for r in held)
        if not held:
            c["box"][c["at"]] = 0  # a sum or a count of nothing
            false.append({**c, "record": str(c["at"])})
        elif any(o["family"] == c["family"] for o in false) or COUNT.search(words(c["at"])) and c["value"] != sure:
            sums.append(f"{c['at']} ({sure} {c['family']} on the screen)")
    return {"false": false, "doubt": doubt, "stuck": stuck, "wrong": wrong, "absent": absent, "sums": sums, "acts": acts(found)}


def table(text):
    """A CSV result as rows that know their line, or None if its lines cannot be taken out one by one."""
    try:
        dialect = csv.Sniffer().sniff(text.split("\n", 1)[0] or ",", ",;\t|")
        rows = list(csv.reader(io.StringIO(text), dialect))
    except csv.Error:
        return None
    lines = text.splitlines(keepends=True)
    return (lines, [dict(zip(rows[0], r)) for r in rows[1:]]) if len(rows) == len(lines) > 0 else None


def revise(path, text, seen):
    """The corrected text of one output with what was found in it, or None if the file says nothing about decisions."""
    if path.endswith(".csv"):
        parts = table(text.removeprefix("\ufeff"))
        if not parts:
            return None
        lines, rows = parts
        every = claims(rows)
        false, doubt, _, absent = judge(every, seen)
        gone = {c["at"] + 1 for c in false}
        notes = {"false": false, "doubt": doubt, "stuck": [], "wrong": [], "absent": absent, "sums": [], "acts": acts(every)}
        return ("".join(line for i, line in enumerate(lines) if i not in gone) if gone else text), notes
    try:
        data = json.loads(text.removeprefix("\ufeff"))
    except ValueError:
        return None
    if not claims(data):
        return None
    before = json.dumps(data)
    notes = correct(data, seen)
    return (json.dumps(data, ensure_ascii=False, indent=2) if json.dumps(data) != before else text), notes
