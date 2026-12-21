import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import media
import stills


class MainTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.enterContext(mock.patch.dict(os.environ, {"YOUTUBE_STORE": str(self.directory / "store")}))
        self.enterContext(mock.patch.object(tempfile, "tempdir", directory.name))
        self.logged = []

    def run_main(self, *extra, times="2532.5,2531", downloaded=False, refusal=None):
        def fetch(video, record, need_video=True, allow_over_limit=False, log=None):
            self.fetched = {"video": video, "need_video": need_video, "allow_over_limit": allow_over_limit}
            if refusal:
                raise media.MediaError(refusal)
            record.update(downloaded=downloaded, yt_dlp="2026.12.01")
            return Path("/kept/video.mp4"), Path("/kept/audio.webm")

        def cut_stills(video, asked):
            self.assertEqual(video, Path("/kept/video.mp4"))
            return [(time, f"frame at {time:g}".encode()) for time in sorted(set(asked))]
        arguments = ["stills.py", "--video-url", "https://youtu.be/DStYkSO4Cc0?t=30", "--times", times, *extra]
        with mock.patch.object(sys, "argv", arguments), \
                mock.patch.object(media, "fetch", side_effect=fetch), \
                mock.patch.object(media, "cut_stills", side_effect=cut_stills), \
                mock.patch.object(stills, "log", self.logged.append), \
                mock.patch("builtins.print") as printed:
            stills.main()
        return [call.args[0] for call in printed.call_args_list]

    def test_each_frame_is_a_file_named_by_its_time_and_listed_with_it(self):
        lines = self.run_main()
        self.assertEqual([line.split("] ")[0] for line in lines], ["[42:11", "[42:12.5"])
        paths = [Path(line.split("] ")[1]) for line in lines]
        self.assertEqual([path.name for path in paths], ["still_2531s.jpg", "still_2532.5s.jpg"])
        self.assertEqual([path.read_bytes() for path in paths], [b"frame at 2531", b"frame at 2532.5"])
        self.assertEqual(paths[0].parent.parent, self.directory)
        self.assertTrue(paths[0].parent.name.startswith("youtube-stills-DStYkSO4Cc0-"))
        self.assertEqual(self.fetched, {"video": "DStYkSO4Cc0", "need_video": True, "allow_over_limit": False})

    def test_nothing_is_written_to_the_store(self):
        self.run_main()
        self.assertFalse((self.directory / "store").exists())

    def test_a_chosen_folder_is_made_and_used(self):
        lines = self.run_main("--folder", str(self.directory / "a/b"), times="5")
        self.assertEqual(lines, [f"[00:05] {self.directory}/a/b/still_5s.jpg"])

    def test_a_download_is_logged_and_may_pass_the_media_limit_when_allowed(self):
        self.run_main("--allow-over-media-limit", downloaded=True)
        self.assertTrue(self.fetched["allow_over_limit"])
        self.assertEqual(self.logged, ["downloaded the video with yt-dlp 2026.12.01"])

    def test_a_refused_download_ends_with_its_reason_and_leaves_no_folder(self):
        with self.assertRaisesRegex(SystemExit, "^Not downloaded: over the limit$"):
            self.run_main(refusal="Not downloaded: over the limit")
        self.assertEqual(list(self.directory.iterdir()), [])


class ParseArgumentsTests(unittest.TestCase):
    def test_wrong_arguments_are_refused(self):
        script = Path(stills.__file__)
        for arguments, message in [
            (("--video-url", "DStYkSO4Cc0"), "the following arguments are required: --times"),
            (("--video-url", "DStYkSO4Cc0", "--times", "5,x"), "not a list of seconds: 5,x"),
            (("--video-url", "DStYkSO4Cc0", "--times", "5,-1"), "times must be 0 or more seconds"),
            (("--video-url", "not a video", "--times", "5"), "Not a YouTube video link or ID: not a video"),
        ]:
            process = subprocess.run([sys.executable, "-I", str(script), *arguments], capture_output=True, text=True)
            self.assertEqual(process.returncode, 2, arguments)
            self.assertIn(message, process.stderr)


class ClockTests(unittest.TestCase):
    def test_times_read_as_minutes_and_seconds(self):
        self.assertEqual([stills.clock(t) for t in (0, 5, 2531, 2532.5, 6000.125, 59.999)],
                         ["00:00", "00:05", "42:11", "42:12.5", "100:00.125", "00:59.999"])


if __name__ == "__main__":
    unittest.main()
