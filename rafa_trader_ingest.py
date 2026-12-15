"""Owner-authorized Telegram media intake for the isolated trader study."""
import hashlib
import json
import logging
import os
import re
import sqlite3
import subprocess
import tempfile
import threading
import time
from pathlib import Path
import requests

log = logging.getLogger("rafa-trader-ingest")
ROOT = Path(os.getenv("RAFA_TRADER_DATA_DIR", "/var/data/rafa_trader_study"))
DB = ROOT / "study.sqlite3"
MAX_BYTES = 20 * 1024 * 1024
EXTENSIONS = {".txt",".md",".mp4",".mov",".webm",".m4a",".mp3",".ogg",".wav"}
VIDEO = {".mp4",".mov",".webm"}
SCHEMA = """CREATE TABLE IF NOT EXISTS media_queue(
    unique_id TEXT PRIMARY KEY, file_id TEXT NOT NULL, extension TEXT NOT NULL,
    title TEXT NOT NULL, created REAL NOT NULL, status TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '', manifest_id TEXT)"""

def connect():
    ROOT.mkdir(parents=True,exist_ok=True)
    db=sqlite3.connect(DB,timeout=10)
    db.row_factory=sqlite3.Row
    db.execute("PRAGMA journal_mode=WAL")
    db.execute(SCHEMA)
    db.commit()
    return db

def media_info(message):
    reply=message.get("reply_to_message") or {}
    for kind in ("video","video_note","audio","voice","document"):
        item=reply.get(kind)
        if not isinstance(item,dict):
            continue
        name=str(item.get("file_name") or "")
        ext=Path(name).suffix.lower()
        if kind=="video" or kind=="video_note":
            ext=ext if ext in VIDEO else ".mp4"
        elif kind=="voice":
            ext=".ogg"
        elif kind=="audio":
            ext=ext if ext in EXTENSIONS-VIDEO-{".txt",".md"} else ".mp3"
        if ext not in EXTENSIONS or not item.get("file_id") or not item.get("file_unique_id"):
            return None
        if int(item.get("file_size") or 0)>MAX_BYTES:
            return None
        return str(item["file_unique_id"]),str(item["file_id"]),ext,(name or kind)[:120]
    return None

def enqueue(message):
    info=media_info(message)
    if not info:
        return ("Responde a un video, audio, nota de voz o archivo TXT/MD de hasta 20 MB "
                "con /estudiar. Al usarlo autorizas enviar el contenido a OpenAI para analizarlo.")
    if not os.getenv("RAFA_TRADER_STUDY_ENABLED","1").lower() in ("1","true","yes"):
        return "El estudio IA Trader está apagado."
    if not os.getenv("OPENAI_API_KEY"):
        return "Falta OPENAI_API_KEY en Render para procesar el contenido."
    uid,fid,ext,title=info
    with connect() as db:
        old=db.execute("SELECT status FROM media_queue WHERE unique_id=?",(uid,)).fetchone()
        if old and old["status"] not in ("failed","interrupted"):
            return "Ese archivo ya está registrado. Usa /material para ver su estado."
        db.execute("""INSERT INTO media_queue(unique_id,file_id,extension,title,created,status,detail)
          VALUES (?,?,?,?,?,'queued','') ON CONFLICT(unique_id) DO UPDATE SET
          file_id=excluded.file_id,status='queued',detail='',created=excluded.created""",
          (uid,fid,ext,title,time.time()))
    return ("🧪 Material en cola. Autorizaste su análisis con OpenAI. "
            "Consulta /material para ver el estado.")

def status():
    if not DB.exists():
        return "Todavía no hay material registrado."
    with connect() as db:
        rows=db.execute("SELECT title,status,detail FROM media_queue ORDER BY created DESC LIMIT 8").fetchall()
    if not rows:
        return "Todavía no hay material registrado. Responde a un archivo con /estudiar."
    return "🧪 Material del estudio\n"+"\n".join(
        f"{r['title']} · {r['status']} {r['detail']}" for r in rows)

def download(file_id, target):
    token=os.getenv("TELEGRAM_BOT_TOKEN","")
    if not token:
        raise ValueError("telegram_not_configured")
    response=requests.get("https://api.telegram.org/bot"+token+"/getFile",
                          params={"file_id":file_id},timeout=20)
    response.raise_for_status()
    result=response.json().get("result",{})
    path=str(result.get("file_path",""))
    if not re.fullmatch(r"[A-Za-z0-9_./-]+",path) or ".." in path or int(result.get("file_size") or 0)>MAX_BYTES:
        raise ValueError("invalid_or_oversized_file")
    with requests.get("https://api.telegram.org/file/bot"+token+"/"+path,stream=True,timeout=30) as response:
        response.raise_for_status()
        size=0
        with target.open("wb") as out:
            for chunk in response.iter_content(65536):
                size+=len(chunk)
                if size>MAX_BYTES:
                    raise ValueError("file_too_large")
                out.write(chunk)

def transcribe(audio):
    key=os.getenv("OPENAI_API_KEY","")
    if not key:
        raise ValueError("openai_not_configured")
    with audio.open("rb") as f:
        response=requests.post("https://api.openai.com/v1/audio/transcriptions",
            headers={"Authorization":"Bearer "+key},
            data={"model":os.getenv("RAFA_TRADER_TRANSCRIBE_MODEL","whisper-1")},
            files={"file":("audio.mp3",f,"audio/mpeg")},timeout=180)
    response.raise_for_status()
    return str(response.json().get("text",""))[:60000]

def process(row):
    folder=ROOT/"authorized_material"
    folder.mkdir(parents=True,exist_ok=True)
    digest=hashlib.sha256(row["unique_id"].encode()).hexdigest()
    ext=row["extension"]
    with tempfile.TemporaryDirectory(dir=ROOT) as tmp:
        tmp=Path(tmp)
        source=tmp/("source"+ext)
        download(row["file_id"],source)
        transcript=""
        video_file=None
        if ext in (".txt",".md"):
            transcript=source.read_text(encoding="utf-8")[:60000]
        else:
            probe=subprocess.run(["ffprobe","-v","error","-protocol_whitelist","file,pipe",
                "-show_entries","format=duration","-of","default=nw=1:nk=1",str(source)],
                capture_output=True,text=True,timeout=30,check=True)
            duration=float(probe.stdout.strip())
            limit=float(os.getenv("RAFA_TRADER_MAX_VIDEO_MINUTES","30"))*60
            if not 0<duration<=limit:
                raise ValueError("duration_limit")
            audio=tmp/"audio.mp3"
            subprocess.run(["ffmpeg","-nostdin","-loglevel","error","-threads","1",
                "-protocol_whitelist","file,pipe","-i",str(source),"-vn","-ac","1",
                "-ar","16000","-b:a","32k","-y",str(audio)],
                capture_output=True,timeout=120,check=True)
            transcript=transcribe(audio)
            if ext in VIDEO:
                video_file=digest+ext
                (folder/video_file).write_bytes(source.read_bytes())
        if not transcript.strip():
            raise ValueError("empty_transcript")
        manifest={"authorized":True,"title":row["title"],"transcript":transcript}
        if video_file:
            manifest["video_file"]=video_file
        encoded=json.dumps(manifest,ensure_ascii=False).encode("utf-8")
        manifest_id=hashlib.sha256(encoded).hexdigest()
        temporary=folder/(digest+".tmp")
        temporary.write_bytes(encoded)
        temporary.replace(folder/(digest+".json"))
        return manifest_id

def worker():
    with connect() as db:
        # An interrupted upload may already have incurred an API charge. Do not repeat it automatically.
        db.execute("UPDATE media_queue SET status='interrupted',detail='Reenvía /estudiar para reintentar' WHERE status='processing'")
        db.commit()
        while True:
            try:
                row=db.execute("SELECT * FROM media_queue WHERE status='queued' ORDER BY created LIMIT 1").fetchone()
                if row:
                    db.execute("UPDATE media_queue SET status='processing' WHERE unique_id=?",(row["unique_id"],))
                    db.commit()
                    try:
                        manifest_id=process(row)
                        db.execute("""UPDATE media_queue SET status='queued_analysis',manifest_id=?,
                            detail='Transcripción lista; esperando estudio' WHERE unique_id=?""",
                            (manifest_id,row["unique_id"]))
                    except Exception as exc:
                        detail = ("Supera la duración configurada" if isinstance(exc,ValueError)
                                  and str(exc)=="duration_limit" else
                                  "No se pudo procesar. Revisa formato, permisos o API de OpenAI.")
                        db.execute("UPDATE media_queue SET status='failed',detail=? WHERE unique_id=?",
                                   (detail,row["unique_id"]))
                        log.warning("Media processing failed (%s)",type(exc).__name__)
                    db.commit()
                try:
                    db.execute("""UPDATE media_queue SET status='studied',detail='Hipótesis guardadas'
                        WHERE status='queued_analysis' AND manifest_id IN (SELECT id FROM studies)""")
                    db.commit()
                except sqlite3.OperationalError:
                    pass
            except sqlite3.Error:
                db.rollback()
                log.warning("Media queue database error")
            time.sleep(10)

def start_worker():
    threading.Thread(target=worker,name="trader-media",daemon=True).start()
