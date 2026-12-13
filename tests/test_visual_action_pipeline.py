"""Exercise the actual vision HTTP payload with a tiny offline, pixel-based test double."""
from __future__ import annotations

import base64
import io
import json
from pathlib import Path
import shutil
import subprocess
import unittest
import urllib.parse

from PIL import Image, ImageDraw

from h3_studio import config, jobs, media, workflows
from tests import test_character_pipeline as fixture

FIX = "红球移动到绿色盒口正上方再垂直落下，最后停在盒内。"


def ball_clip(path: Path, inside: bool) -> bytes:
    """Produce local test footage with a red marker falling either inside or outside a green box."""
    frames = bytearray()
    for n in range(102):
        t = n / 101
        im = Image.new("RGB", (320,320), "#142333")
        pen = ImageDraw.Draw(im)
        pen.rectangle((0,292,320,320),fill="#34495f")
        pen.line((0,292,320,292),fill="#a1c2cd",width=2)
        pen.rounded_rectangle((169,210,271,291),radius=7,fill="#265849")
        pen.line([(168,207),(168,288),(272,288),(272,207)],fill="#4ee3a4",width=8,joint="curve")
        x = 47 + round((173 if inside else 51)*min(1,t/.35))
        y = 67 + round((199 if inside else 207)*min(1,(max(0,t-.35)/.35)**2))
        pen.ellipse((x-17,y-17,x+17,y+17),fill="#ef4140")
        pen.ellipse((x-10,y-11,x-3,y-4),fill="#ffb3aa")
        if inside and y > 213:
            pen.line([(172,210),(268,210)],fill="#a5f5d3",width=3)
        frames.extend(im.tobytes())
    subprocess.run(["ffmpeg","-nostdin","-y","-v","error","-f","rawvideo","-s","320x320",
                    "-pix_fmt","rgb24","-r","24","-i","pipe:0","-c:v","libx264","-threads","1",
                    "-preset","ultrafast","-pix_fmt","yuv420p",str(path)],input=frames,check=True,timeout=20)
    return path.read_bytes()


def red_position(image: Image.Image) -> tuple[float, float]:
    thumb = image.convert("RGB").resize((64,64))
    red = [(x,y) for y in range(64) for x in range(64)
           if (pixel := thumb.getpixel((x,y)))[0] > 175 and max(pixel[1:]) < 130]
    if len(red) < 10:
        return (-1,-1)
    return sum(x for x,y in red)/len(red)/64, sum(y for x,y in red)/len(red)/64


def install_worker(worker, folder: Path, *, unchanged: bool = False):
    """Select the returned film by the actual GPU prompt, then inspect the JPEGs at the vision endpoint."""
    miss = ball_clip(folder / "miss.mp4",False)
    hit = ball_clip(folder / "hit.mp4",True)
    observations = []

    class Handler(fixture.LocalVideoHandler):
        def do_GET(self):
            url = urllib.parse.urlparse(self.path)
            if url.path == "/view":
                name = urllib.parse.parse_qs(url.query)["filename"][0]
                if name.endswith(".mp4"):
                    graph = self.server.prompts[Path(name).stem]["prompt"]
                    prompt = graph[workflows.N_COND]["inputs"]["prompt"]
                    self.server.video = hit if FIX in prompt and not unchanged else miss
            super().do_GET()

        def do_POST(self):
            if self.path != "/v1/chat/completions":
                return super().do_POST()
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            content = body["messages"][1]["content"]
            context = json.loads(content[0]["text"])
            xy = []
            for part in content[1:]:
                uri = part["image_url"]["url"]
                with Image.open(io.BytesIO(base64.b64decode(uri.split(",")[1],validate=True))) as image:
                    xy.append(red_position(image))
            observations.append((context,xy))
            # Test fixture only. No diagnosis depends on prompt text or the call number.
            low = [i for i,(x,y) in enumerate(xy,1) if y > .6]
            if len(low) < 2:
                report = dict(verdict="uncertain",frames=[],evidence="落点不明。",fix="")
            elif all(xy[i-1][0] < .5 for i in low):
                report = dict(verdict="mismatch",frames=[low[0],low[-1]],evidence="红球落在盒子左边的地面上。",fix=FIX)
            else:
                report = dict(verdict="no_conflict",frames=[low[0],low[-1]],evidence="红球落入绿色盒子并留在盒内。",fix="")
            self.respond({"choices":[{"finish_reason":"stop","message":{"content":json.dumps(report)}}]})

    worker.RequestHandlerClass = Handler
    base = f"http://127.0.0.1:{worker.server_port}/v1"
    target = dict(provider="openai",base_url=base,model="offline-pixels")
    config.save_config({"rewriter":{"provider":"openai","openai":{"base_url":base,"model":target["model"]}}})
    return target, observations


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg")
class TestVisualActionPipeline(unittest.TestCase):
    def render(self, unchanged):
        case = fixture.TestCharacterPipeline()
        self.addCleanup(case.doCleanups)
        case.setUp()
        target, records = install_worker(case.worker,case.data_dir,unchanged=unchanged)
        job = jobs.submit_video_job(dict(mode="text",prompt="红球落入绿色盒子。",seconds=4,seed=73,aspect="1:1",
            resolution="480p",action_review_consent=dict(approved=True,target=target,shots=1,limit=2)))
        active = case.poll(job,timeout=25)
        self.assertEqual(active["status"],"queued",active.get("review_message") or active.get("error"))
        final = case.poll(active,timeout=25)
        self.assertEqual(len(case.worker.prompts),2)
        self.assertEqual(len(records[0][1]),10)
        self.assertEqual(len(records[0][0]["sample_times"]),10)
        self.assertLess(records[0][1][-1][0],.4)
        self.assertNotIn(FIX,records[0][0]["plan"]["prompt"])
        self.assertEqual(final["action_review"]["retakes"],[1])
        self.assertEqual(final["segments"][0]["versions"][0]["action_report"]["verdict"],"mismatch")
        return final,records

    def test_jpegs_show_real_change_and_accepted_clip_contains_the_new_landing(self):
        final,records = self.render(False)
        self.assertEqual(final["status"],"done",final.get("review_message"))
        self.assertEqual(len(records),2)
        self.assertIn(FIX,records[1][0]["plan"]["prompt"])
        self.assertGreater(records[1][1][-1][0],.6)
        self.assertEqual(final["action_review"]["checks"],[2])
        self.assertEqual(final["segments"][0]["action_report"]["verdict"],"no_conflict")
        path = config.OUTPUTS_DIR / final["local_file"]
        self.assertEqual(media.validate_video_output(path),102)
        raw = subprocess.check_output(["ffmpeg","-v","error","-sseof","-0.10","-i",str(path),"-frames:v","1",
                                       "-f","image2pipe","-vcodec","png","-"],timeout=15)
        with Image.open(io.BytesIO(raw)) as frame:
            x,y = red_position(frame)
        self.assertTrue(.56 < x < .8 and .7 < y < .9)

    def test_unchanged_pixels_pause_locally_and_never_hit_vision_twice(self):
        final,records = self.render(True)
        self.assertEqual(final["status"],"review")
        self.assertEqual(len(records),1)
        self.assertTrue(final["segments"][0]["action_report"]["local"])
        self.assertEqual(final["action_review"]["checks"],[1])
