"""One VNPT connection per trial. The outer deadline includes retry waits."""

import asyncio
import os
import time
from collections import deque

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
    window = deque()  # [time, tokens], shared by concurrent trials

    def __init__(self, connection):
        names = [s.strip() for s in os.environ["VNPTAI_MODELS"].split(",")]
        self.name = next((n for n in names if n.rsplit("/", 1)[-1] == MODEL), None)
        if not (self.name and self.name in names and connection.resolved_base_url
                and connection.api_key):
            raise ValueError("Missing or invalid Track 2 model connection")
        self.settings = settings(MODEL, REASONING, TEMPERATURE)
        self.retries = []  # error classes of the current call that were followed by another attempt
        self.client = AsyncOpenAI(
            api_key=connection.api_key, base_url=connection.resolved_base_url,
            max_retries=0, timeout=120,
        )
        self.ratio = 0.4  # tokens per character, corrected by reported usage
        self.reply = 1200  # tokens per reply, corrected by reported usage
        self.limit = TOKENS_PER_MINUTE

    async def _reserve(self, estimate, deadline):
        """Book the tokens before sending, so requests in flight count towards the limit as well."""
        estimate = min(estimate, self.limit)
        while True:
            now = time.monotonic()
            while self.window and self.window[0][0] + 60 <= now:
                self.window.popleft()
            if (len(self.window) < REQUESTS_PER_MINUTE
                    and sum(n for _, n in self.window) + estimate <= self.limit):
                slot = [now, estimate]
                self.window.append(slot)
                return slot
            wait = self.window[0][0] + 60 - now
            if now + wait >= deadline:
                raise TimeoutError("Insufficient time for quota window")
            await asyncio.sleep(max(wait, 0.05))

    async def complete(self, messages, tools, required, deadline):
        chars = size(messages) + len(str(tools or ""))
        images = 3200 * sum(isinstance(m.get("content"), list) for m in messages)
        self.retries = []
        for attempt in range(len(WAITS) + 1):
            slot = await self._reserve(int(chars * self.ratio) + images + self.reply, deadline)
            timeout = min(120, deadline - time.monotonic())
            if timeout <= 0:
                raise TimeoutError("Model deadline reached")
            options = dict(tools=tools, tool_choice="required" if required else "auto",
                           parallel_tool_calls=False) if tools else {}
            try:
                async with asyncio.timeout(timeout):
                    response = await self.client.chat.completions.create(
                        model=self.name, messages=messages, max_tokens=MAX_TOKENS,
                        stream=False, timeout=timeout, **self.settings, **options,
                    )
                if response.usage:
                    slot[1] = response.usage.total_tokens
                    # Follow long replies at once and short ones slowly.
                    self.reply = max(1200, response.usage.completion_tokens,
                                     int(0.7 * self.reply + 0.3 * response.usage.completion_tokens))
                    if not images and chars > 2000:
                        self.ratio = min(0.7, max(0.2, response.usage.prompt_tokens / chars))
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
                if time.monotonic() + wait >= deadline:
                    raise exc from None
                self.retries.append(type(exc).__name__)
                await asyncio.sleep(wait)
