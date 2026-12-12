"""ComfyUI adapter for the optional, isolated ByteDance LatentSync 1.6 worker."""
import io
import json
import math
import os
import re
import shutil
import signal
import subprocess
import tempfile
import time
from fractions import Fraction
from pathlib import Path

ROOT = Path("/content/h3-latentsync-1.6")
REPO = ROOT / "repo"
PYTHON = ROOT / ".venv/bin/python"
VIDEO = {".mp4", ".mov", ".webm", ".mkv", ".avi"}
AUDIO = {".aac", ".flac", ".m4a", ".mp3", ".ogg", ".wav"}
FORMATS = ["-protocol_whitelist", "file", "-format_whitelist", "mov,matroska,avi,wav,flac,aac,ogg,mp3"]
FFMPEG = ["ffmpeg", "-nostdin", "-loglevel", "error", "-y"]


def _ready():
    try:
        manifest = json.loads((ROOT / "ready.json").read_text(encoding="utf-8"))
        return (os.access(PYTHON, os.X_OK) and shutil.which("ffmpeg") and shutil.which("ffprobe")
                and (REPO / "scripts/inference.py").is_file()
                and isinstance(manifest, dict) and len(manifest) == 6
                and all((REPO / path).stat().st_size == size > 0 for path, size in manifest.items()))
    except (ValueError, OSError, TypeError):
        return False


def _input(name, extensions):
    import folder_paths

    if (not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9._-]{0,200}", name)
            or Path(name).suffix.lower() not in extensions):
        raise ValueError("口型同步需要上传的视频或音频文件名。")
    path = Path(folder_paths.get_input_directory()).resolve() / name
    if path.is_symlink() or not path.is_file() or path.stat().st_size <= 0:
        raise ValueError("口型同步素材缺失，请重新上传。")
    return path


def _timing(path):
    try:
        data = json.loads(subprocess.check_output(
            ["ffprobe", "-loglevel", "error", *FORMATS, "-select_streams", "v:0",
             "-show_entries", "stream=duration,width,height,avg_frame_rate,r_frame_rate:format=duration",
             "-of", "json", path], timeout=30))
        video = data["streams"][0]
        duration = float(video.get("duration") or data["format"]["duration"])
        rate = video.get("avg_frame_rate")
        fps = Fraction(video["r_frame_rate"] if rate in (None, "0/0", "0/1") else rate)
        short, long = sorted((int(video["width"]), int(video["height"])))
    except (subprocess.SubprocessError, KeyError, IndexError, ValueError, ZeroDivisionError, TypeError) as exc:
        raise ValueError("无法读取口型同步源视频的时长或帧率。") from exc
    if not (math.isfinite(duration) and 0 < duration <= 30 and 0 < fps <= 120
            and 0 < short <= 2160 and long <= 4096):
        raise ValueError("口型同步支持最多 30 秒、120 fps、4096×2160 或同尺寸竖屏视频。")
    return duration, fps


def _infer(work, check_interrupt):
    # LatentSync writes a hard-coded ./temp in addition to --temp_dir. A
    # private working directory also keeps user paths out of its shell commands.
    for name in ("scripts", "latentsync", "configs", "checkpoints", "stabilityai"):
        (work / name).symlink_to(REPO / name, target_is_directory=True)
    command = [PYTHON, "-E", "-s", "-m", "scripts.inference",
               "--unet_config_path", "configs/unet/stage2_512.yaml",
               "--inference_ckpt_path", "checkpoints/latentsync_unet.pt",
               "--inference_steps", "20", "--guidance_scale", "1.5", "--enable_deepcache",
               "--video_path", "input.mp4", "--audio_path", "voice.wav",
               "--video_out_path", "synced.mp4", "--temp_dir", "result"]
    env = dict(os.environ, HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1")
    with tempfile.TemporaryFile() as log:
        proc = subprocess.Popen(command, cwd=work, env=env, start_new_session=True,
                                stdout=log, stderr=subprocess.STDOUT)
        try:
            deadline = time.monotonic() + 3600
            while proc.poll() is None:
                check_interrupt()
                if time.monotonic() >= deadline:
                    raise TimeoutError("口型同步运行超时，请缩短素材后重试。")
                try:
                    proc.wait(timeout=0.5)
                except subprocess.TimeoutExpired:
                    pass
        finally:
            if proc.poll() is None:
                # Terminate ffmpeg children as well as the CUDA process.
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                proc.wait()
        output = work / "synced.mp4"
        if proc.returncode or not output.is_file() or not output.stat().st_size:
            log.seek(max(0, log.tell() - 4096))
            detail = log.read().decode("utf-8", "replace")
            print(detail, flush=True)
            if "Face not detected" in detail:
                raise RuntimeError("LatentSync 未持续检测到人脸，请使用单人正脸清晰、无遮挡的片段。")
            if "out of memory" in detail.lower():
                raise RuntimeError("LatentSync 显存不足，请缩短素材或使用更大显存的 GPU。")
            raise RuntimeError("LatentSync 推理失败，请检查 Colab 日志及模型安装。")


class H3LatentSync:
    @classmethod
    def INPUT_TYPES(cls):
        return {"required": {"video": ("STRING",), "audio": ("STRING",)}}

    RETURN_TYPES = ("VIDEO",)
    FUNCTION = "sync"
    CATEGORY = "H3 Studio/video"

    @classmethod
    def IS_CHANGED(cls, video, audio):
        return tuple(_input(name, ext).stat().st_mtime_ns
                     for name, ext in ((video, VIDEO), (audio, VIDEO if audio == video else AUDIO)))

    def sync(self, video, audio):
        import comfy.model_management as mm
        from comfy_api.latest import InputImpl

        source = _input(video, VIDEO)
        voice = source if audio == video else _input(audio, AUDIO)
        duration, fps = _timing(source)
        if not _ready():
            raise RuntimeError("LatentSync 安装不完整，请勾选 INSTALL_LATENTSYNC 重跑 ②③。")
        with tempfile.TemporaryDirectory(prefix="h3-lipsync-") as name:
            work = Path(name)
            (work / "input.mp4").symlink_to(source)
            # Align the driving track first so the upstream pipeline does not
            # loop the clip for longer audio or truncate it for shorter audio.
            try:
                subprocess.run([*FFMPEG, *FORMATS, "-i", voice, "-map", "0:a:0", "-ac", "2",
                                "-ar", "48000", "-af", "apad", "-t", str(duration),
                                "-c:a", "pcm_s16le", "voice.wav"], cwd=work, check=True, timeout=120)
            except subprocess.SubprocessError as exc:
                raise ValueError("无法读取口型同步音轨，请选择有效的配音或带原声的视频。") from exc

            mm.throw_exception_if_processing_interrupted()
            mm.unload_all_models()
            mm.soft_empty_cache()
            _infer(work, mm.throw_exception_if_processing_interrupted)
            mm.throw_exception_if_processing_interrupted()
            # LatentSync synthesizes 25 fps / 16 kHz. Use the source fps and
            # original-quality driving track for the subsequent ComfyUI nodes.
            try:
                subprocess.run([*FFMPEG, "-i", "synced.mp4", "-i", "voice.wav",
                                "-map", "0:v:0", "-map", "1:a:0", "-vf",
                                f"tpad=stop_mode=clone:stop_duration=0.2,fps={fps}",
                                "-t", str(duration), "-c:v", "libx264", "-crf", "16", "-pix_fmt", "yuv420p",
                                "-c:a", "aac", "-b:a", "192k", "output.mp4"],
                               cwd=work, check=True, timeout=300)
            except subprocess.SubprocessError as exc:
                raise RuntimeError("口型同步音视频合成失败，请检查 Colab 日志。") from exc
            return (InputImpl.VideoFromFile(io.BytesIO((work / "output.mp4").read_bytes())),)


NODE_CLASS_MAPPINGS = {"H3LatentSync": H3LatentSync} if _ready() else {}
