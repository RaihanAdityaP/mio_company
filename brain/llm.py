import os
import re
import json
import asyncio
from dotenv import load_dotenv

from brain.persona import LANGUAGE_GUARD, JAPANESE_HINT, RETRY_NOTE

load_dotenv()

# Provider utama dan cadangan, diatur lewat .env
#   LLM_PROVIDER=groq      (atau gemini)
#   LLM_FALLBACK=gemini    (opsional, dipakai kalau provider utama gagal)
PROVIDER = os.getenv("LLM_PROVIDER", "groq").lower()
FALLBACK = os.getenv("LLM_FALLBACK", "").lower()

GROQ_MODEL = os.getenv("GROQ_MODEL", "openai/gpt-oss-120b")
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.8-flash")

RETRY_CODES = {429, 500, 502, 503, 504}

EMOTION_KEYS = ("mood", "affection", "curiosity", "energy")

# Aksara yang tidak boleh muncul di balasan Mio:
# Hangul (Korea), Cyrillic, Arab, Thai, Devanagari.
FORBIDDEN_RE = re.compile(
    r"[\u1100-\u11ff\u3130-\u318f\ua960-\ua97f\uac00-\ud7af\ud7b0-\ud7ff"
    r"\u0400-\u04ff\u0600-\u06ff\u0e00-\u0e7f\u0900-\u097f]"
)

# Hiragana dan katakana (penanda pesan berbahasa Jepang)
KANA_RE = re.compile(r"[\u3040-\u30ff]")

_clients = {}


def _groq_client():
    if "groq" not in _clients:
        from groq import AsyncGroq

        key = os.getenv("GROQ_API_KEY")
        if not key:
            raise ValueError("GROQ_API_KEY belum tersedia!")
        _clients["groq"] = AsyncGroq(api_key=key)
    return _clients["groq"]


def _gemini_client():
    if "gemini" not in _clients:
        from google import genai

        key = os.getenv("GEMINI_API_KEY")
        if not key:
            raise ValueError("GEMINI_API_KEY belum tersedia!")
        _clients["gemini"] = genai.Client(api_key=key)
    return _clients["gemini"]


async def _groq_complete(system, history, max_tokens, json_mode, temperature):
    messages = []

    if system:
        messages.append({"role": "system", "content": system})

    for item in history:
        messages.append({
            "role": "assistant" if item["role"] == "model" else "user",
            "content": item["text"]
        })

    options = {
        "model": GROQ_MODEL,
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": 0 if json_mode else temperature
    }

    if json_mode:
        options["response_format"] = {"type": "json_object"}

    # Model gpt-oss itu model reasoning: batasi "mikirnya" biar cepat
    if GROQ_MODEL.startswith("openai/gpt-oss"):
        options["reasoning_effort"] = "low"
        options["max_tokens"] = max_tokens + 1000  # token berpikir ikut terhitung

    response = await _groq_client().chat.completions.create(**options)
    text = response.choices[0].message.content or ""

    # jaga-jaga kalau model menyertakan blok <think>...</think>
    return re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()


async def _gemini_complete(system, history, max_tokens, json_mode, temperature):
    from google.genai import types

    contents = [
        types.Content(
            role="model" if item["role"] == "model" else "user",
            parts=[types.Part(text=item["text"])]
        )
        for item in history
    ]

    # Gemini 3.x: thinking_level. Gemini 2.x: thinking_budget=0.
    if GEMINI_MODEL.startswith("gemini-3"):
        thinking = types.ThinkingConfig(thinking_level="low")
    else:
        thinking = types.ThinkingConfig(thinking_budget=0)

    options = {
        "system_instruction": system or None,
        "max_output_tokens": max_tokens,
        "thinking_config": thinking,
        "temperature": 0 if json_mode else temperature
    }

    if json_mode:
        options["response_mime_type"] = "application/json"

    response = await _gemini_client().aio.models.generate_content(
        model=GEMINI_MODEL,
        contents=contents,
        config=types.GenerateContentConfig(**options)
    )
    return response.text or ""


_PROVIDERS = {
    "groq": _groq_complete,
    "gemini": _gemini_complete
}


def _retryable(error):
    code = getattr(error, "status_code", None) or getattr(error, "code", None)

    if code in RETRY_CODES:
        return True

    return type(error).__name__ in (
        "APIConnectionError", "APITimeoutError"
    )


async def _complete(system, history, max_tokens, json_mode=False,
                    temperature=0.9):
    names = [PROVIDER]

    if FALLBACK and FALLBACK != PROVIDER:
        names.append(FALLBACK)

    last_error = None

    for name in names:
        complete = _PROVIDERS[name]

        for attempt in range(2):
            try:
                return await complete(
                    system, history, max_tokens, json_mode, temperature
                )
            except Exception as error:
                last_error = error
                print(f"[{name}] error (percobaan {attempt + 1}): {error!r}")

                # error sementara: coba sekali lagi; error lain: langsung ke cadangan
                if _retryable(error) and attempt == 0:
                    await asyncio.sleep(1.5)
                    continue

                break

    raise last_error


def _strip_forbidden(text):
    """Cara terakhir: buang aksara terlarang dan rapikan sisa spasi."""
    text = FORBIDDEN_RE.sub("", text)
    text = re.sub(r"[ \t]{2,}", " ", text)
    text = re.sub(r"\s+([.,!?。、！？])", r"\1", text)
    return text.strip()


def _clean_history(history):
    """Buang balasan Mio lama yang tercemar aksara terlarang.

    Kalau tidak dibuang, model meniru pola itu di balasan berikutnya.
    """
    return [
        item for item in history
        if not (item["role"] == "model" and FORBIDDEN_RE.search(item["text"]))
    ]


async def chat(system, history):
    history = _clean_history(history)

    # beberapa model menolak percakapan yang diawali giliran "model"
    while history and history[0]["role"] == "model":
        history = history[1:]

    last_user = next(
        (h["text"] for h in reversed(history) if h["role"] == "user"), ""
    )

    guard = LANGUAGE_GUARD

    if KANA_RE.search(last_user):
        guard += JAPANESE_HINT

    base = (system or "") + "\n\n" + guard

    text = ""

    for attempt in range(3):
        extra = RETRY_NOTE if attempt > 0 else ""

        text = await _complete(
            base + extra,
            history,
            max_tokens=1000,
            temperature=0.8 if attempt == 0 else 0.5
        )

        if not FORBIDDEN_RE.search(text):
            return text or "..."

        print(f"[bahasa] aksara terlarang terdeteksi (percobaan {attempt + 1}), ulangi")

    # tiga kali masih bocor: buang bagian terlarangnya
    return _strip_forbidden(text) or "..."


def _to_int(value):
    try:
        return max(-10, min(10, int(value)))
    except (TypeError, ValueError):
        return 0


async def analyze_turn(user_text, reply, emotion):
    """Satu panggilan di belakang layar: ambil fakta baru + perubahan emosi Mio."""
    state = ", ".join(f"{key} {emotion[key]}/100" for key in EMOTION_KEYS)

    prompt = (
        "Kamu menganalisis satu giliran obrolan antara Pengguna dan Mio "
        "(karakter AI companion).\n\n"
        "TUGAS 1, facts: ambil fakta PERMANEN tentang pengguna (nama, hobi, "
        "kesukaan, rencana, janji), maksimal 3. Abaikan data sensitif "
        "(kesehatan, keuangan, alamat, kontak, data orang lain). "
        "Kalau tidak ada, isi dengan daftar kosong.\n\n"
        "TUGAS 2, emotion: perubahan perasaan MIO setelah giliran ini, "
        "masing-masing bilangan bulat -10 sampai 10. "
        "mood = suasana hati, affection = kedekatan, "
        "curiosity = rasa penasaran, energy = tenaga. "
        "Pujian, keramahan, dan perhatian menaikkan mood dan affection. "
        "Hinaan, kasar, atau diabaikan menurunkannya. "
        "Topik menarik menaikkan curiosity. Basa-basi biasa = 0.\n\n"
        f"Keadaan Mio sebelumnya: {state}\n"
        f"Pesan pengguna: {user_text}\n"
        f"Balasan Mio: {reply}\n\n"
        "Balas HANYA dalam format JSON: "
        '{"facts": [], "emotion": {"mood": 0, "affection": 0, '
        '"curiosity": 0, "energy": 0}}'
    )

    text = await _complete(
        None,
        [{"role": "user", "text": prompt}],
        max_tokens=300,
        json_mode=True
    )

    try:
        data = json.loads(text or "{}")
    except Exception:
        return {"facts": [], "emotion": {}}

    raw_facts = data.get("facts", [])
    raw_emotion = data.get("emotion", {})

    facts = [
        fact.strip()
        for fact in (raw_facts if isinstance(raw_facts, list) else [])
        if isinstance(fact, str) and fact.strip()
    ][:3]

    if not isinstance(raw_emotion, dict):
        raw_emotion = {}

    return {
        "facts": facts,
        "emotion": {
            key: _to_int(raw_emotion.get(key, 0))
            for key in EMOTION_KEYS
        }
    }


async def summarize(old_summary, messages):
    lines = "\n".join(
        f"{'Pengguna' if m['role'] == 'user' else 'Mio'}: {m['text']}"
        for m in messages
    )

    prompt = (
        "Ringkas obrolan antara Pengguna dan Mio (AI companion) menjadi satu "
        "ringkasan singkat (maksimal 120 kata, bahasa Indonesia): topik "
        "penting, perasaan atau hubungan mereka, janji atau hal yang belum "
        "selesai. Gabungkan dengan ringkasan sebelumnya dan buang detail "
        "yang tidak penting. Jangan masukkan data sensitif (kesehatan, "
        "keuangan, alamat, kontak).\n\n"
        f"Ringkasan sebelumnya: {old_summary or '(belum ada)'}\n\n"
        f"Obrolan baru:\n{lines}\n\n"
        "Balas hanya dengan teks ringkasannya."
    )

    text = await _complete(
        None,
        [{"role": "user", "text": prompt}],
        max_tokens=400
    )

    return _strip_forbidden(text)