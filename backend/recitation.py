"""ابزارهای روخوانی غزل‌ها: مسیر فایل‌ها و امضای کوتاه‌عمر URL صدا.

فایل‌های صوتی در ``RECITATION_DIR`` (پیش‌فرض: ``data/recitation``) قرار می‌گیرند و
از طریق مسیر ``/recitation/<filename>`` با توکن امضاشده سرو می‌شوند تا فقط
کاربران واردشده (که URL را از endpoint احرازشده می‌گیرند) بتوانند پخش کنند.
"""
import hashlib
import hmac
import os
import re
import time
from pathlib import Path

from auth import SECRET_KEY

BASE_DIR = Path(__file__).resolve().parent
RECITATION_DIR = Path(os.getenv("RECITATION_DIR") or (BASE_DIR / "data" / "recitation"))
if not RECITATION_DIR.is_absolute():
    RECITATION_DIR = BASE_DIR / RECITATION_DIR

AUDIO_FILENAME_RE = re.compile(r"^bidel_g(\d{4})\.opus$")
DEFAULT_TTL = int(os.getenv("RECITATION_URL_TTL", "21600"))  # ۶ ساعت


def audio_filename(number: int) -> str:
    return f"bidel_g{int(number):04d}.opus"


def timing_path(number: int) -> Path:
    return RECITATION_DIR / f"bidel_g{int(number):04d}.json"


def audio_path(number: int) -> Path:
    return RECITATION_DIR / audio_filename(number)


def _signature(filename: str, expires: int) -> str:
    msg = f"{filename}:{expires}".encode("utf-8")
    return hmac.new(SECRET_KEY.encode("utf-8"), msg, hashlib.sha256).hexdigest()


def signed_audio_url(number: int, ttl: int = DEFAULT_TTL) -> str:
    """مسیر نسبیِ امضاشده؛ فرانت آن را به API_URL می‌چسباند."""
    filename = audio_filename(number)
    expires = int(time.time()) + int(ttl)
    sig = _signature(filename, expires)
    return f"/recitation/{filename}?e={expires}&s={sig}"


def verify_audio_request(filename: str, expires: str, signature: str) -> bool:
    if not AUDIO_FILENAME_RE.match(filename):
        return False
    try:
        exp = int(expires)
    except (TypeError, ValueError):
        return False
    if exp < int(time.time()):
        return False
    expected = _signature(filename, exp)
    return hmac.compare_digest(expected, signature or "")
