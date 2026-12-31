"""Explicit requirements on written text, taken from the instruction and checked before anything is sent.

A requirement is a quoted label with a value template, such as `Label: <YYYY-MM-DD or None>`, `Label: A | B` or
`Label: <ID-...>`. Only templates with a clear meaning restrict a value. Everything else is left to the model.
"""

import ast
import json
import re
from dataclasses import dataclass

_PARTS = {"YYYY": r"\d{4}", "yyyy": r"\d{4}", "MM": r"(?:0[1-9]|1[0-2])", "DD": r"(?:0[1-9]|[12]\d|3[01])",
          "dd": r"(?:0[1-9]|[12]\d|3[01])", "HH": r"(?:[01]\d|2[0-3])", "hh": r"(?:[01]\d|2[0-3])",
          "mm": r"[0-5]\d", "SS": r"[0-5]\d", "ss": r"[0-5]\d"}
_TIME = re.compile("|".join(_PARTS))
_CODE = re.compile(r"[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)*")
_QUOTED = re.compile(r"`([^`\n]{3,300})`|“([^”\n]{3,300})”")
_EXAMPLE = re.compile(r"(?:ví dụ|vd\.?|chẳng hạn|e\.g\.|example)[^`“\n]{0,25}$", re.I)
_LABEL = re.compile(r"([^\W\d_][^:<>|{}\[\]\"=/]{1,60}): +(\S.*)")


@dataclass(frozen=True)
class Requirement:
    label: str
    template: str  # as written in the source
    pattern: str  # regular expression, "" when any value is acceptable
    source: str


def _pattern(template):
    """Regular expression for a value template, or "" when it does not clearly restrict the value."""
    template = template.strip()
    whole = re.fullmatch(r"<([^<>]*)>", template)
    if whole:
        template = whole[1].strip()
    options = [o.strip() for o in re.split(r"\s*\|\s*|,?\s+(?:hoặc|or)\s+", template)]
    if len(options) > 1:
        patterns = [_pattern(o) if o != "..." else "" for o in options]
        plain = [re.escape(o) for o in options]
        if all(_CODE.fullmatch(o) for o in options):
            return "|".join(plain)
        # Mixed choices restrict the value only when each one is a code, a dated form or short plain words.
        joined = [p or (e if re.fullmatch(r"[\w ]{1,20}", o) else "") for p, e, o in zip(patterns, plain, options)]
        return "|".join(f"(?:{p})" for p in joined) if any(patterns) and all(joined) else ""
    if _CODE.fullmatch(template) and not _TIME.fullmatch(template):
        return re.escape(template)
    if re.search(r"YYYY|yyyy|HH:|hh:", template):
        pattern, last = "", 0
        for m in _TIME.finditer(template):
            minutes = m[0] == "MM" and template[:m.start()].endswith(":")
            pattern += re.escape(template[last:m.start()]) + _PARTS["mm" if minutes else m[0]]
            last = m.end()
        rest = _TIME.sub("", template)
        return pattern + re.escape(template[last:]) if not re.search(r"[^\W\d_]{2,}|<", rest) else ""
    prefix = re.fullmatch(r"([A-Z]{1,8}-)(?:\.{2,}|…|[xX]{2,})", template)
    if prefix:
        return re.escape(prefix[1]) + r"\w[\w-]*"
    return ""


def requirements(text, source):
    found = []
    for quoted in _QUOTED.finditer(text):
        span = (quoted[1] or quoted[2]).strip()
        label = _LABEL.fullmatch(span)
        if not label or _EXAMPLE.search(text[:quoted.start()][-40:]) or label[1].isascii() and label[1].islower():
            continue
        if label[1].strip() in ("Authorization", "Content-Type", "Cookie"):
            continue
        item = Requirement(label[1].strip(), label[2].strip(), _pattern(label[2]), source)
        if item not in found:
            found.append(item)
    return found


def violations(text, required):
    """Labelled lines of a text whose value matches none of the forms given for that label."""
    problems = []
    for label in dict.fromkeys(r.label for r in required):
        forms = [r for r in required if r.label == label]
        if not all(r.pattern for r in forms):
            continue
        for value in re.findall(rf"^[ \t>*-]*{re.escape(label)}[ \t]*:[ \t]*(.*?)[ \t]*$", text, re.M):
            if not any(re.fullmatch(r.pattern, value) for r in forms):
                wanted = " or ".join(f"`{r.template}`" for r in forms)
                problems.append(f"{label}: {value[:80]!r} must have the form {wanted} (from the {forms[0].source})")
    return problems


def absent(text, required):
    """Labels that a longer text does not contain on a line of their own."""
    return [label for label in dict.fromkeys(r.label for r in required)
            if not re.search(rf"^[ \t>*-]*{re.escape(label)}[ \t]*:", text, re.M)]


CODE = re.compile(r"(?<![\w-])(?!UTF|ISO|SHA|RFC)[A-Z][A-Z0-9]*(?:[-_./][A-Z0-9]+)+(?![\w-])")


def identity(text):
    """A text as its words and numbers in order, in small letters and without separators: "AB-7310", "ab7310" and "AB 7310" become
    " ab 7310 ". A code stands in a text if its whole identity does. Its number alone proves nothing, and neither does a longer one."""
    return " " + " ".join(re.findall(r"[^\W\d_]+|\d+", text.casefold())) + " "


def codes(text):
    """Codes that name one record, such as AB-1234. A number of three or more digits that is no year has to be in them, so
    periods, versions and names of formats do not count."""
    return {c for c in CODE.findall(text) if any(len(n) > 2 and not re.fullmatch(r"(?:19|20)\d\d", n) for n in re.findall(r"\d+", c))}


def typed_codes(script):
    """Codes that stand in the texts of a script. Comments do not count."""
    try:
        tree = ast.parse(script)
    except (SyntaxError, ValueError, RecursionError):
        return set()
    return codes("\n".join(n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)))


def shown_fields(instruction):
    """Top-level fields of the one JSON form the task shows. Placeholders such as "PC-..." are values, not fields.
    Empty when no form or several are shown, because then it is not clear which file is meant."""
    forms = re.findall(r"```(?:json)?[ \t]*\n\s*(\{.*?\})\s*```", instruction, re.S)
    if len(forms) != 1:
        return []
    fields, depth = [], 0
    for m in re.finditer(r'"((?:[^"\\]|\\.)*)"(\s*:)?|[{}\[\]]', forms[0]):
        if m[0] in "{[":
            depth += 1
        elif m[0] in "}]":
            depth -= 1
        elif m[2] and depth == 1 and re.fullmatch(r"[^\W\d]\w*", m[1]):
            fields.append(m[1])
    return fields


def date_notes(instruction, name, data):
    """Values of an output that differ from a date form shown for the same key. Advice only: an example in
    the instruction is not a schema."""
    forms = {}
    for key, value in re.findall(r'"(\w+)"\s*:\s*"([^"\n]*(?:YYYY|HH:)[^"\n]*)"', instruction):
        if pattern := _pattern(value):
            forms.setdefault(key, []).append((value, pattern))
    notes = []
    def visit(node):
        for key, value in node.items() if isinstance(node, dict) else enumerate(node) if isinstance(node, list) else ():
            if key in forms and isinstance(value, str) and not any(re.fullmatch(p, value) for _, p in forms[key]):
                notes.append(f"{name}: {key} is {value[:40]!r}, the task shows {forms[key][0][0]}")
            visit(value)
    visit(data)
    return list(dict.fromkeys(notes))[:5]
