"""Decisions about records on a screen: the rules in their exact words, and a check of a decision before it is carried out.

No rule, code or value of any task stands here. The rules come from the documents of the running task, each with its source.
What is certain is decided by comparison: a reason code that no rule contains, rules that were not read, or that break off. Whether
facts support a decision is asked of the model in a separate request that sees only rules and facts, so nothing it remembers wrongly
can enter. A decision that depends on rules is carried out only with their support. Otherwise the record stays undecided.
"""

import json
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, field

from .ledger import times_asked

# Words of interfaces in general, for controls that change a record and for links that open a document.
COMMIT = re.compile(r"\b(duyệt|chấp thuận|chấp nhận|đồng ý|từ chối|xác nhận|gửi|lưu|xóa|xoá|hủy|huỷ|thanh toán|hoàn tiền|chuyển tiền|"
                    r"approve|accept|reject|decline|refuse|confirm|submit|send|save|delete|remove|pay|refund)\b", re.I)
BUTTON = re.compile(r"\b(nút|button|btn)\b", re.I)
# "Trình duyệt" is the web browser, except as the label of a button, where it means "submit for approval".
BROWSER = re.compile(r"(?<!nút )(?<!button )(?<!btn )\btrình duyệt\b|\b(quay lại|trở lại|đóng|mở|tải lại)\s+trình duyệt\b", re.I)
# Controls that only move through pages. What they lead to ("back to the list of approvals") is no decision.
AWAY = re.compile(r"[\W_]*(quay lại|quay về|trở lại|trở về|về|back|go back|return to|forward|previous|next|trước|sau|tiếp theo|đóng|close|"
                  r"tải lại|làm mới|reload|refresh|trang|page|trang chủ|home|zoom|phóng to|thu nhỏ|menu)\b", re.I)
QUOTED = re.compile(r'"([^"]{1,80})"|“([^”]{1,80})”|\'([^\']{1,80})\'')
DOCUMENT = re.compile(r"\b(quy chế|quy định|quy trình|quy tắc|chính sách|nội quy|điều khoản|hướng dẫn|policy|policies|rules?|regulations?|"
                      r"terms|guidelines?|manual|pdf)\b", re.I)
CODE = re.compile(r"\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+\b")
PLACE = re.compile(r"\b(dòng|hàng|cột|ô|liên kết|mục|thẻ|trạng thái|trang|bộ lọc|link|row|column|cell|tab|menu|status|filter|heading|tiêu đề)\b", re.I)
REASON = re.compile(r"\b(lý do|mã từ chối|reason|rejection code)\b", re.I)
REASON_CODE = re.compile(r"\b(mã lý do|mã từ chối|reason code|rejection code|code of the reason)\b", re.I)
OPENS = re.compile(r"\W*(dropdown|combobox|select box|ô chọn|hộp chọn|danh sách chọn)\b(?!.*\b(option|mục|lựa chọn)\b)", re.I)
SEARCH = re.compile(r"\b(tìm|tìm kiếm|lọc|bộ lọc|search|find|filter)\b", re.I)
PARTS = ("record", "outcome", "rule", "observed")
MISSING = "no decision given"
# Without accents, because models also write "tu choi". A verdict on a record depends on rules, saving a form does not.
VERDICT = re.compile(r"\b(duyet|chap thuan|chap nhan|dong y|tu choi|bac bo|approve[ds]?|accept(?:ed|s)?|reject(?:ed|s)?|decline[ds]?|refuse[ds]?|den(?:y|ied))\b")
REFUSAL = re.compile(r"\b(khong duyet|khong chap thuan|tu choi|bac bo|reject(?:ed|s)?|decline[ds]?|refuse[ds]?|den(?:y|ied)|not approved?)\b")
FINAL = re.compile(r"\b(xoa|huy|thanh toan|hoan tien|chuyen tien|delete|remove|pay|refund)\b")
RULES = re.compile(r"\b(quy chế|quy định|quy trình|quy tắc|chính sách|nội quy|điều khoản|policy|policies|rules?|regulations?|guidelines?)\b", re.I)
GAP = re.compile(r"\[\?\]|\[More text at offset=\d+\]")  # what a copy could not read, and the rest of a file that was not read
REFUSALS, CHECKED, PAGES, SHARE = 2, 40, 12, 20000  # refusals with a way out, checks and copied pages per task, characters of rules in one check
TRIES = 4  # checks of decisions about one record. Evidence is looked for that often, then the record stays undecided

COPY = """Copy the text of the document in this picture word for word, line by line, with every heading, number and code exactly as
written. Leave out the menus and bars of the program around it. Write [?] after anything you cannot read for certain, and at the end
if the last sentence breaks off at the edge of the picture. Answer only
NONE if the picture shows no document with text, such as a page that is still loading, or a list of records."""

JUDGE = {"type": "function", "function": {
    "name": "judge",
    "description": "Say whether the decision follows from the rules and the facts.",
    "parameters": {"type": "object", "properties": {
        "clause": {"type": "string", "description": "The sentence of the rules that decides this case, word for word."},
        "reason": {"type": "string", "description": "One sentence: each condition of the clause and the fact that meets or misses it."},
        "follows": {"type": "string", "enum": ["yes", "no", "unclear"]},
        "look": {"type": "string", "description": "Only for unclear: the fact to look at again."}},
        "required": ["clause", "reason", "follows"], "additionalProperties": False},
}}
QUESTION = """Someone is about to carry out a decision that cannot be undone. Judge it by these rules only, word for word as they stand:

{rules}

The decision:
- record: {record}
- outcome: {outcome}
- reason code: {code}
- reason given: {rule}
- facts seen on the screen: {observed}

Find the clauses that apply and compare each of their conditions with the facts. Only what the rules demand counts: something that
is missing on the screen is no fault if no rule asks for it, also if the reason given says so. If several clauses apply, follow the
order the rules state. A reason code has to be the one the rules give for exactly this case: that it stands somewhere in the rules is not
enough. Answer no if a fact contradicts the reason, or the rules lead to another outcome or code. Answer unclear if a fact the
rules need is not given, or if no clause covers the case. Otherwise answer yes."""


REPORT = {"type": "function", "function": {
    "name": "report",
    "description": "Say what the screen shows about one record.",
    "parameters": {"type": "object", "properties": {
        "shown": {"type": "string", "description": "The words on the screen that show the state of this record, exactly. Empty if none do."},
        "done": {"type": "string", "enum": ["yes", "no", "unclear"]}},
        "required": ["shown", "done"], "additionalProperties": False},
}}
LOOK = """A button was pressed to do this:
- record: {record}
- outcome: {outcome}

What does this screen show? done is yes only if a state, a message or a row of this very record says that the outcome took effect.
It is no if the record still has its old state, or if the page still asks to confirm or to fill in something. It is unclear if this
record or its state is not in the image. Do not conclude anything from the button having been pressed."""


FORM = """A button is about to be pressed on this screen to do this:
- record: {record}
- outcome: {outcome}
- reason code: {code}

Look only for the place on this screen where the reason of this decision stands or is entered: a field, a row or a list. done is yes if this
very code stands there or is chosen there. It is no if there is such a place and it is empty or holds something else. It is unclear if this
screen has no such place. In shown give the words of that place, with what it holds."""
ASKS = re.compile(r"\?|\b(xác nhận|bạn sắp|chắc chắn|có muốn|confirm|are you sure|about to|really|proceed)\b", re.I)  # a page that asks before it acts
LEAVE = re.compile(r"\W*(hủy|huỷ|hủy bỏ|huỷ bỏ|cancel|không|no|đóng|close|quay lại|trở lại|back)\W*", re.I)  # its button that does nothing


def plain(text):
    return " ".join(re.findall(r"\w+", unicodedata.normalize("NFC", text).casefold()))


def fold(text):
    """Small letters without accents, with single spaces."""
    text = unicodedata.normalize("NFD", text.casefold().replace("đ", "d"))
    return " ".join(re.findall(r"\w+", "".join(c for c in text if not unicodedata.combining(c))))


def stands(clause, text):
    """Whether a clause stands in a text. A few words may differ, because a quote joins lines and a copy misreads letters."""
    words, text = fold(clause).split(), f" {fold(text)} "
    parts = [" ".join(words[i:i + 3]) for i in range(max(1, len(words) - 2))]
    return bool(words) and sum(f" {p} " in text for p in parts) >= 0.7 * len(parts)


def gaps(pages):
    """Where the copied rules break off, as (words before it, whether the page ends there). A gap that another page fills is
    none, and neither is one after a finished sentence, such as a stamp that cannot be read."""
    texts, found = [f" {fold(GAP.sub(' gapmark ', t))} " for t in pages], []
    for i, page in enumerate(pages):
        for m in GAP.finditer(page):
            line = next((x for x in reversed(page[:m.start()].splitlines()) if x.strip()), "").rstrip()
            words, rest = fold(GAP.sub(" ", page[:m.start()])).split()[-4:], fold(GAP.sub(" ", page[m.end():])).split()
            if m[0][1] == "M":
                if page is pages[-1]:
                    found.append((" ".join(words), True))
                continue
            if len(line.split()) < 5 or line[-1:] in ".;!":
                continue
            before = f" {' '.join(words)} "
            filled = any(t.split(before, 1)[1].split()[:1] not in ([], ["gapmark"]) for j, t in enumerate(texts) if j != i and before in t)
            if not filled:
                found.append((" ".join(words), len(rest) < 5))
    return found


def labels(target):
    """The words a description puts in quotes, which are those on the control itself."""
    return [next(filter(None, m)) for m in QUOTED.findall(target)]


def navigates(target):
    """Whether a described control only moves through pages, tabs or the browser. Its own label decides, not what else is named."""
    named = labels(target)
    if named:
        return all(AWAY.match(n) for n in named)
    control = BUTTON.split(BROWSER.sub(" ", target), maxsplit=1)
    return bool(AWAY.match(control[-1]))


def changes(target):
    """Whether a described control is a button that changes something. The bare words of a verdict are taken for its button."""
    if not BUTTON.search(target):
        bare = labels(target) or [target]
        return not PLACE.search(target) and any(re.fullmatch(rf"(khong |not )?{VERDICT.pattern}( \w+)?", fold(n)) for n in bare)
    if navigates(target):
        return False
    quoted = " ".join(labels(target))
    return bool(COMMIT.search(quoted) or COMMIT.search(BROWSER.sub(" ", QUOTED.sub(" ", target))))


def reason_code(action):
    """The complete reason code an action types or chooses, whatever it looks like, or an empty text."""
    target = action.get("target", "")
    if action["do"] == "type":
        text = action["text"].strip()
        if SEARCH.search(target):
            return ""
        if REASON_CODE.search(target):
            return text  # the field takes a code, so all of the text is one
        looks = not re.search(r"\s", text) and re.search(r"[A-Z\d_]", text)
        other = [n for n in labels(target) if not REASON.search(n)]  # a field with another name holds no reason
        return text if looks and REASON.search(target) or CODE.fullmatch(text) and not other else ""
    if action["do"] not in ("click", "double_click") or re.search(r"\b(dòng|hàng|cột|liên kết|link|row|column|tab)\b", target, re.I):
        return ""
    if OPENS.match(target):
        return ""  # the list is opened, and what it shows now is not chosen yet
    chosen = [n for n in labels(target) if not REASON.search(n)] if REASON.search(target) and not BUTTON.search(target) else []
    return chosen[0].strip() if chosen else next(iter(CODE.findall(target)), "")


def loose_code(action):
    """A word typed without naming a reason field, which may still be a code: "AB", "Q17". Empty for items of other fields."""
    text, target = action.get("text", "").strip(), action.get("target", "")
    other = SEARCH.search(target) or [n for n in labels(target) if not REASON.search(n)]
    return text if action["do"] == "type" and not other and re.fullmatch(r"(?=\S*[A-Z_])\S{1,40}", text) else ""


def stated_codes(stated):
    """The reason codes a decision names: the one given as code, otherwise every word of the outcome of a refusal that looks like one."""
    if stated.get("code"):
        return {stated["code"]}
    found, own = set(CODE.findall(stated["outcome"])), fold(stated["record"])
    if REFUSAL.search(fold(stated["outcome"])) and re.search(r"[^\W\d_A-Z]*[a-zà-ỹ]", stated["outcome"]):
        found |= set(re.findall(r"(?<![\w.-])(?=[\w.-]*[A-Z])(?=\S\S)[A-Z0-9]+(?:[-_.][A-Z0-9]+)*(?![\w-]|\.\w)", stated["outcome"]))
    return {c for c in found if fold(c) not in own}


def deciding(action):
    """Whether an action decides about a record: a reason code is typed or chosen, or a button is pressed that changes something."""
    return bool(reason_code(action) or presses(action))


def presses(action):
    """Whether an action changes a record: a button that does, or a card that is moved to a verdict."""
    return (action["do"] in ("click", "double_click") and changes(action.get("target", ""))
            or action["do"] == "drag" and bool(VERDICT.search(fold(action.get("to_target", "")))))


def committing(action):
    """Whether an action, once carried out, may have changed the record of the current decision."""
    return presses(action) or action["do"] == "key" and action["key"] in ("Return", "KP_Enter")


def holds(text, code):
    """Whether a text contains exactly this code: not as part of a longer one, and not in other letters. A bare number has to be
    named as a code, or to begin a line, because numbers stand everywhere."""
    whole = r"(?<![\w-])(?<!\w[./])" + r"\s+".join(map(re.escape, code.split())) + r"(?![\w-]|[./]\w)"
    if not re.search(r"[^\W\d_]", code):
        whole = rf"(?:\b(?:mã|mã lý do|code|reason|lý do)\W{{0,3}}|(?m:^)[^\w\n]*){whole}"
    return bool(code and re.search(whole, unicodedata.normalize("NFC", text), re.I if not re.search(r"[^\W\d_]", code) else 0))


def parsed(raw):
    """The stated decision as four texts."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            raw = None
    if not isinstance(raw, dict) or any(not isinstance(raw.get(p), str) or not raw[p].strip() for p in PARTS):
        raise ValueError("Nothing was done. decision needs record, outcome, rule and observed, each a text.")
    code = raw.get("code") if isinstance(raw.get("code"), str) else ""
    code = "" if plain(code) in ("", "none", "không", "không có", "n a", "null") else unicodedata.normalize("NFC", code.strip())[:120]
    return {**{p: raw[p].strip()[:1200] for p in PARTS}, **({"code": code} if code else {}),
            **({"repeat": raw["repeat"]} if raw.get("repeat") else {})}


def subject(record):
    """What identifies a record: the first part of its name with a digit, so "R-7" and "request R-7" are the same."""
    found = re.search(r"[^\W_][\w./-]*\d[\w-]*|\d[\w-]*", record)
    return fold(found[0] if found else record)


@dataclass
class Decisions:
    task: str = ""
    sources: dict = field(default_factory=dict)  # where rules stand -> their pages in exact words
    current: dict | None = None  # the checked decision, valid until the screen moves on to something else
    refused: Counter = field(default_factory=Counter)
    undecided: dict = field(default_factory=dict)  # record -> the decision that lacks evidence, why, and how often it was tried
    answers: dict = field(default_factory=dict)  # question -> objection, so the same words are not asked twice
    agreed: set = field(default_factory=set)  # questions the rules were found to support, for the next page of the same decision
    entered: str = ""  # the reason code that was typed or chosen and showed on the screen
    entered_for: str = ""  # the record it was entered for, empty if the step named none
    entered_as: bool = False  # it was entered in a place named as the one for the reason
    asking: str = ""  # record of the decision that the page now on the screen asks to confirm
    typed: str = ""  # a code typed without naming its field. It counts once a record is refused with it
    checks: int = 0
    pages: int = 0
    results: dict = field(default_factory=dict)  # record -> outcome, how often it was seen as done, and what the screen shows
    reminded: int = 0  # times finishing was put off because a result was not seen
    log: list = field(default_factory=list)  # every decision with what the check said, for the trajectory

    def keep(self, source, text):
        """Keep the words of a rule document with its source, page by page."""
        pages = self.sources.setdefault(source, [])
        if text.strip() and not any(plain(text) in plain(p) and len(GAP.findall(text)) >= len(GAP.findall(p)) for p in pages):
            pages.append(text.strip()[:SHARE])

    def authority(self):
        """The texts that may name a reason code: what the task says, without the forms it shows, and the rules read so far."""
        forms = re.compile(r"```[^\n`]*\n\s*[{\[].*?```", re.S)  # "REASON_CODE" in the form of a result is a placeholder
        return [forms.sub(" ", self.task), *(p for pages in self.sources.values() for p in pages)]

    def codes(self):
        return {c for text in self.authority() for c in CODE.findall(text)}

    def unknown(self, codes):
        """Those of the codes that no authoritative text contains. A code found there exists. Whether it fits is asked separately."""
        return sorted(c for c in codes if not any(holds(text, unicodedata.normalize("NFC", c)) for text in self.authority()))

    def rules(self, stated=None):
        """What a decision is judged by: the documents read, and words of the task that the decision quotes. The task alone counts
        only if it does not point to rules somewhere else."""
        parts = [f"=== {source} ===\n" + "\n".join(pages) for source, pages in self.sources.items() if pages]
        if not parts and not RULES.search(self.task):
            parts = ["=== the task ===\n" + self.authority()[0]]
        elif parts and stated and stands(stated["rule"], self.task):
            parts.append("=== the task ===\n" + stated["rule"])
        return "\n\n".join(parts)[:SHARE]

    def lacking(self, stated):
        """Why the rules read so far cannot carry this decision, with a way to get what is missing. Empty if they can."""
        if not self.rules():
            return ("The rules the task points to have not been read. Open their document. If the page looks empty, wait until it has loaded, "
                    "scroll up to its first line and use zoom, then read to its end.")
        for words, ends in gaps([p for pages in self.sources.values() for p in pages]):
            if ends or f" {words} " in f" {fold(stated['rule'])} ":
                return (f"The rules break off after \"{words}\". Open the document again and scroll or zoom until the text after these words is "
                        "readable, up to its end.")
        return ""

    @property
    def open(self):
        """Decisions carried out whose result no screenshot has shown."""
        return [r for r in self.results.values() if r["state"] != "confirmed"]

    def carried_out(self):
        """A button was pressed for the current decision. That alone says nothing about its result."""
        found = self.results.setdefault(plain(self.current["record"]), {"times": 0, "steps": 0})
        if found.get("outcome") != self.current["outcome"]:
            found["times"] = 0
        found.update(record=self.current["record"], outcome=self.current["outcome"], state="unknown", shown="", steps=found["steps"] + 1)
        found.pop("code", None)
        if codes := sorted(stated_codes(self.current)):
            found["code"] = codes[0]
        return found

    async def observe(self, found, look):
        """Take the state of a record from a screenshot. Without words on the screen nothing counts as confirmed."""
        answer = await look(LOOK.format(**found)) if look else None
        done, shown = (answer.get("done"), str(answer.get("shown") or "").strip()[:300]) if isinstance(answer, dict) else (None, "")
        self.asking = found["record"] if done == "no" and ASKS.search(shown) else ""
        if done == "yes":
            self._forget()
        if answer is not None and done != "no":
            self.current = None  # pressing once more needs a new decision, unless the screen says that it is not done
        if done == "yes" and shown:
            found.update(state="confirmed", shown=shown, times=found["times"] + 1)
            return f"\n[Seen on the screen: {found['record']}: {shown}]"
        found.update(state="not done" if done == "no" else "unknown", shown=shown)
        return f"\n[{found['record']}: " + (f"not done yet. The screen shows: {shown or 'the old state or a question'}. " if done == "no" else
            "the result is not visible. ") + ("The page asks to confirm. Compare every value it shows with your decision, above all the reason. If all "
            "are right, press its button. If one is missing or wrong, leave the page with its cancel or back button and correct the form first.]"
            if self.asking else "Do not take it for done. Look at the page that shows its state.]")

    async def _repeats(self, stated, look):
        """Stop a decision that already took effect, or whose earlier attempt may still have done so."""
        found = self.results.get(plain(stated["record"]))
        if not found or found["outcome"] != stated["outcome"] and found["state"] == "confirmed":
            return  # nothing happened yet, or a result that was seen is corrected
        if found["state"] == "unknown":
            await self.observe(found, look)
        if found["state"] == "unknown":
            raise ValueError(f"Nothing was done. A button for {found['record']} was pressed before and its result was not seen, so a second "
                             "time could do it twice. Open the list or the record so that its present state is on the screen, then decide.")
        if found["state"] == "confirmed" and found["times"] >= max(1, times_asked(stated.get("repeat"), self.task)):
            raise ValueError(f"Nothing was done. {found['record']} is done already, the screen showed: {found['shown']}. Go on with the next record.")

    def _refuse(self, about, reason):
        """Stop a step that depends on no rules, but only a limited number of times: the description may be wrong, not the step."""
        self.refused[about] += 1
        if self.refused[about] <= REFUSALS:
            raise ValueError("Nothing was done. " + reason)
        return "refused before, then carried out"

    def _stop(self, stated, reason):
        """Stop a decision that depends on rules, however often it is tried. First with a way to the evidence, then for good."""
        found = self.undecided.setdefault(subject(stated["record"]), {"record": stated["record"], "tries": 0})
        found.update(outcome=stated["outcome"], reason=reason[:400], tries=found["tries"] + 1)
        self.current = None
        if found["tries"] <= REFUSALS:
            raise ValueError("Nothing was done. " + reason)
        raise ValueError(f"Nothing was done. {reason} Without this evidence {stated['record']} stays undecided. Do not try another button, code "
                         "or reason to get past this. Go on with the next record, report this one as neither approved nor rejected, and name "
                         "it as unresolved.")

    @property
    def bound(self):
        """Whether rules play a part in this task: it points to them, or some were read."""
        return bool(RULES.search(self.task) or any(self.sources.values()))

    def depends(self, steps, stated):
        """Whether a step decides by rules: a verdict on a record, a reason code, or, where rules play a part, a payment or a removal.
        Filling in, saving and sending a form does not, unless the decision says that it carries a verdict."""
        texts = [fold(BROWSER.sub(" ", a.get("to_target") or a.get("target", ""))) for a in steps if a["do"] != "type" and not SEARCH.search(a.get("target", ""))]
        sure = any(REASON.search(a.get("target", "")) for a in steps if reason_code(a)) or stated and (
            stated.get("code") or VERDICT.search(fold(stated["outcome"])))
        return bool(sure or any(map(VERDICT.search, texts)) or self.bound and any(map(FINAL.search, texts)))

    def unseen_way(self, actions, typed):
        """A key or a bare position says nothing about the button it presses, so it is no way around a refused decision."""
        if typed != self.typed and not self.undecided:
            actions = actions[next(i for i, a in enumerate(actions) if loose_code(a)) + 1:]  # the field may be clicked first
        if (self.undecided or typed and self.bound) and not self.current and any(
                a["do"] == "key" and a["key"].split("+")[-1] in ("Return", "KP_Enter", "space") or
                a["do"] in ("click", "double_click", "drag") and "target" not in a for a in actions):
            raise ValueError("Nothing was done. A decision is still open" + "".join(f", {u['record']}" for u in self.undecided.values()) +
                             ". Until then click controls by naming them in target, without Return, space or positions.")

    def carried(self, acted, unseen=False, turned=False):
        """Take over what a step really did: a reason code counts as entered only if the screen showed a change."""
        moved = turned and any(a["do"] in ("click", "double_click", "key") for a in acted) and not any(map(committing, acted))
        if moved or any(a["do"] == "key" and a["key"].split("+")[-1] in ("Delete", "BackSpace") for a in acted):
            self._forget()  # another page or record, or a field that may be empty now
        for i, a in enumerate(acted):
            if (code := reason_code(a) or loose_code(a)) and not (unseen and i == len(acted) - 1):
                self.entered, self.entered_as = code, bool(REASON.search(a.get("target", "")))
                self.entered_for = subject(self.current["record"]) if self.current else ""
        if turned:
            self.asking = ""

    def _forget(self):
        self.entered, self.entered_for, self.entered_as = "", "", False

    def held(self, stated):
        """The code that was seen to be entered for the record of this decision, or an empty text."""
        return self.entered if not self.entered_for or self.entered_for == subject(stated["record"]) else ""

    def _with_code(self, stated, steps):
        """A refusal with the code that this step enters, or that was entered for this record before. The model may leave out the field for
        it, and then the rules would be asked about a refusal without a code. Codes that contradict each other stop the step."""
        now = {c for c in map(reason_code, steps) if c}
        named, before = stated_codes(stated), self.held(stated)
        if not REFUSAL.search(fold(stated["outcome"])):
            return stated
        if len(now) > 1:
            raise ValueError(f"Nothing was done. The step enters several reason codes: {', '.join(sorted(now))}. Enter the one the rules give for this case.")
        if not now and before and self.entered_as and named and fold(before) not in map(fold, named):
            raise ValueError(f"Nothing was done. The decision names {', '.join(sorted(named))}, but {before} was entered for this record. Enter the code the "
                             "rules give for this case, replacing what the field holds, then give the decision with it.")
        code = next(iter(now), before)
        return {**stated, "code": code} if code and not named else stated

    def leaving(self, actions):
        """Whether a step only leaves a page that asks to confirm. There "cancel" takes nothing back. Elsewhere it may cancel a record."""
        clicks = [a for a in actions if a["do"] in ("click", "double_click")]
        about = self.results.get(plain(self.asking), {}).get("outcome", "")
        return bool(self.asking and len(clicks) == 1 and all(a["do"] in ("click", "wait") for a in actions)
                    and LEAVE.fullmatch(" ".join(labels(clicks[0].get("target", ""))) or BUTTON.sub("", clicks[0].get("target", "")))
                    and not re.search(r"\b(huy|cancel)", fold(about)))

    async def _complete(self, stated, used, look):
        """Stop a refusal whose reason code is not on the form yet. The screen is asked, because some programs ask for it only afterwards."""
        codes = stated_codes(stated)
        if not codes or not look or used or self.held(stated) and fold(self.held(stated)) in map(fold, codes) or not REFUSAL.search(fold(stated["outcome"])):
            return
        about = "form of " + subject(stated["record"])
        if not self.asking and self.refused[about] >= REFUSALS:
            return
        code = ", ".join(sorted(codes))
        answer = await look(FORM.format(record=stated["record"], outcome=stated["outcome"], code=code))
        if not isinstance(answer, dict) or answer.get("done") != "no":
            return
        self.refused[about] += 1
        shown = str(answer.get("shown") or "").strip()[:200] or "an empty place"
        raise ValueError(f"Nothing was done. The reason {code} is not entered, the screen shows: {shown}. " + (
            "This page asks to confirm and would record the decision without it. Leave it with its cancel or back button, enter the code in the "
            "form, check that it stands there, and press the button again." if self.asking else
            "Enter the code first: type it with that field as target, or choose it from the list. Check that it stands there, then press the button."))

    async def allow(self, actions, raw, judge=None, look=None):
        """Check a step before anything of it happens. judge asks the model about the rules, look about the last screenshot. Both are
        None when no time is left for that."""
        if self.leaving(actions):
            self.current, self.typed = None, ""
            self._forget()  # the form may be empty again
            return
        typed = next(filter(None, map(loose_code, reversed(actions))), self.typed)
        self.unseen_way(actions, typed)
        await self._check(actions, raw, judge, look, typed)
        self.typed = typed if self.current is None else ""  # only what was really typed, and only until it is decided

    async def _check(self, actions, raw, judge, look, typed):
        steps = [a for a in actions if deciding(a)]
        if not steps:
            if any(a["do"] in ("click", "double_click", "drag") for a in actions):
                self.current = None  # the screen moves on, so the next decision is a new one
            return
        stated = parsed(raw) if raw else self.current
        if not self.depends(steps, stated) and all(a["do"] == "type" for a in steps):
            return  # perhaps an item or a place in a form, so nothing is asked yet
        if stated:
            stated = self._with_code(stated, steps)
        used = {c for c in map(reason_code, steps) if c}
        named = stated_codes(stated) if stated else set()
        binding = self.depends(steps, stated)
        if typed and not used and stated and REFUSAL.search(fold(stated["outcome"])) and fold(typed) not in fold(stated["record"]):
            used = {typed}
        if stated:
            del self.refused[MISSING]
            if named and used - named:
                raise ValueError(f"Nothing was done. The decision names {', '.join(sorted(named))}, the step uses "
                                 f"{', '.join(sorted(used - named))}. Give the decision that belongs to this step.")
            for a in filter(presses, steps):
                shown = fold(" ".join(labels(a.get("target", ""))) or a.get("to_target") or a.get("target", ""))
                if VERDICT.search(shown) and VERDICT.search(fold(stated["outcome"])) and bool(REFUSAL.search(shown)) != bool(
                        REFUSAL.search(fold(stated["outcome"]))):
                    raise ValueError(f"Nothing was done. The decision says {stated['outcome'][:80]!r}, but this step does the opposite. Give the "
                                     "decision that belongs to this step.")
        about, verdict = plain(stated["record"] + " " + stated["outcome"]) if stated else "codes " + " ".join(sorted(used)), ""
        if strange := self.unknown(used | named):
            reason = (f"{', '.join(strange)} stands in no rule read so far, in exactly these letters. If it is no reason code, leave it out of "
                      "the outcome. " + (
                f"The rules name {', '.join(sorted(self.codes()))}. Read them again." if self.codes() else
                "Never make up a code. Open the rule document of the application and read the clause to its end."))
            if not binding:
                verdict = self._refuse(about, reason)
            elif stated:
                self._stop(stated, reason)
            else:
                raise ValueError("Nothing was done. " + reason + " Without a code from the rules, leave the record undecided.")
        if stated and any(map(presses, steps)):
            await self._complete(stated, used - {typed}, look)
        if stated:
            if self.current and all(plain(self.current.get(p, "")) == plain(stated.get(p, "")) for p in ("record", "outcome", "code")):
                return
            await self._repeats(stated, look)
        if not stated:
            reason = ("This step decides about a record. Give decision with it: the record, the outcome, the clause of the "
                      "rules word for word, and every fact it depends on as the screen shows it.")
            if binding or self.bound:
                raise ValueError("Nothing was done. " + reason)
            self._refuse(MISSING, reason)
            self.log.append({"verdict": "not stated"})
            return
        if binding:
            verdict = await self._support(stated, judge)
            self.undecided.pop(subject(stated["record"]), None)
        elif any(self.sources.values()) and judge and self.checks < CHECKED:
            verdict = await self._objection(stated, judge) or verdict
        self.current = stated
        self.log.append({**stated, "verdict": verdict or "depends on no rules", "sources": [s for s, pages in self.sources.items() if pages]})

    async def _objection(self, stated, judge):
        """For a step that depends on no rules: it is stopped only if words of the rules speak against it."""
        self.checks += 1
        rules = self.rules(stated)
        answer = await judge(QUESTION.format(rules=rules, **{"code": "none", **stated}))
        if isinstance(answer, dict) and answer.get("follows") == "no" and stands(str(answer.get("clause") or ""), rules):
            self._stop(stated, f"The rules speak against this. They say: \"{str(answer['clause'])[:500]}\" {str(answer.get('reason') or '')[:400]}")
        return "no objection in the rules"

    async def _support(self, stated, judge):
        """Let a decision pass only if complete rules carry it and a separate check agrees with words that stand in them."""
        if reason := self.lacking(stated):
            self._stop(stated, reason)
        rules = self.rules(stated)
        question = QUESTION.format(rules=rules, **{"code": "none", **stated})
        if question in self.agreed:
            return "supported"  # the same rules, facts and decision, for example on the page that asks to confirm
        if question in self.answers:
            self._stop(stated, self.answers[question])
        key = "checks of " + subject(stated["record"])
        if self.refused[key] >= TRIES or self.checks >= CHECKED:
            self._stop(stated, "This was checked several times and the rules did not support it.")
        if not judge:
            self._stop(stated, "No time is left to check this against the rules. Save the outputs with what is done.")
        self.checks += 1
        answer = await judge(question)
        if not isinstance(answer, dict) or answer.get("follows") not in ("yes", "no", "unclear"):
            self._stop(stated, "The check against the rules gave no answer. Give the same decision once more.")
        clause, why = str(answer.get("clause") or ""), str(answer.get("reason") or "")[:400]
        if answer["follows"] == "yes" and stands(clause, rules):
            self.agreed.add(question)
            return "supported"
        self.refused[key] += 1
        if answer["follows"] == "no" and stands(clause, rules):
            reason = (f"The rules do not support this. They say: \"{clause[:500]}\" {why} Compare the record on the screen with these words and "
                      "decide again.")
        elif answer["follows"] == "unclear":
            reason = (f"One fact is open: {str(answer.get('look') or why)[:300]}. Look at it on the screen, zoom in if it is small, and give the "
                      "decision again with what you see. If the task itself states the rule, quote its sentence word for word.")
        else:
            reason = ("The check found no clause of the rules for this. Quote the clause that decides the case, word for word, from the rules or "
                      "the task, and every fact it needs.")
        if REFUSAL.search(fold(stated["outcome"])) and not stated_codes(stated):
            reason += " The check knew of no reason code. If the rules give one for this case, enter it and name it in code."
        self.answers[question] = reason
        self._stop(stated, reason)
