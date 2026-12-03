import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "save_captions.mjs"
CALL = """
const script = await import(process.argv[2]);
const [name, ...args] = JSON.parse(process.argv[1]);
try { console.log(JSON.stringify(script[name](...args))); }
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

    def test_an_ok_answer_without_a_title_or_without_a_status_is_an_error(self):
        self.assertIn("(OK)", call("answered", {"playability_status": {"status": "OK"}, "basic_info": {}})["error"])
        self.assertIn("(no status)", call("answered", {"basic_info": {"title": "A talk"}})["error"])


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
            result = subprocess.run(["node", str(copy), "aaaaaaaaaaa"], capture_output=True, text=True)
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
            result = subprocess.run(["node", "--input-type=module", "-e", caller, "unused", str(copy)],
                                    capture_output=True, text=True, check=True)
        self.assertEqual(result.stdout.splitlines(), ["network down", "started 2 times"])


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


if __name__ == "__main__":
    unittest.main()
