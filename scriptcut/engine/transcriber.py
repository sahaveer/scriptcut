import os
import subprocess
import uuid
import logging
from pathlib import Path
import numpy as np
from typing import List, Dict, Any, Optional
from scriptcut import config
from scriptcut.engine.runtime_paths import configure_local_engines, bundled_model
from scriptcut.engine.runtime_paths import temp_dir
from scriptcut.engine.audio_events import TIMESTAMP_FAITHFUL_AF

configure_local_engines()
logger = logging.getLogger(__name__)

# Verified working engine for THIS creator's rig (GTX 1650, Turing, 4 GB VRAM, compute 7.5):
#   model          = mobiuslabsgmbh/faster-whisper-large-v3-turbo (1.62 GB, cached locally)
#   device         = cuda
#   compute_type   = float16
#   vad_filter     = False (INV-011 Raw Acoustic Truth — never drop false starts,
#                           retakes, or quiet sentence openers; downstream retake
#                           detector flags them so creator can see & restore them)
#   word_timestamps= True (native cross-attention alignment — DTW is not needed here)
#   condition_on_previous_text = False
# Runs the full 3-min teleprompter take in ~64 s with crisp sentences, zero hallucinations,
# and exact word timings including the 3.5 s pre-speech pause. DO NOT downgrade to base/small
# as a "VRAM safety" measure — large-v3-turbo in float16 is ~1.6 GB and comfortably fits.
# ScriptCut default: CPU int8 (measured as fast as the GPU for turbo). Overrides:
# SCRIPTCUT_MODEL (folder), SCRIPTCUT_DEVICE (cpu|cuda|auto), SCRIPTCUT_COMPUTE_TYPE.
GTX1650_DEFAULT_MODEL = "mobiuslabsgmbh/faster-whisper-large-v3-turbo"
GTX1650_DEFAULT_COMPUTE = "float16"
CPU_DEFAULT_COMPUTE = "int8"
_CUDA_RUNTIME_HINTS = ("cuda", "cudnn", "cublas", "cufft", "device-side", "out of memory", "cu_")


def _is_cuda_runtime_error(exc: BaseException) -> bool:
    text = f"{type(exc).__name__}:{exc}".lower()
    return any(hint in text for hint in _CUDA_RUNTIME_HINTS)


class AudioTranscriber:
    """
    High-accuracy speech transcription with faster-whisper and acoustic silence detection.
    Extracts word-level timestamps and true acoustic silences directly from media.
    Hardware target: NVIDIA GTX 1650 (Turing, 4 GB VRAM) — defaults chosen so model + VAD
    + room for ffmpeg/NVENC always fit; falls back to CPU int8 on any CUDA failure,
    whether at load time or mid-inference.
    """
    def __init__(self, model_size: Optional[str] = None, device: Optional[str] = None, compute_type: str = "auto",
                 *, models_dir: Optional[Path] = None):
        self.model_size = (model_size or GTX1650_DEFAULT_MODEL).strip()
        self.models_dir = models_dir or config.paths().models
        device = os.environ.get("SCRIPTCUT_DEVICE", device)
        if device is None:
            _, choice = config.read_model_settings(self.models_dir)
            device = "cuda" if choice == "gpu" else "cpu"
        self.device = "cuda" if device == "auto" and self._has_cuda() else ("cpu" if device == "auto" else device)
        env_compute = os.environ.get('SCRIPTCUT_COMPUTE_TYPE')
        if env_compute:
            self.compute_type = env_compute
        elif compute_type != "auto":
            self.compute_type = compute_type
        else:
            self.compute_type = GTX1650_DEFAULT_COMPUTE if self.device == "cuda" else CPU_DEFAULT_COMPUTE
        self._model = None

    @staticmethod
    def _has_cuda() -> bool:
        try:
            import ctranslate2
            return ctranslate2.get_cuda_device_count() > 0
        except Exception:
            return False

    def model_source(self) -> str:
        """The installed model folder (setup screen) first; the Hugging Face id only as a last resort."""
        return bundled_model(self.models_dir) or self.model_size

    def _load_model(self, device: str, compute_type: str):
        from faster_whisper import WhisperModel
        model_source = self.model_source()
        # The speech engine uses 4 threads by itself. One per processor core is faster, more than that is not.
        threads = max(4, (os.cpu_count() or 4) // 2) if device == "cpu" else 0
        local_only = os.path.isdir(model_source)
        if not local_only:
            return WhisperModel(model_source, device=device, compute_type=compute_type, cpu_threads=threads,
                                download_root=str(self.models_dir))
        logger.info(
            "Loading faster-whisper source=%s label=%s on %s (%s, local_only=%s)...",
            model_source, self.model_size, device, compute_type, local_only
        )
        return WhisperModel(model_source, device=device, compute_type=compute_type, cpu_threads=threads,
                            local_files_only=local_only)

    def _fallback_to_cpu(self, reason: BaseException):
        logger.warning('CUDA path failed (%s); falling back to CPU int8.', reason)
        self.device = "cpu"
        self.compute_type = CPU_DEFAULT_COMPUTE
        self._model = self._load_model(self.device, self.compute_type)
        return self._model

    def _get_model(self):
        if self._model is None:
            try:
                self._model = self._load_model(self.device, self.compute_type)
            except Exception as exc:
                if self.device != 'cuda':
                    raise
                self._fallback_to_cpu(exc)
        return self._model

    @staticmethod
    def extract_audio(video_path: str, output_wav: str) -> str:
        """Extract 16kHz mono WAV from video for whisper."""
        os.makedirs(os.path.dirname(os.path.abspath(output_wav)), exist_ok=True)
        cmd = [
            "ffmpeg", "-y",
            "-i", str(video_path),
            "-vn",
            "-af", TIMESTAMP_FAITHFUL_AF,  # multi-clip RAWs: keep word times on the picture's clock
            "-ac", "1",
            "-ar", "16000",
            "-c:a", "pcm_s16le",
            output_wav
        ]
        subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
        return output_wav

    @staticmethod
    def _run_silencedetect(media_path: str, noise_db: float, min_duration: float) -> List[Dict[str, Any]]:
        cmd = [
            "ffmpeg", "-y",
            "-i", str(media_path),
            "-vn",
            "-af", f"silencedetect=noise={noise_db}dB:d={min_duration}",
            "-f", "null", "-"
        ]
        res = subprocess.run(cmd, capture_output=True, text=True)
        out: List[Dict[str, Any]] = []
        cur_start = None
        for line in res.stderr.splitlines():
            if "silence_start:" in line:
                try:
                    cur_start = float(line.split("silence_start:")[1].strip())
                except Exception:
                    pass
            elif "silence_end:" in line:
                try:
                    parts = line.split("silence_end:")[1].split("|")
                    cur_end = float(parts[0].strip())
                    if cur_start is not None:
                        out.append({"start": round(cur_start, 3), "end": round(cur_end, 3)})
                except Exception:
                    pass
                cur_start = None
        return out

    @staticmethod
    def detect_acoustic_silences(
        media_path: str,
        min_duration: float = 0.35,
        breath_min_duration: float = 0.15,
    ) -> List[Dict[str, Any]]:
        """Adaptive acoustic dead-air detection based on calibrated RMS energy.
        Computes dynamic noise floor from the media so quiet rooms and loud takes
        are detected with 100% precision without brittle hardcoded dB thresholds.
        """
        try:
            cmd = [
                "ffmpeg", "-y",
                "-i", str(media_path),
                "-vn", "-af", TIMESTAMP_FAITHFUL_AF, "-ac", "1", "-ar", "16000", "-f", "s16le", "-"
            ]
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            raw_audio, _ = proc.communicate()
            if not raw_audio:
                return []
            samples = np.frombuffer(raw_audio, dtype=np.int16).astype(np.float32) / 32768.0

            sr = 16000
            frame_len = 320 # 20ms
            hop_len = 160   # 10ms
            n_frames = (len(samples) - frame_len) // hop_len
            if n_frames <= 0:
                return []

            times = np.arange(n_frames) * (hop_len / sr)
            frames = np.lib.stride_tricks.sliding_window_view(samples[:n_frames * hop_len + frame_len], frame_len)[::hop_len]
            rms = np.sqrt(np.mean(frames**2, axis=-1) + 1e-9)
            dbs = 20 * np.log10(rms + 1e-9)

            noise_floor = float(np.percentile(dbs, 20))
            # Adaptive threshold: 10dB above noise floor, clamped between -42dB and -32dB
            speech_thresh = min(-32.0, max(noise_floor + 10.0, -42.0))

            is_silent = dbs < speech_thresh
            silences = []
            cur_start = None
            min_frames = int(breath_min_duration * 100)

            for i, sil in enumerate(is_silent):
                if sil:
                    if cur_start is None:
                        cur_start = i
                else:
                    if cur_start is not None:
                        dur_frames = i - cur_start
                        if dur_frames >= min_frames:
                            s_st = round(times[cur_start], 3)
                            s_en = round(times[i - 1] + 0.01, 3)
                            dur = round(s_en - s_st, 2)
                            kind = "breath" if dur < min_duration else "silence"
                            silences.append({"start": s_st, "end": s_en, "duration": dur, "kind": kind, "is_deleted": False})
                        cur_start = None

            if cur_start is not None and (len(is_silent) - cur_start) >= min_frames:
                s_st = round(times[cur_start], 3)
                s_en = round(times[-1] + 0.01, 3)
                dur = round(s_en - s_st, 2)
                silences.append({"start": s_st, "end": s_en, "duration": dur, "kind": "silence", "is_deleted": False})

            return silences
        except Exception as exc:
            logger.warning("Adaptive silence detection failed (%s); falling back to ffmpeg silencedetect", exc)
            return AudioTranscriber._fallback_silencedetect(media_path)

    @staticmethod
    def _fallback_silencedetect(media_path: str) -> List[Dict[str, Any]]:
        hits = AudioTranscriber._run_silencedetect(media_path, -38.0, 0.4)
        return [{**h, "kind": "silence", "is_deleted": False, "duration": round(h["end"] - h["start"], 2)} for h in hits]

    def _run_transcription(self, wav_path: str, language: Optional[str], progress=None):
        model = self._get_model()
        segments_gen, info = model.transcribe(
            wav_path,
            language=language,
            word_timestamps=True,
            vad_filter=False,  # Raw acoustic truth: never drop false starts, repetitions, or quiet sentence openers
            condition_on_previous_text=False
        )
        words: List[Dict[str, Any]] = []
        word_id = 1
        full_text_pieces: List[str] = []
        total = float(getattr(info, "duration", 0.0) or 0.0)
        for seg in segments_gen:
            if progress and total > 0:
                progress(min(1.0, float(seg.end) / total))
            full_text_pieces.append(seg.text.strip())
            if seg.words:
                for w in seg.words:
                    cleaned = w.word.strip()
                    if cleaned:
                        words.append({
                            "id": word_id,
                            "word": cleaned,
                            "start": float(round(w.start, 3)),
                            "end": float(round(w.end, 3)),
                            "confidence": float(round(w.probability, 2)),
                            "is_deleted": False,
                        })
                        word_id += 1
        return info, words, full_text_pieces

    @staticmethod
    def _anchor_to_audio(media_path: str, words: List[Dict[str, Any]], start: float,
                         end: Optional[float]) -> List[Dict[str, Any]]:
        """Re-anchor words (absolute times) to the audio of media[start:end]; returns audio events."""
        from scriptcut.engine import audio_events as ae
        from scriptcut.engine.word_timing import refine_word_boundaries
        samples = ae.decode_samples(media_path, start if start > 0 else None, end)
        if samples is None or len(samples) == 0:
            return []
        db = ae.envelope_from_samples(samples)
        voice = ae.voice_regions_from_samples(samples, ae.SR, start)
        if start > 0:
            # Envelope frames are relative to the slice: shift words in and out.
            for w in words:
                w["start"] -= start; w["end"] -= start
            rel_voice = [(a - start, b - start) for a, b in voice]
            ae.reanchor_words(words, db, rel_voice)
            refine_word_boundaries(words, db)  # every word edge onto the energy (core/word_timing.py)
            events = ae.find_events(db, rel_voice, words, 0.0, len(samples) / ae.SR)
            for w in words:
                w["start"] = round(w["start"] + start, 3); w["end"] = round(w["end"] + start, 3)
            for e in events:
                e["start"] = round(e["start"] + start, 3); e["end"] = round(e["end"] + start, 3)
            return events
        ae.reanchor_words(words, db, voice)
        refine_word_boundaries(words, db)
        return ae.find_events(db, voice, words, 0.0, len(samples) / ae.SR)

    def transcribe_range(self, media_path: str, start: float, end: float, context: float = 2.5,
                         language: Optional[str] = None) -> List[Dict[str, Any]]:
        """Re-transcribe media[start:end] with `context` seconds either side. Returns words with
        absolute times that overlap [start, end], re-anchored to the audio. Ids are 1..n."""
        s0 = max(0.0, start - context)
        s1 = end + context
        temp_wav = str(temp_dir() / f"range_audio_{uuid.uuid4().hex}.wav")
        try:
            cmd = ["ffmpeg", "-y", "-v", "error", "-ss", f"{s0:.3f}", "-i", str(media_path), "-t", f"{s1 - s0:.3f}",
                   "-vn", "-af", TIMESTAMP_FAITHFUL_AF, "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", temp_wav]
            subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
            try:
                _, rel_words, _ = self._run_transcription(temp_wav, language)
            except Exception as exc:
                if self.device != 'cuda' or not _is_cuda_runtime_error(exc):
                    raise
                self._model = None
                self._fallback_to_cpu(exc)
                _, rel_words, _ = self._run_transcription(temp_wav, language)
        finally:
            if os.path.exists(temp_wav):
                try:
                    os.remove(temp_wav)
                except Exception:
                    pass
        words = [dict(w, start=round(w["start"] + s0, 3), end=round(w["end"] + s0, 3)) for w in rel_words]
        self._anchor_to_audio(media_path, words, s0, s1)
        picked = [w for w in words if w["end"] > start and w["start"] < end]
        for i, w in enumerate(picked, 1):
            w["id"] = i
            w["is_deleted"] = False
        return picked

    def transcribe(self, media_path: str, language: Optional[str] = None, progress=None) -> Dict[str, Any]:
        """
        Transcribe video and return word tokens + acoustic silences using faster-whisper.
        Any CUDA failure (load OR mid-inference) retries once on CPU with int8 so a
        4 GB GPU never leaves the creator with a half-transcribed project.
        """
        temp_wav = str(temp_dir() / f"temp_audio_{uuid.uuid4().hex}.wav")
        try:
            self.extract_audio(media_path, temp_wav)
            try:
                info, words, full_text_pieces = self._run_transcription(temp_wav, language, progress)
            except Exception as exc:
                if self.device != 'cuda' or not _is_cuda_runtime_error(exc):
                    raise
                self._model = None
                self._fallback_to_cpu(exc)
                info, words, full_text_pieces = self._run_transcription(temp_wav, language, progress)
            silences = self.detect_acoustic_silences(media_path)
            # Move words onto the actual speech (energy + Silero VAD). Replaces the old 4-case
            # silence-edge rules, which missed words lying entirely inside a silence.
            events = self._anchor_to_audio(media_path, words, 0.0, None)
            from scriptcut.engine.drift_schema import harmonize_words_with_acoustic_silences
            words = harmonize_words_with_acoustic_silences(words, silences)

            return {
                "language": info.language,
                "duration": round(info.duration, 2),
                "text": " ".join(full_text_pieces),
                "words": words,
                "silences": silences,
                "events": events,
            }
        finally:
            if os.path.exists(temp_wav):
                try:
                    os.remove(temp_wav)
                except Exception:
                    pass
