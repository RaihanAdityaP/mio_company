import os
import re
import asyncio
import discord

from discord import app_commands
from dotenv import load_dotenv

from brain.persona import PERSONA
from brain.llm import chat, analyze_turn, summarize

from brain.state import (
    initialize,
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

from voice.tts import synthesize, warmup
from voice.stt import transcribe
from voice.mic import MicListener

load_dotenv()

TOKEN = os.getenv("DISCORD_TOKEN")

if not TOKEN:
    raise ValueError("DISCORD_TOKEN belum tersedia!")

# 1 = kirim teks hasil dengar + balasan ke channel tempat /dengar dipakai
MIC_ECHO = os.getenv("MIC_ECHO", "1") == "1"

initialize()

intents = discord.Intents.default()
intents.message_content = True


class MioClient(discord.Client):
    async def setup_hook(self):
        await tree.sync()


client = MioClient(intents=intents)
tree = app_commands.CommandTree(client)

# user yang sedang diringkas, supaya tidak dobel
summarizing = set()

# ---------- suara ----------
speak_lock = asyncio.Lock()
turn_lock = asyncio.Lock()
mic = None
mic_state = {"user_id": None, "guild": None, "channel": None}
_owner_id = None


async def is_owner(user):
    global _owner_id

    if _owner_id is None:
        env = os.getenv("OWNER_ID", "")

        if env.isdigit():
            _owner_id = int(env)
        else:
            info = await client.application_info()
            _owner_id = info.owner.id

    return user.id == _owner_id


async def speak(guild, text, user_id=None):
    """Ucapkan teks di voice channel (kalau Mio sedang join). Gaya suara mengikuti emosi."""
    if guild is None:
        return

    vc = guild.voice_client

    if not vc or not vc.is_connected():
        return

    path = None

    try:
        emotion = get_emotion(user_id) if user_id else None

        path = await synthesize(text, emotion)

        if not path:
            return

        async with speak_lock:
            vc = guild.voice_client

            if not vc or not vc.is_connected():
                return

            loop = asyncio.get_running_loop()
            done = asyncio.Event()

            def after(error):
                if error:
                    print("Playback error:", error)
                loop.call_soon_threadsafe(done.set)

            vc.play(discord.FFmpegPCMAudio(path), after=after)

            try:
                await asyncio.wait_for(done.wait(), timeout=90)
            except asyncio.TimeoutError:
                vc.stop()

    except Exception as error:
        print("TTS error:", repr(error))

    finally:
        if path:
            try:
                os.remove(path)
            except OSError:
                pass


async def ensure_voice(interaction):
    """Pastikan Mio ada di voice channel yang sama dengan pemanggil. Return voice client atau None."""
    guild = interaction.guild
    voice = getattr(interaction.user, "voice", None)

    if guild is None:
        await interaction.followup.send("Command ini cuma bisa dipakai di server.")
        return None

    if voice is None or voice.channel is None:
        await interaction.followup.send("Kamu harus ada di voice channel dulu.")
        return None

    vc = guild.voice_client

    try:
        if vc and vc.is_connected():
            if vc.channel != voice.channel:
                await vc.move_to(voice.channel)
        else:
            vc = await voice.channel.connect(timeout=30.0, reconnect=True)
    except Exception as error:
        print("Voice connect error:", repr(error))
        await interaction.followup.send(
            "Gagal masuk voice channel. Cek izin Connect dan Speak untuk Mio."
        )
        return None

    return vc


def stop_mic():
    global mic

    if mic is not None:
        mic.stop()
        mic = None


async def on_utterance(pcm):
    """Dipanggil MicListener tiap kali kamu selesai bicara."""
    if turn_lock.locked() or mic is None:
        return

    async with turn_lock:
        listener = mic

        if listener is None:
            return

        listener.paused = True

        try:
            text = await transcribe(pcm)

            if not text:
                return

            print(f"[mic] {text}")

            user_id = mic_state["user_id"]
            guild = mic_state["guild"]
            channel = mic_state["channel"]

            if MIC_ECHO and channel:
                await channel.send(f"🎤 {text}")

            reply, emotion = await respond(user_id, text)

            if MIC_ECHO and channel:
                await channel.send(reply)

            asyncio.create_task(
                after_turn(user_id, text, reply, emotion)
            )

            await speak(guild, reply, user_id)

        except Exception as error:
            print("Mic error:", repr(error))

        finally:
            await asyncio.sleep(0.4)
            listener.paused = False


# ---------- slash command ----------
@tree.command(name="join", description="Mio masuk ke voice channel-mu")
async def join(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True)

    vc = await ensure_voice(interaction)

    if vc:
        await interaction.followup.send(
            "Aku sudah di voice. Mention aku di chat teks, nanti aku jawab pakai suara."
        )


@tree.command(name="leave", description="Mio keluar dari voice channel")
async def leave(interaction: discord.Interaction):
    guild = interaction.guild
    vc = guild.voice_client if guild else None

    if not vc:
        await interaction.response.send_message(
            "Aku lagi nggak di voice channel.", ephemeral=True
        )
        return

    stop_mic()
    await vc.disconnect()

    await interaction.response.send_message("Oke, aku keluar.", ephemeral=True)


@tree.command(name="dengar", description="Mio mendengarkan mic PC-mu (khusus pemilik bot)")
async def dengar(interaction: discord.Interaction):
    global mic

    if not await is_owner(interaction.user):
        await interaction.response.send_message(
            "Command ini khusus pemilik bot.", ephemeral=True
        )
        return

    await interaction.response.defer(ephemeral=True)

    vc = await ensure_voice(interaction)

    if not vc:
        return

    stop_mic()

    listener = MicListener(on_utterance, asyncio.get_running_loop())

    try:
        listener.start()
    except Exception as error:
        print("Mic start error:", repr(error))
        await interaction.followup.send(
            "Gagal membuka mic. Pastikan `pip install sounddevice numpy` sudah dijalankan "
            "dan mic default Windows sudah benar."
        )
        return

    mic = listener

    mic_state["user_id"] = interaction.user.id
    mic_state["guild"] = interaction.guild
    mic_state["channel"] = interaction.channel

    await interaction.followup.send(
        "Aku mendengarkan. Diam dulu 1 detik pertama buat kalibrasi, "
        "lalu ngomong aja. Pakai headset biar suaraku nggak masuk lagi ke mic."
    )


@tree.command(name="berhenti", description="Mio berhenti mendengarkan mic")
async def berhenti(interaction: discord.Interaction):
    if mic is None:
        await interaction.response.send_message(
            "Aku memang lagi nggak mendengarkan.", ephemeral=True
        )
        return

    stop_mic()

    await interaction.response.send_message(
        "Oke, aku berhenti mendengarkan.", ephemeral=True
    )


# ---------- inti obrolan ----------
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


@client.event
async def on_ready():
    print(f"Online sebagai {client.user}")
    print("Mio siap diajak ngobrol!")

    asyncio.create_task(warmup())


@client.event
async def on_message(msg):

    if msg.author.bot:
        return

    if client.user not in msg.mentions:
        return

    text = re.sub(
        rf"<@!?{client.user.id}>",
        "",
        msg.content
    ).strip()

    if not text:
        text = "halo"

    user_id = msg.author.id

    try:
        async with msg.channel.typing():
            reply, emotion = await respond(user_id, text)

        await msg.reply(
            reply,
            mention_author=False
        )

        asyncio.create_task(
            after_turn(user_id, text, reply, emotion)
        )

        # kalau kamu satu voice channel dengan Mio, balasannya juga diucapkan
        guild = msg.guild
        vc = guild.voice_client if guild else None
        voice = getattr(msg.author, "voice", None)

        if vc and vc.is_connected() and voice and voice.channel == vc.channel:
            asyncio.create_task(speak(guild, reply, user_id))

    except Exception as error:
        print("Mio Error:", repr(error))

        await msg.reply(
            "Tunggu sebentar, ada sesuatu yang error.",
            mention_author=False
        )


client.run(TOKEN)