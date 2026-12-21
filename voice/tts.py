import os
import re
import uuid
import tempfile

import aiohttp
import edge_tts
from dotenv import load_dotenv

load_dotenv()

# Suara Microsoft Edge (gratis). Daftar lengkap: python -m edge_tts --list-voices
VOICE_ID = os.getenv("TTS_VOICE_ID", "id-ID-GadisNeural")
VOICE_JA = os.getenv("TTS_VOICE_JA", "ja-JP-NanamiNeural")
RATE = os.getenv("TTS_RATE", "+0%")

# VOICEVOX (khusus bahasa Jepang, aplikasinya harus terbuka)
VOICEVOX_URL = os.getenv("VOICEVOX_URL", "http://127.0.0.1:50021")
SPEAKER = int(os.getenv("VOICEVOX_SPEAKER", "2"))

MAX_CHARS = 500

JAPANESE = re.compile(r"[\u3040-\u30ff\u4e00-\u9fff]")
EMOJI = re.compile(
    "[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F\u200b\u200d]"
)


def clean_for_speech(text):
    text = re.sub(r"\*[^*]*\*", " ", text)          # aksi roleplay *menyeringai*
    text = re.sub(r"https?://\S+", " ", text)        # link
    text = re.sub(r"<[^>]+>", " ", text)             # mention / emoji custom Discord
    text = EMOJI.sub("", text)
    text = re.sub(r"[`_~#>|*]", "", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:MAX_CHARS]


def pick_voice(text):
    letters = [c for c in text if not c.isspace()]

    if letters:
        ratio = len(JAPANESE.findall(text)) / len(letters)

        if ratio > 0.3:
            return VOICE_JA

    return VOICE_ID


def temp_path(ext):
    return os.path.join(tempfile.gettempdir(), f"mio_{uuid.uuid4().hex}.{ext}")


async def voicevox(text):
    """Bikin file wav lewat VOICEVOX."""
    timeout = aiohttp.ClientTimeout(total=60)

    async with aiohttp.ClientSession(timeout=timeout) as session:
        params = {"text": text, "speaker": SPEAKER}

        async with session.post(f"{VOICEVOX_URL}/audio_query", params=params) as res:
            res.raise_for_status()
            query = await res.json()

        async with session.post(
            f"{VOICEVOX_URL}/synthesis",
            params={"speaker": SPEAKER},
            json=query
        ) as res:
            res.raise_for_status()
            audio = await res.read()

    path = temp_path("wav")

    with open(path, "wb") as file:
        file.write(audio)

    return path


async def synthesize(text):
    """Ubah teks jadi file audio sementara. Return path, atau None kalau tidak ada yang diucapkan."""
    text = clean_for_speech(text)

    if len(text) < 2:
        return None

    voice = pick_voice(text)

    if voice == VOICE_JA:
        try:
            return await voicevox(text)
        except Exception as error:
            print("VOICEVOX error, pakai edge-tts:", repr(error))

    path = temp_path("mp3")

    await edge_tts.Communicate(text, voice, rate=RATE).save(path)

    return path