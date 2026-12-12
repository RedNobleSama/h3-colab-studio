"""Encode an ordered batch of H3 Studio training images for ComfyUI."""
import json
import re
from pathlib import Path

import folder_paths
import numpy as np
import torch
from PIL import Image


def _read_manifest(dataset):
    if not isinstance(dataset, str) or len(dataset) > 32_768:
        raise ValueError("Invalid training dataset")
    manifest = json.loads(dataset)
    if not isinstance(manifest, dict):
        raise ValueError("Invalid training manifest")
    run_id = manifest.get("run_id")
    side = manifest.get("side")
    items = manifest.get("images")
    if not isinstance(run_id, str) or not re.fullmatch(r"[0-9a-f]{32}", run_id):
        raise ValueError("Invalid training run ID")
    if type(side) is not int or side not in (512, 768):
        raise ValueError("Expected 512 or 768 pixel training images")
    if not isinstance(items, list) or not 2 <= len(items) <= 32:
        raise ValueError("Expected 2 to 32 training images")
    root = Path(folder_paths.get_input_directory())
    pairs = []
    for index, item in enumerate(items):
        # Construct each path here. No subfolders, annotated paths or arbitrary uploads.
        filename = f"h3train_{run_id}_{index}.png"
        if not isinstance(item, dict) or item.get("file") != filename:
            raise ValueError(f"Invalid training image {index + 1}")
        caption = item.get("caption")
        if not isinstance(caption, str) or not 1 <= len(caption.strip()) <= 350 or not caption.isprintable():
            raise ValueError(f"Invalid training caption {index + 1}")
        path = root / filename
        if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= 4 * 1024**2:
            raise ValueError(f"Training image {index + 1} is missing or invalid")
        pairs.append((path, caption))
    return side, pairs


class H3LoRAInputs:
    @classmethod
    def INPUT_TYPES(cls):
        return {"required": {"vae": ("VAE",), "clip": ("CLIP",), "dataset": ("STRING",)}}

    RETURN_TYPES = ("LATENT", "CONDITIONING")
    OUTPUT_IS_LIST = (True, True)
    FUNCTION = "encode"
    CATEGORY = "H3 Studio/training"

    def encode(self, vae, clip, dataset):
        side, pairs = _read_manifest(dataset)
        latents = []
        # Encode one HWC image at a time. Group all VAE work before CLIP work
        # to avoid repeated model swapping under memory pressure.
        for index, (path, _) in enumerate(pairs, 1):
            with Image.open(path, formats=["PNG"]) as image:
                if image.mode != "RGB" or image.size != (side, side) or image.n_frames != 1:
                    raise ValueError(f"Invalid training image format at position {index}")
                pixels = np.array(image, dtype=np.float32) / 255.0
            latents.append({"samples": vae.encode(torch.from_numpy(pixels)[None, ...])})
            del pixels
        positive = []
        for _, caption in pairs:
            conditioning = clip.encode_from_tokens_scheduled(clip.tokenize(caption))
            if len(conditioning) != 1:
                raise ValueError("Expected a single conditioning entry per training caption")
            positive.append(conditioning)
        return latents, positive


NODE_CLASS_MAPPINGS = {"H3LoRAInputs": H3LoRAInputs}
