import os
import sys
import subprocess
import threading
import logging
from pathlib import Path
from typing import Optional, Dict, Any

from scriptcut.engine.runtime_paths import configure_local_engines
from scriptcut.engine.audio_mastering import FFMPEG_BIN

configure_local_engines()
logger = logging.getLogger("proxy_manager")

_ACTIVE_PROXY_LOCKS: Dict[str, threading.Lock] = {}
_ACTIVE_PROXY_THREADS: Dict[str, threading.Thread] = {}
_LOCK = threading.Lock()


def get_proxy_path(video_path: str) -> Path:
    """Return canonical path for the 360p preview proxy file."""
    src = Path(video_path).resolve()
    if "_proxy" in src.stem.lower() and src.is_file():
        return src
    # Save next to the source video if writable, otherwise in temp
    proxy_name = f"{src.stem}_proxy_360p.mp4"
    try:
        candidate = src.parent / proxy_name
        # Test writable
        if not candidate.exists():
            candidate.touch(exist_ok=True)
            candidate.unlink(missing_ok=True)
        return candidate
    except (OSError, PermissionError):
        from scriptcut.engine.runtime_paths import temp_dir
        return temp_dir() / proxy_name


def is_proxy_ready(video_path: str) -> bool:
    """Check if valid, fully-encoded proxy exists on disk."""
    proxy = get_proxy_path(video_path)
    if not proxy.is_file():
        return False
    try:
        # Must be at least 100 KB and not have an active encoding lock
        if proxy.stat().st_size < 100 * 1024:
            return False
        with _LOCK:
            return str(proxy) not in _ACTIVE_PROXY_THREADS
    except OSError:
        return False


def _probe_dimensions(video_path: str) -> tuple[int, int]:
    """Quick probe of video dimensions (width, height)."""
    ffprobe = "ffprobe"
    cmd = [
        ffprobe, "-v", "error",
        "-select_streams", "v:0",
        "-show_entries", "stream=width,height",
        "-of", "csv=s=x:p=0",
        video_path
    ]
    try:
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=True)
        parts = res.stdout.strip().split("x")
        if len(parts) == 2 and int(parts[0]) > 0 and int(parts[1]) > 0:
            return int(parts[0]), int(parts[1])
    except Exception:
        pass
    return 0, 0


def create_proxy(video_path: str) -> Optional[Path]:
    """
    Encode high-speed 360p H.264 proxy with short GOP (0.5s keyframes) for instant browser scrubbing.
    Uses pure CUDA NVDEC -> scale_cuda -> NVENC when available; falls back to ultrafast libx264.
    """
    src = Path(video_path).resolve()
    if not src.is_file():
        return None

    proxy_dst = get_proxy_path(str(src))
    if proxy_dst.is_file() and proxy_dst.stat().st_size > 100 * 1024:
        return proxy_dst

    dims = _probe_dimensions(str(src))
    if not dims or dims[0] <= 0 or dims[1] <= 0:
        return None
    w, h = dims

    temp_dst = proxy_dst.with_suffix(".encoding.tmp.mp4")
    temp_dst.unlink(missing_ok=True)

    is_vertical = h > w
    scale_w, scale_h = (360, 640) if is_vertical else (640, 360)

    # 1. Try pure CUDA hardware pipeline
    cuda_cmd = [
        FFMPEG_BIN, "-y",
        "-hwaccel", "cuda",
        "-hwaccel_output_format", "cuda",
        "-i", str(src),
        "-vf", f"scale_cuda={scale_w}:{scale_h}:format=nv12",
        "-c:v", "h264_nvenc", "-preset", "p1", "-b:v", "700k", "-maxrate", "1000k", "-g", "15",
        "-c:a", "aac", "-b:a", "128k",
        "-movflags", "+faststart",
        str(temp_dst)
    ]

    try:
        res = subprocess.run(cuda_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        if res.returncode == 0 and temp_dst.is_file() and temp_dst.stat().st_size > 100 * 1024:
            temp_dst.replace(proxy_dst)
            logger.info("Successfully generated 360p CUDA proxy: %s", proxy_dst)
            return proxy_dst
        else:
            logger.warning("CUDA proxy generation failed (%s), falling back to CPU", res.stderr[-200:])
    except Exception as e:
        logger.warning("CUDA proxy exception: %s, falling back to CPU", e)

    # 2. CPU fallback with ultrafast preset
    temp_dst.unlink(missing_ok=True)
    cpu_cmd = [
        FFMPEG_BIN, "-y",
        "-i", str(src),
        "-vf", f"scale={scale_w}:{scale_h}:force_original_aspect_ratio=decrease,pad={scale_w}:{scale_h}:(ow-iw)/2:(oh-ih)/2,format=yuv420p",
        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "28", "-g", "15",
        "-c:a", "aac", "-b:a", "128k",
        "-movflags", "+faststart",
        str(temp_dst)
    ]

    try:
        res = subprocess.run(cpu_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        if res.returncode == 0 and temp_dst.is_file() and temp_dst.stat().st_size > 100 * 1024:
            temp_dst.replace(proxy_dst)
            logger.info("Successfully generated 360p CPU proxy: %s", proxy_dst)
            return proxy_dst
    except Exception as e:
        logger.error("CPU proxy generation failed: %s", e)
    finally:
        temp_dst.unlink(missing_ok=True)

    return None


def ensure_proxy_background(video_path: str) -> None:
    """Launch proxy creation in background thread if not already running or existing."""
    src = str(Path(video_path).resolve())
    proxy = get_proxy_path(src)
    if proxy.is_file() and proxy.stat().st_size > 100 * 1024:
        return

    with _LOCK:
        if src in _ACTIVE_PROXY_THREADS and _ACTIVE_PROXY_THREADS[src].is_alive():
            return

        def _worker():
            try:
                create_proxy(src)
            finally:
                with _LOCK:
                    _ACTIVE_PROXY_THREADS.pop(src, None)

        t = threading.Thread(target=_worker, name=f"proxy-worker-{Path(src).stem}", daemon=True)
        _ACTIVE_PROXY_THREADS[src] = t
        t.start()
