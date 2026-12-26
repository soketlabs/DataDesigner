# SPDX-FileCopyrightText: Copyright (c) 2026 Soket Labs. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""A real single-turn model function backed by an OpenAI-compatible endpoint.

This is the concrete ``model_fn`` seam for the SGL engine. It works against any
OpenAI-compatible chat endpoint (SGLang, vLLM, a LiteLLM proxy, ...).

Deliberately dependency-free: it POSTs with ``urllib`` so it runs anywhere the
spine runs, with no openai/litellm import. It returns a ``ModelResult`` carrying
the answer, the separated reasoning trace (``reasoning_content`` when the server
emits it, as reasoning models do), and token usage — all of which flow into the captured
trajectory for SFT/DPO export.

Nothing is hardcoded to a host or a model. Endpoint and model come from the
arguments, else from the environment (read when the function is built):
    LLM_ENDPOINT   base URL, e.g. http://host:port/v1   (required)
    LLM_MODEL      model id served at that endpoint      (required)
    LLM_API_KEY    bearer token                          (default EMPTY)
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field

ENV_ENDPOINT = "LLM_ENDPOINT"
ENV_MODEL = "LLM_MODEL"
ENV_API_KEY = "LLM_API_KEY"


@dataclass
class ModelResult:
    """A single-turn model response, rich enough for a training trace."""

    content: str
    reasoning: str = ""
    usage: dict[str, int] = field(default_factory=dict)
    finish_reason: str = ""  # "length" means the token budget cut the answer off
    raw: dict = field(default_factory=dict)


class ModelConfigError(ValueError):
    """Raised when no endpoint or model is configured."""


class ModelCallError(RuntimeError):
    """Raised when the model endpoint cannot be reached or returns an error."""


def make_llm_chat_fn(
    *,
    endpoint: str | None = None,
    model: str | None = None,
    api_key: str | None = None,
    temperature: float = 0.8,
    top_p: float = 0.95,
    # Reasoning models count reasoning_tokens against max_tokens, so the
    # budget must leave room for the answer after the reasoning pass. Reasoning varies
    # widely across variants (observed 3.5k-8k+ tokens on well-posed prompts, and qwen3.5
    # has spent ~16k on a single brief). 16384 truncated reasoning-model answers (the
    # mlt sim_error and the 0/3 synth bug), so 32768 is the default. Unused budget costs nothing.
    max_tokens: int = 32768,
    timeout: int = 600,
    system: str | None = None,
    retries: int = 2,
    backoff: float = 5.0,
):
    """Build a ``messages -> ModelResult`` callable (multi-turn chat).

    ``messages`` is an OpenAI-style list of ``{"role", "content"}``. If ``system`` is
    set and the list does not start with a system message, it is prepended.
    """

    endpoint = endpoint or os.environ.get(ENV_ENDPOINT, "")
    model = model or os.environ.get(ENV_MODEL, "")
    if not endpoint or not model:
        raise ModelConfigError(
            f"no LLM configured: set {ENV_ENDPOINT} and {ENV_MODEL} "
            "(or pass endpoint=/model=, e.g. --sgl-endpoint / --sgl-model-name)"
        )
    base = endpoint.rstrip("/")
    url = f"{base}/chat/completions"
    key = api_key or os.environ.get(ENV_API_KEY, "EMPTY")

    def _chat(messages: list[dict[str, str]]) -> ModelResult:
        msgs = list(messages)
        if system and not (msgs and msgs[0].get("role") == "system"):
            msgs.insert(0, {"role": "system", "content": system})
        payload = {
            "model": model,
            "messages": msgs,
            "temperature": temperature,
            "top_p": top_p,
            "max_tokens": max_tokens,
        }
        request = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"},
            method="POST",
        )
        body = None
        for attempt in range(retries + 1):
            try:
                with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 (trusted cluster endpoint)
                    body = json.loads(response.read().decode("utf-8"))
                break
            except json.JSONDecodeError as exc:
                raise ModelCallError(f"LLM returned non-JSON from {url}: {exc}") from exc
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                # Transient on a shared server (queueing, timeouts, resets): back off and retry.
                if attempt == retries:
                    raise ModelCallError(
                        f"LLM request to {url} failed after {retries + 1} attempts: {exc}"
                    ) from exc
                time.sleep(backoff * (attempt + 1))

        try:
            choice = body["choices"][0]
            message = choice["message"]
        except (KeyError, IndexError, TypeError) as exc:
            raise ModelCallError(f"LLM response missing choices/message: {body!r}") from exc

        return ModelResult(
            content=message.get("content") or "",
            reasoning=message.get("reasoning_content") or "",
            usage=body.get("usage") or {},
            finish_reason=choice.get("finish_reason") or "",
            raw=body,
        )

    return _chat


def make_llm_model_fn(**kwargs):
    """Build a ``prompt -> ModelResult`` callable (single turn) for the SGL engine.

    Same arguments as ``make_llm_chat_fn``; the prompt is sent as one user message.
    """
    chat = make_llm_chat_fn(**kwargs)

    def _call(prompt: str) -> ModelResult:
        return chat([{"role": "user", "content": prompt}])

    return _call
