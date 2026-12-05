#!/usr/bin/env python3
"""Ask Gemini about a clip or stills of a YouTube video, through OpenRouter.

Everything sent is cut here from the video's kept files (media.py downloads
each video once). A question (--prompt) sends the clip as a 360p MP4 with its
sound, so Gemini sees and hears it; its [MM:SS] times are moved to the video's.
A question with --stills sends the frames at those times instead, at the kept
resolution, each labelled with its time, for anything that needs careful
looking, such as text. A transcript (--transcript) needs only the sound: the
clip is cut from the kept audio track and sent as audio, and the answer's
timestamps are moved from the clip's start to the video's.

Requests go to OpenRouter's Chat Completions with one key, OPENROUTER_API_KEY,
pinned to Google AI Studio's standard endpoint: never Vertex (whose transcript
times drifted in tests), never another provider. When the model is overloaded
or unreachable, it waits and retries.

Every answer is saved in the store (store.py), in the video's gemini/ folder,
with its record beside it as NAME.record.json; a cut-off answer is saved as
NAME.partial, and a failed request leaves only its record. stderr names the
file ("answer: PATH") before anything is sent, also when the answer will come
from an identical request. The answer is also printed, or
copied to --output. While the request runs, NAME.running marks it; a request
identical to one running in another process waits for that one and uses its
answer, unless --repeat asks for a second, independent answer.

Every request is also recorded as one JSON line in the store's
gemini-requests.jsonl: the clip, the settings, the key's fingerprint (never
its value), each attempt, Gemini's finish reason, OpenRouter's token counts
and cost as returned, the thought summary, a hash of the prompt (and schema)
sent, and where the answer went. stderr gets a line per attempt as it happens
and a summary at the end; both are made from the record, and the summary
carries its id.
"""

import argparse
import base64
import hashlib
import json
import os
import random
import re
import secrets
import signal
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # python3 -I leaves it off
import media  # noqa: E402
import store  # noqa: E402


# Defaults for the settings a caller can choose. Without --max-output-tokens
# the limit is the model's own maximum. gemini-4-hydrogen thinks at "high"
# unless told otherwise; "medium" is where we start, to adjust from records.
MODEL = "google/gemini-4-hydrogen"
THINKING_LEVEL = "medium"
# Stills have their own default: reading an image leans on vision and on
# `detail`, and higher levels cost 3-4 times as much without reading better
# (experiments 2026-11-21-content-types). Transcripts and clips keep medium.
STILLS_THINKING_LEVEL = "low"
# `high` by default; `low` saved only 2-8% a request and lost about two pixels
# of margin; `original` is not offered: twice the image tokens, no reliable gain.
DETAILS = ("high", "low")
# gemini-4-hydrogen's levels. It has no "minimal": Google's API rejects it, and
# OpenRouter silently runs it as "low" (checked 2026-11-21).
THINKING_LEVELS = ("low", "medium", "high", "xhigh")
ENDPOINT = "https://openrouter.ai/api/v1/chat/completions"
# Google AI Studio's standard endpoint or nothing: no fallback to Vertex or any
# other provider, and no endpoint that would ignore a parameter, such as the
# transcript schema (experiments 2026-11-22-transcript-schema,
# 2026-11-23-schema-thinking).
PROVIDER = {"only": ["google-ai-studio"], "allow_fallbacks": False, "require_parameters": True}
KEY_NAME = "OPENROUTER_API_KEY"
TIMEOUT_SECONDS = 600
# Overload spikes last minutes, so the waits are long: 5, 10, 20, 40 seconds,
# plus jitter.
RETRIES = 4
FIRST_RETRY_SECONDS = 5
MAX_RETRY_SECONDS = 60
TRANSIENT_STATUSES = {0, 408, 429, 500, 502, 503, 504}
# A reply that is not JSON is kept up to this many characters.
RAW_REPLY_CHARACTERS = 20000
# OpenRouter's error details go into the error message up to this many
# characters; the record keeps them whole.
DETAILS_IN_MESSAGE = 600

TRANSCRIPT_PROMPT = (
    "TRANSCRIPT-ONLY MODE. Transcribe every audible human vocal passage containing "
    "linguistic content in the supplied audio. Preserve the words and repetitions "
    "as heard; do not summarize, paraphrase, translate, romanize, interpret, or "
    "correct them. Use the original language and its native script. Separate sung "
    "from spoken passages. Do not describe visuals, music, mood, story, themes, "
    "people, or actions. Do not add commentary. Every timestamp must be a string in "
    "fixed MM:SS.mmm format measured from the beginning of the supplied audio; for example, "
    "5 minutes 26.5 seconds must be written as 05:26.500, never as 526.5 or as "
    "elapsed seconds. The minute component must have at least two digits and may "
    "exceed 99 for long audio. Cover the complete supplied audio. "
    # The nudge and the marking below replaced "Mark unclear words as uncertain
    # rather than inventing them; use [inaudible] only when no reliable wording
    # can be recovered.", whose schema had only an undefined per-segment
    # "audibility". With them, at thinking medium, every debate run marked doubt
    # where Gemini on the web marked [unclear], and clear speech stayed unmarked
    # (experiments 2026-11-25-transcript-marking, version v3).
    "YouTube audio varies widely: lectures, interviews, debates, live streams, phone and video-call "
    "recordings, songs. Some of it is harder than it first sounds: people talking over each other, "
    "several speakers, unfamiliar accents or dialects, mixed languages, poor microphones, dropped "
    "connections, music or noise under the speech. Whenever you notice even a hint of any of these, "
    "reason more carefully about that stretch before you write it. "
    "Mark doubt inside the text, word by word, by the quality of the sound itself. Where a word's sound "
    "is faint, masked by noise or another voice, distorted, or cut off by the recording or the "
    "connection, write your best reading in braces with a question mark, like {word?}. Where the sound "
    "is too poor to suggest any word, write [unclear]. Where several people speak at once and no single "
    "voice can be followed, write [crosstalk]; where one voice can still be followed, transcribe it and "
    "mark only what cannot. Unmarked words mean their sound was clear. "
    "Return only the specified JSON structure."
)
# Named in each transcript's record, beside a hash of the prompt and schema,
# so a later session can tell a transcript made with an older prompt. Raise
# it with any change to the prompt or the schema.
TRANSCRIPT_PROMPT_VERSION = "v3"
# How often a request waiting for an identical one checks whether it ended.
WAIT_SECONDS = 5

# Added to every question, so the answer's times can be found and moved from
# the clip's start to the video's; other numbers in a free answer, such as
# a score or a verse, are left alone.
TIMES_NOTE = "Write every time you give as [MM:SS] in square brackets, counted from the start of this clip."
CLIP_TIME = re.compile(r"\[(\d{1,3}):([0-5]\d)(\.\d+)?\]")
# Added to every stills question. The `?` sentence is the one the stills
# experiments used: a `?` warns of a character Gemini could not read, though
# its absence proves nothing (2026-11-21-content-types, 2026-11-21-claims-audit).
STILLS_NOTE = ("Each image above is a still from the video, labelled with its time in the video. "
               "Write ? for any character you cannot read.")

TIMESTAMP_SCHEMA = {
    "type": "string",
    "pattern": r"^[0-9]{2,}:[0-5][0-9]\.[0-9]{3}$",
}

TRANSCRIPT_RESPONSE_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "clip_start_timestamp": TIMESTAMP_SCHEMA,
        "clip_end_timestamp": TIMESTAMP_SCHEMA,
        "segments": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "start_timestamp": TIMESTAMP_SCHEMA,
                    "end_timestamp": TIMESTAMP_SCHEMA,
                    "vocal_type": {
                        "type": "string",
                        "enum": ["sung", "spoken", "spoken_over_music", "other"],
                    },
                    # A free string came back as ben, bn, bne (another language), eng, en or
                    # English across requests; with this, bn or en every time (checked 2026-11-23).
                    "language": {
                        "type": "string",
                        "pattern": "^[a-z]{2}$",
                        "description": "The ISO 639-1 two-letter code of the segment's language, such as bn or en",
                    },
                    "text": {
                        "type": "string",
                        "description": (
                            "The words as heard, in the original language and script. Doubt is marked inside "
                            "the text by the quality of the sound: {word?} where the word's sound is faint, "
                            "masked, distorted or cut off, [unclear] where the sound suggests no word, "
                            "[crosstalk] where overlapping voices cannot be followed. Unmarked words were clear."
                        ),
                    },
                },
                "required": [
                    "start_timestamp",
                    "end_timestamp",
                    "vocal_type",
                    "language",
                    "text",
                ],
            },
        },
        "completed_through_timestamp": TIMESTAMP_SCHEMA,
        "transcription_complete": {"type": "boolean"},
        "truncation_detected": {"type": "boolean"},
    },
    "required": [
        "clip_start_timestamp",
        "clip_end_timestamp",
        "segments",
        "completed_through_timestamp",
        "transcription_complete",
        "truncation_detected",
    ],
}


class GeminiError(Exception):
    """A request that ended without a complete answer; the message says why."""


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
        raise GeminiError(f"Missing OpenRouter key file: {path}")
    for line in path.read_text(encoding="utf-8").splitlines():
        name, _, value = line.partition("=")
        if name.strip() == KEY_NAME and value.strip():
            return value.strip()
    raise GeminiError(f"Missing {KEY_NAME} in {path}")


def fingerprint(value):
    """A short hash that tells keys apart in records without revealing them."""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:8]


video_id = store.video_id


def text_hash(prompt, schema=None):
    """A hash of the exact prompt sent, and the schema if any, so records can
    show whether two answers were asked the same way."""
    content = json.dumps({"prompt": prompt, "schema": schema}, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def transcript_prompt_hash():
    return text_hash(TRANSCRIPT_PROMPT, TRANSCRIPT_RESPONSE_SCHEMA)


def shift_timestamps(text, seconds):
    """Move a transcript's timestamps by seconds, from the clip's start to the
    video's; None if the answer is not the expected JSON."""
    def shift(stamp):
        minutes, rest = stamp.split(":")
        milliseconds = round((int(minutes) * 60 + float(rest) + seconds) * 1000)
        return f"{milliseconds // 60000:02d}:{milliseconds % 60000 // 1000:02d}.{milliseconds % 1000:03d}"
    try:
        transcript = json.loads(text)
        for field in ("clip_start_timestamp", "clip_end_timestamp", "completed_through_timestamp"):
            transcript[field] = shift(transcript[field])
        for segment in transcript["segments"]:
            segment["start_timestamp"] = shift(segment["start_timestamp"])
            segment["end_timestamp"] = shift(segment["end_timestamp"])
    except (ValueError, KeyError, TypeError, AttributeError):
        return None
    return json.dumps(transcript, ensure_ascii=False, indent=2)


def shift_clip_times(text, seconds):
    """Move the [MM:SS] times of a free answer by whole seconds, from the
    clip's start to the video's; return the text and how many moved."""
    def shift(match):
        total = int(match[1]) * 60 + int(match[2]) + seconds
        return f"[{total // 60:02d}:{total % 60:02d}{match[3] or ''}]"
    return CLIP_TIME.subn(shift, text)


def video_part(clip):
    """An MP4 clip with its sound; Gemini hears the sound track too."""
    return {"type": "video_url", "video_url": {"url": "data:video/mp4;base64," + base64.b64encode(clip).decode("ascii")}}


def audio_part(clip):
    return {"type": "input_audio", "input_audio": {"data": base64.b64encode(clip).decode("ascii"), "format": "mp3"}}


def clock(seconds):
    """A time in the video as MM:SS, with milliseconds only if it has them."""
    milliseconds = round(seconds * 1000)
    minutes, rest = divmod(milliseconds, 60000)
    text = f"{minutes:02d}:{rest // 1000:02d}"
    return text + (f".{rest % 1000:03d}".rstrip("0") if rest % 1000 else "")


def still_parts(mime, stills, detail):
    """Each still after a line giving its time in the video."""
    parts = []
    for time, image in stills:
        parts.append({"type": "text", "text": f"Still at [{clock(time)}]:"})
        parts.append({"type": "image_url", "image_url": {
            "url": f"data:{mime};base64," + base64.b64encode(image).decode("ascii"), "detail": detail}})
    return parts


def build_request(parts, prompt, model=MODEL, thinking_level=None, max_output_tokens=None):
    """The Chat Completions body: the media parts first, then the prompt. A
    transcript's schema goes as a strict response_format, which OpenRouter
    passes to Gemini (experiments 2026-11-22-transcript-schema)."""
    body = {"model": model, "provider": PROVIDER}
    if thinking_level:
        body["reasoning"] = {"effort": thinking_level}
    if max_output_tokens:
        body["max_tokens"] = max_output_tokens
    if prompt is None:
        prompt = TRANSCRIPT_PROMPT
        body["response_format"] = {"type": "json_schema", "json_schema": {
            "name": "transcript", "strict": True, "schema": TRANSCRIPT_RESPONSE_SCHEMA}}
    body["messages"] = [{"role": "user", "content": [*parts, {"type": "text", "text": prompt}]}]
    return body


def post(key, body):
    """Send one request and return (HTTP status, decoded JSON)."""
    request = urllib.request.Request(
        ENDPOINT,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"},
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
            return response.status, json.load(response)
    except urllib.error.HTTPError as error:
        text = error.read().decode("utf-8", errors="replace")
        try:
            return error.code, json.loads(text)
        except json.JSONDecodeError:
            # Not JSON, such as a proxy's HTML page: keep it as it came.
            return error.code, {"raw": text[:RAW_REPLY_CHARACTERS]}
    except (urllib.error.URLError, TimeoutError) as error:
        reason = getattr(error, "reason", None) or error
        return 0, {"error": {"message": f"{type(error).__name__}: {reason}"}}


def log_to_stderr(line):
    print(line, file=sys.stderr, flush=True)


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


def failure(status, message, reply):
    """The error for a request that will not succeed if sent again unchanged."""
    message += details(reply)
    if status == 401:
        return GeminiError(f"OpenRouter rejected the key (401): {message}; check {KEY_NAME} in {key_file()}")
    if status == 402:
        # Video is refused below $1.00 of balance, whatever the request costs.
        return GeminiError(f"OpenRouter balance too low (402): {message}; top up the balance")
    return GeminiError(f"Gemini request failed ({status}): {message}")


def call_gemini(key, body, attempts, send=None, sleep=time.sleep, now=time.time, log=log_to_stderr):
    """Return the first successful response. When the model is overloaded or
    unreachable, waits longer each time and tries again. Appends each attempt
    to attempts, and logs it. send defaults to post(), looked up at each call."""
    send = send or post
    for retry in range(RETRIES + 1):
        started = now()
        status, payload = send(key, body)
        if status == 200 and not payload.get("choices"):
            status = 502  # an answer with no choice: the provider failed
        message = "" if status == 200 else str(payload.get("error", {}).get("message", ""))
        attempts.append({"status": status, "seconds": round(now() - started, 1)})
        if message:
            attempts[-1]["error"] = message
        if status != 200:
            # The whole reply, since its details are often all there is to
            # tell why a request failed.
            attempts[-1]["reply"] = payload
        log(attempt_line(len(attempts), attempts[-1]))
        if status == 200:
            return payload
        if status not in TRANSIENT_STATUSES:
            raise failure(status, message, payload)
        if retry < RETRIES:
            sleep(min(FIRST_RETRY_SECONDS * 2**retry, MAX_RETRY_SECONDS) + random.uniform(0, 1))
    raise GeminiError(
        f"Gemini overloaded or unreachable ({status}) after {RETRIES + 1} attempts: "
        f"{message}{details(payload)}; try again in a few minutes"
    )


def record_response(record, response):
    """Copy what OpenRouter said about the answer into the record, and return
    the answer. The finish reason is Gemini's own (native_finish_reason, such
    as STOP or MAX_TOKENS); the thought summary is message.reasoning."""
    choice = response["choices"][0]
    message = choice.get("message", {})
    record["finish_reason"] = choice.get("native_finish_reason") or "UNKNOWN"
    record["usage"] = response.get("usage", {})
    for field, name in [("provider", "provider"), ("service_tier", "service_tier"), ("model", "model_version"),
                        ("id", "response_id")]:
        if field in response:
            record[name] = response[field]
    record["thoughts"] = message.get("reasoning") or ""
    return message.get("content") or ""


def still_times(text):
    """Comma-separated times in seconds, such as 2531,2532.5."""
    try:
        times = [round(float(item), 3) for item in text.split(",")]
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a list of seconds: {text}") from None
    if any(not 0 <= time < float("inf") for time in times):
        raise argparse.ArgumentTypeError(f"times must be 0 or more seconds: {text}")
    return times


def parse_arguments():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--video-url", required=True)
    parser.add_argument("--start", type=int, help="seconds; for a clip (--transcript, or --prompt without --stills)")
    parser.add_argument("--end", type=int, help="seconds")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--transcript", action="store_true")
    mode.add_argument("--prompt")
    parser.add_argument("--stills", type=still_times,
                        help="with --prompt: send the frames at these times (comma-separated seconds) instead of a clip")
    parser.add_argument("--detail", choices=DETAILS, help="with --stills: how closely Gemini looks; default high")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--model", default=MODEL, help="an OpenRouter model ID")
    parser.add_argument("--thinking-level", choices=THINKING_LEVELS,
                        help=f"default {THINKING_LEVEL}, {STILLS_THINKING_LEVEL} for stills; "
                             "which levels a model accepts differs")
    parser.add_argument("--max-output-tokens", type=int, help="thinking and answer together")
    parser.add_argument("--note", help="why these settings, kept in the request record")
    parser.add_argument("--caller", default="claude-code", help="who asked, kept in the request record")
    parser.add_argument("--allow-over-media-limit", action="store_true",
                        help="download this video even past the store's kept-media limit; only when the user agrees")
    parser.add_argument("--repeat", action="store_true",
                        help="send even if an identical request is running, for a second, independent answer")
    args = parser.parse_args()
    if args.stills is not None:
        if args.prompt is None:
            parser.error("--stills needs --prompt")
        if args.start is not None or args.end is not None:
            parser.error("--stills takes its times instead of --start and --end")
        args.detail = args.detail or DETAILS[0]
        args.thinking_level = args.thinking_level or STILLS_THINKING_LEVEL
    else:
        if args.detail is not None:
            parser.error("--detail is for --stills")
        if args.start is None or args.end is None:
            parser.error("--start and --end are required, except with --stills")
        if not 0 <= args.start < args.end:
            parser.error("Require 0 <= start < end")
        args.thinking_level = args.thinking_level or THINKING_LEVEL
    if args.max_output_tokens is not None and args.max_output_tokens < 1:
        parser.error("--max-output-tokens must be positive")
    args.video = video_id(args.video_url)
    if args.video is None:
        parser.error(f"Not a YouTube video link or ID: {args.video_url}")
    return args


def new_record(args):
    """The request as asked; ask() adds what happened."""
    if args.stills is not None:
        where = {"mode": "stills", "stills": {"asked": args.stills, "detail": args.detail}}
    else:
        where = {"start": args.start, "end": args.end, "mode": "transcript" if args.prompt is None else "prompt"}
    record = {
        "id": time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()) + "-" + secrets.token_hex(2),
        "video": media.watch_url(args.video),
        **where,
        "prompt": args.prompt,
        "model": args.model,
        "thinking_level": args.thinking_level,
        "max_output_tokens": args.max_output_tokens,
        "caller": args.caller,
        "note": args.note,
        "attempts": [],
    }
    if args.prompt is None:
        record["prompt_version"] = TRANSCRIPT_PROMPT_VERSION
    return record


def answer_name(args, record):
    """The answer's file name in the store: the kind, the span, the request id."""
    if args.stills is not None:
        times = sorted(set(args.stills))
        span = f"{times[0]:g}s" if len(times) == 1 else f"{times[0]:g}-{times[-1]:g}s"
        return f"stills_{span}_{record['id']}.md"
    kind, suffix = ("transcript", "json") if args.prompt is None else ("question", "md")
    return f"{kind}_{args.start}-{args.end}s_{record['id']}.{suffix}"


def request_key(args):
    """What makes two requests the same request."""
    same = {"start": args.start, "end": args.end, "stills": args.stills, "detail": args.detail, "prompt": args.prompt,
            "model": args.model, "thinking_level": args.thinking_level, "max_output_tokens": args.max_output_tokens}
    return hashlib.sha256(json.dumps(same, sort_keys=True).encode("utf-8")).hexdigest()


def claim(args, record):
    """Claim the answer's name in the store, with a .running marker, and return
    it; or, when an identical request is running in another process (and not
    --repeat), wait for it to end and return None after delivering its answer."""
    folder = store.material_folder(args.video)
    key = request_key(args)
    with store.requests_lock():
        same = [(name, marker) for name, marker in store.running(args.video).items() if marker.get("key") == key]
        if not same or args.repeat:
            name = answer_name(args, record)
            store.write_json(folder / f"{name}.running", {
                "id": record["id"], "pid": os.getpid(), "key": key, "caller": args.caller,
                "started": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())})
            log_to_stderr(f"answer: {folder / name}")
            return name
    other, marker = same[0]
    log_to_stderr(f"answer: {folder / other}")
    log_to_stderr(f"waiting for the same request, started {marker.get('started')} by {marker.get('caller')} "
                  f"({other}); --repeat would send this one too")
    while other in store.running(args.video):
        time.sleep(WAIT_SECONDS)
    record["waited_for"] = other
    finished = store.read_json(folder / f"{other}{store.RECORD}") or {}
    if finished.get("outcome") == "ok" and (folder / other).is_file():
        record["answer"] = str(folder / other)
        deliver(args, record, (folder / other).read_text(encoding="utf-8").rstrip("\n"), complete=True)
        return None
    raise GeminiError(f"The same request, sent by another process ({other}), ended "
                      f"{finished.get('outcome', 'without a record')}"
                      + (f": {finished['error']}" if finished.get("error") else "")
                      + "; change the request, or send it with --repeat")


def deliver(args, record, text, complete):
    """Print the answer, or copy it to --output (as OUTPUT.partial if cut off)."""
    if args.output is None:
        print(text)
        return
    output = args.output if complete else Path(f"{args.output}.partial")
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(text + "\n", encoding="utf-8")
    record["output"] = str(output.resolve())
    print(output)


def ask(args, record, name):
    """Send the request, save the answer, and fill in the record; raise
    GeminiError if there is no complete answer."""
    key = load_key()
    record["key"] = {"fingerprint": fingerprint(key)}
    video, audio = media.fetch(args.video, record.setdefault("media", {}), need_video=args.prompt is not None,
                               allow_over_limit=args.allow_over_media_limit, log=log_to_stderr)
    if args.stills is not None:
        # The labels give each still's time in the video, so the answer's
        # times need no moving.
        mime, stills = media.cut_stills(video, args.stills)
        record["stills"].update(times=[time for time, _ in stills], format=mime,
                                bytes=sum(len(image) for _, image in stills))
        parts = still_parts(mime, stills, args.detail)
        question = f"{args.prompt}\n\n{STILLS_NOTE}"
    elif args.prompt is None:
        clip = media.cut_audio(audio, args.start, args.end)
        parts, question = [audio_part(clip)], None
        record["clip"] = {"bytes": len(clip)}
    else:
        clip = media.cut_video(video, audio, args.start, args.end)
        parts, question = [video_part(clip)], f"{args.prompt}\n\n{TIMES_NOTE}"
        record["clip"] = {"bytes": len(clip)}
    body = build_request(parts, question, args.model, args.thinking_level, args.max_output_tokens)
    record["prompt_sha256"] = transcript_prompt_hash() if question is None else text_hash(question)
    response = call_gemini(key, body, record["attempts"])
    text = record_response(record, response)
    if args.prompt is None:
        # Gemini heard only the clip; an answer that is not the expected JSON,
        # such as a cut-off one, keeps the clip's timestamps, and says so here.
        shifted = shift_timestamps(text, args.start)
        record["clip"]["timestamps_from"] = "video" if shifted else "clip"
        text = shifted or text
    elif args.stills is None:
        text, record["clip"]["times_moved"] = shift_clip_times(text, args.start)
    complete = record["finish_reason"] == "STOP"
    # An incomplete answer is kept, but never under a reusable name.
    saved = store.material_folder(args.video) / (name if complete else f"{name}.partial")
    store.write_atomic(saved, text + "\n")
    record["answer"] = str(saved)
    deliver(args, record, text, complete)
    if not complete:
        advice = "; use a smaller clip or fewer stills, a lower thinking level or a higher output limit"
        raise GeminiError(f"Incomplete answer (finishReason {record['finish_reason']})"
                          + (advice if record["finish_reason"] == "MAX_TOKENS" else ""))


def save_record(record, path):
    """Append the record as one line. A single write to a file opened for
    appending lands whole, so requests running at once do not mix lines; the
    log lock keeps it out of a rewrite of the log (store.move_old_material)."""
    line = (json.dumps(record, ensure_ascii=False) + "\n").encode("utf-8")
    with store.log_lock(path.parent):
        descriptor = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            os.write(descriptor, line)
        finally:
            os.close(descriptor)


def attempt_line(number, attempt):
    line = f"attempt {number}: {attempt['status']} in {attempt['seconds']:.1f}s"
    return line + (f": {attempt['error'][:200]}" if "error" in attempt else "")


def summary_line(record):
    """One line for people: how the request ended, its settings, its token
    counts and its cost, from OpenRouter's usage."""
    line = (
        f"request {record['id']} {record['outcome']} in {record['seconds']:.1f}s; {record['model']}, "
        f"thinking {record['thinking_level'] or 'model default'}, "
        f"output limit {record['max_output_tokens'] or 'model maximum'}"
    )
    if "finish_reason" in record:
        line += f"; {store.outcome_text(record)}"
    return line


def stop(signum, frame):
    raise GeminiError("Stopped by the caller before Gemini answered")


def main():
    args = parse_arguments()
    # A caller that gives up sends SIGTERM; the request is still recorded.
    signal.signal(signal.SIGTERM, stop)
    record = new_record(args)
    started = time.time()
    name = None
    try:
        name = claim(args, record)
        if name is None:
            record["outcome"] = "reused"
        else:
            ask(args, record, name)
            record["outcome"] = "ok"
    except (GeminiError, store.StoreError) as error:
        record["outcome"] = "incomplete" if "finish_reason" in record else "failed"
        record["error"] = str(error)
    record["seconds"] = round(time.time() - started, 1)
    if name is not None:
        folder = store.material_folder(args.video)
        # The record goes beside the answer only for a request that reached
        # Gemini; it is written before the marker goes, so a process waiting
        # for this request finds both.
        if record["attempts"]:
            store.write_json(folder / f"{name}{store.RECORD}", record)
        (folder / f"{name}.running").unlink(missing_ok=True)
    save_record(record, store.requests_file())
    log_to_stderr(summary_line(record))
    if "error" in record:
        sys.exit(record["error"])


if __name__ == "__main__":
    main()
