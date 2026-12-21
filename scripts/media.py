"""A YouTube video's media, downloaded once and kept, and the pieces cut from it.

Each video is downloaded whole, once: its video stream at 720p (or the best
below, if it has no 720p) with no sound, and its audio track. Both are kept in
the store (store.py), in video_data/yt-VIDEO_ID/media/, until they are deleted
on purpose; nothing here deletes them on its own. Every clip and still is cut
from these files with ffmpeg.

A download is two yt-dlp runs on one reading of YouTube's page: the first
reads the video's details (title, channel, length, and the chosen streams with
their sizes) without downloading; the second downloads from those details
(--load-info-json), without reading the page again. In between, the size is
checked against the store's disk limits, so a video that would break one is
never downloaded. The sizes YouTube gave matched the downloaded files to the
byte on 2026-11-30; for a stream it gives no size for, the size is estimated
from the length (store.length_estimate).

Why whole files and not sections of the video: a section downloaded from
YouTube starts at the keyframe before its time, so its first frame is the wrong
picture, and getting the right one took ffmpeg-specific handling; a second
download path would need the same testing and upkeep as the first
(experiments 2026-11-21-stills-fetch). What a request needs is downloaded
once and kept, so later requests on the video ask YouTube for nothing.

A download has no time limit while it is working: yt-dlp prints its progress
(watch()), and it is stopped only when its count of downloaded bytes has not
changed for STALL_SECONDS, or when one of its ffmpeg fix-ups, which download
nothing, runs past FIXUP_SECONDS. A fixed limit cannot tell a slow download
from a stuck one: 600 s stopped a healthy download of a 2 h 21 min livestream
recording; the folder's
size was not used as the signal because it stands still during a fix-up
(experiments 2026-12-05-download-progress).

Only one yt-dlp runs at a time, across every process that uses the store: a
lock file in the store is held for the whole download. A request for a video
that is being downloaded waits for that download and then uses its files.
Running yt-dlp in parallel risks YouTube's bot checks, which would stop
everything. Listing and deleting kept media is store.py's.
"""

import json
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path

import store

# The limit on every program run here except the download itself: yt-dlp
# reading a video's details, uv, ffprobe and ffmpeg cutting clips and stills.
TIMEOUT_SECONDS = 600
# A download is stopped when yt-dlp's count of downloaded bytes has not changed
# for this long. yt-dlp itself gives up on a connection that sends nothing for
# 20 s and tries again, continuing where it stopped (experiments
# 2026-12-05-download-progress), so a download that recovers changes its count
# well within this.
STALL_SECONDS = 120
# yt-dlp sometimes repackages a downloaded file with ffmpeg ("fix-up": m4a_dash
# audio, HLS pieces, segmented live recordings), copying the streams unchanged
# into a new file on this disk; nothing downloads meanwhile, so the byte count
# stands still. 1 GB took 5 s on this machine; a fix-up past this has hung.
FIXUP_SECONDS = 600
# yt-dlp's progress, one line each, at most every 5 s while bytes arrive:
# download lines on stdout, postprocess "started"/"finished" lines on stderr.
PROGRESS = [
    "--progress", "--newline", "--progress-delta", "5",
    "--progress-template", "download:PROGRESS %(progress.{status,downloaded_bytes})j",
    "--progress-template", "postprocess:POSTPROCESS %(progress.{status,postprocessor})j",
]
# Mono MP3 at 32 kbps: what the transcription tests sent, and small enough for
# a whole video in one request (a 45-minute debate made a 14.6 MB body).
AUDIO_BITRATE = "32k"
# The best video stream at 720p or below, without sound, and the best audio
# track, as two files from one run. %(vcodec)s is "none" for the audio track.
FORMATS = "bv[height<=720],ba"
# A transcript needs only the sound: the audio track alone is about a tenth of
# the bytes (4-7 MB against 27-60 MB of video for 5-8 minute talk shows).
AUDIO_FORMATS = "ba"
NAME_TEMPLATE = "%(vcodec)s=%(format_id)s.%(ext)s"
INSTALL = {
    "yt-dlp": "uv tool install 'yt-dlp[default]'",
    "ffmpeg": "sudo apt install ffmpeg",
    "ffprobe": "sudo apt install ffmpeg",
}
# Video clips for Gemini: scaled to 360p, which it reads like 720p since it
# reads frames at a fixed size, small enough to send inline (about 0.7 MB a
# minute; experiments 2026-11-20-video-clips, 2026-11-21-video-openrouter).
CLIP_HEIGHT = 360
CLIP_VIDEO = ["-c:v", "libx264", "-crf", "30", "-preset", "medium"]
CLIP_AUDIO = ["-c:a", "aac", "-ac", "1", "-b:a", AUDIO_BITRATE]
# Stills at the kept resolution: PNG for up to this many in a request,
# high-quality JPEG beyond. Both cost the same tokens; PNG is lossless but about
# three times larger (experiments 2026-11-21-png-vs-jpeg).
PNG_STILLS = 10


class MediaError(store.StoreError):
    """Media that could not be downloaded or cut; the message says why."""


def watch_url(video):
    return f"https://www.youtube.com/watch?v={video}"


def run(command):
    try:
        return subprocess.run(command, capture_output=True, timeout=TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        raise MediaError(f"{Path(command[0]).name} took longer than {TIMEOUT_SECONDS} seconds") from None


def watch(command, stall_seconds=STALL_SECONDS, fixup_seconds=FIXUP_SECONDS):
    """Run a yt-dlp download (COMMAND, without the progress options) until it
    ends or stops making progress. Its clock starts at launch and restarts
    whenever the byte count in a progress line changes, up or down (a second
    file starts again from zero); it is set aside from a fix-up's "started"
    line to its "finished" line, which has a limit of its own. A stopped
    download returns like a failed one, its last stderr line saying why."""
    process = subprocess.Popen([command[0], *PROGRESS, *command[1:]], stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE)
    lock = threading.Lock()
    state = {"count": None, "changed": time.monotonic(), "fixups": {}}
    errors = []

    def fields(line, marker):
        try:
            return json.loads(line[len(marker):])
        except ValueError:
            return {}

    def read_progress():
        for raw in process.stdout:
            line = raw.decode("utf-8", "replace").strip()
            if line.startswith("PROGRESS "):
                count = fields(line, "PROGRESS ").get("downloaded_bytes")
                with lock:
                    if count is not None and count != state["count"]:
                        state["count"], state["changed"] = count, time.monotonic()

    def read_errors():
        for raw in process.stderr:
            line = raw.decode("utf-8", "replace").rstrip("\n")
            if not line.startswith("POSTPROCESS "):
                errors.append(line)
                continue
            step = fields(line, "POSTPROCESS ")
            with lock:
                if step.get("status") == "started":
                    state["fixups"][step.get("postprocessor")] = time.monotonic()
                elif step.get("status") == "finished":
                    state["fixups"].pop(step.get("postprocessor"), None)
                    state["changed"] = time.monotonic()

    readers = [threading.Thread(target=read_progress, daemon=True), threading.Thread(target=read_errors, daemon=True)]
    for reader in readers:
        reader.start()
    stopped = None
    while process.poll() is None and stopped is None:
        time.sleep(min(1, stall_seconds / 4))
        with lock:
            now = time.monotonic()
            if state["fixups"]:
                name, began = min(state["fixups"].items(), key=lambda item: item[1])
                if now - began > fixup_seconds:
                    stopped = (f"ERROR: yt-dlp's {name} step (ffmpeg repackaging the downloaded file) ran "
                               f"longer than {fixup_seconds} seconds, so it was stopped")
            elif now - state["changed"] > stall_seconds:
                stopped = (f"ERROR: yt-dlp downloaded nothing for {stall_seconds} seconds"
                           + ("" if state["count"] is not None else " (it reported no byte count at all)")
                           + ", so it was stopped")
    if stopped:
        process.kill()
    process.wait()
    for reader in readers:
        reader.join()
    process.stdout.close()
    process.stderr.close()
    if stopped:
        errors.append(stopped)
    stderr = "".join(line + "\n" for line in errors).encode()
    return subprocess.CompletedProcess(command, -9 if stopped else process.returncode, b"", stderr)


def program(name):
    path = shutil.which(name)
    if path is None:
        raise MediaError(f"{name} is not installed; install it with: {INSTALL[name]}")
    return path


def last_line(process):
    lines = process.stderr.decode("utf-8", "replace").strip().splitlines()
    return lines[-1] if lines else f"exit status {process.returncode}"


def fetch(video, media, need_video=True, allow_over_limit=False, run=run, log=lambda line: None, watch=watch):
    """Return the video's kept (video, audio) files, downloading first what
    the request needs and is not kept: for a transcript (need_video False) the
    audio track alone, never the video stream; otherwise both (a video whose
    stream was deleted to save space keeps its audio). The video file is None
    when only the audio is kept and needed.
    Fills in media: whether it downloaded, and the yt-dlp version and any
    upgrade if it did. A failed download is tried once more after upgrading
    yt-dlp, since YouTube's changes break older versions. Raises
    store.StoreError, before downloading, when the video would break a disk
    limit; allow_over_limit passes the kept-media limit, never the free-space one."""
    with store.media_lock(log):
        # Checked only under the lock, so a download that finished while this
        # request waited is used, not repeated.
        picture, audio = store.kept_media(video)
        media["downloaded"] = audio is None or (need_video and picture is None)
        if media["downloaded"]:
            picture, audio = download(video, media, allow_over_limit, run, need_video, watch)
        store.mark_used(video)
    media["files"] = {"video": str(picture) if picture else None, "audio": str(audio)}
    return picture, audio


def download(video, media, allow_over_limit, run, need_video=True, watch=watch):
    """Download both streams, or with need_video False the audio track alone,
    which replaces any kept audio and leaves a kept video stream in place.
    RUN runs the short commands; WATCH runs the download itself."""
    formats = FORMATS if need_video else AUDIO_FORMATS
    media["formats"] = formats
    yt_dlp = program("yt-dlp")
    version = lambda: run([yt_dlp, "--version"]).stdout.decode().strip()
    media["yt_dlp"] = version()
    common = ["--quiet", "--no-warnings", "--no-playlist", "--js-runtimes", "node"]
    store.root().mkdir(parents=True, exist_ok=True)
    for upgraded in (False, True):
        # Into a folder of its own, renamed into place whole once both files
        # are there, so a download that stops halfway never looks like a kept one.
        work = Path(tempfile.mkdtemp(dir=store.root(), prefix=".download-"))
        try:
            process = run([yt_dlp, *common, "-f", formats, "--dump-single-json", watch_url(video)])
            details = None
            if process.returncode == 0:
                try:
                    details = json.loads(process.stdout)
                except ValueError:
                    pass
            if details is None:
                error = last_line(process) if process.returncode else "yt-dlp gave no details of the video"
            else:
                seconds = float(details.get("duration") or 0)
                size, estimated = download_size(details, seconds, 2 if need_video else 1)
                media["size"] = {"bytes": int(size), "estimated": estimated}
                store.check_space(video, size, seconds, estimated, allow_over_limit)
                (work / "details.json").write_bytes(process.stdout)
                files = work / "media"
                files.mkdir()
                process = watch([yt_dlp, *common, "--load-info-json", str(work / "details.json"),
                                 "-f", formats, "-o", f"{files}/{NAME_TEMPLATE}"])
                audio = [path for path in files.iterdir() if path.name.startswith("none=")]
                picture = [path for path in files.iterdir() if not path.name.startswith(("none=", "."))]
                if process.returncode == 0 and not need_video and len(audio) == 1 and not picture:
                    # The audio file alone moves into place, whole; a kept
                    # video stream stays.
                    kept = store.media_folder(video)
                    kept.mkdir(parents=True, exist_ok=True)
                    for old in kept.glob("audio.*"):
                        old.unlink()
                    audio[0].rename(kept / f"audio{audio[0].suffix}")
                    store.update_info(video, id=video, title=details.get("title"),
                                      channel=details.get("channel") or details.get("uploader"),
                                      duration=details.get("duration"))
                    return store.kept_media(video)
                if process.returncode == 0 and need_video and len(audio) == len(picture) == 1:
                    audio[0].rename(files / f"audio{audio[0].suffix}")
                    picture[0].rename(files / f"video{picture[0].suffix}")
                    # Media left from before (an audio track whose video stream
                    # was deleted) are replaced; the lock is held, so nothing reads them.
                    store.folder(video).mkdir(parents=True, exist_ok=True)
                    shutil.rmtree(store.media_folder(video), ignore_errors=True)
                    files.rename(store.media_folder(video))
                    store.update_info(video, id=video, title=details.get("title"),
                                      channel=details.get("channel") or details.get("uploader"),
                                      duration=details.get("duration"))
                    return store.kept_media(video)
                expected = "one video and one audio file" if need_video else "one audio file"
                error = last_line(process) if process.returncode else (
                    f"expected {expected}, got {sorted(path.name for path in files.iterdir())}")
        finally:
            shutil.rmtree(work, ignore_errors=True)
        uv = shutil.which("uv")
        if upgraded or uv is None:
            break
        run([uv, "tool", "upgrade", "yt-dlp"])
        new_version = version()
        if new_version == media["yt_dlp"]:
            break
        media["upgraded"] = {"from": media["yt_dlp"], "to": new_version}
        media["yt_dlp"] = new_version
    raise MediaError(f"yt-dlp {media['yt_dlp']} could not download the video: {error}")


def download_size(details, seconds, streams=2):
    """The bytes the chosen streams will take, as YouTube gives them, and
    whether that is instead an estimate from the length (when it gives none)."""
    chosen = details.get("requested_downloads") or []
    sizes = [stream.get("filesize") or stream.get("filesize_approx") for stream in chosen]
    if len(sizes) == streams and all(sizes):
        return sum(sizes), False
    return store.length_estimate(seconds, audio_only=streams == 1), True


def duration(path, run=run):
    """The length of a media file in seconds."""
    process = run([program("ffprobe"), "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)])
    try:
        return float(process.stdout.decode().strip())
    except ValueError:
        raise MediaError(f"ffprobe could not read the length of {path}: {last_line(process)}") from None


def cut_video(video, audio, start, end, run=run):
    """The clip from start to end, at 360p with the kept audio as its sound,
    as MP4 bytes. A clip that starts past the end of the video is refused,
    since ffmpeg would write an empty one without an error."""
    length = duration(video, run)
    if start >= length:
        raise MediaError(f"The clip from {start}s is past the end of the video ({length:.0f}s)")
    with tempfile.TemporaryDirectory() as folder:
        output = Path(folder) / "clip.mp4"
        span = ["-ss", str(start), "-t", str(end - start)]
        process = run([program("ffmpeg"), "-v", "error", *span, "-i", str(video), *span, "-i", str(audio),
                       "-map", "0:v:0", "-map", "1:a:0", "-vf", f"scale=-2:{CLIP_HEIGHT}", *CLIP_VIDEO, *CLIP_AUDIO,
                       "-movflags", "+faststart", str(output)])
        if process.returncode != 0 or not output.exists():
            raise MediaError(f"ffmpeg could not cut the clip: {last_line(process)}")
        return output.read_bytes()


def cut_stills(video, times, run=run):
    """The frames at the given times (seconds), in time order with duplicates
    merged, as (MIME type, [(time, image bytes)]). Times at or past the end
    of the video are refused before anything is cut, since ffmpeg would write
    nothing without an error (experiments 2026-11-21-stills-fetch)."""
    length = duration(video, run)
    late = [time for time in times if time >= length]
    if late:
        raise MediaError(f"Stills at {', '.join(f'{time:g}s' for time in late)} are past the end of the video "
                         f"({length:.0f}s)")
    times = sorted(set(times))
    suffix, mime, quality = ("png", "image/png", []) if len(times) <= PNG_STILLS else ("jpg", "image/jpeg", ["-q:v", "2"])
    stills = []
    with tempfile.TemporaryDirectory() as folder:
        for number, time in enumerate(times):
            output = Path(folder) / f"{number}.{suffix}"
            # One decoder thread: with more, ffmpeg 6.1.1 aborts on about 1 in
            # 11 single frames of an AV1 video, a race as it stops after one
            # frame (experiments 2026-12-22-claude-reads-frames).
            process = run([program("ffmpeg"), "-v", "error", "-threads", "1", "-ss", f"{time:g}", "-i", str(video),
                           "-frames:v", "1", *quality, str(output)])
            if process.returncode != 0 or not output.exists() or output.stat().st_size == 0:
                raise MediaError(f"ffmpeg could not cut the still at {time:g}s: {last_line(process)}")
            stills.append((time, output.read_bytes()))
    return mime, stills


def cut_audio(source, start, end, run=run):
    """The clip from start to end of the audio file, as mono MP3 bytes."""
    process = run([program("ffmpeg"), "-v", "error", "-ss", str(start), "-t", str(end - start), "-i", str(source),
                   "-vn", "-ac", "1", "-b:a", AUDIO_BITRATE, "-f", "mp3", "pipe:1"])
    if process.returncode != 0:
        raise MediaError(f"ffmpeg could not cut the clip: {last_line(process)}")
    if not process.stdout:
        raise MediaError(f"The clip from {start}s is past the end of the video")
    return process.stdout
