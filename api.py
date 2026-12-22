import asyncio
import io
import os
import re
import secrets
import shutil
import tempfile
import time
import uuid
import wave
from contextlib import asynccontextmanager

from dotenv import load_dotenv
from fastapi import (
    BackgroundTasks,
    Depends,
    FastAPI,
    File,
    Form,
    Header,
    HTTPException,
    UploadFile,
)
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from brain.core import respond, after_turn
from brain.state import initialize
from voice.tts import synthesize, warmup
from voice.stt import transcribe

load_dotenv()

API_KEY = os.getenv("MIO_API_KEY", "")

if not API_KEY:
    raise ValueError("MIO_API_KEY belum tersedia di .env!")

initialize()

AUDIO_DIR = os.path.join(tempfile.gettempdir(), "mio_api_audio")
AUDIO_TTL = 600          # file suara dihapus setelah 10 menit
MAX_UPLOAD = 10 * 1024 * 1024
AUDIO_NAME = re.compile(r"^[0-9a-f]{32}\.(wav|mp3)$")

os.makedirs(AUDIO_DIR, exist_ok=True)


@asynccontextmanager
async def lifespan(app):
    asyncio.create_task(warmup())
    yield


app = FastAPI(title="Mio API", lifespan=lifespan)


def check_key(x_api_key: str = Header(default="")):
    if not secrets.compare_digest(x_api_key.encode(), API_KEY.encode()):
        raise HTTPException(status_code=401, detail="API key salah")


class ChatIn(BaseModel):
    user_id: str = Field(min_length=1, max_length=64)
    text: str = Field(min_length=1, max_length=1000)
    speak: bool = True


def cleanup_audio():
    now = time.time()

    for name in os.listdir(AUDIO_DIR):
        path = os.path.join(AUDIO_DIR, name)

        try:
            if now - os.path.getmtime(path) > AUDIO_TTL:
                os.remove(path)
        except OSError:
            pass


async def make_audio(text, emotion):
    path = await synthesize(text, emotion)

    if not path:
        return None

    name = f"{uuid.uuid4().hex}{os.path.splitext(path)[1]}"
    shutil.move(path, os.path.join(AUDIO_DIR, name))

    return f"/audio/{name}"


async def make_reply(user_id, text, speak, background):
    cleanup_audio()

    try:
        reply, emotion = await respond(user_id, text)
    except Exception as error:
        print("API respond error:", repr(error))
        raise HTTPException(status_code=502, detail="Mio lagi error, coba lagi.")

    background.add_task(after_turn, user_id, text, reply, emotion)

    audio_url = None

    if speak:
        try:
            audio_url = await make_audio(reply, emotion)
        except Exception as error:
            print("API TTS error:", repr(error))

    return {
        "reply": reply,
        # keadaan Mio sebelum balasan ini (perubahannya diproses di belakang layar)
        "emotion": {
            key: emotion[key]
            for key in ("mood", "affection", "curiosity", "energy")
        },
        "audio_url": audio_url,
    }


def read_wav(data):
    try:
        with wave.open(io.BytesIO(data), "rb") as wav:
            if wav.getnchannels() != 1 or wav.getsampwidth() != 2:
                raise ValueError("format")

            return wav.readframes(wav.getnframes()), wav.getframerate()
    except (wave.Error, EOFError, ValueError):
        raise HTTPException(status_code=400, detail="Kirim file WAV mono 16-bit.")


@app.get("/health")
async def health():
    return {"ok": True}


@app.post("/chat", dependencies=[Depends(check_key)])
async def chat_endpoint(body: ChatIn, background: BackgroundTasks):
    return await make_reply(
        body.user_id, body.text.strip(), body.speak, background
    )


@app.post("/talk", dependencies=[Depends(check_key)])
async def talk_endpoint(
    background: BackgroundTasks,
    user_id: str = Form(..., min_length=1, max_length=64),
    speak: bool = Form(True),
    file: UploadFile = File(...),
):
    """Rekaman suara (WAV) -> teks -> balasan Mio (+ suara)."""
    data = await file.read()

    if len(data) > MAX_UPLOAD:
        raise HTTPException(status_code=413, detail="Rekaman terlalu besar.")

    pcm, rate = read_wav(data)

    try:
        text = await transcribe(pcm, rate)
    except Exception as error:
        print("API STT error:", repr(error))
        raise HTTPException(status_code=502, detail="Gagal mengenali suara.")

    if not text:
        return {"transcript": "", "reply": "", "emotion": None, "audio_url": None}

    result = await make_reply(user_id, text, speak, background)
    result["transcript"] = text

    return result


@app.get("/audio/{name}")
async def get_audio(name: str):
    # nama acak 32 karakter, tidak bisa ditebak, dan dihapus otomatis
    if not AUDIO_NAME.match(name):
        raise HTTPException(status_code=404)

    path = os.path.join(AUDIO_DIR, name)

    if not os.path.exists(path):
        raise HTTPException(status_code=404)

    media = "audio/wav" if name.endswith(".wav") else "audio/mpeg"

    return FileResponse(path, media_type=media)