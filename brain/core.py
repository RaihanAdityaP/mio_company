from brain.persona import PERSONA
from brain.llm import chat, analyze_turn, summarize

from brain.state import (
    get_emotion,
    apply_emotion,
    save_message,
    get_history,
    save_memory,
    get_memories,
    get_summary,
    get_unsummarized,
    save_summary,
    build_context,
    SUMMARY_TRIGGER
)

# user yang sedang diringkas, supaya tidak dobel
summarizing = set()


async def maybe_summarize(user_id):
    if user_id in summarizing:
        return

    rows = get_unsummarized(user_id)

    if len(rows) < SUMMARY_TRIGGER:
        return

    summarizing.add(user_id)

    try:
        summary = await summarize(get_summary(user_id), rows)

        if summary:
            save_summary(user_id, summary, rows[-1]["id"])
            print(f"Ringkasan diperbarui untuk user {user_id}")
    finally:
        summarizing.discard(user_id)


async def after_turn(user_id, text, reply, emotion):
    """Dikerjakan di belakang layar setelah balasan terkirim."""
    try:
        result = await analyze_turn(text, reply, emotion)

        for fact in result["facts"]:
            save_memory(user_id, fact)

        apply_emotion(user_id, result["emotion"])

        await maybe_summarize(user_id)

    except Exception as error:
        print("Background error:", repr(error))


async def respond(user_id, text):
    """Satu giliran obrolan: bangun prompt, panggil LLM, simpan riwayat."""
    emotion = get_emotion(user_id)

    history = get_history(user_id)

    history.append({
        "role": "user",
        "text": text
    })

    system = (
        PERSONA
        + "\n\n"
        + build_context(
            emotion,
            get_memories(user_id),
            get_summary(user_id)
        )
    )

    reply = await chat(system, history)

    save_message(user_id, "user", text)
    save_message(user_id, "model", reply)

    return reply, emotion