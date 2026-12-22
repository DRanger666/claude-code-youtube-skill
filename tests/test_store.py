import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import store

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
DASH = "-abcdefghij"  # a real ID can start with "-"


class StoreTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name) / "store"
        self.enterContext(mock.patch.dict(os.environ, {"YOUTUBE_STORE": str(self.root)}))
        self.enterContext(mock.patch.object(store.shutil, "disk_usage", lambda path: SimpleNamespace(free=10**12)))

    def keep(self, video, sizes={"video.mp4": 3_000_000, "audio.webm": 1_000_000}, **info):
        media = store.media_folder(video)
        media.mkdir(parents=True)
        for name, size in sizes.items():
            (media / name).write_bytes(b"x" * size)
        if info:
            store.update_info(video, **info)
        return media

    def answer(self, video, name, outcome="ok", text="the answer\n", **record):
        folder = store.material_folder(video)
        folder.mkdir(parents=True, exist_ok=True)
        if outcome == "ok":
            (folder / name).write_text(text)
        elif outcome == "incomplete":
            (folder / f"{name}.partial").write_text(text)
        store.write_json(folder / f"{name}{store.RECORD}", {"id": "20261130T101500Z-ab12", "mode": "transcript",
                                                             "start": 0, "end": 60, "model": "google/gemini-4-hydrogen",
                                                             "thinking_level": "medium", "outcome": outcome,
                                                             "usage": {"cost": 0.0123}, **record})

    def run_command(self, *arguments):
        """The script as a command; returns (exit code, stdout, stderr)."""
        process = subprocess.run([sys.executable, "-I", str(SCRIPTS / "store.py"), *arguments], capture_output=True,
                                 text=True, env={**os.environ, "YOUTUBE_STORE": str(self.root)})
        return process.returncode, process.stdout, process.stderr


class IdTests(StoreTest):
    def test_folders_are_named_by_id_with_a_prefix(self):
        self.assertEqual(store.folder(DASH), self.root / "video_data" / f"yt-{DASH}")

    def test_anything_but_an_eleven_character_id_is_refused_before_a_path_is_made(self):
        for bad in ["..", "../../etc/x", "abc", "abcdefghijkl", "abcdefghij/", "abcdefghi.j", "", None]:
            with self.assertRaisesRegex(store.StoreError, "^Not a YouTube video ID"):
                store.folder(bad)

    def test_ids_come_from_usual_links_or_a_bare_id_and_nothing_else(self):
        # The same cases as youtube_video.mjs's videoId, so the two agree.
        cases = json.loads((Path(__file__).resolve().parent / "video_ids.json").read_text(encoding="utf-8"))
        for text, expected in cases:
            self.assertEqual(store.video_id(text), expected, text)


class SettingsTests(StoreTest):
    def test_the_defaults_are_written_for_the_user_to_change(self):
        self.assertEqual(store.settings(), {"max_media_gb": 5, "min_free_gb": 5})
        self.assertEqual(json.loads((self.root / "settings.json").read_text()), {"max_media_gb": 5, "min_free_gb": 5})

    def test_a_changed_value_is_used(self):
        self.root.mkdir(parents=True)
        (self.root / "settings.json").write_text('{"max_media_gb": 20}')
        self.assertEqual(store.settings(), {"max_media_gb": 20, "min_free_gb": 5})


class LayoutFileTests(StoreTest):
    def readme(self):
        return (self.root / "README.md").read_text(encoding="utf-8")

    def test_the_first_lock_makes_the_store_with_its_readme_and_settings(self):
        with store.requests_lock():
            pass
        self.assertEqual(self.readme(), store.LAYOUT.read_text(encoding="utf-8"))
        self.assertEqual(json.loads((self.root / "settings.json").read_text()), store.DEFAULT_SETTINGS)

    def test_a_readme_that_differs_is_rewritten_and_one_that_matches_is_left_alone(self):
        store.settings()
        readme = self.root / "README.md"
        readme.write_text("edited by hand\n")
        store.settings()
        self.assertEqual(self.readme(), store.LAYOUT.read_text(encoding="utf-8"))
        os.utime(readme, ns=(1, 1))
        store.settings()
        self.assertEqual(readme.stat().st_mtime_ns, 1)

    def test_the_layout_file_names_every_file_and_command_the_code_uses(self):
        text = store.LAYOUT.read_text(encoding="utf-8")
        names = ["settings.json", store.requests_file().name, "video_data/", f"{store.PREFIX}VIDEO_ID/", "info.json",
                 "media/", "video.EXT", "audio.EXT", f"{store.MATERIAL}/", f"NAME{store.RECORD}", *(f"NAME{state}" for state in
                 store.STATES), "transcript_START-ENDs_ID.json", "question_START-ENDs_ID.md", "stills_TIMESs_ID.md",
                 "speech_START-ENDs_ID.md", "captions_0-ENDs_ID.md", f"{store.FILES}/",
                 *(f"`{key}` ({value})" for key, value in store.DEFAULT_SETTINGS.items())]
        commands = ["store.py list", "store.py brief -- VIDEO_ID", "store.py show -- VIDEO_ID", "store.py read -- VIDEO_ID NAME",
                    "store.py copy -- VIDEO_ID NAME FILE",
                    "store.py delete -- VIDEO_ID", "store.py delete --video-only -- VIDEO_ID",
                    "store.py delete-answer -- VIDEO_ID NAME"]
        for name in names + commands:
            self.assertIn(name, text)
        # Every command and option the script takes is in that list.
        def usage(*arguments):
            output = io.StringIO()
            with contextlib.redirect_stdout(output), self.assertRaises(SystemExit):
                store.main([*arguments, "--help"])
            return output.getvalue()
        taken = usage().split("{", 1)[1].split("}", 1)[0].split(",")
        self.assertEqual(sorted(taken), sorted({command.split()[1] for command in commands}))
        self.assertIn("--video-only", usage("delete"))
        self.assertIn("--overwrite", usage("copy"))


class SpaceTests(StoreTest):
    def limit(self, gigabytes):
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / "settings.json").write_text(json.dumps({"max_media_gb": gigabytes}))

    def test_a_video_within_the_limits_passes(self):
        self.keep("aaaaaaaaaaa")
        store.check_space("DStYkSO4Cc0", 40e6, 600)

    def test_over_the_limit_the_kept_videos_are_offered_least_recently_used_first(self):
        now = time.time()
        self.keep("aaaaaaaaaaa", title="Old talk", last_used=int(now - 10 * 86400))
        self.keep("bbbbbbbbbbb", title="Today's talk", last_used=int(now - 3600))
        self.keep("ccccccccccc", title="Busy talk", last_used=int(now - 20 * 86400))
        self.keep("DStYkSO4Cc0", {"audio.webm": 1_000_000}, title="The requested one")
        store.material_folder("ccccccccccc").mkdir(parents=True)
        store.write_json(store.material_folder("ccccccccccc") / "q.md.running", {"pid": os.getpid()})
        self.limit(0.01)
        with self.assertRaises(store.StoreError) as raised:
            store.check_space("DStYkSO4Cc0", 120e6, 1800)
        lines = str(raised.exception).splitlines()
        self.assertEqual(lines[0], "Not downloaded: this video (30 min) would add 120 MB to the 12 MB of kept "
                                   f"media, over the 0.01 GB limit in {self.root / 'settings.json'}.")
        self.assertEqual(lines[1], "Kept videos, least recently used first (left out: 1 with a request running):")
        self.assertRegex(lines[2], r"^  aaaaaaaaaaa  'Old talk'  last used \S+ \S+; 4 MB \(audio 1 MB, video 3 MB\); "
                                   r"deleting only the video stream frees 3 MB$")
        self.assertRegex(lines[3], r"^  bbbbbbbbbbb  \"Today's talk\"  last used \S+ \S+ RECENTLY USED; ")
        self.assertEqual(len(lines), 5)
        self.assertEqual(lines[4], "Ask the user which to delete: a video's media, or only its video stream, which "
                                   "keeps the audio (enough for transcripts); answers always stay. Or, only if the "
                                   "user agrees, send this request again allowing it over the limit.")

    def test_the_user_may_allow_a_download_over_the_kept_media_limit(self):
        self.keep("aaaaaaaaaaa")
        self.limit(0.001)
        store.check_space("DStYkSO4Cc0", 40e6, 600, allow_over_limit=True)

    def test_free_disk_space_is_never_passed(self):
        with mock.patch.object(store.shutil, "disk_usage", lambda path: SimpleNamespace(free=6_000_000_000)), \
                self.assertRaisesRegex(store.StoreError, r"^Not downloaded: this video \(200 min, about 1,800 MB, "
                                       r"estimated from its length\) would leave 4,200 MB free on the disk, under "
                                       r"the 5 GB minimum in \S+settings.json\. Free disk space, or delete kept media "
                                       r"of other videos\.$"):
            store.check_space("DStYkSO4Cc0", store.length_estimate(12000), 12000, estimated=True,
                              allow_over_limit=True)


class ListingTests(StoreTest):
    def test_one_video_shows_its_media_and_every_answer_with_its_settings(self):
        self.keep("DStYkSO4Cc0", title="A talk", channel="A channel", duration=600, last_used=int(time.time()))
        self.answer("DStYkSO4Cc0", "transcript_0-60s_20261130T101500Z-ab12.json", prompt_version="v3")
        self.answer("DStYkSO4Cc0", "transcript_60-120s_20261129T101500Z-cd34.json",
                    prompt_version="before v3")
        self.answer("DStYkSO4Cc0", "question_0-60s_x.md", outcome="incomplete", mode="prompt", prompt="Who speaks?")
        self.answer("DStYkSO4Cc0", "stills_5-6s_y.md", outcome="failed", mode="stills", stills={"asked": [5, 6]},
                    error="Gemini overloaded")
        lines = store.show("DStYkSO4Cc0").splitlines()
        self.assertEqual(lines[0], "DStYkSO4Cc0  'A talk'  by A channel, 10 min")
        self.assertRegex(lines[2], r"^Media: 4 MB \(audio 1 MB, video 3 MB\); last used \d{4}-")
        self.assertEqual(lines[4], "Answers (4):")
        self.assertIn("question_0-60s_x.md  [partial]  prompt 0-60s;", lines[5])
        self.assertIn("prompt: Who speaks?", lines[5])
        self.assertIn("stills_5-6s_y.md  [failed]  stills at 5s, 6s;", lines[6])
        self.assertIn("error: Gemini overloaded", lines[6])
        self.assertIn("transcript_0-60s_20261130T101500Z-ab12.json  [ok]  transcript 0-60s; "
                      "google/gemini-4-hydrogen; thinking medium; made 20261130; cost $0.0123; marks doubt in its text", lines[7])
        self.assertIn("; does not mark doubt reliably", lines[8])

    def test_a_finished_request_shows_how_it_ended_as_its_summary_line_does(self):
        import gemini_video
        usage = {"prompt_tokens": 3084, "completion_tokens": 1981, "total_tokens": 5065, "cost": 0.019518,
                 "prompt_tokens_details": {"audio_tokens": 1807, "video_tokens": 0},
                 "completion_tokens_details": {"reasoning_tokens": 1346}}
        self.answer("DStYkSO4Cc0", "transcript_120-180s_x.json", seconds=13.5, finish_reason="STOP", usage=usage)
        outcome = ("finish STOP; tokens: input 3084 (audio 1807), thinking 1346, answer 635, total 5065; "
                   "cost $0.0195")
        self.assertIn(f"; made 20261130; took 13.5s; {outcome}", store.show("DStYkSO4Cc0").splitlines()[-1])
        record = {"id": "x", "outcome": "ok", "seconds": 13.5, "model": "m", "thinking_level": "medium",
                  "max_output_tokens": None, "finish_reason": "STOP", "usage": usage}
        self.assertTrue(gemini_video.summary_line(record).endswith(f"; {outcome}"))

    def test_an_imported_record_shows_only_what_it_has(self):
        google_usage = {"promptTokenCount": 4787, "candidatesTokenCount": 1329, "thoughtsTokenCount": 1841}
        self.answer("DStYkSO4Cc0", "transcript_0-60s_x.json", finish_reason="STOP", usage=google_usage)
        self.answer("DStYkSO4Cc0", "transcript_60-120s_y.json", usage={})
        lines = store.show("DStYkSO4Cc0").splitlines()
        self.assertIn("; made 20261130; finish STOP; ", lines[-2])
        self.assertIn("; made 20261130; does not", lines[-1])

    def test_answers_are_listed_by_kind_then_by_time_in_the_video(self):
        for name in ("transcript_1110-1230s_a.json", "transcript_120-240s_b.json", "stills_12.5s_c.md",
                     "question_0-60s_d.md", "transcript_120-180s_e.json", "stills_2-3s_f.md"):
            self.answer("DStYkSO4Cc0", name)
        self.assertEqual([name for name, _, _ in store.answers("DStYkSO4Cc0")],
                         ["question_0-60s_d.md", "stills_2-3s_f.md", "stills_12.5s_c.md", "transcript_120-180s_e.json",
                          "transcript_120-240s_b.json", "transcript_1110-1230s_a.json"])

    def test_a_running_request_shows_as_running_and_a_dead_ones_marker_does_not(self):
        folder = store.material_folder("DStYkSO4Cc0")
        folder.mkdir(parents=True)
        store.write_json(folder / "live.md.running", {"pid": os.getpid()})
        store.write_json(folder / "dead.md.running", {"pid": 2**22 + 12345})
        self.assertEqual(list(store.running("DStYkSO4Cc0")), ["live.md"])
        self.assertEqual([(name, state) for name, _, state in store.answers("DStYkSO4Cc0")],
                         [("dead.md", "no record"), ("live.md", "running")])

    def test_all_videos_most_recently_used_first_with_the_total(self):
        self.assertEqual(store.list_videos(), f"0 videos; kept media 0 MB of the 5 GB limit, in {self.root}")
        self.keep("aaaaaaaaaaa", title="Old", last_used=100)
        self.keep(DASH, {"audio.webm": 2_000_000}, title="New", last_used=200)
        self.answer(DASH, "a.json")
        lines = store.list_videos().splitlines()
        self.assertTrue(lines[0].startswith(f"{DASH}  'New'; 1 answer; media 2 MB (audio 2 MB); last used"))
        self.assertTrue(lines[1].startswith("aaaaaaaaaaa  'Old'; 0 answers; media 4 MB"))
        self.assertEqual(lines[2], f"2 videos; kept media 6 MB of the 5 GB limit, in {self.root}")


class BriefTests(StoreTest):
    """The one-line first look at a video, before any Gemini request."""

    def test_answers_by_kind_with_spans_states_and_media(self):
        self.keep("DStYkSO4Cc0")
        self.answer("DStYkSO4Cc0", "transcript_60-120s_a.json")
        self.answer("DStYkSO4Cc0", "transcript_0-60s_b.json", outcome="incomplete")
        self.answer("DStYkSO4Cc0", "stills_30-900s_c.md")
        self.answer("DStYkSO4Cc0", "question_5-6s_d.md", outcome="failed")
        self.assertEqual(store.brief("DStYkSO4Cc0"),
                         "In the store: 4 answers (question 5-6s (failed); stills 30-900s; "
                         "transcript 0-60s (partial), 60-120s); media 4 MB (audio 1 MB, video 3 MB).")

    def test_media_without_answers_and_answers_without_media(self):
        self.keep("DStYkSO4Cc0")
        self.assertEqual(store.brief("DStYkSO4Cc0"),
                         "In the store with no answers; media 4 MB (audio 1 MB, video 3 MB).")
        self.answer("aaaaaaaaaaa", "transcript_0-60s_a.json")
        self.assertEqual(store.brief("aaaaaaaaaaa"), "In the store: 1 answer (transcript 0-60s); media no media kept.")

    def test_nothing_saved_names_a_stored_id_that_differs_only_in_case(self):
        self.assertEqual(store.brief("aaaaaaaaaaa"), "Nothing saved: aaaaaaaaaaa is not in the store.")
        self.assertFalse(store.folder("aaaaaaaaaaa").exists())
        self.answer("cqCbW4G-f2E", "a.json")
        self.assertIn("it has cqCbW4G-f2E, which differs only in case", store.brief("cqcbw4g-f2e"))

    def test_the_command(self):
        self.answer(DASH, "transcript_0-60s_a.json")
        self.assertEqual(self.run_command("brief", "--", DASH)[:2],
                         (0, "In the store: 1 answer (transcript 0-60s); media no media kept.\n"))


class DeleteTests(StoreTest):
    def test_deleting_a_video_removes_its_media_and_keeps_its_answers(self):
        self.keep("aaaaaaaaaaa")
        self.answer("aaaaaaaaaaa", "a.json")
        self.assertEqual(store.delete_media("aaaaaaaaaaa"), "Deleted the media of aaaaaaaaaaa, 4 MB; its answers are kept")
        self.assertFalse(store.media_folder("aaaaaaaaaaa").exists())
        self.assertTrue((store.material_folder("aaaaaaaaaaa") / "a.json").exists())

    def test_the_video_stream_alone_can_be_deleted_keeping_the_audio(self):
        media = self.keep("aaaaaaaaaaa")
        self.assertEqual(store.delete_media("aaaaaaaaaaa", video_only=True),
                         "Deleted the video stream of aaaaaaaaaaa, 3 MB; its audio and answers are kept")
        self.assertEqual([path.name for path in media.iterdir()], ["audio.webm"])
        with self.assertRaisesRegex(store.StoreError, "^No kept video stream for aaaaaaaaaaa$"):
            store.delete_media("aaaaaaaaaaa", video_only=True)

    def test_media_are_not_deleted_while_a_request_on_the_video_runs(self):
        self.keep("aaaaaaaaaaa")
        store.material_folder("aaaaaaaaaaa").mkdir(parents=True)
        store.write_json(store.material_folder("aaaaaaaaaaa") / "q.md.running", {"pid": os.getpid()})
        with self.assertRaisesRegex(store.StoreError, "is running"):
            store.delete_media("aaaaaaaaaaa")
        self.assertTrue(store.media_folder("aaaaaaaaaaa").exists())

    def test_an_answer_is_deleted_with_its_record_only_when_asked(self):
        self.answer("aaaaaaaaaaa", "a.json")
        self.answer("aaaaaaaaaaa", "b.json")
        self.assertEqual(store.delete_answer("aaaaaaaaaaa", "a.json"), "Deleted the answer a.json of aaaaaaaaaaa")
        self.assertEqual(sorted(path.name for path in store.material_folder("aaaaaaaaaaa").iterdir()),
                         ["b.json", "b.json.record.json"])
        with self.assertRaisesRegex(store.StoreError, "^aaaaaaaaaaa has no answer named a.json; it has, closest first: b.json[.] "):
            store.delete_answer("aaaaaaaaaaa", "a.json")

    def test_an_answer_its_record_and_its_reply_are_read_by_name(self):
        self.answer("aaaaaaaaaaa", "speech_0-60s_A.md", text="[00:00.040] S0: words\n")
        (store.material_folder("aaaaaaaaaaa") / f"speech_0-60s_A.md{store.REPLY}").write_text('{"words": []}')
        self.assertEqual(store.read("aaaaaaaaaaa", "speech_0-60s_A.md"), "[00:00.040] S0: words\n")
        self.assertEqual(json.loads(store.read("aaaaaaaaaaa", f"speech_0-60s_A.md{store.RECORD}"))["outcome"], "ok")
        self.assertEqual(store.read("aaaaaaaaaaa", f"speech_0-60s_A.md{store.REPLY}"), '{"words": []}')

    def test_names_outside_the_videos_answers_are_refused(self):
        self.answer("aaaaaaaaaaa", "a.json")
        for name in ["../info.json", "../../../settings.json", ".a.json.tmp", ""]:
            with self.assertRaisesRegex(store.StoreError, "^Not an answer name"):
                store.read("aaaaaaaaaaa", name)


class SpanTests(StoreTest):
    """read with start and/or end: only the part of a timed answer or reply in that span."""

    def put(self, name, text):
        folder = store.material_folder("aaaaaaaaaaa")
        folder.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(text)

    def test_transcript_lines_that_meet_the_span_are_kept_with_the_header(self):
        self.put("speech_0-3700s_A.md", "# Transcript\n\nNotes.\n\n[00:00.000] S0: one\n[00:50.000] S1: two\n"
                                        "[01:10.500] S0: three\n[61:00.000] S1: four\n")
        self.assertEqual(store.read("aaaaaaaaaaa", "speech_0-3700s_A.md", 55, 70),
                         "# Transcript\n\nNotes.\n\nOnly the lines from 55 s to 70 s.\n\n[00:50.000] S1: two\n")
        self.assertTrue(store.read("aaaaaaaaaaa", "speech_0-3700s_A.md", 3660).endswith("[61:00.000] S1: four\n"))
        # The last line runs to the end the name gives, 3700 s, and no further.
        self.assertTrue(store.read("aaaaaaaaaaa", "speech_0-3700s_A.md", 3699, 3750).endswith("[61:00.000] S1: four\n"))
        self.assertIn("No lines from 3700 s to 3800 s.", store.read("aaaaaaaaaaa", "speech_0-3700s_A.md", 3700, 3800))

    def test_captions_paragraphs_run_until_the_next_one(self):
        self.put("captions_0-200s_A.md", "# Title\n\n[00:00](u&t=0s) first\n\n[01:03](u&t=63s) second\n")
        self.assertEqual(store.read("aaaaaaaaaaa", "captions_0-200s_A.md", 60, 62),
                         "# Title\n\nOnly the lines from 60 s to 62 s.\n\n[00:00](u&t=0s) first\n\n")

    def test_a_speech_reply_keeps_the_words_in_the_span_and_its_segments_without_their_text(self):
        reply = {"text": "all", "language": "bn", "duration": 100.0, "usage": {"seconds": 100},
                 "segments": [{"id": 0, "start": 0.0, "end": 90.0, "text": "a long turn", "speaker": 0}],
                 "words": [{"word": "a", "start": 1.0, "end": 1.5, "speaker": 0},
                           {"word": "b", "start": 10.0, "end": 10.4, "speaker": 0}]}
        self.put(f"speech_0-100s_A.md{store.REPLY}", json.dumps(reply))
        part = json.loads(store.read("aaaaaaaaaaa", f"speech_0-100s_A.md{store.REPLY}", 9, 12))
        self.assertEqual(part, {"span": {"start": 9, "end": 12}, "language": "bn", "duration": 100.0,
                                "segments": [{"id": 0, "start": 0.0, "end": 90.0, "speaker": 0}],
                                "words": [{"word": "b", "start": 10.0, "end": 10.4, "speaker": 0}]})

    def test_a_captions_reply_keeps_the_events_that_meet_the_span(self):
        reply = {"wireMagic": "pb3", "events": [{"tStartMs": 0, "dDurationMs": 5000, "segs": [{"utf8": "a"}]},
                                               {"tStartMs": 60000, "dDurationMs": 4000, "segs": [{"utf8": "b"}]}]}
        self.put(f"captions_0-100s_A.md{store.REPLY}", json.dumps(reply))
        part = json.loads(store.read("aaaaaaaaaaa", f"captions_0-100s_A.md{store.REPLY}", 61, None))
        self.assertEqual(part, {"span": {"start": 61, "end": None}, "wireMagic": "pb3",
                                "events": [{"tStartMs": 60000, "dDurationMs": 4000, "segs": [{"utf8": "b"}]}]})

    def test_a_gemini_transcript_keeps_its_segments_in_the_span(self):
        answer = {"clip_start_timestamp": "00:00.000", "segments": [
            {"start_timestamp": "00:01.000", "end_timestamp": "00:04.000", "text": "a"},
            {"start_timestamp": "00:20.000", "end_timestamp": "00:24.500", "text": "b"}]}
        self.put("transcript_0-60s_A.json", json.dumps(answer))
        part = json.loads(store.read("aaaaaaaaaaa", "transcript_0-60s_A.json", 24, 30))
        self.assertEqual([segment["text"] for segment in part["segments"]], ["b"])
        self.assertEqual(part["clip_start_timestamp"], "00:00.000")
        self.put("transcript_0-60s_B.json.partial", '{"segments": [{"start_timestamp": "00:01.0')
        with self.assertRaisesRegex(store.StoreError, "not whole JSON .* read it whole$"):
            store.read("aaaaaaaaaaa", "transcript_0-60s_B.json.partial", 0, 10)

    def test_answers_without_times_records_and_bad_spans_are_refused(self):
        self.put("question_0-60s_A.md", "An answer.")
        self.put(f"question_0-60s_A.md{store.RECORD}", "{}")
        with self.assertRaisesRegex(store.StoreError, "has no times to read a span by; read it whole$"):
            store.read("aaaaaaaaaaa", "question_0-60s_A.md", 0, 10)
        with self.assertRaisesRegex(store.StoreError, "is a record, which has no times"):
            store.read("aaaaaaaaaaa", f"question_0-60s_A.md{store.RECORD}", 0, 10)
        with self.assertRaisesRegex(store.StoreError, "^end must be after start"):
            store.read("aaaaaaaaaaa", "question_0-60s_A.md", 9, 3)
        self.assertEqual(store.read("aaaaaaaaaaa", "question_0-60s_A.md"), "An answer.")


class CopyTests(StoreTest):
    def test_an_answer_is_copied_out_of_the_store_and_the_store_keeps_its_own(self):
        self.answer("aaaaaaaaaaa", "speech_0-60s_x.md", text="a transcript\n")
        target = self.root.parent / "files" / "Talks" / "talk.md"
        self.assertEqual(store.copy("aaaaaaaaaaa", "speech_0-60s_x.md", target),
                         f"Copied speech_0-60s_x.md of aaaaaaaaaaa to {target}")
        self.assertEqual(target.read_text(), "a transcript\n")
        self.assertTrue((store.material_folder("aaaaaaaaaaa") / "speech_0-60s_x.md").exists())

    def test_a_copy_never_replaces_a_file_unless_asked_and_never_goes_into_the_store(self):
        self.answer("aaaaaaaaaaa", "a.md", text="new\n")
        target = self.root.parent / "a.md"
        target.write_text("old\n")
        with self.assertRaisesRegex(store.StoreError, "already exists; give --overwrite to replace it$"):
            store.copy("aaaaaaaaaaa", "a.md", target)
        self.assertEqual(target.read_text(), "old\n")
        store.copy("aaaaaaaaaaa", "a.md", target, overwrite=True)
        self.assertEqual(target.read_text(), "new\n")
        with self.assertRaisesRegex(store.StoreError, "is inside the store but not in its files/ folder; copy an answer "
                                                      "into .*/files or outside the store$"):
            store.copy("aaaaaaaaaaa", "a.md", self.root / "elsewhere.md")
        store.copy("aaaaaaaaaaa", "a.md", store.files_folder() / "Talks" / "a.md")
        self.assertEqual((store.files_folder() / "Talks" / "a.md").read_text(), "new\n")
        with self.assertRaisesRegex(store.StoreError, "^aaaaaaaaaaa has no answer named b.md; it has, closest first: a.md[.] "):
            store.copy("aaaaaaaaaaa", "b.md", self.root.parent / "b.md")

    def test_the_copy_command(self):
        self.answer("aaaaaaaaaaa", "a.md")
        target = self.root.parent / "a.md"
        code, out, _ = self.run_command("copy", "--", "aaaaaaaaaaa", "a.md", str(target))
        self.assertEqual((code, out), (0, f"Copied a.md of aaaaaaaaaaa to {target}\n"))
        code, _, err = self.run_command("copy", "--overwrite", "--", "aaaaaaaaaaa", "a.md", str(target))
        self.assertEqual((code, err), (0, ""))


class CaptionsListingTests(StoreTest):
    def test_kept_captions_are_listed_as_youtubes_free_track(self):
        name = "captions_0-125s_20261207T010000Z-ab12.md"
        self.answer("aaaaaaaaaaa", name, mode="captions", start=0, end=125, fetched="2026-12-07T01:00:00Z",
                    track={"language": "bn", "kind": "asr", "name": "Bengali (auto-generated)"})
        line = store.show("aaaaaaaaaaa").splitlines()[-1]
        self.assertEqual(line, f"  {name}  [ok]  captions 0-125s; YouTube's Bengali (auto-generated) (asr); "
                         "read from YouTube 2026-12-07T01:00:00Z; free")
        self.assertIn("captions 0-125s", store.brief("aaaaaaaaaaa"))


class NotStoredTests(StoreTest):
    """A video the store has nothing for is named as such, by every command,
    with a stored ID that differs only in case when there is one."""

    def test_show_says_nothing_is_kept_for_it_and_makes_no_folder(self):
        self.assertEqual(store.show("aaaaaaaaaaa"), "aaaaaaaaaaa is not in the store: no media or answers are kept for it.")
        self.assertFalse(store.folder("aaaaaaaaaaa").exists())

    def test_reading_or_deleting_is_refused_as_not_in_the_store(self):
        for action in [lambda: store.read("aaaaaaaaaaa", "a.json"), lambda: store.delete_answer("aaaaaaaaaaa", "a.json"),
                       lambda: store.delete_media("aaaaaaaaaaa"), lambda: store.delete_media("aaaaaaaaaaa", video_only=True)]:
            with self.assertRaisesRegex(store.StoreError, "^aaaaaaaaaaa is not in the store$"):
                action()

    def test_a_stored_id_that_differs_only_in_case_is_named(self):
        self.answer("cqCbW4G-f2E", "a.json")
        hint = ("cqcbw4g-f2e is not in the store; it has cqCbW4G-f2E, which differs only in case "
                "(YouTube IDs that differ in case are different videos)")
        self.assertEqual(store.show("cqcbw4g-f2e"), f"{hint}: no media or answers are kept for it.")
        with self.assertRaisesRegex(store.StoreError, f"^{hint.replace('(', '[(]').replace(')', '[)]')}$"):
            store.read("cqcbw4g-f2e", "a.json")

    def test_a_stored_video_without_the_answer_says_so(self):
        self.answer("aaaaaaaaaaa", "a.json")
        with self.assertRaisesRegex(store.StoreError, "^aaaaaaaaaaa has no answer named b.json; it has, closest first: a.json[.] "):
            store.read("aaaaaaaaaaa", "b.json")

    def test_a_name_without_its_ending_is_answered_with_the_closest_name_first(self):
        folder = store.material_folder("aaaaaaaaaaa")
        for name in ("captions_0-900s_20261222T081948Z-ca53.md", "speech_0-60s_20261222T082233Z-8d3c.md",
                     "speech_60-90s_20261205T124243Z-ea62.md"):
            self.answer("aaaaaaaaaaa", name)
        store.write_json(folder / "question_0-60s_20261201T000000Z-0000.md.running", {"pid": os.getpid()})
        for ending in (".record.json", ".reply.json", ""):
            with self.subTest(ending=ending), self.assertRaises(store.StoreError) as refused:
                store.read("aaaaaaaaaaa", f"speech_0-60s_20261222T082233Z-8d3c{ending}")
            said = str(refused.exception)
            self.assertTrue(said.startswith(f"aaaaaaaaaaa has no answer named speech_0-60s_20261222T082233Z-8d3c{ending}; "
                                            "it has, closest first: speech_0-60s_20261222T082233Z-8d3c.md, "), said)
            self.assertTrue(said.endswith(". Give the whole name, ending included; its record or whole reply is that "
                                          "name followed by .record.json or .reply.json"), said)
            self.assertIn("question_0-60s_20261201T000000Z-0000.md [running]", said)
            self.assertIn("captions_0-900s_20261222T081948Z-ca53.md", said)

    def test_a_stored_video_without_any_answer_says_so(self):
        store.material_folder("aaaaaaaaaaa").mkdir(parents=True)
        with self.assertRaisesRegex(store.StoreError, "^aaaaaaaaaaa has no answer named a.md; it has no saved answers$"):
            store.read("aaaaaaaaaaa", "a.md")

    def test_the_commands_say_so_too(self):
        self.assertEqual(self.run_command("show", "--", "aaaaaaaaaaa")[:2],
                         (0, "aaaaaaaaaaa is not in the store: no media or answers are kept for it.\n"))
        self.assertEqual(self.run_command("read", "--", "aaaaaaaaaaa", "a.json"),
                         (1, "", "aaaaaaaaaaa is not in the store\n"))


class CommandTests(StoreTest):
    def test_an_id_starting_with_a_dash_works_after_double_dash(self):
        self.keep(DASH)
        self.answer(DASH, "a.json", text="hello\n")
        self.assertEqual(self.run_command("read", "--", DASH, "a.json"), (0, "hello\n", ""))
        code, out, _ = self.run_command("show", "--", DASH)
        self.assertEqual(code, 0)
        self.assertIn("a.json  [ok]", out)
        self.assertEqual(self.run_command("delete", "--video-only", "--", DASH)[:2],
                         (0, f"Deleted the video stream of {DASH}, 3 MB; its audio and answers are kept\n"))
        self.assertEqual(self.run_command("delete", "--", f"https://youtu.be/{DASH}")[:2],
                         (0, f"Deleted the media of {DASH}, 1 MB; its answers are kept\n"))

    def test_errors_go_to_stderr_with_a_failing_exit(self):
        self.answer("aaaaaaaaaaa", "a.json")
        code, out, err = self.run_command("delete", "--", "aaaaaaaaaaa")
        self.assertEqual((code, out, err), (1, "", "No kept media for aaaaaaaaaaa\n"))
        self.assertEqual(self.run_command("show", "--", "no-video")[2], "Not a YouTube video link or ID: no-video\n")


if __name__ == "__main__":
    unittest.main()
