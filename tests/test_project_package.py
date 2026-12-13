"""Offline project transfer tests with real media, the CLI and the loopback web service."""
from contextlib import redirect_stderr, redirect_stdout
import hashlib
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import io
import json
from pathlib import Path
import shutil
import stat
import subprocess
import threading
from unittest.mock import patch
import wave
import zipfile

from PIL import Image

from h3_studio import cli, config, jobs, package_transfers, post_drafts, postprocess, project_package as package, projects, server
from tests.studio_test_case import StudioTestCase


def photo(name, color="teal", **kwargs):
    data = io.BytesIO()
    Image.new("RGB", (32, 24), color).save(data, format="PNG")
    return jobs.add_asset_bytes(name + ".png", data.getvalue(), **kwargs)["id"]


def voice():
    data = io.BytesIO()
    with wave.open(data, "wb") as wav:
        wav.setparams((1, 2, 16000, 0, "NONE", "pcm"))
        wav.writeframes(b"\0\0" * 48000)
    return jobs.add_asset_bytes("声音.wav", data.getvalue())["id"]


def record(*ids):
    return {"name": "茶铺", "draft": {"version": 1, "mode": "ref", "media": {
        "video": {"prompt": "跟随 @图片1", "tray": [{"id": aid} for aid in ids]}}}}


def archive(body):
    output = io.BytesIO()
    package.export(body, output)
    return output


def rebuild(stream, change):
    with zipfile.ZipFile(stream) as reader:
        files = {n: reader.read(n) for n in reader.namelist()}
    manifest = json.loads(files.pop("manifest.json"))
    change(manifest, files)
    files["manifest.json"] = json.dumps(manifest, ensure_ascii=False).encode()
    result = io.BytesIO()
    with zipfile.ZipFile(result, "w") as writer:
        for name, data in files.items():
            writer.writestr(name, data)
    return result


class PackageTests(StudioTestCase):
    def clear_library(self):
        shutil.rmtree(config.LIBRARY_DIR)
        config.ensure_dirs()

    @staticmethod
    def files():
        return {p.relative_to(config.LIBRARY_DIR) for p in config.LIBRARY_DIR.rglob("*") if p.is_file()}

    @staticmethod
    def states(stream):
        return [a["status"] for a in package.inspect(stream)["assets"]]

    def test_sound_defaults_stay_compatible_and_explicit_mode_survives(self):
        body = record()
        body["draft"]["values"] = {"soundMode": "clean"}
        with zipfile.ZipFile(archive(body)) as z:
            self.assertNotIn("soundMode", json.loads(z.read("manifest.json"))["draft"]["values"])
        self.assertEqual(body["draft"]["values"]["soundMode"], "clean")
        body["draft"]["values"]["soundMode"] = "speech"
        self.assertEqual(package.restore(archive(body))["draft"]["values"]["soundMode"], "speech")

    def test_unused_style_controls_do_not_change_the_legacy_manifest(self):
        body = record()
        body["draft"]["values"] = {"imgEngineInput": "sdxl", "sdLora": "lead.safetensors",
                                   "sdStyleLora": "", "sdStyleLoraWeight": "0.5"}
        with zipfile.ZipFile(archive(body)) as z:
            manifest = json.loads(z.read("manifest.json"))
        self.assertEqual(manifest["version"], 1)
        self.assertEqual(manifest["draft"]["values"], {"imgEngineInput": "sdxl", "sdLora": "lead.safetensors"})
        self.assertEqual(body["draft"]["values"]["sdStyleLoraWeight"], "0.5")
        body["draft"]["values"]["sdStyleLora"] = "ink.safetensors"
        restored = package.restore(archive(body))
        self.assertEqual(restored["draft"]["values"], body["draft"]["values"])

    def test_cross_machine_round_trip_including_inactive_editor_profile_cycles_and_sd(self):
        hero = photo("主角", source_job_id="private-job")
        left = photo("侧面", "red", sd_recipe={"engine": "sdxl", "task": "I2I",
                     "checkpoint": "model.safetensors", "tray": [{"id": hero, "url": "private-worker"}],
                     "prompt": "turn left", "api_key": "private-key"})
        sound = voice()
        jobs.set_character_profile(hero, "小余", "棕色外套", views={"left": left}, voice_id=sound)
        scene = photo("门店", "navy")
        jobs.set_scene(scene, "白天")
        still = photo("未完成的图", "orange")
        photo("无关图片")
        body = record(scene)
        body["draft"]["media"]["image"] = {"prompt": "portrait", "tray": [{"id": still}]}
        body["draft"].update(autoDirect=True, characterId=hero, firstId=left, lastId=scene,
                             promptRefs={"Picture": [hero, scene]}, takeRefs={"Picture": {"0": hero}})
        selection = package.plan(body)
        self.assertEqual(len(selection["assets"]), 5)
        saved = archive(dict(body, stamp=selection["stamp"]))
        with zipfile.ZipFile(saved) as z:
            self.assertEqual(len(z.namelist()), 6)
            info = z.read("manifest.json").decode()
            for value in ("private-worker", "private-job", "private-key", "无关图片", "remote_name", str(config.DATA_DIR)):
                self.assertNotIn(value, info)
        self.assertEqual(self.states(saved), ["reuse"] * 5)
        self.clear_library()
        self.assertEqual(self.states(saved), ["new"] * 5)
        with patch.object(jobs, "COMFY") as client:
            imported = package.restore(saved, name="新设备")
            self.assertFalse(client.mock_calls)
        draft = imported["draft"]
        self.assertFalse(draft["autoDirect"])
        self.assertEqual(imported, projects.read(imported["id"]))
        self.assertEqual(imported["name"], "新设备")
        self.assertNotEqual(draft["characterId"], hero)
        self.assertEqual(draft["takeRefs"]["Picture"]["0"], draft["characterId"])
        self.assertEqual(draft["promptRefs"]["Picture"], [draft["characterId"], draft["lastId"]])
        profile = jobs.get_asset(draft["characterId"])["character_profile"]
        self.assertEqual(profile["views"]["left"], draft["firstId"])
        self.assertEqual(jobs.get_asset(profile["voice_id"])["kind"], "audio")
        self.assertEqual(jobs.get_asset(draft["lastId"])["scene_name"], "白天")
        self.assertEqual(jobs.get_asset(draft["firstId"])["sd_recipe"]["tray"], [{"id": draft["characterId"]}])
        self.assertNotEqual(draft["media"]["image"]["tray"][0]["id"], still)
        self.assertEqual(self.states(saved), ["reuse"] * 5)
        self.assertNotEqual(package.restore(saved)["id"], imported["id"])
        self.assertEqual(len(jobs.list_assets()), 5)
        self.assertEqual(jobs.list_jobs(), [])

    def test_partial_package_does_not_guess_from_name_or_id(self):
        a, b = photo("门"), photo("窗", "red")
        saved = archive(dict(record(a, b), include=[a]))
        self.clear_library()
        photo("窗", "blue")
        self.assertEqual(self.states(saved), ["new", "missing"])
        before = self.files()
        with self.assertRaisesRegex(ValueError, "原文件"):
            package.restore(saved)
        self.assertEqual(self.files(), before)
        self.assertEqual(projects.summaries(), [])
        photo("窗户", "red")
        self.assertEqual(self.states(saved), ["new", "copy"])
        copy = package.restore(saved)
        aid = copy["draft"]["media"]["video"]["tray"][1]["id"]
        self.assertEqual(jobs.get_asset(aid)["name"], "窗.png")

    def test_library_edits_do_not_silently_change_a_preview_or_overwrite_an_existing_profile(self):
        hero = photo("主角")
        jobs.set_character_profile(hero, "原名")
        body = record(hero)
        plan = package.plan(body)
        saved = archive(body)
        preview = package.inspect(saved)
        jobs.set_character_profile(hero, "新名")
        with self.assertRaisesRegex(ValueError, "变化"):
            archive(dict(body, stamp=plan["stamp"]))
        with self.assertRaisesRegex(ValueError, "改变"):
            package.restore(saved, expected=preview)
        imported = package.restore(saved)
        other = imported["draft"]["media"]["video"]["tray"][0]["id"]
        self.assertNotEqual(other, hero)
        self.assertEqual(jobs.get_asset(other)["character_profile"]["name"], "原名")
        self.assertEqual(jobs.get_asset(hero)["character_profile"]["name"], "新名")
        self.assertEqual(self.states(saved), ["reuse"])

    def test_identical_images_in_distinct_slots_are_not_collapsed(self):
        ids = [photo("相同"), photo("相同")]
        saved = archive(record(*ids))
        self.clear_library()
        photo("相同")
        self.assertCountEqual(self.states(saved), ["reuse", "new"])
        slots = package.restore(saved)["draft"]["media"]["video"]["tray"]
        self.assertNotEqual(slots[0]["id"], slots[1]["id"])

    def test_omit_recipe_drops_only_its_own_dependencies_and_keeps_a_usable_portrait(self):
        base = photo("底图", "red")
        hero = photo("成图", sd_recipe={"engine": "sdxl", "checkpoint": "model.safetensors",
                     "prompt": "private-recipe", "task": "I2I", "tray": [{"id": base}]})
        jobs.set_character_profile(hero, "小余")
        body = dict(record(hero), omit_sd_recipes=True)
        self.assertEqual([a["id"] for a in package.plan(body)["assets"]], [hero])
        linked = dict(record(hero, base), omit_sd_recipes=True)
        self.assertEqual([a["id"] for a in package.plan(linked)["assets"]], [hero, base])
        self.assertIn("sd_recipe", jobs.get_asset(hero))
        jobs.delete_asset(base)
        with self.assertRaisesRegex(ValueError, "SD 底图"):
            package.plan(record(hero))
        with self.assertRaisesRegex(ValueError, "省略"):
            package.plan(dict(body, omit_sd_recipes="false"))
        data = archive(body)
        self.assertNotIn(b"private-recipe", data.getvalue())
        self.clear_library()
        new = package.restore(data)["draft"]["media"]["video"]["tray"][0]["id"]
        asset = jobs.get_asset(new)
        self.assertEqual(asset["character_profile"]["name"], "小余")
        self.assertNotIn("sd_recipe", asset)

    def test_reimport_finds_an_existing_copy_with_the_original_view_and_recipe(self):
        hero = photo("主角")
        original = photo("附图", "red", sd_recipe={"engine": "sdxl", "task": "I2I",
                         "checkpoint": "model.safetensors", "tray": [{"id": hero}]})
        jobs.set_character_profile(hero, "小余", views={"left": original})
        data = archive(record(hero))
        jobs.set_character_profile(hero, "小余", views={"left": photo("另一张", "white")})
        first = package.restore(data)
        self.assertEqual(self.states(data), ["reuse", "reuse"])
        second = package.restore(data)
        self.assertEqual(first["draft"], second["draft"])
        self.assertEqual(len(jobs.list_assets()), 5)

    def test_oversize_after_draft_upgrade_is_caught_before_export(self):
        draft = {"version": 1, "mode": "text", "prompt": ""}
        draft["prompt"] = "x" * (2_000_000 - len(json.dumps(draft)))
        with self.assertRaisesRegex(ValueError, "草稿过大"):
            package.plan({"name": "旧项目", "draft": draft})

    def test_publication_failure_rolls_back_index_and_thumbnails(self):
        saved = archive(record(photo("甲"), photo("乙", "red")))
        self.clear_library()
        prior = photo("原图", "white")
        files = self.files()
        with patch.object(projects, "save_locked", side_effect=OSError("write failed")):
            with self.assertRaises(OSError):
                package.restore(saved)
        self.assertEqual(self.files(), files)
        self.assertEqual([r["id"] for r in jobs.list_assets()], [prior])
        self.assertEqual(projects.summaries(), [])

    def test_index_replace_error_rolls_back_new_project_without_writing_again(self):
        saved = archive(record(photo("新素材")))
        self.clear_library()
        photo("已有", "white")
        before = self.files()
        original_replace = Path.replace
        def fail_index(path, target):
            if target == config.ASSETS_PATH:
                raise OSError("disk full")
            return original_replace(path, target)
        with patch.object(Path, "replace", fail_index), self.assertRaisesRegex(OSError, "disk full"):
            package.restore(saved)
        self.assertEqual(self.files(), before)
        self.assertEqual(projects.summaries(), [])

    def test_undecodable_later_asset_leaves_no_earlier_material_in_library(self):
        saved = archive(record(photo("A"), photo("B", "red")))
        self.clear_library()
        def replace(manifest, files):
            key = list(files)[1]
            files[key] = b"x" * len(files[key])
            manifest["assets"][1]["sha256"] = hashlib.sha256(files[key]).hexdigest()
        with self.assertRaisesRegex(ValueError, "无法读取"):
            package.restore(rebuild(saved, replace))
        self.assertFalse(self.files())

    def test_reject_corruption_paths_extra_files_and_untrusted_settings(self):
        data = archive(record(photo("主角")))
        def symlink(manifest, files):
            info = zipfile.ZipInfo(next(iter(files)))
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            files[info] = files.pop(info.filename)
        cases = [
            lambda m, f: m["draft"].update(colab_url="https://private.invalid"),
            lambda m, f: m["assets"][0]["asset"].update(file="../../image.png"),
            lambda m, f: m["assets"][0].update(sha256="a" * 64),
            lambda m, f: m["assets"][0].update(size=package.MAX_MEDIA + 1),
            lambda m, f: m.update(version=True),
            lambda m, f: m["assets"].append(m["assets"][0]),
            lambda m, f: f.clear(),
            lambda m, f: f.update({"../oops": b"no"}),
            lambda m, f: m["draft"]["media"]["video"].update(tray=[]),
            symlink,
        ]
        for i, change in enumerate(cases):
            with self.subTest(i=i), self.assertRaises(ValueError):
                package.inspect(rebuild(data, change))
        for invalid in (io.BytesIO(b"invalid"), io.BytesIO(), io.BytesIO(data.getvalue()[:-16])):
            with self.assertRaises(ValueError):
                package.inspect(invalid)
        self.assertFalse(projects.summaries())

    def test_no_external_or_deleted_library_files(self):
        aid = photo("图")
        file = config.LIBRARY_DIR / jobs.get_asset(aid)["file"]
        file.unlink()
        with self.assertRaisesRegex(ValueError, "文件缺失"):
            archive(record(aid))
        file.symlink_to(config.ASSETS_PATH)
        with self.assertRaisesRegex(ValueError, "文件缺失"):
            archive(record(aid))

    def test_cli_does_not_overwrite_exports_and_manifest_only_works(self):
        project = projects.save(record(photo("A")))
        path = self.data_dir / "项目.zip"
        def command(*args, status=0):
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                self.assertEqual(cli.main(["projects", *args]), status, err.getvalue())
            return json.loads(out.getvalue()) if not status else err.getvalue()
        self.assertEqual(command("list")[0]["id"], project["id"])
        command("export", project["id"], str(path), "--manifest-only")
        original = path.read_bytes()
        self.assertIn("已存在", command("export", project["id"], str(path), status=1))
        self.assertEqual(path.read_bytes(), original)
        self.assertTrue(command("inspect", str(path))["ready"])
        restored = command("import", str(path), "--name", "副本")
        self.assertEqual(projects.read(restored["id"])["name"], "副本")


def create_project_video():
    project = projects.save(record())
    name = "private-filename.mp4"
    path = config.OUTPUTS_DIR / name
    subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-f", "lavfi", "-i",
                    "testsrc2=d=1:r=24:s=96x64", "-c:v", "libx264", "-threads", "1", str(path)],
                   check=True, timeout=20)
    job = dict(id="private-remote-id", mode="post", status="done", project_id=project["id"],
               project_name=project["name"], seconds=1, width=96, height=64, local_file=name,
               prompt="private-job-prompt", colab_url="https://secret.invalid", worker_seconds=360,
               postprocess=dict(srt="1\n00:00:00,000 --> 00:00:00,750\n成片字幕\n", burn=False))
    jobs._record_job(job)
    track = voice()
    draft = postprocess._settings({"music_id": track, "voice_id": track, "sharpen": True,
                                   "voice_volume": 60, "srt": "编辑中\n00:00:00,"})
    postprocess.update_draft(job["id"], dict(revision=0, draft=draft))
    return dict(record(), project_id=project["id"], video_ids=[job["id"]]), job, draft


class WebPackageTests(StudioTestCase):
    def setUp(self):
        super().setUp()
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.StudioHandler)
        self.addCleanup(httpd.server_close)
        thread = threading.Thread(target=httpd.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(httpd.shutdown)
        self.conn = HTTPConnection(*httpd.server_address, timeout=5)
        self.addCleanup(self.conn.close)

    def req(self, path, data=None, status=200, method="POST"):
        body = data if isinstance(data, bytes) else json.dumps(data) if data is not None else None
        self.conn.request(method, "/api/project-packages/" + path, body)
        res = self.conn.getresponse()
        raw = res.read()
        self.assertEqual(res.status, status, raw[:200])
        if res.getheader("Content-Type") == "application/zip":
            self.assertEqual(res.getheader("Cache-Control"), "no-store")
            self.assertIn("attachment", res.getheader("Content-Disposition"))
            return raw
        return json.loads(raw)

    def test_local_preview_and_one_use_download_then_import(self):
        req = record(photo("参考"))
        plan = self.req("plan", req)
        packed = self.req("export", dict(req, stamp=plan["stamp"]))
        self.assertFalse(projects.summaries())
        path = "download/" + packed["ticket"]
        raw = self.req(path, method="GET")
        self.assertEqual(len(raw), packed["size"])
        self.req(path, method="GET", status=400)
        preview = self.req("inspect", raw)
        self.assertTrue(preview["ready"])
        self.assertEqual(preview["assets"][0]["status"], "reuse")
        self.assertFalse(projects.summaries())
        final = {"ticket": preview["ticket"], "name": "另存"}
        self.req("download/" + preview["ticket"], method="GET", status=400)
        result = self.req("import", final)
        self.assertEqual(result["project"]["name"], "另存")
        self.req("import", final, status=400)
        self.assertEqual(len(projects.summaries()), 1)
        self.assertNotIn(preview["ticket"], package_transfers._pending)

    def test_cancel_and_incomplete_upload_never_commit(self):
        preview = self.req("inspect", archive(record()).getvalue())
        self.req(preview["ticket"], method="DELETE")
        self.req("import", {"ticket": preview["ticket"]}, status=400)
        self.req("inspect", b"invalid zip", status=400)
        with self.assertRaisesRegex(ValueError, "不完整"):
            package_transfers.inspect_upload(io.BytesIO(b"abc"), 30)
        self.assertFalse(projects.summaries())

    def test_media_package_via_browser_routes_refreshes_video_and_audio_as_a_unit(self):
        if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
            self.skipTest("requires FFmpeg")
        req, job, draft = create_project_video()
        plan = self.req("plan", req)
        self.assertEqual(plan["available_videos"][0]["id"], job["id"])
        self.assertEqual(plan["assets"][0]["id"], draft["music_id"])
        packed = self.req("export", dict(req, stamp=plan["stamp"]))
        data = self.req("download/" + packed["ticket"], method="GET")
        check = self.req("inspect", data)
        self.assertEqual(check["videos"], plan["videos"])
        self.assertEqual(check["assets"][0]["status"], "reuse")
        self.assertNotIn("编辑中", json.dumps(check, ensure_ascii=False))
        project = self.req("import", dict(ticket=check["ticket"], name="本地副本"))["project"]
        restored, original = jobs.list_jobs()
        self.assertEqual(restored["project_id"], project["id"])
        self.assertEqual(original, job)
        self.assertEqual(post_drafts.read(restored["id"])["draft"], draft)
        self.assertEqual(len(jobs.list_assets()), 1)
        self.req("import", dict(ticket=check["ticket"]), status=400)
