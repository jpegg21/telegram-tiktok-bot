from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import aiohttp
import pytest

from src.config import load_config
from src.music import (
    MusicDownloadError,
    MusicDownloader,
    SongCandidate,
    VideoQualityOption,
    YouTubeMediaInfo,
    extract_youtube_urls,
    format_duration,
    has_any_url,
    is_youtube_music_url,
    is_youtube_playlist_url,
    is_youtube_shorts_url,
    score_spotify_candidate,
)
from src.music_handlers import (
    SearchSelectionCache,
    build_audio_filename,
    build_search_keyboard,
    build_youtube_choice_keyboard,
)
from src.spotify import SpotifyError, SpotifyResolver, extract_spotify_inputs, parse_spotify_target


def test_extract_spotify_inputs_and_targets() -> None:
    text = (
        "Слушай https://open.spotify.com/intl-ru/track/4cOdK2wGLETKBW3PvgPWqT?si=123, "
        "и альбом https://open.spotify.com/album/12345abcde! "
        "Еще spotify:playlist:37i9dQZF1DXcBWIGoYBM5M и https://spotify.link/abcXYZ "
        "повтор https://open.spotify.com/intl-ru/track/4cOdK2wGLETKBW3PvgPWqT?si=123"
    )
    items = extract_spotify_inputs(text)
    assert len(items) == 4
    assert parse_spotify_target(items[0]) == ("track", "4cOdK2wGLETKBW3PvgPWqT")
    assert parse_spotify_target(items[1]) == ("album", "12345abcde")
    assert parse_spotify_target(items[2]) == ("playlist", "37i9dQZF1DXcBWIGoYBM5M")
    assert items[3] == "https://spotify.link/abcXYZ"


def test_extract_youtube_urls_and_playlist_detection() -> None:
    text = (
        "Клип https://www.youtube.com/watch?v=dQw4w9WgXcQ&list=RDdQw4w9WgXcQ, "
        "музыка https://music.youtube.com/watch?v=jNQXAC9IVRw. "
        "Плейлист: https://www.youtube.com/playlist?list=PL12345 "
        "и https://youtu.be/dQw4w9WgXcQ! "
        "ТикТок https://vm.tiktok.com/ZM123/ не берем."
    )
    urls = extract_youtube_urls(text)
    assert urls == [
        "https://www.youtube.com/watch?v=dQw4w9WgXcQ&list=RDdQw4w9WgXcQ",
        "https://music.youtube.com/watch?v=jNQXAC9IVRw",
        "https://www.youtube.com/playlist?list=PL12345",
        "https://youtu.be/dQw4w9WgXcQ",
    ]
    assert is_youtube_playlist_url(urls[0]) is False
    assert is_youtube_playlist_url(urls[1]) is False
    assert is_youtube_playlist_url(urls[2]) is True
    assert is_youtube_playlist_url(urls[3]) is False
    assert has_any_url("просто название трека") is False
    assert has_any_url("https://example.com") is True


def test_score_spotify_candidate_prefers_official_duration_match() -> None:
    candidates = [
        {"title": "Song (Slowed + Reverb)", "channel": "Random", "duration": 260},
        {"title": "Song", "channel": "Artist - Topic", "duration": 210},
        {"title": "Song (1 hour loop)", "channel": "Loops", "duration": 3600},
    ]
    best = max(
        candidates,
        key=lambda c: score_spotify_candidate(c, target_title="Song", target_duration=212),
    )
    assert best["title"] == "Song"
    assert best["channel"] == "Artist - Topic"


class _FakeResponse:
    def __init__(self, *, status: int = 200, text_body: str = "", json_body: dict | None = None, url: str = "") -> None:
        self.status = status
        self._text = text_body
        self._json = json_body or {}
        self.url = url

    async def text(self) -> str:
        return self._text

    async def json(self) -> dict:
        return self._json

    async def __aenter__(self) -> _FakeResponse:
        return self

    async def __aexit__(self, *args: object) -> None:
        return None


class _FakeSession:
    def __init__(self, responses: dict[str, _FakeResponse]) -> None:
        self.responses = responses
        self.closed = False

    def get(self, url: str, **kwargs: object) -> _FakeResponse:
        return self.responses[url]

    async def close(self) -> None:
        self.closed = True


@pytest.mark.asyncio
async def test_spotify_resolver_embed_track_and_playlist() -> None:
    track_payload = {
        "props": {
            "pageProps": {
                "state": {
                    "data": {
                        "entity": {
                            "name": "Never Gonna Give You Up",
                            "artists": [{"name": "Rick Astley"}],
                            "duration": 213000,
                            "uri": "spotify:track:4cOdK2wGLETKBW3PvgPWqT",
                            "visualIdentity": {
                                "image": [
                                    {"url": "https://img/64.jpg", "maxWidth": 64},
                                    {"url": "https://img/300.jpg", "maxWidth": 300},
                                    {"url": "https://img/640.jpg", "maxWidth": 640},
                                ]
                            },
                        }
                    }
                }
            }
        }
    }
    playlist_payload = {
        "props": {
            "pageProps": {
                "state": {
                    "data": {
                        "entity": {
                            "title": "Test Playlist",
                            "trackList": [
                                {"title": "Track One", "subtitle": "Artist\xa0A", "duration": 180000, "uri": "spotify:track:t1"},
                                {"title": "Track Two", "subtitle": "Artist B", "duration": 190000, "uri": "spotify:track:t2"},
                                {"title": "Track Three", "subtitle": "Artist C", "duration": 200000, "uri": "spotify:track:t3"},
                            ],
                        }
                    }
                }
            }
        }
    }

    fake_session = _FakeSession(
        {
            "https://open.spotify.com/embed/track/4cOdK2wGLETKBW3PvgPWqT": _FakeResponse(
                text_body=f'<html><script id="__NEXT_DATA__">{json.dumps(track_payload)}</script></html>'
            ),
            "https://open.spotify.com/embed/playlist/pl123": _FakeResponse(
                text_body=f'<html><script id="__NEXT_DATA__">{json.dumps(playlist_payload)}</script></html>'
            ),
            "https://open.spotify.com/embed/track/missing": _FakeResponse(status=404),
        }
    )

    resolver = SpotifyResolver(max_playlist_items=2, session=fake_session)  # type: ignore[arg-type]
    track_col = await resolver.resolve("https://open.spotify.com/track/4cOdK2wGLETKBW3PvgPWqT")
    assert track_col.kind == "track"
    assert len(track_col.tracks) == 1
    assert track_col.tracks[0].title == "Never Gonna Give You Up"
    assert track_col.tracks[0].artist == "Rick Astley"
    assert track_col.tracks[0].duration == 213
    assert track_col.tracks[0].thumbnail == "https://img/300.jpg"

    pl_col = await resolver.resolve("spotify:playlist:pl123")
    assert pl_col.kind == "playlist"
    assert pl_col.title == "Test Playlist"
    assert len(pl_col.tracks) == 2
    assert pl_col.truncated_count == 1
    assert pl_col.tracks[0].artist == "Artist A"

    with pytest.raises(SpotifyError):
        await resolver.resolve("https://open.spotify.com/track/missing")


@pytest.mark.asyncio
async def test_music_downloader_download_and_cleanup() -> None:
    downloader = MusicDownloader(max_upload_mb=1, max_playlist_songs=5)

    def fake_run_ydl(target: str, opts: dict, *, download: bool) -> dict | None:
        if download:
            out_file = Path(opts["outtmpl"].replace("%(ext)s", "m4a"))
            out_file.write_bytes(b"M4A_DATA" * 100)
            return {
                "title": "Cool Song",
                "channel": "Cool Band - Topic",
                "duration": 185,
                "_downloaded_filename": str(out_file),
            }
        return {
            "entries": [
                {"id": "vid1", "title": "Cool Song (Slowed)", "channel": "Random", "duration": 220},
                {"id": "vid2", "title": "Cool Song", "channel": "Cool Band - Topic", "duration": 185},
            ]
        }

    with patch.object(downloader, "_run_ydl", side_effect=fake_run_ydl):
        spotify_candidate = SongCandidate(
            title="Cool Song",
            url="",
            artist="Cool Band",
            duration=185,
            source="spotify",
            source_url="https://open.spotify.com/track/xyz",
        )
        downloaded = await downloader.download_song(spotify_candidate)
        temp_dir = downloaded.temp_dir
        assert downloaded.audio_path.is_file()
        assert downloaded.title == "Cool Song"
        assert downloaded.artist == "Cool Band"
        assert downloaded.source_url == "https://open.spotify.com/track/xyz"
        downloaded.cleanup()
        assert temp_dir is not None and not temp_dir.exists()


@pytest.mark.asyncio
async def test_music_downloader_rejects_oversized_and_cleans_up() -> None:
    downloader = MusicDownloader(max_upload_mb=1)

    def fake_big_ydl(target: str, opts: dict, *, download: bool) -> dict | None:
        out_file = Path(opts["outtmpl"].replace("%(ext)s", "m4a"))
        out_file.write_bytes(b"0" * (1024 * 1024 + 512))
        return {"title": "Huge Mix", "duration": 9999, "_downloaded_filename": str(out_file)}

    created_dirs: list[Path] = []
    real_mkdtemp = __import__("tempfile").mkdtemp

    def tracking_mkdtemp(prefix: str = "") -> str:
        d = Path(real_mkdtemp(prefix=prefix))
        created_dirs.append(d)
        return str(d)

    with (
        patch.object(downloader, "_run_ydl", side_effect=fake_big_ydl),
        patch("src.music.tempfile.mkdtemp", side_effect=tracking_mkdtemp),
    ):
        with pytest.raises(MusicDownloadError):
            await downloader.download_song(SongCandidate(title="Huge Mix", url="https://youtu.be/abc"))

    assert created_dirs and not created_dirs[0].exists()


def test_search_cache_filename_and_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cache = SearchSelectionCache(max_items=2, ttl_seconds=60.0)
    c1 = [SongCandidate(title="Song 1", url="https://youtu.be/1", artist="Artist", duration=95)]
    t1 = cache.put("q1", c1, user_id=10)
    t2 = cache.put("q2", c1, user_id=10)
    t3 = cache.put("q3", c1, user_id=10)
    assert cache.get(t1) is None  # evicted by max_items=2
    assert cache.pop(t2) is not None
    assert cache.get(t2) is None
    assert cache.get(t3) is not None

    kb = build_search_keyboard(t3, c1)
    assert kb.inline_keyboard[0][0].callback_data == f"msel:{t3}:0"
    assert kb.inline_keyboard[1][0].callback_data == f"msel:{t3}:cancel"

    assert build_audio_filename('Track: "One"?', "AC/DC", ".m4a") == "AC DC - Track One.m4a"
    assert format_duration(185) == "3:05"
    assert format_duration(3665) == "1:01:05"

    cookies = tmp_path / "yt_cookies.txt"
    cookies.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
    env_file = tmp_path / ".env"
    env_file.write_text("", encoding="utf-8")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:test")
    monkeypatch.setenv("SPOTIFY_CLIENT_ID", "sp_id")
    monkeypatch.setenv("SPOTIFY_CLIENT_SECRET", "sp_secret")
    monkeypatch.setenv("YTDLP_COOKIES_FILE", str(cookies))
    monkeypatch.setenv("MAX_PLAYLIST_SONGS", "15")

    cfg = load_config(env_path=env_file, require_token=True)
    assert cfg.spotify_client_id == "sp_id"
    assert cfg.spotify_client_secret == "sp_secret"
    assert cfg.youtube_cookies_file == str(cookies)
    assert cfg.max_playlist_songs == 15


def test_youtube_url_subtype_helpers() -> None:
    assert is_youtube_shorts_url("https://www.youtube.com/shorts/abc123") is True
    assert is_youtube_shorts_url("https://www.youtube.com/watch?v=abc123") is False
    assert is_youtube_music_url("https://music.youtube.com/watch?v=abc123") is True
    assert is_youtube_music_url("https://www.youtube.com/watch?v=abc123") is False


@pytest.mark.asyncio
async def test_inspect_youtube_options_respects_size_limit_and_shorts_aspect() -> None:
    downloader = MusicDownloader(max_upload_mb=49, ffmpeg_path="/usr/bin/ffmpeg")

    fake_formats = [
        {"format_id": "140", "ext": "m4a", "vcodec": "none", "acodec": "mp4a.40.2", "abr": 128, "filesize": 3_500_000, "url": "https://cdn/140"},
        {"format_id": "18", "ext": "mp4", "vcodec": "avc1.42001E", "acodec": "mp4a.40.2", "width": 640, "height": 360, "filesize": 12_000_000, "url": "https://cdn/18"},
        {"format_id": "135", "ext": "mp4", "vcodec": "avc1.4D401E", "acodec": "none", "width": 854, "height": 480, "filesize": 14_000_000, "url": "https://cdn/135"},
        {"format_id": "136", "ext": "mp4", "vcodec": "avc1.4D401F", "acodec": "none", "width": 1280, "height": 720, "filesize": 26_000_000, "url": "https://cdn/136"},
        # Vertical 1080p Short under limit (width=1080, height=1920 -> 1080p)
        {"format_id": "137", "ext": "mp4", "vcodec": "avc1.640028", "acodec": "none", "width": 1080, "height": 1920, "filesize": 55_000_000, "url": "https://cdn/137"},
    ]

    with patch.object(
        downloader,
        "_run_ydl",
        return_value={
            "id": "vid12345678",
            "title": "Demo Video",
            "channel": "Demo Channel - Topic",
            "duration": 213,
            "webpage_url": "https://www.youtube.com/watch?v=vid12345678",
            "formats": fake_formats,
        },
    ):
        media = await downloader.inspect_youtube_options("https://www.youtube.com/watch?v=vid12345678")

    # 1080p (55MB + 3.5MB) exceeds 49MB and must be filtered out; 720p, 480p, 360p remain.
    assert [opt.height for opt in media.video_options] == [720, 480, 360]
    assert media.video_options[0].format_spec == "136+140"
    assert media.video_options[0].estimated_bytes == 29_500_000
    assert media.audio_bytes == 3_500_000
    assert media.artist == "Demo Channel"

    kb = build_youtube_choice_keyboard("tok1", media, max_bytes=downloader.max_bytes)
    callbacks = [row[0].callback_data for row in kb.inline_keyboard]
    assert callbacks == ["ytv:tok1:0", "ytv:tok1:1", "ytv:tok1:2", "ytv:tok1:aud", "ytv:tok1:cancel"]

    # Vertical 1080p short fitting inside limit preserves 1080p quality key using min(width, height).
    short_formats = [
        {"format_id": "140", "ext": "m4a", "vcodec": "none", "acodec": "mp4a.40.2", "abr": 128, "filesize": 500_000, "url": "https://cdn/140"},
        {"format_id": "137", "ext": "mp4", "vcodec": "avc1.640028", "acodec": "none", "width": 1080, "height": 1920, "filesize": 8_000_000, "url": "https://cdn/137"},
    ]
    with patch.object(
        downloader,
        "_run_ydl",
        return_value={
            "id": "short123456",
            "title": "Vertical Short",
            "channel": "Creator",
            "duration": 30,
            "webpage_url": "https://www.youtube.com/shorts/short123456",
            "formats": short_formats,
        },
    ):
        short_media = await downloader.inspect_youtube_options("https://www.youtube.com/shorts/short123456")
    assert [opt.height for opt in short_media.video_options] == [1080]


@pytest.mark.asyncio
async def test_download_video_and_cleanup() -> None:
    downloader = MusicDownloader(max_upload_mb=5, ffmpeg_path="/usr/bin/ffmpeg")

    def fake_video_ydl(target: str, opts: dict, *, download: bool) -> dict | None:
        out_file = Path(opts["outtmpl"].replace("%(ext)s", "mp4"))
        out_file.write_bytes(b"MP4DATA" * 100)
        return {
            "id": "vid12345678",
            "title": "Cool Video",
            "channel": "Cool Creator",
            "duration": 42,
            "width": 1280,
            "height": 720,
            "webpage_url": "https://youtu.be/vid12345678",
            "_downloaded_filename": str(out_file),
        }

    with patch.object(downloader, "_run_ydl", side_effect=fake_video_ydl):
        downloaded = await downloader.download_video("https://youtu.be/vid12345678", format_spec="136+140")
        temp_dir = downloaded.temp_dir
        assert downloaded.video_path.is_file()
        assert downloaded.width == 1280
        assert downloaded.height == 720
        assert downloaded.duration == 42
        downloaded.cleanup()
        assert temp_dir is not None and not temp_dir.exists()

