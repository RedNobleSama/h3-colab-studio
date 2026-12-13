"""Exercise real local FFmpeg with generated fixtures, never the user's library or any remote service."""
from __future__ import annotations

import array
import json
import shutil
import subprocess
import threading
import unittest
import wave
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from unittest.mock import patch

from h3_studio import config, jobs, media, postprocess as post, server
from tests.studio_test_case import StudioTestCase


class TestSubtitles(unittest.TestCase):
    def test_rendered_end_tolerance_never_relaxes_manual_editor_validation(self):
        srt = "1\n00:00:00,000 --> 00:00:01,066\n片尾\n"
        self.assertEqual(post.output_srt(srt, 1.062), srt.replace("066", "062"))
        with self.assertRaises(ValueError):
            post.normalize_srt(srt, 1.062)
        with self.assertRaises(ValueError):
            post.output_srt(srt, 1.000)

    def test_segment_estimates_keep_silences_and_skip_extension_source(self):
        job = {"extend": {"frames": 48}, "segments": [
            {"seconds": 2, "prompt": "她说：<d>[Chinese] 早安</d> <d>[English] Hello</d>"},
            {"seconds": 1, "prompt": "她沉默了。"},
            {"seconds": 1, "prompt": "他说“你好”。"},
        ]}
        srt = post.estimate_srt(job, 6)
        self.assertIn("00:00:02,000 --> 00:00:03,000\n早安", srt)
        self.assertIn("00:00:03,000 --> 00:00:04,000\nHello", srt)
        self.assertIn("00:00:05,000 --> 00:00:06,000\n你好", srt)
        self.assertEqual(post.normalize_srt(srt, 6), srt)
        repeated = {"prompt": "她说“好”", "segments": [{"prompt": "Render only part 她说“好”"}] * 3}
        self.assertEqual(post.estimate_srt(repeated, 6).count("好"), 1)
        self.assertEqual(post.estimate_srt({"prompt": "无声画面"}, 6), "")

    def test_validate_edited_srt(self):
        valid = "00:00:00.000 --> 00:00:01,000\r\nHello\r\nWorld"
        self.assertEqual(post.normalize_srt("\ufeff" + valid, 1),
                         "1\n00:00:00,000 --> 00:00:01,000\nHello\nWorld\n")
        for text in ("", "bad data", valid + "\n\n" + valid, valid.replace("01,000", "01,001"),
                     "00:00:00,100 --> 00:00:00,001\nHi", "1\n00:00:00,000 --> 00:00:01,000"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                post.normalize_srt(text, 1)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg")
class TestPostprocess(StudioTestCase):
    def setUp(self):
        super().setUp()
        self.source = config.OUTPUTS_DIR / "original.mp4"
        self.ffmpeg("-f", "lavfi", "-i", "color=c=black:s=192x108:r=24:d=1", "-f", "lavfi",
                    "-i", "sine=f=523:d=1", "-c:v", "libx264", "-c:a", "aac", self.source)
        self.original = self.source.read_bytes()
        self.job = dict(id="source", status="done", mode="text", project_id="demo", project_name="短片", character_id="portrait",
                        character_name="小夏", prompt="他说“你好”", seed=7, local_file=self.source.name,
                        worker_seconds=120, worker_runs=1)
        config.save_json(config.JOBS_PATH, [self.job])

    @staticmethod
    def ffmpeg(*args):
        return subprocess.run(["ffmpeg", "-nostdin", "-v", "error", *args], check=True,
                              capture_output=True, timeout=20).stdout

    def test_mixing_and_interpolation_make_independent_job(self):
        music = self.data_dir / "tonal.wav"
        self.ffmpeg("-f", "lavfi", "-i", "sine=f=880:d=0.25", music)
        track = jobs.add_asset_file(music)
        info = post.prepare("source", {})
        self.assertEqual(info["audio"], [{"id": track["id"], "name": track["name"]}])
        job = post.export_video("source", dict(original_volume=0, music_id=track["id"], voice_id=track["id"],
                                               music_volume=20, voice_volume=100, sharpen=True, interpolate=True,
                                               srt=info["srt"]))
        output = config.OUTPUTS_DIR / job["local_file"]
        self.assertNotEqual(output, self.source)
        self.assertEqual(self.source.read_bytes(), self.original)
        self.assertEqual(jobs._get_job(job["id"]), job)
        self.assertEqual(job["source_job_id"], "source")
        self.assertEqual(job["seconds"], 1)
        for key in ("worker_seconds", "worker_runs", "segments", "extend"):
            self.assertNotIn(key, job)
        for key in ("project_id", "project_name", "character_id", "character_name"):
            self.assertEqual(job[key], self.job[key])
        self.assertEqual(post.prepare(job["id"], {})["srt"], info["srt"])
        fps = subprocess.check_output(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                                       "stream=avg_frame_rate", "-of", "csv=p=0", output])
        self.assertEqual(fps.strip(), b"48/1")
        pcm = self.ffmpeg("-i", output, "-vn", "-ac", "1", "-ar", "8000", "-f", "s16le", "-")
        samples = array.array("h", pcm)
        # Voice ends after 250 ms, while the backing track loops to the end.
        self.assertGreater(max(samples[6000:7800]), 100)
        self.assertGreater(max(samples[200:1600]), 3 * max(samples[6000:7800]))
        jobs.delete_job(job["id"])
        self.assertFalse(output.exists())
        self.assertEqual(self.source.read_bytes(), self.original)

    def test_burn_and_portrait_crop_of_muted_source(self):
        available = self.ffmpeg("-filters").decode()
        if " subtitles " not in available:
            self.skipTest("FFmpeg without libass")
        text = "你好" if post._font_zh() else "Hello"
        srt = post.prepare("source", {"source": "lines", "text": text})["srt"]
        job = post.export_video("source", {"srt": srt, "burn": True, "canvas": "portrait", "fit": "cover",
                                            "original_volume": 0})
        output = config.OUTPUTS_DIR / job["local_file"]
        meta = media.probe_media(output, "video")
        self.assertFalse(meta["has_audio"])
        self.assertEqual((meta["width"], meta["height"]), (720, 1280))
        frame = self.ffmpeg("-ss", "0.5", "-i", output, "-frames:v", "1", "-pix_fmt", "gray", "-f", "rawvideo", "-")
        self.assertGreater(max(frame), 128)  # Glyphs were rendered onto the solid black source.
        self.assertEqual(self.source.read_bytes(), self.original)

    def test_reject_paths_invalid_jobs_and_bad_parameters(self):
        for params in ({"output": str(self.source)}, {"music_id": str(self.source)}, {"music_volume": -1},
                       {"voice_volume": 201}, {"sharpen": "yes"}, {"original_volume": False}, {"burn": True},
                       {"canvas": "size=1920x1080"}, {"fit": "crop;movie=other"}, {"srt": "missing timestamp"}):
            with self.subTest(params=params), self.assertRaises(ValueError):
                post.export_video("source", params)
        with patch.object(post, "_font_zh", return_value=None), self.assertRaisesRegex(ValueError, "中文字体"):
            post.export_video("source", {"burn": True, "srt": post.estimate_srt(self.job, 1)})
        with patch.object(post, "_whisper", return_value=None), self.assertRaisesRegex(ValueError, "whisper-cli"):
            post.prepare("source", {"source": "whisper"})
        for changes in (dict(mode="image"), dict(status="running"), dict(local_file="../original.mp4"),
                        dict(local_file=str(self.source)), dict(local_file="missing.mp4")):
            config.save_json(config.JOBS_PATH, [dict(self.job, **changes)])
            with self.assertRaises(ValueError):
                post.export_video("source", {})
        self.assertEqual(list(config.OUTPUTS_DIR.iterdir()), [self.source])
        self.assertEqual(self.source.read_bytes(), self.original)

    def test_save_failure_removes_only_new_output(self):
        with patch.object(jobs, "_record_job", side_effect=OSError("disk full")), self.assertRaises(OSError):
            post.export_video("source", {})
        self.assertEqual(list(config.OUTPUTS_DIR.iterdir()), [self.source])
        self.assertEqual(self.source.read_bytes(), self.original)

    def test_optional_whisper_cli_gets_local_mono_pcm_and_no_user_paths(self):
        invoke = post._run
        model = self.data_dir / "local model.bin"

        def fake_whisper(cmd, folder, label):
            if cmd[0] != "whisper-cli":
                return invoke(cmd, folder, label)
            self.assertEqual(cmd[cmd.index("-m") + 1], str(model))
            with wave.open(str(folder / "speech.wav"), "rb") as audio:
                self.assertEqual((audio.getframerate(), audio.getnchannels(), audio.getsampwidth()), (16000, 1, 2))
            (folder / "speech.srt").write_text("1\n00:00:00,000 --> 00:00:01,010\nHello", encoding="utf-8")

        with patch.object(post, "_whisper", return_value=("whisper-cli", model)), \
                patch.object(post, "_run", side_effect=fake_whisper):
            response = post.prepare("source", {"source": "whisper"})
        self.assertTrue(response["can_transcribe"])
        self.assertEqual(response["srt"], "1\n00:00:00,000 --> 00:00:01,000\nHello\n")
        self.assertFalse(list(config.TMP_DIR.iterdir()))

    def test_waveform_windows_reflect_audio_timing_and_ignore_short_audio_tail(self):
        self.ffmpeg("-y", "-f", "lavfi", "-i", "color=c=black:s=64x64:r=8:d=32", "-f", "lavfi",
                    "-i", "sine=f=500:d=31", "-af", "volume=0:enable='between(t,0,0.5)+between(t,29,30.5)'",
                    "-c:v", "libx264", "-c:a", "aac", self.source)
        info = post.prepare("source", {})
        args = {"source_stamp": info["source_stamp"], "start_ms": 0}
        first = post.waveform("source", args)
        self.assertEqual((first["start_ms"], first["end_ms"], first["step_ms"]), (0, 30000, 20))
        self.assertEqual(len(first["peaks"]), 1500)
        self.assertEqual(max(first["peaks"][:20]), 0)
        self.assertGreater(min(first["peaks"][30:900]), 10)
        last = post.waveform("source", dict(args, start_ms=30000))
        self.assertEqual((last["start_ms"], last["end_ms"]), (30000, 32000))
        self.assertEqual(len(last["peaks"]), 100)
        self.assertEqual(max(last["peaks"][:20]), 0)
        self.assertGreater(min(last["peaks"][30:45]), 10)
        self.assertEqual(max(last["peaks"][60:]), 0)
        tail = post.waveform("source", dict(args, start_ms=31500))
        self.assertEqual(tail["peaks"], [0] * 25)
        self.assertEqual(post.waveform("source", dict(args, start_ms=31999))["peaks"], [0])
        self.assertFalse(list(config.TMP_DIR.iterdir()))

    def test_waveform_rejects_changes_invalid_positions_and_silent_video(self):
        args = {"source_stamp": post.prepare("source", {})["source_stamp"], "start_ms": 0}
        for change in [dict(start_ms=-1), dict(start_ms=1000), dict(start_ms=True), dict(start_ms=.1),
                       dict(source_stamp="wrong"), dict(path="x.wav")]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                post.waveform("source", dict(args, **change))
        run = post._run

        def replace(*a, **kw):
            run(*a, **kw)
            self.source.write_bytes(self.original)

        with patch.object(post, "_run", side_effect=replace), self.assertRaisesRegex(ValueError, "变化"):
            post.waveform("source", args)
        self.ffmpeg("-y", "-f", "lavfi", "-i", "color=c=black:s=64x64:r=8:d=1", "-c:v", "libx264", self.source)
        args.update(source_stamp=post.prepare("source", {})["source_stamp"])
        with self.assertRaisesRegex(ValueError, "没有音轨"):
            post.waveform("source", args)
        self.assertFalse(list(config.TMP_DIR.iterdir()))

    def test_http_prepare_validate_and_export(self):
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.StudioHandler)
        self.addCleanup(httpd.server_close)
        thread = threading.Thread(target=httpd.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(httpd.shutdown)
        connection = HTTPConnection(*httpd.server_address, timeout=10)
        self.addCleanup(connection.close)

        def request(action, body, expected=200):
            connection.request("POST", "/api/jobs/source/post/" + action, json.dumps(body))
            response = connection.getresponse()
            result = json.load(response)
            self.assertEqual(response.status, expected, result)
            self.assertEqual(result["ok"], expected == 200)
            return result

        info = request("prepare", {})
        self.assertEqual(info["source"], "dialogue")
        peaks = request("waveform", dict(source_stamp=info["source_stamp"], start_ms=500))
        self.assertEqual(len(peaks["peaks"]), 25)
        self.assertGreater(min(peaks["peaks"]), 5)
        request("waveform", dict(source_stamp="bad", start_ms=0), expected=400)
        self.assertIn("你好", info["srt"])
        edited = request("prepare", {"source": "lines", "text": "第一行\n第二行"})["srt"]
        self.assertIn("00:00:00,500 --> 00:00:01,000", edited)
        self.assertEqual(request("prepare", {"source": "srt", "text": edited})["srt"], edited)
        request("prepare", {"source": "lines", "text": edited}, expected=400)
        request("export", {"original_volume": 300}, expected=400)
        result = request("export", {"canvas": "landscape", "srt": edited})["job"]
        self.assertEqual((result["width"], result["height"]), (1280, 720))
        self.assertEqual(result["postprocess"]["srt"], edited)
