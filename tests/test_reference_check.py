"""Reference selection, upload-free budget calculations and user-facing entry points."""
from contextlib import redirect_stdout
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import io
import json
import threading
from unittest.mock import patch

from PIL import Image

from h3_studio import cli, config, jobs, reference_check, server
from tests.studio_test_case import StudioTestCase


class TestReferenceCheck(StudioTestCase):
    def setUp(self):
        super().setUp()
        self.assets = {}

    def add(self, aid, kind="image", duration=None, **extra):
        name = aid + {"image": ".png", "video": ".mp4", "audio": ".wav"}[kind]
        (config.LIBRARY_DIR / name).touch()
        self.assets[aid] = dict(id=aid, kind=kind, file=name, name=name, duration=duration, **extra)
        config.save_json(config.ASSETS_PATH, list(self.assets.values()))
        return aid

    def take(self, **req):
        return reference_check.inspect({"mode": "ref", **req})["takes"][0]

    def test_cast_and_mentioned_assets_use_model_order_without_duplicate_voices(self):
        self.add("voice", "audio", 6)
        self.add("profile")
        self.add("lead", character_profile=dict(name="林", views={"full": "profile"}, voice_id="voice"))
        self.add("partner", character_profile=dict(name="张"))
        self.add("unused", "video", 31)
        self.add("second", "video", 7)
        self.add("third", "video", 8)
        result = self.take(tray=list(self.assets), character_id="lead", co_star_ids=["partner"],
                           prompt="@视频3 @视频2 @视频3 说 @音频1")
        rows = result["references"]
        self.assertEqual([(r["id"], r["tag"], r["label"]) for r in rows], [
            ("lead", "@图片1", "<Picture 1>"), ("partner", "@图片2", "<Picture 2>"),
            ("profile", "", "<Picture 3>"), ("third", "@视频3", "<Video 1>"),
            ("second", "@视频2", "<Video 2>"), ("voice", "@音频1", "<Audio 1>"),
        ])
        self.assertIn("配角", rows[1]["role"])
        self.assertIn("全身", rows[2]["role"])
        self.assertIn("声音", rows[-1]["role"])
        self.assertEqual(result["durations"], {"video": 15, "audio": 6})
        self.assertFalse(result["warnings"])
        self.assertNotIn("local_path", str(result))

    def test_batch_uses_one_snapshot_and_does_not_sum_across_takes(self):
        self.add("a", "video", 12)
        self.add("b", "video", 10)
        self.add("c", "audio", 15)
        req = dict(mode="ref", tray=list(self.assets), prompt="忽略这一行 @音频2",
                   prompts=["使用 @视频1 @音频1", "使用 @视频2", "全部素材"])
        with patch.object(jobs, "list_assets", wraps=jobs.list_assets) as read:
            first, second, third = reference_check.inspect(req)["takes"]
            read.assert_called_once()
        self.assertFalse(first["warnings"] or second["warnings"])
        self.assertEqual(third["durations"], {"video": 22, "audio": 15})
        self.assertIn("7 秒", third["warnings"][0])
        with self.assertRaisesRegex(ValueError, "第 2 条.*视频3"):
            reference_check.inspect(dict(req, prompts=["第一条", "@视频3"]))
        with self.assertRaisesRegex(ValueError, "2–8"):
            reference_check.inspect(dict(req, prompts=["only"]))

    def test_file_budget_reserves_exactly_one_tail_and_ignores_full_extension_runtime(self):
        images = [self.add(str(n)) for n in range(8)]
        videos = [self.add("v" + str(n), "video", 5) for n in range(3)]
        audio = self.add("a", "audio", 15)
        tray = [*images, *videos, audio]
        self.assertFalse(self.take(tray=tray)["warnings"])
        req = dict(tray=tray, segmented=True)
        self.assertEqual(self.take(**req)["peak_files"], 13)
        self.assertIn("13 份", self.take(**req)["warnings"][0])
        source = self.add("source", "video", 600)
        with patch.object(jobs, "extract_last_frame") as extract:
            for segmented in (False, True):
                result = self.take(tray=[*tray, {"id": source, "extend": True}], segmented=segmented)
                self.assertEqual(result["peak_files"], 13)
                self.assertEqual(result["tail_label"], "<Picture 9>")
                self.assertEqual(result["durations"], {"audio": 15, "video": 15})
                self.assertEqual(result["extension"], "source.mp4")
            extract.assert_not_called()
        with self.assertRaisesRegex(ValueError, "预留"):
            self.take(tray=[*images, self.add("extra")], segmented=True)

    def test_known_unknown_and_subsecond_durations(self):
        tray = [self.add("a", "audio", 1), self.add("b", "audio", 25), self.add("c", "video")]
        result = self.take(tray=tray)
        self.assertEqual(result["durations"], {"audio": 26, "video": None})
        self.assertEqual(len(result["warnings"]), 4)
        self.assertIn("未知", str(result["warnings"]))
        tray = [self.add(str(i), "video", seconds) for i, seconds in enumerate([5.041667, 5.041667, 4.916666])]
        self.assertFalse(self.take(tray=tray)["warnings"])

    def test_solo_shots_never_sum_disjoint_voices_or_warn_about_unused_files(self):
        for actor, seconds in (("a", 10), ("b", 10), ("c", None)):
            voice = self.add(actor + "_voice", "audio", seconds)
            self.add(actor, character_profile=dict(name=actor, voice_id=voice))
        a, b, c = (dict(subject=i) for i in (1, 2, 3))
        req = dict(character_id="a", co_star_ids=["b", "c"], segmented=True, seconds=30,
                   segment_prompts=["问好", "回应", "窗外"])
        result = self.take(**req, shot_cast=[[a], [b], []])
        self.assertEqual(result["durations"], {"audio": 10})
        self.assertEqual(result["peak_files"], 3)
        self.assertFalse(result["warnings"])
        self.assertEqual(result["shot_references"][1], ["<Picture 2>", "<Audio 2>"])
        first, second, cut = result["shot_usage"]
        self.assertEqual(second["render_labels"], ["<Picture 1>", "<Audio 1>"])
        self.assertEqual([s["peak_files"] for s in (first, second, cut)], [2, 3, 1])
        self.assertEqual([s["tail_label"] for s in (first, second, cut)], [None, "<Picture 2>", "<Picture 1>"])
        self.assertEqual(cut["subjects"], [])
        self.assertEqual(cut["durations"], {})
        both = self.take(**req, shot_cast=[[a, b], [b], [a, b]])
        self.assertEqual(both["durations"], {"audio": 20})
        self.assertEqual(both["peak_files"], 5)
        self.assertEqual(len(both["warnings"]), 1)
        self.assertRegex(both["warnings"][0], "第 1、3 段.*20 秒.*5 秒")
        uncertain = self.take(**req, shot_cast=[[a], [c], []])
        self.assertIsNone(uncertain["durations"]["audio"])
        self.assertRegex(uncertain["warnings"][0], "第 2 段.*未知")

    def test_ninth_picture_allowed_only_without_a_tail_and_only_for_that_shot(self):
        for actor in ("a", "b", "c"):
            self.add(actor, character_profile=dict(name=actor))
        tray = [self.add("s" + str(n)) for n in range(6)]
        a = dict(subject=1)
        req = dict(character_id="a", co_star_ids=["b", "c"], tray=tray, seconds=20,
                   segmented=True, segment_prompts=["三人见面", "独自走开"])
        result = self.take(**req, shot_cast=[None, [a]])
        first, second = result["shot_usage"]
        self.assertIsNone(first["subjects"])
        self.assertEqual(first["peak_files"], 9)
        self.assertEqual(second["tail_label"], "<Picture 8>")
        self.assertEqual(second["peak_files"], 8)
        with self.assertRaisesRegex(ValueError, "第 2 段.*预留"):
            self.take(**req, shot_cast=[[a], None])
        tray.append({"id": self.add("original", "video", 80), "extend": True})
        with self.assertRaisesRegex(ValueError, "第 1 段.*预留"):
            self.take(**req, shot_cast=[None, [a]])
        with patch.object(jobs, "extract_last_frame") as extract:
            result = self.take(**req, shot_cast=[[a], []])
            self.assertEqual(result["shot_usage"][0]["tail_label"], "<Picture 8>")
            self.assertEqual(result["shot_usage"][1]["tail_label"], "<Picture 7>")
            extract.assert_not_called()

    def test_per_shot_mixed_budget_counts_only_active_bindings_and_one_still(self):
        for actor in ("a", "b", "c"):
            voice = self.add(actor + "_voice", "audio", 4)
            face = self.add(actor + "_face")
            self.add(actor, character_profile=dict(name=actor, views={"left": face}, voice_id=voice))
        tray = [self.add("v" + str(n), "video", 4) for n in range(3)]
        req = dict(character_id="a", co_star_ids=["b", "c"], tray=tray, seconds=20,
                   segmented=True, segment_prompts=["见面", "打招呼"])
        result = self.take(**req, shot_cast=[None, [dict(subject=1)]])
        self.assertEqual(result["peak_files"], 12)
        self.assertEqual(result["durations"], {"audio": 12, "video": 12})
        self.assertFalse(result["warnings"])
        self.assertEqual(result["shot_usage"][1]["render_labels"],
                         ["<Picture 1>", "<Picture 2>", "<Video 1>", "<Video 2>", "<Video 3>", "<Audio 1>"])
        result = self.take(**req, shot_cast=[[], None])
        self.assertEqual(result["peak_files"], 13)
        self.assertRegex(result["warnings"][0], "第 2 段.*13 份")

    def test_stale_and_missing_references_are_actionable(self):
        lead = self.add("hero", character_profile=dict(name="主角", description="浅色风衣"))
        with self.assertRaisesRegex(ValueError, "人物外观"):
            self.take(character_id=lead, expected_cast=[])
        (config.LIBRARY_DIR / "hero.png").unlink()
        with self.assertRaisesRegex(ValueError, "hero.png"):
            self.take(tray=[lead])
        for bad in ([None], [{}], 1, [{"id": []}]):
            with self.subTest(tray=bad), self.assertRaises(ValueError):
                self.take(tray=bad)
        with self.assertRaisesRegex(ValueError, "参考视频"):
            self.take(mode="text")

    def test_check_only_imports_to_local_library_without_director_llm_or_submission(self):
        image = self.data_dir / "actor.png"
        Image.new("RGB", (16, 16), "teal").save(image)
        out = io.StringIO()
        with patch.object(cli, "run_rewrite") as rw, patch.object(cli, "_submit") as submit, \
                patch.object(cli.direction, "director_target") as director, redirect_stdout(out):
            result = cli.main(["video", "--check-only", "--character", str(image), "--prompt", "主角回眸",
                               "--rewrite", "--segmented", "--seconds", "30", "--auto-direct"])
            self.assertEqual(result, 0)
            take = json.loads(out.getvalue())["takes"][0]
            self.assertEqual(take["references"][0]["name"], "actor.png")
            self.assertEqual(take["tail_label"], "<Picture 2>")
            for service in (rw, submit, director):
                service.assert_not_called()
        self.assertEqual(len(jobs.list_assets()), 1)
        self.assertFalse(jobs.list_jobs())

    def test_unconverted_tag_in_final_prompt_stops_before_reference_upload(self):
        tray = [self.add("a", "video", 5), self.add("b", "video", 5)]
        req = dict(mode="ref", tray=tray, final_prompt="match @视频2", colab_url="https://worker.invalid")
        with patch.object(jobs, "COMFY") as client, self.assertRaisesRegex(ValueError, "主描述"):
            jobs.submit_video_job(req)
        self.assertFalse(client.mock_calls)
        self.assertFalse(jobs.list_jobs())

    def test_local_http_check_is_read_only_and_never_discloses_paths(self):
        self.add("recording", "audio", 18)
        with ThreadingHTTPServer(("127.0.0.1", 0), server.StudioHandler) as httpd:
            thread = threading.Thread(target=httpd.serve_forever, args=(0.01,), daemon=True)
            thread.start()
            conn = HTTPConnection(*httpd.server_address, timeout=5)
            try:
                for aid, code in (("recording", 200), ("missing", 400)):
                    conn.request("POST", "/api/references/check", json.dumps({"mode": "ref", "tray": [aid]}))
                    response = conn.getresponse()
                    data = json.loads(response.read())
                    self.assertEqual(response.status, code)
                    if code == 200:
                        self.assertIn("18 秒", str(data["takes"][0]["warnings"]))
                    self.assertNotIn(str(config.LIBRARY_DIR), str(data))
                self.assertFalse(jobs.list_jobs())
            finally:
                conn.close()
                httpd.shutdown()
                thread.join()
