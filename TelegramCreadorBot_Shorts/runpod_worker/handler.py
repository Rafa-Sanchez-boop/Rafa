"""RunPod Serverless worker for open-weight LTX-2.5 image-to-video animation."""
from __future__ import annotations

import base64
import os
import random
import tempfile
from pathlib import Path

import runpod
import torch
from huggingface_hub import hf_hub_download
from ltx_pipelines import DistilledPipeline
from ltx_pipelines.utils.media_io import encode_video
from ltx_pipelines.utils.model_paths import ModelPaths
from ltx_pipelines.utils.types import ImageConditioningInput, OffloadMode

MODEL_DIR = Path(os.environ.get("LTX_MODEL_DIR", "/runpod-volume/ltx-2.5"))
if not str(MODEL_DIR).startswith("/runpod-volume"):
    MODEL_DIR = Path("/runpod-volume/ltx-2.5")
MODEL_FILES = {
    "transformer": "diffusion_models/ltx-2.5-22b-distilled-transformer-bf16.safetensors",
    "text_encoder": "text_encoders/gemma4-12b-with-proj-ltx-2.5-bf16.safetensors",
    "video_vae": "vae/ltx-2.5-video-vae-bf16.safetensors",
    "audio_vae": "vae/ltx-2.5-audio-vae-bf16.safetensors",
    "upsampler": "latent_upscale_models/ltx-2.5-latent-spatial-upscaler-x2-bf16-1.0.safetensors",
}
PIPELINE: DistilledPipeline | None = None


def load_pipeline() -> DistilledPipeline:
    global PIPELINE
    if PIPELINE is not None:
        return PIPELINE
    if not torch.cuda.is_available():
        raise RuntimeError("No hay una GPU CUDA activa en el worker de RunPod.")

    token = os.environ.get("HF_TOKEN", "").strip() or None
    local_paths: dict[str, str] = {}
    MODEL_DIR.mkdir(parents=True, exist_ok=True)
    for name, repo_path in MODEL_FILES.items():
        local_file = MODEL_DIR / repo_path
        local_file.parent.mkdir(parents=True, exist_ok=True)
        if not local_file.exists():
            local_file = Path(hf_hub_download(
                repo_id="Lightricks/LTX-2.5",
                filename=repo_path,
                local_dir=str(MODEL_DIR),
                token=token,
            ))
        local_paths[name] = str(local_file)

    paths = ModelPaths.from_split(
        transformer_path=local_paths["transformer"],
        text_encoder_path=local_paths["text_encoder"],
        video_vae_path=local_paths["video_vae"],
        audio_vae_path=local_paths["audio_vae"],
    )
    PIPELINE = DistilledPipeline(
        model_paths=paths,
        spatial_upsampler_path=local_paths["upsampler"],
        loras=[],
        offload_mode=OffloadMode.CPU,
    )
    return PIPELINE


def _decode_image(encoded: str, destination: Path) -> None:
    raw = base64.b64decode(encoded, validate=True)
    if len(raw) > 8 * 1024 * 1024:
        raise ValueError("Cada imagen debe ser menor de 8 MB.")
    destination.write_bytes(raw)


def handler(event: dict) -> dict:
    job = event.get("input") or {}
    scenes = job.get("scenes")
    if not isinstance(scenes, list) or not 3 <= len(scenes) <= 7:
        raise ValueError("Se requieren entre 3 y 7 imágenes de escena.")
    if not torch.cuda.is_available():
        raise RuntimeError("Este worker requiere una GPU CUDA.")

    duration = max(35.0, min(55.0, float(job.get("duration_seconds", 40))))
    fps = max(12, min(24, int(job.get("fps", 24))))
    width, height = 720, 1280
    requested_frames = round(duration * fps)
    min_frames = round(35 * fps)
    min_frames = ((min_frames - 1) // 8) * 8 + 1
    num_frames = max(min_frames, ((requested_frames - 1) // 8) * 8 + 1)
    actual_seconds = (num_frames - 1) / fps
    prompt = str(job.get("prompt", ""))[:7000].strip()
    if not prompt:
        raise ValueError("Falta el prompt de animación.")

    with tempfile.TemporaryDirectory(prefix="ltx_story_") as temp:
        root = Path(temp)
        image_inputs = []
        for index, scene in enumerate(scenes):
            encoded = str(scene.get("image_base64", ""))
            if not encoded:
                raise ValueError(f"Falta la imagen de la escena {index + 1}.")
            image_path = root / f"scene_{index + 1:02d}.jpg"
            _decode_image(encoded, image_path)
            frame_idx = 0 if index == 0 else round(index * (num_frames - 1) / (len(scenes) - 1))
            image_inputs.append(ImageConditioningInput.at(
                str(image_path), frame_idx=frame_idx, strength=0.9
            ))

        pipeline = load_pipeline()
        seed = int(job.get("seed", random.randrange(0, 2**31)))
        with torch.inference_mode():
            output = pipeline(
                prompt=prompt,
                seed=seed,
                height=height,
                width=width,
                frame_rate=float(fps),
                images=image_inputs,
                num_frames=num_frames,
            )
            output_path = root / "animated.mp4"
            encode_video(output.video, float(fps), None, str(output_path), video_chunks_number=None)

        if not output_path.is_file() or output_path.stat().st_size < 100_000:
            raise RuntimeError("LTX-2.5 no produjo un MP4 válido.")
        with output_path.open("rb") as handle:
            encoded_video = base64.b64encode(handle.read()).decode("ascii")
        del output, pipeline
        torch.cuda.empty_cache()
        return {
            "video_base64": encoded_video,
            "duration_seconds": actual_seconds,
            "width": width,
            "height": height,
            "fps": fps,
            "model": "LTX-2.5 Distilled",
        }


if __name__ == "__main__":
    runpod.serverless.start({"handler": handler})
