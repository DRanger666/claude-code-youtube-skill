import json
import os
import signal
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import gemini_video


def setUpModule():
    # No test may reach OpenRouter: every request costs money.
    def refuse(*args, **kwargs):
        raise AssertionError("a test tried to open a URL")
    patcher = mock.patch.object(gemini_video.urllib.request, "urlopen", refuse)
    patcher.start()
    unittest.addModuleCleanup(patcher.stop)


def answer(content="hi", finish="STOP", reasoning="Listening for speakers."):
    """A Chat Completions response as OpenRouter returns it for Gemini."""
    return {
        "id": "gen-abc", "provider": "Google AI Studio", "model": "google/gemini-4-hydrogen",
        "service_tier": "default",
        "choices": [{"finish_reason": "stop", "native_finish_reason": finish,
                     "message": {"role": "assistant", "content": content, "reasoning": reasoning}}],
        "usage": {"prompt_tokens": 9000, "completion_tokens": 8192, "total_tokens": 17192, "cost": 0.0749,
                  "prompt_tokens_details": {"audio_tokens": 0, "video_tokens": 7000},
                  "completion_tokens_details": {"reasoning_tokens": 2500}},
    }


OK = (200, answer())


class CallGeminiTests(unittest.TestCase):
    def call(self, replies):
        """Play back replies; keep the waits, attempts and log lines."""
        remaining = list(replies)
        self.sent, self.waits, self.logged, self.attempts = [], [], [], []

        def send(key, body):
            self.sent.append(key)
            return remaining.pop(0)
        return gemini_video.call_gemini("the-key", {}, self.attempts, send=send, sleep=self.waits.append,
                                        now=lambda: 1000.0, log=self.logged.append)

    def test_each_attempt_is_recorded_and_logged_without_the_key(self):
        self.call([(503, {"error": {"message": "high demand"}}), OK])
        self.assertEqual(self.attempts, [
            {"status": 503, "seconds": 0.0, "error": "high demand", "reply": {"error": {"message": "high demand"}}},
            {"status": 200, "seconds": 0.0},
        ])
        self.assertEqual(self.logged, ["attempt 1: 503 in 0.0s: high demand", "attempt 2: 200 in 0.0s"])
        self.assertNotIn("the-key", json.dumps([self.attempts, self.logged]))

    def test_a_success_is_returned_at_once(self):
        self.assertEqual(self.call([OK]), OK[1])
        self.assertEqual(self.sent, ["the-key"])

    def test_overload_and_rate_limits_are_retried_waiting_longer_each_time(self):
        self.call([(503, {}), (429, {}), (0, {}), (502, {}), OK])
        self.assertEqual(len(self.sent), 5)
        for wait, base in zip(self.waits, [5, 10, 20, 40]):
            self.assertTrue(base <= wait <= base + 1, self.waits)

    def test_an_answer_without_a_choice_is_retried(self):
        self.call([(200, {"error": {"message": "upstream failed"}}), OK])
        self.assertEqual(self.attempts[0], {"status": 502, "seconds": 0.0, "error": "upstream failed",
                                            "reply": {"error": {"message": "upstream failed"}}})

    def test_exhausted_retries_say_to_try_again_later(self):
        overloaded = (503, {"error": {"message": "high demand"}})
        with self.assertRaisesRegex(gemini_video.GeminiError, r"^Gemini overloaded or unreachable \(503\) after 5 "
                                                              r"attempts: high demand; try again in a few minutes$"):
            self.call([overloaded] * 5)

    def test_a_bad_request_stops_at_once(self):
        with self.assertRaisesRegex(gemini_video.GeminiError, r"^Gemini request failed \(400\): bad clip$"):
            self.call([(400, {"error": {"message": "bad clip"}})])
        self.assertEqual(len(self.sent), 1)

    def test_a_rejected_key_says_where_the_key_is(self):
        with self.assertRaisesRegex(gemini_video.GeminiError, r"^OpenRouter rejected the key \(401\): No auth; "
                                                              r"check OPENROUTER_API_KEY in .*secrets/openrouter.env$"):
            self.call([(401, {"error": {"message": "No auth"}})])

    def test_a_low_balance_says_to_top_up(self):
        message = "This request requires at least $1.00 in balance for video"
        with self.assertRaisesRegex(gemini_video.GeminiError, r"^OpenRouter balance too low \(402\): This request "
                                                              r"requires at least \$1.00 in balance for video; top up"):
            self.call([(402, {"error": {"message": message}})])


    def test_a_refusal_keeps_the_whole_reply_and_its_details_go_into_the_error(self):
        # As OpenRouter refused stills on 2026-12-04; only the message was kept
        # then, so whether a provider was named could not be told afterwards.
        refusal = {"error": {"message": "The request is prohibited due to a violation of provider Terms Of Service.",
                             "code": 403, "metadata": {"provider_name": None}}, "user_id": "user_x"}
        with self.assertRaises(gemini_video.GeminiError) as raised:
            self.call([(403, refusal)])
        self.assertEqual(str(raised.exception), "Gemini request failed (403): The request is prohibited due to a "
                         "violation of provider Terms Of Service. [OpenRouter's details: "
                         '{"code": 403, "metadata": {"provider_name": null}}]')
        self.assertEqual(self.attempts[0]["reply"], refusal)
        self.assertEqual(len(self.sent), 1)

    def test_long_details_are_cut_in_the_error_and_kept_whole_in_the_record(self):
        flagged = {"error": {"message": "Input flagged", "code": 403, "metadata": {
            "reasons": ["violence"], "flagged_input": "x" * 2000, "provider_name": "Google AI Studio",
            "model_slug": "google/gemini-4-hydrogen"}}}
        with self.assertRaises(gemini_video.GeminiError) as raised:
            self.call([(403, flagged)])
        message = str(raised.exception)
        self.assertIn('"reasons": ["violence"]', message)
        self.assertIn("… (whole in the record)]", message)
        self.assertLess(len(message), 800)
        self.assertEqual(self.attempts[0]["reply"], flagged)

    def test_exhausted_retries_give_the_last_details(self):
        overloaded = (503, {"error": {"message": "high demand", "code": 503,
                                      "metadata": {"provider_name": "Google AI Studio"}}})
        with self.assertRaisesRegex(gemini_video.GeminiError, r'high demand \[OpenRouter\'s details: \{"code": 503, '
                                                              r'"metadata": \{"provider_name": "Google AI Studio"\}\}\]; '
                                                              r"try again in a few minutes$"):
            self.call([overloaded] * 5)
        self.assertTrue(all("reply" in attempt for attempt in self.attempts))


class PostTests(unittest.TestCase):
    def post_raising(self, error):
        def urlopen(*args, **kwargs):
            raise error
        with mock.patch.object(gemini_video.urllib.request, "urlopen", urlopen):
            return gemini_video.post("the-key", {})

    def http_error(self, status, body):
        import io
        return gemini_video.urllib.error.HTTPError(gemini_video.ENDPOINT, status, "x", {}, io.BytesIO(body))

    def test_an_error_reply_is_returned_whole(self):
        body = {"error": {"message": "no", "code": 403, "metadata": {"provider_name": None}}, "user_id": "u"}
        self.assertEqual(self.post_raising(self.http_error(403, json.dumps(body).encode())), (403, body))

    def test_a_reply_that_is_not_json_is_kept_as_it_came(self):
        status, reply = self.post_raising(self.http_error(502, b"<html>Bad gateway</html>"))
        self.assertEqual((status, reply), (502, {"raw": "<html>Bad gateway</html>"}))
        self.assertIn("[OpenRouter's details: {\"raw\": \"<html>Bad gateway</html>\"}]",
                      str(gemini_video.failure(502, "", reply)))

    def test_a_network_failure_says_what_failed(self):
        status, reply = self.post_raising(gemini_video.urllib.error.URLError("Name or service not known"))
        self.assertEqual((status, reply), (0, {"error": {"message": "URLError: Name or service not known"}}))


class LoadKeyTests(unittest.TestCase):
    def load(self, environment):
        with mock.patch.dict(os.environ, environment, clear=True):
            return gemini_video.load_key()

    def load_file(self, text):
        with tempfile.TemporaryDirectory() as directory:
            secrets = Path(directory) / "secrets"
            secrets.mkdir()
            (secrets / "openrouter.env").write_text(text, encoding="utf-8")
            return self.load({"CLAUDE_CONFIG_DIR": directory})

    def test_reads_the_key_from_the_secrets_file(self):
        self.assertEqual(self.load_file("OTHER=x\nOPENROUTER_API_KEY= sk-or-test \n"), "sk-or-test")

    def test_environment_overrides_the_file(self):
        self.assertEqual(self.load({"OPENROUTER_API_KEY": "from-env", "CLAUDE_CONFIG_DIR": "/nowhere"}), "from-env")

    def test_a_missing_file_or_key_is_reported(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(gemini_video.GeminiError, "^Missing OpenRouter key file: "):
                self.load({"CLAUDE_CONFIG_DIR": directory})
        with self.assertRaisesRegex(gemini_video.GeminiError, "^Missing OPENROUTER_API_KEY in "):
            self.load_file("OPENROUTER_API_KEY=\n")


class MainTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.records = self.directory / "store/gemini-requests.jsonl"

    def run_main(self, call_gemini, output=None, extra=(), mode=("--transcript",), start="0",
                 cut_audio={"return_value": b"mp3 clip"}):
        """Run the script, with the key, the kept media and the cuts stood in
        for; keep its stderr lines and its record. start=None leaves out
        --start and --end, as for stills."""
        span = [] if start is None else ["--start", start, "--end", "60"]
        arguments = ["gemini_video.py", "--video-url", "https://youtu.be/DStYkSO4Cc0?t=30", *span, *mode, *extra]
        if output:
            arguments += ["--output", str(output)]
        logged = []

        def fetch(video, record, need_video, allow_over_limit, log):
            self.fetched = {"need_video": need_video, "allow_over_limit": allow_over_limit}
            record.update(downloaded=False, files={"video": f"/kept/{video}/video.mp4",
                                                   "audio": f"/kept/{video}/audio.webm"})
            return Path(f"/kept/{video}/video.mp4"), Path(f"/kept/{video}/audio.webm")
        with mock.patch.object(sys, "argv", arguments), \
                mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(self.directory),
                                             "YOUTUBE_STORE": str(self.directory / "store")}), \
                mock.patch.object(gemini_video, "load_key", return_value="the-key"), \
                mock.patch.object(gemini_video.media, "fetch", side_effect=fetch), \
                mock.patch.object(gemini_video.media, "cut_audio", **cut_audio), \
                mock.patch.object(gemini_video.media, "cut_video", return_value=b"mp4 clip"), \
                mock.patch.object(gemini_video.media, "cut_stills",
                                  return_value=("image/png", [(2531, b"png 1"), (2532.5, b"png 2")])), \
                mock.patch.object(gemini_video, "call_gemini", side_effect=call_gemini), \
                mock.patch.object(gemini_video, "log_to_stderr", logged.append), \
                mock.patch("builtins.print"):
            try:
                gemini_video.main()
            finally:
                self.logged = logged
                self.record = json.loads(self.records.read_text(encoding="utf-8").splitlines()[-1])

    def answering(self, response):
        def call_gemini(key, body, attempts, **_):
            self.sent = body
            attempts.append({"status": 200, "seconds": 1.0})
            return response
        return call_gemini

    def test_complete_answer_is_saved_and_recorded(self):
        output = self.directory / "video" / "transcript-0-60.json"
        self.run_main(self.answering(answer()), output)
        self.assertEqual(output.read_text(encoding="utf-8"), "hi\n")
        record = self.record
        request = record.pop("id")
        self.assertRegex(request, r"^\d{8}T\d{6}Z-[0-9a-f]{4}$")
        self.assertIsInstance(record.pop("seconds"), float)
        saved = self.directory / f"store/video_data/yt-DStYkSO4Cc0/material/transcript_0-60s_{request}.json"
        self.assertEqual(saved.read_text(encoding="utf-8"), "hi\n")
        sidecar = json.loads(Path(f"{saved}.record.json").read_text(encoding="utf-8"))
        self.assertEqual(sidecar, {**record, "id": request, "seconds": sidecar["seconds"]})
        self.assertEqual(sorted(path.name for path in saved.parent.iterdir()), [saved.name, f"{saved.name}.record.json"])
        self.assertEqual(self.fetched, {"need_video": False, "allow_over_limit": False})
        self.assertEqual(self.logged[0], f"answer: {saved}")
        self.assertEqual(record, {
            "video": "https://www.youtube.com/watch?v=DStYkSO4Cc0", "start": 0, "end": 60,
            "mode": "transcript", "prompt": None, "prompt_version": "v3",
            "prompt_sha256": gemini_video.transcript_prompt_hash(), "answer": str(saved),
            "model": gemini_video.MODEL, "thinking_level": gemini_video.THINKING_LEVEL,
            "max_output_tokens": None, "caller": "claude-code", "note": None,
            "key": {"fingerprint": gemini_video.fingerprint("the-key")},
            "media": {"downloaded": False, "files": {"video": "/kept/DStYkSO4Cc0/video.mp4",
                                                     "audio": "/kept/DStYkSO4Cc0/audio.webm"}},
            "clip": {"bytes": 8, "timestamps_from": "clip"},
            "attempts": [{"status": 200, "seconds": 1.0}],
            "finish_reason": "STOP", "usage": answer()["usage"],
            "provider": "Google AI Studio", "service_tier": "default",
            "model_version": "google/gemini-4-hydrogen", "response_id": "gen-abc",
            "thoughts": "Listening for speakers.",
            "output": str(output), "outcome": "ok",
        })
        self.assertRegex(self.logged[-1], r"^request \S+ ok in \d+\.\ds; [^;]+; finish STOP; tokens: "
                         r"input 9000 \(video 7000\), thinking 2500, answer 5692, total 17192; cost \$0\.0749$")

    def test_incomplete_answer_is_saved_only_as_partial(self):
        output = self.directory / "transcript-0-60.json"
        with self.assertRaisesRegex(SystemExit, r"MAX_TOKENS\); use a smaller clip or fewer stills, a lower thinking level or a higher output limit$"):
            self.run_main(self.answering(answer(finish="MAX_TOKENS")), output)
        self.assertFalse(output.exists())
        self.assertTrue(Path(f"{output}.partial").exists())
        self.assertEqual((self.record["outcome"], self.record["output"]), ("incomplete", f"{output}.partial"))

    def test_a_failed_request_is_recorded_and_its_error_comes_last(self):
        def overloaded(key, body, attempts, **_):
            attempts.append({"status": 503, "seconds": 2.0, "error": "high demand"})
            raise gemini_video.GeminiError("Gemini overloaded")
        with self.assertRaisesRegex(SystemExit, "^Gemini overloaded$"):
            self.run_main(overloaded)
        self.assertEqual(self.record["outcome"], "failed")
        self.assertEqual(self.record["error"], "Gemini overloaded")
        self.assertEqual(len(self.record["attempts"]), 1)
        self.assertRegex(self.logged[-1], r"^request \S+ failed in \d+\.\ds; [^;]+$")

    def test_a_media_failure_is_recorded_like_any_other(self):
        def never(key, body, attempts, **_):
            raise AssertionError("nothing is sent")
        with self.assertRaisesRegex(SystemExit, "^past the end$"):
            self.run_main(never, cut_audio={"side_effect": gemini_video.media.MediaError("past the end")})
        self.assertEqual((self.record["outcome"], self.record["attempts"]), ("failed", []))

    def test_a_request_stopped_by_the_caller_is_still_recorded(self):
        waiting = (
            "import sys, time\n"
            f"sys.path.insert(0, {str(Path(gemini_video.__file__).parent)!r})\n"
            "import gemini_video\n"
            "gemini_video.load_key = lambda: 'k'\n"
            "gemini_video.media.fetch = lambda video, record, **_: ('video.mp4', 'audio.webm')\n"
            "gemini_video.media.cut_audio = lambda source, start, end: b'clip'\n"
            "gemini_video.post = lambda key, body: (print('sent', flush=True), time.sleep(30))\n"
            "sys.argv = ['gemini_video.py', '--video-url', 'DStYkSO4Cc0', '--start', '0', '--end', '60', '--transcript']\n"
            "gemini_video.main()\n"
        )
        child = subprocess.Popen([sys.executable, "-c", waiting], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                 text=True, env={**os.environ, "YOUTUBE_STORE": str(self.directory / "store")})
        self.assertEqual(child.stdout.readline(), "sent\n")
        child.send_signal(signal.SIGTERM)
        _, stderr = child.communicate(timeout=10)
        self.assertEqual(child.returncode, 1)
        self.assertEqual(stderr.splitlines()[-1], "Stopped by the caller before Gemini answered")
        record = json.loads(self.records.read_text(encoding="utf-8"))
        self.assertEqual((record["outcome"], record["error"]), ("failed", "Stopped by the caller before Gemini answered"))

    def test_minimal_thinking_is_refused_before_any_request(self):
        arguments = ["gemini_video.py", "--video-url", "https://youtu.be/DStYkSO4Cc0", "--start", "0", "--end", "60",
                     "--transcript", "--thinking-level", "minimal"]
        with mock.patch.object(sys, "argv", arguments), mock.patch("sys.stderr"), self.assertRaises(SystemExit):
            gemini_video.parse_arguments()

    def test_the_chosen_settings_are_sent_and_recorded(self):
        self.run_main(self.answering(answer()), extra=["--model", "google/test-model", "--thinking-level", "low",
                                                       "--max-output-tokens", "30000", "--note", "dense speech",
                                                       "--caller", "test"])
        self.assertEqual((self.sent["model"], self.sent["reasoning"], self.sent["max_tokens"]),
                         ("google/test-model", {"effort": "low"}, 30000))
        self.assertEqual(self.sent["provider"],
                         {"only": ["google-ai-studio"], "allow_fallbacks": False, "require_parameters": True})
        self.assertNotIn("the-key", json.dumps(self.record))
        self.assertEqual(
            {name: self.record[name] for name in ["model", "thinking_level", "max_output_tokens", "note", "caller"]},
            {"model": "google/test-model", "thinking_level": "low", "max_output_tokens": 30000,
             "note": "dense speech", "caller": "test"},
        )
        self.assertIn("; google/test-model, thinking low, output limit 30000;", self.logged[-1])

    def test_requests_add_lines_to_one_file(self):
        self.run_main(self.answering(answer()))
        self.run_main(self.answering(answer()))
        self.assertEqual(len(self.records.read_text(encoding="utf-8").splitlines()), 2)
        self.assertEqual(self.records.stat().st_mode & 0o777, 0o600)

    def answers(self):
        folder = self.directory / "store/video_data/yt-DStYkSO4Cc0/material"
        return sorted(path.name for path in folder.iterdir()) if folder.exists() else []

    def test_a_one_off_question_is_saved_too_and_needs_the_video(self):
        self.run_main(self.answering(answer("It says hello.")), mode=("--prompt", "What is on the board?"))
        name = f"question_0-60s_{self.record['id']}.md"
        self.assertEqual(self.answers(), [name, f"{name}.record.json"])
        self.assertEqual(self.fetched, {"need_video": True, "allow_over_limit": False})
        self.assertEqual(self.record["prompt_sha256"], gemini_video.text_hash(
            f"What is on the board?\n\n{gemini_video.TIMES_NOTE}"))
        self.assertNotIn("prompt_version", self.record)

    def test_stills_answers_are_named_by_their_times(self):
        self.run_main(self.answering(answer()), mode=("--prompt", "Copy it.", "--stills", "2532.5,2531"), start=None)
        self.assertEqual(self.answers()[0], f"stills_2531-2532.5s_{self.record['id']}.md")

    def test_an_incomplete_answer_is_kept_in_the_store_only_as_partial(self):
        with self.assertRaises(SystemExit):
            self.run_main(self.answering(answer(finish="MAX_TOKENS")))
        name = f"transcript_0-60s_{self.record['id']}.json"
        self.assertEqual(self.answers(), [f"{name}.partial", f"{name}.record.json"])

    def test_a_failed_request_leaves_only_its_record_and_no_marker(self):
        def overloaded(key, body, attempts, **_):
            attempts.append({"status": 503, "seconds": 2.0, "error": "high demand"})
            raise gemini_video.GeminiError("Gemini overloaded")
        with self.assertRaises(SystemExit):
            self.run_main(overloaded)
        self.assertEqual(self.answers(), [f"transcript_0-60s_{self.record['id']}.json.record.json"])

    def test_a_request_that_never_reached_gemini_leaves_nothing_beside_the_answers(self):
        def never(key, body, attempts, **_):
            raise AssertionError("nothing is sent")
        with self.assertRaises(SystemExit):
            self.run_main(never, cut_audio={"side_effect": gemini_video.media.MediaError("past the end")})
        self.assertEqual(self.answers(), [])

    def test_allowing_one_download_over_the_media_limit_is_passed_on(self):
        self.run_main(self.answering(answer()), extra=["--allow-over-media-limit"])
        self.assertEqual(self.fetched["allow_over_limit"], True)

    def running_elsewhere(self, finish):
        """An identical request running in another process: its marker, and a
        sleep() that lets it finish as finish says (an answer text, or None to fail)."""
        folder = self.directory / "store/video_data/yt-DStYkSO4Cc0/material"
        folder.mkdir(parents=True)
        name = "transcript_0-60s_other.json"
        arguments = ["gemini_video.py", "--video-url", "DStYkSO4Cc0", "--start", "0", "--end", "60", "--transcript"]
        with mock.patch.object(sys, "argv", arguments):
            key = gemini_video.request_key(gemini_video.parse_arguments())
        (folder / f"{name}.running").write_text(json.dumps({"pid": os.getpid(), "key": key, "caller": "connector",
                                                            "started": "2026-11-30T10:00:00Z"}))

        def sleep(seconds):
            if finish is None:
                (folder / f"{name}.record.json").write_text(json.dumps({"outcome": "failed", "error": "Gemini overloaded"}))
            else:
                (folder / name).write_text(finish + "\n")
                (folder / f"{name}.record.json").write_text(json.dumps({"outcome": "ok"}))
            (folder / f"{name}.running").unlink()
        return folder / name, sleep

    def test_an_identical_running_request_is_waited_for_and_its_answer_used(self):
        other, sleep = self.running_elsewhere("their answer")
        output = self.directory / "copy.json"
        with mock.patch.object(gemini_video.time, "sleep", sleep):
            self.run_main(self.answering(None), output)  # answering(None) would fail if called
        self.assertEqual(output.read_text(encoding="utf-8"), "their answer\n")
        self.assertEqual((self.record["outcome"], self.record["waited_for"], self.record["answer"]),
                         ("reused", other.name, str(other)))
        self.assertEqual(self.record["attempts"], [])
        self.assertEqual(self.logged[0], f"answer: {other}")
        self.assertIn("waiting for the same request, started 2026-11-30T10:00:00Z by connector", self.logged[1])
        self.assertEqual(self.answers(), [other.name, f"{other.name}.record.json"])

    def test_when_the_identical_request_fails_this_one_says_so_and_sends_nothing(self):
        _, sleep = self.running_elsewhere(None)
        with mock.patch.object(gemini_video.time, "sleep", sleep), \
                self.assertRaisesRegex(SystemExit, r"ended failed: Gemini overloaded; change the request, or send it "
                                                   r"with --repeat$"):
            self.run_main(self.answering(None))

    def test_repeat_sends_even_while_an_identical_request_runs(self):
        other, _ = self.running_elsewhere("unused")
        self.run_main(self.answering(answer()), extra=["--repeat"])
        self.assertEqual(self.record["outcome"], "ok")
        self.assertIn(f"transcript_0-60s_{self.record['id']}.json", self.answers())
        self.assertIn(f"{other.name}.running", self.answers())

    def test_a_transcript_sends_the_clip_as_audio_and_gives_video_timestamps(self):
        transcript = {
            "clip_start_timestamp": "00:00.000", "clip_end_timestamp": "00:30.000",
            "segments": [{"start_timestamp": "00:01.250", "end_timestamp": "00:04.000", "vocal_type": "spoken",
                          "language": "en", "text": "hello {world?}"}],
            "completed_through_timestamp": "00:30.000", "transcription_complete": True, "truncation_detected": False,
        }
        output = self.directory / "transcript.json"
        self.run_main(self.answering(answer(json.dumps(transcript))), output, start="30")
        part, prompt = self.sent["messages"][0]["content"]
        self.assertEqual(part, {"type": "input_audio", "input_audio": {"data": "bXAzIGNsaXA=", "format": "mp3"}})
        self.assertIn("TRANSCRIPT-ONLY", prompt["text"])
        self.assertEqual(self.sent["response_format"]["json_schema"]["strict"], True)
        saved = json.loads(output.read_text(encoding="utf-8"))
        self.assertEqual((saved["clip_start_timestamp"], saved["clip_end_timestamp"]), ("00:30.000", "01:00.000"))
        self.assertEqual(saved["segments"][0]["start_timestamp"], "00:31.250")
        self.assertEqual(self.record["clip"]["timestamps_from"], "video")

    def test_a_question_sends_the_clip_as_video_with_its_sound(self):
        self.run_main(self.answering(answer()), mode=("--prompt", "What is on the board?"))
        part, prompt = self.sent["messages"][0]["content"]
        self.assertEqual(part, {"type": "video_url", "video_url": {"url": "data:video/mp4;base64,bXA0IGNsaXA="}})
        self.assertEqual(prompt, {"type": "text", "text": f"What is on the board?\n\n{gemini_video.TIMES_NOTE}"})
        self.assertNotIn("response_format", self.sent)
        self.assertEqual(self.record["prompt"], "What is on the board?")
        self.assertEqual(self.record["clip"], {"bytes": 8, "times_moved": 0})

    def test_a_question_answer_gets_video_times(self):
        output = self.directory / "answer.md"
        self.run_main(self.answering(answer("A slide at [00:12], the board at [01:05.5]; score 3:2.")), output,
                      mode=("--prompt", "When?"), start="30")
        self.assertEqual(output.read_text(encoding="utf-8"), "A slide at [00:42], the board at [01:35.5]; score 3:2.\n")
        self.assertEqual(self.record["clip"]["times_moved"], 2)


    def test_stills_are_sent_labelled_with_their_times_at_low_thinking(self):
        self.run_main(self.answering(answer("The slide at [42:11] reads: X?Y")), start=None,
                      mode=("--prompt", "What does the slide say?", "--stills", "2532.5,2531,2532.5"))
        content = self.sent["messages"][0]["content"]
        self.assertEqual(content[:4], [
            {"type": "text", "text": "Still at [42:11]:"},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64,cG5nIDE=", "detail": "high"}},
            {"type": "text", "text": "Still at [42:12.5]:"},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64,cG5nIDI=", "detail": "high"}},
        ])
        self.assertEqual(content[4]["text"], f"What does the slide say?\n\n{gemini_video.STILLS_NOTE}")
        self.assertEqual(self.sent["reasoning"], {"effort": "low"})
        record = self.record
        self.assertEqual((record["mode"], record["thinking_level"]), ("stills", "low"))
        self.assertEqual(record["stills"], {"asked": [2532.5, 2531.0, 2532.5], "detail": "high",
                                            "times": [2531, 2532.5], "format": "image/png", "bytes": 10})
        self.assertNotIn("start", record)
        self.assertNotIn("clip", record)
        self.assertIn("thinking low", self.logged[-1])

    def test_stills_can_be_looked_at_with_low_detail_and_another_thinking_level(self):
        self.run_main(self.answering(answer()), start=None,
                      mode=("--prompt", "Read it", "--stills", "5", "--detail", "low", "--thinking-level", "medium"))
        self.assertEqual(self.sent["messages"][0]["content"][1]["image_url"]["detail"], "low")
        self.assertEqual(self.sent["reasoning"], {"effort": "medium"})

    def test_a_clip_question_and_a_transcript_keep_thinking_medium(self):
        for mode in (("--transcript",), ("--prompt", "What happens?")):
            self.run_main(self.answering(answer()), mode=mode)
            self.assertEqual(self.sent["reasoning"], {"effort": "medium"}, mode)


class ParseArgumentsTests(unittest.TestCase):
    def refused(self, *arguments):
        argv = ["gemini_video.py", "--video-url", "DStYkSO4Cc0", *arguments]
        with mock.patch.object(sys, "argv", argv), mock.patch("sys.stderr") as stderr, \
                self.assertRaises(SystemExit):
            gemini_video.parse_arguments()
        return "".join(call.args[0] for call in stderr.write.call_args_list)

    def test_wrong_combinations_are_refused_before_any_request(self):
        for arguments, message in [
            (("--transcript", "--stills", "5"), "--stills needs --prompt"),
            (("--prompt", "Q", "--stills", "5", "--start", "0", "--end", "60"), "instead of --start and --end"),
            (("--prompt", "Q", "--start", "0", "--end", "60", "--detail", "low"), "--detail is for --stills"),
            (("--prompt", "Q"), "--start and --end are required, except with --stills"),
            (("--prompt", "Q", "--start", "1", "--end", "0"), "Require 0 <= start < end"),
            (("--prompt", "Q", "--stills", "5,x"), "not a list of seconds: 5,x"),
            (("--prompt", "Q", "--stills", "-1"), "times must be 0 or more seconds"),
            (("--prompt", "Q", "--stills", "5", "--detail", "original"), "invalid choice: 'original'"),
        ]:
            self.assertIn(message, self.refused(*arguments), arguments)


class ClockTests(unittest.TestCase):
    def test_times_read_as_minutes_and_seconds(self):
        self.assertEqual([gemini_video.clock(t) for t in (0, 5, 2531, 2532.5, 6000.125, 59.999)],
                         ["00:00", "00:05", "42:11", "42:12.5", "100:00.125", "00:59.999"])


class ShiftClipTimesTests(unittest.TestCase):
    def test_bracketed_times_move_and_nothing_else(self):
        text = "[00:00] start, [59:59] late, [1:05] short, 12:30 bare, [12:3] odd, [00:61] no"
        self.assertEqual(gemini_video.shift_clip_times(text, 5970),
                         ("[99:30] start, [159:29] late, [100:35] short, 12:30 bare, [12:3] odd, [00:61] no", 3))


class BuildRequestTests(unittest.TestCase):
    def test_a_transcript_asks_for_a_two_letter_language_code(self):
        schema = gemini_video.build_request([], None)["response_format"]["json_schema"]["schema"]
        language = schema["properties"]["segments"]["items"]["properties"]["language"]
        self.assertEqual(language["pattern"], "^[a-z]{2}$")
        self.assertIn("ISO 639-1", language["description"])

    def test_a_transcript_marks_doubt_inside_the_text_not_per_segment(self):
        segment = gemini_video.build_request([], None)["response_format"]["json_schema"]["schema"][
            "properties"]["segments"]["items"]
        self.assertNotIn("audibility", segment["properties"])
        self.assertNotIn("audibility", segment["required"])
        for marker in ("{word?}", "[unclear]", "[crosstalk]"):
            self.assertIn(marker, segment["properties"]["text"]["description"])
            self.assertIn(marker, gemini_video.TRANSCRIPT_PROMPT)
        self.assertNotIn("[inaudible]", gemini_video.TRANSCRIPT_PROMPT)

    def test_unset_settings_are_left_to_the_model(self):
        request = gemini_video.build_request([], "What is on the board?")
        self.assertEqual(sorted(request), ["messages", "model", "provider"])

    def test_the_media_comes_before_the_prompt(self):
        request = gemini_video.build_request([{"type": "input_audio"}], "What is said?")
        self.assertEqual(request["messages"], [{"role": "user", "content": [
            {"type": "input_audio"}, {"type": "text", "text": "What is said?"}]}])


class VideoIdTests(unittest.TestCase):
    def test_usual_links_and_a_bare_id_give_the_id_without_times(self):
        for link in [
            "DStYkSO4Cc0", " DStYkSO4Cc0 ",
            "https://www.youtube.com/watch?v=DStYkSO4Cc0&t=60s&list=PL1",
            "youtube.com/watch?v=DStYkSO4Cc0", "https://m.youtube.com/watch?v=DStYkSO4Cc0",
            "https://youtu.be/DStYkSO4Cc0?t=60", "https://www.youtube.com/shorts/DStYkSO4Cc0",
            "https://www.youtube.com/live/DStYkSO4Cc0", "https://www.youtube.com/embed/DStYkSO4Cc0?start=30&end=60",
        ]:
            self.assertEqual(gemini_video.video_id(link), "DStYkSO4Cc0", link)

    def test_other_links_are_refused(self):
        for link in ["https://example.com/watch?v=DStYkSO4Cc0", "https://www.youtube.com/watch?v=short",
                     "https://www.youtube.com/@channel", ""]:
            self.assertIsNone(gemini_video.video_id(link), link)


class ShiftTimestampsTests(unittest.TestCase):
    def test_timestamps_move_by_the_clip_start(self):
        text = json.dumps({"clip_start_timestamp": "00:00.000", "clip_end_timestamp": "10:00.000",
                           "completed_through_timestamp": "09:59.999",
                           "segments": [{"start_timestamp": "00:59.500", "end_timestamp": "01:00.250"}]})
        shifted = json.loads(gemini_video.shift_timestamps(text, 5970))
        self.assertEqual((shifted["clip_start_timestamp"], shifted["clip_end_timestamp"]), ("99:30.000", "109:30.000"))
        self.assertEqual(shifted["completed_through_timestamp"], "109:29.999")
        self.assertEqual(shifted["segments"][0], {"start_timestamp": "100:29.500", "end_timestamp": "100:30.250"})

    def test_an_answer_that_is_not_a_transcript_is_left_alone(self):
        self.assertIsNone(gemini_video.shift_timestamps('{"segments": [', 30))
        self.assertIsNone(gemini_video.shift_timestamps('{"segments": []}', 30))


if __name__ == "__main__":
    unittest.main()
