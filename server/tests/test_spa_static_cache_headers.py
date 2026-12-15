import asyncio

from app.common.spa_static_files import SPAStaticFiles

SCOPE = {"method": "GET", "headers": []}


def make_app(tmp_path):
    (tmp_path / "assets").mkdir()
    (tmp_path / "assets" / "app-abc123.js").write_text("x", encoding="utf-8")
    (tmp_path / "index.html").write_text("<html></html>", encoding="utf-8")
    return SPAStaticFiles(directory=tmp_path, html=True, check_dir=False)


def test_hashed_asset_is_immutable(tmp_path):
    response = asyncio.run(make_app(tmp_path).get_response("assets/app-abc123.js", SCOPE))

    assert response.headers["Cache-Control"] == "public, max-age=31536000, immutable"


def test_index_html_is_no_cache(tmp_path):
    response = asyncio.run(make_app(tmp_path).get_response("index.html", SCOPE))

    assert response.headers["Cache-Control"] == "no-cache"


def test_spa_fallback_is_no_cache(tmp_path):
    response = asyncio.run(make_app(tmp_path).get_response("dashboard", SCOPE))

    assert response.headers["Cache-Control"] == "no-cache"
