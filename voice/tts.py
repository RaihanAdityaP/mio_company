import os
import re
import uuid
import tempfile

import edge_tts

# Suara Microsoft Edge (gratis). Daftar lengkap: python -m edge_tts --list-voices
VOICE_ID = os.getenv("TTS_VOICE_ID", "id-ID-GadisNeural")
VOICE_JA = os.getenv("TTS_VOICE_JA", "ja-JP-NanamiNeural")
RATE = os.getenv("TTS_RATE", "+0%")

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


async def synthesize(text):
    """Ubah teks jadi file mp3 sementara. Return path, atau None kalau tidak ada yang diucapkan."""
    text = clean_for_speech(text)

    if len(text) < 2:
        return None

    path = os.path.join(tempfile.gettempdir(), f"mio_{uuid.uuid4().hex}.mp3")

    await edge_tts.Communicate(
        text,
        pick_voice(text),
        rate=RATE
    ).save(path)

    return path