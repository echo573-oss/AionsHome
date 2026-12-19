import hashlib

import asset_manifest
from asset_manifest import get_client_asset_manifest
from config import BASE_DIR, PUBLIC_DIR


def test_client_asset_manifest_is_content_addressed():
    manifest = get_client_asset_manifest()
    assert manifest["schema"] == 2
    assert len(manifest["version"]) == 20
    assert "/static/chat.js" in manifest["files"]
    assert "/public/AIIcon.png" in manifest["files"]

    chat_js = BASE_DIR / "static" / "chat.js"
    expected = hashlib.sha256(chat_js.read_bytes()).hexdigest()
    assert manifest["files"]["/static/chat.js"]["sha256"] == expected


def test_client_asset_manifest_excludes_large_user_content_but_includes_app_documents():
    manifest = get_client_asset_manifest()
    paths = set(manifest["files"])
    assert not any(path.startswith("/public/wallpaper/") for path in paths)
    assert "/" in paths
    assert "/memory" in paths
    assert "/app-supervision" in paths
    assert "/moments" in paths
    assert all((PUBLIC_DIR / path.removeprefix("/public/")).is_file()
               for path in paths if path.startswith("/public/"))


def test_english_corner_document_route_is_content_addressed():
    manifest = get_client_asset_manifest()
    entry = manifest["files"]["/english-corner"]
    document = BASE_DIR / "static" / "english-corner.html"

    assert entry["category"] == "document"
    assert entry["content_type"] == "text/html"
    assert entry["sha256"] == hashlib.sha256(document.read_bytes()).hexdigest()


def test_nested_markdown_vendor_is_in_the_verified_frontend_cache():
    manifest = get_client_asset_manifest()
    asset_path = "/static/vendor/markdown-it-15.0.1.min.js"
    entry = manifest["files"][asset_path]
    assert entry["category"] == "frontend"
    assert entry["sha256"] == hashlib.sha256(
        (BASE_DIR / asset_path.lstrip("/")).read_bytes()
    ).hexdigest()


def test_page_specific_scripts_stay_verified_without_blocking_activation():
    files = get_client_asset_manifest()["files"]
    for asset_path in ("/static/three.min.js", "/static/vendor/strudel-1.3.0/strudel.js"):
        script = (BASE_DIR / asset_path.lstrip("/")).read_bytes()
        assert files[asset_path]["category"] == "on_demand"
        assert files[asset_path]["sha256"] == hashlib.sha256(script).hexdigest()
        assert files[asset_path]["size"] == len(script)
    assert files["/static/chat.js"]["category"] == "frontend"
    assert files["/static/chatroom.js"]["category"] == "frontend"
    assert files["/ghost-forest"]["category"] == "document"
    assert files["/static/composition-player.html"]["category"] == "document"


def test_changing_only_asset_category_updates_manifest_version(monkeypatch, tmp_path):
    static_dir = tmp_path / "static"
    static_dir.mkdir()
    (static_dir / "three.min.js").write_bytes(b"window.ready = true;")
    monkeypatch.setattr(asset_manifest, "BASE_DIR", tmp_path)
    monkeypatch.setattr(asset_manifest, "PUBLIC_DIR", tmp_path / "public")
    monkeypatch.setattr(asset_manifest, "_CACHED_SIGNATURE", None)
    monkeypatch.setattr(asset_manifest, "_CACHED_MANIFEST", None)

    with monkeypatch.context() as previous_policy:
        previous_policy.setattr(asset_manifest, "_ON_DEMAND_SCRIPTS", frozenset())
        before = get_client_asset_manifest()
    after = get_client_asset_manifest()

    asset_path = "/static/three.min.js"
    assert before["files"][asset_path]["category"] == "frontend"
    assert after["files"][asset_path] == {**before["files"][asset_path], "category": "on_demand"}
    assert before["version"] != after["version"]
    assert get_client_asset_manifest() is after


def test_music_samples_are_verified_but_do_not_block_frontend_startup():
    files = get_client_asset_manifest()['files']
    path = '/static/vendor/strudel-1.3.0/samples/piano/C4v8.mp3'
    assert files[path]['category'] == 'audio'
    assert files[path]['sha256'] == hashlib.sha256((BASE_DIR / path.lstrip('/')).read_bytes()).hexdigest()


def test_home_board_notice_script_is_cached_with_frontend_bundle():
    notice = BASE_DIR.parent / 'AionsHome-Visitor-Lounge' / 'src' / 'visitor_lounge' / 'assets' / 'home_board_notice.js'
    if not notice.is_file():
        return
    files = get_client_asset_manifest()['files']
    entry = files['/lounge-board/assets/home_board_notice.js']
    assert entry['category'] == 'frontend'
    assert entry['sha256'] == hashlib.sha256(notice.read_bytes()).hexdigest()
