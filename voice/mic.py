import asyncio
import collections
import os

import numpy as np

SAMPLE_RATE = 16000
BLOCK_MS = 30
BLOCK_SIZE = SAMPLE_RATE * BLOCK_MS // 1000  # 480 sampel per blok


class MicListener:
    """Dengar mic PC, potong per ucapan (berhenti saat ada jeda), lalu kirim ke on_utterance."""

    def __init__(self, on_utterance, loop):
        self.on_utterance = on_utterance  # async fungsi(pcm_bytes)
        self.loop = loop
        self.paused = False

        self.silence_s = float(os.getenv("MIC_SILENCE", "0.9"))   # jeda penanda selesai bicara
        self.min_voiced_s = 0.3                                    # abaikan suara < 0.3 detik (klik, batuk)
        self.max_s = 20.0                                          # batas panjang satu ucapan
        self.fixed_threshold = float(os.getenv("MIC_THRESHOLD", "0"))  # 0 = kalibrasi otomatis

        self.threshold = None
        self._noise = []
        self._stream = None
        self._reset()

    def _reset(self):
        self._recording = False
        self._blocks = []
        self._silence = 0
        self._voiced = 0
        self._preroll = collections.deque(maxlen=8)

    def feed(self, block):
        """Proses satu blok audio int16 (dipanggil dari thread audio)."""
        if self.paused:
            self._reset()
            return

        rms = float(np.sqrt(np.mean(block.astype(np.float32) ** 2)))

        # kalibrasi: ~1 detik pertama dianggap suara latar
        if self.threshold is None:
            if self.fixed_threshold > 0:
                self.threshold = self.fixed_threshold
            else:
                self._noise.append(rms)

                if len(self._noise) >= 33:
                    self.threshold = max(300.0, float(np.mean(self._noise)) * 2.5)
                    print(f"[mic] kalibrasi selesai, ambang suara: {self.threshold:.0f}")

                return

        voiced = rms > self.threshold

        if not self._recording:
            self._preroll.append(block)

            if voiced:
                self._recording = True
                self._blocks = list(self._preroll)
                self._silence = 0
                self._voiced = 1

            return

        self._blocks.append(block)

        if voiced:
            self._silence = 0
            self._voiced += 1
        else:
            self._silence += 1

        duration = len(self._blocks) * BLOCK_MS / 1000
        quiet = self._silence * BLOCK_MS / 1000

        if quiet >= self.silence_s or duration >= self.max_s:
            self._finish()

    def _finish(self):
        blocks, voiced = self._blocks, self._voiced
        self._reset()

        if voiced * BLOCK_MS / 1000 < self.min_voiced_s:
            return

        pcm = np.concatenate(blocks).astype(np.int16).tobytes()

        asyncio.run_coroutine_threadsafe(
            self.on_utterance(pcm),
            self.loop
        )

    def start(self):
        import sounddevice as sd

        device = os.getenv("MIC_DEVICE") or None

        if device and device.isdigit():
            device = int(device)

        self.threshold = None
        self._noise = []
        self._reset()

        def callback(indata, frames, time_info, status):
            try:
                self.feed(indata[:, 0].copy())
            except Exception as error:
                print("[mic] error:", repr(error))

        self._stream = sd.InputStream(
            samplerate=SAMPLE_RATE,
            channels=1,
            dtype="int16",
            blocksize=BLOCK_SIZE,
            device=device,
            callback=callback
        )
        self._stream.start()

    def stop(self):
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            finally:
                self._stream = None

        self._reset()