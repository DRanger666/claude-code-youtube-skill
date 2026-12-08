#!/usr/bin/env python3
"""Transcribe a YouTube video's sound with a speech-to-text model, through
OpenRouter: a second route to a transcript, beside Gemini's (gemini_video.py
--transcript), for a video without usable captions.

The sound is cut here from the video's kept audio track (media.py downloads
each video once), as mono MP3, exactly as the Gemini route cuts it, and sent
to OpenRouter's /audio/transcriptions with one key, OPENROUTER_API_KEY. The
model is Microsoft's MAI-Transcribe 2.5, served only by Azure, with speaker
labels on. Without --start and --end the whole video goes in one request; a
45-minute debate took 19 seconds and cost $0.076 (experiments
2026-12-05-mai-transcribe).

The model returns segments with start and end times and a speaker number, and
every word with its times. It does not mark doubt: no confidence per word
or segment came back, so unlike Gemini's transcripts nothing tells a clear
word from a guessed one, and the same audio sent twice came back with a few
words different. Speakers are numbered by the model (S0, S1, ...), not named;
the numbers hold only within one request, and one person can get two.

The answer is saved in the store (store.py), in the video's material/ folder,
as speech_START-ENDs_ID.md: one line per stretch of speech, "[MM:SS.mmm]
S0: text", in video time; a segment longer than LONG_SEGMENT_SECONDS is split
at sentence ends by its words' times. The model's whole reply, its times moved
to the video's, is kept beside it as NAME.reply.json, and the request's record
as NAME.record.json. Every request is also one JSON line in the store's
speech-requests.jsonl. stderr names the answer before anything is sent, gets
a line per attempt, and a summary with the cost at the end. The answer is
also printed; to give the user a copy, store.py copy copies it out of the store.
"""

import argparse
import base64
import hashlib
import json
import os
import random
import secrets
import signal
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # python3 -I leaves it off
import gemini_video  # noqa: E402  (the key, its fingerprint, OpenRouter's error details, the record log)
import media  # noqa: E402
import store  # noqa: E402

MODEL = "microsoft/mai-transcribe-2.5"
ENDPOINT = "https://openrouter.ai/api/v1/audio/transcriptions"
# Where OpenRouter's speech-to-text guide says the generation ID comes.
GENERATION_HEADER = "X-Generation-Id"
# Azure is the model's only endpoint; never another provider. Speaker labels
# are Azure's option, passed by OpenRouter (experiments 2026-12-05-mai-transcribe).
PROVIDER = {"only": ["azure"], "allow_fallbacks": False,
            "options": {"azure": {"diarization": {"enabled": True}}}}
TIMEOUT_SECONDS = 1800
RETRIES = 4
FIRST_RETRY_SECONDS = 5
MAX_RETRY_SECONDS = 60
TRANSIENT_STATUSES = gemini_video.TRANSIENT_STATUSES
# A segment longer than this is split into lines at sentence ends; one segment
# of the debate ran 447 seconds.
LONG_SEGMENT_SECONDS = 30
LINE_SECONDS = 15
SENTENCE_ENDS = (".", "?", "!", "।", "॥", "؟", "。", "？", "！")


class TranscribeError(Exception):
    """A request that ended without a transcript; the message says why."""


def build_request(clip, model=MODEL):
    return {"model": model,
            "input_audio": {"data": base64.b64encode(clip).decode("ascii"), "format": "mp3"},
            "response_format": "verbose_json",
            "timestamp_granularities": ["segment", "word"],
            "provider": PROVIDER}


def post(key, body):
    """Send one request and return (HTTP status, decoded JSON, generation ID).
    OpenRouter's transcription reply has no id in its body; the generation ID,
    which identifies the request on OpenRouter's side, comes only in the
    X-Generation-Id header (None when there is none)."""
    request = urllib.request.Request(
        ENDPOINT,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"},
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
            return response.status, json.load(response), response.headers.get(GENERATION_HEADER)
    except urllib.error.HTTPError as error:
        text = error.read().decode("utf-8", errors="replace")
        generation = error.headers.get(GENERATION_HEADER) if error.headers else None
        try:
            return error.code, json.loads(text), generation
        except json.JSONDecodeError:
            return error.code, {"raw": text[:gemini_video.RAW_REPLY_CHARACTERS]}, generation
    except (urllib.error.URLError, TimeoutError) as error:
        reason = getattr(error, "reason", None) or error
        return 0, {"error": {"message": f"{type(error).__name__}: {reason}"}}, None


def failure(status, message, reply):
    """The error for a request that will not succeed if sent again unchanged."""
    message += gemini_video.details(reply)
    if status == 401:
        return TranscribeError(f"OpenRouter rejected the key (401): {message}; "
                               f"check {gemini_video.KEY_NAME} in {gemini_video.key_file()}")
    if status == 402:
        return TranscribeError(f"OpenRouter balance too low (402): {message}; top up the balance")
    return TranscribeError(f"Transcription request failed ({status}): {message}")


def call(key, body, attempts, send=None, sleep=time.sleep, now=time.time, log=gemini_video.log_to_stderr):
    """Return the first reply with segments. When the service is overloaded or
    unreachable, waits longer each time and tries again. Appends each attempt
    to attempts, with OpenRouter's whole reply for one that failed."""
    send = send or post
    for retry in range(RETRIES + 1):
        started = now()
        status, payload, generation = send(key, body)
        if status == 200 and not isinstance(payload.get("segments"), list):
            status = 502  # a reply without segments: the provider failed
        error = payload.get("error") if isinstance(payload.get("error"), dict) else {}
        message = "" if status == 200 else str(error.get("message", "") or "no segments in the reply")
        attempts.append({"status": status, "seconds": round(now() - started, 1)})
        if generation:
            attempts[-1]["response_id"] = generation
        if message:
            attempts[-1]["error"] = message
        if status != 200:
            attempts[-1]["reply"] = payload
        log(gemini_video.attempt_line(len(attempts), attempts[-1]))
        if status == 200:
            return payload
        if status not in TRANSIENT_STATUSES:
            raise failure(status, message, payload)
        if retry < RETRIES:
            sleep(min(FIRST_RETRY_SECONDS * 2**retry, MAX_RETRY_SECONDS) + random.uniform(0, 1))
    raise TranscribeError(f"Transcription service overloaded or unreachable ({status}) after {RETRIES + 1} "
                          f"attempts: {message}{gemini_video.details(payload)}; try again in a few minutes")


def shift_reply(reply, seconds):
    """The reply with every segment's and word's times moved by seconds, from
    the clip's start to the video's."""
    moved = json.loads(json.dumps(reply))
    for item in [*moved.get("segments", []), *moved.get("words", [])]:
        for field in ("start", "end"):
            if isinstance(item.get(field), (int, float)):
                item[field] = round(item[field] + seconds, 3)
    return moved


def stamp(seconds):
    milliseconds = round(seconds * 1000)
    return f"{milliseconds // 60000:02d}:{milliseconds % 60000 // 1000:02d}.{milliseconds % 1000:03d}"


def segment_lines(segment, words):
    """A segment as (start, text) lines: whole, or, when it is long and its
    words came back, split at a sentence end once a line has run LINE_SECONDS."""
    start, end = segment["start"], segment["end"]
    own = [word for word in words if word.get("speaker") == segment.get("speaker")
           and start - 0.01 <= word["start"] and word["end"] <= end + 0.01]
    if end - start <= LONG_SEGMENT_SECONDS or not own:
        return [(start, segment["text"].strip())]
    lines, current = [], []
    for word in own:
        current.append(word)
        if word["start"] - current[0]["start"] >= LINE_SECONDS and word["word"].endswith(SENTENCE_ENDS):
            lines.append(current)
            current = []
    if current:
        lines.append(current)
    return [(line[0]["start"], " ".join(word["word"] for word in line)) for line in lines]


def readable(reply, video, start, end, model):
    """The transcript as text: a header saying what it is and is not, then one
    line per stretch of speech, in video time."""
    speakers = sorted({segment.get("speaker") for segment in reply["segments"]
                       if segment.get("speaker") is not None})
    lines = [
        f"# Transcript of {media.watch_url(video)}, {start}-{end} s, by {model}",
        "",
        f"Times are in the video. Speakers are numbered by the model ({len(speakers)} heard: "
        + (", ".join(f"S{speaker}" for speaker in speakers) or "none labelled")
        + "), not named; the numbers hold only within this transcript, and one person can get two. "
        + "Language detected: "
        + f"{reply.get('language') or 'not given'}. The model does not mark doubt: every word reads as "
        "certain, clear or not, and the same audio sent again can come back with some words different.",
        "",
    ]
    words = reply.get("words") or []
    for segment in reply["segments"]:
        who = f"S{segment['speaker']}" if segment.get("speaker") is not None else "S?"
        for at, text in segment_lines(segment, words):
            if text:
                lines.append(f"[{stamp(at)}] {who}: {text}")
    return "\n".join(lines)


def parse_arguments():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--video-url", required=True)
    parser.add_argument("--start", type=int, help="seconds; default 0")
    parser.add_argument("--end", type=int, help="seconds; default the end of the video")
    parser.add_argument("--note", help="why this request, kept in its record")
    parser.add_argument("--caller", default="claude-code", help="who asked, kept in the record")
    parser.add_argument("--allow-over-media-limit", action="store_true",
                        help="download this video even past the store's kept-media limit; only when the user agrees")
    parser.add_argument("--repeat", action="store_true", help="send even if the same request is running")
    args = parser.parse_args()
    if args.start is not None and args.start < 0:
        parser.error("--start must be 0 or more")
    if args.start is not None and args.end is not None and args.end <= args.start:
        parser.error("Require start < end")
    args.video = store.video_id(args.video_url)
    if args.video is None:
        parser.error(f"Not a YouTube video link or ID: {args.video_url}")
    return args


def request_key(video, start, end, model):
    same = {"video": video, "start": start, "end": end, "model": model}
    return hashlib.sha256(json.dumps(same, sort_keys=True).encode("utf-8")).hexdigest()


def claim(args, record, name):
    """Mark the request as running, unless the same one already is."""
    folder = store.material_folder(args.video)
    key = request_key(args.video, record["start"], record["end"], record["model"])
    with store.requests_lock():
        same = [other for other, marker in store.running(args.video).items() if marker.get("key") == key]
        if same and not args.repeat:
            raise TranscribeError(f"The same transcription is running ({same[0]}); wait for it and read its "
                                  "answer from the store, or send with --repeat")
        store.write_json(folder / f"{name}.running", {
            "id": record["id"], "pid": os.getpid(), "key": key, "caller": args.caller,
            "started": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())})
    gemini_video.log_to_stderr(f"answer: {folder / name}")


def transcribe(args, record):
    """Cut the clip, send it, save the answer and the reply, and fill in the
    record; return the answer's name if the request got that far."""
    key = gemini_video.load_key()
    record["key"] = {"fingerprint": gemini_video.fingerprint(key)}
    _, audio = media.fetch(args.video, record.setdefault("media", {}), need_video=False,
                           allow_over_limit=args.allow_over_media_limit, log=gemini_video.log_to_stderr)
    length = media.duration(audio)
    start = args.start or 0
    end = args.end if args.end is not None else int(-(-length // 1))
    if start >= length:
        raise TranscribeError(f"--start {start} is past the end of the audio ({length:.0f} s)")
    record.update(start=start, end=end)
    name = f"speech_{start}-{end}s_{record['id']}.md"
    claim(args, record, name)
    try:
        clip = media.cut_audio(audio, start, end)
        record["clip"] = {"bytes": len(clip)}
        reply = call(key, build_request(clip, record["model"]), record["attempts"])
        if "response_id" in record["attempts"][-1]:
            record["response_id"] = record["attempts"][-1]["response_id"]
        record["usage"] = reply.get("usage", {})
        record["language"] = reply.get("language")
        record["speakers"] = len({segment.get("speaker") for segment in reply["segments"]} - {None})
        folder = store.material_folder(args.video)
        moved = shift_reply(reply, start)
        store.write_atomic(folder / f"{name}{store.REPLY}", json.dumps(moved, ensure_ascii=False) + "\n")
        text = readable(moved, args.video, start, end, record["model"])
        store.write_atomic(folder / name, text + "\n")
        record["answer"] = str(folder / name)
        gemini_video.deliver(args, record, text, complete=True)
    finally:
        record["name"] = name
    return name


def summary_line(record):
    line = f"request {record['id']} {record['outcome']} in {record['seconds']:.1f}s; {record['model']}"
    usage = record.get("usage") or {}
    if usage.get("seconds") is not None:
        line += f"; audio {usage['seconds']} s"
    if record.get("speakers") is not None:
        line += f", {record['speakers']} speakers, language {record.get('language')}"
    if usage.get("cost") is not None:
        line += f"; cost ${usage['cost']:.4f}"
    return line


def stop(signum, frame):
    raise TranscribeError("Stopped by the caller before the transcript came back")


def main():
    args = parse_arguments()
    signal.signal(signal.SIGTERM, stop)
    record = {
        "id": time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()) + "-" + secrets.token_hex(2),
        "video": media.watch_url(args.video),
        "mode": "speech",
        "start": args.start,
        "end": args.end,
        "model": MODEL,
        "caller": args.caller,
        "note": args.note,
        "attempts": [],
    }
    started = time.time()
    try:
        transcribe(args, record)
        record["outcome"] = "ok"
    except (TranscribeError, store.StoreError, media.MediaError) as error:
        record["outcome"] = "failed"
        record["error"] = str(error)
    record["seconds"] = round(time.time() - started, 1)
    name = record.pop("name", None)
    if name is not None:
        folder = store.material_folder(args.video)
        if record["attempts"]:
            store.write_json(folder / f"{name}{store.RECORD}", record)
        (folder / f"{name}.running").unlink(missing_ok=True)
    gemini_video.save_record(record, store.speech_requests_file())
    gemini_video.log_to_stderr(summary_line(record))
    if "error" in record:
        sys.exit(record["error"])


if __name__ == "__main__":
    main()
