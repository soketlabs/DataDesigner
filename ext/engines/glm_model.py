# SPDX-FileCopyrightText: Copyright (c) 2026 Soket Labs. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""A real single-turn model function backed by an OpenAI-compatible endpoint.

This is the concrete ``model_fn`` seam for the SGL engine. It targets the
cluster's GLM-5.3 server (OpenAI-compatible ``/v1``), but works against any
OpenAI-compatible chat endpoint (LiteLLM proxy, vLLM, SGLang, ...).

Deliberately dependency-free: it POSTs with ``urllib`` so it runs anywhere the
spine runs, with no openai/litellm import. It returns a ``ModelResult`` carrying
the answer, the separated reasoning trace (``reasoning_content`` when the server
emits it, as GLM does), and token usage — all of which flow into the captured
trajectory for SFT/DPO export.

Defaults come from the environment so nothing is hardcoded to one host:
    GLM_ENDPOINT   (default http://soketlab-slurm008:30000/v1)
    GLM_MODEL      (default GLM-5.3)
    GLM_API_KEY    (default EMPTY)
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field

DEFAULT_ENDPOINT = os.environ.get("GLM_ENDPOINT", "http://soketlab-slurm008:30000/v1")
DEFAULT_MODEL = os.environ.get("GLM_MODEL", "GLM-5.3")
DEFAULT_API_KEY = os.environ.get("GLM_API_KEY", "EMPTY")


@dataclass
class ModelResult:
    """A single-turn model response, rich enough for a training trace."""

    content: str
    reasoning: str = ""
    usage: dict[str, int] = field(default_factory=dict)
    finish_reason: str = ""  # "length" means the token budget cut the answer off
    raw: dict = field(default_factory=dict)


class ModelCallError(RuntimeError):
    """Raised when the model endpoint cannot be reached or returns an error."""


def make_glm_model_fn(
    *,
    endpoint: str | None = None,
    model: str | None = None,
    api_key: str | None = None,
    temperature: float = 0.8,
    top_p: float = 0.95,
    # GLM-5.3 is a reasoning model: reasoning_tokens count against max_tokens, so the
    # budget must leave room for the answer after the reasoning pass. Reasoning varies
    # widely across variants (observed 3.5k-8k+ tokens on well-posed prompts); 8192
    # truncated answers, so 16384 is the default. Unused budget costs nothing.
    max_tokens: int = 16384,
    timeout: int = 600,
    system: str | None = None,
    retries: int = 2,
    backoff: float = 5.0,
):
    """Build a ``prompt -> ModelResult`` callable for the SGL engine.

    The returned function is the ``model_fn`` that ``run_sgl`` consumes.
    """

    base = (endpoint or DEFAULT_ENDPOINT).rstrip("/")
    url = f"{base}/chat/completions"
    model = model or DEFAULT_MODEL
    key = api_key or DEFAULT_API_KEY

    def _call(prompt: str) -> ModelResult:
        messages: list[dict[str, str]] = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})
        payload = {
            "model": model,
            "messages": messages,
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
                raise ModelCallError(f"GLM returned non-JSON from {url}: {exc}") from exc
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                # Transient on a shared server (queueing, timeouts, resets): back off and retry.
                if attempt == retries:
                    raise ModelCallError(
                        f"GLM request to {url} failed after {retries + 1} attempts: {exc}"
                    ) from exc
                time.sleep(backoff * (attempt + 1))

        try:
            choice = body["choices"][0]
            message = choice["message"]
        except (KeyError, IndexError, TypeError) as exc:
            raise ModelCallError(f"GLM response missing choices/message: {body!r}") from exc

        return ModelResult(
            content=message.get("content") or "",
            reasoning=message.get("reasoning_content") or "",
            usage=body.get("usage") or {},
            finish_reason=choice.get("finish_reason") or "",
            raw=body,
        )

    return _call
