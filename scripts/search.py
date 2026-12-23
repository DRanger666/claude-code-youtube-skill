#!/usr/bin/env python3
"""Search YouTube: videos, channels or playlists by words, across YouTube or
inside one channel; list a channel's newest videos or a playlist's; and look up
videos already in hand, for their views and likes now.

    search.py "spaced repetition" --length long --after 2026-01-01
    search.py "memory" --channel @osmosis
    search.py --channel @osmosis                 its newest videos
    search.py --channel @osmosis --most-viewed   its most watched
    search.py --playlist PLAYLIST_ID             its videos, in its order
    search.py --videos LINK LINK                 these videos, as they stand now

It asks YouTube's official Data API with one key, YOUTUBE_API_KEY. A search
takes one of the 100 a day Google gives the key's project, however many results
it asks for (up to 50); an extra page is another search. Everything else here
takes one unit each of a separate 10,000 a day: a channel's newest videos, a
playlist's, and up to 50 videos looked up at once. A second request fills in what a search leaves out:
length, views, likes, comments.

The results go to stdout and nowhere else, because they go out of date and the
store holds videos, not topics. Only the day's number of searches is kept, in
youtube-searches.json at the top of the store, since Google does not report it:
a search's or a listing's last line says how many are left, so that a day's work does not end without
warning. It counts this script's searches; Google counts every program's that
uses the key.

Captions and the spoken language are left to youtube_video.mjs, which reads the
video's own tracks: this API calls a video with automatic captions captionless,
and gave English for a Hindi video (experiments 2026-12-24-youtube-search).
"""

import argparse
import datetime
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
import zoneinfo
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # python3 -I leaves it off

import store

API = "https://www.googleapis.com/youtube/v3/"
KEY_NAME = "YOUTUBE_API_KEY"
TIMEOUT_SECONDS = 30
MAX_RESULTS = 50
DEFAULT_RESULTS = 10
DESCRIPTION_CHARACTERS = 200
# Google gives a project this many searches a day, by default, and counts its
# days in Pacific time.
DAILY_SEARCHES = 100
LOW_SEARCHES = 20
QUOTA_ZONE = "America/Los_Angeles"
CHANNEL_ID = re.compile(r"UC[\w-]{22}")
PLAYLIST_ID = re.compile(r"[\w-]{12,}")
LIVE = {"now": "live", "upcoming": "upcoming", "finished": "completed"}
# Options that only a search for videos understands.
VIDEO_ONLY = ("length", "hd", "live", "most_viewed")
# Options that only a search understands.
SEARCH_ONLY = ("after", "before", "country", "language") + VIDEO_ONLY
TAKES_NO_SEARCH = "a channel's newest videos (a channel and nothing else), a playlist's, and looking up videos by their links"


class SearchError(Exception):
    """A search that ended without results; the message says why."""


class Unreachable(SearchError):
    """No answer from Google, so the request did not count."""


class UsedUp(SearchError):
    """Google says the day's allowance is spent."""


def key_file():
    return Path(os.environ.get("CLAUDE_CONFIG_DIR", "~/.claude")).expanduser() / "secrets/youtube.env"


def load_key():
    """The YouTube Data API key, from the environment or its secrets file."""
    if os.environ.get(KEY_NAME):
        return os.environ[KEY_NAME]
    path = key_file()
    if not path.exists():
        raise SearchError(f"Missing YouTube key file: {path}")
    for line in path.read_text(encoding="utf-8").splitlines():
        name, _, value = line.partition("=")
        if name.strip() == KEY_NAME and value.strip():
            return value.strip()
    raise SearchError(f"Missing {KEY_NAME} in {path}")


def now():
    return datetime.datetime.now(datetime.timezone.utc)


def google_day(moment):
    """The date Google counts a search under."""
    return f"{moment.astimezone(zoneinfo.ZoneInfo(QUOTA_ZONE)):%Y-%m-%d}"


def next_reset(moment):
    """When the day's searches come back, in this computer's time."""
    zone = zoneinfo.ZoneInfo(QUOTA_ZONE)
    midnight = datetime.datetime.combine(moment.astimezone(zone).date() + datetime.timedelta(days=1), datetime.time(), zone)
    return midnight.astimezone()


def searches_file():
    return store.root() / "youtube-searches.json"


def day_count(day):
    """That day's searches: how many were sent, and whether Google refused the
    last one for the day's limit. The file holds one day, so another day's
    number is never carried over; nothing has to run at midnight."""
    kept = store.read_json(searches_file(), {})
    return kept if kept.get("pacific_day") == day else {"pacific_day": day, "sent": 0, "refused": False}


def count_search(day, sent=0, refused=False):
    """Change the count of a search's own day. A search can end after midnight:
    what it says of the day before must not touch the new one."""
    with store.held(".searches.lock"):
        if store.read_json(searches_file(), {}).get("pacific_day", "") > day:
            return
        count = day_count(day)
        store.write_json(searches_file(), {**count, "sent": max(0, count["sent"] + sent), "refused": refused})


def searches_left():
    moment = now()
    count = day_count(google_day(moment))
    left = 0 if count["refused"] else max(0, DAILY_SEARCHES - count["sent"])
    back = f"all {DAILY_SEARCHES} come back at {next_reset(moment):%H:%M on %Y-%m-%d}, this computer's time"
    if left > LOW_SEARCHES:
        return f"Searches left today: {left} of {DAILY_SEARCHES}; {back}"
    return (f"Searches are running low, tell the user: {left} of {DAILY_SEARCHES} left today; {back}. "
            f"What takes none: {TAKES_NO_SEARCH}")


def refusal(method, status, reply):
    """The error for a refused request: why, and what can be done about it."""
    error = reply.get("error") if isinstance(reply.get("error"), dict) else {}
    message = re.sub(r"<[^>]+>", "", str(error.get("message", "no reason given")))
    reasons = {str(item.get("reason")) for item in error.get("errors", []) if isinstance(item, dict)}
    if reasons & {"quotaExceeded", "dailyLimitExceeded"}:
        back = f"{next_reset(now()):%H:%M on %Y-%m-%d}"
        if method == "search":
            return UsedUp(f"Today's YouTube searches are used up (Google gives the key's project {DAILY_SEARCHES} a day); they come back at "
                          f"{back}, this computer's time. Until then these still work here: {TAKES_NO_SEARCH}. With a browser tool "
                          "so does the search page of youtube.com")
        return UsedUp(f"The YouTube key's daily allowance is used up; it comes back at {back}, this computer's time")
    if "playlistNotFound" in reasons:
        return SearchError("YouTube has no such playlist, or it is private")
    if status >= 500 or reasons & {"rateLimitExceeded", "userRateLimitExceeded"}:
        return SearchError(f"YouTube could not answer just now ({status}): {message}; try again in a minute")
    if "API key" in message:
        return SearchError(f"Google rejected the YouTube key ({status}): {message}; check {KEY_NAME} in {key_file()}")
    return SearchError(f"YouTube refused the request ({status}): {message}")


def get(key, method, **parameters):
    """One request to the API. The key goes in a header, so that no address
    holds it."""
    given = {name: value for name, value in parameters.items() if value is not None}
    request = urllib.request.Request(f"{API}{method}?{urllib.parse.urlencode(given)}", headers={"X-Goog-Api-Key": key})
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        try:
            reply = json.loads(error.read().decode("utf-8", errors="replace"))
        except json.JSONDecodeError:
            reply = {}
        raise refusal(method, error.code, reply if isinstance(reply, dict) else {}) from None
    except (urllib.error.URLError, TimeoutError) as error:
        raise Unreachable(f"YouTube could not be reached: {getattr(error, 'reason', None) or error}; try again in a minute") from None


def channel_reference(text):
    """A channel's ID or @name, from either or from a link to the channel."""
    text = text.strip()
    if "/" in text:
        path = urllib.parse.urlparse(text if "://" in text else f"https://{text}").path
        parts = [urllib.parse.unquote(part) for part in path.split("/") if part]
        text = parts[1] if parts[:1] == ["channel"] and len(parts) > 1 else next((part for part in parts if part.startswith("@")), "")
    if CHANNEL_ID.fullmatch(text):
        return text
    if text and not re.search(r"\s", text):
        return text if text.startswith("@") else f"@{text}"
    raise argparse.ArgumentTypeError("give a channel's @name, its ID (UC...) or a link to it; to find a channel by its title, "
                                     "search with type channel")


def playlist_reference(text):
    """A playlist's ID, from the ID or from a link with one."""
    text = text.strip()
    if "/" in text:
        text = urllib.parse.parse_qs(urllib.parse.urlparse(text).query).get("list", [""])[0]
    if PLAYLIST_ID.fullmatch(text):
        return text
    raise argparse.ArgumentTypeError("give a playlist's ID or a link to it")


def video_reference(text):
    """A video's ID, from the ID or from a link to the video."""
    found = store.video_id(text)
    if found:
        return found
    raise argparse.ArgumentTypeError(f"not a video's link or 11-character ID: {text}")


def day(text):
    try:
        return datetime.date.fromisoformat(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a date written YYYY-MM-DD: {text}") from None


def find_channel(key, reference):
    by = {"id": reference} if CHANNEL_ID.fullmatch(reference) else {"forHandle": reference}
    found = get(key, "channels", part="snippet,contentDetails", **by).get("items")
    if not found:
        raise SearchError(f"YouTube has no channel {reference}; to find a channel by its title, search with type channel")
    return found[0]


def day_of(time):
    """The day of a time such as 2026-12-22T08:00:13Z."""
    return time[:10] if time else None


def span(iso):
    """A length such as PT5H12M24S as "5 h 12 min 24 s". The units are written
    out because a time in a video is written in minutes, [312:24], everywhere
    else, and 5:12:24 beside it would read as another kind of time."""
    match = re.fullmatch(r"P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?", iso or "")
    if not match:
        return None
    days, hours, minutes, seconds = (int(part or 0) for part in match.groups())
    parts = [(days * 24 + hours, "h"), (minutes, "min"), (seconds, "s")]
    return " ".join(f"{number} {unit}" for number, unit in parts if number) or None


def counted(statistics, name, one, many):
    """"1,234 views", or None when the owner hides the number."""
    if name not in statistics:
        return None
    number = int(statistics[name])
    return f"{number:,} {one if number == 1 else many}"


def excerpt(text):
    text = " ".join((text or "").split())
    return text if len(text) <= DESCRIPTION_CHARACTERS else f"{text[:DESCRIPTION_CHARACTERS].rstrip()}..."


def entry(title, address, facts, description):
    lines = [title, address, " | ".join(fact for fact in facts if fact), excerpt(description)]
    return "\n   ".join(line for line in lines if line)


def video_entry(video):
    snippet, details = video["snippet"], video.get("contentDetails", {})
    statistics, stream = video.get("statistics", {}), video.get("liveStreamingDetails", {})
    state = snippet.get("liveBroadcastContent")
    watching = stream.get("concurrentViewers")
    if state == "live":
        when = f"live now, {int(watching):,} watching" if watching else "live now"
    elif state == "upcoming":
        starts = stream.get("scheduledStartTime")
        when = f"not out yet, starts {starts[:10]} {starts[11:16]} UTC" if starts else "not out yet"
    else:
        when = span(details.get("duration"))
    return entry(snippet["title"], f"https://www.youtube.com/watch?v={video['id']}", [
        f"{snippet['channelTitle']} ({snippet['channelId']})", day_of(snippet.get("publishedAt")), when,
        "recording of a live stream" if stream.get("actualEndTime") else None,
        counted(statistics, "viewCount", "view", "views"), counted(statistics, "likeCount", "like", "likes"),
        counted(statistics, "commentCount", "comment", "comments"),
    ], snippet.get("description"))


def channel_entry(channel):
    snippet, statistics = channel["snippet"], channel.get("statistics", {})
    subscribers = None if statistics.get("hiddenSubscriberCount") else counted(statistics, "subscriberCount", "subscriber", "subscribers")
    return entry(snippet["title"], f"https://www.youtube.com/channel/{channel['id']}", [
        snippet.get("customUrl"), channel["id"], subscribers, counted(statistics, "videoCount", "video", "videos"),
        counted(statistics, "viewCount", "view", "views"), f"since {day_of(snippet.get('publishedAt'))}",
    ], snippet.get("description"))


def playlist_entry(playlist):
    snippet = playlist["snippet"]
    return entry(snippet["title"], f"https://www.youtube.com/playlist?list={playlist['id']}", [
        f"{snippet['channelTitle']} ({snippet['channelId']})", counted(playlist.get("contentDetails", {}), "itemCount", "video", "videos"),
        f"made {day_of(snippet.get('publishedAt'))}",
    ], snippet.get("description"))


# For each kind: where its details come from, which parts, and how one reads.
KINDS = {
    "video": ("videos", "snippet,contentDetails,statistics,liveStreamingDetails", video_entry),
    "channel": ("channels", "snippet,statistics", channel_entry),
    "playlist": ("playlists", "snippet,contentDetails", playlist_entry),
}


def described(key, kind, ids):
    """An entry for each of these IDs, by ID, in their order. A video that is
    private or gone has no details and is left out."""
    if not ids:
        return {}
    method, part, describe = KINDS[kind]
    found = {item["id"]: item for item in get(key, method, part=part, id=",".join(ids), maxResults=MAX_RESULTS).get("items", [])}
    return {one: describe(found[one]) for one in ids if one in found}


def listed_videos(key, playlist, count, page):
    reply = get(key, "playlistItems", part="contentDetails", playlistId=playlist, maxResults=count, pageToken=page)
    return [item["contentDetails"]["videoId"] for item in reply.get("items", [])], reply.get("nextPageToken")


def search_request(key, **parameters):
    """One of the day's searches. It is counted before it is sent, so that
    searches running at once are all counted; Google counts a refused one too."""
    day = google_day(now())
    count_search(day, sent=1)
    try:
        return get(key, "search", **parameters)
    except Unreachable:
        count_search(day, sent=-1)
        raise
    except UsedUp:
        count_search(day, refused=True)
        raise


def searched(key, args, channel_id):
    reply = search_request(
        key, part="snippet", q=args.words, type=args.type, channelId=channel_id, maxResults=args.count, pageToken=args.page,
        order="viewCount" if args.most_viewed else None, videoDuration=args.length, videoDefinition="high" if args.hd else None,
        eventType=LIVE.get(args.live),
        publishedAfter=f"{args.after}T00:00:00Z" if args.after else None,
        publishedBefore=f"{args.before}T00:00:00Z" if args.before else None,
        regionCode=args.country, relevanceLanguage=args.language)
    # Sorted by views, the API can let other kinds through (its documentation).
    ids = [item["id"].get(f"{args.type}Id") for item in reply.get("items", [])]
    return [one for one in ids if one], reply.get("nextPageToken")


def looked_up(key, ids):
    """The heading and the entries of videos that were asked for by name, so
    one that YouTube does not show is said, not skipped."""
    entries = described(key, "video", ids)
    missing = [one for one in ids if one not in entries]
    gone = f"YouTube shows nothing for {', '.join(missing)}: private, deleted, or not a video's ID"
    if not entries:
        raise SearchError(gone)
    return "Videos asked for" + (f" ({gone})" if missing else ""), entries


def results(key, args):
    """The heading, the entries by ID, and the next page's token if there is one."""
    if args.videos:
        return *looked_up(key, args.videos), None
    if args.playlist:
        ids, following = listed_videos(key, args.playlist, args.count, args.page)
        return f"Videos in the playlist {args.playlist}, in its order", described(key, "video", ids), following
    channel = find_channel(key, args.channel) if args.channel else None
    # The title comes escaped only in search replies; this one is plain.
    name = f"{channel['snippet']['title']} ({channel['snippet'].get('customUrl') or channel['id']})" if channel else None
    if channel and args.words is None and args.type == "video" and not any(getattr(args, option) for option in SEARCH_ONLY):
        # The API's search can sort by date, but that missed 8 of a channel's
        # 20 newest videos, so no option offers it.
        ids, following = listed_videos(key, channel["contentDetails"]["relatedPlaylists"]["uploads"], args.count, args.page)
        return f"Newest videos of {name}", described(key, "video", ids), following
    ids, following = searched(key, args, channel["id"] if channel else None)
    heading = f"{args.type.capitalize()}s" + (f' for "{args.words}"' if args.words else "") + (f" in {name}" if name else "")
    return heading, described(key, args.type, ids), following


def shown(heading, entries, following):
    text = f"{heading}: {len(entries)} shown\n\n" + "\n\n".join(f"{number}. {one}" for number, one in enumerate(entries.values(), 1))
    if not entries:
        text = f"{heading}: nothing found"
    return text + (f"\n\nMore: the same request with page {following}" if following else "")


def parse_arguments():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("words", nargs="?", help="what to search for; -word leaves a word out, a|b finds either")
    parser.add_argument("--channel", type=channel_reference,
                        help="only this channel: its @name, ID or link; alone, its newest videos, which takes no search")
    parser.add_argument("--playlist", type=playlist_reference, help="this playlist's videos, by its ID or link; takes no search")
    parser.add_argument("--videos", type=video_reference, nargs="+", action="extend", metavar="VIDEO",
                        help=f"look up these videos by link or ID, up to {MAX_RESULTS}, as they stand now; takes no search")
    parser.add_argument("--type", choices=KINDS, default="video", help="what to find (default: video)")
    parser.add_argument("--most-viewed", action="store_true",
                        help="most viewed first, not most relevant: loose matches can come first, and one or two can be missing")
    parser.add_argument("--length", choices=["short", "medium", "long"], help="under 4 minutes, 4 to 20, over 20")
    parser.add_argument("--after", type=day, help="published on this day or later, YYYY-MM-DD (UTC)")
    parser.add_argument("--before", type=day, help="published before this day, YYYY-MM-DD (UTC)")
    parser.add_argument("--hd", action="store_true", help="only videos in 720p or better")
    parser.add_argument("--live", choices=LIVE, help="only streams: on now, still to come, or recordings of finished ones")
    parser.add_argument("--country", help="only what can be watched in this country, two letters such as BD")
    parser.add_argument("--language", help="prefer this language, a code such as bn; others still come")
    parser.add_argument("--count", type=int, default=DEFAULT_RESULTS, help=f"how many, 1 to {MAX_RESULTS} (default: {DEFAULT_RESULTS})")
    parser.add_argument("--page", help="the next page, by the token the last one ended with, with the same options")
    args = parser.parse_args()
    if args.after and args.before and args.after >= args.before:
        parser.error("Require after < before")
    if not 1 <= args.count <= MAX_RESULTS:
        parser.error(f"Require 1 <= count <= {MAX_RESULTS}")
    args.words = (args.words or "").strip() or None
    if not (args.words or args.channel or args.playlist or args.videos):
        parser.error("Give words to search for, a channel, a playlist or videos")
    if args.videos:
        args.videos = list(dict.fromkeys(args.videos))
        if len(args.videos) > MAX_RESULTS:
            parser.error(f"Give at most {MAX_RESULTS} videos at once")
        if args.words or args.channel or args.playlist or args.page or args.type != "video" or any(getattr(args, option) for option in SEARCH_ONLY):
            parser.error("Videos are looked up as given: give nothing else with them")
    if args.playlist and (args.words or args.channel or args.type != "video" or any(getattr(args, option) for option in SEARCH_ONLY)):
        parser.error("A playlist is listed whole, in its own order: give only count and page with it")
    if args.type != "video" and any(getattr(args, option) for option in VIDEO_ONLY):
        parser.error("length, hd, live and most-viewed are only for a search for videos")
    return args


def main():
    args = parse_arguments()
    try:
        text = shown(*results(load_key(), args))
        # The day's searches mean nothing to someone looking up given videos.
        print(text if args.videos else f"{text}\n\n{searches_left()}")
    except SearchError as error:
        sys.exit(str(error))


if __name__ == "__main__":
    main()
