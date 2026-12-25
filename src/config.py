from __future__ import annotations

from dataclasses import dataclass
import ctypes
import os
from pathlib import Path
import shutil
import tempfile

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_AD_TEXT = "🗑️ <b>Мусор Дроп</b> — твой высокий шанс на большой дроп!"


def _parse_bool(value: str | None, default: bool = True) -> bool:
    if value is None or not value.strip():
        return default
    return value.strip().lower() in {"1", "true", "yes", "on", "y", "да"}


def _parse_int(value: str | None, default: int, *, min_value: int, max_value: int) -> int:
    if value is None or not value.strip():
        parsed = default
    else:
        try:
            parsed = int(value.strip())
        except ValueError:
            parsed = default
    return max(min_value, min(parsed, max_value))


def _parse_float(value: str | None, default: float, *, min_value: float, max_value: float) -> float:
    if value is None or not value.strip():
        parsed = default
    else:
        try:
            parsed = float(value.strip().replace(",", "."))
        except ValueError:
            parsed = default
    return max(min_value, min(parsed, max_value))


def _parse_chat_ids(value: str | None) -> tuple[int, ...]:
    if not value or not value.strip():
        return ()
    seen: set[int] = set()
    ids: list[int] = []
    for raw in value.replace(";", ",").replace(" ", ",").split(","):
        token = raw.strip()
        if not token:
            continue
        try:
            chat_id = int(token)
        except ValueError:
            continue
        if chat_id not in seen:
            seen.add(chat_id)
            ids.append(chat_id)
    return tuple(ids)


def _resolve_state_path(raw_value: str | None, *, default_rel: str) -> str:
    raw = (raw_value or "").strip()
    if raw:
        candidate = Path(raw).expanduser()
        if not candidate.is_absolute():
            candidate = (BASE_DIR / candidate).resolve()
        return str(candidate)
    return str(BASE_DIR / default_rel)


def _resolve_optional_file(raw_value: str | None, *, fallback_name: str | None = None) -> str | None:
    raw = (raw_value or "").strip()
    if raw:
        candidate = Path(raw).expanduser()
        if not candidate.is_absolute():
            candidate = (BASE_DIR / candidate).resolve()
        return str(candidate) if candidate.is_file() else None
    if fallback_name:
        default_path = BASE_DIR / fallback_name
        if default_path.is_file():
            return str(default_path)
    return None


def discover_ffmpeg() -> str | None:
    """Locate an FFmpeg executable from env, PATH, or optional imageio-ffmpeg."""
    env_path = _resolve_optional_file(os.getenv("FFMPEG_PATH"))
    if env_path:
        return env_path
    system_ffmpeg = shutil.which("ffmpeg")
    if system_ffmpeg:
        return system_ffmpeg
    try:
        import imageio_ffmpeg

        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and Path(exe).is_file():
            return exe
    except Exception:
        pass
    return None


@dataclass(frozen=True, slots=True)
class BotConfig:
    telegram_token: str
    show_captions: bool
    max_concurrent_downloads: int
    max_upload_mb: int
    cookies_file: str | None = None
    youtube_cookies_file: str | None = None
    instagram_cookies_file: str | None = None
    spotify_client_id: str | None = None
    spotify_client_secret: str | None = None
    max_playlist_songs: int = 10
    ffmpeg_path: str | None = None
    twister_interval_hours: float = 4.0
    twister_auto_subscribe: bool = True
    twister_chat_ids: tuple[int, ...] = ()
    twister_state_file: str = str(BASE_DIR / "data" / "twister_state.json")
    ad_enabled: bool = True
    ad_text: str = DEFAULT_AD_TEXT
    ad_url: str | None = None
    tno_cards_dir: str = str(BASE_DIR / "cards")
    tno_state_file: str = str(BASE_DIR / "data" / "tno_cards_state.json")
    tno_roll_cooldown_sec: int = 0
    admin_user_ids: tuple[int, ...] = ()
    suggestions_dir: str = str(BASE_DIR / "data" / "suggestions")
    suggest_auto_approve: bool = False


def _windows_short_path(path: Path) -> str | None:
    """Return an 8.3 ASCII short path on Windows when available."""
    if os.name != "nt":
        return None
    try:
        buf = ctypes.create_unicode_buffer(1024)
        length = ctypes.windll.kernel32.GetShortPathNameW(str(path), buf, len(buf))
        if length > 0 and buf.value and buf.value.isascii() and Path(buf.value).is_file():
            return buf.value
    except Exception:
        pass
    return None


def ensure_ascii_ca_bundle() -> str | None:
    """Ensure libcurl/curl_cffi has an ASCII-safe CA bundle path on Windows non-ASCII paths."""
    existing = (os.getenv("CURL_CA_BUNDLE") or "").strip()
    if existing and existing.isascii() and Path(existing).is_file():
        return existing

    try:
        import certifi

        ca_src = Path(certifi.where())
    except Exception:
        return None

    if not ca_src.is_file():
        return None
    if str(ca_src).isascii():
        return str(ca_src)

    safe_path: str | None = None
    candidate_dirs: list[Path] = []
    local_app_data = (os.getenv("LOCALAPPDATA") or "").strip()
    if local_app_data and local_app_data.isascii():
        candidate_dirs.append(Path(local_app_data) / "telegram-tiktok-bot")
    temp_dir = tempfile.gettempdir()
    if temp_dir and temp_dir.isascii():
        candidate_dirs.append(Path(temp_dir) / "telegram-tiktok-bot")

    for target_dir in candidate_dirs:
        try:
            target_dir.mkdir(parents=True, exist_ok=True)
            target_ca = target_dir / "cacert.pem"
            src_stat = ca_src.stat()
            needs_copy = (
                not target_ca.is_file()
                or target_ca.stat().st_size != src_stat.st_size
                or int(target_ca.stat().st_mtime) < int(src_stat.st_mtime)
            )
            if needs_copy:
                tmp_ca = target_dir / "cacert.pem.tmp"
                shutil.copy2(ca_src, tmp_ca)
                tmp_ca.replace(target_ca)
            if str(target_ca).isascii() and target_ca.is_file():
                safe_path = str(target_ca)
                break
        except Exception:
            continue

    if safe_path is None:
        safe_path = _windows_short_path(ca_src)

    if safe_path:
        os.environ["CURL_CA_BUNDLE"] = safe_path
        req_ca = (os.getenv("REQUESTS_CA_BUNDLE") or "").strip()
        if not req_ca or not req_ca.isascii() or not Path(req_ca).is_file():
            os.environ["REQUESTS_CA_BUNDLE"] = safe_path
        ssl_ca = (os.getenv("SSL_CERT_FILE") or "").strip()
        if not ssl_ca or not ssl_ca.isascii() or not Path(ssl_ca).is_file():
            os.environ["SSL_CERT_FILE"] = safe_path
    return safe_path


def load_config(env_path: Path | None = None, *, require_token: bool = True) -> BotConfig:
    """Load configuration from .env and environment variables."""
    ensure_ascii_ca_bundle()
    target_env = env_path or (BASE_DIR / ".env")
    if target_env.is_file():
        load_dotenv(dotenv_path=target_env, override=False)
    else:
        load_dotenv(override=False)

    token = (os.getenv("TELEGRAM_BOT_TOKEN") or os.getenv("BOT_TOKEN") or "").strip()
    if require_token and not token:
        raise RuntimeError(
            "Не задан TELEGRAM_BOT_TOKEN! Скопируйте .env.example в .env и вставьте токен от @BotFather."
        )

    cookies_file = _resolve_optional_file(os.getenv("TIKTOK_COOKIES_FILE"), fallback_name="cookies.txt")
    youtube_cookies_file = _resolve_optional_file(
        os.getenv("YTDLP_COOKIES_FILE") or os.getenv("YOUTUBE_COOKIES_FILE"),
        fallback_name="cookies.txt",
    )
    instagram_cookies_file = _resolve_optional_file(
        os.getenv("INSTAGRAM_COOKIES_FILE") or os.getenv("YTDLP_COOKIES_FILE"),
        fallback_name="cookies.txt",
    )
    spotify_id = (os.getenv("SPOTIFY_CLIENT_ID") or "").strip() or None
    spotify_secret = (os.getenv("SPOTIFY_CLIENT_SECRET") or "").strip() or None
    ad_text = (os.getenv("AD_TEXT") or "").strip() or DEFAULT_AD_TEXT
    ad_url = (os.getenv("AD_URL") or "").strip() or None

    return BotConfig(
        telegram_token=token,
        show_captions=_parse_bool(os.getenv("SHOW_CAPTIONS"), default=True),
        max_concurrent_downloads=_parse_int(os.getenv("MAX_CONCURRENT_DOWNLOADS"), 4, min_value=1, max_value=16),
        max_upload_mb=_parse_int(os.getenv("MAX_UPLOAD_MB"), 49, min_value=10, max_value=50),
        cookies_file=cookies_file,
        youtube_cookies_file=youtube_cookies_file,
        instagram_cookies_file=instagram_cookies_file,
        spotify_client_id=spotify_id,
        spotify_client_secret=spotify_secret,
        max_playlist_songs=_parse_int(os.getenv("MAX_PLAYLIST_SONGS"), 10, min_value=1, max_value=50),
        ffmpeg_path=discover_ffmpeg(),
        twister_interval_hours=_parse_float(os.getenv("TWISTER_INTERVAL_HOURS"), 4.0, min_value=0.01, max_value=168.0),
        twister_auto_subscribe=_parse_bool(os.getenv("TWISTER_AUTO_SUBSCRIBE"), default=True),
        twister_chat_ids=_parse_chat_ids(os.getenv("TWISTER_CHAT_IDS")),
        twister_state_file=_resolve_state_path(
            os.getenv("TWISTER_STATE_FILE"),
            default_rel="data/twister_state.json",
        ),
        ad_enabled=_parse_bool(os.getenv("AD_ENABLED"), default=True),
        ad_text=ad_text,
        ad_url=ad_url,
        tno_cards_dir=_resolve_state_path(os.getenv("TNO_CARDS_DIR"), default_rel="cards"),
        tno_state_file=_resolve_state_path(
            os.getenv("TNO_STATE_FILE"),
            default_rel="data/tno_cards_state.json",
        ),
        tno_roll_cooldown_sec=_parse_int(os.getenv("TNO_ROLL_COOLDOWN_SEC"), 0, min_value=0, max_value=86400),
        admin_user_ids=_parse_chat_ids(os.getenv("ADMIN_USER_IDS") or os.getenv("ADMIN_CHAT_IDS")),
        suggestions_dir=_resolve_state_path(
            os.getenv("SUGGESTIONS_DIR"),
            default_rel="data/suggestions",
        ),
        suggest_auto_approve=_parse_bool(os.getenv("SUGGEST_AUTO_APPROVE"), default=False),
    )
