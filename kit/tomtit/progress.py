"""How long to go on, when the task is done, and when the run is going in circles. No task knowledge here."""

import json
import re
from collections import deque
from dataclasses import dataclass, field

STEPS, SCREEN_STEPS = 40, 90  # the plan. Productive runs get more, up to the ceiling
EXTENSION, CEILING = 10, 120
REVIEWS = (5, 5, 8, 8)  # steps without a change of the results before each review
RECOVERIES = 3  # the last one asks for the outputs only

REVIEW = {"type": "function", "function": {
    "name": "review",
    "description": "State for every requirement of the task whether it is met.",
    "parameters": {"type": "object", "properties": {"requirements": {
        "type": "array", "minItems": 1, "items": {"type": "object", "properties": {
            "requirement": {"type": "string", "description": "One explicit requirement of the task, in a few words."},
            "shown_by": {"type": "string", "description": "Quote the value or line of the saved output or the site that shows "
                                                          "it, from a tool result above. Code is no evidence. Empty if no result shows it."},
            "met": {"type": "boolean"}}, "required": ["requirement", "shown_by", "met"]}},
        "doubts": {"type": "array", "items": {"type": "string"},
                   "description": "Every value in the results above that does not fit the saved output or was left "
                                  "unexplained, such as a larger value than the reported maximum. Empty if there is none."}},
        "required": ["requirements", "doubts"], "additionalProperties": False},
}}
REVIEW_PROMPT = """The results are saved and have not changed for a while. Call review now. List each explicit requirement of
the task once: files, fields, formats, scope, exclusions, rules from documents, changes on the site. Set met to true
only if a tool result above already shows it. Do not add requirements the task does not state. Then compare the values
printed above with the saved output and name every contradiction in doubts."""


def body(text):
    """A result without the note about values that were not kept, which comes with every run of the same kind."""
    text = re.sub(r"\n\[Not kept: [^\n]*\]", "", text)
    return "\n".join(line.rstrip() for line in text.strip().splitlines())


def open_items(arguments):
    """Requirements and doubts a review leaves open. A claim without evidence counts as open."""
    args = json.loads(arguments)
    items, doubts = (args.get("requirements"), args.get("doubts") or []) if isinstance(args, dict) else (None, [])
    if isinstance(items, str):  # the list came as text
        items = json.loads(items if items.lstrip().startswith("[") else f"[{items}]")
    if not isinstance(items, list) or not items or not all(isinstance(i, dict) for i in items):
        raise ValueError("review needs requirements as a JSON array of objects.")
    return [str(i.get("requirement", ""))[:300] for i in items
            if i.get("met") is not True or not str(i.get("shown_by") or "").strip()] + [
        "explain or correct: " + str(d)[:300] for d in (doubts if isinstance(doubts, list) else [doubts])
        if len(str(d).strip()) > 5 and not re.match(r"(none|no |không có)", str(d).strip(), re.I)]


@dataclass
class Progress:
    limit: int = STEPS
    taken: int = 0
    recent: deque = field(default_factory=lambda: deque(maxlen=10))  # whether each step brought something new
    results: dict = field(default_factory=dict)  # result since the last change -> calls that brought it
    repeated: int = 0  # steps in a row that brought a result already known
    failures: int = 0  # steps in a row that failed or brought nothing new
    recoveries: int = 0
    unchanged: int = 0  # steps since the results of the task last changed
    reviews: int = 0
    digest: str = ""
    errors: set = field(default_factory=set)  # errors seen so far, without the output around them

    @property
    def left(self):
        return self.limit - self.taken

    def extend(self, remaining, pace):
        """More steps while there is time for them and the recent ones were useful."""
        if (self.left <= 5 and self.limit < CEILING and len(self.recent) == 10 and sum(self.recent) >= 6
                and remaining > (self.left + 4) * pace):
            self.limit = min(CEILING, self.limit + EXTENSION)
        return self.left

    def record(self, text, ok, call=""):
        """Count one step. Returns the earlier calls that brought the same result."""
        known = list(self.results.setdefault(body(text), []))
        self.results[body(text)].append(call)
        self.repeated = self.repeated + 1 if known else 0
        new = ok and not known
        self.recent.append(new)
        self.failures = 0 if new else self.failures + 1
        return known

    def same_error(self, text):
        """The error in a failed result if it came before, whatever else was printed around it. Otherwise an empty text."""
        found = re.findall(r"^(?:\w+\.)*[A-Z]\w*(?:Error|Exception|Interrupt)\b.*$", text, re.M)
        error = found[-1].strip()[:200] if found else text.split("\n", 1)[0][:200] if text.startswith("Rejected") else ""
        key = error if found else re.sub(r"\d+", "#", error)  # only positions differ between two refusals
        known = key in self.errors
        if key:
            self.errors.add(key)
        return error if known else ""

    def changed(self):
        """The outputs or the site changed, so earlier results may be out of date."""
        self.unchanged = 0
        self.results.clear()

    def review_due(self):
        return self.reviews < len(REVIEWS) and self.unchanged >= REVIEWS[self.reviews]

    def stuck(self):
        """Whether to break off the current approach: known results twice in a row, or five steps without use."""
        return self.repeated >= 2 or self.failures >= 5

    def recover(self):
        """Start again with another approach. False when that was tried often enough."""
        self.recoveries += 1
        self.repeated = self.failures = 0
        return self.recoveries <= RECOVERIES
