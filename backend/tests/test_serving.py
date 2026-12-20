"""The backend serves the built dashboard (or a helpful page when it is not built)."""

from fastapi.testclient import TestClient

from app.main import create_app
from tests.conftest import make_settings, sign_in


def _dist(tmp_path):
    d = tmp_path / "dist"
    (d / "assets").mkdir(parents=True)
    (d / "index.html").write_text('<!doctype html><div id="root"></div><script type="module" src="/assets/app.js"></script>')
    (d / "assets" / "app.js").write_text("console.log('ok')")
    (d / "assets" / "app.css").write_text("body{}")
    (d / "assets" / "font.woff2").write_bytes(b"wOF2")
    return d


def test_serves_dashboard_with_correct_types(tmp_path):
    d = _dist(tmp_path)
    with TestClient(create_app(make_settings(tmp_path, frontend_dist=str(d)))) as c:
        r = c.get("/")
        assert r.status_code == 200 and 'id="root"' in r.text and r.headers["cache-control"] == "no-cache"
        js = c.get("/assets/app.js")
        assert js.status_code == 200 and js.headers["content-type"].startswith("text/javascript")
        assert "immutable" in js.headers["cache-control"]
        assert c.get("/assets/app.css").headers["content-type"].startswith("text/css")
        assert c.get("/assets/font.woff2").headers["content-type"] == "font/woff2"
        assert 'id="root"' in c.get("/training").text          # client-side route
        assert c.get("/assets/missing.js").status_code == 404
        assert c.get("/api/v1/system/status").status_code == 401   # session required
        sign_in(c)
        assert c.get("/api/v1/does-not-exist").status_code == 404
        assert c.get("/api/v1/system/status").status_code == 200
        assert c.get("/../backend/app/main.py").status_code in (200, 404)
        assert "FastAPI" not in c.get("/..%2F..%2Fbackend%2Fapp%2Fmain.py").text


def test_helpful_page_when_not_built_and_pickup_after_build(tmp_path):
    d = tmp_path / "later"
    with TestClient(create_app(make_settings(tmp_path, frontend_dist=str(d)))) as c:
        r = c.get("/")
        assert r.status_code == 503 and "npm.cmd run build" in r.text and "start.cmd" in r.text
        assert c.get("/health").status_code == 200
        built = _dist(tmp_path)
        built.rename(d)
        assert 'id="root"' in c.get("/").text                 # no restart needed
