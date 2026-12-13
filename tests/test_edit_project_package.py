"""Round-trip a local edit through the project ZIP and render it on a clean library."""
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import io
import json
import shutil
import subprocess
import threading
import unittest
from unittest.mock import patch
import zipfile

from h3_studio import (config, edit_drafts, editing, jobs, media, package_transfers, post_drafts,
                       postprocess, project_package as package, projects, server)
from tests.studio_test_case import StudioTestCase
from tests.test_project_package import archive, create_project_video, record


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg")
class TestEditProjectPackage(StudioTestCase):
    @staticmethod
    def make_video(path, color, extra=""):
        subprocess.run([
            "ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", f"color={color}:s=96x64:r=24:d=1{extra}",
            "-f", "lavfi", "-i", "sine=f=440:r=48000:d=1", "-c:v", "libx264", "-threads", "1", "-c:a", "aac", path,
        ], check=True, timeout=15)

    def make_job(self, project, label, color, extra=""):
        path = config.OUTPUTS_DIR / f"private-{label}.mp4"
        self.make_video(path, color, extra)
        job = dict(id=f"private-{label}-id", project_id=project["id"], project_name=project["name"],
                   local_file=path.name, mode="text", status="done", prompt="private-prompt",
                   colab_url="https://private.invalid", width=96, height=64, seconds=1,
                   postprocess={"srt": f"1\n00:00:00,000 --> 00:00:01,000\n{label}\n", "burn": False})
        jobs._record_job(job)
        settings = postprocess._settings({"srt": "unfinished-" + label})
        postprocess.update_draft(job["id"], {"revision": 0, "draft": settings})
        return job

    @staticmethod
    def clip(item, start, end, muted=False):
        ref = dict(source="asset" if item.get("kind") == "video" else "job", id=item["id"])
        return dict(ref, stamp=editing.prepare(ref)["stamp"], start=start, end=end, muted=muted)

    def start_server(self):
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.StudioHandler)
        self.addCleanup(httpd.server_close)
        worker = threading.Thread(target=httpd.serve_forever, args=(.01,), daemon=True)
        worker.start()
        self.addCleanup(worker.join)
        self.addCleanup(httpd.shutdown)
        self.conn = HTTPConnection(*httpd.server_address, timeout=20)
        self.addCleanup(self.conn.close)

    def request(self, route, data=None):
        body = json.dumps(data) if isinstance(data, dict) else data
        self.conn.request("GET" if body is None else "POST", "/api/" + route, body)
        response = self.conn.getresponse()
        raw = response.read()
        self.assertEqual(response.status, 200, raw[:300])
        if response.getheader("Content-Type") == "application/zip":
            return raw
        reply = json.loads(raw)
        self.assertTrue(reply["ok"])
        if "ticket" in reply:
            self.addCleanup(package_transfers.discard, reply["ticket"])
        return reply

    @patch.object(jobs, "COMFY")
    def test_mixed_sources_via_http_restore_on_clean_library_render_and_export_again(self, worker):
        self.start_server()
        project = projects.save(record())
        other = projects.save(dict(record(), name="private-other-project"))
        own = self.make_job(project, "own", "blue", ",drawbox=c=white:t=fill:enable='gte(n,12)'")
        external = self.make_job(other, "external", "lime")
        library_file = self.data_dir / "店铺.mp4"
        self.make_video(library_file, "red")
        asset = jobs.add_asset_file(library_file)
        # The first clip is external. Explicit selections still occupy the first archive slots.
        draft = dict(title="四个片段", canvas="original", fit="cover", subtitles=True, clips=[
            self.clip(external, 6, 18, True), self.clip(own, 12, 24),
            self.clip(asset, 0, 12, True), self.clip(own, 0, 12, True),
        ])
        saved = self.request("editing/draft/save", dict(project_id=project["id"], revision=0, draft=draft))
        self.assertTrue(saved["saved"])
        body = dict(record(), project_id=project["id"], video_ids=[own["id"]], include_edit=True)
        plan = self.request("project-packages/plan", body)
        summary = dict(title=draft["title"], clips=4, sources=3, frames=48)
        self.assertEqual(plan["available_edit"]["external"], 1)
        self.assertEqual([row["id"] for row in plan["available_videos"]], [own["id"]])
        self.assertEqual([row["has_draft"] for row in plan["videos"]], [True, False])
        self.assertTrue(plan["videos"][1]["external"])
        download = self.request("project-packages/export", dict(body, stamp=plan["stamp"]))
        raw = self.request("project-packages/download/" + download["ticket"])
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            manifest = z.read("manifest.json").decode("utf-8")
            self.assertEqual(len(z.namelist()), 4)  # three unique sources plus the manifest
            for secret in ("private-", "private.invalid", "unfinished-external", other["id"], project["id"],
                           *[c["stamp"] for c in draft["clips"]]):
                self.assertNotIn(secret, manifest)
            meta = json.loads(manifest)
            self.assertEqual(meta["version"], 3)
            self.assertEqual([(c["source"], c["ref"]) for c in meta["edit"]["clips"]],
                             [("video", 2), ("video", 1), ("asset", asset["id"]), ("video", 1)])
            self.assertEqual(z.read("videos/0002.mp4"), (config.OUTPUTS_DIR / external["local_file"]).read_bytes())

        for item in (own, external):
            jobs.delete_job(item["id"])
        jobs.delete_asset(asset["id"])
        for item in (project, other):
            projects.remove(item["id"], 1)
        preview = self.request("project-packages/inspect", raw)
        self.assertTrue(preview["ready"])
        self.assertFalse(jobs.list_assets() or jobs.list_jobs() or projects.summaries())
        for report in (plan, preview):
            self.assertEqual({key: report["edit"][key] for key in summary}, summary)
            self.assertTrue(all(row["edit_source"] for row in report["assets"] + report["videos"]))
        restored = self.request("project-packages/import", dict(ticket=preview["ticket"], name="在新电脑剪辑"))["project"]
        state = self.request("editing/draft/read", {"project_id": restored["id"]})
        self.assertEqual(state["revision"], 1)
        edit = state["draft"]
        self.assertEqual(dict(edit, clips=[]), dict(draft, clips=[]))
        self.assertEqual(len(jobs.list_jobs()), 2)
        [new_asset] = jobs.list_assets()
        self.assertNotEqual(new_asset["id"], asset["id"])
        c0, c1, c2, c3 = edit["clips"]
        self.assertEqual(c2["id"], new_asset["id"])
        self.assertEqual(c1["id"], c3["id"])
        self.assertNotEqual(c0["id"], c1["id"])
        self.assertIsNone(post_drafts.read(c0["id"])["draft"])
        self.assertEqual(post_drafts.read(c1["id"])["draft"]["srt"], "unfinished-own")
        for new, old in zip(edit["clips"], draft["clips"], strict=True):
            self.assertEqual(new, dict(old, id=new["id"], stamp=new["stamp"]))
            self.assertNotEqual(new["id"], old["id"])
            self.assertNotEqual(new["stamp"], old["stamp"])
            actual = self.request("editing/prepare", {"source": new["source"], "id": new["id"]})["clip"]
            self.assertEqual(new["stamp"], actual["stamp"])
        job = editing.export_video(dict(edit, project_id=restored["id"]))
        output = config.OUTPUTS_DIR / job["local_file"]
        self.assertEqual(media.validate_video_output(output, 48, exact=True), 48)
        self.assertEqual(job["postprocess"]["srt"],
                         "1\n00:00:00,000 --> 00:00:00,500\nexternal\n\n"
                         "2\n00:00:00,500 --> 00:00:01,000\nown\n\n"
                         "3\n00:00:01,500 --> 00:00:02,000\nown\n")
        self.check_render(output)
        roundtrip = archive(dict(restored, project_id=restored["id"], include_edit=True))
        check = package.inspect(roundtrip)
        self.assertEqual(check["edit"]["frames"], 48)
        self.assertEqual(len(check["videos"]), 2)
        self.assertEqual(check["assets"][0]["status"], "reuse")
        self.assertFalse(worker.mock_calls)

    def check_render(self, output):
        # Decode every frame. The repeated source is intentionally cut in reverse shot order.
        base = ["ffmpeg", "-v", "error", "-nostdin", "-i", output]
        pixels = subprocess.check_output(base + ["-an", "-vf", "scale=1:1", "-pix_fmt", "rgb24",
                                                "-f", "rawvideo", "pipe:1"], timeout=15)
        colors = [(0, 1, 0), (1, 1, 1), (1, 0, 0), (0, 0, 1)]
        self.assertEqual(bytes(value > 128 for value in pixels), b"".join(bytes(c) * 12 for c in colors))
        samples = subprocess.check_output(base + ["-vn", "-ac", "1", "-ar", "8000", "-f", "u8", "pipe:1"], timeout=15)
        # Skip the AAC transition samples at each boundary. Only clip two should be audible.
        peaks = [max(abs(v - 128) for v in samples[i+800:i+3200]) for i in range(0, 16000, 4000)]
        self.assertEqual([p > 3 for p in peaks], [False, True, False, False])

    def test_edit_is_opt_in_and_does_not_imply_post_drafts(self):
        body, video, _ = create_project_video()
        draft = dict(title="仅备份剪辑", canvas="original", fit="contain", subtitles=True,
                     clips=[self.clip(video, 0, 24)])
        edit_drafts.save(dict(project_id=body["project_id"], revision=0, draft=draft))
        for version, ids in ((1, []), (2, [video["id"]])):
            req = dict(body, video_ids=ids)
            plan = package.plan(req)
            self.assertEqual(plan["available_edit"]["clips"], 1)
            self.assertNotIn("edit", plan)
            with zipfile.ZipFile(archive(req)) as z:
                manifest = json.loads(z.read("manifest.json"))
                self.assertEqual(manifest["version"], version)
                self.assertNotIn("edit", manifest)
        implicit = package.inspect(archive(dict(body, video_ids=[], include_edit=True)))
        self.assertFalse(implicit["videos"][0]["has_draft"])
        self.assertTrue(implicit["videos"][0]["has_subtitles"])
        self.assertEqual(implicit["assets"], [])

    def test_library_only_partial_edit_reuses_local_file_and_requires_matching_bytes(self):
        path = self.data_dir / "本地视频.mp4"
        self.make_video(path, "orange")
        item = jobs.add_asset_file(path)
        original = projects.save(record())
        draft = dict(title="素材剪辑", canvas="portrait", fit="cover", subtitles=False,
                     clips=[self.clip(item, 1, 22), self.clip(item, 3, 11, True)])
        edit_drafts.save(dict(project_id=original["id"], revision=0, draft=draft))
        partial = archive(dict(original, project_id=original["id"], include_edit=True, include=[]))
        with zipfile.ZipFile(partial) as z:
            self.assertEqual(z.namelist(), ["manifest.json"])
            self.assertEqual(json.loads(z.read("manifest.json"))["videos"], [])
        preview = package.inspect(partial)
        self.assertTrue(preview["ready"])
        self.assertEqual(preview["assets"][0]["status"], "reuse")
        new = package.restore(partial, expected=preview)
        self.assertNotEqual(new["id"], original["id"])
        self.assertEqual(edit_drafts.read(new["id"]), {"revision": 1, "draft": draft})
        self.assertEqual(len(jobs.list_assets()), 1)
        self.assertFalse(jobs.list_jobs())
        jobs.delete_asset(item["id"])
        self.assertFalse(package.inspect(partial)["ready"])
