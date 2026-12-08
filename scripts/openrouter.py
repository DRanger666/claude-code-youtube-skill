"""What every request to OpenRouter shares, whichever model it goes to: the
key, sending one request, and reading OpenRouter's errors.

gemini_video.py (Gemini, through chat completions) and transcribe.py (the
speech-to-text model, through /audio/transcriptions) both use it; each keeps
its own endpoint, request body, retries and record.
"""

import hashlib
import json
import os
import urllib.error
import urllib.request
from pathlib import Path

KEY_NAME = "OPENROUTER_API_KEY"
# Statuses worth sending the same request again for: 0 is no reply at all.
TRANSIENT_STATUSES = {0, 408, 429, 500, 502, 503, 504}
# Where OpenRouter gives a request's generation ID; the speech-to-text reply
# has it nowhere else (experiments 2026-12-09-generation-lookup).
GENERATION_HEADER = "X-Generation-Id"
# A reply that is not JSON is kept up to this many characters.
RAW_REPLY_CHARACTERS = 20000
# OpenRouter's error details go into the error message up to this many
# characters; the record keeps them whole.
DETAILS_IN_MESSAGE = 600


class OpenRouterError(Exception):
    """A problem with the key, before any request is sent."""


def config_dir():
    return Path(os.environ.get("CLAUDE_CONFIG_DIR", "~/.claude")).expanduser()


def key_file():
    return config_dir() / "secrets/openrouter.env"


def load_key():
    """The OpenRouter key, from the environment or the secrets file."""
    if os.environ.get(KEY_NAME):
        return os.environ[KEY_NAME]
    path = key_file()
    if not path.exists():
        raise OpenRouterError(f"Missing OpenRouter key file: {path}")
    for line in path.read_text(encoding="utf-8").splitlines():
        name, _, value = line.partition("=")
        if name.strip() == KEY_NAME and value.strip():
            return value.strip()
    raise OpenRouterError(f"Missing {KEY_NAME} in {path}")


def fingerprint(value):
    """A short hash that tells keys apart in records without revealing them."""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:8]


def post(endpoint, key, body, timeout):
    """Send one request and return (HTTP status, decoded JSON, generation ID
    or None)."""
    request = urllib.request.Request(
        endpoint,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, json.load(response), response.headers.get(GENERATION_HEADER)
    except urllib.error.HTTPError as error:
        generation = error.headers.get(GENERATION_HEADER) if error.headers else None
        text = error.read().decode("utf-8", errors="replace")
        try:
            return error.code, json.loads(text), generation
        except json.JSONDecodeError:
            # Not JSON, such as a proxy's HTML page: keep it as it came.
            return error.code, {"raw": text[:RAW_REPLY_CHARACTERS]}, generation
    except (urllib.error.URLError, TimeoutError) as error:
        reason = getattr(error, "reason", None) or error
        return 0, {"error": {"message": f"{type(error).__name__}: {reason}"}}, None


def details(reply):
    """OpenRouter's details about an error, as one short text, or "". Its
    error.metadata can name the provider that refused (provider_name) and,
    for a moderation flag, the reasons and the flagged input; without them
    the cause of a refusal cannot be told."""
    error = reply.get("error") if isinstance(reply.get("error"), dict) else {}
    found = {name: error[name] for name in ("code", "metadata") if name in error}
    if "raw" in reply:
        found["raw"] = reply["raw"]
    if not found:
        return ""
    text = json.dumps(found, ensure_ascii=False)
    if len(text) > DETAILS_IN_MESSAGE:
        text = text[:DETAILS_IN_MESSAGE] + "… (whole in the record)"
    return f" [OpenRouter's details: {text}]"


def failure_text(status, message, reply, request):
    """Why a request will not succeed if sent again unchanged; request names
    it in the message ("Gemini request")."""
    message += details(reply)
    if status == 401:
        return f"OpenRouter rejected the key (401): {message}; check {KEY_NAME} in {key_file()}"
    if status == 402:
        return f"OpenRouter balance too low (402): {message}; top up the balance"
    return f"{request} failed ({status}): {message}"


def attempt_line(number, attempt):
    line = f"attempt {number}: {attempt['status']} in {attempt['seconds']:.1f}s"
    return line + (f": {attempt['error'][:200]}" if "error" in attempt else "")
