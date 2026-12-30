"""One VNPT connection per trial. The outer deadline includes retry waits."""

import asyncio
import os
import time
from collections import Counter, deque

from openai import (
    APIConnectionError, APIError, AsyncOpenAI, InternalServerError, RateLimitError,
)

# Round 2 gives every task its own quota: 300,000 tokens and 30 requests per minute for all three models
# together. The defaults keep a margin for estimates that turn out low.
# The team key of Round 1 allows less (20 requests, V Swift 66,700 tokens) and is shared by all trials of a batch:
# set TOMTIT_TPM=61000 and TOMTIT_RPM=18 for every run with that key.
TOKENS_PER_MINUTE = int(os.environ.get("TOMTIT_TPM", "270000"))
REQUESTS_PER_MINUTE = int(os.environ.get("TOMTIT_RPM", "27"))
MAX_TOKENS = 8192
# The one configuration used for every call of a run. Names and values are those of the organizer's API document.
MODEL = os.environ.get("TOMTIT_MODEL", "v-swift")
REASONING = os.environ.get("TOMTIT_REASONING", "off")  # off, on (Flash, Swift), low, medium or xhigh (Pro)
TEMPERATURE = os.environ.get("TOMTIT_TEMPERATURE", "")  # empty: the service default
# The team key has a separate token share for each model. With TOMTIT_SHARES a step goes to the first model of the list
# that has room, instead of waiting for one share while the others stay unused. Entries: name:tokens a minute:reasoning.
SHARES = os.environ.get("TOMTIT_SHARES", "")
WAITS = (2, 10, 20)
QUOTA_WAITS = (20, 40, 61)  # after a refusal for quota, if the gateway does not say how long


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
    return SHARES or f"{MODEL}:{TOKENS_PER_MINUTE}:{REASONING}"


def shares(text):
    """Model -> (tokens per minute, request options), in order of preference."""
    found = {}
    for entry in text.split(","):
        name, limit, reasoning = entry.strip().split(":")
        if name in found or int(limit) < 1:
            raise ValueError(f"Invalid share {entry!r}")
        found[name] = int(limit), settings(name, reasoning, TEMPERATURE)
    return found


def quota_wait(exc, attempt):
    """Seconds until the next attempt: what the gateway asks for, or a growing part of the one minute window."""
    try:
        return min(61, max(1, float(exc.response.headers["retry-after"]) + 1))
    except (AttributeError, KeyError, TypeError, ValueError):
        return QUOTA_WAITS[attempt]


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
        self.name = full.get(MODEL) if full.get(MODEL) in self.shares else next(iter(self.shares))  # also reads screens
        self.used = self.name  # the model of the last answer
        self.route = {}  # why it was this one, and how long the request waited for quota
        self.screen = False  # only this model: positions on a screen were not checked with the others
        self.careful = False  # prefer a model that reasons, for checks
        self.retries = []  # error classes of the current call that were followed by another attempt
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
                need = min(estimate(name) if callable(estimate) else estimate, limit)
                if self.closed.get(name, 0) > now:
                    open_again.append(self.closed[name] - now)
                    skipped[name] = "refused or failed"
                elif len(self.window) >= REQUESTS_PER_MINUTE:
                    skipped[name] = "request limit"
                elif sum(slot[1] for slot in self.window if slot[2] == name) + need > limit:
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
        self.retries = []
        names = [self.name] if self.screen else list(self.shares)
        if self.careful:
            names.sort(key=lambda n: self.shares[n][1].keys() <= {"temperature"})
        failed = Counter()
        while True:
            slot = await self._reserve(lambda n: int(chars * self.ratio[n]) + images + self.reply[n], deadline, names)
            name, attempt = slot[2], failed[slot[2]]
            timeout = min(120, deadline - time.monotonic())
            if timeout <= 0:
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
                transient = isinstance(exc, (APIConnectionError, InternalServerError,
                                             RateLimitError, TimeoutError))
                if not transient or attempt == len(WAITS):
                    raise exc from None
                wait = quota_wait(exc, attempt) if isinstance(exc, RateLimitError) else WAITS[attempt]
                failed[name] += 1
                if len(names) > 1:
                    self.closed[name], wait = time.monotonic() + wait, 0  # another model can answer now
                if time.monotonic() + wait >= deadline:
                    raise exc from None
                self.retries.append(type(exc).__name__)
                await asyncio.sleep(wait)
