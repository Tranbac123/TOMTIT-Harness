"""Plain data kept between the scripts of one task, as bounded JSON. Also runs inside the task, so it stands alone.

Only the listed types are stored, each with an explicit tag. Functions, classes, open files and any other object
are left out and reported. Nothing is executed or unpickled when values are read back.
"""

import base64
import collections
import datetime
import decimal
import json

_MAX_VALUE, _MAX_TOTAL, _MAX_DEPTH = 1_000_000, 3_000_000, 30  # characters of JSON, nesting
_FACTORIES = {"list": list, "dict": dict, "set": set, "int": int, "float": float, "str": str}


def _pack(value, depth=0):
    kind = type(value)
    if depth > _MAX_DEPTH:
        raise ValueError("nested too deeply")
    if value is None or kind in (bool, int, str):
        return value
    if kind is float:
        if value != value or value in (float("inf"), float("-inf")):
            return {"float": repr(value)}
        return value
    if kind is list:
        return [_pack(v, depth + 1) for v in value]
    if kind in (tuple, set, frozenset, collections.deque):
        return {kind.__name__: [_pack(v, depth + 1) for v in value]}
    if kind in (dict, collections.Counter, collections.OrderedDict, collections.defaultdict):
        packed = {kind.__name__: [[_pack(k, depth + 1), _pack(v, depth + 1)] for k, v in value.items()]}
        if kind is collections.defaultdict:
            name = getattr(value.default_factory, "__name__", "")
            if _FACTORIES.get(name) is not value.default_factory:
                raise ValueError("custom default")
            packed["factory"] = name
        return packed
    if kind is bytes:
        return {"bytes": base64.b64encode(value).decode("ascii")}
    if kind is decimal.Decimal:
        return {"Decimal": str(value)}
    if kind in (datetime.datetime, datetime.date, datetime.time) and getattr(value, "tzinfo", None) is None:
        return {kind.__name__: value.isoformat()}
    if kind is datetime.timedelta:
        return {"timedelta": [value.days, value.seconds, value.microseconds]}
    raise ValueError(kind.__name__)


def _unpack(value):
    if isinstance(value, list):
        return [_unpack(v) for v in value]
    if not isinstance(value, dict):
        return value
    (kind, data), *more = value.items()
    if kind in ("dict", "Counter", "OrderedDict", "defaultdict"):
        pairs = {_unpack(k): _unpack(v) for k, v in data}
        if kind == "defaultdict":
            return collections.defaultdict(_FACTORIES[value["factory"]], pairs)
        return pairs if kind == "dict" else getattr(collections, kind)(pairs)
    if kind in ("tuple", "set", "frozenset", "deque"):
        return {"tuple": tuple, "set": set, "frozenset": frozenset, "deque": collections.deque}[kind](map(_unpack, data))
    if kind in ("datetime", "date", "time"):
        return getattr(datetime, kind).fromisoformat(data)
    if kind == "timedelta":
        return datetime.timedelta(*data)
    return {"float": float, "bytes": base64.b64decode, "Decimal": decimal.Decimal}[kind](data)


def load_variables(text):
    """Values by name, and a warning if the stored text was incomplete."""
    if not text.strip():
        return {}, ""
    try:
        return {name: _unpack(value) for name, value in json.loads(text).items()}, ""
    except (ValueError, KeyError, TypeError, AttributeError, decimal.InvalidOperation):
        return {}, "The variables of earlier calls were lost. Load the data again."


def dump_variables(namespace, reserved, secrets=()):
    """JSON text, the kept names, and the names left out with the reason."""
    parts, kept, left, total = [], [], [], 0
    for name, value in namespace.items():
        kind = type(value).__name__
        if name.startswith("_") or name in reserved or kind in ("module", "type", "builtin_function_or_method"):
            continue
        try:
            text = json.dumps(_pack(value), ensure_ascii=False)
            if len(text) > _MAX_VALUE or total + len(text) > _MAX_TOTAL:
                raise ValueError("too large")
            if any(s and s in text for s in secrets):
                raise ValueError("contains a credential")
        except (ValueError, RecursionError) as error:
            left.append(f"{name} ({'function' if kind == 'function' else error})")
            continue
        parts.append(json.dumps(name) + ": " + text)
        kept.append(name)
        total += len(text)
    return "{" + ", ".join(parts) + "}", kept, left
