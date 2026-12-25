from __future__ import annotations

from pathlib import Path
import pytest

from src.config import ensure_ascii_ca_bundle, load_config
from src.handlers import AudioLinkCache, build_caption
from src.tiktok import (
    DownloadedTikTok,
    MediaKind,
    TikTokDownloader,
    TikTokDownloadError,
    extract_tiktok_urls,
    is_watermarked_format,
    pick_clean_formats,
)


def test_extract_tiktok_urls() -> None:
    text = (
        "Смотри ролик https://vm.tiktok.com/ZM6abc123/ и ещё "
        "https://www.tiktok.com/@user/video/7106594312292453675?is_from_webapp=1, "
        "повтор https://vm.tiktok.com/ZM6abc123/"
    )
    urls = extract_tiktok_urls(text)
    assert urls == [
        "https://vm.tiktok.com/ZM6abc123/",
        "https://www.tiktok.com/@user/video/7106594312292453675?is_from_webapp=1",
    ]
    assert extract_tiktok_urls("https://youtube.com/watch?v=123") == []


def test_pick_clean_formats_excludes_watermarked_and_prefers_h264() -> None:
    formats = [
        {"format_id": "download", "format_note": "watermarked", "vcodec": "h264", "acodec": "aac", "url": "https://wm", "height": 1920, "ext": "mp4"},
        {"format_id": "bytevc1_1080", "format_note": None, "vcodec": "h265", "acodec": "aac", "url": "https://h265", "height": 1920, "tbr": 1200, "ext": "mp4"},
        {"format_id": "h264_540", "format_note": None, "vcodec": "h264", "acodec": "aac", "url": "https://h264", "height": 1024, "tbr": 900, "ext": "mp4"},
        {"format_id": "huge_h264", "format_note": None, "vcodec": "h264", "acodec": "aac", "url": "https://huge", "height": 1920, "filesize": 60 * 1024 * 1024, "ext": "mp4"},
        {"format_id": "audio", "format_note": None, "vcodec": "none", "acodec": "mp4", "url": "https://aud"},
    ]
    assert is_watermarked_format(formats[0]) is True
    assert is_watermarked_format(formats[2]) is False

    picked = pick_clean_formats(formats, max_bytes=49 * 1024 * 1024)
    ids = [f["format_id"] for f in picked]
    assert "download" not in ids
    assert "huge_h264" not in ids
    assert "audio" not in ids
    assert ids[0] == "h264_540"
    assert ids[1] == "bytevc1_1080"


def test_audio_link_cache_and_caption() -> None:
    cache = AudioLinkCache(ttl_seconds=60, max_items=2)
    t1 = cache.put("https://cdn/1.mp3", "Song 1")
    t2 = cache.put("https://cdn/2.mp3", "Song 2")
    assert cache.get(t1) == ("https://cdn/1.mp3", "Song 1")
    assert cache.get(t2) == ("https://cdn/2.mp3", "Song 2")

    item = DownloadedTikTok(kind=MediaKind.VIDEO, url="https://tiktok.com/x", title="Test <tag>", author="@creator")
    cap = build_caption(item)
    assert cap is not None
    assert "@creator" in cap
    assert "&lt;tag&gt;" in cap


def test_load_config_defaults(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("BOT_TOKEN", raising=False)
    cfg = load_config(env_path=tmp_path / "missing.env", require_token=False)
    assert cfg.max_upload_mb == 49
    assert cfg.show_captions is True


class _FakeStreamContent:
    def __init__(self, payload: bytes) -> None:
        self._payload = payload

    async def iter_chunked(self, size: int):
        yield self._payload


class _FakeHTTPResponse:
    def __init__(self, *, status: int = 200, body: bytes = b"", json_data: dict | None = None) -> None:
        self.status = status
        self.content_length = len(body) if body else None
        self.content = _FakeStreamContent(body)
        self._json = json_data or {}

    async def json(self) -> dict:
        return self._json

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        return None


class _FakeSession:
    def __init__(self, video_bytes: bytes = b"fake-mp4-data") -> None:
        self.closed = False
        self.video_bytes = video_bytes

    def get(self, url: str, **kwargs):
        return _FakeHTTPResponse(status=200, body=self.video_bytes)

    def post(self, url: str, **kwargs):
        return _FakeHTTPResponse(
            status=200,
            json_data={
                "code": 0,
                "data": {
                    "title": "Fallback Clip",
                    "author": {"unique_id": "author_name"},
                    "duration": 12,
                    "hdplay": "https://cdn.example/hd.mp4",
                    "hd_size": 1000,
                    "music": "https://cdn.example/music.mp3",
                },
            },
        )


@pytest.mark.asyncio
async def test_downloader_ytdlp_and_tikwm_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    downloader = TikTokDownloader(session=_FakeSession())  # type: ignore[arg-type]

    def fake_ytdlp_download(self, url: str, temp_dir: Path) -> DownloadedTikTok:
        video = temp_dir / "tiktok_0.mp4"
        video.write_bytes(b"\x00\x00\x00 ftypisomtest")
        return DownloadedTikTok(
            kind=MediaKind.VIDEO,
            url=url,
            title="Clean TikTok",
            author="tester",
            duration=15,
            width=576,
            height=1024,
            video_path=video,
            audio_url="https://audio.mp3",
            temp_dir=temp_dir,
        )

    monkeypatch.setattr(TikTokDownloader, "_extract_and_download_ytdlp_sync", fake_ytdlp_download)
    res = await downloader.download("https://www.tiktok.com/@tester/video/123")
    try:
        assert res.kind == MediaKind.VIDEO
        assert res.video_path is not None and res.video_path.is_file()
        assert res.audio_url == "https://audio.mp3"
    finally:
        temp_dir = res.temp_dir
        res.cleanup()
        assert temp_dir is not None and not temp_dir.exists()

    # Fallback to TikWM when yt-dlp raises
    def broken_extract(self, url: str, temp_dir: Path):
        raise TikTokDownloadError("blocked")

    monkeypatch.setattr(TikTokDownloader, "_extract_and_download_ytdlp_sync", broken_extract)
    res_fb = await downloader.download("https://vm.tiktok.com/ZM6abc123/")
    try:
        assert res_fb.kind == MediaKind.VIDEO
        assert res_fb.title == "Fallback Clip"
        assert res_fb.author == "author_name"
        assert res_fb.video_path is not None and res_fb.video_path.is_file()
    finally:
        res_fb.cleanup()


def test_ensure_ascii_ca_bundle_handles_non_ascii_certifi(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    non_ascii_dir = tmp_path / "Документы"
    non_ascii_dir.mkdir()
    fake_ca = non_ascii_dir / "cacert.pem"
    fake_ca.write_text("FAKE-CA-BUNDLE", encoding="utf-8")

    isolated_local = tmp_path / "localappdata"
    isolated_temp = tmp_path / "tempdir"
    isolated_local.mkdir()
    isolated_temp.mkdir()

    monkeypatch.delenv("CURL_CA_BUNDLE", raising=False)
    monkeypatch.delenv("REQUESTS_CA_BUNDLE", raising=False)
    monkeypatch.delenv("SSL_CERT_FILE", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(isolated_local))
    monkeypatch.setattr("tempfile.gettempdir", lambda: str(isolated_temp))

    import certifi

    monkeypatch.setattr(certifi, "where", lambda: str(fake_ca))
    resolved = ensure_ascii_ca_bundle()
    assert resolved is not None
    assert resolved.isascii()
    assert Path(resolved).is_file()
    assert Path(resolved).parent == isolated_local / "telegram-tiktok-bot"
    assert Path(resolved).read_text(encoding="utf-8") == "FAKE-CA-BUNDLE"

