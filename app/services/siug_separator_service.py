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
import tempfile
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
_download_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="siug_dl")
_session_lock = threading.Lock()
_ort_session: Optional[ort.InferenceSession] = None
_model_download_lock = asyncio.Lock()

LOW_RAM_THRESHOLD_MB = 1800.0
SPECTRAL_N_FFT = 4096
SPECTRAL_HOP = 1024
_SPECTRAL_WIN = np.hanning(SPECTRAL_N_FFT + 1)[:-1].astype(np.float32)
_SPECTRAL_WIN_SQ = _SPECTRAL_WIN * _SPECTRAL_WIN
_SPECTRAL_FREQS = np.fft.rfftfreq(SPECTRAL_N_FFT, 1.0 / SAMPLE_RATE).astype(np.float32)
_SPECTRAL_BAND_WEIGHT = (
    np.clip((_SPECTRAL_FREQS - 120.0) / 80.0, 0.0, 1.0)
    * np.clip((9000.0 - _SPECTRAL_FREQS) / 2200.0, 0.0, 1.0)
).astype(np.float32)
_SPECTRAL_MONO_WEIGHT = (
    np.exp(-0.5 * ((np.log2(np.maximum(_SPECTRAL_FREQS, 40.0) / 1150.0)) / 1.35) ** 2).astype(np.float32)
    * 0.72
)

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


def _ensure_writable_dir(primary: Path, fallback_subpath: str) -> Path:
    """Ensure a directory is writable, falling back to /tmp/wave_siug when container root is read-only."""
    for candidate in (primary, Path(tempfile.gettempdir()) / "wave_siug" / fallback_subpath):
        try:
            candidate.mkdir(parents=True, exist_ok=True)
            probe = candidate / f".write_probe_{os.getpid()}"
            probe.write_bytes(b"ok")
            probe.unlink(missing_ok=True)
            return candidate
        except Exception:
            continue
    return primary


def _get_writable_cache_root() -> Path:
    return _ensure_writable_dir(CACHE_DIR, "cache")


def _get_writable_models_dir() -> Path:
    return _ensure_writable_dir(MODELS_DIR, "models")


def _get_writable_uploads_dir() -> Path:
    return _ensure_writable_dir(UPLOADS_DIR, "uploads")


def _track_cache_dir(track_key: str) -> Path:
    safe_key = _safe_cache_key(track_key)
    primary = CACHE_DIR / safe_key
    if primary.exists():
        return primary
    fallback = Path(tempfile.gettempdir()) / "wave_siug" / "cache" / safe_key
    if fallback.exists():
        return fallback
    return _get_writable_cache_root() / safe_key


def _get_container_ram_limit_mb() -> float:
    """Detect effective container/system RAM ceiling in MB (cgroup v2, cgroup v1, or /proc/meminfo)."""
    limits = []
    for cg_path in ("/sys/fs/cgroup/memory.max", "/sys/fs/cgroup/memory/memory.limit_in_bytes"):
        try:
            raw = Path(cg_path).read_text(encoding="utf-8").strip()
            if raw.isdigit():
                val = int(raw)
                # Ignore kernel "unlimited" sentinel values (>= ~1 TiB)
                if 1024 * 1024 < val < (1 << 40):
                    limits.append(val / (1024.0 * 1024.0))
        except Exception:
            pass
    try:
        for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            if line.startswith("MemTotal:"):
                kb = int(line.split()[1])
                limits.append(kb / 1024.0)
                break
    except Exception:
        pass
    if limits:
        return min(limits)
    try:
        pages = os.sysconf("SC_PHYS_PAGES")
        page_sz = os.sysconf("SC_PAGE_SIZE")
        if pages > 0 and page_sz > 0:
            return (pages * page_sz) / (1024.0 * 1024.0)
    except Exception:
        pass
    return 8192.0


def _select_siug_engine() -> str:
    """Choose 'onnx' on high-RAM hosts (>=1.8 GB) or 'spectral' on low-RAM cloud containers (512 MB)."""
    override = (os.environ.get("SIUG_ENGINE") or "auto").strip().lower()
    if override in ("onnx", "spectral"):
        return override
    if _get_container_ram_limit_mb() < LOW_RAM_THRESHOLD_MB:
        return "spectral"
    return "onnx"


def _touch_dir(path: Path) -> None:
    try:
        os.utime(path, None)
    except Exception:
        pass


def _prune_cache_if_needed() -> None:
    """Evict least-recently-used stem cache directories when disk usage exceeds MAX_CACHE_BYTES."""
    cache_root = _get_writable_cache_root()
    if not cache_root.exists():
        return
    entries = []
    total_size = 0
    for item in cache_root.iterdir():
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
    models_dir = _get_writable_models_dir()
    model_path = models_dir / MODEL_FILENAME
    if model_path.exists() and model_path.stat().st_size > 10_000_000:
        return model_path

    async with _model_download_lock:
        if model_path.exists() and model_path.stat().st_size > 10_000_000:
            return model_path
        tmp_path = models_dir / f"{MODEL_FILENAME}.downloading"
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


def _spectral_separate_chunk(sub_f32: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    """Separate one (2, M) float32 stereo chunk using STFT Wiener center-channel masking."""
    n_fft = SPECTRAL_N_FFT
    hop = SPECTRAL_HOP
    pad = n_fft // 2
    xp = np.pad(sub_f32, ((0, 0), (pad, pad + n_fft)), mode="reflect")
    n_frames = 1 + (xp.shape[1] - n_fft) // hop
    strides = (xp.strides[0], xp.strides[1] * hop, xp.strides[1])
    frames = np.lib.stride_tricks.as_strided(xp, shape=(2, n_frames, n_fft), strides=strides)
    spec = np.fft.rfft(frames * _SPECTRAL_WIN, axis=-1)

    left = spec[0]
    right = spec[1]
    mid = 0.5 * (left + right)
    side = 0.5 * (left - right)
    pm = mid.real * mid.real + mid.imag * mid.imag
    ps = side.real * side.real + side.imag * side.imag

    if pm.shape[0] >= 3:
        pm[1:-1] = (pm[:-2] + pm[1:-1] + pm[2:]) / 3.0
        ps[1:-1] = (ps[:-2] + ps[1:-1] + ps[2:]) / 3.0

    is_mono = (float(ps.mean()) / (float(pm.mean()) + 1e-12)) < 0.002
    if is_mono:
        mask = _SPECTRAL_MONO_WEIGHT[None, :]
    else:
        ratio = pm / (pm + 2.2 * ps + 1e-10)
        mask = np.clip((ratio - 0.52) / 0.42, 0.0, 1.0) * _SPECTRAL_BAND_WEIGHT[None, :]

    voc_spec = mid * mask

    def _istft(sp_2d: np.ndarray) -> np.ndarray:
        inv = np.fft.irfft(sp_2d, n=n_fft, axis=-1).astype(np.float32) * _SPECTRAL_WIN
        out = np.zeros((2, xp.shape[1]), dtype=np.float32)
        wsum = np.zeros(xp.shape[1], dtype=np.float32)
        for fi in range(n_frames):
            si = fi * hop
            out[:, si : si + n_fft] += inv[:, fi, :]
            wsum[si : si + n_fft] += _SPECTRAL_WIN_SQ
        return out[:, pad : pad + sub_f32.shape[1]] / np.maximum(wsum[pad : pad + sub_f32.shape[1]], 1e-8)

    inst = np.clip(_istft(np.stack([left - voc_spec, right - voc_spec], axis=0)), -1.0, 1.0)
    vocals = np.clip(_istft(np.stack([voc_spec, voc_spec], axis=0)), -1.0, 1.0)
    return inst, vocals


def _spectral_separate_array(
    mix: np.ndarray,
    progress_cb: Optional[Callable[[int], None]] = None,
) -> Tuple[np.ndarray, np.ndarray]:
    """Memory-safe 5s-chunked STFT Spectral separator for (2, N) float32 stereo audio."""
    if mix.ndim != 2 or mix.shape[0] != 2 or mix.shape[1] == 0:
        raise ValueError("Input audio must be non-empty stereo (2, N) float32 array")
    n_samples = mix.shape[1]
    inst_out = np.empty_like(mix, dtype=np.float32)
    voc_out = np.empty_like(mix, dtype=np.float32)
    chunk_samples = SAMPLE_RATE * 5
    pad = SPECTRAL_N_FFT // 2
    total_chunks = max(1, (n_samples + chunk_samples - 1) // chunk_samples)

    for idx, s in enumerate(range(0, n_samples, chunk_samples)):
        e = min(n_samples, s + chunk_samples)
        cs = max(0, s - pad)
        ce = min(n_samples, e + pad)
        inst_c, voc_c = _spectral_separate_chunk(mix[:, cs:ce])
        vo = s - cs
        vl = e - s
        inst_out[:, s:e] = inst_c[:, vo : vo + vl]
        voc_out[:, s:e] = voc_c[:, vo : vo + vl]
        if progress_cb is not None:
            progress_cb(int(((idx + 1) * 100) / total_chunks))
    return inst_out, voc_out


def _probe_audio_duration_sec(input_path: Path) -> float:
    """Measure audio duration cleanly via FFmpeg decoding to null or PCM byte count."""
    ffmpeg = _get_ffmpeg_exe()
    cmd = [
        ffmpeg,
        "-y",
        "-i",
        str(input_path),
        "-vn",
        "-f",
        "s16le",
        "-acodec",
        "pcm_s16le",
        "-ac",
        "2",
        "-ar",
        str(SAMPLE_RATE),
        str(input_path.with_suffix(".pcm")),
    ]
    proc = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=False)
    pcm_path = input_path.with_suffix(".pcm")
    if proc.returncode != 0 or not pcm_path.exists() or pcm_path.stat().st_size == 0:
        err_tail = proc.stderr.decode("utf-8", "ignore")[-300:]
        raise RuntimeError(f"FFmpeg audio decode failed: {err_tail}")
    total_samples = pcm_path.stat().st_size // 4  # 2 channels * 2 bytes (int16)
    return total_samples / float(SAMPLE_RATE)


def _spectral_separate_pcm_file(
    pcm_path: Path,
    inst_m4a: Path,
    vocals_m4a: Path,
    start_sample: int = 0,
    end_sample: Optional[int] = None,
    progress_cb: Optional[Callable[[int], None]] = None,
) -> None:
    """
    Stream s16le PCM from disk in 5s chunks through Spectral separator and pipe directly
    into two FFmpeg AAC encoders (< 35 MB RAM regardless of track duration).
    """
    ffmpeg = _get_ffmpeg_exe()
    file_samples = pcm_path.stat().st_size // 4
    s_start = max(0, min(file_samples, start_sample))
    s_end = file_samples if end_sample is None else max(s_start, min(file_samples, end_sample))
    total_target = s_end - s_start
    if total_target <= 0:
        raise RuntimeError("Decoded audio stream is empty")

    inst_m4a.parent.mkdir(parents=True, exist_ok=True)
    tmp_inst = inst_m4a.with_suffix(".tmp.m4a")
    tmp_voc = vocals_m4a.with_suffix(".tmp.m4a")

    def _spawn_aac_pipe(out_path: Path) -> subprocess.Popen:
        return subprocess.Popen(
            [
                ffmpeg,
                "-y",
                "-f",
                "s16le",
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
                str(out_path),
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )

    inst_proc = _spawn_aac_pipe(tmp_inst)
    voc_proc = _spawn_aac_pipe(tmp_voc)
    chunk_samples = SAMPLE_RATE * 5
    pad = SPECTRAL_N_FFT // 2
    total_chunks = max(1, (total_target + chunk_samples - 1) // chunk_samples)

    try:
        with open(pcm_path, "rb") as fh:
            for idx, s in enumerate(range(s_start, s_end, chunk_samples)):
                e = min(s_end, s + chunk_samples)
                cs = max(0, s - pad)
                ce = min(file_samples, e + pad)
                fh.seek(cs * 4)
                raw = fh.read((ce - cs) * 4)
                arr_i16 = np.frombuffer(raw, dtype=np.int16)
                usable = (len(arr_i16) // 2) * 2
                if usable == 0:
                    continue
                sub_f32 = (arr_i16[:usable].reshape(-1, 2).T.astype(np.float32)) * (1.0 / 32768.0)
                inst_c, voc_c = _spectral_separate_chunk(sub_f32)
                vo = s - cs
                vl = e - s
                inst_i16 = np.clip(inst_c[:, vo : vo + vl].T * 32767.0, -32767, 32767).astype(np.int16).tobytes()
                voc_i16 = np.clip(voc_c[:, vo : vo + vl].T * 32767.0, -32767, 32767).astype(np.int16).tobytes()
                if inst_proc.stdin:
                    inst_proc.stdin.write(inst_i16)
                if voc_proc.stdin:
                    voc_proc.stdin.write(voc_i16)
                if progress_cb is not None:
                    progress_cb(int(((idx + 1) * 100) / total_chunks))

        for proc, tmp_p, final_p in ((inst_proc, tmp_inst, inst_m4a), (voc_proc, tmp_voc, vocals_m4a)):
            if proc.stdin:
                proc.stdin.close()
            err = proc.stderr.read() if proc.stderr else b""
            rc = proc.wait()
            if rc != 0 or not tmp_p.exists():
                raise RuntimeError(f"FFmpeg stem encode failed: {err.decode('utf-8', 'ignore')[-300:]}")
            os.replace(tmp_p, final_p)
    except Exception:
        for proc in (inst_proc, voc_proc):
            try:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=2)
            except Exception:
                pass
        for tmp_p in (tmp_inst, tmp_voc):
            try:
                tmp_p.unlink(missing_ok=True)
            except Exception:
                pass
        raise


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
    progress_cb: Optional[Callable[[int], None]] = None,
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
    prefer_chunked = ("c=ANDROID_VR" in url) or ("c=IOS" in url) or ("c=ANDROID" in url)
    if not prefer_chunked:
        try:
            async with client.stream("GET", url, headers={**req_headers, "Range": "bytes=0-"}) as resp:
                if resp.status_code in (200, 206):
                    total_len = int(resp.headers.get("content-length") or 0)
                    downloaded = 0
                    with open(tmp_path, "wb") as fh:
                        async for chunk in resp.aiter_bytes(chunk_size=262144):
                            fh.write(chunk)
                            downloaded += len(chunk)
                            if progress_cb is not None and total_len > 0:
                                progress_cb(min(100, int((downloaded * 100) / total_len)))
                    if tmp_path.exists() and tmp_path.stat().st_size > 1024 and not _looks_like_text_manifest_or_html(tmp_path):
                        os.replace(tmp_path, dest_path)
                        return
        except Exception:
            pass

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
            if progress_cb is not None and total_bytes and total_bytes > 0:
                progress_cb(min(100, int((offset * 100) / total_bytes)))
            if r.status_code == 200 or len(r.content) < chunk_len:
                break

    if not tmp_path.exists() or tmp_path.stat().st_size <= 1024 or _looks_like_text_manifest_or_html(tmp_path):
        raise RuntimeError("Downloaded audio stream was empty or invalid")
    os.replace(tmp_path, dest_path)


def _pytubefix_download_audio_sync(video_id: str, dest_path: Path) -> bool:
    """Direct pytubefix download fallback (prioritizing VISION_OS for full-range progressive audio)."""
    try:
        from pytubefix import YouTube
    except Exception:
        return False

    dest_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_out = dest_path.with_suffix(".ptfix")
    url = f"https://www.youtube.com/watch?v={video_id}"
    for client in ("VISION_OS", "ANDROID_VR", "IOS"):
        try:
            tmp_out.unlink(missing_ok=True)
            yt = YouTube(url, client=client)
            stream = yt.streams.filter(only_audio=True).order_by("abr").desc().first()
            if not stream:
                continue
            stream.download(output_path=str(tmp_out.parent), filename=tmp_out.name)
            if tmp_out.exists() and tmp_out.stat().st_size > 1024 and not _looks_like_text_manifest_or_html(tmp_out):
                os.replace(tmp_out, dest_path)
                return True
        except Exception as exc:
            logger.debug(f"Siug pytubefix ({client}) download fallback failed for {video_id}: {exc}")
        finally:
            try:
                tmp_out.unlink(missing_ok=True)
            except Exception:
                pass
    return False


def _ytdlp_download_audio_sync(video_id: str, dest_path: Path) -> bool:
    """Direct yt-dlp audio download fallback across resilient player clients."""
    import yt_dlp
    from app.services.youtube_service import get_stream_opts, _base_ytdlp_js_opts

    dest_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_out = dest_path.with_suffix(".ytdlp")
    url = f"https://www.youtube.com/watch?v={video_id}"

    base_opts = get_stream_opts("auto")
    js_opts = _base_ytdlp_js_opts()
    client_sets = [
        base_opts.get("extractor_args", {}).get("youtube", {}).get("player_client", ["visionos"]),
        ["android_vr", "tv_simply"],
        ["web"],
    ]

    for clients in client_sets:
        try:
            tmp_out.unlink(missing_ok=True)
            opts = dict(base_opts)
            opts.update(js_opts)
            opts.update({
                "skip_download": False,
                "outtmpl": str(tmp_out),
                "nopart": True,
                "overwrites": True,
                "noprogress": True,
                "extractor_args": {"youtube": {"player_client": clients}},
            })
            with yt_dlp.YoutubeDL(opts) as ydl:
                ydl.download([url])
            if tmp_out.exists() and tmp_out.stat().st_size > 1024 and not _looks_like_text_manifest_or_html(tmp_out):
                os.replace(tmp_out, dest_path)
                return True
        except Exception as exc:
            logger.debug(f"Siug yt-dlp ({clients}) direct download fallback failed for {video_id}: {exc}")
        finally:
            try:
                tmp_out.unlink(missing_ok=True)
            except Exception:
                pass
    return False


async def _resolve_and_download_source(
    track_id: str,
    title: str = "",
    artist: str = "",
    user: Optional[dict] = None,
    dest_path: Path = Path(),
    progress_cb: Optional[Callable[[int], None]] = None,
) -> None:
    """Resolve any Wave track source (YouTube, Lossless Provider, Extracted, Apple Music fallback, Upload) to a local file."""
    if track_id.startswith("upload_"):
        safe_name = f"{_safe_cache_key(track_id)}.audio"
        upload_file = UPLOADS_DIR / safe_name
        if not upload_file.exists():
            upload_file = _get_writable_uploads_dir() / safe_name
        if not upload_file.exists():
            raise RuntimeError("Uploaded local audio file not found; please re-upload")
        shutil.copyfile(upload_file, dest_path)
        return

    db = database.db
    if is_provider_track_id(track_id):
        prov = await resolve_provider_stream(db=db, track_id=track_id, user=user, supports_alac=False)
        await _download_url_to_file(prov["url"], dest_path, headers=prov.get("headers") or {}, progress_cb=progress_cb)
        return

    if track_id.startswith("ext_"):
        from app.services.extractor_service import resolve_extracted_stream
        resolved = await resolve_extracted_stream(track_id)
        if not resolved or not resolved.get("url"):
            raise RuntimeError("Extracted audio stream expired or not found")
        await _download_url_to_file(resolved["url"], dest_path, headers=resolved.get("http_headers") or {}, progress_cb=progress_cb)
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
    for codec_try, force in (("opus", False), ("auto", True)):
        try:
            info = await get_cached_stream_info(resolved_video_id, force_refresh=force, codec=codec_try)
            if not info or not info.get("url"):
                continue
            await _download_url_to_file(
                info["url"],
                dest_path,
                headers=info.get("http_headers") or {},
                progress_cb=progress_cb,
            )
            return
        except Exception as exc:
            last_err = exc

    # Direct pytubefix & yt-dlp fallbacks on dedicated download executor (never blocked by CPU worker)
    loop = asyncio.get_running_loop()
    ok_pt = await loop.run_in_executor(_download_executor, _pytubefix_download_audio_sync, resolved_video_id, dest_path)
    if ok_pt:
        return

    ok = await loop.run_in_executor(_download_executor, _ytdlp_download_audio_sync, resolved_video_id, dest_path)
    if ok:
        return
    if last_err is not None:
        raise last_err
    raise RuntimeError(f"YouTube blocked server audio download for {resolved_video_id} on this host")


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
    """Execute download -> decode -> optional fast preview -> full AI/Spectral separation -> disk cache."""
    src_file: Optional[Path] = None
    pcm_file: Optional[Path] = None

    try:
        cache_dir = _track_cache_dir(job.track_key)
        cache_dir.mkdir(parents=True, exist_ok=True)
        src_file = cache_dir / "source.audio"
        pcm_file = cache_dir / "source.pcm"

        engine = _select_siug_engine()
        job.model = "UVR-MDX-NET-Inst_HQ_4" if engine == "onnx" else "Wave-Spectral-AI-v1"
        job.status = "processing"
        job.phase = "downloading"
        job.progress = 6
        job.updated_at = time.time()

        model_path: Optional[Path] = None
        if engine == "onnx":
            model_path = await _ensure_model_present()
            job.progress = 8
            job.updated_at = time.time()

        def _dl_prog(pct: int):
            job.progress = max(job.progress, 6 + int(pct * 0.06))
            job.updated_at = time.time()

        await _resolve_and_download_source(
            track_id=job.track_id,
            title=title,
            artist=artist,
            user=user,
            dest_path=src_file,
            progress_cb=_dl_prog,
        )

        job.phase = "separating"
        job.progress = 12
        job.updated_at = time.time()

        loop = asyncio.get_running_loop()

        def _worker():
            if engine == "spectral":
                dur = _probe_audio_duration_sec(src_file)
                job.duration = dur
                total_samples = int(round(dur * SAMPLE_RATE))

                if dur > PREVIEW_MIN_DURATION_SEC:
                    p_start = max(0.0, min(max(0.0, dur - PREVIEW_WINDOW_SEC), float(start_sec) - 2.0))
                    p_end = min(dur, p_start + PREVIEW_WINDOW_SEC)
                    s_idx = int(p_start * SAMPLE_RATE)
                    e_idx = min(total_samples, int(p_end * SAMPLE_RATE))
                    if (e_idx - s_idx) > SAMPLE_RATE * 4:
                        def _preview_prog(pct: int):
                            job.progress = 12 + int(pct * 0.25)
                            job.updated_at = time.time()

                        _spectral_separate_pcm_file(
                            pcm_file,
                            cache_dir / "preview_inst.m4a",
                            cache_dir / "preview_vocals.m4a",
                            start_sample=s_idx,
                            end_sample=e_idx,
                            progress_cb=_preview_prog,
                        )
                        job.preview_start = p_start
                        job.preview_end = p_end
                        job.phase = "preview"
                        job.progress = 38
                        job.updated_at = time.time()

                base_prog = 38 if job.phase == "preview" else 15
                span_prog = 97 - base_prog

                def _full_prog(pct: int):
                    job.progress = base_prog + int((pct / 100.0) * span_prog)
                    job.updated_at = time.time()

                _spectral_separate_pcm_file(
                    pcm_file,
                    cache_dir / "inst.m4a",
                    cache_dir / "vocals.m4a",
                    start_sample=0,
                    end_sample=total_samples,
                    progress_cb=_full_prog,
                )
            else:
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
        logger.info(f"🎤 Siug AI stems ready ({job.model}) for {job.track_id} ({job.duration:.1f}s)")

    except asyncio.CancelledError:
        if job.status in ("queued", "processing"):
            job.status = "error"
            job.phase = "error"
            job.error = "Siug separation cancelled"
            job.updated_at = time.time()
        raise
    except Exception as exc:
        logger.error(f"Siug AI separation failed for {job.track_id}: {exc}")
        job.status = "error"
        job.phase = "error"
        job.error = str(exc)
        job.updated_at = time.time()
    finally:
        for tmp_f in (src_file, pcm_file):
            try:
                if tmp_f is not None and tmp_f.exists():
                    tmp_f.unlink()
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
        task = asyncio.create_task(
            _run_separation_job(job, title=title, artist=artist, start_sec=start_sec, user=user)
        )

        def _on_job_done(t: asyncio.Task) -> None:
            if t.cancelled():
                if job.status in ("queued", "processing"):
                    job.status = "error"
                    job.phase = "error"
                    job.error = "Siug separation cancelled"
                return
            exc = t.exception()
            if exc is not None and job.status != "error":
                logger.error(f"Unhandled Siug separation error for {job.track_id}: {exc}")
                job.status = "error"
                job.phase = "error"
                job.error = str(exc)

        task.add_done_callback(_on_job_done)
        job.task = task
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
    uploads_dir = _get_writable_uploads_dir()
    dest = uploads_dir / f"{upload_id}.audio"
    if not dest.exists():
        dest.write_bytes(raw_bytes)
    return upload_id
