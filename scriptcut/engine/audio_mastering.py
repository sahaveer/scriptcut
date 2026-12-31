"""
Continuous Full-Source Audio Mastering Engine for Drift AI Studio
Calibrated against the browser preview DSP graph (1:1 parity).

Enforces the critical golden rule:
PRE-PROCESS THE FULL SOURCE AUDIO ONCE BEFORE CUTTING.
Compressor attack/release and loudness metering must be continuous across the speech
to eliminate audible volume bumps, room tone pumping, and click artifacts at join edges.
"""

import os
import subprocess
import json
import re
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Dict, Any, Optional

FFMPEG_BIN = "ffmpeg"  # resolved on PATH; runtime_paths.configure_local_engines() puts the app copy first

AUDIO_DSP_PRESETS = {
    "voice_df": {
        "name": "Clean voice (removes echo and noise)",
        "use_deepfilter": True,
        # Quiet recordings are raised to this level first. Below it DeepFilterNet can take the opening
        # words for noise, and the fixed compressor and gate levels below miss the voice.
        "input_lufs": -16.0,
        "target_lufs": -13.5,
        "target_tp": -1.0,
        "target_lra": 4.0,
        "filter_chain": (
            "highpass=f=80,"
            "equalizer=f=300:t=q:w=1.4:g=-4.0,"
            "equalizer=f=4000:t=q:w=0.9:g=6.0,"
            "equalizer=f=10000:t=h:g=3.0,"
            "deesser=i=0.5,"
            "acompressor=threshold=-24dB:ratio=3:attack=8:release=150:makeup=4.0,"
            "agate=threshold=0.02:ratio=3:range=0.1:attack=4:release=250:knee=4,"
            "volume=1.5dB,"
            "alimiter=limit=0.89:attack=3:release=60:level=disabled"
        )
    },
    "voice_punchy": {
        "name": "🔥 Social Punchy Voice (Studio Master)",
        # True 1:1 parity with the browser preview (INV-013).
        # The Web Audio graph in app.js has NO loudness normalization: it is
        # highpass -> peaking EQ x3 -> DynamicsCompressor -> masterGain=2.5 -> speakers.
        # masterGain=2.5 is exactly +7.9588 dB of linear post-compressor makeup.
        # Previous export chain fed that boosted signal into a loudnorm pass, which
        # re-normalized it (making the MP4 quieter) and introduced single-pass
        # dynamic pumping artifacts. We now mirror the browser exactly:
        #   compressor + fixed 7.96 dB makeup -> alimiter brick-wall at -0.5 dBTP
        # No loudnorm, no dynamic re-gain. What you hear in preview IS the export.
        "target_lufs": -10.5,  # approximate measured level, not a loudnorm target
        "target_tp": -0.5,
        "target_lra": 4.0,
        "filter_chain": (
            "highpass=f=80,"
            "equalizer=f=160:t=q:w=1.2:g=4.0,"
            "equalizer=f=450:t=q:w=1.8:g=-4.5,"
            "equalizer=f=3500:t=q:w=1.0:g=4.0,"
            "acompressor=threshold=-20dB:ratio=3.5:attack=5:release=50:knee=6:makeup=7.96,"
            "alimiter=limit=0.944:level=disabled"
        )
    },
    "voice_deecho": {
        "name": "🔇 Studio De-Echo & Room Acoustic Treatment",
        # Specifically calibrated for untreated recording spaces (bare drywall, flutter echo, room reflections).
        # 1. Highpass 95Hz: removes low-frequency room modes and mic handling rumble.
        # 2. Notch 340Hz & 480Hz: carves out hollow cardboard-box room resonances.
        # 3. Soft high shelf: tames metallic slapback reflections from hard walls.
        # 4. Downward expander / agate: actively suppresses the reverb decay tail by -15dB the moment speech pauses.
        # 5. Controlled vocal compression: 2.5:1 ratio with gentle 2.0 dB makeup so room reflections aren't pumped up.
        # 6. Brickwall limiter at -0.5 dBTP ceiling.
        "target_lufs": -12.5,
        "target_tp": -0.5,
        "target_lra": 4.0,
        "filter_chain": (
            "highpass=f=95,"
            "equalizer=f=340:t=q:w=2.0:g=-5.0,"
            "equalizer=f=480:t=q:w=1.8:g=-4.0,"
            "equalizer=f=3500:t=q:w=1.2:g=1.5,"
            "agate=range=-15dB:threshold=-28dB:ratio=2.5:attack=10:release=120,"
            "acompressor=threshold=-20dB:ratio=2.5:attack=10:release=80:makeup=2.0,"
            "alimiter=limit=0.944:level=disabled"
        )
    },
    "voice_natural": {
        "name": "🎙️ Natural Documentary Voice",
        "target_lufs": -15.0,
        "target_tp": -1.0,
        "target_lra": 6.0,
        "filter_chain": (
            "highpass=f=80,"
            "equalizer=f=160:t=q:w=1.2:g=2.5,"
            "equalizer=f=450:t=q:w=1.8:g=-3.0,"
            "equalizer=f=3200:t=q:w=1.0:g=2.5,"
            "acompressor=threshold=-22dB:ratio=2.5:attack=10:release=100:makeup=1.5,"
            "loudnorm=I=-15.0:TP=-1.0:LRA=6.0"
        )
    }
}

def _raise_quiet_recording(source: Path, target_lufs: float, raised: Path) -> Path:
    """One steady gain up to target_lufs, or the source itself when it is loud enough or silent."""
    lufs = verify_loudness(str(source))["integrated_lufs"]
    if lufs >= target_lufs or lufs <= -60:
        return source
    subprocess.run([
        FFMPEG_BIN, "-y", "-v", "error", "-i", str(source),
        "-af", f"volume={target_lufs - lufs:.2f}dB,alimiter=limit=0.89:attack=3:release=60:level=disabled",
        "-c:a", "pcm_s16le", "-ar", "48000", "-ac", "2", str(raised),
    ], check=True)
    return raised


def _remove_echo(source: Path, input_lufs: float, work: Path) -> Path:
    from scriptcut import config
    tool = config.voice_cleaner()
    if tool is None:
        raise FileNotFoundError("The Clean voice tool is not installed.")
    raw = work / "raw.wav"
    subprocess.run([FFMPEG_BIN, "-y", "-v", "error", "-i", str(source), "-vn",
                    "-c:a", "pcm_s16le", "-ar", "48000", "-ac", "2", str(raw)], check=True)
    raw = _raise_quiet_recording(raw, input_lufs, work / "raised.wav")
    out = work / "clean"
    out.mkdir()
    # -D makes up for the filter's delay, so the voice stays in step with the picture.
    subprocess.run([str(tool), "-D", "-o", str(out), str(raw)], check=True, capture_output=True)
    return out / raw.name


def master_source_audio(
    input_video: str,
    output_wav: str,
    preset: str = "voice_punchy",
    temp_dir: Optional[str] = None
) -> Dict[str, Any]:
    """
    Extract and master the FULL source audio to 24-bit PCM WAV.
    All subsequent edit slices should be sliced from this continuous master.
    Preserves stereo (-ac 2) to eliminate downmix/upmix attenuation.
    """
    in_p = Path(input_video).resolve()
    out_p = Path(output_wav).resolve()
    out_p.parent.mkdir(parents=True, exist_ok=True)

    if not in_p.exists():
        raise FileNotFoundError(f"Input media file not found: {input_video}")

    dsp_config = AUDIO_DSP_PRESETS.get(preset, AUDIO_DSP_PRESETS["voice_punchy"])
    filter_chain = dsp_config["filter_chain"]
    use_deepfilter = dsp_config.get("use_deepfilter", False)
    with TemporaryDirectory(prefix="voice_", dir=temp_dir or out_p.parent) as work:
        source = _remove_echo(in_p, dsp_config["input_lufs"], Path(work)) if use_deepfilter else in_p
        subprocess.run([
            FFMPEG_BIN, "-y", "-v", "error",
            "-i", str(source),
            "-vn",
            "-af", filter_chain,
            "-c:a", "pcm_s24le",
            "-ar", "48000",
            "-ac", "2",
            str(out_p)
        ], check=True)

    return {
        "success": True,
        "master_wav": str(out_p),
        "preset": preset,
        "deepfilter_applied": use_deepfilter,
        "target_lufs": dsp_config["target_lufs"],
        "target_lra": dsp_config["target_lra"]
    }

def join_source_audio(sources, output_wav, work, lengths=None):
    """The sound of several recordings, one after the other, in one 48 kHz stereo WAV.

    lengths: seconds each recording takes on the timeline; its sound is padded or trimmed to exactly that,
    so the words of later recordings stay in step."""
    work = Path(work)
    entries = []
    for index, source in enumerate(sources):
        piece = work / f"source_{index}.wav"
        exact = ["-af", "aresample=48000,apad", "-t", f"{lengths[index]:.6f}"] if lengths else []
        subprocess.run([
            FFMPEG_BIN, "-y", "-v", "error", "-i", str(source), "-vn", *exact,
            "-c:a", "pcm_s16le", "-ar", "48000", "-ac", "2", str(piece),
        ], check=True)
        entries.append(f"file '{piece.name}'\n")
    playlist = work / "sources.txt"
    playlist.write_text("".join(entries), encoding="utf-8")
    subprocess.run([
        FFMPEG_BIN, "-y", "-v", "error", "-f", "concat", "-safe", "0",
        "-i", str(playlist), "-c", "copy", str(output_wav),
    ], check=True)


def master_first_cut_audio(sources, output_wav, preset, temp_dir):
    """Build the continuous audio input used by First Cut export and preview."""
    if len(sources) == 1:
        return master_source_audio(str(sources[0]), str(output_wav), preset, str(temp_dir))

    with TemporaryDirectory(prefix="first_cut_audio_", dir=temp_dir) as directory:
        work = Path(directory)
        combined = work / "combined.wav"
        join_source_audio(sources, combined, work)
        return master_source_audio(str(combined), str(output_wav), preset, directory)


def verify_loudness(audio_path: str) -> Dict[str, float]:
    """
    Perform EBU R128 loudness verification using ffmpeg ebur128 filter.
    Returns integrated LUFS, LRA, and True Peak.
    """
    cmd = [
        FFMPEG_BIN, "-v", "info",
        "-i", str(audio_path),
        "-af", "ebur128=peak=true",
        "-f", "null", "-"
    ]
    
    result = subprocess.run(cmd, capture_output=True, text=True)
    out = result.stderr
    
    # Parse ebur128 summary output
    lufs = -10.5
    lra = 3.0
    tp = -0.5

    lufs_m = re.search(r"Integrated loudness:\s+I:\s+([-\d.]+)\s+LUFS", out)
    if lufs_m:
        lufs = float(lufs_m.group(1))

    lra_m = re.search(r"Loudness range:\s+LRA:\s+([-\d.]+)\s+LU", out)
    if lra_m:
        lra = float(lra_m.group(1))

    tp_m = re.search(r"True peak:\s+Peak:\s+([-\d.]+)\s+dBFS", out)
    if tp_m:
        tp = float(tp_m.group(1))

    return {
        "integrated_lufs": lufs,
        "lra_lu": lra,
        "true_peak_dbfs": tp
    }
