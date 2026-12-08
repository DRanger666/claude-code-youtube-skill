import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import store
import transcribe

VIDEO = "cqCbW4G-f2E"


def reply(segments, words=(), language="bn"):
    return {"text": " ".join(segment["text"] for segment in segments), "language": language, "duration": 120.0,
            "segments": list(segments), "words": list(words), "usage": {"seconds": 120, "cost": 0.0033}}


class RequestTests(unittest.TestCase):
    def test_the_request_asks_for_segments_words_and_speakers_from_azure_only(self):
        body = transcribe.build_request(b"mp3")
        self.assertEqual(body["model"], "microsoft/mai-transcribe-2.5")
        self.assertEqual(body["input_audio"], {"data": "bXAz", "format": "mp3"})
        self.assertEqual(body["response_format"], "verbose_json")
        self.assertEqual(body["timestamp_granularities"], ["segment", "word"])
        self.assertEqual(body["provider"]["only"], ["azure"])
        self.assertFalse(body["provider"]["allow_fallbacks"])
        self.assertTrue(body["provider"]["options"]["azure"]["diarization"]["enabled"])


class PostTests(unittest.TestCase):
    """post() against a stand-in for urllib's reply, with OpenRouter's header."""

    def test_the_generation_id_comes_from_the_header_of_a_reply_and_of_a_refusal(self):
        import email.message
        import io
        import urllib.error

        headers = email.message.Message()
        headers["x-generation-id"] = "gen-42"  # header names are case-insensitive

        class Reply(io.BytesIO):
            status = 200

        reply_body = Reply(json.dumps({"text": "x", "segments": []}).encode())
        reply_body.headers = headers
        with mock.patch.object(transcribe.urllib.request, "urlopen", return_value=reply_body):
            self.assertEqual(transcribe.post("key", {}), (200, {"text": "x", "segments": []}, "gen-42"))

        refusal = urllib.error.HTTPError(transcribe.ENDPOINT, 403, "Forbidden", headers,
                                         io.BytesIO(b'{"error": {"message": "no"}}'))
        with mock.patch.object(transcribe.urllib.request, "urlopen", side_effect=refusal):
            self.assertEqual(transcribe.post("key", {}), (403, {"error": {"message": "no"}}, "gen-42"))

    def test_no_header_gives_no_generation_id(self):
        import email.message
        import io

        class Reply(io.BytesIO):
            status = 200

        reply_body = Reply(b'{"segments": []}')
        reply_body.headers = email.message.Message()
        with mock.patch.object(transcribe.urllib.request, "urlopen", return_value=reply_body):
            self.assertIsNone(transcribe.post("key", {})[2])


class CallTests(unittest.TestCase):
    def call(self, *replies):
        replies = list(replies)
        attempts, lines = [], []
        result = transcribe.call("key", {}, attempts, send=lambda key, body: (*replies.pop(0), None)[:3],
                                 sleep=lambda seconds: None, now=lambda: 0.0, log=lines.append)
        return result, attempts, lines

    def test_a_reply_with_segments_is_returned(self):
        good = reply([{"start": 0, "end": 1, "text": "x", "speaker": 0}])
        result, attempts, _ = self.call((200, good))
        self.assertIs(result, good)
        self.assertEqual(attempts, [{"status": 200, "seconds": 0.0}])

    def test_each_attempt_keeps_its_generation_id(self):
        good = reply([{"start": 0, "end": 1, "text": "x", "speaker": 0}])
        busy = {"error": {"message": "busy", "code": 503}}
        _, attempts, _ = self.call((503, busy, "gen-1"), (200, good, "gen-2"))
        self.assertEqual([attempt.get("response_id") for attempt in attempts], ["gen-1", "gen-2"])

    def test_an_overload_is_retried_and_its_reply_kept(self):
        busy = {"error": {"message": "busy", "code": 503}}
        good = reply([])
        result, attempts, lines = self.call((503, busy), (200, good))
        self.assertIs(result, good)
        self.assertEqual(attempts[0]["reply"], busy)
        self.assertEqual(len(lines), 2)

    def test_a_reply_without_segments_counts_as_a_provider_failure(self):
        with self.assertRaises(transcribe.TranscribeError):
            self.call(*[(200, {"text": "x"})] * (transcribe.RETRIES + 1))

    def test_a_refusal_is_not_retried_and_gives_openrouter_s_details(self):
        refused = {"error": {"code": 403, "message": "prohibited", "metadata": {"provider_name": None}}}
        with self.assertRaises(transcribe.TranscribeError) as caught:
            self.call((403, refused))
        self.assertIn("(403): prohibited", str(caught.exception))
        self.assertIn('"provider_name": null', str(caught.exception))


class ShiftTests(unittest.TestCase):
    def test_segment_and_word_times_move_to_the_video_s(self):
        original = reply([{"start": 0.04, "end": 4.62, "text": "a", "speaker": 0}],
                         [{"word": "a", "start": 0.04, "end": 0.24, "speaker": 0}])
        moved = transcribe.shift_reply(original, 600)
        self.assertEqual((moved["segments"][0]["start"], moved["segments"][0]["end"]), (600.04, 604.62))
        self.assertEqual((moved["words"][0]["start"], moved["words"][0]["end"]), (600.04, 600.24))
        self.assertEqual(original["segments"][0]["start"], 0.04)


class ReadableTests(unittest.TestCase):
    def test_lines_give_video_time_and_speaker_and_the_header_says_doubt_is_not_marked(self):
        text = transcribe.readable(reply([{"start": 0.04, "end": 4.6, "text": " আপনি তো ", "speaker": 0},
                                          {"start": 64.9, "end": 65.0, "text": "জি।", "speaker": 1}]),
                                   VIDEO, 0, 120, transcribe.MODEL)
        self.assertIn("2 heard: S0, S1", text)
        self.assertIn("does not mark doubt", text)
        self.assertIn("Language detected: bn", text)
        self.assertTrue(text.endswith("[00:00.040] S0: আপনি তো\n[01:04.900] S1: জি।"))

    def test_a_long_segment_is_split_at_sentence_ends_by_its_words(self):
        words = [{"word": f"w{n}" + ("।" if n % 10 == 9 else ""), "start": n * 2.0, "end": n * 2.0 + 1,
                  "speaker": 3} for n in range(30)]
        segment = {"start": 0.0, "end": 59.0, "text": "whole", "speaker": 3}
        lines = transcribe.segment_lines(segment, words)
        self.assertEqual([start for start, _ in lines], [0.0, 20.0, 40.0])
        self.assertTrue(lines[0][1].startswith("w0 w1") and lines[0][1].endswith("w9।"))

    def test_a_long_segment_without_words_stays_whole(self):
        segment = {"start": 0.0, "end": 59.0, "text": "whole", "speaker": 3}
        self.assertEqual(transcribe.segment_lines(segment, []), [(0.0, "whole")])

    def test_another_speaker_s_words_are_not_taken_into_a_segment(self):
        words = [{"word": "mine.", "start": 1.0, "end": 2.0, "speaker": 0},
                 {"word": "theirs.", "start": 20.0, "end": 21.0, "speaker": 1}]
        segment = {"start": 0.0, "end": 40.0, "text": "mine.", "speaker": 0}
        self.assertEqual(transcribe.segment_lines(segment, words), [(1.0, "mine.")])


class StoreTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.enterContext(mock.patch.dict(os.environ, {"YOUTUBE_STORE": str(Path(directory.name) / "store")}))

    def save(self, name):
        folder = store.material_folder(VIDEO)
        folder.mkdir(parents=True)
        (folder / name).write_text("# Transcript\n")
        (folder / f"{name}{store.REPLY}").write_text("{}\n")
        store.write_json(folder / f"{name}{store.RECORD}", {
            "id": "20261205T000000Z-abcd", "mode": "speech", "start": 0, "end": 120,
            "model": transcribe.MODEL, "outcome": "ok", "seconds": 5.4, "usage": {"seconds": 120, "cost": 0.0034}})
        return folder

    def test_an_answer_with_its_reply_is_listed_once_without_a_thinking_level(self):
        self.save("speech_0-120s_20261205T000000Z-abcd.md")
        found = store.answers(VIDEO)
        self.assertEqual([(name, state) for name, _, state in found], [("speech_0-120s_20261205T000000Z-abcd.md", "ok")])
        line = store.answer_line(*found[0])
        self.assertIn("speech 0-120s; microsoft/mai-transcribe-2.5; made 20261205", line)
        self.assertNotIn("thinking", line)
        self.assertIn("cost $0.0034", line)
        self.assertIn("speech 0-120s", store.brief(VIDEO))

    def test_deleting_the_answer_deletes_its_reply(self):
        folder = self.save("speech_0-120s_20261205T000000Z-abcd.md")
        store.delete_answer(VIDEO, "speech_0-120s_20261205T000000Z-abcd.md")
        self.assertEqual(list(folder.iterdir()), [])


class EndToEndTests(StoreTests):
    def test_a_request_saves_the_answer_reply_and_records_in_video_time(self):
        good = reply([{"start": 0.5, "end": 2.0, "text": "জি।", "speaker": 0}],
                      [{"word": "জি।", "start": 0.5, "end": 2.0, "speaker": 0}])
        argv = ["transcribe.py", "--video-url", VIDEO, "--start", "600", "--end", "720"]
        with mock.patch.object(sys, "argv", argv), \
                mock.patch.object(transcribe.gemini_video, "load_key", return_value="key"), \
                mock.patch.object(transcribe.media, "fetch", return_value=(None, Path("audio.webm"))), \
                mock.patch.object(transcribe.media, "duration", return_value=2732.0), \
                mock.patch.object(transcribe.media, "cut_audio", return_value=b"mp3") as cut, \
                mock.patch.object(transcribe, "post", return_value=(200, good, "gen-abc")), \
                mock.patch.object(transcribe.gemini_video, "log_to_stderr"), \
                mock.patch("builtins.print"):
            transcribe.main()
        cut.assert_called_once_with(Path("audio.webm"), 600, 720)
        folder = store.material_folder(VIDEO)
        names = sorted(path.name for path in folder.iterdir())
        self.assertEqual(len(names), 3)
        answer = next(name for name in names if name.endswith(".md"))
        self.assertTrue(answer.startswith("speech_600-720s_"))
        self.assertIn("[10:00.500] S0: জি।", (folder / answer).read_text())
        self.assertEqual(json.loads((folder / f"{answer}{store.REPLY}").read_text())["words"][0]["start"], 600.5)
        record = json.loads((folder / f"{answer}{store.RECORD}").read_text())
        self.assertEqual((record["outcome"], record["start"], record["end"], record["speakers"]), ("ok", 600, 720, 1))
        self.assertEqual(record["response_id"], "gen-abc")
        logged = [json.loads(line) for line in store.speech_requests_file().read_text().splitlines()]
        self.assertEqual(logged[0]["id"], record["id"])
        self.assertFalse(store.requests_file().exists())

    def test_without_an_end_the_clip_runs_to_the_end_of_the_audio(self):
        argv = ["transcribe.py", "--video-url", VIDEO]
        with mock.patch.object(sys, "argv", argv), \
                mock.patch.object(transcribe.gemini_video, "load_key", return_value="key"), \
                mock.patch.object(transcribe.media, "fetch", return_value=(None, Path("audio.webm"))), \
                mock.patch.object(transcribe.media, "duration", return_value=2731.7), \
                mock.patch.object(transcribe.media, "cut_audio", return_value=b"mp3") as cut, \
                mock.patch.object(transcribe, "post", return_value=(200, reply([]), None)), \
                mock.patch.object(transcribe.gemini_video, "log_to_stderr"), \
                mock.patch("builtins.print"):
            transcribe.main()
        cut.assert_called_once_with(Path("audio.webm"), 0, 2732)


if __name__ == "__main__":
    unittest.main()
