#!/usr/bin/env python3
"""Private Telegram bot that creates original narrated vertical story videos."""
from __future__ import annotations

import base64
import gc
import json
import logging
import os
import re
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from textwrap import wrap

from openai import OpenAI
from PIL import Image, ImageDraw, ImageFont

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

TELEGRAM_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
OPENAI_KEY = os.environ.get("OPENAI_API_KEY", "").strip()
TEXT_MODEL = os.environ.get("OPENAI_MODEL", "gpt-6.2-astra").strip()
IMAGE_MODEL = os.environ.get("OPENAI_IMAGE_MODEL", "gpt-image-2").strip()
VOICE_MODEL = os.environ.get("OPENAI_VOICE_MODEL", "gpt-4o-mini-tts").strip()
VOICE = os.environ.get("OPENAI_VOICE", "coral").strip()
RUNPOD_API_KEY = os.environ.get("RUNPOD_API_KEY", "").strip()
RUNPOD_ENDPOINT_ID = os.environ.get("RUNPOD_ENDPOINT_ID", "").strip()
RUNPOD_API_ROOT = "https://api.runpod.ai/v2/" + RUNPOD_ENDPOINT_ID
RUNPOD_MAX_SECONDS = max(300, min(1200, int(os.environ.get("RUNPOD_MAX_SECONDS", "1200"))))
ALLOWED_USERS = {
    int(value.strip())
    for value in os.environ.get("TELEGRAM_ALLOWED_USER_IDS", "").split(",")
    if value.strip().isdigit()
}
MAX_SCENES = max(3, min(7, int(os.environ.get("MAX_SCENES", "5"))))
API_ROOT = "https://api.telegram.org/bot" + TELEGRAM_TOKEN
OPENAI = OpenAI(api_key=OPENAI_KEY) if OPENAI_KEY else None
WAITING_FOR_IDEA: set[int] = set()
BUSY_USERS: set[int] = set()

if not TELEGRAM_TOKEN:
    raise SystemExit("Set TELEGRAM_BOT_TOKEN in the hosting service secrets.")
if not OPENAI_KEY:
    raise SystemExit("Set OPENAI_API_KEY in the hosting service secrets.")
if not ALLOWED_USERS:
    raise SystemExit("Set TELEGRAM_ALLOWED_USER_IDS to your numeric Telegram user ID.")


def telegram(method: str, payload: dict, timeout: int = 75) -> dict:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        f"{API_ROOT}/{method}", data=body,
        headers={"Content-Type": "application/json"}, method="POST"
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        result = json.loads(response.read().decode("utf-8"))
    if not result.get("ok"):
        raise RuntimeError(result.get("description", "Telegram no aceptó la solicitud."))
    return result


def send_text(chat_id: int, text: str) -> None:
    text = text.strip() or "No pude completar esa solicitud."
    while text:
        piece, text = text[:3900], text[3900:]
        telegram("sendMessage", {"chat_id": chat_id, "text": piece})


def send_file(chat_id: int, path: Path, method: str, caption: str = "") -> None:
    boundary = "----TelegramCreatorBoundary7MA4YWxkTrZu0gW"
    field = "video" if method == "sendVideo" else "document"
    mime = "video/mp4" if field == "video" else "text/plain; charset=utf-8"
    body = bytearray()
    for key, value in (("chat_id", str(chat_id)), ("caption", caption[:900])):
        body.extend(f"--{boundary}\r\n".encode())
        body.extend(f'Content-Disposition: form-data; name="{key}"\r\n\r\n'.encode())
        body.extend(value.encode("utf-8"))
        body.extend(b"\r\n")
    body.extend(f"--{boundary}\r\n".encode())
    body.extend(f'Content-Disposition: form-data; name="{field}"; filename="{path.name}"\r\n'.encode())
    body.extend(f"Content-Type: {mime}\r\n\r\n".encode())
    body.extend(path.read_bytes())
    body.extend(f"\r\n--{boundary}--\r\n".encode())
    request = urllib.request.Request(
        f"{API_ROOT}/{method}", data=bytes(body),
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"}, method="POST"
    )
    with urllib.request.urlopen(request, timeout=180) as response:
        result = json.loads(response.read().decode("utf-8"))
    if not result.get("ok"):
        raise RuntimeError(result.get("description", "Telegram no pudo enviar el archivo."))


def model_json(idea: str) -> dict:
    assert OPENAI is not None
    instruction = f"""Escribe una historieta breve, original y apta para Shorts, en español natural.
Debe tener {MAX_SCENES} escenas y durar entre 35 y 55 segundos al narrarla. Escribe entre 95 y 125 palabras de narración, con gancho en la primera frase y un cierre que invite a comentar.
No uses personajes protegidos de franquicias, historias copiadas, afirmaciones sobre hechos reales ni contenido gráfico.
Devuelve SOLAMENTE JSON válido con esta forma:
{{"title":"título corto","narration":"narración completa, sin etiquetas de escena","scenes":[{{"visual":"descripción visual en inglés para generar una imagen vertical, sin texto visible","motion":"acción continua del personaje y movimiento de cámara en inglés","caption":"subtítulo muy corto en español para esta escena"}}],"description":"descripción original para YouTube","hashtags":["#Shorts","#Historias"]}}
Todas las escenas deben mantener el mismo personaje. Incluye en cada visual la descripción estable del protagonista y estilo. No pongas palabras, letras ni marcas dentro de las imágenes.
En motion describe movimiento visible y continuo del protagonista, objetos y cámara; no uses solo zoom o paneo. Las escenas deben conectarse como una sola historia.
"""
    response = OPENAI.responses.create(
        model=TEXT_MODEL,
        instructions=instruction,
        input=f"Tema o idea del dueño del canal: {idea[:1200]}",
        store=False,
    )
    raw = response.output_text.strip()
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        match = re.search(r"\{[\s\S]*\}", raw)
        if not match:
            raise RuntimeError("La IA no devolvió una historia válida.") from None
        data = json.loads(match.group(0))
    scenes = data.get("scenes")
    narration = str(data.get("narration", "")).strip()
    if not narration or not isinstance(scenes, list) or len(scenes) < 3:
        raise RuntimeError("La historia llegó incompleta. Intenta con otra idea.")
    data["scenes"] = scenes[:MAX_SCENES]
    for scene in data["scenes"]:
        scene["motion"] = str(scene.get("motion", "")).strip() or "The character performs the story action continuously; natural body and object motion, subtle expressive gestures, smooth cinematic camera movement."
    return data


def generate_image(prompt: str, target: Path) -> None:
    assert OPENAI is not None
    result = OPENAI.images.generate(
        model=IMAGE_MODEL,
        prompt=("Vertical 9:16 illustrated story frame for a short video. "
                "Cinematic polished 2D animation, expressive characters, coherent colors, "
                "clear composition, no text, no letters, no logos. Scene: " + prompt[:1400]),
        size="1024x1536",
        quality="medium",
        output_format="png",
    )
    encoded = result.data[0].b64_json
    if not encoded:
        raise RuntimeError("El generador de imágenes no devolvió una imagen.")
    target.write_bytes(base64.b64decode(encoded))
    del result, encoded


def generate_voice(narration: str, target: Path) -> None:
    assert OPENAI is not None
    result = OPENAI.audio.speech.create(
        model=VOICE_MODEL,
        voice=VOICE,
        input=narration[:4000],
        instructions="Narra en español latino con voz clara, natural y expresiva, a ritmo moderado y con pausas breves. La narración debe durar entre 35 y 55 segundos.",
        response_format="mp3",
    )
    result.stream_to_file(str(target))


def font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for candidate in ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", "/usr/share/fonts/truetype/liberation2/LiberationSans-Bold.ttf"):
        if Path(candidate).exists():
            return ImageFont.truetype(candidate, size)
    return ImageFont.load_default()


def caption_frame(source: Path, target: Path, caption: str) -> None:
    with Image.open(source) as opened:
        image = opened.convert("RGB")
    width, height = 720, 1280
    ratio = max(width / image.width, height / image.height)
    resized = image.resize((int(image.width * ratio), int(image.height * ratio)), Image.Resampling.LANCZOS)
    left = (resized.width - width) // 2
    top = (resized.height - height) // 2
    frame = resized.crop((left, top, left + width, top + height)).convert("RGBA")
    overlay = Image.new("RGBA", frame.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    text_font = font(40)
    lines = wrap(caption.strip(), width=24)[:3] or [""]
    line_height = 54
    box_height = len(lines) * line_height + 70
    y0 = height - box_height - 115
    draw.rounded_rectangle((48, y0, width - 48, y0 + box_height), radius=32, fill=(0, 0, 0, 190))
    y = y0 + 35
    for line in lines:
        bounds = draw.textbbox((0, 0), line, font=text_font, stroke_width=1)
        x = (width - (bounds[2] - bounds[0])) // 2
        draw.text((x, y), line, font=text_font, fill=(255, 255, 255, 255), stroke_width=1, stroke_fill=(0, 0, 0, 255))
        y += line_height
    Image.alpha_composite(frame, overlay).convert("RGB").save(target, quality=92)


def audio_duration(path: Path) -> float:
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
        check=True, capture_output=True, text=True
    )
    return float(result.stdout.strip())


def runpod_call(method: str, path: str, payload: dict | None = None, timeout: int = 45) -> dict:
    if not RUNPOD_API_KEY or not RUNPOD_ENDPOINT_ID:
        raise RuntimeError(
            "La animación por GPU todavía no está conectada. Configura RUNPOD_API_KEY y "
            "RUNPOD_ENDPOINT_ID en Render; no enviaré un montaje de imágenes fijas como si fuera video animado."
        )
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    request = urllib.request.Request(
        RUNPOD_API_ROOT + path,
        data=body,
        headers={"Authorization": f"Bearer {RUNPOD_API_KEY}", "Content-Type": "application/json"},
        method=method,
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            result = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:500]
        if exc.code == 401:
            raise RuntimeError("RunPod rechazó la clave API. Revisa RUNPOD_API_KEY en Render.") from None
        if exc.code == 404:
            raise RuntimeError("RunPod no encontró el endpoint. Revisa RUNPOD_ENDPOINT_ID en Render.") from None
        raise RuntimeError(f"RunPod respondió HTTP {exc.code}: {detail}") from None
    if not isinstance(result, dict):
        raise RuntimeError("RunPod devolvió una respuesta inválida.")
    return result


def image_payload(path: Path) -> str:
    with Image.open(path) as source:
        image = source.convert("RGB")
        image.thumbnail((512, 896), Image.Resampling.LANCZOS)
        from io import BytesIO
        buffer = BytesIO()
        image.save(buffer, format="JPEG", quality=82, optimize=True)
        return base64.b64encode(buffer.getvalue()).decode("ascii")


def animate_scenes(data: dict, scene_files: list[Path], duration: float, target: Path) -> None:
    scene_items = []
    for scene, image_path in zip(data["scenes"], scene_files):
        scene_items.append({
            "image_base64": image_payload(image_path),
            "visual": str(scene.get("visual", ""))[:700],
            "motion": str(scene.get("motion", ""))[:700],
        })
    prompt_lines = [
        "Create a continuous, polished, family-friendly 9:16 animated story. Preserve the same character design, colors, clothing, and setting from the supplied story frames.",
        "Show visible character and object motion, expressive gestures, and smooth camera movement throughout; do not make a slideshow or add text, captions, logos, or borders.",
    ]
    for index, scene in enumerate(data["scenes"], 1):
        prompt_lines.append(f"Scene {index}: {str(scene.get('visual', ''))[:500]}. Action and camera: {str(scene.get('motion', ''))[:500]}.")
    payload = {
        "input": {
            "prompt": "\n".join(prompt_lines),
            "duration_seconds": round(duration, 2),
            "width": 720,
            "height": 1280,
            "fps": 24,
            "scenes": scene_items,
        },
        "policy": {"executionTimeout": RUNPOD_MAX_SECONDS * 1000, "ttl": RUNPOD_MAX_SECONDS * 1000 + 600000},
    }
    job = runpod_call("POST", "/run", payload, timeout=60)
    job_id = str(job.get("id", ""))
    if not job_id:
        raise RuntimeError("RunPod no devolvió el identificador del trabajo.")
    deadline = time.monotonic() + RUNPOD_MAX_SECONDS + 300
    interval = 2
    while time.monotonic() < deadline:
        time.sleep(interval)
        result = runpod_call("GET", f"/status/{job_id}", timeout=45)
        status = str(result.get("status", "")).upper()
        if status == "COMPLETED":
            output = result.get("output") or {}
            encoded = output.get("video_base64") if isinstance(output, dict) else None
            if not encoded:
                raise RuntimeError("El worker GPU terminó, pero no devolvió el video MP4.")
            try:
                target.write_bytes(base64.b64decode(encoded, validate=True))
            except Exception:
                raise RuntimeError("El video que devolvió el worker GPU estaba incompleto.") from None
            if not target.exists() or target.stat().st_size < 100_000:
                raise RuntimeError("El video MP4 devuelto está vacío o incompleto.")
            return
        if status in {"FAILED", "CANCELLED", "TIMED_OUT"}:
            detail = result.get("error") or (result.get("output") or {}).get("error") or status
            raise RuntimeError(f"Falló la animación en GPU: {str(detail)[:350]}")
        interval = min(interval * 2, 20)
    raise RuntimeError("La animación en GPU excedió el tiempo máximo. Revisa el estado del endpoint en RunPod.")


def subtitles_file(data: dict, duration: float, target: Path) -> None:
    scenes = data["scenes"]
    weights = [max(1, len(str(scene.get("caption", "")).split())) for scene in scenes]
    total = sum(weights)
    elapsed = 0.0
    blocks = []
    for index, (scene, weight) in enumerate(zip(scenes, weights), 1):
        end = duration if index == len(scenes) else elapsed + duration * weight / total
        def stamp(seconds: float) -> str:
            ms = round(seconds * 1000)
            hours, ms = divmod(ms, 3_600_000)
            minutes, ms = divmod(ms, 60_000)
            secs, ms = divmod(ms, 1000)
            return f"{hours:02d}:{minutes:02d}:{secs:02d},{ms:03d}"
        caption = str(scene.get("caption", "")).strip().replace("-->", "→")
        blocks.append(f"{index}\n{stamp(elapsed)} --> {stamp(end)}\n{caption}\n")
        elapsed = end
    target.write_text("\n".join(blocks), encoding="utf-8")


def create_mp4(data: dict, folder: Path) -> Path:
    scenes = data["scenes"]
    narration = data["narration"]
    voice = folder / "narration.mp3"
    generate_voice(narration, voice)

    raw_images: list[Path] = []
    for index, scene in enumerate(scenes, 1):
        raw = folder / f"scene_{index}.png"
        generate_image(str(scene.get("visual", "")), raw)
        raw_images.append(raw)
        gc.collect()

    duration = audio_duration(voice)
    if not 35 <= duration <= 55:
        raise RuntimeError(
            f"La narración salió de {duration:.1f} segundos. No enviaré un clip incompleto; "
            "vuelve a intentarlo para obtener una narración de entre 35 y 55 segundos."
        )
    logging.info("Scene stills are ready; starting GPU animation job.")
    animated = folder / "animated.mp4"
    animate_scenes(data, raw_images, duration, animated)
    subtitles = folder / "captions.srt"
    subtitles_file(data, duration, subtitles)
    output = folder / "short.mp4"
    subtitle_path = subtitles.as_posix().replace(":", r"\:").replace("'", r"\'")
    subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(animated), "-i", str(voice),
         "-vf", f"scale=720:1280:force_original_aspect_ratio=increase,crop=720:1280,fps=24,subtitles='{subtitle_path}':force_style='FontName=DejaVu Sans,FontSize=20,Outline=2,Shadow=1,Alignment=2,MarginV=140',format=yuv420p",
         "-c:v", "libx264", "-preset", "ultrafast", "-threads", "1", "-crf", "25", "-c:a", "aac", "-b:a", "128k",
         "-t", f"{duration:.3f}", "-shortest", "-movflags", "+faststart", str(output)],
        check=True, timeout=300
    )
    rendered_duration = audio_duration(output)
    if rendered_duration < duration - 1.0:
        raise RuntimeError(
            f"El montaje quedó en {rendered_duration:.1f} segundos aunque la narración dura "
            f"{duration:.1f}. No enviaré el video incompleto; revisa FFmpeg."
        )
    return output


def metadata_file(data: dict, target: Path) -> None:
    tags = data.get("hashtags", ["#Shorts", "#Historias"])
    if not isinstance(tags, list):
        tags = ["#Shorts", "#Historias"]
    lines = [
        f"TÍTULO: {data.get('title', 'Historieta original')}",
        "",
        "DESCRIPCIÓN:",
        str(data.get("description", "Historieta original creada para este canal.")),
        "",
        "HASHTAGS: " + " ".join(str(tag) for tag in tags[:8]),
        "",
        "GUION DE NARRACIÓN:",
        str(data.get("narration", "")),
        "",
        "Revisa el video antes de publicarlo. La monetización depende de la revisión y las políticas de YouTube; generar el video no garantiza ingresos.",
    ]
    target.write_text("\n".join(lines), encoding="utf-8")


def build_short(chat_id: int, user_id: int, idea: str) -> None:
    if user_id in BUSY_USERS:
        send_text(chat_id, "Ya estoy preparando tu video. Te lo envío aquí cuando termine.")
        return
    BUSY_USERS.add(user_id)
    try:
        if not RUNPOD_API_KEY or not RUNPOD_ENDPOINT_ID:
            raise RuntimeError(
                "Falta conectar la GPU de RunPod (RUNPOD_API_KEY y RUNPOD_ENDPOINT_ID en Render). "
                "No te enviaré una presentación de imágenes fijas como si fuera un Short animado."
            )
        send_text(chat_id, "Estoy creando la historia, las escenas, la voz y el Short. Puede tardar unos minutos.")
        data = model_json(idea)
        with tempfile.TemporaryDirectory(prefix="tg_short_") as temp:
            folder = Path(temp)
            video = create_mp4(data, folder)
            if video.stat().st_size > 49 * 1024 * 1024:
                raise RuntimeError("El video quedó demasiado pesado para enviarlo por Telegram.")
            title = str(data.get("title", "Short original"))[:180]
            seconds = audio_duration(video)
            send_file(chat_id, video, "sendVideo", f"{title}\nShort vertical animado de {seconds:.0f} segundos, con movimiento, narración y subtítulos. Revísalo antes de subirlo a YouTube.")
            metadata = folder / "youtube_metadata.txt"
            metadata_file(data, metadata)
            send_file(chat_id, metadata, "sendDocument", "Título, descripción, hashtags y guion para YouTube.")
    except Exception as exc:
        logging.exception("Short generation failed")
        detail = str(exc) if isinstance(exc, RuntimeError) else "Hubo un problema con la IA o el montaje. Revisa las claves y el saldo de la API."
        send_text(chat_id, "No pude terminar el video. " + detail[:700])
    finally:
        BUSY_USERS.discard(user_id)


def help_text() -> str:
    return (
        "🎬 Creador de historietas para YouTube Shorts\n\n"
        "Toca /crear y dime el tema, por ejemplo: una historia de suspenso sobre un mensaje misterioso.\n"
        "Te devuelve el MP4 vertical con escenas animadas por GPU, narración y subtítulos, más un archivo con título, descripción y hashtags.\n\n"
        "/crear — empezar un video\n"
        "/ideas — sugerir temas originales\n"
        "/ayuda — ver estas instrucciones\n\n"
        "Revisa cada video antes de subirlo. La monetización depende de las reglas y revisión de YouTube; el bot no puede garantizar ingresos ni publicar por ti."
    )


def handle_message(message: dict) -> None:
    chat = message.get("chat", {})
    sender = message.get("from", {})
    chat_id, user_id = chat.get("id"), sender.get("id")
    text = (message.get("text") or "").strip()
    if chat.get("type") != "private" or not chat_id or not user_id:
        return
    if user_id not in ALLOWED_USERS:
        if text.startswith(("/start", "/id")):
            send_text(chat_id, f"Este creador es privado. Tu ID de Telegram es {user_id}; el dueño debe autorizarlo.")
        return
    if text.startswith("/start"):
        send_text(chat_id, "¡Listo! Puedo convertir una idea en una historieta vertical para Shorts.\n\n" + help_text())
    elif text.startswith(("/ayuda", "/help")):
        send_text(chat_id, help_text())
    elif text.startswith("/ideas"):
        send_text(chat_id, "Prueba una de estas ideas:\n• Un audio que llega desde un teléfono apagado\n• El último pasajero del autobús\n• Una caja que aparece cada noche en la puerta\n\nEscribe /crear y dime cuál quieres.")
    elif text.startswith("/crear"):
        idea = text[len("/crear"):].strip()
        if idea:
            WAITING_FOR_IDEA.discard(user_id)
            build_short(chat_id, user_id, idea)
        else:
            WAITING_FOR_IDEA.add(user_id)
            send_text(chat_id, "¿De qué quieres la historieta? Dime el género y la idea. Ejemplo: suspenso, una mujer recibe un mensaje de su propio número a las 2:17 a. m.")
    elif user_id in WAITING_FOR_IDEA and text:
        WAITING_FOR_IDEA.discard(user_id)
        build_short(chat_id, user_id, text)
    elif text:
        send_text(chat_id, "Para crear un video, escribe /crear y luego dime la idea. Usa /ayuda para ver los comandos.")


def main() -> None:
    # Discard stale Telegram messages left queued after an OOM restart.
    pending = telegram("getUpdates", {"offset": -1, "timeout": 0, "allowed_updates": ["message"]}, timeout=10)
    updates = pending.get("result", [])
    offset = updates[-1]["update_id"] + 1 if updates else None
    if updates:
        logging.info("Skipped stale queued Telegram updates at startup after worker restart.")
    logging.info("Telegram Shorts creator starting; text model=%s image model=%s", TEXT_MODEL, IMAGE_MODEL)
    while True:
        try:
            payload = {"timeout": 50, "allowed_updates": ["message"]}
            if offset is not None:
                payload["offset"] = offset
            data = telegram("getUpdates", payload, timeout=65)
            for update in data.get("result", []):
                offset = update["update_id"] + 1
                message = update.get("message")
                if message:
                    try:
                        handle_message(message)
                    except Exception:
                        logging.exception("Update handler failed")
        except urllib.error.HTTPError as exc:
            logging.error("Telegram API HTTP %s; retrying", exc.code)
            time.sleep(5)
        except Exception:
            logging.exception("Polling failed; retrying")
            time.sleep(5)


if __name__ == "__main__":
    main()
