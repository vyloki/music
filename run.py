#!/usr/bin/env python3
"""
Wave — Quick Start Script
Run this to start the Wave music app server.

Usage:
    python run.py
"""

import os
import sys
import uvicorn
from app.config import settings


def main():
    """Start the Wave server."""
    # Ensure FFmpeg is accessible in PATH for yt-dlp audio extraction
    try:
        import shutil
        if not shutil.which("ffmpeg"):
            import imageio_ffmpeg
            ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
            ffmpeg_dir = os.path.dirname(ffmpeg_exe)
            os.environ["PATH"] = f"{ffmpeg_dir}:{os.environ.get('PATH', '')}"
            symlink_path = os.path.join(ffmpeg_dir, "ffmpeg")
            if not os.path.exists(symlink_path):
                try:
                    os.symlink(ffmpeg_exe, symlink_path)
                except Exception:
                    pass
    except Exception:
        pass

    default_port = "7860" if "SPACE_ID" in os.environ else str(settings.port)
    port = int(os.environ.get("PORT", default_port))
    host = os.environ.get("HOST", settings.host)
    debug = settings.debug if "DEBUG" not in os.environ else os.environ.get("DEBUG", "false").lower() in ("1", "true", "yes")

    display_host = "localhost" if host == "0.0.0.0" else host

    print()
    print("  🎵  W A V E  ")
    print("  ─────────────────────────")
    print("  Your Personal Music App")
    print(f"  Version {settings.app_version}")
    print()
    print(f"  🌐  http://{display_host}:{port}")
    print(f"  📚  http://{display_host}:{port}/docs")
    print()

    try:
        raw_workers = os.environ.get("UVICORN_WORKERS") or os.environ.get("WEB_CONCURRENCY") or str(settings.uvicorn_workers)
        workers = max(1, int(raw_workers))
    except (TypeError, ValueError):
        workers = 1

    uvicorn_kwargs = {
        "host": host,
        "port": port,
        "reload": debug,
        "log_level": "debug" if debug else "info",
    }
    if not debug and workers > 1:
        uvicorn_kwargs["workers"] = workers

    try:
        uvicorn.run("app.main:app", **uvicorn_kwargs)
    except KeyboardInterrupt:
        print("\n👋 Wave server stopped by user (Ctrl+C).")
        try:
            sys.exit(0)
        except SystemExit:
            pass


if __name__ == "__main__":
    main()
