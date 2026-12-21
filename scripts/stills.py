#!/usr/bin/env python3
"""Cut still frames from a YouTube video into picture files, for Claude to look
at itself.

The frames are JPEG files cut from the video's kept file (media.py downloads
each video once), at the kept resolution, 720p for most videos. Each picture's
time in the video and its path go to stdout, one a line, in time order:

    [42:11] /tmp/youtube-stills-DStYkSO4Cc0-x1y2/still_2531s.jpg

No model is asked and nothing is paid, so nothing is recorded or kept in the
store: the same frames can be cut again in a second. The pictures go into a new
folder in the system's temporary folder, which the system clears, or into
--folder.
"""

import argparse
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # python3 -I leaves it off
import media  # noqa: E402
import store  # noqa: E402


def clock(seconds):
    """A time in the video as MM:SS, with milliseconds only if it has them."""
    milliseconds = round(seconds * 1000)
    minutes, rest = divmod(milliseconds, 60000)
    text = f"{minutes:02d}:{rest // 1000:02d}"
    return text + (f".{rest % 1000:03d}".rstrip("0") if rest % 1000 else "")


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
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--video-url", required=True)
    parser.add_argument("--times", type=still_times, required=True,
                        help="when to take each still: comma-separated seconds from the start of the video")
    parser.add_argument("--folder", type=Path, help="put the pictures in this folder (made if missing)")
    parser.add_argument("--allow-over-media-limit", action="store_true",
                        help="download this video even past the store's kept-media limit; only when the user agrees")
    args = parser.parse_args()
    args.video = store.video_id(args.video_url)
    if args.video is None:
        parser.error(f"Not a YouTube video link or ID: {args.video_url}")
    return args


def log(line):
    print(line, file=sys.stderr, flush=True)


def main():
    args = parse_arguments()
    try:
        fetched = {}
        video, _ = media.fetch(args.video, fetched, allow_over_limit=args.allow_over_media_limit, log=log)
        if fetched["downloaded"]:
            log(f"downloaded the video with yt-dlp {fetched['yt_dlp']}")
        stills = media.cut_stills(video, args.times)
    except store.StoreError as error:
        sys.exit(str(error))
    folder = args.folder or Path(tempfile.mkdtemp(prefix=f"youtube-stills-{args.video}-"))
    folder.mkdir(parents=True, exist_ok=True)
    for time, image in stills:
        path = folder / f"still_{time:g}s.jpg"
        path.write_bytes(image)
        print(f"[{clock(time)}] {path}")


if __name__ == "__main__":
    main()
