import os
import re
import uuid
import tempfile

import aiohttp
import edge_tts
from dotenv import load_dotenv

load_dotenv()

# Edge TTS (cadangan, dan untuk bahasa Indonesia)
VOICE_ID = os.getenv("TTS_VOICE_ID", "id-ID-GadisNeural")
VOICE_JA = os.getenv("TTS_VOICE_JA", "ja-JP-NanamiNeural")
RATE = os.getenv("TTS_RATE", "+0%")

# VOICEVOX (khusus Jepang, aplikasinya harus terbuka)
VOICEVOX_URL = os.getenv("VOICEVOX_URL", "http://127.0.0.1:50021")
SPEAKER = int(os.getenv("VOICEVOX_SPEAKER", "2"))
SPEED = float(os.getenv("VOICEVOX_SPEED", "0.95"))
PITCH = float(os.getenv("VOICEVOX_PITCH", "0.03"))
INTONATION = float(os.getenv("VOICEVOX_INTONATION", "1.25"))
PAUSE = float(os.getenv("VOICEVOX_PAUSE", "1.1"))


def _speaker(name):
    value = os.getenv(name, "")
    return int(value) if value.strip().isdigit() else None


# gaya suara per emosi (opsional, isi di .env dengan ID dari VOICEVOX)
SPEAKER_HAPPY = _speaker("VOICEVOX_SPEAKER_HAPPY")   # mood tinggi
SPEAKER_ANGRY = _speaker("VOICEVOX_SPEAKER_ANGRY")   # mood rendah / kesal
SPEAKER_SOFT = _speaker("VOICEVOX_SPEAKER_SOFT")     # tenaga rendah / lelah

# batas teks yang diucapkan (chat tetap menampilkan teks lengkap)
MAX_SPOKEN_JA = int(os.getenv("MAX_SPOKEN_JA", "70"))
MAX_SPOKEN_ID = int(os.getenv("MAX_SPOKEN_ID", "180"))

JAPANESE = re.compile(r"[\u3040-\u30ff\u4e00-\u9fff]")
EMOJI = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F\u200b\u200d]")
SENTENCE_END = re.compile(r"(?<=[。！？!?\.])\s*")


def clamp(value, low, high):
    return max(low, min(high, value))


def clean_for_speech(text):
    text = re.sub(r"\*[^*]*\*", " ", text)            # aksi roleplay *nyengir*
    text = re.sub(r"https?://\S+", " ", text)          # link
    text = re.sub(r"<[^>]+>", " ", text)               # mention / emoji custom Discord
    text = re.sub(r"^\s*[-•・]\s*", "", text, flags=re.M)
    text = EMOJI.sub("", text)
    text = text.replace("…", "、").replace("...", "、")
    text = re.sub(r"[「」『』（）()\[\]]", "", text)
    text = re.sub(r"[`_~#>|*]", "", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def pick_voice(text):
    letters = [c for c in text if not c.isspace()]

    if letters:
        ratio = len(JAPANESE.findall(text)) / len(letters)

        if ratio > 0.3:
            return VOICE_JA

    return VOICE_ID


def shorten(text, limit):
    """Ambil kalimat dari awal sampai batas karakter (minimal satu kalimat)."""
    sentences = [s for s in SENTENCE_END.split(text) if s.strip()]

    if not sentences:
        return text[:limit]

    out = ""

    for sentence in sentences:
        if out and len(out) + len(sentence) > limit:
            break

        out += sentence

        if len(out) >= limit:
            break

    return out[: max(limit, len(sentences[0]))].strip()


def voice_style(emotion):
    """Atur speaker, kecepatan, nada, dan intonasi dari emosi Mio."""
    speaker = SPEAKER
    speed = SPEED
    pitch = PITCH
    intonation = INTONATION

    if not emotion:
        return speaker, speed, pitch, intonation

    mood = (emotion.get("mood", 55) - 55) / 45        # kira-kira -1 sampai 1
    energy = (emotion.get("energy", 75) - 60) / 40
    curiosity = (emotion.get("curiosity", 55) - 55) / 45

    speed += 0.05 * mood + 0.05 * energy
    pitch += 0.04 * mood
    intonation += 0.25 * max(mood, 0) + 0.15 * curiosity

    if mood < -0.3:
        intonation -= 0.1

    if emotion.get("mood", 55) >= 75 and SPEAKER_HAPPY is not None:
        speaker = SPEAKER_HAPPY
    elif emotion.get("mood", 55) < 40 and SPEAKER_ANGRY is not None:
        speaker = SPEAKER_ANGRY
    elif emotion.get("energy", 75) < 30 and SPEAKER_SOFT is not None:
        speaker = SPEAKER_SOFT

    return (
        speaker,
        clamp(speed, 0.8, 1.1),
        clamp(pitch, -0.1, 0.12),
        clamp(intonation, 0.9, 1.6),
    )


def temp_path(ext):
    return os.path.join(tempfile.gettempdir(), f"mio_{uuid.uuid4().hex}.{ext}")


async def voicevox(text, emotion=None):
    """Bikin file wav lewat VOICEVOX."""
    speaker, speed, pitch, intonation = voice_style(emotion)

    timeout = aiohttp.ClientTimeout(total=60)

    async with aiohttp.ClientSession(timeout=timeout) as session:
        params = {"text": text, "speaker": speaker}

        async with session.post(f"{VOICEVOX_URL}/audio_query", params=params) as res:
            res.raise_for_status()
            query = await res.json()

        query["speedScale"] = speed
        query["pitchScale"] = pitch
        query["intonationScale"] = intonation
        query["pauseLengthScale"] = PAUSE

        async with session.post(
            f"{VOICEVOX_URL}/synthesis",
            params={"speaker": speaker},
            json=query
        ) as res:
            res.raise_for_status()
            audio = await res.read()

    print(
        f"[tts] VOICEVOX speaker={speaker} speed={speed:.2f} "
        f"pitch={pitch:.2f} inton={intonation:.2f}: {text}"
    )

    path = temp_path("wav")

    with open(path, "wb") as file:
        file.write(audio)

    return path


async def warmup():
    """Panaskan VOICEVOX supaya suara pertama tidak lama."""
    try:
        path = await voicevox("こんにちは")
        os.remove(path)
        print("[tts] VOICEVOX siap.")
    except Exception as error:
        print("[tts] VOICEVOX belum siap:", repr(error))


async def synthesize(text, emotion=None):
    """Ubah teks jadi file audio sementara. Return path, atau None kalau tidak ada yang diucapkan."""
    text = clean_for_speech(text)

    if len(text) < 2:
        return None

    voice = pick_voice(text)

    if voice == VOICE_JA:
        spoken = shorten(text, MAX_SPOKEN_JA)

        try:
            return await voicevox(spoken, emotion)
        except Exception as error:
            print("VOICEVOX error, pakai edge-tts:", repr(error))

    spoken = shorten(text, MAX_SPOKEN_ID)

    print(f"[tts] Edge {voice}: {spoken}")

    path = temp_path("mp3")

    await edge_tts.Communicate(spoken, voice, rate=RATE).save(path)

    return path