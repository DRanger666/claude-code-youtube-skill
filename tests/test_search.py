import argparse
import contextlib
import datetime
import email.message
import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error
import urllib.parse
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import search

CHANNEL = "UC" + "a" * 22
OTHER = "UC" + "b" * 22


def video(video_id, **changes):
    item = {"id": video_id,
            "snippet": {"title": f"Title {video_id}", "channelTitle": "A channel", "channelId": CHANNEL,
                        "publishedAt": "2026-12-22T08:00:13Z", "liveBroadcastContent": "none", "description": "About\n\n it.",
                        "defaultAudioLanguage": "en-US"},
            "contentDetails": {"duration": "PT14M4S", "caption": "false"},
            "statistics": {"viewCount": "4760", "likeCount": "1", "commentCount": "5"}}
    for part, values in changes.items():
        item.setdefault(part, {}).update(values)
    return item


class FakeYouTube:
    """Stands in for the API: answers by method, and keeps what was asked."""

    def __init__(self, **replies):
        self.replies = replies
        self.asked = []

    def __call__(self, request, timeout):
        address = urllib.parse.urlparse(request.full_url)
        method = address.path.rsplit("/", 1)[1]
        self.asked.append((method, dict(urllib.parse.parse_qsl(address.query))))
        self.request = request
        reply = self.replies[method]
        if isinstance(reply, Exception):
            raise reply
        return io.BytesIO(json.dumps(reply).encode())

    def methods(self):
        return [method for method, _ in self.asked]


def refused(status, reason, message="Because."):
    body = json.dumps({"error": {"code": status, "message": message, "errors": [{"reason": reason}]}}).encode()
    return urllib.error.HTTPError("https://example.com", status, "x", email.message.Message(), io.BytesIO(body))


def found(*ids, kind="video", **more):
    return {"items": [{"id": {f"{kind}Id": one}} for one in ids], **more}


THE_CHANNEL = {"items": [{"id": CHANNEL, "snippet": {"title": "Physics & Chips", "customUrl": "@physics"},
                          "contentDetails": {"relatedPlaylists": {"uploads": "UU-uploads-list"}}}]}


class SearchCase(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = Path(directory.name) / "store"
        self.enterContext(mock.patch.dict(os.environ, {"YOUTUBE_API_KEY": "the-key", "YOUTUBE_STORE": str(self.store)}))

    def spent(self, sent, day=None, refused=False):
        """Set how many searches the store says were made, today or on day."""
        self.store.mkdir(exist_ok=True)
        (self.store / "youtube-searches.json").write_text(json.dumps(
            {"pacific_day": day or search.google_day(search.now()), "sent": sent, "refused": refused}))

    def count(self):
        return json.loads((self.store / "youtube-searches.json").read_text())

    def run_search(self, *arguments, **replies):
        """What the command prints; self.youtube keeps what it asked."""
        self.youtube = FakeYouTube(**replies)
        printed = io.StringIO()
        with mock.patch.object(sys, "argv", ["search.py", *arguments]), \
                mock.patch.object(search.urllib.request, "urlopen", self.youtube), contextlib.redirect_stdout(printed):
            search.main()
        return printed.getvalue()

    def error(self, *arguments, **replies):
        """Why the command stopped."""
        said = io.StringIO()
        with self.assertRaises(SystemExit) as stopped, contextlib.redirect_stderr(said):
            self.run_search(*arguments, **replies)
        return said.getvalue() if stopped.exception.code == 2 else str(stopped.exception.code)


class SearchTests(SearchCase):
    def test_a_search_shows_what_helps_to_choose_a_video(self):
        text = self.run_search("spaced repetition", search=found("aaaaaaaaaaa", nextPageToken="NEXT"), videos={"items": [video("aaaaaaaaaaa")]})
        results, left = text.rsplit("\n\n", 1)
        self.assertRegex(left, r"^Searches left today: 99 of 100; all 100 come back at \d\d:\d\d on \d{4}-\d\d-\d\d, this computer's time\n$")
        self.assertEqual(results, f"""Videos for "spaced repetition": 1 shown

1. Title aaaaaaaaaaa
   https://www.youtube.com/watch?v=aaaaaaaaaaa
   A channel ({CHANNEL}) | 2026-12-22 | 14 min 4 s | 4,760 views | 1 like | 5 comments
   About it.

More: the same request with page NEXT""")

    def test_one_search_and_one_request_for_the_details(self):
        self.run_search("x", search=found("aaaaaaaaaaa", "bbbbbbbbbbb"), videos={"items": []})
        self.assertEqual(self.youtube.methods(), ["search", "videos"])
        self.assertEqual(self.youtube.asked[0][1], {"part": "snippet", "q": "x", "type": "video", "maxResults": "10"})
        self.assertEqual(self.youtube.asked[1][1]["id"], "aaaaaaaaaaa,bbbbbbbbbbb")

    def test_the_key_goes_in_a_header_never_in_the_address(self):
        self.run_search("x", search=found("aaaaaaaaaaa"), videos={"items": []})
        self.assertEqual(self.youtube.request.get_header("X-goog-api-key"), "the-key")
        self.assertNotIn("the-key", self.youtube.request.full_url)

    def test_the_store_gets_the_day_s_count_and_nothing_of_the_search(self):
        self.run_search("private words", search=found("aaaaaaaaaaa"), videos={"items": [video("aaaaaaaaaaa")]})
        self.assertEqual(sorted(path.name for path in self.store.iterdir()), [".searches.lock", "README.md", "settings.json", "youtube-searches.json"])
        self.assertEqual(json.loads((self.store / "youtube-searches.json").read_text()), {"pacific_day": search.google_day(search.now()), "sent": 1, "refused": False})

    def test_every_option_reaches_youtube(self):
        self.run_search("x", "--channel", CHANNEL, "--most-viewed", "--length", "long", "--after", "2026-01-01", "--before", "2026-02-01",
                        "--hd", "--live", "finished", "--country", "BD", "--language", "bn", "--count", "50", "--page", "P2",
                        channels=THE_CHANNEL, search=found())
        self.assertEqual(self.youtube.asked[1], ("search", {
            "part": "snippet", "q": "x", "type": "video", "channelId": CHANNEL, "maxResults": "50", "pageToken": "P2", "order": "viewCount",
            "videoDuration": "long", "videoDefinition": "high", "eventType": "completed", "publishedAfter": "2026-01-01T00:00:00Z",
            "publishedBefore": "2026-02-01T00:00:00Z", "regionCode": "BD", "relevanceLanguage": "bn"}))

    def test_results_keep_the_order_of_the_search_and_skip_what_has_no_details(self):
        text = self.run_search("x", search=found("aaaaaaaaaaa", "ccccccccccc", "bbbbbbbbbbb"),
                               videos={"items": [video("bbbbbbbbbbb"), video("aaaaaaaaaaa")]})
        self.assertLess(text.index("1. Title aaaaaaaaaaa"), text.index("2. Title bbbbbbbbbbb"))
        self.assertIn("2 shown", text)

    def test_results_of_another_kind_are_left_out(self):
        mixed = {"items": [{"id": {"channelId": OTHER}}, {"id": {"videoId": "aaaaaaaaaaa"}}]}
        self.run_search("x", "--most-viewed", search=mixed, videos={"items": []})
        self.assertEqual(self.youtube.asked[1][1]["id"], "aaaaaaaaaaa")

    def test_nothing_found_is_said_and_asks_for_no_details(self):
        self.assertTrue(self.run_search("x", search=found()).startswith('Videos for "x": nothing found\n\nSearches left'))
        self.assertEqual(self.youtube.methods(), ["search"])

    def test_captions_and_language_are_not_the_search_s_business(self):
        text = self.run_search("x", search=found("aaaaaaaaaaa"), videos={"items": [video("aaaaaaaaaaa", contentDetails={"caption": "true"})]})
        self.assertNotRegex(text, "(?i)caption|en-US")

    def test_channels_and_playlists_can_be_found(self):
        channel = {"id": OTHER, "snippet": {"title": "Maths", "customUrl": "@maths", "publishedAt": "2015-03-03T00:00:00Z"},
                   "statistics": {"subscriberCount": "8850000", "videoCount": "255", "viewCount": "9", "hiddenSubscriberCount": False}}
        text = self.run_search("maths", "--type", "channel", search=found(OTHER, kind="channel"), channels={"items": [channel]})
        self.assertIn(f"@maths | {OTHER} | 8,850,000 subscribers | 255 videos | 9 views | since 2015-03-03", text)
        playlist = {"id": "PL-a-playlist", "snippet": {"title": "Unit 1", "channelTitle": "Maths", "channelId": OTHER, "publishedAt": "2025-05-22T00:00:00Z"},
                    "contentDetails": {"itemCount": 17}}
        text = self.run_search("unit", "--type", "playlist", search=found("PL-a-playlist", kind="playlist"), playlists={"items": [playlist]})
        self.assertIn(f"https://www.youtube.com/playlist?list=PL-a-playlist\n   Maths ({OTHER}) | 17 videos | made 2025-05-22", text)


class CountTests(SearchCase):
    def test_each_search_is_counted_and_a_listing_is_not(self):
        self.spent(40)
        self.run_search("x", search=found())
        self.assertIn("Searches left today: 58 of 100", self.run_search("x", "--page", "P2", search=found()))
        text = self.run_search("--playlist", "PL-a-playlist", playlistItems=ChannelAndPlaylistTests.listed, videos={"items": []})
        self.assertIn("Searches left today: 58 of 100", text)
        self.assertEqual(self.count()["sent"], 42)

    def test_running_low_is_to_be_told_to_the_user(self):
        self.spent(78)
        self.assertNotIn("running low", self.run_search("x", search=found()))
        self.assertIn("Searches are running low, tell the user: 20 of 100 left today;", self.run_search("x", search=found()))

    def test_a_refused_search_counts_and_one_that_never_arrived_does_not(self):
        self.spent(10)
        self.error("x", search=refused(400, "invalidRelevanceLanguage"))
        self.assertEqual(self.count()["sent"], 11)
        self.error("x", search=urllib.error.URLError("no route"))
        self.assertEqual(self.count()["sent"], 11)

    def test_google_has_the_last_word(self):
        self.spent(10)  # another program used the key's other 90
        self.error("x", search=refused(403, "quotaExceeded"))
        self.assertIn("0 of 100 left", search.searches_left())
        # Answered again after all: what is left follows from the count.
        self.assertIn("Searches left today: 88 of 100", self.run_search("x", search=found()))
        self.spent(100)  # Google can have given the project more
        self.assertIn("0 of 100 left", self.run_search("x", search=found()))


class ClockTests(SearchCase):
    """The day changes at midnight Pacific time: 08:00 UTC in winter, 07:00 in
    summer, whatever this computer's own time zone."""

    def at(self, *moments):
        """The clock reads each moment in turn, then stays at the last."""
        times = [datetime.datetime.fromisoformat(f"{moment}+00:00") for moment in moments]
        return mock.patch.object(search, "now", side_effect=lambda: times.pop(0) if len(times) > 1 else times[0])

    def test_the_count_starts_again_at_the_second_the_day_changes(self):
        for before, after in [("2026-12-24T07:59:59", "2026-12-24T08:00:00"), ("2026-07-02T06:59:59", "2026-07-02T07:00:00")]:
            with self.at(before):
                self.spent(97, refused=True)
                self.assertIn(": 0 of 100 left today", search.searches_left())
            with self.at(after):
                self.assertIn("Searches left today: 100 of 100", search.searches_left())
                self.assertIn("Searches left today: 99 of 100", self.run_search("x", search=found()))

    def test_a_count_from_days_ago_is_not_carried_over(self):
        self.spent(100, day="2026-12-01", refused=True)
        self.assertIn("Searches left today: 99 of 100", self.run_search("x", search=found()))

    def test_a_search_that_ends_after_midnight_leaves_the_new_day_alone(self):
        for reply in (refused(403, "quotaExceeded"), urllib.error.URLError("no route")):
            self.spent(5, day="2026-12-24")  # another search already opened the new day
            with self.at("2026-12-24T07:59:59", "2026-12-24T08:00:01"):
                self.error("x", search=reply)
                self.assertIn("Searches left today: 95 of 100", search.searches_left())

    def test_the_return_is_the_next_midnight_there_also_when_clocks_change(self):
        for moment, back in [("2026-12-24T07:59:00", "2026-12-24T08:00:00"), ("2026-12-24T08:01:00", "2026-12-25T08:00:00"),
                             ("2026-07-01T12:00:00", "2026-07-02T07:00:00"), ("2027-03-14T08:01:00", "2027-03-15T07:00:00"),
                             ("2027-11-07T07:01:00", "2027-11-08T08:00:00")]:
            moment, back = (datetime.datetime.fromisoformat(f"{text}+00:00") for text in (moment, back))
            self.assertEqual(search.next_reset(moment), back)


class ChannelAndPlaylistTests(SearchCase):
    listed = {"items": [{"contentDetails": {"videoId": "aaaaaaaaaaa"}}], "nextPageToken": "MORE"}

    def test_a_channel_alone_lists_its_uploads_without_a_search(self):
        text = self.run_search("--channel", "@physics", channels=THE_CHANNEL, playlistItems=self.listed, videos={"items": [video("aaaaaaaaaaa")]})
        self.assertTrue(text.startswith("Newest videos of Physics & Chips (@physics): 1 shown"), text)
        self.assertIn("More: the same request with page MORE", text)
        self.assertEqual(self.youtube.methods(), ["channels", "playlistItems", "videos"])
        self.assertEqual(self.youtube.asked[0][1]["forHandle"], "@physics")
        self.assertEqual(self.youtube.asked[1][1]["playlistId"], "UU-uploads-list")

    def test_a_channel_with_another_option_is_searched_even_without_words(self):
        text = self.run_search("--channel", CHANNEL, "--most-viewed", channels=THE_CHANNEL, search=found())
        self.assertEqual(self.youtube.methods(), ["channels", "search"])
        self.assertEqual(self.youtube.asked[0][1]["id"], CHANNEL)
        self.assertNotIn("q", self.youtube.asked[1][1])
        self.assertIn("Videos in Physics & Chips (@physics): nothing found", text)

    def test_an_unknown_channel_is_said_before_any_search(self):
        self.assertIn("no channel @nobody; to find a channel by its title, search with type channel",
                      self.error("x", "--channel", "@nobody", channels={"pageInfo": {"totalResults": 0}}))
        self.assertEqual(self.youtube.methods(), ["channels"])

    def test_a_channel_is_read_from_its_name_id_or_link(self):
        for text, reference in [
            ("@physics", "@physics"), ("physics", "@physics"), (CHANNEL, CHANNEL), (f"https://www.youtube.com/channel/{CHANNEL}/videos", CHANNEL),
            ("https://www.youtube.com/@physics/videos", "@physics"), ("youtube.com/@physics", "@physics"),
            ("https://www.youtube.com/@%E0%A6%95%E0%A6%96", "@কখ"),
        ]:
            self.assertEqual(search.channel_reference(text), reference)
        for text in ("Physics and Chips", "https://www.youtube.com/watch?v=aaaaaaaaaaa", ""):
            with self.assertRaisesRegex(argparse.ArgumentTypeError, "search with type channel"):
                search.channel_reference(text)

    def test_a_playlist_is_listed_by_its_id_or_link(self):
        for given in ("PL-a-playlist", "https://www.youtube.com/watch?v=aaaaaaaaaaa&list=PL-a-playlist"):
            self.run_search("--playlist", given, playlistItems=self.listed, videos={"items": [video("aaaaaaaaaaa")]})
            self.assertEqual(self.youtube.asked[0], ("playlistItems", {"part": "contentDetails", "playlistId": "PL-a-playlist", "maxResults": "10"}))
        self.assertIn("no such playlist", self.error("--playlist", "PL-a-playlist", playlistItems=refused(404, "playlistNotFound")))


class LookUpTests(SearchCase):
    def test_videos_in_hand_are_shown_in_the_order_given_without_a_search(self):
        text = self.run_search("--videos", "https://youtu.be/bbbbbbbbbbb?t=9", "aaaaaaaaaaa", "https://www.youtube.com/watch?v=bbbbbbbbbbb",
                               videos={"items": [video("aaaaaaaaaaa"), video("bbbbbbbbbbb", statistics={"viewCount": "12"})]})
        self.assertEqual([(method, asked["id"]) for method, asked in self.youtube.asked], [("videos", "bbbbbbbbbbb,aaaaaaaaaaa")])
        self.assertTrue(text.startswith("Videos asked for: 2 shown\n\n1. Title bbbbbbbbbbb\n"), text)
        self.assertIn("| 14 min 4 s | 12 views | 1 like | 5 comments", text)
        self.assertIn("Searches left today: 100 of 100", text)

    def test_the_connector_gives_the_option_once_for_each_video(self):
        # An ID can begin with a hyphen, so it is joined to the option with =.
        self.run_search("--videos=-aaaaaaaaaa", "--videos=bbbbbbbbbbb", videos={"items": [video("-aaaaaaaaaa"), video("bbbbbbbbbbb")]})
        self.assertEqual(self.youtube.asked[0][1]["id"], "-aaaaaaaaaa,bbbbbbbbbbb")

    def test_a_video_youtube_does_not_show_is_named(self):
        text = self.run_search("--videos", "aaaaaaaaaaa", "ccccccccccc", videos={"items": [video("aaaaaaaaaaa")]})
        self.assertIn("Videos asked for (YouTube shows nothing for ccccccccccc: private, deleted, or not a video's ID): 1 shown", text)
        self.assertEqual(self.error("--videos", "ccccccccccc", videos={"items": []}),
                         "YouTube shows nothing for ccccccccccc: private, deleted, or not a video's ID")

    def test_nothing_else_goes_with_videos_but_a_count_does_no_harm(self):
        for other in (["words"], ["--channel", CHANNEL], ["--playlist", "PL-a-playlist"], ["--page", "P2"], ["--most-viewed"], ["--type", "channel"]):
            self.assertIn("give nothing else with them", self.error("--videos=aaaaaaaaaaa", *other))
        self.run_search("--videos=aaaaaaaaaaa", "--count", "1", videos={"items": [video("aaaaaaaaaaa")]})

    def test_what_is_not_a_video_or_is_too_much_is_refused_before_any_request(self):
        self.assertIn("not a video's link or 11-character ID: https://www.youtube.com/@physics", self.error("--videos", "https://www.youtube.com/@physics"))
        self.assertIn("at most 50 videos", self.error("--videos", *(f"{number:011}" for number in range(51))))
        self.assertEqual(self.youtube.asked, [])


class EntryTests(unittest.TestCase):
    def facts(self, **changes):
        return search.video_entry(video("aaaaaaaaaaa", **changes)).split("\n")[2]

    def test_lengths_have_their_units_written_out(self):
        for iso, text in [("PT5H12M24S", "5 h 12 min 24 s"), ("PT45S", "45 s"), ("PT1H", "1 h"), ("P1DT2H", "26 h"), ("P0D", None), (None, None)]:
            self.assertEqual(search.span(iso), text)

    def test_a_number_the_owner_hides_is_left_out_and_zero_is_shown(self):
        item = video("aaaaaaaaaaa", statistics={"commentCount": "0"})
        del item["statistics"]["likeCount"]
        self.assertTrue(search.video_entry(item).split("\n")[2].endswith("| 4,760 views | 0 comments"))

    def test_streams_say_what_they_are(self):
        self.assertIn("| live now, 1,250 watching |", self.facts(snippet={"liveBroadcastContent": "live"}, contentDetails={"duration": "P0D"},
                                                                liveStreamingDetails={"concurrentViewers": "1250"}))
        self.assertIn("| not out yet, starts 2026-12-25 18:30 UTC |", self.facts(
            snippet={"liveBroadcastContent": "upcoming"}, liveStreamingDetails={"scheduledStartTime": "2026-12-25T18:30:00Z"}))
        self.assertIn("| 14 min 4 s | recording of a live stream |", self.facts(liveStreamingDetails={"actualEndTime": "2026-12-22T01:00:00Z"}))

    def test_a_long_description_is_cut(self):
        text = search.excerpt("word " * 100)
        self.assertLessEqual(len(text), search.DESCRIPTION_CHARACTERS + 3)
        self.assertTrue(text.endswith("word..."))


class RefusalTests(SearchCase):
    def test_a_used_up_day_says_when_searches_return_and_what_still_works(self):
        said = self.error("x", search=refused(403, "quotaExceeded"))
        self.assertRegex(said, r"100 a day\); they come back at \d\d:\d\d on \d{4}-\d\d-\d\d.*still work here: a channel's newest videos.*by their links. With a browser tool")
        said = self.error("--channel", CHANNEL, channels=refused(403, "quotaExceeded"))
        self.assertNotIn("still work", said)

    def test_trying_again_is_advised_only_when_it_can_help(self):
        self.assertIn("try again", self.error("x", search=refused(503, "backendError")))
        self.assertIn("try again", self.error("x", search=urllib.error.URLError("no route")))
        said = self.error("x", search=refused(400, "invalidRelevanceLanguage", "Bad <code>relevanceLanguage</code>."))
        self.assertEqual(said, "YouTube refused the request (400): Bad relevanceLanguage.")

    def test_a_rejected_or_missing_key_names_its_file_and_never_shows_it(self):
        said = self.error("x", search=refused(400, "badRequest", "API key not valid. Please pass a valid API key."))
        self.assertRegex(said, r"rejected the YouTube key.*check YOUTUBE_API_KEY in .*secrets/youtube\.env")
        self.assertNotIn("the-key", said)
        with tempfile.TemporaryDirectory() as directory, mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": directory, "YOUTUBE_API_KEY": ""}):
            self.assertIn("Missing YouTube key file: ", self.error("x"))
            (Path(directory) / "secrets").mkdir()
            (Path(directory) / "secrets/youtube.env").write_text("YOUTUBE_API_KEY= from-file \n")
            self.assertEqual(search.load_key(), "from-file")

    def test_options_that_cannot_go_together_are_refused_before_the_key_is_read(self):
        with mock.patch.object(search, "load_key", side_effect=AssertionError("read the key")):
            for arguments, reason in [
                ([], "Give words to search for, a channel, a playlist or videos"), (["  "], "Give words"),
                (["x", "--after", "2026-01-02", "--before", "2026-01-01"], "Require after < before"),
                (["x", "--after", "last week"], "not a date written YYYY-MM-DD"), (["x", "--count", "51"], "Require 1 <= count <= 50"),
                (["x", "--playlist", "PL-a-playlist"], "A playlist is listed whole"), (["x", "--type", "channel", "--hd"], "only for a search for videos"),
            ]:
                self.assertIn(reason, self.error(*arguments))


if __name__ == "__main__":
    unittest.main()
