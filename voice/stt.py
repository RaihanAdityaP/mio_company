import io
import os
import re
import wave

from groq import AsyncGroq

STT_MODEL = os.getenv("STT_MODEL", "whisper-large-v3-turbo")
# kosong = deteksi bahasa otomatis. Isi "id" atau "ja" kalau mau dipaksa.
STT_LANGUAGE = os.getenv("STT_LANGUAGE", "")

# Whisper suka "berhalusinasi" kalimat ini saat audio hampir hening
JUNK = (
    "terima kasih telah menonton",
    "terima kasih sudah menonton",
    "thanks for watching",
    "thank you for watching",
    "ご視聴ありがとうございました",
    "ご視聴ありがとう",
    "チャンネル登録",
    "amara.org",
    "subtitles by",
    "字幕",
)

_client = None


def pcm_to_wav(pcm, sample_rate=16000):
    buffer = io.BytesIO()

    with wave.open(buffer, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(sample_rate)
        wav.writeframes(pcm)

    return buffer.getvalue()


def is_junk(text):
    letters = re.sub(r"[\W_]+", "", text)

    if len(letters) < 2:
        return True

    lowered = text.lower()
    return any(item in lowered for item in JUNK)


async def transcribe(pcm, sample_rate=16000):
    global _client

    if _client is None:
        key = os.getenv("GROQ_API_KEY")

        if not key:
            raise ValueError("GROQ_API_KEY belum tersedia (dibutuhkan untuk STT)!")

        _client = AsyncGroq(api_key=key)

    params = {
        "file": ("ucapan.wav", pcm_to_wav(pcm, sample_rate)),
        "model": STT_MODEL,
        "temperature": 0.0,
    }

    if STT_LANGUAGE:
        params["language"] = STT_LANGUAGE

    result = await _client.audio.transcriptions.create(**params)
    text = (result.text or "").strip()

    return "" if is_junk(text) else text