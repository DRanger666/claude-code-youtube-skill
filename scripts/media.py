"""A YouTube video's media, downloaded once and kept, and the pieces cut from it.

Each video is downloaded whole, once, by one yt-dlp run: its video stream at
720p (or the best below, if it has no 720p) with no sound, and its audio track.
Both are kept in ~/.cache/work-with-youtube/videos/VIDEO_ID/ (or under
$XDG_CACHE_HOME) until they are deleted on purpose; nothing here deletes them
on its own. Every clip and still is cut from these files with ffmpeg.

Why whole files and not sections of the video: a section downloaded from
YouTube starts at the keyframe before its time, so its first frame is the wrong
picture, and getting the right one took ffmpeg-specific handling; a second
download path would need the same testing and upkeep as the first
(experiments 2026-11-21-stills-fetch). One download per video also means one
YouTube session per video, however many requests follow.

Only one yt-dlp runs at a time, across every process that uses this store: a
lock file in the store is held for the whole download. A request for a video
that is being downloaded waits for that download and then uses its files.
Running yt-dlp in parallel risks YouTube's bot checks, which would stop
everything.

As a command, it lists the kept videos with their sizes, or deletes one:

    python3 media.py list
    python3 media.py delete VIDEO_ID
"""

import argparse
import contextlib
import fcntl
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

TIMEOUT_SECONDS = 600
# Mono MP3 at 32 kbps transcribed as well as the full video in a test on
# 2026-11-20; audio costs the same 30 tokens a second at any bitrate.
AUDIO_BITRATE = "32k"
# The best video stream at 720p or below, without sound, and the best audio
# track, as two files from one run. %(vcodec)s is "none" for the audio track.
FORMATS = "bv[height<=720],ba"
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


class MediaError(Exception):
    """Media that could not be downloaded or cut; the message says why."""


def store_dir():
    return Path(os.environ.get("XDG_CACHE_HOME") or "~/.cache").expanduser() / "work-with-youtube/videos"


def watch_url(video):
    return f"https://www.youtube.com/watch?v={video}"


def run(command):
    try:
        return subprocess.run(command, capture_output=True, timeout=TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        raise MediaError(f"{Path(command[0]).name} took longer than {TIMEOUT_SECONDS} seconds") from None


def program(name):
    path = shutil.which(name)
    if path is None:
        raise MediaError(f"{name} is not installed; install it with: {INSTALL[name]}")
    return path


def last_line(process):
    lines = process.stderr.decode("utf-8", "replace").strip().splitlines()
    return lines[-1] if lines else f"exit status {process.returncode}"


def kept_files(video):
    """The kept (video, audio) files of a video, or None if it has none."""
    folder = store_dir() / video
    found = [sorted(folder.glob(f"{kind}.*")) for kind in ("video", "audio")]
    return (found[0][0], found[1][0]) if all(found) else None


@contextlib.contextmanager
def store_lock(log=lambda line: None):
    """Held while the store changes: a download, or a deletion."""
    store_dir().mkdir(parents=True, exist_ok=True)
    with open(store_dir() / ".download.lock", "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            log("waiting for another download to finish")
            fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def fetch(video, media, run=run, log=lambda line: None):
    """Return the video's kept (video, audio) files, downloading them first if
    they are not kept yet. Fills in media: whether it downloaded, and the
    yt-dlp version and any upgrade if it did. A failed download is tried once
    more after upgrading yt-dlp, since YouTube's changes break older versions."""
    with store_lock(log):
        # Checked only under the lock, so a download that finished while this
        # request waited is used, not repeated.
        files = kept_files(video)
        media["downloaded"] = files is None
        if files is None:
            files = download(video, media, run)
    media["files"] = {"video": str(files[0]), "audio": str(files[1])}
    return files


def download(video, media, run):
    yt_dlp = program("yt-dlp")
    version = lambda: run([yt_dlp, "--version"]).stdout.decode().strip()
    media["yt_dlp"] = version()
    for upgraded in (False, True):
        # Into a folder of its own, renamed into place whole once both files
        # are there, so a download that stops halfway never looks like a kept one.
        folder = Path(tempfile.mkdtemp(dir=store_dir(), prefix=".download-"))
        try:
            process = run([yt_dlp, "--quiet", "--no-warnings", "--no-playlist", "--js-runtimes", "node",
                           "-f", FORMATS, "-o", f"{folder}/{NAME_TEMPLATE}", watch_url(video)])
            audio = [path for path in folder.iterdir() if path.name.startswith("none=")]
            picture = [path for path in folder.iterdir() if not path.name.startswith(("none=", "."))]
            if process.returncode == 0 and len(audio) == len(picture) == 1:
                audio[0].rename(folder / f"audio{audio[0].suffix}")
                picture[0].rename(folder / f"video{picture[0].suffix}")
                # A folder left with only one of the two files (none is kept
                # otherwise) is replaced; the lock is held, so nothing reads it.
                shutil.rmtree(store_dir() / video, ignore_errors=True)
                folder.rename(store_dir() / video)
                return kept_files(video)
            error = last_line(process) if process.returncode else (
                f"expected one video and one audio file, got {sorted(path.name for path in folder.iterdir())}")
        finally:
            shutil.rmtree(folder, ignore_errors=True)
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
            process = run([program("ffmpeg"), "-v", "error", "-ss", f"{time:g}", "-i", str(video),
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


def megabytes(size):
    return f"{size / 1e6:.0f} MB"


def list_kept():
    """One line per kept video, largest first, then the total."""
    folders = [path for path in store_dir().glob("*") if path.is_dir() and not path.name.startswith(".")]
    sizes = {folder: {path.name: path.stat().st_size for path in folder.iterdir()} for folder in folders}
    total = sum(sum(files.values()) for files in sizes.values())
    lines = [f"{folder.name}  {megabytes(sum(files.values()))}  ("
             + ", ".join(f"{name} {megabytes(size)}" for name, size in sorted(files.items())) + ")"
             for folder, files in sorted(sizes.items(), key=lambda item: -sum(item[1].values()))]
    count = f"{len(folders)} video{'' if len(folders) == 1 else 's'}"
    return "\n".join(lines + [f"{count} kept, {megabytes(total)} in {store_dir()}"])


def delete_kept(video):
    """Delete a kept video's files; waits for a download in progress."""
    if not re.fullmatch(r"[A-Za-z0-9_-]{11}", video):
        raise MediaError(f"Not a YouTube video ID: {video}")
    with store_lock():
        folder = store_dir() / video
        if not folder.is_dir():
            raise MediaError(f"No kept files for {video}")
        size = sum(path.stat().st_size for path in folder.iterdir())
        shutil.rmtree(folder)
    return f"Deleted the kept files of {video}, {megabytes(size)}"


def main():
    parser = argparse.ArgumentParser(description="List the kept videos, or delete one's files.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list")
    commands.add_parser("delete").add_argument("video", help="11-character YouTube video ID")
    args = parser.parse_args()
    try:
        print(list_kept() if args.command == "list" else delete_kept(args.video))
    except MediaError as error:
        sys.exit(str(error))


if __name__ == "__main__":
    main()
