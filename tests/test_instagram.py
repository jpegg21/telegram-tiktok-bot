from __future__ import annotations

from pathlib import Path
import pytest

from src.config import load_config
from src.handlers import AudioLinkCache, build_caption
from src.instagram import (
    InstagramDownloadError,
    InstagramDownloader,
    extract_instagram_urls,
    extract_shortcode,
    parse_instagram_embed_html,
)
from src.tiktok import MediaKind


def test_extract_instagram_urls_and_shortcode() -> None:
    text = (
        "Глянь https://www.instagram.com/reel/C8AbCdEf123/?igsh=MWRtest123 и "
        "https://instagram.com/some_user/reels/XyZ987_65/?utm_source=ig_web_copy_link, "
        "ещё https://instagr.am/p/PostCode1/ и повтор https://www.instagram.com/reel/C8AbCdEf123/?igsh=other "
        "и https://www.instagram.com/share/reel/BAA123xyz/ и профиль https://www.instagram.com/durov/"
    )
    urls = extract_instagram_urls(text)
    assert urls == [
        "https://www.instagram.com/reel/C8AbCdEf123/",
        "https://instagram.com/some_user/reels/XyZ987_65/",
        "https://instagr.am/p/PostCode1/",
        "https://www.instagram.com/share/reel/BAA123xyz/",
    ]
    assert extract_shortcode(urls[0]) == "C8AbCdEf123"
    assert extract_shortcode(urls[1]) == "XyZ987_65"
    assert extract_shortcode(urls[2]) == "PostCode1"
    assert extract_instagram_urls("https://vm.tiktok.com/ZM6abc123/") == []


def test_parse_instagram_embed_html_extracts_clean_video_and_meta() -> None:
    sample_html = r"""
    <html>
      <div class="Header"><span class="UsernameText">creator_name</span></div>
      <div class="Caption"><span>Смешной рилс &amp; мем</span></div>
      <script>
        window.__data = {"dimensions":{"height":1920,"width":1080},"video_url":"https:\/\/scontent.cdninstagram.com\/v\/t50.2886-16\/video.mp4?efg=1\u0026oe=2"};
      </script>
    </html>
    """
    parsed = parse_instagram_embed_html(sample_html, url="https://www.instagram.com/reel/ABC/")
    assert parsed is not None
    assert parsed["video_url"] == "https://scontent.cdninstagram.com/v/t50.2886-16/video.mp4?efg=1&oe=2"
    assert parsed["author"] == "creator_name"
    assert parsed["title"] == "Смешной рилс & мем"
    assert parsed["width"] == 1080
    assert parsed["height"] == 1920
    assert parse_instagram_embed_html("<div>no video here</div>", url="https://instagram.com/p/X/") is None


def test_audio_link_cache_prunes_sources() -> None:
    cache = AudioLinkCache(ttl_seconds=60, max_items=2)
    t1 = cache.put("https://cdn/1.m4a", "IG 1", source="instagram")
    t2 = cache.put("https://cdn/2.mp3", "TT 2", source="tiktok")
    assert cache.get_source(t1) == "instagram"
    assert cache.get_source(t2) == "tiktok"
    t3 = cache.put("https://cdn/3.m4a", "IG 3", source="instagram")
    assert cache.get(t1) is None
    assert t1 not in cache._sources
    assert cache.get_source(t3) == "instagram"


class _FakeStreamContent:
    def __init__(self, payload: bytes) -> None:
        self._payload = payload

    async def iter_chunked(self, size: int):
        yield self._payload


class _FakeHTTPResponse:
    def __init__(self, *, status: int = 200, body: bytes = b"", text_body: str = "", url: str = "") -> None:
        self.status = status
        self.content_length = len(body) if body else None
        self.content = _FakeStreamContent(body)
        self._text = text_body
        self.url = url

    async def text(self) -> str:
        return self._text

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False


class _FakeSession:
    def __init__(self, embed_html: str, video_bytes: bytes) -> None:
        self.closed = False
        self.embed_html = embed_html
        self.video_bytes = video_bytes
        self.requested_urls: list[str] = []

    def get(self, url: str, **kwargs):
        self.requested_urls.append(url)
        if "/embed/" in url:
            return _FakeHTTPResponse(text_body=self.embed_html, url=url)
        return _FakeHTTPResponse(body=self.video_bytes, url=url)


@pytest.mark.asyncio
async def test_instagram_downloader_ytdlp_muxed_and_cleanup(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_video = b"clean-instagram-mp4"

    class _FakeResp:
        headers = {"Content-Length": str(len(fake_video))}

        def __init__(self) -> None:
            self._pos = 0

        def read(self, n: int) -> bytes:
            chunk = fake_video[self._pos : self._pos + n]
            self._pos += len(chunk)
            return chunk

        def close(self) -> None:
            pass

    class _FakeYDL:
        def __init__(self, opts):
            self.opts = opts

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def extract_info(self, url, download=False):
            return {
                "title": "IG Reel Test",
                "uploader": "reel_author",
                "duration": 18,
                "webpage_url": url,
                "formats": [
                    {
                        "format_id": "mux_h264",
                        "vcodec": "avc1",
                        "acodec": "mp4a",
                        "ext": "mp4",
                        "height": 1080,
                        "width": 608,
                        "url": "https://cdninstagram.example/clean.mp4",
                    },
                    {
                        "format_id": "dash_aud",
                        "vcodec": "none",
                        "acodec": "mp4a",
                        "url": "https://cdninstagram.example/audio.m4a",
                    },
                ],
            }

        def urlopen(self, req):
            return _FakeResp()

    monkeypatch.setattr("src.instagram.yt_dlp.YoutubeDL", _FakeYDL)
    dl = InstagramDownloader(max_upload_mb=49)
    result = await dl.download("https://www.instagram.com/reel/Abc123/")
    try:
        assert result.kind == MediaKind.VIDEO
        assert result.author == "reel_author"
        assert result.title == "IG Reel Test"
        assert result.audio_url == "https://cdninstagram.example/audio.m4a"
        assert result.video_path is not None and result.video_path.read_bytes() == fake_video
        caption = build_caption(result)
        assert caption is not None and "@reel_author" in caption
    finally:
        temp_dir = result.temp_dir
        result.cleanup()
        if temp_dir is not None:
            assert not temp_dir.exists()


@pytest.mark.asyncio
async def test_instagram_downloader_embed_fallback_and_oversized(monkeypatch: pytest.MonkeyPatch) -> None:
    class _FailingYDL:
        def __init__(self, opts):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def extract_info(self, url, download=False):
            raise RuntimeError("Instagram sent an empty media response")

    monkeypatch.setattr("src.instagram.yt_dlp.YoutubeDL", _FailingYDL)

    embed_html = '<script>{"video_url":"https:\\/\\/cdninstagram.example\\/embed_clean.mp4","username":"ig_user"}</script><div class="Caption">Cool Reel</div>'
    session = _FakeSession(embed_html=embed_html, video_bytes=b"embed-mp4-bytes")
    dl = InstagramDownloader(max_upload_mb=49, session=session)  # type: ignore[arg-type]

    res = await dl.download("https://www.instagram.com/reel/EmbedCode99/")
    try:
        assert res.kind == MediaKind.VIDEO
        assert res.author == "ig_user"
        assert res.title == "Cool Reel"
        assert res.video_path is not None and res.video_path.read_bytes() == b"embed-mp4-bytes"
        assert any("/p/EmbedCode99/embed/captioned/" in u for u in session.requested_urls)
    finally:
        res.cleanup()

    oversized_session = _FakeSession(embed_html=embed_html, video_bytes=b"x" * (2 * 1024 * 1024))
    dl_small = InstagramDownloader(max_upload_mb=1, session=oversized_session)  # type: ignore[arg-type]
    with pytest.raises(InstagramDownloadError):
        await dl_small.download("https://www.instagram.com/reel/EmbedCode99/")


def test_load_config_instagram_cookies(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cookie_file = tmp_path / "ig_cookies.txt"
    cookie_file.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:test")
    monkeypatch.setenv("INSTAGRAM_COOKIES_FILE", str(cookie_file))
    cfg = load_config(env_path=tmp_path / "missing.env", require_token=True)
    assert cfg.instagram_cookies_file == str(cookie_file)
