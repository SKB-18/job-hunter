"""Azure OpenAI client used by the generator, reviser and match scorer."""
from __future__ import annotations

import json
import random
import threading
import re
import time

from . import config as cfg


class LLMNotConfigured(RuntimeError):
    pass


_client = None
_deployment = None


def client():
    """Lazily build the Azure client from Lumen/config.yaml + Lumen/.env."""
    global _client, _deployment
    if _client is not None:
        return _client, _deployment

    from openai import AzureOpenAI

    s = cfg.azure_settings()
    missing = [k for k in ("endpoint", "deployment", "api_key") if not s.get(k)]
    if missing:
        raise LLMNotConfigured(
            "Azure OpenAI is not configured: missing " + ", ".join(missing) + ".\n"
            f"  endpoint/deployment -> {cfg.LUMEN_CONFIG}\n"
            f"  AZURE_OPENAI_API_KEY -> {cfg.LUMEN_ENV}"
        )

    _client = AzureOpenAI(
        azure_endpoint=s["endpoint"],
        api_key=s["api_key"],
        api_version=s["api_version"],
        # BOTH of these matter, and neither was set.
        #
        # The SDK defaults to a 600s timeout with 2 internal retries, so one
        # call could block for 30 minutes; _create then retries it 6 times, and
        # a build makes several calls. A backlog run stalled for 6 hours 11
        # minutes on a single job with no log output at all - chunks 1 and 2 had
        # run at 51-57 resumes/hour, chunk 3's three jobs took 371 minutes.
        #
        # max_retries=0 because the retry policy lives in _create, which knows
        # what is transient and jitters its backoff. Two retry loops multiply
        # instead of adding, and the inner one is invisible from here.
        timeout=REQUEST_TIMEOUT_S,
        max_retries=0,
    )
    _deployment = s["deployment"]
    return _client, _deployment


def _strip_fences(raw: str) -> str:
    raw = re.sub(r"^```(?:json|ya?ml)?\s*", "", raw.strip(), flags=re.IGNORECASE)
    raw = re.sub(r"\s*```$", "", raw)
    return raw.strip()


# Rate limiting is the binding constraint once builds run wide: twenty-odd
# concurrent builds put twenty large requests in flight, and Azure answers the
# overflow with 429. A 429 used to propagate straight out of the build and lose
# minutes of finished work, because only JSON parse failures were retried.
_RATE_LIMIT_ATTEMPTS = 6
_BACKOFF_BASE = 3.0
_BACKOFF_CAP = 90.0

# Ceiling on ONE request. Generous against a normal call - a build's calls run
# one to three minutes - but finite, which is the point: a hung connection has
# to surface as a retryable error rather than as a batch that appears to be
# working. With max_retries=0 on the client, the worst case for a single call is
# this times _RATE_LIMIT_ATTEMPTS, and a timeout is transient so it retries.
REQUEST_TIMEOUT_S = 420.0


def _is_transient(exc: Exception) -> bool:
    """True for errors worth waiting out rather than failing the build on."""
    text = f"{type(exc).__name__} {exc}".lower()
    return any(marker in text for marker in (
        "429", "rate limit", "ratelimit", "too many requests",
        "timeout", "timed out", "connection", "temporarily unavailable",
        "502", "503", "504", "overloaded",
    ))


def _retry_after(exc: Exception) -> float | None:
    """Honour the server's own wait hint when it sends one."""
    for source in (getattr(exc, "response", None), exc):
        headers = getattr(source, "headers", None) or {}
        try:
            value = headers.get("retry-after") or headers.get("Retry-After")
        except AttributeError:
            continue
        if value:
            try:
                return float(value)
            except (TypeError, ValueError):
                pass
    return None


# Token accounting. The deployment's ceiling is tokens per minute, not requests
# (250k TPM against 2500 RPM), so how wide a batch can run is decided by how
# many tokens a build spends - not by cores and not by call count. Measuring it
# is the only way to size a batch honestly.
_usage_lock = threading.Lock()
USAGE = {"calls": 0, "input_tokens": 0, "output_tokens": 0, "total_tokens": 0,
         "rate_limited": 0}


def reset_usage() -> dict:
    """Zero the counters and return what they held."""
    with _usage_lock:
        prior = dict(USAGE)
        for key in USAGE:
            USAGE[key] = 0
    return prior


def _record(resp) -> None:
    usage = getattr(resp, "usage", None)
    if usage is None:
        return
    with _usage_lock:
        USAGE["calls"] += 1
        USAGE["input_tokens"] += getattr(usage, "input_tokens", 0) or 0
        USAGE["output_tokens"] += getattr(usage, "output_tokens", 0) or 0
        USAGE["total_tokens"] += getattr(usage, "total_tokens", 0) or 0


def _create(cl, deployment: str, system: str, prompt: str):
    """One model call, retried through rate limits with exponential backoff."""
    for attempt in range(1, _RATE_LIMIT_ATTEMPTS + 1):
        try:
            resp = cl.responses.create(
                model=deployment,
                input=[
                    {"role": "system", "content": system},
                    {"role": "user", "content": prompt},
                ],
            )
            _record(resp)
            return resp
        except Exception as exc:
            if attempt == _RATE_LIMIT_ATTEMPTS or not _is_transient(exc):
                raise
            with _usage_lock:
                USAGE["rate_limited"] += 1
            wait = _retry_after(exc) or min(
                _BACKOFF_CAP, _BACKOFF_BASE * (2 ** (attempt - 1))
            )
            # Jitter matters more than the base delay here: without it every
            # build in the batch backs off in lockstep and they all collide
            # again on the retry.
            time.sleep(wait * (0.5 + random.random()))
    raise RuntimeError("unreachable")


def ask_text(system: str, user: str) -> str:
    """Call the model and return its prose reply.

    Everything else in the bridge wants structured JSON, but application
    questions are answered in prose to be pasted straight into a form - so
    forcing this through ask_json would mean asking for JSON only to unwrap one
    string, and losing a reply whenever the model quoted a brace.
    """
    cl, deployment = client()
    resp = _create(cl, deployment, system, user)
    return (resp.output_text or "").strip()


def ask_json(system: str, user: str, *, retries: int = 3) -> dict:
    """Call the model and parse a JSON object out of the reply."""
    cl, deployment = client()
    last_err = ""
    prompt = user
    for attempt in range(1, retries + 1):
        resp = _create(cl, deployment, system, prompt)
        raw = _strip_fences(resp.output_text or "")
        try:
            data = json.loads(raw)
            if isinstance(data, dict):
                return data
            last_err = "top-level JSON value was not an object"
        except json.JSONDecodeError as exc:
            last_err = str(exc)
            # Salvage the outermost object if the model wrapped it in prose.
            start, end = raw.find("{"), raw.rfind("}")
            if start != -1 and end > start:
                try:
                    return json.loads(raw[start:end + 1])
                except json.JSONDecodeError:
                    pass
        if attempt < retries:
            prompt = (
                f"{user}\n\n"
                "CRITICAL: your previous reply was not parseable JSON.\n"
                f"Parser error: {last_err}\n"
                "Return ONLY a single raw JSON object. No prose, no code fences."
            )
            time.sleep(1.5)
    raise RuntimeError(f"Model did not return valid JSON after {retries} tries: {last_err}")
