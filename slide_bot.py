#!/usr/bin/env python3
"""
Telegram bot: CreateSlideFromVideo
Sends a video → gets back a "slides" video with one frame per N seconds.

Usage:
  1. Set your bot token in BOT_TOKEN (or env var TELEGRAM_BOT_TOKEN).
  2. Run: python3 slide_bot.py
  3. In Telegram: send /start, then send any video file.
     Optionally first send /interval 5  to change seconds-per-frame (default 3).
"""

import os
import json
import time
import subprocess
import tempfile
import urllib.request
import urllib.parse
import urllib.error
import logging

# ── CONFIG ────────────────────────────────────────────────────────────────────
BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "YOUR_TOKEN_HERE")
DEFAULT_SECONDS_PER_FRAME = 3
MAX_VIDEO_MB = 50          # Telegram Bot API limit for getFile
POLL_TIMEOUT = 30          # long-polling timeout in seconds
# ─────────────────────────────────────────────────────────────────────────────

API = f"https://api.telegram.org/bot{BOT_TOKEN}"
FILE_API = f"https://api.telegram.org/file/bot{BOT_TOKEN}"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
log = logging.getLogger(__name__)

# Per-chat state: {chat_id: {"seconds_per_frame": int}}
chat_state: dict[int, dict] = {}


# ── Telegram helpers ──────────────────────────────────────────────────────────

def api_call(method: str, params: dict = None, files: dict = None) -> dict:
    url = f"{API}/{method}"
    if files:
        import multipart
        raise NotImplementedError("use _post_file instead")
    data = json.dumps(params or {}).encode()
    req = urllib.request.Request(url, data=data,
                                  headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read())


def send(chat_id: int, text: str, **kwargs) -> dict:
    return api_call("sendMessage", {"chat_id": chat_id, "text": text, **kwargs})


def send_action(chat_id: int, action: str = "upload_video"):
    api_call("sendChatAction", {"chat_id": chat_id, "action": action})


def get_updates(offset: int) -> list:
    try:
        result = api_call("getUpdates", {"offset": offset, "timeout": POLL_TIMEOUT})
        return result.get("result", [])
    except Exception as e:
        log.warning("getUpdates error: %s", e)
        time.sleep(5)
        return []


def download_file(file_id: str) -> bytes:
    info = api_call("getFile", {"file_id": file_id})
    path = info["result"]["file_path"]
    url = f"{FILE_API}/{path}"
    with urllib.request.urlopen(url, timeout=120) as r:
        return r.read()


def send_video(chat_id: int, video_path: str, caption: str = ""):
    """Upload a video file using multipart/form-data via urllib."""
    boundary = "----TelegramBotBoundary"
    with open(video_path, "rb") as f:
        video_data = f.read()

    filename = os.path.basename(video_path)

    def field(name, value):
        return (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{name}"\r\n\r\n'
            f"{value}\r\n"
        ).encode()

    body = (
        field("chat_id", str(chat_id))
        + field("caption", caption)
        + (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="video"; filename="{filename}"\r\n'
            f"Content-Type: video/mp4\r\n\r\n"
        ).encode()
        + video_data
        + f"\r\n--{boundary}--\r\n".encode()
    )

    req = urllib.request.Request(
        f"{API}/sendVideo",
        data=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
    )
    with urllib.request.urlopen(req, timeout=300) as r:
        return json.loads(r.read())


# ── Core logic ────────────────────────────────────────────────────────────────

def get_frame_rate(video_path: str) -> float:
    result = subprocess.run(
        [
            "ffprobe", "-v", "error",
            "-select_streams", "v:0",
            "-show_entries", "stream=avg_frame_rate",
            "-of", "default=noprint_wrappers=1:nokey=1",
            video_path,
        ],
        capture_output=True, text=True, timeout=30,
    )
    raw = result.stdout.strip()   # e.g. "30/1" or "29.97"
    if "/" in raw:
        num, den = raw.split("/")
        return float(num) / float(den)
    return float(raw)


def create_slide_video(input_path: str, output_path: str, seconds_per_frame: int):
    fps = get_frame_rate(input_path)
    frame_skip = round(seconds_per_frame * fps)
    log.info("fps=%.2f  seconds_per_frame=%d  frame_skip=%d", fps, seconds_per_frame, frame_skip)

    subprocess.run(
        [
            "ffmpeg", "-y",
            "-i", input_path,
            "-vf", f"select='not(mod(n,{frame_skip}))'",
            "-vsync", "vfr",
            output_path,
        ],
        capture_output=True, timeout=300, check=True,
    )
    return fps


# ── Message handlers ──────────────────────────────────────────────────────────

def handle_start(chat_id: int):
    send(
        chat_id,
        "👋 *CreateSlideFromVideo bot*\n\n"
        "Send me any video and I'll return a version that shows "
        "one frame every N seconds (default: 3 s).\n\n"
        "Commands:\n"
        "• /interval <seconds> — change the slide interval\n"
        "• /help — show this message",
        parse_mode="Markdown",
    )


def handle_interval(chat_id: int, text: str):
    parts = text.split()
    if len(parts) < 2 or not parts[1].isdigit():
        send(chat_id, "Usage: /interval <seconds>  e.g. /interval 5")
        return
    n = int(parts[1])
    if n < 1 or n > 60:
        send(chat_id, "Please pick a value between 1 and 60 seconds.")
        return
    chat_state.setdefault(chat_id, {})["seconds_per_frame"] = n
    send(chat_id, f"✅ Slide interval set to {n} second(s).")


def handle_video(chat_id: int, file_id: str, file_size: int):
    if file_size and file_size > MAX_VIDEO_MB * 1024 * 1024:
        send(chat_id, f"❌ File too large (>{MAX_VIDEO_MB} MB). Telegram limits bot downloads.")
        return

    spf = chat_state.get(chat_id, {}).get("seconds_per_frame", DEFAULT_SECONDS_PER_FRAME)
    send(chat_id, f"⏳ Processing… (1 frame every {spf} second(s))")
    send_action(chat_id, "upload_video")

    with tempfile.TemporaryDirectory() as tmpdir:
        in_path = os.path.join(tmpdir, "input.mp4")
        out_path = os.path.join(tmpdir, "slides.mp4")

        try:
            log.info("Downloading file_id=%s", file_id)
            video_bytes = download_file(file_id)
            with open(in_path, "wb") as f:
                f.write(video_bytes)

            fps = create_slide_video(in_path, out_path, spf)
            size_kb = os.path.getsize(out_path) // 1024

            send_action(chat_id, "upload_video")
            send_video(
                chat_id, out_path,
                caption=(
                    f"✅ Done!\n"
                    f"Source FPS: {fps:.2f} | "
                    f"Interval: {spf}s | "
                    f"Output: {size_kb} KB"
                ),
            )

        except subprocess.CalledProcessError as e:
            log.error("ffmpeg error: %s", e.stderr)
            send(chat_id, "❌ ffmpeg failed to process this video. Make sure it's a valid video file.")
        except Exception as e:
            log.exception("Unexpected error")
            send(chat_id, f"❌ Something went wrong: {e}")


# ── Main loop ─────────────────────────────────────────────────────────────────

def process_update(update: dict):
    msg = update.get("message", {})
    chat_id = msg.get("chat", {}).get("id")
    if not chat_id:
        return

    text = msg.get("text", "")
    if text.startswith("/start") or text.startswith("/help"):
        handle_start(chat_id)
    elif text.startswith("/interval"):
        handle_interval(chat_id, text)
    elif "video" in msg:
        v = msg["video"]
        handle_video(chat_id, v["file_id"], v.get("file_size", 0))
    elif "document" in msg:
        doc = msg["document"]
        mime = doc.get("mime_type", "")
        if mime.startswith("video/"):
            handle_video(chat_id, doc["file_id"], doc.get("file_size", 0))
        else:
            send(chat_id, "Please send a video file.")
    elif msg:
        send(chat_id, "Send me a video! Type /help for instructions.")


def main():
    if BOT_TOKEN == "YOUR_TOKEN_HERE":
        print("❌  Set your bot token:\n"
              "   export TELEGRAM_BOT_TOKEN=123456:ABC...\n"
              "   python3 slide_bot.py")
        return

    log.info("Bot starting…")
    me = api_call("getMe")
    log.info("Logged in as @%s", me["result"]["username"])

    offset = 0
    while True:
        updates = get_updates(offset)
        for upd in updates:
            offset = upd["update_id"] + 1
            try:
                process_update(upd)
            except Exception:
                log.exception("Error handling update %s", upd.get("update_id"))


if __name__ == "__main__":
    main()
