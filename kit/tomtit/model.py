"""One VNPT connection per trial. The outer deadline includes retry waits."""

import asyncio
import math
import os
import random
import time
from collections import Counter, deque

from openai import (
    APIConnectionError, APIError, AsyncOpenAI, InternalServerError, RateLimitError,
)

# Tokens a minute for all models together, requests a minute, and the tokens a minute of single models. All below the
# documented limits, as an estimate can turn out low.
# private: Round 2, every task has 300,000 tokens and 30 requests for itself.
# public: the team key of Round 1, 200,000 tokens and 20 requests for all tasks of all machines, with a share per model
# (V Flash 80,000, V Swift 66,700, V Pro 53,300). Every run with that key needs TOMTIT_QUOTA=public.
QUOTAS = {"private": (270000, 27, {}), "public": (184000, 18, {"v-swift": 61000, "v-pro": 49000, "v-flash": 74000})}
QUOTA = os.environ.get("TOMTIT_QUOTA", "private")
TOKENS_PER_MINUTE = int(os.environ.get("TOMTIT_TPM", QUOTAS[QUOTA][0]))
REQUESTS_PER_MINUTE = int(os.environ.get("TOMTIT_RPM", QUOTAS[QUOTA][1]))
MAX_TOKENS = 8192
# The one configuration used for every call of a run. Names and values are those of the organizer's API document.
MODEL = os.environ.get("TOMTIT_MODEL", "v-swift")
REASONING = os.environ.get("TOMTIT_REASONING", "off")  # off, on (Flash, Swift), low, medium or xhigh (Pro)
CHECKS = os.environ.get("TOMTIT_CHECKS", "")  # model:reasoning for the final checks. Empty: the model of the steps
SCREEN = "v-swift"  # finds positions on a screen, whatever the other roles: only its answers were checked for that
TEMPERATURE = os.environ.get("TOMTIT_TEMPERATURE", "")  # empty: the service default
# The team key has a separate token share for each model. With TOMTIT_SHARES a step goes to the first model of the list
# that has room, instead of waiting for one share while the others stay unused. Entries: name:tokens a minute:reasoning.
SHARES = os.environ.get("TOMTIT_SHARES", "")
# Waits after a failed request double from the first value up to the second. Round 2 does not run a task again after a
# gateway error, so the attempts go on while the task still has time for them.
BACKOFF, QUOTA_BACKOFF = (2, 30), (20, 60)
SUBSTITUTE = 3  # failures in a row after which another model of the same run may answer
RESERVE = 30  # seconds that a wait leaves before the deadline, to write the outputs after the gateway is back


def settings(model, reasoning, temperature=""):
    """Request options of a configuration. A combination the document does not offer is an error."""
    options = {"temperature": float(temperature)} if temperature else {}
    if reasoning == "off":
        return options
    if model == "v-pro" and reasoning in ("low", "medium", "xhigh"):
        return {**options, "reasoning_effort": reasoning}
    if model in ("v-flash", "v-swift") and reasoning == "on":
        return {**options, "extra_body": {"chat_template_kwargs": {"enable_thinking": True}}}
    raise ValueError(f"{model} has no reasoning setting {reasoning!r}")


def configuration():
    """One entry for each model in use. Without TOMTIT_SHARES every model has a fixed role."""
    if SHARES:
        return SHARES
    roles = {MODEL: REASONING}
    if CHECKS:
        name, reasoning = CHECKS.split(":")
        if roles.setdefault(name, reasoning) != reasoning:
            raise ValueError(f"{name} has two reasoning settings")
    roles.setdefault(SCREEN, "off")
    limits = QUOTAS[QUOTA][2]
    return ",".join(f"{name}:{min(TOKENS_PER_MINUTE, limits.get(name, TOKENS_PER_MINUTE))}:{reasoning}" for name, reasoning in roles.items())


def setup():
    """What a run was made with, for the trajectory. The quota shows whether the limits were those of Round 2."""
    return {"models": configuration(), "steps": "shares" if SHARES else MODEL, "checks": "shares" if SHARES else CHECKS or MODEL,
            "temperature": TEMPERATURE or "default", "quota": QUOTA, "tokens_per_minute": TOKENS_PER_MINUTE,
            "requests_per_minute": REQUESTS_PER_MINUTE}


def shares(text):
    """Model -> (tokens per minute, request options), in order of preference."""
    found = {}
    for entry in text.split(","):
        name, limit, reasoning = entry.strip().split(":")
        if name in found or int(limit) < 1:
            raise ValueError(f"Invalid share {entry!r}")
        found[name] = int(limit), settings(name, reasoning, TEMPERATURE)
    return found


def transient(exc):
    """Failures that can pass by themselves. A refused key or an invalid request stays as it is."""
    return (isinstance(exc, (APIConnectionError, InternalServerError, RateLimitError, TimeoutError))
            or getattr(exc, "status_code", None) == 408)


def asked_wait(exc):
    """Seconds the gateway asks for in Retry-After, or None."""
    try:
        seconds = float(exc.response.headers["retry-after"])
        return max(0, seconds) if math.isfinite(seconds) else None
    except (AttributeError, KeyError, TypeError, ValueError):
        return None


def backoff(exc, failures):
    """Seconds until the next attempt. Never earlier than the gateway asks, and never at the same moment for all."""
    asked = asked_wait(exc)
    if asked is not None:
        return asked + random.uniform(0.5, 1.5)
    first, most = QUOTA_BACKOFF if isinstance(exc, RateLimitError) else BACKOFF
    return min(most, first * 2 ** min(failures - 1, 10)) * random.uniform(0.75, 1.25)


def size(messages):
    """Characters of text. Images are counted separately."""
    total = 0
    for m in messages:
        content = m.get("content")
        if isinstance(content, list):
            total += sum(len(p.get("text", "")) for p in content)
        else:
            total += len(content or "")
        total += sum(len(c["function"]["arguments"]) for c in m.get("tool_calls") or [])
    return total


class Model:
    window = deque()  # [time, tokens, model, route], shared by concurrent trials
    closed = {}  # model -> time until which the gateway refuses it for quota

    def __init__(self, connection):
        names = [s.strip() for s in os.environ["VNPTAI_MODELS"].split(",")]
        full = {n.rsplit("/", 1)[-1]: n for n in names if n}
        self.shares = {full.get(name): share for name, share in shares(configuration()).items()}
        if None in self.shares or not (connection.resolved_base_url and connection.api_key):
            raise ValueError("Missing or invalid Track 2 model connection")
        self.name = full.get(MODEL) if full.get(MODEL) in self.shares else next(iter(self.shares))
        self.checks = full.get(CHECKS.split(":")[0], self.name)
        self.eyes = full.get(SCREEN) if full.get(SCREEN) in self.shares else self.name
        self.used = self.name  # the model of the last answer
        self.route = {}  # why it was this one, and how long the request waited for quota
        self.screen = False  # only one model: positions on a screen were not checked with the others
        self.careful = False  # prefer a model that reasons, for checks
        self.retries = []  # failed attempts of the last call: model, error, status, wait
        self.recovery = None  # after failed attempts: whether an answer came in the end, and after how many seconds
        self.client = AsyncOpenAI(
            api_key=connection.api_key, base_url=connection.resolved_base_url,
            max_retries=0, timeout=120,
        )
        self.ratio = dict.fromkeys(self.shares, 0.4)  # tokens per character, corrected by reported usage
        self.reply = dict.fromkeys(self.shares, 1200)  # tokens per reply, corrected by reported usage
        self.limit = self.shares[self.name][0]

    async def _reserve(self, estimate, deadline, names=()):
        """Book the tokens before sending, so requests in flight count towards the limit as well. The estimate is a
        number or a function of the model. Takes the first of the models that has room, or waits for one."""
        names, waited = names or [self.name], 0
        while True:
            now = time.monotonic()
            while self.window and self.window[0][0] + 60 <= now:
                self.window.popleft()
            open_again, skipped = [], {}
            for name in names:
                limit = self.shares[name][0]
                need = min(estimate(name) if callable(estimate) else estimate, limit, TOKENS_PER_MINUTE)
                if self.closed.get(name, 0) > now:
                    open_again.append(self.closed[name] - now)
                    skipped[name] = "refused or failed"
                elif len(self.window) >= REQUESTS_PER_MINUTE:
                    skipped[name] = "request limit"
                elif (sum(slot[1] for slot in self.window if slot[2] == name) + need > limit
                      or sum(slot[1] for slot in self.window) + need > TOKENS_PER_MINUTE):
                    skipped[name] = "token limit"
                else:
                    slot = [now, need, name, {"at": round(now, 1), "first_choice": names[0], "waited": round(waited, 1),
                                              **({"skipped": skipped} if skipped else {})}]
                    self.window.append(slot)
                    return slot
            wait = min(open_again + [slot[0] + 60 - now for slot in list(self.window)[:1]])
            if now + wait >= deadline:
                raise TimeoutError("Insufficient time for quota window")
            waited += max(wait, 0.05)
            await asyncio.sleep(max(wait, 0.05))

    async def complete(self, messages, tools, required, deadline):
        chars = size(messages) + len(str(tools or ""))
        images = 3200 * sum(isinstance(m.get("content"), list) for m in messages)
        retries, self.recovery = [], None  # stored at the end, as several calls can run at the same time
        if self.screen:
            names = [self.eyes]
        elif not SHARES:
            names = [self.checks if self.careful else self.name]
        else:
            names = list(self.shares)
            if self.careful:
                names.sort(key=lambda n: self.shares[n][1].keys() <= {"temperature"})
        failed, first, last = Counter(), 0, None

        def note(recovered):
            self.retries = retries
            self.recovery = {"recovered": recovered, "seconds": round(time.monotonic() - first, 1)} if last else None

        while True:
            try:
                slot = await self._reserve(lambda n: int(chars * self.ratio[n]) + images + self.reply[n],
                                           deadline - (RESERVE if last else 0), names)
            except TimeoutError:
                note(False)
                raise (last or TimeoutError("Insufficient time for quota window")) from None
            name = slot[2]
            timeout = min(120, deadline - time.monotonic())
            if timeout <= 0:
                note(False)
                raise TimeoutError("Model deadline reached")
            options = dict(tools=tools, tool_choice="required" if required else "auto",
                           parallel_tool_calls=False) if tools else {}
            try:
                async with asyncio.timeout(timeout):
                    response = await self.client.chat.completions.create(
                        model=name, messages=messages, max_tokens=MAX_TOKENS,
                        stream=False, timeout=timeout, **self.shares[name][1], **options,
                    )
                self.used, self.route = name, slot[3]
                note(True)
                if response.usage:
                    slot[1] = response.usage.total_tokens
                    # Follow long replies at once and short ones slowly.
                    self.reply[name] = max(1200, response.usage.completion_tokens,
                                           int(0.7 * self.reply[name] + 0.3 * response.usage.completion_tokens))
                    if not images and chars > 2000:
                        self.ratio[name] = min(0.7, max(0.2, response.usage.prompt_tokens / chars))
                return response
            except (APIError, TimeoutError) as exc:
                # Preserve the SDK exception class for track2, suppress gateway body.
                if isinstance(exc, APIError):
                    exc.message = f"VNPT request failed (HTTP {getattr(exc, 'status_code', 'unavailable')})"
                    exc.args = (exc.message,)
                first, last = first if last else time.monotonic(), exc
                failed[name] += 1
                wait = backoff(exc, failed[name]) if transient(exc) else None
                retries.append({"model": name.rsplit("/", 1)[-1], "error": type(exc).__name__,
                                "status": getattr(exc, "status_code", None), "wait": wait and round(wait, 1),
                                "asked": asked_wait(exc)})
                if wait is None:
                    note(False)
                    raise exc from None
                # Only this request is sent again. No tool runs before an answer is complete.
                if failed[name] == SUBSTITUTE and not self.screen:
                    names = names + [n for n in self.shares if n not in names]  # the other models of this run
                self.closed[name] = max(self.closed.get(name, 0), time.monotonic() + wait)
