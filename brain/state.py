import sqlite3
import time
from pathlib import Path

DB_PATH = Path(__file__).resolve().parent.parent / "mio.db"

# Berapa pesan terbaru yang dikirim apa adanya ke LLM
SUMMARY_WINDOW = 20
# Ringkas kalau sudah ada segini banyak pesan lama yang belum terangkum
SUMMARY_TRIGGER = 20

# Nilai "normal" tiap emosi, dan seberapa cepat kembali ke normal (paruh waktu, jam)
BASELINE = {"mood": 55, "affection": 25, "curiosity": 55, "energy": 75}
HALF_LIFE_HOURS = {"mood": 6, "affection": 168, "curiosity": 4, "energy": 3}


def connect():
    db = sqlite3.connect(DB_PATH)
    db.row_factory = sqlite3.Row
    return db


def initialize():
    with connect() as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

        db.execute("""
            CREATE INDEX IF NOT EXISTS idx_messages
            ON messages(user_id, id)
        """)

        db.execute("""
            CREATE TABLE IF NOT EXISTS emotions (
                user_id TEXT PRIMARY KEY,
                mood INTEGER DEFAULT 55,
                affection INTEGER DEFAULT 25,
                curiosity INTEGER DEFAULT 55,
                energy INTEGER DEFAULT 75
            )
        """)

        # migrasi: kolom waktu terakhir update (untuk emosi yang berubah seiring waktu)
        columns = [row["name"] for row in db.execute("PRAGMA table_info(emotions)")]

        if "updated_at" not in columns:
            db.execute("ALTER TABLE emotions ADD COLUMN updated_at REAL")

        db.execute("""
            CREATE TABLE IF NOT EXISTS memories (
                user_id TEXT NOT NULL,
                fact TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY(user_id, fact)
            )
        """)

        db.execute("""
            CREATE TABLE IF NOT EXISTS summaries (
                user_id TEXT PRIMARY KEY,
                content TEXT NOT NULL,
                up_to_id INTEGER NOT NULL DEFAULT 0
            )
        """)


def clamp(value):
    return max(0, min(100, int(round(value))))


def _to_int(value):
    try:
        return max(-10, min(10, int(value)))
    except (TypeError, ValueError):
        return 0


def get_emotion(user_id):
    uid = str(user_id)

    with connect() as db:
        db.execute("""
            INSERT OR IGNORE INTO emotions(user_id)
            VALUES (?)
        """, (uid,))

        row = db.execute("""
            SELECT * FROM emotions WHERE user_id = ?
        """, (uid,)).fetchone()

    last = row["updated_at"]
    hours = max(0.0, (time.time() - last) / 3600) if last else 0.0

    state = {}

    for key, base in BASELINE.items():
        decay = 0.5 ** (hours / HALF_LIFE_HOURS[key])
        state[key] = clamp(base + (row[key] - base) * decay)

    state["hours_away"] = hours
    return state


def apply_emotion(user_id, delta):
    """Terapkan perubahan emosi (dari analisis LLM) ke keadaan sekarang."""
    state = get_emotion(user_id)

    for key in BASELINE:
        state[key] = clamp(state[key] + _to_int(delta.get(key, 0)))

    # ngobrol itu sedikit melelahkan, energi pulih sendiri seiring waktu
    state["energy"] = clamp(state["energy"] - 1)

    with connect() as db:
        db.execute("""
            UPDATE emotions
            SET mood = ?, affection = ?, curiosity = ?,
                energy = ?, updated_at = ?
            WHERE user_id = ?
        """, (
            state["mood"],
            state["affection"],
            state["curiosity"],
            state["energy"],
            time.time(),
            str(user_id)
        ))

    state["hours_away"] = 0.0
    return state


def save_message(user_id, role, content):
    with connect() as db:
        db.execute("""
            INSERT INTO messages(user_id, role, content)
            VALUES (?, ?, ?)
        """, (str(user_id), role, content))

        db.execute("""
            DELETE FROM messages
            WHERE user_id = ?
            AND id NOT IN (
                SELECT id FROM messages
                WHERE user_id = ?
                ORDER BY id DESC LIMIT 1000
            )
        """, (str(user_id), str(user_id)))


def get_history(user_id, limit=SUMMARY_WINDOW):
    with connect() as db:
        rows = db.execute("""
            SELECT role, content FROM messages
            WHERE user_id = ?
            ORDER BY id DESC LIMIT ?
        """, (str(user_id), limit)).fetchall()

    return [
        {
            "role": row["role"],
            "text": row["content"]
        }
        for row in reversed(rows)
    ]


def save_memory(user_id, fact):
    fact = fact.strip()

    if not fact:
        return

    with connect() as db:
        db.execute("""
            INSERT OR IGNORE INTO memories(user_id, fact)
            VALUES (?, ?)
        """, (str(user_id), fact))


def get_memories(user_id, limit=30):
    with connect() as db:
        rows = db.execute("""
            SELECT fact FROM memories
            WHERE user_id = ?
            ORDER BY created_at DESC LIMIT ?
        """, (str(user_id), limit)).fetchall()

    return [row["fact"] for row in reversed(rows)]


def get_summary(user_id):
    with connect() as db:
        row = db.execute("""
            SELECT content FROM summaries WHERE user_id = ?
        """, (str(user_id),)).fetchone()

    return row["content"] if row else ""


def get_unsummarized(user_id):
    """Pesan lama (di luar jendela terbaru) yang belum masuk ringkasan."""
    uid = str(user_id)

    with connect() as db:
        row = db.execute("""
            SELECT up_to_id FROM summaries WHERE user_id = ?
        """, (uid,)).fetchone()

        last_id = row["up_to_id"] if row else 0

        rows = db.execute("""
            SELECT id, role, content FROM messages
            WHERE user_id = ? AND id > ?
            AND id NOT IN (
                SELECT id FROM messages
                WHERE user_id = ?
                ORDER BY id DESC LIMIT ?
            )
            ORDER BY id
        """, (uid, last_id, uid, SUMMARY_WINDOW)).fetchall()

    return [
        {
            "id": r["id"],
            "role": r["role"],
            "text": r["content"]
        }
        for r in rows
    ]


def save_summary(user_id, content, up_to_id):
    with connect() as db:
        db.execute("""
            INSERT INTO summaries(user_id, content, up_to_id)
            VALUES (?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE
            SET content = excluded.content,
                up_to_id = excluded.up_to_id
        """, (str(user_id), content, up_to_id))


def describe_emotion(emotion):
    mood = emotion["mood"]
    affection = emotion["affection"]
    energy = emotion["energy"]
    curiosity = emotion["curiosity"]

    if mood < 30:
        mood_text = "sedang kesal atau murung"
    elif mood < 45:
        mood_text = "agak sebal dan datar"
    elif mood < 65:
        mood_text = "biasa saja"
    elif mood < 80:
        mood_text = "cukup senang"
    else:
        mood_text = "sangat senang"

    if affection < 20:
        close_text = "masih berjarak dan agak ketus"
    elif affection < 45:
        close_text = "mulai akrab"
    elif affection < 70:
        close_text = "akrab"
    else:
        close_text = "sangat dekat"

    if energy < 30:
        energy_text = "capek dan malas"
    elif energy < 60:
        energy_text = "agak lelah"
    else:
        energy_text = "berenergi"

    lines = [
        f"- Suasana hati: {mood_text} ({mood}/100)",
        f"- Kedekatan dengan pengguna: {close_text} ({affection}/100)",
        f"- Tenaga: {energy_text} ({energy}/100)",
    ]

    if curiosity >= 70:
        lines.append(f"- Rasa penasaran: tinggi ({curiosity}/100)")

    hours = emotion.get("hours_away", 0)

    if hours >= 48:
        lines.append(
            f"- Pengguna baru muncul lagi setelah sekitar {int(hours // 24)} hari."
        )
    elif hours >= 6:
        lines.append(
            f"- Pengguna baru muncul lagi setelah sekitar {int(hours)} jam."
        )

    return "\n".join(lines)


def build_context(emotion, memories, summary=""):
    memory_text = "\n".join(
        f"- {fact}" for fact in memories
    ) or "Belum ada ingatan jangka panjang."

    return f"""
KONDISI MIO SAAT INI:

{describe_emotion(emotion)}

Kondisi ini memengaruhi nada bicara dan sikapmu secara natural.
Jangan menyebut angkanya kecuali ditanya.
Kondisi tidak boleh membuatmu mengabaikan pengguna.

RINGKASAN OBROLAN SEBELUMNYA:

{summary or "Belum ada."}

LONG-TERM MEMORY:

{memory_text}

Gunakan ringkasan dan ingatan ini jika relevan.
Jangan mengarang ingatan baru.
"""