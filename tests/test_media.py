import fcntl
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import media


def finished(returncode=0, stdout=b"", stderr=b""):
    return subprocess.CompletedProcess([], returncode, stdout, stderr)


class StoreTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = Path(directory.name) / "work-with-youtube/videos"
        self.enterContext(mock.patch.dict(os.environ, {"XDG_CACHE_HOME": directory.name}))
        self.enterContext(mock.patch.object(media.shutil, "which", lambda name: f"/bin/{name}"))

    def keep(self, video="DStYkSO4Cc0", names=("video.mp4", "audio.webm")):
        folder = self.store / video
        folder.mkdir(parents=True)
        for name in names:
            (folder / name).write_bytes(b"kept")
        return folder


class FetchTests(StoreTest):
    """yt-dlp, uv and the network stood in for by a fake run()."""

    def setUp(self):
        super().setUp()
        self.commands = []

    def fake_run(self, downloads, versions=("2026.10.26",), files=("avc1.4d401f=136.mp4", "none=251.webm")):
        """downloads: per download attempt, True to succeed (writing files) or an error line."""
        downloads, versions = list(downloads), list(versions)

        def run(command):
            self.commands.append(command[1] if command[0] != "/bin/uv" else "upgrade")
            if command[1] == "--version":
                return finished(stdout=(versions.pop(0) if len(versions) > 1 else versions[0]).encode() + b"\n")
            if command[0] == "/bin/uv":
                return finished()
            self.download_command = command
            outcome = downloads.pop(0)
            if outcome is True:
                folder = Path(command[command.index("-o") + 1]).parent
                for name in files:
                    (folder / name).write_bytes(name.encode())
                return finished()
            return finished(1, stderr=f"WARNING: noise\nERROR: {outcome}\n".encode())
        return run

    def fetch(self, run, log=None):
        self.media = {}
        return media.fetch("DStYkSO4Cc0", self.media, run=run, log=log or (lambda line: None))

    def test_one_run_downloads_the_video_and_its_audio_and_keeps_both(self):
        video, audio = self.fetch(self.fake_run([True]))
        folder = self.store / "DStYkSO4Cc0"
        self.assertEqual((video, audio), (folder / "video.mp4", folder / "audio.webm"))
        self.assertEqual((video.read_bytes(), audio.read_bytes()), (b"avc1.4d401f=136.mp4", b"none=251.webm"))
        self.assertEqual(sorted(path.name for path in self.store.iterdir()), [".download.lock", "DStYkSO4Cc0"])
        self.assertEqual(self.media, {"downloaded": True, "yt_dlp": "2026.10.26",
                                      "files": {"video": str(video), "audio": str(audio)}})
        self.assertEqual(self.download_command[self.download_command.index("-f") + 1], "bv[height<=720],ba")
        self.assertEqual(self.download_command[-1], "https://www.youtube.com/watch?v=DStYkSO4Cc0")

    def test_kept_files_are_used_without_running_anything(self):
        folder = self.keep()
        self.assertEqual(self.fetch(self.fake_run([])), (folder / "video.mp4", folder / "audio.webm"))
        self.assertEqual(self.commands, [])
        self.assertFalse(self.media["downloaded"])

    def test_a_folder_with_only_one_file_is_downloaded_again(self):
        self.keep(names=("video.mp4",))
        video, audio = self.fetch(self.fake_run([True]))
        self.assertEqual(sorted(path.name for path in video.parent.iterdir()), ["audio.webm", "video.mp4"])
        self.assertTrue(self.media["downloaded"])

    def test_a_download_without_both_files_fails_and_leaves_nothing(self):
        with self.assertRaisesRegex(media.MediaError, r"expected one video and one audio file, got \['none=251.webm'\]"):
            self.fetch(self.fake_run([True, True], files=("none=251.webm",)))
        self.assertEqual([path.name for path in self.store.iterdir()], [".download.lock"])

    def test_a_failed_download_upgrades_yt_dlp_and_tries_again(self):
        video, _ = self.fetch(self.fake_run(["Sign in to confirm", True], versions=["2026.10.26", "2026.12.03"]))
        self.assertTrue(video.exists())
        self.assertEqual(self.commands, ["--version", "--quiet", "upgrade", "--version", "--quiet"])
        self.assertEqual(self.media["upgraded"], {"from": "2026.10.26", "to": "2026.12.03"})
        self.assertEqual(self.media["yt_dlp"], "2026.12.03")

    def test_when_no_newer_yt_dlp_exists_the_error_is_reported(self):
        with self.assertRaisesRegex(media.MediaError,
                                    r"^yt-dlp 2026\.10\.26 could not download the video: ERROR: Video unavailable$"):
            self.fetch(self.fake_run(["Video unavailable"]))
        self.assertEqual(self.commands, ["--version", "--quiet", "upgrade", "--version"])
        self.assertEqual([path.name for path in self.store.iterdir()], [".download.lock"])

    def test_a_failure_after_upgrading_names_the_new_version(self):
        with self.assertRaisesRegex(media.MediaError, r"^yt-dlp 2026\.12\.03 could not download"):
            self.fetch(self.fake_run(["Private video", "Private video"], versions=["2026.10.26", "2026.12.03"]))

    def test_a_missing_yt_dlp_says_how_to_install_it(self):
        with mock.patch.object(media.shutil, "which", lambda name: None), \
                self.assertRaisesRegex(media.MediaError, r"yt-dlp is not installed; install it with: uv tool"):
            self.fetch(self.fake_run([]))

    def test_a_download_running_elsewhere_is_waited_for_and_then_used(self):
        self.store.mkdir(parents=True)
        logged, result = [], {}
        with open(self.store / ".download.lock", "w") as other:  # another process downloading
            fcntl.flock(other, fcntl.LOCK_EX)
            waiting = threading.Thread(target=lambda: result.update(files=self.fetch(self.fake_run([]), logged.append)))
            waiting.start()
            waiting.join(0.5)
            self.assertTrue(waiting.is_alive())
            self.assertEqual(logged, ["waiting for another download to finish"])
            folder = self.keep()  # the other download finishes
        waiting.join(5)
        self.assertEqual(result["files"], (folder / "video.mp4", folder / "audio.webm"))
        self.assertEqual(self.commands, [])

    def test_a_command_that_takes_too_long_is_reported(self):
        def slow(command, capture_output, timeout):
            raise subprocess.TimeoutExpired(command, timeout)
        with mock.patch.object(media.subprocess, "run", slow), \
                self.assertRaisesRegex(media.MediaError, r"^yt-dlp took longer than 600 seconds$"):
            media.run(["/bin/yt-dlp", "--version"])


class CutAudioTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(mock.patch.object(media.shutil, "which", lambda name: f"/bin/{name}"))

    def test_the_clip_is_cut_from_its_start_for_its_length_as_mono_mp3(self):
        commands = []
        clip = media.cut_audio(Path("a.webm"), 3000, 3600,
                               run=lambda command: commands.append(command) or finished(stdout=b"mp3"))
        self.assertEqual(clip, b"mp3")
        command = " ".join(commands[0])
        self.assertIn("-ss 3000 -t 600 -i a.webm", command)
        self.assertIn(f"-ac 1 -b:a {media.AUDIO_BITRATE} -f mp3 pipe:1", command)

    def test_a_clip_past_the_end_of_the_video_is_reported(self):
        with self.assertRaisesRegex(media.MediaError, "past the end of the video"):
            media.cut_audio(Path("a.webm"), 9000, 9060, run=lambda command: finished())


if __name__ == "__main__":
    unittest.main()
