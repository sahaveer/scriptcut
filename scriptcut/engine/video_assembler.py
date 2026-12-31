import os
import sys
import json
import subprocess
import tempfile
import time
from fractions import Fraction
from pathlib import Path
from typing import List, Dict, Any, Tuple, Optional, Callable

from scriptcut.engine.audio_mastering import join_source_audio, master_source_audio, FFMPEG_BIN

FFPROBE_BIN = "ffprobe"


def _probe_source(path: Path) -> Dict[str, Any]:
    bin_path = FFPROBE_BIN if Path(FFPROBE_BIN).is_file() else "ffprobe"
    cmd = [
        bin_path, "-v", "error",
        "-select_streams", "V:0",
        "-show_entries", "stream=codec_name,width,height,r_frame_rate,duration,pix_fmt,bit_rate",
        "-show_entries", "format=duration,bit_rate",
        "-of", "json", str(path),
    ]
    try:
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=True)
        data = json.loads(res.stdout)
        stream = (data.get("streams") or [{}])[0]
        fmt = data.get("format") or {}
        r_fps = stream.get("r_frame_rate", "30/1")
        if "/" in r_fps:
            num, den = r_fps.split("/")
            fps = float(num) / max(float(den), 1.0)
        else:
            fps = float(r_fps)
        dur = float(stream.get("duration") or fmt.get("duration") or 0.0)
        bit_rate = int(stream.get("bit_rate") or fmt.get("bit_rate") or 0)
        if bit_rate <= 0 and dur > 0 and path.is_file():
            bit_rate = int(path.stat().st_size * 8 / dur)
        return {
            "codec_name": stream.get("codec_name", "unknown"),
            "width": int(stream.get("width") or 1920),
            "height": int(stream.get("height") or 1080),
            "fps": round(fps, 3) or 30.0,
            "pix_fmt": stream.get("pix_fmt", "yuv420p"),
            "duration": dur,
            "bit_rate": bit_rate,
        }
    except Exception:
        return {
            "codec_name": "unknown",
            "width": 1920,
            "height": 1080,
            "fps": 30.0,
            "pix_fmt": "yuv420p",
            "duration": 0.0,
            "bit_rate": 0,
        }


FADE_SEC = 0.003  # anti-click micro-fade at every piece edge (Transcript Zoom mirrors this)


def align_to_frames(keep_segments: List[Dict[str, float]], fps: float) -> List[Tuple[float, float, int]]:
    """Snap keep segments to the frame grid: [(start, end, frame_count)], dropping pieces < 1 frame."""
    out = []
    for k in keep_segments:
        f0, f1 = int(round(k["start"] * fps)), int(round(k["end"] * fps))
        if f1 > f0:
            out.append((f0 / fps, f1 / fps, f1 - f0))
    return out


def build_audio_graph(segments: List[Tuple[float, float, int]]) -> str:
    """atrim each piece from input 0's audio (with 3 ms fades) and concat them into [aout]."""
    n = len(segments)
    parts = [f"[0:a]asplit={n}" + "".join(f"[s{i}]" for i in range(n))] if n > 1 else []
    labels = []
    for i, (s, e, _) in enumerate(segments):
        src = f"[s{i}]" if n > 1 else "[0:a]"
        dur = e - s
        f = f"{src}atrim=start={s:.6f}:end={e:.6f},asetpts=PTS-STARTPTS"
        if dur >= 0.03:
            f += f",afade=t=in:ss=0:d={FADE_SEC},afade=t=out:st={max(0.0, dur - FADE_SEC):.6f}:d={FADE_SEC}"
        parts.append(f + f"[p{i}]")
        labels.append(f"[p{i}]")
    parts.append("".join(labels) + f"concat=n={n}:v=0:a=1[aout]")
    return ";".join(parts)


def exact_fps(fps: float) -> Fraction:
    """29.97 as 30000/1001, 30.0 as 30/1. Camera rates are whole numbers or whole numbers * 1000/1001."""
    whole, ntsc = Fraction(round(fps)), Fraction(round(fps * 1.001) * 1000, 1001)
    if abs(fps - whole) < 0.002:
        return whole
    return ntsc if abs(fps - ntsc) < 0.002 else Fraction(fps).limit_denominator(1001)


def assemble_first_cut(
    input_video: str,
    output_video: str,
    keep_segments: List[Dict[str, float]],
    enhance_audio: bool = True,
    audio_preset: str = "voice_punchy",
    is_source_audio_enhanced: bool = False,
    progress_callback: Optional[Callable[[float, str, str], None]] = None,
    pre_mastered_wav: Optional[str] = None,
    sources: Optional[List[str]] = None,
    clip_offsets: Optional[List[float]] = None,
    encoder: Optional[Any] = None,
    clip_filters: Optional[List[Optional[str]]] = None,
    clip_lengths: Optional[List[float]] = None,
) -> Dict[str, Any]:
    """encoder: scriptcut.engine.encoders.Encoder from pick(); defaults to the HEVC chain.
    clip_filters: scriptcut.engine.framing.export_filters(), one per source. None keeps the recorded picture.
    clip_lengths: seconds each of several sources takes on the timeline."""
    def report_progress(pct: float, stage: str, detail: str):
        if progress_callback:
            try:
                progress_callback(float(pct), str(stage), str(detail))
            except Exception:
                pass

    in_p = Path(input_video).resolve()
    out_p = Path(output_video).resolve()
    out_p.parent.mkdir(parents=True, exist_ok=True)

    if (not in_p.exists() or "_proxy" in in_p.stem.lower()) and sources and len(sources) > 0 and Path(sources[0]).is_file():
        in_p = Path(sources[0]).resolve()

    if not in_p.exists():
        raise FileNotFoundError(f"Input video not found: {input_video}")
    if not keep_segments:
        raise ValueError("No keep segments provided")

    report_progress(2.0, "probing", "Analyzing video specifications and bitrate...")

    t0 = time.time()

    # Dynamically probe source video specs: resolution, fps, 10-bit color, and EXACT raw bitrate
    spec_src = Path(sources[0]).resolve() if sources and len(sources) > 1 and clip_offsets else in_p
    spec = _probe_source(spec_src)
    several = bool(sources and len(sources) > 1 and clip_offsets)
    if spec["codec_name"] == "unknown":
        raise ValueError("No camera video stream found. Upload or relink the matching video before exporting.")
    temp_dir = out_p.parent / f"tmp_{int(time.time() * 1000)}"
    temp_dir.mkdir(parents=True, exist_ok=True)
    src_pix = spec.get("pix_fmt", "yuv420p")
    is_10bit = "10" in src_pix or "p010" in src_pix
    enc_pix_fmt = "p010le" if is_10bit else "yuv420p"
    enc_profile = "main10" if is_10bit else "main"
    gop_size = str(int(round(spec.get("fps", 30.0)))) or "30"
    raw_bitrate = spec.get("bit_rate", 0)

    # Dynamic Raw Bitrate Matching (INV-014):
    # Never hardcode bitrate allocation. Checks the exact probed raw video bitrate and matches
    # it 1:1, allocating 25% peak ceiling so downstream edits in Claude / Instagram suffer zero loss.
    if encoder is None:
        from scriptcut.engine.encoders import pick
        encoder = pick(FFMPEG_BIN, "hevc")
    from scriptcut.engine.encoders import fallbacks, video_args

    def args_for(enc):
        return video_args(enc, bitrate=raw_bitrate if raw_bitrate > 0 else 0, ten_bit=is_10bit,
                          gop=int(gop_size))
    v_encoder_args = args_for(encoder)

    # Pre-master the continuous full-source audio ONCE before slicing (unless already enhanced)
    master_wav = None
    cleanup_master_wav = False
    if enhance_audio and not is_source_audio_enhanced:
        if pre_mastered_wav and Path(pre_mastered_wav).is_file():
            master_wav = Path(pre_mastered_wav).resolve()
            report_progress(15.0, "audio_mastering", "Using studio mastered audio. Preparing video cuts...")
        else:
            report_progress(5.0, "audio_mastering", f"Running studio audio DSP mastering ({audio_preset})...")
            master_wav = temp_dir / "mastered_source.wav"
            cleanup_master_wav = True
            if several:
                joined = temp_dir / "joined_source.wav"
                with tempfile.TemporaryDirectory(dir=temp_dir) as work:
                    join_source_audio(sources, joined, work, clip_lengths)
                master_source_audio(str(joined), str(master_wav), preset=audio_preset)
                joined.unlink(missing_ok=True)
            else:
                master_source_audio(str(in_p), str(master_wav), preset=audio_preset)
            report_progress(15.0, "audio_mastering", "Studio audio mastering complete. Preparing video cuts...")
    else:
        if several:  # in_p holds only the first clip's sound
            master_wav, cleanup_master_wav = temp_dir / "joined_source.wav", True
            with tempfile.TemporaryDirectory(dir=temp_dir) as work:
                join_source_audio(sources, master_wav, work, clip_lengths)
        report_progress(15.0, "audio_mastering", "Audio verified. Preparing video cuts...")

    # Snap every keep segment to the source's frame grid so each video piece has an exact
    # frame count and the audio is cut at exactly the same times (no drift between them).
    fps = float(spec.get("fps") or 30.0)
    segments = align_to_frames(keep_segments, fps)
    if not segments:
        raise ValueError("No keep segments are at least one frame long")

    def _map_segment_to_sources(s: float, e: float, n_frames: int) -> List[Tuple[Path, float, int, int]]:
        if not several:
            return [(in_p, s, n_frames, 0)]
        pieces_mapped = []
        rem_frames = n_frames
        cur_s = s
        while rem_frames > 0 and cur_s < e - 1e-4:
            c_idx = 0
            for k, off in enumerate(clip_offsets):
                if cur_s >= off - 1e-4:
                    c_idx = k
                else:
                    break
            c_off = clip_offsets[c_idx]
            c_end = clip_offsets[c_idx + 1] if c_idx + 1 < len(clip_offsets) else float("inf")
            c_src = Path(sources[c_idx]).resolve()
            sub_end = min(e, c_end)
            sub_dur = sub_end - cur_s
            sub_frames = int(round(sub_dur * fps))
            if sub_frames <= 0 and rem_frames > 0:
                sub_frames = rem_frames
            sub_frames = min(sub_frames, rem_frames)
            local_s = max(0.0, cur_s - c_off)
            pieces_mapped.append((c_src, local_s, sub_frames, c_idx))
            rem_frames -= sub_frames
            cur_s = sub_end
        return pieces_mapped

    # Constant frame rate per piece: VFR phone footage keeps the exact frame count / length.
    # The pieces are joined without re-encoding on the first piece's clock, so clips of different frame
    # rates (30 and 29.97) must share one exact rate and one clock, or the picture is stretched.
    rate_text, clock_args = f"{fps:.6f}", []
    if several:
        rate = exact_fps(fps)
        rate_text, ticks = f"{rate.numerator}/{rate.denominator}", rate.numerator
        while ticks < 10_000:
            ticks *= 2
        clock_args = ["-video_track_timescale", str(ticks)]

    total_segments = len(segments)
    chunk_files = []
    chunk_idx = 0

    for i, (s, e, n_frames) in enumerate(segments):
        mapped_pieces = _map_segment_to_sources(s, e, n_frames)
        cur_pct = 15.0 + (i / max(total_segments, 1)) * 67.0
        report_progress(round(cur_pct, 1), "slicing", f"Slicing clip {i+1} of {total_segments}...")
        for src_file, local_s, piece_frames, clip_no in mapped_pieces:
            shape = clip_filters[clip_no] if clip_filters else None
            chunk_path = temp_dir / f"chunk_{chunk_idx:04d}.mp4"
            chunk_files.append(chunk_path)
            chunk_idx += 1
            cmd = [
                FFMPEG_BIN, "-y", "-v", "error",
                "-ss", f"{local_s:.6f}",
                "-i", str(src_file),
                "-frames:v", str(piece_frames),
                "-map", "0:v:0", "-an",
                "-vf", f"fps={rate_text}," + (f"{shape}," if shape else "") + "setpts=PTS-STARTPTS",
                "-avoid_negative_ts", "make_zero",
                "__VIDEO_ARGS__",
                *clock_args,
                str(chunk_path)
            ]

            def run_piece(args):
                i = cmd.index("__VIDEO_ARGS__")
                subprocess.run(cmd[:i] + args + cmd[i + 1:], check=True, capture_output=True)
            try:
                run_piece(v_encoder_args)
            except subprocess.CalledProcessError:
                if chunk_idx != 1:  # the encoder already worked on an earlier piece: a real failure
                    raise
                # The chosen encoder refuses these settings: try the next encoders in the chain.
                for alt in fallbacks(FFMPEG_BIN, encoder.name, "hevc"):
                    try:
                        run_piece(args_for(alt))
                    except subprocess.CalledProcessError:
                        continue
                    encoder, v_encoder_args = alt, args_for(alt)
                    break
                else:
                    raise

    concat_list_path = temp_dir / "chunks.txt"
    with open(concat_list_path, "w", encoding="utf-8") as f:
        for cp in chunk_files:
            f.write(f"file '{cp.resolve().as_posix()}'\n")

    # One continuous audio render: every piece trimmed from the (mastered) source with the same
    # 3 ms anti-click fades, concatenated in the filter graph and encoded to AAC once.
    report_progress(84.0, "audio_mux", "Building continuous audio graph with anti-click micro-fades...")
    audio_src = master_wav if (master_wav and master_wav.exists()) else in_p
    audio_path = temp_dir / "audio.m4a"
    subprocess.run([
        FFMPEG_BIN, "-y", "-v", "error",
        "-i", str(audio_src),
        "-filter_complex", build_audio_graph(segments),
        "-map", "[aout]",
        "-c:a", "aac", "-b:a", "256k", "-ar", "48000", "-ac", "2",
        str(audio_path)
    ], check=True)

    report_progress(92.0, "final_mux", "Losslessly concatenating video clips and audio track...")
    cmd_concat = [
        FFMPEG_BIN, "-y", "-v", "error",
        "-f", "concat", "-safe", "0",
        "-i", str(concat_list_path),
        "-i", str(audio_path),
        "-map", "0:v:0", "-map", "1:a:0",
        "-c", "copy",
        *(["-tag:v", "hvc1"] if encoder.is_hevc else []),
        "-movflags", "+faststart",
        str(out_p)
    ]
    subprocess.run(cmd_concat, check=True)

    report_progress(98.0, "finalizing", "Finalizing container metadata and faststart...")

    # Cleanup temp intermediates
    for cp in chunk_files + [audio_path]:
        try: cp.unlink(missing_ok=True)
        except: pass
    if master_wav and cleanup_master_wav:
        try: master_wav.unlink(missing_ok=True)
        except: pass
    try: concat_list_path.unlink(missing_ok=True)
    except: pass
    try: temp_dir.rmdir()
    except: pass

    report_progress(100.0, "complete", "First Cut export finished successfully!")

    elapsed = round(time.time() - t0, 1)
    size_mb = round(out_p.stat().st_size / (1024 * 1024), 2)

    return {
        "output_path": str(out_p),
        "size_mb": size_mb,
        "elapsed_sec": elapsed,
        "clips_count": len(keep_segments),
        "audio_enhanced": enhance_audio,
        "audio_target_lufs": -10.5 if enhance_audio else None,
        "pix_fmt": enc_pix_fmt,
        "is_10bit": is_10bit,
        "source_bitrate": raw_bitrate,
        "source_bitrate_mbps": round(raw_bitrate / 1_000_000, 2),
        "encoder": encoder.name,
    }
