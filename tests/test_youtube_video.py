import http.server
import json
import os
import shutil
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "youtube_video.mjs"
VIDEO_IDS = json.loads((Path(__file__).resolve().parent / "video_ids.json").read_text(encoding="utf-8"))
CALL = """
const script = await import(process.argv[2]);
const [name, ...args] = JSON.parse(process.argv[1]);
try { console.log(JSON.stringify(await script[name](...args))); }
catch (error) { console.log(JSON.stringify({ error: error.message })); }
"""


def call(*arguments):
    result = subprocess.run(
        ["node", "--input-type=module", "-e", CALL, json.dumps(arguments), str(SCRIPT)],
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(result.stdout)


def tracks(*codes, kind="asr"):
    return [{"language_code": code, "kind": kind} for code in codes]


def original_audio(language):
    return [{"language": "ar", "is_original": False}, {"language": language, "is_original": True}]


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class SpokenLanguageTrackTests(unittest.TestCase):
    def test_dubbed_video_uses_the_original_audio_language_not_the_first_track(self):
        result = call("spokenLanguageTrack", tracks("ar", "bn", "en"), original_audio("en-US"))
        self.assertEqual(result["language_code"], "en")

    def test_uploaded_captions_are_preferred_over_auto_generated_ones(self):
        available = tracks("en") + [{"language_code": "en-GB"}]
        result = call("spokenLanguageTrack", available, original_audio("en"))
        self.assertEqual(result["language_code"], "en-GB")

    def test_captions_in_other_languages_are_refused_rather_than_translated(self):
        result = call("spokenLanguageTrack", tracks("ar", "en"), original_audio("es"))
        self.assertEqual(result["error"], "No captions in the spoken language es; captions: ar, en")

    def test_a_single_track_needs_no_audio_language(self):
        result = call("spokenLanguageTrack", tracks("es"), [{"is_original": True}])
        self.assertEqual(result["language_code"], "es")

    def test_several_tracks_with_no_audio_language_are_refused(self):
        result = call("spokenLanguageTrack", tracks("en", "es"), [{"is_original": True}])
        self.assertEqual(
            result["error"], "YouTube does not report the spoken language; captions: en, es"
        )

    def test_a_video_without_captions_is_refused(self):
        self.assertEqual(
            call("spokenLanguageTrack", [], original_audio("en"))["error"],
            "This video has no captions",
        )


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class AnsweredTests(unittest.TestCase):
    """An answer from YouTube without the video is an error, never a video
    without captions."""

    def test_an_answer_with_the_video_passes(self):
        info = {"playability_status": {"status": "OK"}, "basic_info": {"title": "A talk"}}
        self.assertEqual(call("answered", info), info)

    def test_a_request_to_sign_in_is_an_error_that_says_nothing_about_captions(self):
        info = {"playability_status": {"status": "LOGIN_REQUIRED", "reason": "Sign in to confirm you're not a bot"},
                "basic_info": {}}
        self.assertEqual(call("answered", info)["error"],
                         "YouTube did not give this video's details (LOGIN_REQUIRED: Sign in to confirm you're not a "
                         "bot); this says nothing about its captions. Try again in a minute")

    def test_youtubes_answer_that_it_will_not_give_the_video_says_asking_again_will_not_change_it(self):
        for status, reason in [("LOGIN_REQUIRED", "This video is private"),
                               ("LOGIN_REQUIRED", "Sign in to confirm your age"),
                               ("AGE_CHECK_REQUIRED", "This video may be inappropriate for some users."),
                               ("UNPLAYABLE", "The uploader has not made this video available in your country"),
                               ("UNPLAYABLE", "Join this channel to get access to members-only content")]:
            error = call("answered", {"playability_status": {"status": status, "reason": reason}})["error"]
            self.assertEqual(error, f"YouTube does not give this video ({status}: {reason}). That is its answer about "
                             "the video, not a failed request: asking again will not change it, and its captions "
                             "cannot be read here")

    def test_a_reply_that_is_not_plainly_about_the_video_says_to_try_again(self):
        for status, reason in [("UNPLAYABLE", "This content isn't available, try again later."),
                               ("UNPLAYABLE", None), ("LOGIN_REQUIRED", "Sign in to continue"),
                               ("LIVE_STREAM_OFFLINE", "Premieres in 2 hours"), ("SOMETHING_NEW", "This video is private")]:
            error = call("answered", {"playability_status": {"status": status, "reason": reason}})["error"]
            self.assertTrue(error.endswith("this says nothing about its captions. Try again in a minute"), (status, error))

    def test_an_ok_answer_without_a_title_or_without_a_status_is_an_error(self):
        self.assertIn("(OK)", call("answered", {"playability_status": {"status": "OK"}, "basic_info": {}})["error"])
        self.assertIn("(no status)", call("answered", {"basic_info": {"title": "A talk"}})["error"])


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class VideoIdTests(unittest.TestCase):
    """The same cases as store.py's video_id, from tests/video_ids.json."""

    def test_ids_come_from_usual_links_or_a_bare_id_and_nothing_else(self):
        script = "const { videoId } = await import(process.argv[2]); " \
                 "console.log(JSON.stringify(JSON.parse(process.argv[1]).map(videoId)));"
        result = subprocess.run(["node", "--input-type=module", "-e", script,
                                 json.dumps([text for text, _ in VIDEO_IDS]), str(SCRIPT)],
                                capture_output=True, text=True, check=True)
        found = json.loads(result.stdout)
        for (text, expected), got in zip(VIDEO_IDS, found):
            self.assertEqual(got, expected, text)

    def test_require_video_id_names_what_it_refused(self):
        self.assertEqual(call("requireVideoId", "https://example.com/watch?v=DStYkSO4Cc0"),
                         {"error": "Not a YouTube video link or ID: https://example.com/watch?v=DStYkSO4Cc0"})


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class CaptionEventTests(unittest.TestCase):
    def test_events_are_kept_when_they_start_inside_a_half_open_range(self):
        events = [{"tStartMs": start} for start in [0, 59_999, 60_000, 119_000, 120_000]]
        starts = lambda found: [event["tStartMs"] for event in found]  # noqa: E731
        self.assertEqual(starts(call("eventsInRange", events, 60, 120)), [60_000, 119_000])
        self.assertEqual(starts(call("eventsInRange", events, None, 60)), [0, 59_999])
        self.assertEqual(starts(call("eventsInRange", events)), starts(events))

    def test_a_track_with_text_gives_its_events(self):
        body = json.dumps({"events": [{"tStartMs": 0, "segs": [{"utf8": "hello"}]}]})
        self.assertEqual(call("withText", {"language_code": "en"}, body)[0]["segs"][0]["utf8"], "hello")

    def test_a_track_sent_without_text_is_an_error_that_says_nothing_about_captions(self):
        message = ("YouTube sent the en captions without any text; this says nothing about whether the video "
                   "has captions. Try again in a minute")
        for body in ["", "not json", "{}", json.dumps({"events": [{"tStartMs": 0, "segs": [{"utf8": "\n"}]}]})]:
            self.assertEqual(call("withText", {"language_code": "en"}, body), {"error": message}, body)


def caption_file(*pairs):
    return json.dumps({"events": [{"tStartMs": ms, "segs": [{"utf8": text}]} for ms, text in pairs]})


class CaptionServer(http.server.BaseHTTPRequestHandler):
    """Serves caption files by path, and the stand-in's replies about videos
    at /youtubei/v1/player?id=ID, as YouTube's player endpoint would. A video
    given a list of replies gets them in turn, the last one from then on."""
    files = {}
    videos = {}

    def reply_about(self, video):
        replies = self.videos[video]
        if not isinstance(replies, list):
            return replies
        return replies.pop(0) if len(replies) > 1 else replies[0]

    def do_GET(self):
        path, _, query = self.path.partition("?")
        body = (json.dumps(self.reply_about(query.removeprefix("id="))) if path == "/youtubei/v1/player"
                else self.files[path]).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *arguments):
        pass


def in_store(folder):
    """The environment for a script whose store is folder, never the user's,
    and which asks YouTube again without a pause."""
    return {**os.environ, "YOUTUBE_STORE": str(folder), "YOUTUBE_RETRY_PAUSE_SECONDS": "0"}


def recorded(store):
    try:
        lines = (store / "youtube-requests.jsonl").read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return []
    return [json.loads(line) for line in lines]


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class CommandTests(unittest.TestCase):
    """The command line, end to end, against a stand-in youtubei.js and a
    local server for YouTube's replies and the caption files: nothing reaches
    YouTube. Like youtubei.js, the stand-in fetches the reply about a video
    through the fetch it was given."""

    def setUp(self):
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), CaptionServer)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        base = f"http://127.0.0.1:{server.server_address[1]}"
        CaptionServer.files = {
            "/talk": caption_file((1000, "first words"), (61000, "a minute in"), (119000, "nearly two")),
            "/empty": "",
        }
        audio = [{"language": "en", "is_original": True}]

        def video(title, track_path=None):
            tracks = [{"language_code": "en", "kind": "asr", "name": {"text": "English (auto-generated)"},
                       "base_url": f"{base}{track_path}"}] if track_path else []
            return {"playability_status": {"status": "OK"},
                    "basic_info": {"title": title, "author": "A channel", "duration": 125},
                    "captions": {"caption_tracks": tracks}, "streaming_data": {"adaptive_formats": audio}}

        bot_check = {"playability_status": {"status": "LOGIN_REQUIRED", "reason": "Sign in to confirm you're not a bot"},
                     "basic_info": {}}
        CaptionServer.videos = {
            "talkTalkTa1": video("A talk", "/talk"),
            "silentVide1": video("A silent video"),
            "emptyTrack1": video("A video with an empty track", "/empty"),
            "signInVide1": bot_check,
            "refusedOnc1": [bot_check, video("A talk refused once", "/talk")],
            "removedVid1": {"playability_status": {"status": "ERROR", "reason": "This video has been removed by the uploader"}},
            "privateVid1": {"playability_status": {"status": "LOGIN_REQUIRED", "reason": "This video is private"},
                            "basic_info": {}},
        }
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.folder = Path(directory.name)
        library = self.folder / "node_modules" / "youtubei.js"
        library.mkdir(parents=True)
        (library / "package.json").write_text('{"name": "youtubei.js", "type": "module", "main": "index.js"}')
        # Like youtubei.js, the stand-in reads the session from the cache it is
        # given, and starts a new one, with a new visitor ID, only when the
        # cache has none; and it keeps the player script under its version,
        # here 0000beef, if the cache lacks it.
        (library / "index.js").write_text(
            "export const Innertube = { async create({ fetch, cache }) {\n"
            "  let data = await cache.get('innertube_session_data');\n"
            "  if (!data) {\n"
            "    data = new TextEncoder().encode('visitor ' + Math.random()).buffer;\n"
            "    await cache.set('innertube_session_data', data);\n"
            "  }\n"
            "  if (!await cache.get('0000beef')) await cache.set('0000beef', new TextEncoder().encode('player').buffer);\n"
            "  const visitorData = new TextDecoder().decode(data);\n"
            "  return { session: { context: { client: { visitorData } } }, async getBasicInfo(id) {\n"
            f"    const response = await fetch(new Request('{base}/youtubei/v1/player?id=' + id));\n"
            "    const info = JSON.parse(await response.text());\n"
            "    if (info.playability_status.status === 'ERROR') {\n"
            "      throw Object.assign(new Error('This video is unavailable'), { info: info.playability_status });\n"
            "    }\n"
            "    return info;\n"
            "  } };\n"
            "} };\n")
        shutil.copy(SCRIPT, self.folder / SCRIPT.name)
        self.store = self.folder / "store"

    def run_script(self, *arguments, env=None):
        return subprocess.run(["node", str(self.folder / SCRIPT.name), *arguments], capture_output=True, text=True,
                              env=env or in_store(self.store))

    def test_details_name_the_video_and_its_captions(self):
        result = self.run_script("details", "https://youtu.be/talkTalkTa1?t=5")
        self.assertEqual(result.stdout, "Title: A talk\nChannel: A channel\nLength: 125 seconds\n"
                         "Spoken-language captions: en (English (auto-generated))\n"
                         "URL: https://www.youtube.com/watch?v=talkTalkTa1\n")

    def test_no_captions_is_said_only_of_a_video_youtube_gave(self):
        self.assertIn("Spoken-language captions: no usable captions: This video has no captions",
                      self.run_script("details", "silentVide1").stdout)
        result = self.run_script("details", "signInVide1")
        self.assertEqual((result.returncode, result.stdout), (1, ""))
        self.assertEqual(result.stderr.strip().splitlines()[-1],
                         "YouTube refused 4 times to give this video's details (LOGIN_REQUIRED: Sign in to confirm "
                         "you're not a bot), the last 2 times with a new session; this says nothing about its "
                         "captions. Try again later")
        result = self.run_script("details", "privateVid1")
        self.assertEqual(result.stderr.strip(), "YouTube does not give this video (LOGIN_REQUIRED: This video is private). That is its answer about the "
                         "video, not a failed request: asking again will not change it, and its captions cannot be "
                         "read here")

    def test_captions_say_no_captions_only_of_a_video_youtube_gave_and_ask_again_like_details(self):
        # The captions command asks for the video as details does, so a
        # refusal is an error, never "no captions", and is asked again.
        refused = self.run_script("captions", "signInVide1")
        self.assertEqual((refused.returncode, refused.stdout), (1, ""))
        self.assertEqual(refused.stderr.strip().splitlines()[-1],
                         "YouTube refused 4 times to give this video's details (LOGIN_REQUIRED: Sign in to confirm "
                         "you're not a bot), the last 2 times with a new session; this says nothing about its "
                         "captions. Try again later")
        private = self.run_script("captions", "privateVid1")
        self.assertEqual(private.stderr.strip(), "YouTube does not give this video (LOGIN_REQUIRED: This video is private). That is its answer about the "
                         "video, not a failed request: asking again will not change it, and its captions cannot be "
                         "read here")
        self.assertIn("A talk refused once", self.run_script("captions", "refusedOnc1").stdout)
        removed = self.run_script("captions", "removedVid1")
        self.assertEqual(removed.stderr.strip(), "YouTube does not give this video (ERROR: This video has been removed "
                         "by the uploader). That is its answer about the video, not a failed request: asking again "
                         "will not change it, and its captions cannot be read here")
        self.assertEqual(recorded(self.store)[-1]["outcome"], "error")
        silent = self.run_script("captions", "silentVide1")
        self.assertEqual(silent.stderr.strip(), "This video has no captions")
        for result in (refused, private):
            self.assertNotIn("has no captions", result.stderr)

    def test_captions_for_a_range_are_printed_and_the_whole_track_is_kept_in_the_store(self):
        url = "https://www.youtube.com/watch?v=talkTalkTa1"
        result = self.run_script("captions", "talkTalkTa1", "--start", "60", "--end", "120")
        request = recorded(self.store)[-1]["id"]
        name = f"captions_0-125s_{request}.md"
        self.assertEqual(result.stdout, f"# A talk\n\n- Video: {url}\n- Captions: English (auto-generated), unedited\n"
                         f"- Read from YouTube now and kept in the store as {name}\n\n"
                         f"[01:01]({url}&t=61s) a minute in nearly two\n")
        folder = self.store / "video_data/yt-talkTalkTa1/material"
        self.assertEqual(sorted(path.name for path in folder.iterdir()),
                         [name, f"{name}.record.json", f"{name}.reply.json"])
        kept = (folder / name).read_text()
        self.assertIn("first words", kept)
        self.assertIn("nearly two", kept)
        self.assertEqual((folder / f"{name}.reply.json").read_text(), CaptionServer.files["/talk"])
        record = json.loads((folder / f"{name}.record.json").read_text())
        fetched = record.pop("fetched")
        self.assertRegex(fetched, r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        self.assertIn(f"- Read from YouTube at {fetched}", kept)
        self.assertEqual(record, {
            "id": request, "video": url, "mode": "captions", "start": 0, "end": 125, "source": "YouTube",
            "track": {"language": "en", "kind": "asr", "name": "English (auto-generated)"}, "title": "A talk",
            "caller": "claude-code", "answer": str(folder / name), "outcome": "ok"})
        self.assertEqual(json.loads((folder.parent / "info.json").read_text()),
                         {"id": "talkTalkTa1", "title": "A talk", "channel": "A channel", "duration": 125})

    def test_kept_captions_are_read_from_the_store_without_asking_youtube(self):
        self.run_script("captions", "talkTalkTa1")
        requests = len(recorded(self.store))
        name = f"captions_0-125s_{recorded(self.store)[-1]['id']}.md"
        fetched = json.loads((self.store / f"video_data/yt-talkTalkTa1/material/{name}.record.json").read_text())["fetched"]
        result = self.run_script("captions", "talkTalkTa1", "--start", "60", "--end", "120")
        url = "https://www.youtube.com/watch?v=talkTalkTa1"
        self.assertEqual(result.stdout, f"# A talk\n\n- Video: {url}\n- Captions: English (auto-generated), unedited\n"
                         f"- Kept in the store as {name}, read from YouTube at {fetched}\n\n"
                         f"[01:01]({url}&t=61s) a minute in nearly two\n")
        self.assertEqual(len(recorded(self.store)), requests)
        missing = self.run_script("captions", "talkTalkTa1", "--start", "500")
        self.assertEqual(missing.stderr.strip(), "No captions from 500 to the end seconds; this video's captions run "
                         "from 1 to 119 seconds")

    def test_kept_captions_that_cannot_be_read_say_how_to_read_them_again(self):
        self.run_script("captions", "talkTalkTa1")
        folder = self.store / "video_data/yt-talkTalkTa1/material"
        next(folder.glob("*.reply.json")).unlink()
        result = self.run_script("captions", "talkTalkTa1")
        self.assertEqual(result.returncode, 1)
        self.assertRegex(result.stderr.strip(), r"^The kept captions captions_0-125s_\S+\.md of talkTalkTa1 cannot be "
                         r"read \(.*\); delete them \(store\.py delete-answer, or delete_answer\) to read the "
                         r"captions from YouTube again$")

    def test_a_video_without_captions_keeps_nothing(self):
        self.run_script("captions", "silentVide1")
        self.assertFalse((self.store / "video_data").exists())

    def test_a_range_without_captions_says_where_the_captions_are(self):
        result = self.run_script("captions", "talkTalkTa1", "--start", "500", "--end", "600")
        self.assertEqual((result.returncode, result.stderr.strip()),
                         (1, "No captions from 500 to 600 seconds; this video's captions run from 1 to 119 seconds"))

    def test_an_empty_track_is_an_error_not_a_video_without_captions(self):
        result = self.run_script("captions", "emptyTrack1")
        self.assertEqual((result.returncode, result.stderr.strip()),
                         (1, "YouTube sent the en captions without any text; this says nothing about whether the "
                             "video has captions. Try again in a minute"))

    def test_mistakes_are_refused_before_youtube_is_asked(self):
        for arguments, code, message in [
            (["details"], 2, "Give a command and one video"),
            (["details", "talkTalkTa1", "--start", "5"], 2, "details takes no options"),
            (["transcribe", "talkTalkTa1"], 2, "Unknown command: transcribe"),
            (["captions", "talkTalkTa1", "--start", "1m"], 2, "Not a time in seconds: 1m"),
            (["captions", "talkTalkTa1", "--start", "5", "--end", "5"], 1, "Require 0 <= start < end"),
            (["captions", "https://example.com/watch?v=talkTalkTa1"], 1,
             "Not a YouTube video link or ID: https://example.com/watch?v=talkTalkTa1"),
        ]:
            result = self.run_script(*arguments)
            self.assertEqual((result.returncode, result.stderr.splitlines()[0]), (code, message), arguments)
        self.assertEqual(recorded(self.store), [])

    def test_every_request_is_recorded_and_a_good_reply_is_not_kept(self):
        self.run_script("details", "talkTalkTa1")
        self.run_script("captions", "talkTalkTa1", "--start", "60")
        # Each run is a new process, which needs a session first: the first
        # starts one, and the second takes it up from the store.
        first, details, second, video, captions = recorded(self.store)
        self.assertEqual([(line["request"], line["outcome"], line["command"], line["session"]) for line in (first, second)],
                         [("session", "ok", "details", "new"), ("session", "ok", "captions", "kept")])
        self.assertRegex(first["visitor"], r"^[0-9a-f]{8}$")
        self.assertEqual(first["visitor"], second["visitor"])
        self.assertEqual({key: details[key] for key in ("request", "command", "video", "caller", "outcome", "attempt",
                                                        "http_status",
                                                        "status", "reason", "title", "length", "spoken_language",
                                                        "tracks", "captions")},
                         {"request": "video", "command": "details", "video": "talkTalkTa1", "caller": "claude-code",
                          "outcome": "ok", "attempt": 1, "http_status": 200, "status": "OK", "reason": None, "title": "A talk",
                          "length": 125, "spoken_language": "en", "captions": "en",
                          "tracks": [{"language": "en", "kind": "asr", "name": "English (auto-generated)"}]})
        # A command's two requests share its ID; the second gets the caption file.
        self.assertEqual((video["request"], captions["request"]), ("video", "captions"))
        self.assertEqual(video["id"], captions["id"])
        self.assertNotEqual(video["id"], details["id"])
        self.assertEqual({key: captions[key] for key in ("outcome", "track", "http_status", "lines")},
                         {"outcome": "ok", "track": {"language": "en", "kind": "asr"}, "http_status": 200, "lines": 3})
        self.assertRegex(video["id"], r"^\d{8}T\d{6}Z-[0-9a-f]{4}$")
        for line in (details, video, captions):
            self.assertNotIn("reply", line)
            self.assertIsInstance(line["seconds"], (int, float))
        self.assertFalse((self.store / "youtube-replies").exists())

    def test_a_reply_without_the_video_is_recorded_with_its_reason_and_kept_whole(self):
        self.run_script("details", "privateVid1")
        line = recorded(self.store)[-1]
        self.assertEqual({key: line[key] for key in ("request", "outcome", "attempt", "status", "reason", "title", "tracks")},
                         {"request": "video", "outcome": "incomplete", "attempt": 1, "status": "LOGIN_REQUIRED",
                          "reason": "This video is private", "title": None, "tracks": []})
        self.assertNotIn("captions", line)
        reply = Path(line["reply"])
        self.assertEqual(reply.parent, self.store / "youtube-replies")
        self.assertEqual(reply.name, f"{line['id']}_privateVid1_video-1.json")
        self.assertEqual(json.loads(reply.read_text()), CaptionServer.videos["privateVid1"])

    def test_the_session_is_kept_in_the_store_for_every_process(self):
        self.run_script("details", "talkTalkTa1")
        self.run_script("details", "talkTalkTa1")
        sessions = [line for line in recorded(self.store) if line["request"] == "session"]
        self.assertEqual([line["session"] for line in sessions], ["new", "kept"])
        self.assertEqual(len({line["visitor"] for line in sessions}), 1)
        folder = self.store / "youtube-session"
        self.assertEqual(sorted(path.name for path in folder.iterdir()), ["0000beef", "innertube_session_data"])
        self.assertEqual((folder.stat().st_mode & 0o777, (folder / "innertube_session_data").stat().st_mode & 0o777),
                         (0o700, 0o600))

    def test_a_new_player_script_replaces_all_but_the_newest_older_ones(self):
        folder = self.store / "youtube-session"
        folder.mkdir(parents=True)
        others = ["youtubei_oauth_credentials", "notes.txt", "0000BEEF", "123456789"]
        for age, name in enumerate(["00000001", "00000002", "00000003", "00000004", *others]):
            (folder / name).write_text(name)
            os.utime(folder / name, (1_000_000 - age, 1_000_000 - age))
        self.run_script("details", "talkTalkTa1")
        self.assertEqual(sorted(path.name for path in folder.iterdir()),
                         sorted(["0000beef", "00000001", "00000002", "innertube_session_data", *others]))
        # A run that finds its player kept deletes nothing.
        self.run_script("details", "talkTalkTa1")
        self.assertEqual(len(list(folder.iterdir())), 8)

    def test_a_refusal_is_asked_again_after_a_pause_with_the_same_session(self):
        result = self.run_script("details", "refusedOnc1")
        self.assertIn("Title: A talk refused once", result.stdout)
        self.assertEqual(result.stderr.strip(), "YouTube refused to give this video's details (try 1 of 4: Sign in to "
                         "confirm you're not a bot); asking again in 0 seconds")
        session, refusal, answer = recorded(self.store)
        self.assertEqual([(line["request"], line["outcome"], line.get("attempt")) for line in (session, refusal, answer)],
                         [("session", "ok", None), ("video", "incomplete", 1), ("video", "ok", 2)])
        self.assertEqual(Path(refusal["reply"]).name, f"{refusal['id']}_refusedOnc1_video-1.json")

    def test_two_refusals_renew_the_session_and_four_end_in_an_error_that_says_nothing_about_captions(self):
        self.run_script("details", "talkTalkTa1")
        result = self.run_script("details", "signInVide1")
        self.assertEqual(result.returncode, 1)
        self.assertIn("(try 2 of 4: Sign in to confirm you're not a bot); asking again in 0 seconds with a new session",
                      result.stderr)
        lines = recorded(self.store)[2:]
        self.assertEqual([(line["request"], line.get("session"), line.get("attempt"), line["outcome"]) for line in lines],
                         [("session", "kept", None, "ok"), ("video", None, 1, "incomplete"),
                          ("video", None, 2, "incomplete"), ("session", "new", None, "ok"),
                          ("video", None, 3, "incomplete"), ("video", None, 4, "incomplete")])
        kept, renewed = lines[0], lines[3]
        self.assertNotEqual(kept["visitor"], renewed["visitor"])
        self.assertEqual(sorted(Path(line["reply"]).name.split("_")[-1] for line in lines if line["request"] == "video"),
                         ["video-1.json", "video-2.json", "video-3.json", "video-4.json"])
        # The next process takes up the new session.
        self.run_script("details", "talkTalkTa1")
        self.assertEqual((recorded(self.store)[-2]["session"], recorded(self.store)[-2]["visitor"]),
                         ("kept", renewed["visitor"]))

    def test_a_long_running_process_takes_up_a_session_another_process_renewed(self):
        caller = """
const { videoDetails } = await import(process.argv[2]);
const { utimesSync, writeFileSync } = await import('node:fs');
await videoDetails('talkTalkTa1', { caller: 'connector' });
await videoDetails('talkTalkTa1', { caller: 'connector' });
const kept = process.argv[3] + '/youtube-session/innertube_session_data';
writeFileSync(kept, 'a visitor from another process');
utimesSync(kept, new Date(), new Date(Date.now() + 60000));
await videoDetails('talkTalkTa1', { caller: 'connector' });
"""
        subprocess.run(["node", "--input-type=module", "-e", caller, "unused", str(self.folder / SCRIPT.name),
                        str(self.store)], capture_output=True, text=True, check=True, env=in_store(self.store))
        sessions = [line for line in recorded(self.store) if line["request"] == "session"]
        self.assertEqual([line["session"] for line in sessions], ["new", "kept"])
        self.assertNotEqual(sessions[0]["visitor"], sessions[1]["visitor"])

    def test_an_empty_caption_file_is_recorded_and_kept(self):
        self.run_script("captions", "emptyTrack1")
        video, captions = recorded(self.store)[-2:]
        self.assertEqual((video["outcome"], captions["outcome"], captions["bytes"]), ("ok", "incomplete", 0))
        self.assertEqual(Path(captions["reply"]).name, f"{captions['id']}_emptyTrack1_captions.txt")
        self.assertEqual(Path(captions["reply"]).read_text(), "")

    def test_a_store_that_cannot_be_written_does_not_stop_the_captions(self):
        blocked = self.folder / "a file, not a folder"
        blocked.write_text("")
        result = self.run_script("details", "talkTalkTa1", env=in_store(blocked))
        self.assertEqual(result.returncode, 0)
        self.assertIn("Title: A talk", result.stdout)
        self.assertIn(f"This request to YouTube could not be recorded in {blocked}", result.stderr)
        self.assertIn(f"The YouTube session could not be kept in {blocked / 'youtube-session'}", result.stderr)
        result = self.run_script("captions", "talkTalkTa1", env=in_store(blocked))
        self.assertEqual(result.returncode, 0)
        self.assertIn("- Read from YouTube now; not kept\n", result.stdout)
        self.assertIn(f"The captions could not be kept in {blocked / 'video_data/yt-talkTalkTa1/material'}", result.stderr)

    def test_the_caller_is_recorded(self):
        caller = """
const { captions } = await import(process.argv[2]);
await captions('talkTalkTa1', 0, 30, { caller: 'connector' });
"""
        subprocess.run(["node", "--input-type=module", "-e", caller, "unused", str(self.folder / SCRIPT.name)],
                       capture_output=True, text=True, check=True, env=in_store(self.store))
        self.assertEqual({line["caller"] for line in recorded(self.store)}, {"connector"})


class LibraryTests(unittest.TestCase):
    """The script uses the skill's own youtubei.js, never the MCP server's."""

    def test_the_library_is_pinned_exactly_and_the_lock_file_agrees(self):
        package = json.loads((SCRIPT.parent / "package.json").read_text(encoding="utf-8"))
        lock = json.loads((SCRIPT.parent / "package-lock.json").read_text(encoding="utf-8"))
        self.assertEqual(list(package["dependencies"]), ["youtubei.js"])
        version = package["dependencies"]["youtubei.js"]
        self.assertRegex(version, r"^\d+\.\d+\.\d+$")
        self.assertEqual(lock["packages"]["node_modules/youtubei.js"]["version"], version)
        self.assertEqual(lock["packages"][""]["dependencies"], package["dependencies"])

    def test_the_script_does_not_reach_into_the_mcp_server(self):
        self.assertNotIn("mcp-servers", SCRIPT.read_text(encoding="utf-8"))

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_without_its_library_the_script_says_how_to_install_it(self):
        with tempfile.TemporaryDirectory() as directory:
            copy = Path(directory) / SCRIPT.name
            shutil.copy(SCRIPT, copy)
            result = subprocess.run(["node", str(copy), "details", "aaaaaaaaaaa"], capture_output=True, text=True,
                                    env=in_store(Path(directory) / "store"))
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stderr.strip(),
                         f"youtubei.js is not installed for this script; run: npm ci --prefix {directory}")

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_a_session_that_failed_to_start_is_tried_again_on_the_next_call(self):
        fake = """
let starts = 0;
export const Innertube = { async create() {
  starts += 1;
  if (starts === 1) throw new Error('network down');
  return { async getBasicInfo() {
    return { playability_status: { status: 'OK' }, basic_info: { title: `started ${starts} times` } };
  } };
} };
"""
        caller = """
const { videoInfo } = await import(process.argv[2]);
for (let call = 0; call < 2; call += 1) {
  try { console.log((await videoInfo('aaaaaaaaaaa')).basic_info.title); }
  catch (error) { console.log(error.message); }
}
"""
        with tempfile.TemporaryDirectory() as directory:
            library = Path(directory) / "node_modules" / "youtubei.js"
            library.mkdir(parents=True)
            (library / "package.json").write_text('{"name": "youtubei.js", "type": "module", "main": "index.js"}')
            (library / "index.js").write_text(fake)
            copy = Path(directory) / SCRIPT.name
            shutil.copy(SCRIPT, copy)
            store = Path(directory) / "store"
            result = subprocess.run(["node", "--input-type=module", "-e", caller, "unused", str(copy)],
                                    capture_output=True, text=True, check=True, env=in_store(store))
            lines = recorded(store)
        self.assertEqual(result.stdout.splitlines(), ["network down", "started 2 times"])
        self.assertEqual([(line["request"], line["outcome"], line.get("error")) for line in lines],
                         [("session", "error", "network down"), ("session", "ok", None), ("video", "ok", None)])


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class FormatTranscriptTests(unittest.TestCase):
    def test_keeps_every_caption_in_timestamped_paragraphs(self):
        events = [
            {"tStartMs": 1000, "segs": [{"utf8": "[Music]"}]},
            {"tStartMs": 2000, "segs": [{"utf8": "\n"}]},
            {"tStartMs": 61000, "segs": [{"utf8": "first "}, {"utf8": "line\n"}]},
            {"tStartMs": 62000, "segs": [{"utf8": "second line"}]},
            {"segs": [{"utf8": "no timestamp"}]},
        ]
        text = call("formatTranscript", "Title", "abc", "English (auto-generated)", events)
        url = "https://www.youtube.com/watch?v=abc"
        self.assertEqual(
            text,
            f"# Title\n\n- Video: {url}\n- Captions: English (auto-generated), unedited\n\n"
            f"[00:01]({url}&t=1s) [Music] first line\n\n"
            f"[01:02]({url}&t=62s) second line\n",
        )

    def test_shows_a_change_of_speaker_that_the_text_leaves_out(self):
        # Seen in yCGjhALiOv4 at 4:27:21: a second person's words read as part
        # of the first one's sentence.
        events = [
            {"tStartMs": 0, "segs": [{"utf8": "to ye log"}]},
            {"tStartMs": 1000, "segs": [{"utf8": "sir", "isSpeakerChange": 1}, {"utf8": " ek"}]},
            {"tStartMs": 2000, "segs": [{"utf8": "bahut", "isSpeakerChange": 1}, {"utf8": " time se"}]},
        ]
        text = call("formatTranscript", "Title", "abc", "Hindi (auto-generated)", events)
        self.assertIn("to ye log >> sir ek >> bahut time se\n", text)
        self.assertIn("they are added as >>", text)

    def test_does_not_repeat_a_change_of_speaker_the_text_shows(self):
        events = [
            {"tStartMs": 0, "segs": [{"utf8": ">> Yeah.", "isSpeakerChange": 1}]},
            {"tStartMs": 1000, "segs": [{"utf8": "\n", "isSpeakerChange": 1}]},
        ]
        text = call("formatTranscript", "Title", "abc", "English (auto-generated)", events)
        self.assertTrue(text.endswith("&t=0s) >> Yeah.\n"), text)
        self.assertNotIn("added as", text)


if __name__ == "__main__":
    unittest.main()
