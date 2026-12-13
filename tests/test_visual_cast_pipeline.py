"""An offline HTTP fixture checks a two-color handoff using the submitted JPEG pixels."""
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

from h3_studio import cast_review, config, jobs, media, workflows
from tests import test_character_pipeline as fixture

FIX = "黄色包裹从红色一方移动到蓝色一方，交接后停在蓝色一方手中。"


def handoff(path: Path, reverse: bool) -> bytes:
    """Two fixed color swatches and a moving test marker. No model or portrait is needed."""
    frames = bytearray()
    for i in range(102):
        frame = Image.new("RGB", (192, 192), "#152030")
        pen = ImageDraw.Draw(frame)
        pen.rectangle((15, 48, 60, 151), fill="red")
        pen.rectangle((132, 48, 177, 151), fill="blue")
        x = round(38 + 116 * min(1, i / 94))
        if reverse:
            x = 192 - x
        pen.rectangle((x - 11, 82, x + 11, 109), fill="yellow")
        frames.extend(frame.tobytes())
    subprocess.run(["ffmpeg","-nostdin","-y","-v","error","-f","rawvideo","-s","192x192",
                    "-pix_fmt","rgb24","-r","24","-i","pipe:0","-c:v","libx264","-threads","1",
                    "-preset","ultrafast","-pix_fmt","yuv420p",str(path)],input=frames,check=True,timeout=20)
    return path.read_bytes()


def jpeg(part: dict) -> Image.Image:
    uri = part["image_url"]["url"]
    with Image.open(io.BytesIO(base64.b64decode(uri.split(",")[1], validate=True))) as im:
        return im.convert("RGB")


def color(rgb) -> str:
    r, g, b = rgb
    return "red" if r > 180 and b < 80 else "blue" if b > 180 and r < 80 else "other"


def marker_owner(im: Image.Image) -> str:
    width, height = im.size
    pixels = [x for x in range(width) if (rgb := im.getpixel((x, height // 2)))[0] > 180
              and rgb[1] > 180 and rgb[2] < 80]
    return color(im.getpixel((sum(pixels)//len(pixels), height//3))) if pixels else "unknown"


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg")
class TestVisualCastPipeline(unittest.TestCase):
    def test_encoded_handoff_direction_matches_approved_portraits_after_only_one_retry(self):
        case = fixture.TestCharacterPipeline()
        self.addCleanup(case.doCleanups)
        case.setUp()
        reverse = handoff(case.data_dir / "reverse.mp4", True)
        correct = handoff(case.data_dir / "correct.mp4", False)
        observations = []

        class Handler(fixture.LocalVideoHandler):
            def do_GET(self):
                url = urllib.parse.urlparse(self.path)
                if url.path == "/view":
                    name = urllib.parse.parse_qs(url.query)["filename"][0]
                    graph = self.server.prompts[Path(name).stem]["prompt"]
                    prompt = graph[workflows.N_COND]["inputs"]["prompt"]
                    self.server.video = correct if FIX in prompt else reverse
                super().do_GET()

            def do_POST(self):
                if self.path != "/v1/chat/completions":
                    return super().do_POST()
                payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                parts = payload["messages"][1]["content"]
                refs = [color(jpeg(parts[i]).getpixel((12, 12))) for i in (12, 14)]
                actual = [marker_owner(jpeg(parts[i])) for i in (1, 10)]
                observations.append((len(parts), refs, actual))
                # The mock judge looks only at JPEGs. A request counter cannot produce a pass.
                if actual == refs and len(set(actual)) == 2:
                    report = dict(verdict="no_conflict", issue="no_conflict", subjects=[], frames=[1,10],
                                  evidence="黄色标记从第一方移到第二方。", fix="")
                elif actual == refs[::-1]:
                    report = dict(verdict="mismatch", issue="actor_target", subjects=[1,2], frames=[1,10],
                                  evidence="黄色标记从第二方移到第一方。", fix=FIX)
                else:
                    report = dict(verdict="uncertain", issue="uncertain", subjects=[], frames=[],
                                  evidence="无法确定方向。", fix="")
                self.respond({"choices":[{"finish_reason":"stop","message":{"content":json.dumps(report)}}]})

        case.worker.RequestHandlerClass = Handler
        base = f"http://127.0.0.1:{case.worker.server_port}/v1"
        target = dict(provider="openai", base_url=base, model="offline-colors")
        config.save_config({"rewriter":{"provider":"openai","openai":{"base_url":base,"model":target["model"]}}})
        ids = []
        for shade in ("red", "blue", "green"):
            file = case.data_dir / (shade + ".png")
            Image.new("RGB", (72, 72), shade).save(file)
            ids.append(jobs.add_asset_file(file)["id"])
        request = dict(mode="ref", character_id=ids[0], co_star_ids=ids[1:],
                       cast_roles=[{"role":"lead"}] * 3,
                       shot_cast=[[dict(subject=1, action="递出包裹"), dict(subject=2, action="接稳包裹")]],
                       prompt="只交接一次。", seconds=4, seed=19, aspect="1:1", resolution="480p")
        request["action_review_consent"] = dict(approved=True, target=target, shots=1, limit=1,
                                                portraits=cast_review.bindings(request, [0]))
        first = jobs.submit_video_job(request)
        second = case.poll(first, timeout=25)
        self.assertEqual(second["status"], "queued", second.get("review_message") or second.get("error"))
        final = case.poll(second, timeout=25)
        self.assertEqual(final["status"], "done", final.get("review_message") or final.get("error"))
        self.assertEqual(observations, [(15, ["red","blue"], ["blue","red"]), (15, ["red","blue"], ["red","blue"])])
        self.assertEqual(final["action_review"]["retakes"], [1])
        self.assertEqual(final["action_review"]["checks"], [2])
        self.assertEqual(len(case.worker.prompts), 2)
        self.assertEqual(final["segments"][0]["versions"][0]["action_report"]["issue"], "actor_target")
        self.assertEqual(final["segments"][0]["action_report"]["compared"], [1,2])
        path = config.OUTPUTS_DIR / final["local_file"]
        self.assertGreaterEqual(media.validate_video_output(path, 96), 96)
        self.assertEqual(path.read_bytes(), correct)
