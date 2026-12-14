"""Bounded-memory ComfyUI worker for SeedVR2 restoration and RIFE interpolation."""
import io
import shutil
import subprocess
import tempfile
from contextlib import ExitStack, contextmanager
from fractions import Fraction
from pathlib import Path

VIDEO_FORMATS = "mov,matroska,avi"


def _frames(source):
    import av
    import numpy as np

    with av.open(str(source), options={"protocol_whitelist": "file", "format_whitelist": VIDEO_FORMATS}) as container:
        for frame in container.decode(video=0):
            rgb = frame.to_ndarray(format="rgb24")
            # Match ComfyUI's display orientation for phone videos.
            yield np.rot90(rgb, round((getattr(frame, "rotation", 0) or 0) / 90))


def _windows(frames, overlap, size=17):
    """4k+1 pixel frames per SeedVR2 pass. One-frame lookahead identifies EOF."""
    batch = []
    for frame in frames:
        batch.append(frame)
        if len(batch) > size:
            yield batch[:size], False
            del batch[:size - overlap]
    if not batch:
        raise ValueError("没有可解码的视频帧。")
    yield batch, True


def _upscale_sharpen(images, resolution):
    """High-quality Lanczos resize with mild detail-preserving unsharp mask (zero flicker)."""
    import torch.nn.functional as F
    from comfy.utils import common_upscale

    h, w = images.shape[1:3]
    scale = resolution / min(h, w)
    height = max(2, round(h * scale) // 2 * 2)
    width = max(2, round(w * scale) // 2 * 2)
    nchw = images.movedim(-1, 1)
    up = common_upscale(nchw, width, height, "lanczos", "disabled")
    # Subtle 3x3 average blur unsharp mask keeps edges crisp at 2K/4K without ringing.
    blur = F.avg_pool2d(up, kernel_size=3, stride=1, padding=1)
    sharp = (up + 0.22 * (up - blur)).clamp_(0.0, 1.0)
    return sharp.movedim(1, -1)


def _seedvr2_pass(images, resolution, model, vae, *, tiled=False):
    """Run one SeedVR2 restoration pass, optionally using tiled VAE encode/decode."""
    import nodes
    from comfy.utils import common_upscale
    from comfy_extras.nodes_seedvr import SeedVR2Conditioning, SeedVR2PostProcessing, SeedVR2Preprocess

    h, w = images.shape[1:3]
    scale = resolution / min(h, w)
    height, width = round(h * scale), round(w * scale)
    reference = common_upscale(images.movedim(-1, 1), width, height, "lanczos", "disabled").movedim(1, -1)
    padded = SeedVR2Preprocess.execute(reference)[0]
    if tiled and hasattr(nodes, "VAEEncodeTiled") and hasattr(nodes, "VAEDecodeTiled"):
        latent = nodes.VAEEncodeTiled().encode(vae, padded, tile_size=512, overlap=64)[0]
    else:
        latent = nodes.VAEEncode().encode(vae, padded)[0]
    del padded
    positive, negative = SeedVR2Conditioning.execute(model, latent).result
    latent = nodes.KSampler().sample(model, 0, 1, 1.0, "euler", "simple", positive, negative, latent)[0]
    if tiled and hasattr(nodes, "VAEDecodeTiled"):
        decoded = nodes.VAEDecodeTiled().decode(vae, latent, tile_size=512, overlap=64)[0]
    else:
        decoded = nodes.VAEDecode().decode(vae, latent)[0]
    # Also removes the VAE's 16-pixel spatial padding and 4k+1 temporal padding.
    return SeedVR2PostProcessing.execute(decoded, reference, "none")[0]


def _restore(images, resolution, model, vae):
    """Run SeedVR2 restoration: direct for 720p/1080p, tiled 2K with OOM fallback, two-stage 4K."""
    if resolution <= 1080:
        return _seedvr2_pass(images, resolution, model, vae, tiled=False)
    if resolution == 1440:
        import torch
        try:
            return _seedvr2_pass(images, 1440, model, vae, tiled=True)
        except RuntimeError as exc:
            if "out of memory" not in str(exc).lower():
                raise
            if torch.cuda.is_available():
                torch.cuda.empty_cache()
            restored_1080 = _seedvr2_pass(images, 1080, model, vae, tiled=False)
            return _upscale_sharpen(restored_1080, 1440)
    # 2160p (4K): SeedVR2 restores real texture at 1080p, then crisp 2x upscale to 4K safely within 24GB VRAM.
    restored_1080 = _seedvr2_pass(images, 1080, model, vae, tiled=False)
    return _upscale_sharpen(restored_1080, resolution)


def _batches(source, resolution, model, vae, interp_model):
    import numpy as np
    import torch
    from comfy.model_management import throw_exception_if_processing_interrupted

    if interp_model is not None:
        from comfy_extras.nodes_frame_interpolation import FrameInterpolate

    if resolution == 1440:
        window_size, overlap = 9, 3
    elif resolution:
        window_size, overlap = 17, 5
    else:
        window_size, overlap = 17, 1
    tail = None
    for batch, final in _windows(_frames(source), overlap, size=window_size):
        throw_exception_if_processing_interrupted()
        images = torch.from_numpy(np.stack(batch)).float().div_(255.0)
        if resolution:
            images = _restore(images, resolution, model, vae)
            if tail is not None:
                # Anchor the boundary frame used for interpolation in the last
                # window, then crossfade the remaining shared frames.
                for n, prev in enumerate(tail):
                    images[n].lerp_(prev, 1.0 - n / (overlap - 1))
            tail = None if final else images[-overlap:].clone()

        count = len(batch) if final else len(batch) - overlap
        if len(images) != len(batch):
            raise RuntimeError("修复后的帧数异常，请更新 ComfyUI。")
        if interp_model is not None:
            # Keep the next frame as context so RIFE also sees cross-window
            # pairs. The native 2x output has 2N-1 frames; hold the last once.
            images = FrameInterpolate.execute(interp_model, images[:count + 1], 2)[0]
            if final:
                images = torch.cat((images, images[-1:]))
            count *= 2
        if len(images) < count:
            raise RuntimeError("补帧后的帧数异常，请更新 ComfyUI。")
        yield images[:count]
        del images


@contextmanager
def _encoder(source, dest, width, height, fps):
    # Encode as frames arrive. This keeps the output tensor out of ComfyUI's
    # cache and preserves an optional soundtrack, padding short audio only.
    cmd = [
        "ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24",
        "-s", f"{width}x{height}", "-framerate", str(fps), "-i", "pipe:0",
        "-protocol_whitelist", "file", "-format_whitelist", VIDEO_FORMATS, "-i", str(source),
        "-map", "0:v:0", "-map", "1:a:0?",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "16", "-pix_fmt", "yuv420p", "-movflags", "+faststart",
        "-c:a", "aac", "-b:a", "192k", "-af", "apad", "-shortest", str(dest),
    ]
    with subprocess.Popen(cmd, stdin=subprocess.PIPE) as encoder:
        try:
            yield encoder.stdin
            encoder.stdin.close()
            if encoder.wait(timeout=120):
                raise RuntimeError("视频编码失败，请检查算力端的 FFmpeg 日志和剩余磁盘空间。")
        finally:
            if encoder.poll() is None:
                encoder.kill()


class H3EnhanceVideo:
    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "video": ("VIDEO",), "resolution": ("INT", {"default": 1080, "min": 0, "max": 2160}),
                "fps": ("FLOAT", {"default": 24.0, "min": 1.0, "max": 120.0}),
            },
            "optional": {"model": ("MODEL",), "vae": ("VAE",), "interp_model": ("INTERP_MODEL",)},
        }

    RETURN_TYPES = ("VIDEO",)
    FUNCTION = "enhance"
    CATEGORY = "H3 Studio/video"

    def enhance(self, video, resolution, fps, model=None, vae=None, interp_model=None):
        import comfy.utils
        from comfy.model_management import throw_exception_if_processing_interrupted
        from comfy_api.latest import InputImpl

        if resolution not in (0, 720, 1080, 1440, 2160) or (resolution and (model is None or vae is None)):
            raise ValueError("请检查 SeedVR2 模型、VAE 与目标分辨率（720/1080/1440/2160）。")
        if not resolution and interp_model is None:
            raise ValueError("缺少增强模型。")
        factor = 2 if interp_model is not None else 1
        if not 1 <= fps <= 120 / factor:
            raise ValueError("输出帧率超出范围。")
        rate = Fraction(fps).limit_denominator(100000) * factor
        total = max(1, video.get_frame_count())
        progress = comfy.utils.ProgressBar(total)
        progress.update_absolute(0)
        with tempfile.TemporaryDirectory(prefix="h3-enhance-") as directory:
            source = video.get_stream_source()
            if isinstance(source, io.BytesIO):
                # The preceding LatentSync node hands off compressed video.
                dest = Path(directory) / "synced.mp4"
                dest.write_bytes(source.getbuffer())
                source = dest
            source = Path(source).resolve(strict=True)
            dest = Path(directory) / "finished.mp4"
            written = 0
            stream = None
            with ExitStack() as stack:
                for images in _batches(source, resolution, model, vae, interp_model):
                    if stream is None:
                        h, w = images.shape[1:3]
                        h, w = h - h % 2, w - w % 2
                        stream = stack.enter_context(_encoder(source, dest, w, h, rate))
                    for image in images:
                        throw_exception_if_processing_interrupted()
                        frame = image[:h, :w].mul(255).round_().clamp_(0, 255).byte().cpu().numpy()
                        stream.write(frame.tobytes())
                    written += len(images)
                    progress.update_absolute(min(total, written // factor))
                    del images, image
            return (InputImpl.VideoFromFile(io.BytesIO(dest.read_bytes())),)


NODE_CLASS_MAPPINGS = {"H3EnhanceVideo": H3EnhanceVideo} if shutil.which("ffmpeg") else {}
