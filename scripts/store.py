"""The store: one folder per YouTube video, for what took money or time to get.

Its layout, file names and settings are described for anyone reading the
folder in STORE_README.md beside this script, which prepare() copies into the
store as README.md: that file is the one description of the layout and the
commands, so change it with the code. The store is ~/YouTube_store, or
$YOUTUBE_STORE.

Video IDs are 11 characters from A-Z a-z 0-9 _ -, checked before any path is
made from one. Folders get the yt- prefix, so no name starts with "-". IDs
that differ only by case are different videos, so the store needs a
case-sensitive file system (README.md, Requirements).

Before a download, the video's size, as YouTube gives it for the chosen
streams (or, if it gives none, an estimate from the length at a high rate),
is checked against two limits in settings.json: the total of kept
media (max_media_gb, 5 by default), and the disk space left afterwards
(min_free_gb, 5 by default). Over the first, the download does not start and
the kept videos are listed for the user to choose from; the user may also
allow this one download over it. The second is never passed.
"""

import argparse
import contextlib
import difflib
import fcntl
import json
import os
import re
import shutil
import sys
import tempfile
import time
import urllib.parse
from pathlib import Path

ID = re.compile(r"[A-Za-z0-9_-]{11}")
PREFIX = "yt-"
DEFAULT_SETTINGS = {"max_media_gb": 5, "min_free_gb": 5}
# For a video whose size YouTube does not give: the highest rate seen for
# 720p video and its audio (8.6 MB a minute on 2026-11-30; a lecture with
# little motion came to 2.4), so that the estimate errs high.
MB_PER_MINUTE = 9
# The audio track alone: 0.73 to 0.94 MB a minute on the eight videos kept by
# 2026-12-05 (lectures, debates, street interviews), rounded up.
AUDIO_MB_PER_MINUTE = 1
RECENT_SECONDS = 24 * 3600
RECORD = ".record.json"
# The service's whole reply: a speech-to-text answer's, with every word's
# times (transcribe.py), or YouTube's caption events (youtube_video.mjs).
REPLY = ".reply.json"
STATES = (".running", ".partial")


class StoreError(Exception):
    """A request the store refuses, or a file it cannot find; the message says why."""


def root():
    return Path(os.environ.get("YOUTUBE_STORE") or "~/YouTube_store").expanduser()


def requests_file():
    return root() / "gemini-requests.jsonl"


def speech_requests_file():
    return root() / "speech-requests.jsonl"


def video_id(text):
    """The 11-character ID from a YouTube link of any usual form, or a bare ID;
    None if there is none. Anything else in the link, such as a time, is
    dropped."""
    text = text.strip()
    if ID.fullmatch(text):
        return text
    parsed = urllib.parse.urlparse(text if "//" in text else f"https://{text}")
    host = (parsed.hostname or "").removeprefix("www.").removeprefix("m.")
    path = parsed.path.strip("/").split("/")
    if host == "youtu.be":
        candidate = path[0]
    elif host in ("youtube.com", "music.youtube.com") and path[0] == "watch":
        candidate = urllib.parse.parse_qs(parsed.query).get("v", [""])[0]
    elif host == "youtube.com" and path[0] in ("shorts", "live", "embed") and len(path) > 1:
        candidate = path[1]
    else:
        return None
    return candidate if ID.fullmatch(candidate) else None


def checked(video):
    if not isinstance(video, str) or not ID.fullmatch(video):
        raise StoreError(f"Not a YouTube video ID: {video!r}")
    return video


def folder(video):
    return root() / "video_data" / (PREFIX + checked(video))


def media_folder(video):
    return folder(video) / "media"


# Every answer for a video: Gemini's, the speech-to-text model's, and its
# captions from YouTube (youtube_video.mjs writes those); the kind at the start of each name says which service made it
# (STORE_README.md).
MATERIAL = "material"


def material_folder(video):
    return folder(video) / MATERIAL


# The user's own files: Claude's notes and summaries, copies of answers the
# user asked for, and whatever the user puts there for Claude to read. The
# skill and the connector write there only when asked, and never delete
# anything there. The web connector's file tools reach this folder and
# nothing else in the store.
FILES = "files"


def files_folder():
    return root() / FILES


def write_atomic(path, data):
    """Write to a temporary file beside path, then rename it into place, so a
    reader never sees half a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(descriptor, "wb") as file:
            file.write(data if isinstance(data, bytes) else data.encode("utf-8"))
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def write_json(path, value):
    write_atomic(path, json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def append_record(record, path):
    """Append a request's record to a request log as one line. A single write
    to a file opened for appending lands whole, so requests running at once do
    not mix lines."""
    line = (json.dumps(record, ensure_ascii=False) + "\n").encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        os.write(descriptor, line)
    finally:
        os.close(descriptor)


def read_json(path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default


LAYOUT = Path(__file__).resolve().parent / "STORE_README.md"


def prepare():
    """Make the store if it is missing, with settings.json holding the default
    limits for the user to change, and README.md describing the layout. Every
    way into the store passes here (settings() and held()), so README.md is
    rewritten as soon as the skill's copy differs from it."""
    root().mkdir(parents=True, exist_ok=True)
    path = root() / "settings.json"
    if not path.exists():
        write_json(path, DEFAULT_SETTINGS)
    text = LAYOUT.read_text(encoding="utf-8")
    readme = root() / "README.md"
    try:
        current = readme.read_text(encoding="utf-8")
    except FileNotFoundError:
        current = None
    if current != text:
        write_atomic(readme, text)


def settings():
    """The limits, from settings.json."""
    prepare()
    return {**DEFAULT_SETTINGS, **read_json(root() / "settings.json", {})}


@contextlib.contextmanager
def held(name, log=lambda line: None, waiting=""):
    """An exclusive lock on root()/name, waited for if another process holds it."""
    prepare()
    with open(root() / name, "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            if waiting:
                log(waiting)
            fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def media_lock(log=lambda line: None):
    """Held while media change: a download (one yt-dlp at a time, across every
    process) or a deletion."""
    return held(".media.lock", log, "waiting for another download to finish")


def requests_lock():
    """Held for a moment while a request looks for an identical one and claims its name."""
    return held(".requests.lock")


def info(video):
    return read_json(folder(video) / "info.json", {})


def update_info(video, **fields):
    write_json(folder(video) / "info.json", {**info(video), **fields})


def mark_used(video):
    update_info(video, last_used=int(time.time()))


def media_files(video):
    """{name: size} of the video's kept media."""
    path = media_folder(video)
    return {file.name: file.stat().st_size for file in path.iterdir() if file.is_file()} if path.is_dir() else {}


def kept_media(video):
    """The kept (video, audio) files; either is None if not kept."""
    path = media_folder(video)
    found = [sorted(path.glob(f"{kind}.*")) if path.is_dir() else [] for kind in ("video", "audio")]
    return tuple(files[0] if files else None for files in found)


def videos():
    """Every video in the store, by ID."""
    path = root() / "video_data"
    if not path.is_dir():
        return []
    return sorted(entry.name[len(PREFIX):] for entry in path.iterdir()
                  if entry.is_dir() and entry.name.startswith(PREFIX) and ID.fullmatch(entry.name[len(PREFIX):]))


def alive(pid):
    if not isinstance(pid, int) or pid <= 0:  # 0 would mean this process's group
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def running(video):
    """The requests in progress on a video: {answer name: marker}. A marker
    whose process has ended (killed before it could remove it) is left out."""
    path = material_folder(video)
    found = {}
    for marker in sorted(path.glob("*.running")) if path.is_dir() else []:
        try:
            content = read_json(marker, {})
        except ValueError:  # being written this moment
            content = {"pid": -1}
        if isinstance(content, dict) and alive(content.get("pid")):
            found[marker.name[:-len(".running")]] = content
    return found


def megabytes(size):
    return f"{size / 1e6:,.0f} MB"


def when(seconds):
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(seconds)) if seconds else "never"


def describe_media(files):
    if not files:
        return "no media kept"
    return f"{megabytes(sum(files.values()))} (" + ", ".join(
        f"{name.split('.')[0]} {megabytes(size)}" for name, size in sorted(files.items())) + ")"


def length_estimate(seconds, audio_only=False):
    """The size of a download whose size YouTube does not give, in bytes."""
    return seconds / 60 * (AUDIO_MB_PER_MINUTE if audio_only else MB_PER_MINUTE) * 1e6


def check_space(video, size, seconds, estimated=False, allow_over_limit=False, now=time.time):
    """Refuse a download of size bytes that would break a limit, with what the
    user can do; estimated says the size came from the length."""
    limits = settings()
    estimate = size
    others = [other for other in videos() if other != video]
    kept = {other: media_files(other) for other in others}
    total = sum(sum(files.values()) for files in kept.values())
    free = shutil.disk_usage(root()).free
    minutes = f"{seconds / 60:.0f} min"
    amount = f"about {megabytes(estimate)}, estimated from its length" if estimated else megabytes(estimate)
    if free - estimate < limits["min_free_gb"] * 1e9:
        raise StoreError(
            f"Not downloaded: this video ({minutes}, {amount}) would leave "
            f"{megabytes(max(free - estimate, 0))} free on the disk, under the {limits['min_free_gb']} GB minimum "
            f"in {root() / 'settings.json'}. Free disk space, or delete kept media of other videos."
        )
    if allow_over_limit or total + estimate <= limits["max_media_gb"] * 1e9:
        return
    busy = {other for other in others if running(other)}
    offered = sorted((other for other in others if kept[other] and other not in busy),
                     key=lambda other: info(other).get("last_used", 0))
    lines = [
        f"Not downloaded: this video ({minutes}) would add {amount}{',' if estimated else ''} to the "
        f"{megabytes(total)} of kept media, over the {limits['max_media_gb']} GB limit in "
        f"{root() / 'settings.json'}.",
        "Kept videos, least recently used first"
        + (f" (left out: {len(busy)} with a request running)" if busy else "") + ":",
    ]
    for other in offered:
        details = info(other)
        used = details.get("last_used", 0)
        recent = " RECENTLY USED" if used and now() - used < RECENT_SECONDS else ""
        video_only = sum(size for name, size in kept[other].items() if name.startswith("video."))
        lines.append(f"  {other}  {details.get('title', '(no title)')!r}  last used {when(used)}{recent}; "
                     f"{describe_media(kept[other])}; deleting only the video stream frees {megabytes(video_only)}")
    if not offered:
        lines.append("  (none can be offered)")
    lines.append(
        "Ask the user which to delete: a video's media, or only its video stream, which keeps the audio "
        "(enough for transcripts); answers always stay. Or, only if the user agrees, send this request "
        "again allowing it over the limit."
    )
    raise StoreError("\n".join(lines))


def answer_order(name):
    """Sort key for an answer's name, KIND_SPAN_ID: the kind, then the span's
    start and end as numbers; a name of another shape sorts by itself."""
    parts = name.split("_")
    try:
        start, _, end = parts[1].removesuffix("s").partition("-")
        return (parts[0], float(start), float(end or start), name)
    except (IndexError, ValueError):
        return (name, 0.0, 0.0, name)


def answers(video):
    """The video's answers, by kind and then by where they are in the video
    (so 120-240s comes before 1110-1230s): (name, record or None, state), where
    state is "ok", "partial", "failed", "running" or "no record"."""
    path = material_folder(video)
    if not path.is_dir():
        return []
    names = set()
    for entry in path.iterdir():
        name = entry.name
        if name.startswith("."):
            continue
        for suffix in (RECORD, REPLY, *STATES):
            if name.endswith(suffix):
                name = name[:-len(suffix)]
                break
        names.add(name)
    in_progress = running(video)
    found = []
    for name in sorted(names, key=answer_order):
        record = read_json(path / f"{name}{RECORD}")
        if name in in_progress:
            state = "running"
        elif record is None:
            state = "no record"
        elif (path / name).exists():
            state = "ok"
        elif (path / f"{name}.partial").exists():
            state = "partial"
        else:
            state = "failed"
        found.append((name, record, state))
    return found


def outcome_text(record):
    """How a request that reached Gemini ended: its finish reason, its token
    counts (from OpenRouter's usage) and its cost; whatever the record has of
    these, so an imported record with only a cost gives only that."""
    usage = record.get("usage") or {}
    parts = []
    if "finish_reason" in record:
        parts.append(f"finish {record['finish_reason']}")
    if "prompt_tokens" in usage:
        details = usage.get("prompt_tokens_details") or {}
        by_kind = ", ".join(f"{kind} {details[f'{kind}_tokens']}" for kind in ("video", "audio", "image")
                            if details.get(f"{kind}_tokens"))
        thinking = (usage.get("completion_tokens_details") or {}).get("reasoning_tokens") or 0
        parts.append(f"tokens: input {usage['prompt_tokens']}" + (f" ({by_kind})" if by_kind else "")
                     + f", thinking {thinking}, answer {usage.get('completion_tokens', 0) - thinking}"
                     + f", total {usage.get('total_tokens', 0)}")
    if usage.get("cost") is not None:
        parts.append(f"cost ${usage['cost']:.4f}")
    return "; ".join(parts)


def answer_line(name, record, state):
    """One answer, with what a later session needs to judge it."""
    if record is None:
        return f"  {name}  [{state}]"
    if record.get("mode") == "captions":
        track = record.get("track") or {}
        return (f"  {name}  [{state}]  captions {record.get('start')}-{record.get('end')}s; YouTube's "
                f"{track.get('name') or track.get('language') or 'track'} ({track.get('kind', 'kind unknown')}); "
                f"read from YouTube {record.get('fetched') or 'at an unknown time'}; free")
    if record.get("mode") == "stills":
        what = "stills at " + ", ".join(f"{time:g}s" for time in record.get("stills", {}).get("asked", []))
    else:
        what = f"{record.get('mode')} {record.get('start')}-{record.get('end')}s"
    parts = [what, record.get("model") or "model unknown"]
    if record.get("mode") != "speech":  # a speech-to-text model does not think
        parts.append(f"thinking {record.get('thinking_level') or 'unknown'}")
    parts.append(f"made {record['id'][:8]}" if record.get("id") else "date unknown")
    if record.get("seconds") is not None:
        parts.append(f"took {record['seconds']:.1f}s")
    if outcome_text(record):
        parts.append(outcome_text(record))
    if record.get("imported"):
        parts.append(f"imported from {record['imported'].get('from')}: {record['imported'].get('note', '')}")
    if record.get("mode") == "transcript":
        # A Gemini transcript. Only the prompt's version v3 had doubt marked
        # inside the text; earlier ones have an audibility label per segment,
        # which called crosstalk clear (experiments 2026-11-25-transcript-marking).
        parts.append("marks doubt in its text" if record.get("prompt_version") == "v3"
                     else "does not mark doubt reliably")
    if record.get("prompt"):
        prompt = record["prompt"]
        parts.append("prompt: " + (prompt if len(prompt) <= 160 else prompt[:160] + "..."))
    if record.get("note"):
        parts.append(f"note: {record['note']}")
    if state == "failed" and record.get("error"):
        parts.append(f"error: {record['error'][:200]}")
    return f"  {name}  [{state}]  " + "; ".join(parts)


def show(video):
    """One video: its info, its media, and every answer. A video the store has
    nothing for is an answer too, not an error: nothing is saved for it yet."""
    if not folder(video).is_dir():
        return f"{not_stored(video)}: no media or answers are kept for it."
    details = info(video)
    files = media_files(video)
    lines = [
        f"{video}  {details.get('title', '(no title)')!r}  by {details.get('channel', 'unknown')}"
        + (f", {details['duration'] / 60:.0f} min" if details.get("duration") else ""),
        f"https://www.youtube.com/watch?v={video}",
        f"Media: {describe_media(files)}; last used {when(details.get('last_used'))}",
        f"Folder: {folder(video)}",
    ]
    found = answers(video)
    lines.append(f"Answers ({len(found)}):" if found else "No answers yet.")
    lines += [answer_line(name, record, state) for name, record, state in found]
    return "\n".join(lines)


def brief(video):
    """What the store has for video, in one line: each answer's kind and span,
    with its state when it is not ok, and the kept media. It is the first look
    at a video, before any paid request, so it stays short; show gives each
    answer's details."""
    if not folder(video).is_dir():
        return f"Nothing saved: {not_stored(video)}."
    spans = {}
    for name, _, state in answers(video):
        parts = name.split("_")
        kind, span = (parts[0], parts[1]) if len(parts) >= 3 else ("other", name)
        spans.setdefault(kind, []).append(span if state == "ok" else f"{span} ({state})")
    media = f"media {describe_media(media_files(video))}"
    if not spans:
        return f"In the store with no answers; {media}."
    count = sum(len(found) for found in spans.values())
    listed = "; ".join(f"{kind} {', '.join(found)}" for kind, found in spans.items())
    return f"In the store: {count} answer{'' if count == 1 else 's'} ({listed}); {media}."


def list_videos():
    """Every video: title, answers, media and last use, most recently used first."""
    rows = []
    for video in videos():
        details, files = info(video), media_files(video)
        found = answers(video)
        rows.append((details.get("last_used", 0), f"{video}  {details.get('title', '(no title)')!r}; "
                     f"{len(found)} answer{'' if len(found) == 1 else 's'}; media {describe_media(files)}; "
                     f"last used {when(details.get('last_used'))}"))
    total = sum(sum(media_files(video).values()) for video in videos())
    limit = settings()["max_media_gb"]
    lines = [row for _, row in sorted(rows, key=lambda row: -row[0])]
    count = f"{len(rows)} video{'' if len(rows) == 1 else 's'}"
    return "\n".join(lines + [f"{count}; kept media {megabytes(total)} of the {limit} GB limit, in {root()}"])


def not_stored(video):
    """Why the store has nothing for video, naming a stored ID that differs
    only in case, which is a different video but often what was meant."""
    text = f"{video} is not in the store"
    alike = [other for other in videos() if other.lower() == video.lower() and other != video]
    if alike:
        text += (f"; it has {' and '.join(alike)}, which differs only in case "
                 "(YouTube IDs that differ in case are different videos)")
    return text


def stored(video):
    """The video, if the store has anything for it; refused otherwise."""
    if not folder(video).is_dir():
        raise StoreError(not_stored(video))
    return video


def answer_path(video, name):
    """A file of the video's answers, by the name show() gives (or that name
    plus .record.json, .reply.json or .partial); nothing outside its material folder."""
    if not name or "/" in name or name.startswith("."):
        raise StoreError(f"Not an answer name: {name!r}")
    path = material_folder(stored(video)) / name
    if not path.is_file():
        raise StoreError(f"{video} has no answer named {name}; {names_there(video, name)}")
    return path


def names_there(video, asked):
    """For a refused name: the names there are, the closest to it first, since
    one letter off, or a missing ".md", is an easy slip in names this long."""
    for suffix in (RECORD, REPLY):
        asked = asked.removesuffix(suffix)
    found = sorted(answers(video), reverse=True,
                   key=lambda answer: difflib.SequenceMatcher(None, asked, answer[0], autojunk=False).ratio())
    names = [name if state == "ok" else f"{name} [{state}]" for name, _, state in found]
    if not names:
        return "it has no saved answers"
    return (f"it has, closest first: {', '.join(names)}. Give the whole name, ending included; its record or whole reply is that "
            f"name followed by {RECORD} or {REPLY}")


def read(video, name, start=None, end=None):
    """An answer, its record or its reply, whole; or, with start and/or end
    (seconds in the video), only the part of a timed one in that span."""
    text = answer_path(video, name).read_text(encoding="utf-8")
    if start is None and end is None:
        return text
    return read_span(name, text, 0 if start is None else start, end)


# A time as the answers write it: MM:SS, with milliseconds after a point;
# minutes go past 59 in a video over an hour.
STAMP = re.compile(r"(\d+):([0-5]\d)(?:\.(\d{1,3}))?")
LINE_STAMP = re.compile(r"\[(\d+:[0-5]\d(?:\.\d{1,3})?)\]")


def stamp_seconds(stamp):
    match = STAMP.fullmatch(stamp)
    if not match:
        raise StoreError(f"Not a time: {stamp!r}")
    minutes, secs, fraction = match.groups()
    return int(minutes) * 60 + int(secs) + (int(fraction.ljust(3, "0")) / 1000 if fraction else 0)


def overlaps(first, last, start, end):
    """Whether [first, last) meets [start, end); end None runs to the video's end."""
    return (end is None or first < end) and last > start


def read_span(name, text, start, end):
    """The part of a timed answer, or of its reply, that falls in [start, end):
    the lines of a speech-to-text transcript or of kept captions, the segments of
    a Gemini transcript, the words of a speech-to-text reply, the events of a
    captions reply. Anything that meets the span is kept whole, except a reply's
    segments, which keep their times and speaker but not their text (one segment
    can run for an hour; the words in the span carry the text). Answers without
    times (questions, stills) and records are refused."""
    if start < 0 or (end is not None and end <= start):
        raise StoreError("end must be after start, and start 0 or more")
    if name.endswith(RECORD):
        raise StoreError(f"{name} is a record, which has no times to read a span by; read it whole")
    reply = name.endswith(REPLY)
    base = name[:-len(REPLY)] if reply else name
    kind = base.split("_", 1)[0]
    span = {"start": start, "end": end}
    to = "the end" if end is None else f"{end:g} s"
    if reply and kind in ("speech", "captions"):
        data = json.loads(text)
        if kind == "speech":
            words = [word for word in data.get("words", []) if overlaps(word["start"], word["end"], start, end)]
            segments = [{key: segment[key] for key in ("id", "start", "end", "speaker") if key in segment}
                        for segment in data.get("segments", []) if overlaps(segment["start"], segment["end"], start, end)]
            part = {"span": span, "language": data.get("language"), "duration": data.get("duration"),
                    "segments": segments, "words": words}
        else:
            events = [event for event in data.get("events", [])
                      if overlaps(event.get("tStartMs", 0) / 1000,
                                  (event.get("tStartMs", 0) + event.get("dDurationMs", 0)) / 1000, start, end)]
            part = {"span": span, **{key: value for key, value in data.items() if key != "events"}, "events": events}
        return json.dumps(part, ensure_ascii=False)
    if kind in ("speech", "captions") and not reply:
        lines = text.splitlines(keepends=True)
        timed = [index for index, line in enumerate(lines) if LINE_STAMP.match(line)]
        if not timed:
            return text
        # A line runs until the next one; the last until the end of the span
        # the answer covers, which its name gives (speech_START-ENDs_ID.md).
        covered = re.search(r"_\d+-(\d+)s_", base)
        answer_end = int(covered.group(1)) if covered else float("inf")
        header, entries = lines[:timed[0]], []
        for position, index in enumerate(timed):
            following = timed[position + 1] if position + 1 < len(timed) else len(lines)
            first = stamp_seconds(LINE_STAMP.match(lines[index]).group(1))
            last = (stamp_seconds(LINE_STAMP.match(lines[following]).group(1)) if following < len(lines)
                    else max(answer_end, first + 0.001))
            if overlaps(first, last, start, end):
                entries.extend(lines[index:following])
        note = (f"Only the lines from {start:g} s to {to}." if entries
                else f"No lines from {start:g} s to {to}.")
        return "".join(header) + note + "\n\n" + "".join(entries)
    if kind == "transcript" and not reply:
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            raise StoreError(f"{name} is not whole JSON (it was cut off), so it cannot be read by span; read it whole")
        segments = [segment for segment in data.get("segments", [])
                    if overlaps(stamp_seconds(segment["start_timestamp"]), stamp_seconds(segment["end_timestamp"]),
                                start, end)]
        return json.dumps({"span": span, **{key: value for key, value in data.items() if key != "segments"},
                           "segments": segments}, ensure_ascii=False)
    raise StoreError(f"{name} has no times to read a span by; read it whole")


def copy(video, name, destination, overwrite=False):
    """Copy one answer (or its record) to destination: in the store's files/,
    or a file outside the store; the one way to give the user a copy of an
    answer, for Claude Code and the web connector alike. The store keeps its
    own copy."""
    source = answer_path(video, name)
    destination = Path(destination).resolve()
    if (destination.is_relative_to(root().resolve())
            and not destination.is_relative_to(files_folder().resolve() / "")):
        raise StoreError(f"{destination} is inside the store but not in its {FILES}/ folder; copy an answer "
                         f"into {files_folder()} or outside the store")
    if destination.exists() and not overwrite:
        raise StoreError(f"{destination} already exists; give --overwrite to replace it")
    if destination.is_dir():
        raise StoreError(f"{destination} is a folder; give a file name")
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, destination)
    return f"Copied {name} of {video} to {destination}"


def delete_media(video, video_only=False):
    """Delete a video's kept media, or only its video stream; its answers stay.
    Refused while a request on the video is running."""
    stored(video)
    with media_lock():
        if running(video):
            raise StoreError(f"A request on {video} is running; delete its media after it ends")
        files = media_files(video)
        targets = [name for name in files if name.startswith("video.")] if video_only else list(files)
        if not targets:
            raise StoreError(f"No kept {'video stream' if video_only else 'media'} for {video}")
        if video_only:
            for name in targets:
                (media_folder(video) / name).unlink()
        else:
            shutil.rmtree(media_folder(video))
    freed = megabytes(sum(files[name] for name in targets))
    if video_only:
        return f"Deleted the video stream of {video}, {freed}; its audio and answers are kept"
    return f"Deleted the media of {video}, {freed}; its answers are kept"


def delete_answer(video, name):
    """Delete one answer, with its record and any cut-off copy."""
    base = name.removesuffix(RECORD).removesuffix(".partial")
    if base in running(video):
        raise StoreError(f"{base} is still running")
    paths = [material_folder(video) / f"{base}{suffix}" for suffix in ("", RECORD, REPLY, ".partial")]
    if not any(path.is_file() for path in paths):
        answer_path(video, name)  # raises with the reason
    for path in paths:
        path.unlink(missing_ok=True)
    return f"Deleted the answer {base} of {video}"


def main(arguments=None):
    parser = argparse.ArgumentParser(description="The YouTube store: list it, sum up, show, read or copy a "
                                                 "video's material, delete media or an answer.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list")
    for name in ("brief", "show", "read", "copy", "delete", "delete-answer"):
        command = commands.add_parser(name)
        if name == "delete":
            command.add_argument("--video-only", action="store_true",
                                 help="delete only the video stream and keep the audio, which transcripts need")
        command.add_argument("video", help="a YouTube link, or an ID after --")
        if name in ("read", "copy", "delete-answer"):
            command.add_argument("name", help="the answer's name, as show gives it; for read and copy also "
                                              "NAME.record.json or NAME.reply.json")
        if name == "read":
            command.add_argument("--start", type=float, help="only the part from this second of the video (a timed answer or reply)")
            command.add_argument("--end", type=float, help="only the part up to this second of the video")
        if name == "copy":
            command.add_argument("destination", help="the file to copy it to, outside the store")
            command.add_argument("--overwrite", action="store_true", help="replace the file if it exists")
    args = parser.parse_args(arguments)
    try:
        if args.command == "list":
            print(list_videos())
            return
        video = video_id(args.video)
        if video is None:
            raise StoreError(f"Not a YouTube video link or ID: {args.video}")
        if args.command == "brief":
            print(brief(video))
        elif args.command == "show":
            print(show(video))
        elif args.command == "read":
            print(read(video, args.name, args.start, args.end), end="")
        elif args.command == "copy":
            print(copy(video, args.name, args.destination, args.overwrite))
        elif args.command == "delete":
            print(delete_media(video, args.video_only))
        else:
            print(delete_answer(video, args.name))
    except StoreError as error:
        sys.exit(str(error))


if __name__ == "__main__":
    main()
