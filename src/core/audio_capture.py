import os
import threading
from pathlib import Path
from typing import List, Optional
import numpy as np
import sounddevice as sd
from dotenv import load_dotenv
from faster_whisper import WhisperModel

try:
    import openvino_genai as ov_genai
except ImportError:
    ov_genai = None

load_dotenv()

SAMPLE_RATE = 16000  # 16 kHz required by Whisper


class LocalVoiceTranscriber:
    def __init__(self) -> None:
        self._fw_model: Optional[WhisperModel] = None
        self._ov_pipe: Optional[object] = None
        self._loaded_key: Optional[tuple] = None
        self.failed_device = ""  # NPU/GPU that broke mid-run; not used again until the app restarts
        self._dead_pipe: Optional[object] = None  # kept alive: freeing a pipeline on a lost device can crash
        self._refresh_config()

    def _refresh_config(self) -> None:
        load_dotenv(override=True)
        self.model_size = os.getenv("WHISPER_MODEL", "small")
        self.device = os.getenv("WHISPER_DEVICE", "CPU").strip().upper()
        self.compute_type = os.getenv("WHISPER_COMPUTE_TYPE", "int8")

    def _get_backend(self) -> tuple[str, object]:
        """Return ('ov', WhisperPipeline) for NPU/GPU or ('fw', WhisperModel) for CPU."""
        self._refresh_config()
        want_ov = self.device in ("NPU", "GPU") and self.device != self.failed_device
        ov_dir = Path(f"./models/ov_whisper-{self.model_size}")

        if want_ov and ov_genai is not None and ov_dir.exists():
            key = ("ov", self.model_size, self.device)
            if self._ov_pipe is None or self._loaded_key != key:
                cache_dir = Path(f"./models/ov_cache/{self.device.lower()}")
                cache_dir.mkdir(parents=True, exist_ok=True)
                print(f"[Whisper-OV] Loading '{self.model_size}' on Intel {self.device} (cached in ./models/ov_cache)...")
                try:
                    self._ov_pipe = ov_genai.WhisperPipeline(
                        str(ov_dir),
                        device=self.device,
                        CACHE_DIR=str(cache_dir),
                    )
                    self._fw_model = None
                    self._loaded_key = key
                except Exception as exc:
                    print(f"[WARN] OpenVINO {self.device} failed ({exc}). Falling back to CPU...")
                    want_ov = False

            if want_ov and self._ov_pipe is not None:
                return ("ov", self._ov_pipe)

        if want_ov and not ov_dir.exists():
            print(f"[Whisper] OpenVINO model '{ov_dir}' not found (run 'make download-whisper-ov'). Falling back to CPU...")

        key = ("fw", self.model_size, "CPU")
        if self._fw_model is None or self._loaded_key != key:
            print(f"[Whisper-CPU] Loading '{self.model_size}' ({self.compute_type}) from ./models...")
            self._fw_model = WhisperModel(
                self.model_size,
                device="cpu",
                compute_type=self.compute_type,
                download_root="./models",
            )
            self._ov_pipe = None
            self._loaded_key = key
        return ("fw", self._fw_model)

    def _resample_to_16k(self, audio: np.ndarray, orig_sr: int) -> np.ndarray:
        """Resample mono float32 audio to 16 kHz and normalize quiet mic/loopback levels."""
        if audio.size == 0:
            return audio
        if orig_sr != SAMPLE_RATE:
            duration = audio.shape[0] / float(orig_sr)
            target_len = int(round(duration * SAMPLE_RATE))
            x_old = np.linspace(0.0, duration, num=audio.shape[0], endpoint=False)
            x_new = np.linspace(0.0, duration, num=target_len, endpoint=False)
            audio = np.interp(x_new, x_old, audio).astype(np.float32)

        peak = float(np.max(np.abs(audio)))
        if 0.005 < peak < 0.3:
            audio = (audio / peak) * 0.7
        return audio.astype(np.float32)

    def record_until_enter(self, device_index: Optional[int] = None) -> np.ndarray:
        chunks: List[np.ndarray] = []
        stop_event = threading.Event()

        def _callback(indata: np.ndarray, frames: int, time_info: object, status: sd.CallbackFlags) -> None:
            if not stop_event.is_set():
                chunks.append(indata.copy())

        print("\n[MIC] Recording... Speak now. Press [ENTER] to stop.")
        with sd.InputStream(
            samplerate=SAMPLE_RATE,
            channels=1,
            dtype="float32",
            device=device_index,
            callback=_callback,
        ):
            input()
            stop_event.set()

        print("[MIC] Recording stopped.")
        if not chunks:
            return np.array([], dtype=np.float32)
        return np.concatenate(chunks, axis=0).flatten()

    def transcribe_audio(self, audio: np.ndarray, language: Optional[str] = "en", orig_sr: int = SAMPLE_RATE) -> str:
        """Transcribe a float32 mono numpy array using either OpenVINO (NPU/GPU) or faster-whisper (CPU)."""
        audio_16k = self._resample_to_16k(audio, orig_sr)
        if audio_16k.size == 0 or float(np.max(np.abs(audio_16k))) < 0.005:
            return ""

        backend, engine = self._get_backend()

        if backend == "ov":
            lang_token = f"<|{language}|>" if language else "<|en|>"
            try:
                result = engine.generate(audio_16k.tolist(), language=lang_token, task="transcribe")
                return str(result).strip()
            except Exception as exc:
                # e.g. ZE_RESULT_ERROR_DEVICE_LOST: the driver reset, so every later call on this pipeline fails too.
                reason = str(exc).strip().split("\n")[-1]
                print(f"[WARN] Whisper failed on {self.device} ({reason}). "
                      "Continuing on CPU until the app restarts; this chunk is retried.")
                self.failed_device, self._dead_pipe = self.device, engine
                _, engine = self._get_backend()

        segments, _ = engine.transcribe(
            audio_16k,
            language=language,
            beam_size=5,
            vad_filter=True,
            vad_parameters={"min_silence_duration_ms": 600},
            condition_on_previous_text=False,
        )
        return " ".join(seg.text.strip() for seg in segments if seg.text.strip()).strip()

    def record_and_transcribe(self, device_index: Optional[int] = None) -> str:
        audio = self.record_until_enter(device_index=device_index)
        if audio.size == 0:
            return ""
        print("[Whisper] Transcribing locally...")
        return self.transcribe_audio(audio)



if __name__ == "__main__":
    transcriber = LocalVoiceTranscriber()
    text = transcriber.record_and_transcribe()
    print(f"\n[Transcript]: {text}")
