"""
Wave - Siug AI Vocal Stem Separator Service
Inbuilt pure-NumPy + ONNX Runtime + FFmpeg vocal/instrumental separator powered by
UVR-MDX-NET-Inst_HQ_4.onnx with hardware acceleration (Apple CoreML / CPU),
two-stage progressive preview + full separation, universal source resolution,
and LRU-bounded disk caching.
"""

import asyncio
import hashlib
import json
import logging
import os
import shutil
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, Optional, Tuple

import numpy as np
import onnxruntime as ort

from app.database import database
from app.services.http_client import get_stream_client
from app.services.lossless_provider_service import is_provider_track_id, resolve_provider_stream
from app.services.stream_service import get_cached_stream_info
from app.services.youtube_service import search_youtube
from app.utils.security import validate_public_http_url

logger = logging.getLogger(__name__)

ROOT_DIR = Path(__file__).resolve().parent.parent.parent
MODELS_DIR = ROOT_DIR / "models" / "siug"
CACHE_DIR = ROOT_DIR / ".cache" / "siug"
UPLOADS_DIR = CACHE_DIR / "_uploads"

MODEL_FILENAME = "UVR-MDX-NET-Inst_HQ_4.onnx"
MODEL_URL = (
    "https://github.com/TRvlvr/model_repo/releases/download/"
    "all_public_uvr_models/UVR-MDX-NET-Inst_HQ_4.onnx"
)

# Exact UVR MDX-Net parameters for UVR-MDX-NET-Inst_HQ_4.onnx (tail MD5 0f2a6bc5b49d87d64728ee40e23bceb1)
SAMPLE_RATE = 44100
N_FFT = 5120
HOP_LENGTH = 1024
DIM_F = 2560
SEGMENT_SIZE = 256
COMPENSATE = 1.019
OVERLAP = 0.05
TRIM = N_FFT // 2
CHUNK_SIZE = HOP_LENGTH * (SEGMENT_SIZE - 1)  # 261,120 samples
GEN_SIZE = CHUNK_SIZE - 2 * TRIM              # 256,000 samples (~5.805s)

PREVIEW_MIN_DURATION_SEC = 55.0
PREVIEW_WINDOW_SEC = 36.0
MAX_CACHE_BYTES = 1_500_000_000  # 1.5 GB disk cache cap
MAX_UPLOAD_BYTES = 80 * 1024 * 1024  # 80 MB local audio upload cap

_onnx_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="siug_onnx")
_session_lock = threading.Lock()
_ort_session: Optional[ort.InferenceSession] = None
_model_download_lock = asyncio.Lock()

_HANN_WINDOW = np.hanning(N_FFT + 1)[:-1].astype(np.float32)
_HANN_WINDOW_SQ = _HANN_WINDOW * _HANN_WINDOW


@dataclass
class SiugJob:
    """Tracks the progressive separation lifecycle for one track key."""
    track_key: str
    track_id: str
    status: str = "queued"      # queued | processing | ready | error
    phase: str = "queued"       # queued | downloading | separating | preview | ready | error
    progress: int = 0
    duration: float = 0.0
    preview_start: float = 0.0
    preview_end: float = 0.0
    model: str = "UVR-MDX-NET-Inst_HQ_4"
    error: str = ""
    updated_at: float = field(default_factory=time.time)
    task: Optional[asyncio.Task] = None


_jobs: Dict[str, SiugJob] = {}
_jobs_lock = asyncio.Lock()


def _get_ffmpeg_exe() -> str:
    """Locate ffmpeg binary (system PATH or bundled imageio-ffmpeg)."""
    found = shutil.which("ffmpeg")
    if found:
        return found
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception as exc:
        raise RuntimeError("FFmpeg binary not available for Siug audio processing") from exc


def _safe_cache_key(raw_key: str) -> str:
    """Produce a filesystem-safe directory name for a track key."""
    cleaned = "".join(c if (c.isalnum() or c in "-_") else "_" for c in str(raw_key or ""))
    if not cleaned or len(cleaned) > 80:
        cleaned = hashlib.sha256(str(raw_key).encode("utf-8")).hexdigest()[:32]
    return cleaned


def _track_cache_dir(track_key: str) -> Path:
    return CACHE_DIR / _safe_cache_key(track_key)


def _touch_dir(path: Path) -> None:
    try:
        os.utime(path, None)
    except Exception:
        pass


def _prune_cache_if_needed() -> None:
    """Evict least-recently-used stem cache directories when disk usage exceeds MAX_CACHE_BYTES."""
    if not CACHE_DIR.exists():
        return
    entries = []
    total_size = 0
    for item in CACHE_DIR.iterdir():
        if not item.is_dir() or item.name == "_uploads":
            continue
        dir_size = 0
        latest_mtime = item.stat().st_mtime
        for f in item.rglob("*"):
            if f.is_file():
                st = f.stat()
                dir_size += st.st_size
                if st.st_mtime > latest_mtime:
                    latest_mtime = st.st_mtime
        total_size += dir_size
        entries.append((latest_mtime, dir_size, item))

    if total_size <= MAX_CACHE_BYTES:
        return

    entries.sort(key=lambda x: x[0])
    for _, dir_size, item in entries:
        if total_size <= MAX_CACHE_BYTES * 0.8:
            break
        try:
            shutil.rmtree(item, ignore_errors=True)
            total_size -= dir_size
            logger.info(f"🧹 Evicted old Siug cache entry {item.name} ({dir_size // 1048576} MB)")
        except Exception:
            pass


async def _ensure_model_present() -> Path:
    """Ensure the UVR MDX-Net ONNX model exists locally, downloading once from GitHub if needed."""
    MODELS_DIR.mkdir(parents=True, exist_ok=True)
    model_path = MODELS_DIR / MODEL_FILENAME
    if model_path.exists() and model_path.stat().st_size > 10_000_000:
        return model_path

    async with _model_download_lock:
        if model_path.exists() and model_path.stat().st_size > 10_000_000:
            return model_path
        tmp_path = MODELS_DIR / f"{MODEL_FILENAME}.downloading"
        logger.info("⬇️ Downloading UVR-MDX-NET-Inst_HQ_4.onnx for Siug AI vocal separation...")
        client = get_stream_client()
        async with client.stream("GET", MODEL_URL, timeout=180.0) as resp:
            if resp.status_code >= 400:
                raise RuntimeError(f"Failed to download Siug AI model (HTTP {resp.status_code})")
            with open(tmp_path, "wb") as fh:
                async for chunk in resp.aiter_bytes(chunk_size=524288):
                    fh.write(chunk)
        os.replace(tmp_path, model_path)
        logger.info("✅ Downloaded UVR-MDX-NET-Inst_HQ_4.onnx")
        return model_path


def _get_onnx_session(model_path: Path) -> ort.InferenceSession:
    """Return a singleton ONNX Runtime session configured for CoreML/CPU with batch_size=1."""
    global _ort_session
    if _ort_session is not None:
        return _ort_session
    with _session_lock:
        if _ort_session is not None:
            return _ort_session
        avail = ort.get_available_providers()
        providers = []
        if "CoreMLExecutionProvider" in avail:
            providers.append("CoreMLExecutionProvider")
        providers.append("CPUExecutionProvider")

        sess_opts = ort.SessionOptions()
        sess_opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        sess_opts.intra_op_num_threads = min(8, os.cpu_count() or 4)
        sess_opts.inter_op_num_threads = 1

        try:
            _ort_session = ort.InferenceSession(str(model_path), sess_options=sess_opts, providers=providers)
        except Exception as exc:
            logger.warning(f"CoreML ONNX init fallback to CPU: {exc}")
            _ort_session = ort.InferenceSession(
                str(model_path), sess_options=sess_opts, providers=["CPUExecutionProvider"]
            )
        logger.info(f"🧠 Siug MDX-Net session ready with providers: {_ort_session.get_providers()}")
        return _ort_session


def _mdx_separate_array(
    mix: np.ndarray,
    sess: ort.InferenceSession,
    progress_cb: Optional[Callable[[int], None]] = None,
) -> Tuple[np.ndarray, np.ndarray]:
    """
    Separate a (2, N) float32 stereo waveform @ 44.1kHz into (instrumental, vocals)
    using pure-NumPy centered STFT/ISTFT and UVR MDX-Net ONNX inference (batch_size=1).
    """
    if mix.ndim != 2 or mix.shape[0] != 2 or mix.shape[1] == 0:
        raise ValueError("Input audio must be non-empty stereo (2, N) float32 array")

    inp_name = sess.get_inputs()[0].name
    peak = float(np.abs(mix).max())
    if peak < 1e-7:
        zeros = np.zeros_like(mix, dtype=np.float32)
        return zeros, zeros.copy()

    norm_mix = (mix / peak).astype(np.float32, copy=False)
    n_samples = norm_mix.shape[1]
    pad_end = GEN_SIZE + TRIM - (n_samples % GEN_SIZE)
    mixture = np.concatenate(
        [np.zeros((2, TRIM), dtype=np.float32), norm_mix, np.zeros((2, pad_end), dtype=np.float32)],
        axis=1,
    )

    step = int((1.0 - OVERLAP) * CHUNK_SIZE)
    result = np.zeros((2, mixture.shape[1]), dtype=np.float32)
    divider = np.zeros(mixture.shape[1], dtype=np.float32)
    pad_c = N_FFT // 2

    starts = list(range(0, mixture.shape[1], step))
    total_chunks = max(1, len(starts))

    for idx, start in enumerate(starts):
        end = min(start + CHUNK_SIZE, mixture.shape[1])
        actual = end - start
        part = mixture[:, start:end]
        if actual < CHUNK_SIZE:
            part = np.concatenate([part, np.zeros((2, CHUNK_SIZE - actual), dtype=np.float32)], axis=1)

        xp = np.pad(part, ((0, 0), (pad_c, pad_c)), mode="reflect")
        n_frames = 1 + (xp.shape[1] - N_FFT) // HOP_LENGTH
        strides = (xp.strides[0], xp.strides[1] * HOP_LENGTH, xp.strides[1])
        frames = np.lib.stride_tricks.as_strided(xp, shape=(2, n_frames, N_FFT), strides=strides)
        spec = np.fft.rfft(frames * _HANN_WINDOW, axis=-1)

        spec_f = spec[:, :, :DIM_F].transpose(0, 2, 1).copy()
        spec_f[:, :3, :] = 0
        onnx_in = np.stack([spec_f.real, spec_f.imag], axis=1).reshape(1, 4, DIM_F, n_frames).astype(np.float32)

        pred = sess.run(None, {inp_name: onnx_in})[0][0]
        pred_ri = pred.reshape(2, 2, DIM_F, n_frames)
        pred_c = pred_ri[:, 0] + 1j * pred_ri[:, 1]

        full_c = np.zeros((2, N_FFT // 2 + 1, n_frames), dtype=np.complex64)
        full_c[:, :DIM_F, :] = pred_c
        if DIM_F < N_FFT // 2 + 1:
            full_c[:, DIM_F:, :] = spec[:, :, DIM_F:].transpose(0, 2, 1)

        inv_frames = np.fft.irfft(full_c.transpose(0, 2, 1), n=N_FFT, axis=-1).astype(np.float32) * _HANN_WINDOW
        out_buf = np.zeros((2, xp.shape[1]), dtype=np.float32)
        wsum = np.zeros(xp.shape[1], dtype=np.float32)
        for fi in range(n_frames):
            si = fi * HOP_LENGTH
            out_buf[:, si : si + N_FFT] += inv_frames[:, fi, :]
            wsum[si : si + N_FFT] += _HANN_WINDOW_SQ

        tar = out_buf[:, pad_c : pad_c + CHUNK_SIZE] / np.maximum(wsum[pad_c : pad_c + CHUNK_SIZE], 1e-8)

        w_chunk = np.hanning(actual).astype(np.float32)
        result[:, start:end] += tar[:, :actual] * w_chunk
        divider[start:end] += w_chunk

        if progress_cb is not None:
            progress_cb(int(((idx + 1) * 100) / total_chunks))

    inst = (result / np.maximum(divider, 1e-8))[:, TRIM : TRIM + n_samples] * peak * COMPENSATE
    inst = np.clip(inst, -1.0, 1.0).astype(np.float32, copy=False)
    vocals = np.clip(mix - inst, -1.0, 1.0).astype(np.float32, copy=False)
    return inst, vocals


def _decode_audio_to_stereo_f32(input_path: Path) -> np.ndarray:
    """Decode any audio container into (2, N) float32 PCM @ 44.1kHz using FFmpeg."""
    ffmpeg = _get_ffmpeg_exe()
    cmd = [
        ffmpeg,
        "-y",
        "-i",
        str(input_path),
        "-vn",
        "-f",
        "f32le",
        "-acodec",
        "pcm_f32le",
        "-ac",
        "2",
        "-ar",
        str(SAMPLE_RATE),
        "pipe:1",
    ]
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
    if proc.returncode != 0 or not proc.stdout:
        err_tail = proc.stderr.decode("utf-8", "ignore")[-300:]
        raise RuntimeError(f"FFmpeg audio decode failed: {err_tail}")
    pcm = np.frombuffer(proc.stdout, dtype=np.float32)
    usable = (len(pcm) // 2) * 2
    if usable == 0:
        raise RuntimeError("Decoded audio stream is empty")
    return pcm[:usable].reshape(-1, 2).T.copy()


def _encode_stem_m4a(stereo_f32: np.ndarray, output_path: Path) -> None:
    """Encode (2, N) float32 stereo PCM to faststart 192kbps AAC .m4a atomically."""
    ffmpeg = _get_ffmpeg_exe()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = output_path.with_suffix(".tmp.m4a")
    interleaved = np.clip(stereo_f32.T, -1.0, 1.0).astype(np.float32, copy=False).tobytes()
    cmd = [
        ffmpeg,
        "-y",
        "-f",
        "f32le",
        "-ac",
        "2",
        "-ar",
        str(SAMPLE_RATE),
        "-i",
        "pipe:0",
        "-c:a",
        "aac",
        "-b:a",
        "192k",
        "-movflags",
        "+faststart",
        str(tmp_path),
    ]
    proc = subprocess.run(cmd, input=interleaved, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=False)
    if proc.returncode != 0 or not tmp_path.exists():
        err_tail = proc.stderr.decode("utf-8", "ignore")[-300:]
        raise RuntimeError(f"FFmpeg stem encode failed: {err_tail}")
    os.replace(tmp_path, output_path)


def _looks_like_text_manifest_or_html(path: Path) -> bool:
    """Reject HLS .m3u8 playlists or HTML error pages masquerading as audio files."""
    try:
        head = path.read_bytes()[:256].lstrip().lower()
        return head.startswith(b"#extm3u") or head.startswith(b"<!doctype") or head.startswith(b"<html")
    except Exception:
        return True


async def _download_url_to_file(
    url: str,
    dest_path: Path,
    headers: Optional[dict] = None,
) -> None:
    """Download an upstream audio stream using the shared pooled HTTP client with 256KB bounded Range fallback."""
    url = validate_public_http_url(url)
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dest_path.with_suffix(".dl.tmp")
    safe_extra = {
        k: v for k, v in (headers or {}).items()
        if k.lower() not in ("host", "range", "accept-encoding", "content-length")
    }
    req_headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Accept": "*/*",
        "Accept-Encoding": "identity",
        **safe_extra,
    }

    client = get_stream_client()
    async with client.stream("GET", url, headers={**req_headers, "Range": "bytes=0-"}) as resp:
        if resp.status_code in (200, 206):
            with open(tmp_path, "wb") as fh:
                async for chunk in resp.aiter_bytes(chunk_size=262144):
                    fh.write(chunk)
            if tmp_path.exists() and tmp_path.stat().st_size > 1024 and not _looks_like_text_manifest_or_html(tmp_path):
                os.replace(tmp_path, dest_path)
                return

    # Bounded 256KB chunked Range fallback (handles upstream hosts that cap single Range length)
    chunk_len = 262144
    offset = 0
    total_bytes: Optional[int] = None
    with open(tmp_path, "wb") as fh:
        while total_bytes is None or offset < total_bytes:
            end = offset + chunk_len - 1
            if total_bytes is not None:
                end = min(end, total_bytes - 1)
            r = await client.get(url, headers={**req_headers, "Range": f"bytes={offset}-{end}"})
            if r.status_code not in (200, 206) or not r.content:
                raise RuntimeError(f"Upstream audio fetch failed (HTTP {r.status_code})")
            fh.write(r.content)
            cr = r.headers.get("content-range", "")
            if "/" in cr:
                try:
                    total_bytes = int(cr.split("/")[-1])
                except ValueError:
                    pass
            offset += len(r.content)
            if r.status_code == 200 or len(r.content) < chunk_len:
                break

    if not tmp_path.exists() or tmp_path.stat().st_size <= 1024 or _looks_like_text_manifest_or_html(tmp_path):
        raise RuntimeError("Downloaded audio stream was empty or invalid")
    os.replace(tmp_path, dest_path)


def _ytdlp_download_audio_sync(video_id: str, dest_path: Path) -> bool:
    """Direct yt-dlp audio download fallback when CDN Range proxy returns HTTP 403."""
    import yt_dlp
    from app.services.youtube_service import get_stream_opts

    dest_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_out = dest_path.with_suffix(".ytdlp")
    if tmp_out.exists():
        try:
            tmp_out.unlink()
        except Exception:
            pass
    opts = get_stream_opts("auto")
    opts.update({
        "skip_download": False,
        "outtmpl": str(tmp_out),
        "nopart": True,
        "overwrites": True,
        "noprogress": True,
    })
    url = f"https://www.youtube.com/watch?v={video_id}"
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            ydl.download([url])
        if tmp_out.exists() and tmp_out.stat().st_size > 1024 and not _looks_like_text_manifest_or_html(tmp_out):
            os.replace(tmp_out, dest_path)
            return True
    except Exception as exc:
        logger.debug(f"Siug yt-dlp direct download fallback failed for {video_id}: {exc}")
    finally:
        if tmp_out.exists():
            try:
                tmp_out.unlink()
            except Exception:
                pass
    return False


async def _resolve_and_download_source(
    track_id: str,
    title: str = "",
    artist: str = "",
    user: Optional[dict] = None,
    dest_path: Path = Path(),
) -> None:
    """Resolve any Wave track source (YouTube, Lossless Provider, Extracted, Apple Music fallback, Upload) to a local file."""
    if track_id.startswith("upload_"):
        upload_file = UPLOADS_DIR / f"{_safe_cache_key(track_id)}.audio"
        if not upload_file.exists():
            raise RuntimeError("Uploaded local audio file not found; please re-upload")
        shutil.copyfile(upload_file, dest_path)
        return

    db = database.db
    if is_provider_track_id(track_id):
        prov = await resolve_provider_stream(db=db, track_id=track_id, user=user, supports_alac=False)
        await _download_url_to_file(prov["url"], dest_path, headers=prov.get("headers") or {})
        return

    if track_id.startswith("ext_"):
        if db is None:
            raise RuntimeError("Database unavailable for extracted track lookup")
        cached = await db.stream_cache.find_one({"_id": track_id})
        if not cached or not cached.get("stream_url"):
            raise RuntimeError("Extracted audio stream expired or not found")
        await _download_url_to_file(cached["stream_url"], dest_path)
        return

    resolved_video_id = track_id
    if track_id.startswith("am_"):
        query = f"{title} {artist}".strip()
        if not query:
            raise RuntimeError("Track title/artist required to separate Apple Music track")
        matches = await search_youtube(query, max_results=3, filter_mode="song")
        if not matches:
            raise RuntimeError("Could not resolve playable audio source for Apple Music track")
        resolved_video_id = matches[0]["video_id"]

    last_err: Optional[Exception] = None
    for codec_try, force in (("opus", False), ("aac", False), ("auto", True)):
        try:
            info = await get_cached_stream_info(resolved_video_id, force_refresh=force, codec=codec_try)
            if not info or not info.get("url"):
                continue
            await _download_url_to_file(info["url"], dest_path, headers=info.get("http_headers") or {})
            return
        except Exception as exc:
            last_err = exc

    # Final fallback: yt-dlp direct downloader (handles SABR/fragmented or 403 proxy streams)
    loop = asyncio.get_running_loop()
    ok = await loop.run_in_executor(_onnx_executor, _ytdlp_download_audio_sync, resolved_video_id, dest_path)
    if ok:
        return
    if last_err is not None:
        raise last_err
    raise RuntimeError(f"Could not extract audio stream for {resolved_video_id}")


def _job_to_dict(job: SiugJob) -> dict:
    """Serialize SiugJob into a lean JSON status payload."""
    base = f"/api/siug/stem/{job.track_id}"
    has_preview = (_track_cache_dir(job.track_key) / "preview_inst.m4a").exists() and (
        _track_cache_dir(job.track_key) / "preview_vocals.m4a"
    ).exists()
    has_full = (_track_cache_dir(job.track_key) / "inst.m4a").exists() and (
        _track_cache_dir(job.track_key) / "vocals.m4a"
    ).exists()

    return {
        "track_id": job.track_id,
        "status": job.status,
        "phase": job.phase,
        "progress": job.progress,
        "duration": round(job.duration, 2),
        "preview_start": round(job.preview_start, 2),
        "preview_end": round(job.preview_end, 2),
        "model": job.model,
        "error": job.error or None,
        "inst_url": f"{base}/inst" if has_full else None,
        "vocals_url": f"{base}/vocals" if has_full else None,
        "preview_inst_url": f"{base}/preview_inst" if has_preview else None,
        "preview_vocals_url": f"{base}/preview_vocals" if has_preview else None,
    }


def get_cached_stem_path(track_id: str, stem_type: str) -> Optional[Path]:
    """Return path to a cached stem .m4a file if it exists on disk."""
    valid_map = {
        "inst": "inst.m4a",
        "vocals": "vocals.m4a",
        "preview_inst": "preview_inst.m4a",
        "preview_vocals": "preview_vocals.m4a",
    }
    fname = valid_map.get(stem_type)
    if not fname:
        return None
    cache_dir = _track_cache_dir(track_id)
    target = cache_dir / fname
    if target.exists() and target.stat().st_size > 0:
        _touch_dir(cache_dir)
        return target
    return None


async def _run_separation_job(
    job: SiugJob,
    title: str = "",
    artist: str = "",
    start_sec: float = 0.0,
    user: Optional[dict] = None,
) -> None:
    """Execute download -> decode -> optional fast preview -> full MDX-Net separation -> disk cache."""
    cache_dir = _track_cache_dir(job.track_key)
    cache_dir.mkdir(parents=True, exist_ok=True)
    src_file = cache_dir / "source.audio"

    try:
        job.status = "processing"
        job.phase = "downloading"
        job.progress = 5
        job.updated_at = time.time()

        model_path = await _ensure_model_present()
        await _resolve_and_download_source(
            track_id=job.track_id,
            title=title,
            artist=artist,
            user=user,
            dest_path=src_file,
        )

        job.phase = "separating"
        job.progress = 12
        job.updated_at = time.time()

        loop = asyncio.get_running_loop()

        def _worker():
            mix = _decode_audio_to_stereo_f32(src_file)
            dur = mix.shape[1] / float(SAMPLE_RATE)
            job.duration = dur
            sess = _get_onnx_session(model_path)

            # Stage 1: Fast preview window (~36s around current playback position) for long songs
            if dur > PREVIEW_MIN_DURATION_SEC:
                p_start = max(0.0, min(max(0.0, dur - PREVIEW_WINDOW_SEC), float(start_sec) - 2.0))
                p_end = min(dur, p_start + PREVIEW_WINDOW_SEC)
                s_idx = int(p_start * SAMPLE_RATE)
                e_idx = int(p_end * SAMPLE_RATE)
                preview_mix = mix[:, s_idx:e_idx]
                if preview_mix.shape[1] > SAMPLE_RATE * 4:
                    def _preview_prog(pct: int):
                        job.progress = 12 + int(pct * 0.25)
                        job.updated_at = time.time()

                    p_inst, p_voc = _mdx_separate_array(preview_mix, sess, progress_cb=_preview_prog)
                    _encode_stem_m4a(p_inst, cache_dir / "preview_inst.m4a")
                    _encode_stem_m4a(p_voc, cache_dir / "preview_vocals.m4a")
                    job.preview_start = p_start
                    job.preview_end = p_end
                    job.phase = "preview"
                    job.progress = 38
                    job.updated_at = time.time()

            # Stage 2: Full-track studio separation
            base_prog = 38 if job.phase == "preview" else 15
            span_prog = 97 - base_prog

            def _full_prog(pct: int):
                job.progress = base_prog + int((pct / 100.0) * span_prog)
                job.updated_at = time.time()

            inst, vocals = _mdx_separate_array(mix, sess, progress_cb=_full_prog)
            _encode_stem_m4a(inst, cache_dir / "inst.m4a")
            _encode_stem_m4a(vocals, cache_dir / "vocals.m4a")

            # Write metadata marker & prune cache
            meta = {
                "track_id": job.track_id,
                "duration": dur,
                "model": job.model,
                "created_at": time.time(),
            }
            (cache_dir / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
            _prune_cache_if_needed()

        await loop.run_in_executor(_onnx_executor, _worker)

        job.status = "ready"
        job.phase = "ready"
        job.progress = 100
        job.updated_at = time.time()
        logger.info(f"🎤 Siug AI stems ready for {job.track_id} ({job.duration:.1f}s)")

    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.error(f"Siug AI separation failed for {job.track_id}: {exc}")
        job.status = "error"
        job.phase = "error"
        job.error = str(exc)
        job.updated_at = time.time()
    finally:
        try:
            if src_file.exists():
                src_file.unlink()
        except Exception:
            pass


async def prepare_siug_stems(
    track_id: str,
    title: str = "",
    artist: str = "",
    start_sec: float = 0.0,
    user: Optional[dict] = None,
) -> dict:
    """
    Start or return cached/in-flight Siug AI separation status for a track.
    Singleflight per track_id guarantees zero duplicate ONNX runs.
    """
    cache_dir = _track_cache_dir(track_id)
    inst_path = cache_dir / "inst.m4a"
    vocals_path = cache_dir / "vocals.m4a"
    if inst_path.exists() and vocals_path.exists() and inst_path.stat().st_size > 0:
        _touch_dir(cache_dir)
        dur = 0.0
        meta_path = cache_dir / "meta.json"
        if meta_path.exists():
            try:
                dur = float(json.loads(meta_path.read_text(encoding="utf-8")).get("duration") or 0.0)
            except Exception:
                dur = 0.0
        job = SiugJob(
            track_key=track_id,
            track_id=track_id,
            status="ready",
            phase="ready",
            progress=100,
            duration=dur,
        )
        return _job_to_dict(job)

    async with _jobs_lock:
        existing = _jobs.get(track_id)
        if existing is not None:
            if existing.task is not None and not existing.task.done():
                return _job_to_dict(existing)
            if existing.status == "ready":
                return _job_to_dict(existing)

        job = SiugJob(track_key=track_id, track_id=track_id)
        _jobs[track_id] = job
        job.task = asyncio.create_task(
            _run_separation_job(job, title=title, artist=artist, start_sec=start_sec, user=user)
        )
        return _job_to_dict(job)


async def get_siug_status(track_id: str) -> dict:
    """Return current Siug AI separation status (checking disk cache and active jobs)."""
    cache_dir = _track_cache_dir(track_id)
    inst_path = cache_dir / "inst.m4a"
    vocals_path = cache_dir / "vocals.m4a"
    if inst_path.exists() and vocals_path.exists() and inst_path.stat().st_size > 0:
        _touch_dir(cache_dir)
        dur = 0.0
        meta_path = cache_dir / "meta.json"
        if meta_path.exists():
            try:
                dur = float(json.loads(meta_path.read_text(encoding="utf-8")).get("duration") or 0.0)
            except Exception:
                dur = 0.0
        return _job_to_dict(
            SiugJob(track_key=track_id, track_id=track_id, status="ready", phase="ready", progress=100, duration=dur)
        )

    async with _jobs_lock:
        job = _jobs.get(track_id)
        if job is not None:
            return _job_to_dict(job)

    return {
        "track_id": track_id,
        "status": "idle",
        "phase": "idle",
        "progress": 0,
        "duration": 0.0,
        "preview_start": 0.0,
        "preview_end": 0.0,
        "model": "UVR-MDX-NET-Inst_HQ_4",
        "error": None,
        "inst_url": None,
        "vocals_url": None,
        "preview_inst_url": None,
        "preview_vocals_url": None,
    }


async def save_uploaded_audio_for_siug(raw_bytes: bytes) -> str:
    """Persist a local uploaded audio file keyed by content SHA-256 and return its upload_* track_id."""
    if not raw_bytes or len(raw_bytes) > MAX_UPLOAD_BYTES:
        raise ValueError("Uploaded audio must be non-empty and under 80 MB")
    digest = hashlib.sha256(raw_bytes).hexdigest()[:16]
    upload_id = f"upload_{digest}"
    UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
    dest = UPLOADS_DIR / f"{upload_id}.audio"
    if not dest.exists():
        dest.write_bytes(raw_bytes)
    return upload_id
