from fastapi import FastAPI
from fastapi.testclient import TestClient

from media_transport import MediaAwareGZipMiddleware
from routes import settings


def test_expressive_audio_keeps_byte_ranges_without_compression(monkeypatch, tmp_path):
    keepsakes = tmp_path / "keepsakes"
    keepsakes.mkdir()
    cache = tmp_path / "cache"
    cache.mkdir()
    recording = bytes(range(256)) * 48
    (keepsakes / "new_expressive.mp3").write_bytes(recording)
    (cache / "legacy_expressive.mp3").write_bytes(recording)
    (cache / "ordinary.mp3").write_bytes(recording)
    monkeypatch.setattr(settings, "EXPRESSIVE_VOICE_DIR", keepsakes)
    monkeypatch.setattr(settings, "TTS_CACHE_DIR", cache)

    app = FastAPI()
    app.include_router(settings.router)
    app.add_middleware(MediaAwareGZipMiddleware, minimum_size=1000, compresslevel=5)

    @app.get("/transport-test/json")
    def ordinary_payload():
        return {"body": "value" * 2048}

    encoding = {"Accept-Encoding": "br, gzip"}
    with TestClient(app) as client:
        for clip in ("new_expressive", "legacy_expressive"):
            url = f"/api/tts/audio/{clip}"
            head = client.head(url, headers=encoding)
            assert head.status_code == 200
            assert head.headers["accept-ranges"] == "bytes"
            assert head.headers["content-length"] == str(len(recording))
            assert "no-transform" in head.headers["cache-control"]

            ranged = client.get(url, headers={**encoding, "Range": "bytes=100-4195"})
            assert ranged.status_code == 206
            assert ranged.headers["content-range"] == f"bytes 100-4195/{len(recording)}"
            assert ranged.headers["content-length"] == "4096"
            assert "content-encoding" not in ranged.headers
            assert ranged.headers["cache-control"] == "private, no-store, no-transform"
            assert ranged.content == recording[100:4196]

            full = client.get(url, headers=encoding)
            assert full.status_code == 200
            assert "content-encoding" not in full.headers
            assert full.content == recording

        ordinary = client.get("/api/tts/audio/ordinary", headers=encoding)
        assert ordinary.status_code == 200
        assert ordinary.headers["content-encoding"] == "gzip"
        assert "cache-control" not in ordinary.headers
        assert client.get("/transport-test/json", headers=encoding).headers["content-encoding"] == "gzip"
