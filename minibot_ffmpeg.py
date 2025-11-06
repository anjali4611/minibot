# Add near the top of minibot_singlefile.py (after imports)
import os

_ffmpeg_bin = r"C:\Users\kusum\Downloads\ffmpeg-8.0-essentials_build (1)\ffmpeg-8.0-essentials_build\bin"
if os.path.isdir(_ffmpeg_bin):
    # Prepend to PATH so ffmpeg launched by whisper/ffmpeg is found in this process
    os.environ["PATH"] = _ffmpeg_bin + os.pathsep + os.environ.get("PATH", "")
else:
    print(f"[WARN] ffmpeg bin path not found: {_ffmpeg_bin}")