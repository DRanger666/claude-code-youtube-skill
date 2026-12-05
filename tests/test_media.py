import fcntl
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import media
import store


def finished(returncode=0, stdout=b"", stderr=b""):
    return subprocess.CompletedProcess([], returncode, stdout, stderr)


class StoreTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name) / "store"
        self.enterContext(mock.patch.dict(os.environ, {"YOUTUBE_STORE": str(self.root)}))
        self.enterContext(mock.patch.object(media.shutil, "which", lambda name: f"/bin/{name}"))
        # Plenty of free disk, unless a test says otherwise.
        self.enterContext(mock.patch.object(media.store.shutil, "disk_usage",
                                            lambda path: SimpleNamespace(free=10**12)))

    def media(self, video="DStYkSO4Cc0"):
        return self.root / "video_data" / f"yt-{video}" / "media"

    def keep(self, video="DStYkSO4Cc0", names=("video.mp4", "audio.webm")):
        folder = self.media(video)
        folder.mkdir(parents=True)
        for name in names:
            (folder / name).write_bytes(b"kept")
        return folder


DETAILS = {"id": "DStYkSO4Cc0", "title": "A talk", "channel": "A channel", "duration": 600,
           "requested_downloads": [{"format_id": "136", "filesize": 30_000_000},
                                   {"format_id": "251", "filesize_approx": 10_000_000}]}


class FetchTests(StoreTest):
    """yt-dlp, uv and the network stood in for by a fake run()."""

    def setUp(self):
        super().setUp()
        self.commands = []

    def fake_run(self, downloads, versions=("2026.10.26",), files=("avc1.4d401f=136.mp4", "none=251.webm"),
                 details=DETAILS):
        """downloads: per download attempt, True to succeed (writing files) or an error line. Reading the
        details succeeds unless details is None."""
        downloads, versions = list(downloads), list(versions)

        def run(command):
            if command[0] == "/bin/uv":
                self.commands.append("upgrade")
                return finished()
            if command[1] == "--version":
                self.commands.append("--version")
                return finished(stdout=(versions.pop(0) if len(versions) > 1 else versions[0]).encode() + b"\n")
            if "--dump-single-json" in command:
                self.commands.append("details")
                self.details_command = command
                if details is None:
                    return finished(1, stderr=b"ERROR: Sign in to confirm\n")
                return finished(stdout=json.dumps(details).encode())
            self.commands.append("download")
            self.download_command = command
            outcome = downloads.pop(0)
            if outcome is True:
                folder = Path(command[command.index("-o") + 1]).parent
                for name in files:
                    (folder / name).write_bytes(name.encode())
                return finished()
            return finished(1, stderr=f"WARNING: noise\nERROR: {outcome}\n".encode())
        return run

    def fetch(self, run, log=None, **options):
        self.record = {}
        options.setdefault("watch", run)
        return media.fetch("DStYkSO4Cc0", self.record, run=run, log=log or (lambda line: None), **options)

    def test_details_are_read_first_then_both_files_downloaded_from_them_and_kept(self):
        video, audio = self.fetch(self.fake_run([True]))
        folder = self.media()
        self.assertEqual((video, audio), (folder / "video.mp4", folder / "audio.webm"))
        self.assertEqual((video.read_bytes(), audio.read_bytes()), (b"avc1.4d401f=136.mp4", b"none=251.webm"))
        self.assertEqual(self.commands, ["--version", "details", "download"])
        self.assertEqual(self.details_command[-1], "https://www.youtube.com/watch?v=DStYkSO4Cc0")
        self.assertNotIn("https://www.youtube.com/watch?v=DStYkSO4Cc0", self.download_command)
        self.assertIn("--load-info-json", self.download_command)
        self.assertEqual(self.download_command[self.download_command.index("-f") + 1], "bv[height<=720],ba")
        self.assertEqual(self.details_command[self.details_command.index("-f") + 1], "bv[height<=720],ba")
        self.assertEqual(self.record, {"downloaded": True, "formats": "bv[height<=720],ba", "yt_dlp": "2026.10.26",
                                       "size": {"bytes": 40_000_000, "estimated": False},
                                       "files": {"video": str(video), "audio": str(audio)}})
        info = json.loads((folder.parent / "info.json").read_text())
        self.assertEqual({key: info[key] for key in ("title", "channel", "duration")}, {
            "title": "A talk", "channel": "A channel", "duration": 600})
        self.assertIsInstance(info["last_used"], int)
        self.assertEqual(sorted(path.name for path in self.root.iterdir() if not path.name.endswith(".lock")),
                         ["README.md", "settings.json", "video_data"])

    def test_kept_files_are_used_without_running_anything_and_the_use_is_noted(self):
        folder = self.keep()
        self.assertEqual(self.fetch(self.fake_run([])), (folder / "video.mp4", folder / "audio.webm"))
        self.assertEqual(self.commands, [])
        self.assertFalse(self.record["downloaded"])
        self.assertIn("last_used", json.loads((folder.parent / "info.json").read_text()))

    def test_a_transcript_needs_only_the_kept_audio(self):
        folder = self.keep(names=("audio.webm",))
        self.assertEqual(self.fetch(self.fake_run([]), need_video=False), (None, folder / "audio.webm"))
        self.assertEqual(self.record["files"], {"video": None, "audio": str(folder / "audio.webm")})

    def test_a_transcript_downloads_the_audio_track_alone(self):
        details = {**DETAILS, "requested_downloads": [{"format_id": "251", "filesize_approx": 10_000_000}]}
        video, audio = self.fetch(self.fake_run([True], files=("none=251.webm",), details=details), need_video=False)
        folder = self.media()
        self.assertEqual((video, audio), (None, folder / "audio.webm"))
        self.assertEqual(sorted(path.name for path in folder.iterdir()), ["audio.webm"])
        self.assertEqual(self.download_command[self.download_command.index("-f") + 1], "ba")
        self.assertEqual(self.details_command[self.details_command.index("-f") + 1], "ba")
        self.assertEqual(self.record["size"], {"bytes": 10_000_000, "estimated": False})
        self.assertEqual(json.loads((folder.parent / "info.json").read_text())["title"], "A talk")

    def test_an_audio_download_without_a_size_is_estimated_at_the_audio_rate(self):
        details = {**DETAILS, "requested_downloads": [{"format_id": "251"}]}
        self.fetch(self.fake_run([True], files=("none=251.webm",), details=details), need_video=False)
        self.assertEqual(self.record["size"], {"bytes": 10 * store.AUDIO_MB_PER_MINUTE * 1e6, "estimated": True})

    def test_an_audio_download_keeps_a_kept_video_stream(self):
        folder = self.keep(names=("video.mp4",))
        video, audio = self.fetch(self.fake_run([True], files=("none=251.webm",)), need_video=False)
        self.assertEqual((video, audio), (folder / "video.mp4", folder / "audio.webm"))
        self.assertEqual(video.read_bytes(), b"kept")

    def test_an_audio_download_that_brings_a_video_file_fails_and_keeps_nothing(self):
        with self.assertRaisesRegex(media.MediaError, r"expected one audio file, got"):
            self.fetch(self.fake_run([True, True]), need_video=False)
        self.assertFalse(self.media().exists())

    def test_a_question_on_a_video_kept_as_audio_only_downloads_both_again(self):
        self.keep(names=("audio.webm",))
        video, audio = self.fetch(self.fake_run([True]))
        self.assertEqual(sorted(path.name for path in video.parent.iterdir()), ["audio.webm", "video.mp4"])
        self.assertEqual(audio.read_bytes(), b"none=251.webm")
        self.assertTrue(self.record["downloaded"])

    def test_a_download_without_both_files_fails_and_leaves_nothing(self):
        with self.assertRaisesRegex(media.MediaError, r"expected one video and one audio file, got \['none=251.webm'\]"):
            self.fetch(self.fake_run([True, True], files=("none=251.webm",)))
        self.assertFalse(self.media().exists())
        self.assertEqual([path.name for path in self.root.iterdir() if path.name.startswith(".download")], [])

    def test_a_failed_download_upgrades_yt_dlp_and_tries_again(self):
        video, _ = self.fetch(self.fake_run(["Sign in to confirm", True], versions=["2026.10.26", "2026.12.03"]))
        self.assertTrue(video.exists())
        self.assertEqual(self.commands, ["--version", "details", "download", "upgrade", "--version", "details",
                                         "download"])
        self.assertEqual(self.record["upgraded"], {"from": "2026.10.26", "to": "2026.12.03"})
        self.assertEqual(self.record["yt_dlp"], "2026.12.03")

    def test_details_that_cannot_be_read_are_reported_after_an_upgrade(self):
        with self.assertRaisesRegex(media.MediaError,
                                    r"^yt-dlp 2026\.10\.26 could not download the video: ERROR: Sign in to confirm$"):
            self.fetch(self.fake_run([], details=None))
        self.assertEqual(self.commands, ["--version", "details", "upgrade", "--version"])

    def test_when_no_newer_yt_dlp_exists_the_error_is_reported(self):
        with self.assertRaisesRegex(media.MediaError,
                                    r"^yt-dlp 2026\.10\.26 could not download the video: ERROR: Video unavailable$"):
            self.fetch(self.fake_run(["Video unavailable"]))
        self.assertEqual(self.commands, ["--version", "details", "download", "upgrade", "--version"])
        self.assertFalse(self.media().exists())

    def test_a_failure_after_upgrading_names_the_new_version(self):
        with self.assertRaisesRegex(media.MediaError, r"^yt-dlp 2026\.12\.03 could not download"):
            self.fetch(self.fake_run(["Private video", "Private video"], versions=["2026.10.26", "2026.12.03"]))

    def test_a_missing_yt_dlp_says_how_to_install_it(self):
        with mock.patch.object(media.shutil, "which", lambda name: None), \
                self.assertRaisesRegex(media.MediaError, r"yt-dlp is not installed; install it with: uv tool"):
            self.fetch(self.fake_run([]))

    def test_a_video_over_the_kept_media_limit_is_not_downloaded(self):
        (self.root).mkdir(parents=True)
        (self.root / "settings.json").write_text(json.dumps({"max_media_gb": 0.001}))
        with self.assertRaisesRegex(media.store.StoreError, r"^Not downloaded: this video \(10 min\) would add "
                                    r"40 MB to the 0 MB of kept media, over the 0.001 GB limit"):
            self.fetch(self.fake_run([]))
        self.assertEqual(self.commands, ["--version", "details"])
        self.assertFalse(self.media().exists())

    def test_the_user_may_allow_one_download_over_the_kept_media_limit(self):
        self.root.mkdir(parents=True)
        (self.root / "settings.json").write_text(json.dumps({"max_media_gb": 0.001}))
        video, _ = self.fetch(self.fake_run([True]), allow_over_limit=True)
        self.assertTrue(video.exists())

    def test_a_download_that_would_leave_too_little_free_disk_is_refused_even_when_allowed(self):
        with mock.patch.object(media.store.shutil, "disk_usage",
                               lambda path: SimpleNamespace(free=5_030_000_000)), \
                self.assertRaisesRegex(media.store.StoreError, r"^Not downloaded: this video \(10 min, 40 MB\) "
                                       r"would leave 4,990 MB free on the disk, under the 5 GB minimum"):
            self.fetch(self.fake_run([]), allow_over_limit=True)
        self.assertEqual(self.commands, ["--version", "details"])

    def test_without_sizes_from_youtube_the_size_is_estimated_high_from_the_length(self):
        self.root.mkdir(parents=True)
        (self.root / "settings.json").write_text(json.dumps({"max_media_gb": 0.05}))
        details = {key: value for key, value in DETAILS.items() if key != "requested_downloads"}
        with self.assertRaisesRegex(media.store.StoreError, r"would add about 90 MB, estimated from its length, to"):
            self.fetch(self.fake_run([], details=details))
        self.assertEqual(self.record["size"], {"bytes": 90_000_000, "estimated": True})

    def test_a_download_running_elsewhere_is_waited_for_and_then_used(self):
        self.root.mkdir(parents=True)
        logged, result = [], {}
        with open(self.root / ".media.lock", "w") as other:  # another process downloading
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


    def test_the_download_itself_runs_watched_and_the_details_do_not(self):
        fake = self.fake_run([True])
        watched = []
        self.fetch(fake, watch=lambda command: watched.append(command) or fake(command))
        self.assertEqual(self.commands, ["--version", "details", "download"])
        self.assertEqual(len(watched), 1)
        self.assertIn("--load-info-json", watched[0])

    def test_a_stopped_download_is_reported_with_the_reason(self):
        stalled = finished(-9, stderr=b"ERROR: yt-dlp downloaded nothing for 120 seconds, so it was stopped\n")
        fake = self.fake_run([])
        with self.assertRaisesRegex(media.MediaError, r"could not download the video: ERROR: yt-dlp downloaded "
                                                      r"nothing for 120 seconds, so it was stopped$"):
            self.fetch(fake, watch=lambda command: stalled)


FAKE_YT_DLP = """#!{python}
import json, os, sys, time
open(os.environ["FAKE_ARGS"], "w").write(json.dumps(sys.argv[1:]))
for kind, value in json.loads(os.environ["FAKE_PLAN"]):
    if kind == "sleep":
        time.sleep(value)
    elif kind == "exit":
        sys.exit(value)
    else:
        print(value, file=sys.stdout if kind == "out" else sys.stderr, flush=True)
"""


def progress(count, status="downloading"):
    return ["out", "PROGRESS " + json.dumps({"status": status, "downloaded_bytes": count})]


def step(status, name):
    return ["err", "POSTPROCESS " + json.dumps({"status": status, "postprocessor": name})]


class WatchTests(unittest.TestCase):
    """watch() on a fake yt-dlp that prints progress lines on a timetable, with the limits shortened to a
    second or two."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.folder = Path(directory.name)
        self.program = self.folder / "yt-dlp"
        self.program.write_text(FAKE_YT_DLP.format(python=sys.executable))
        self.program.chmod(0o755)

    def watch(self, plan, stall=1.0, fixup=2.0):
        args = self.folder / "args.json"
        with mock.patch.dict(os.environ, {"FAKE_PLAN": json.dumps(plan), "FAKE_ARGS": str(args)}):
            began = time.monotonic()
            result = media.watch([str(self.program), "--load-info-json", "d.json"], stall, fixup)
            self.seconds = time.monotonic() - began
        self.args = json.loads(args.read_text())
        return result

    def test_progress_options_go_before_the_command_and_progress_lines_are_not_returned(self):
        result = self.watch([progress(10), ["err", "WARNING: noise"], step("started", "MoveFiles"),
                             step("finished", "MoveFiles"), ["exit", 0]])
        self.assertEqual(self.args, [*media.PROGRESS, "--load-info-json", "d.json"])
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, b"", b"WARNING: noise\n"))

    def test_a_download_that_keeps_counting_runs_past_the_stall_limit(self):
        plan = [progress(n) for n in range(0, 9)]
        plan = [item for line in plan for item in (line, ["sleep", 0.3])] + [["exit", 0]]
        result = self.watch(plan)
        self.assertEqual(result.returncode, 0)
        self.assertGreater(self.seconds, 2.4)

    def test_a_count_that_drops_for_the_next_file_is_progress(self):
        plan = [progress(400), ["sleep", 0.7], progress(500, "finished"), ["sleep", 0.7], progress(0),
                ["sleep", 0.7], progress(300), ["sleep", 0.7], ["exit", 0]]
        self.assertEqual(self.watch(plan).returncode, 0)

    def test_a_count_that_stops_changing_is_stopped_after_the_stall_limit(self):
        plan = [progress(100), *[item for _ in range(20) for item in (["sleep", 0.25], progress(100))],
                ["exit", 0]]
        result = self.watch(plan)
        self.assertEqual(result.returncode, -9)
        self.assertEqual(result.stderr.decode().splitlines()[-1],
                         "ERROR: yt-dlp downloaded nothing for 1.0 seconds, so it was stopped")
        self.assertLess(self.seconds, 2.5)

    def test_lines_without_a_byte_count_are_not_progress(self):
        plan = [["out", 'PROGRESS {"status": "downloading", "downloaded_bytes": null}'], ["sleep", 5], ["exit", 0]]
        result = self.watch(plan)
        self.assertEqual(result.returncode, -9)
        self.assertIn("(it reported no byte count at all)", result.stderr.decode())

    def test_a_fix_up_longer_than_the_stall_limit_is_left_to_finish(self):
        plan = [progress(100), step("started", "FixupM4a"), ["sleep", 1.6], step("finished", "FixupM4a"),
                ["sleep", 0.5], ["exit", 0]]
        self.assertEqual(self.watch(plan).returncode, 0)

    def test_a_fix_up_past_its_own_limit_is_stopped(self):
        plan = [progress(100), step("started", "FixupM3u8"), ["sleep", 6], ["exit", 0]]
        result = self.watch(plan)
        self.assertEqual(result.returncode, -9)
        self.assertEqual(result.stderr.decode().splitlines()[-1],
                         "ERROR: yt-dlp's FixupM3u8 step (ffmpeg repackaging the downloaded file) ran longer "
                         "than 2.0 seconds, so it was stopped")
        self.assertLess(self.seconds, 3.5)

    def test_a_failed_download_returns_its_own_error(self):
        result = self.watch([progress(10), ["err", "ERROR: HTTP Error 403"], ["exit", 1]])
        self.assertEqual((result.returncode, result.stderr), (1, b"ERROR: HTTP Error 403\n"))


class CutVideoTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(mock.patch.object(media.shutil, "which", lambda name: f"/bin/{name}"))
        self.commands = []

    def fake_run(self, length=b"2731.63\n", returncode=0):
        def run(command):
            self.commands.append(command)
            if command[0] == "/bin/ffprobe":
                return finished(stdout=length)
            if returncode == 0:
                Path(command[-1]).write_bytes(b"mp4 clip")
            return finished(returncode, stderr=b"ERROR: broken\n")
        return run

    def test_the_clip_is_cut_from_both_files_at_360p_with_mono_sound(self):
        clip = media.cut_video(Path("v.mp4"), Path("a.webm"), 2520, 2640, run=self.fake_run())
        self.assertEqual(clip, b"mp4 clip")
        command = " ".join(self.commands[-1])
        self.assertIn("-ss 2520 -t 120 -i v.mp4 -ss 2520 -t 120 -i a.webm -map 0:v:0 -map 1:a:0", command)
        self.assertIn("-vf scale=-2:360 -c:v libx264 -crf 30", command)
        self.assertIn(f"-c:a aac -ac 1 -b:a {media.AUDIO_BITRATE}", command)

    def test_a_clip_past_the_end_is_refused_before_cutting(self):
        with self.assertRaisesRegex(media.MediaError, r"^The clip from 2732s is past the end of the video \(2732s\)$"):
            media.cut_video(Path("v.mp4"), Path("a.webm"), 2732, 2800, run=self.fake_run())
        self.assertEqual([command[0] for command in self.commands], ["/bin/ffprobe"])

    def test_a_failed_cut_is_reported(self):
        with self.assertRaisesRegex(media.MediaError, r"^ffmpeg could not cut the clip: ERROR: broken$"):
            media.cut_video(Path("v.mp4"), Path("a.webm"), 0, 60, run=self.fake_run(returncode=1))

    def test_an_unreadable_length_is_reported(self):
        with self.assertRaisesRegex(media.MediaError, r"^ffprobe could not read the length of v.mp4"):
            media.duration(Path("v.mp4"), run=self.fake_run(length=b"N/A\n"))


class CutStillsTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(mock.patch.object(media.shutil, "which", lambda name: f"/bin/{name}"))
        self.commands = []

    def fake_run(self, length=b"2731.63\n", write=True):
        def run(command):
            self.commands.append(command)
            if command[0] == "/bin/ffprobe":
                return finished(stdout=length)
            if write:
                Path(command[-1]).write_bytes(f"frame at {command[command.index('-ss') + 1]}".encode())
            return finished()
        return run

    def test_a_few_stills_are_cut_as_png_in_time_order_without_duplicates(self):
        mime, stills = media.cut_stills(Path("v.mp4"), [2532.5, 2531, 2532.5], run=self.fake_run())
        self.assertEqual(mime, "image/png")
        self.assertEqual(stills, [(2531, b"frame at 2531"), (2532.5, b"frame at 2532.5")])
        self.assertIn("-ss 2531 -i v.mp4 -frames:v 1", " ".join(self.commands[1]))
        self.assertTrue(self.commands[1][-1].endswith(".png"))

    def test_more_than_ten_stills_are_cut_as_high_quality_jpeg(self):
        mime, stills = media.cut_stills(Path("v.mp4"), list(range(11)), run=self.fake_run())
        self.assertEqual((mime, len(stills)), ("image/jpeg", 11))
        self.assertIn("-frames:v 1 -q:v 2", " ".join(self.commands[1]))
        self.assertTrue(self.commands[1][-1].endswith(".jpg"))

    def test_times_past_the_end_are_refused_before_cutting(self):
        with self.assertRaisesRegex(media.MediaError,
                                    r"^Stills at 2731.63s, 3000s are past the end of the video \(2732s\)$"):
            media.cut_stills(Path("v.mp4"), [10, 2731.63, 3000], run=self.fake_run())
        self.assertEqual([command[0] for command in self.commands], ["/bin/ffprobe"])

    def test_a_still_that_comes_out_empty_is_reported(self):
        with self.assertRaisesRegex(media.MediaError, r"^ffmpeg could not cut the still at 2731s: exit status 0$"):
            media.cut_stills(Path("v.mp4"), [2731], run=self.fake_run(write=False))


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
