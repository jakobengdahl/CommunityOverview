# covers: backend/config/theme.py, backend/api_host/system_routes.py, backend/api_host/middleware.py
"""Per-installation theme and branding from ``presentation.theme``."""

import json
import logging
import re
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin

import pytest
from fastapi.testclient import TestClient

from backend.api_host.config import AppConfig
from backend.api_host.server import create_app
from backend.config import config_loader
from backend.config.theme import (
    THEME_COLOR_DEFAULTS,
    THEME_COLOR_KEYS,
    low_contrast_pairs,
)

REPO = Path(__file__).resolve().parents[3]
LOGO = b'<svg xmlns="http://www.w3.org/2000/svg"><rect width="1" height="1"/></svg>'
FAVICON = b"\x89PNG\r\n\x1a\nfavicon"


def _theme_warnings(caplog):
    return [
        r.args
        for r in caplog.records
        if r.levelno == logging.WARNING and "presentation.theme" in r.msg
    ]


@pytest.fixture
def load_theme(tmp_path, monkeypatch):
    """Load a schema config with ``theme`` beside the branding files; reset after."""

    def load(theme):
        (tmp_path / "atlas.svg").write_bytes(LOGO)
        (tmp_path / "atlas-icon.png").write_bytes(FAVICON)
        config_path = tmp_path / "schema_config.json"
        config_path.write_text(
            json.dumps(
                {
                    "schema": {"node_types": {}, "relationship_types": {}},
                    "presentation": {"title": "Atlas", "theme": theme},
                }
            )
        )
        monkeypatch.setenv("SCHEMA_FILE", str(config_path))
        config_loader.reset_loader()
        return config_loader.get_presentation()

    yield load
    monkeypatch.delenv("SCHEMA_FILE", raising=False)
    config_loader.reset_loader()


@pytest.fixture
def client(tmp_path):
    web = tmp_path / "web"
    web.mkdir()
    (web / "index.html").write_text("<!doctype html>")
    manifest = REPO / "frontend/web/public/manifest.webmanifest"
    (web / "manifest.webmanifest").write_text(manifest.read_text())
    graph = tmp_path / "graph.json"
    graph.write_text('{"nodes": [], "edges": []}')
    config = AppConfig(
        graph_file=str(graph),
        web_static_path=str(web),
        widget_static_path=str(tmp_path / "widget"),
        sessions_dir=str(tmp_path / "sessions"),
        auth_enabled=True,
        auth_username="admin",
        auth_password="secret",
    )
    return TestClient(create_app(config))


def test_every_colour_key_names_a_token_declared_with_its_default():
    css = (REPO / "frontend/web/src/styles/tokens.css").read_text()
    declared = dict(re.findall(r"--co-([a-z0-9-]+):\s*([^;]+);", css))
    theme_js = (REPO / "frontend/web/src/utils/theme.js").read_text()
    web_keys = re.search(r"THEME_KEYS = \[(.*?)\];", theme_js, re.S).group(1)

    assert re.findall(r"'([a-z_]+)'", web_keys) == list(THEME_COLOR_KEYS)
    for key, default in THEME_COLOR_DEFAULTS.items():
        assert declared[key.replace("_", "-")] == default, key


def test_defaults_pass_every_contrast_pair_and_load_without_branding(
    load_theme, caplog
):
    assert low_contrast_pairs({}) == []
    with caplog.at_level(logging.WARNING):
        presentation = load_theme({})
    assert presentation["theme"] == {}
    assert presentation["branding"] == {}
    assert _theme_warnings(caplog) == []
    assert config_loader.get_export_file_stem() == "graph-export"


def test_a_full_theme_sets_every_token_the_name_logo_and_favicon(load_theme):
    colours = {key: "#010203" for key in THEME_COLOR_KEYS}
    presentation = load_theme(
        {
            **colours,
            "name": " Coastal Atlas ",
            "logo": "atlas.svg",
            "favicon": "atlas-icon.png",
        }
    )

    assert presentation["theme"] == colours
    assert presentation["branding"] == {
        "name": "Coastal Atlas",
        "logo_url": "/branding/logo",
        "favicon_url": "/branding/favicon",
    }
    assert config_loader.get_export_file_stem() == "coastal-atlas-graph-export"


def test_the_export_file_stem_folds_accents_in_the_product_name(load_theme):
    load_theme({"name": "Örebro Kustatlas"})
    assert config_loader.get_export_file_stem() == "orebro-kustatlas-graph-export"


def test_the_three_accent_keys_keep_their_meaning(load_theme):
    theme = {
        "accent": "#0a7f5c",
        "accent_hover": "#086446",
        "accent_contrast": "#ffffff",
    }
    assert load_theme(theme)["theme"] == theme


@pytest.mark.parametrize(
    "entry",
    [
        {"surface": "#000"},
        {"text": "red"},
        {"name": ""},
        {"name": "Atlas\n<script>"},
        {"name": "x" * 61},
        {"logo": "../atlas.svg"},
        {"logo": "atlas.html"},
        {"favicon": "/etc/atlas.png"},
    ],
)
def test_unknown_keys_and_invalid_values_are_skipped_with_a_warning(
    load_theme, caplog, entry
):
    with caplog.at_level(logging.WARNING):
        presentation = load_theme({**entry, "accent": "#0a7f5c"})

    assert presentation["theme"] == {"accent": "#0a7f5c"}
    assert presentation["branding"] == {}
    assert (next(iter(entry)),) in _theme_warnings(caplog)


def test_a_missing_branding_file_warns_and_is_not_offered(load_theme, caplog):
    with caplog.at_level(logging.WARNING):
        presentation = load_theme({"logo": "absent.svg"})
    assert presentation["branding"] == {}
    assert ("logo", "absent.svg") in _theme_warnings(caplog)


def test_a_pair_below_4_5_to_1_warns_at_load(load_theme, caplog):
    with caplog.at_level(logging.WARNING):
        load_theme({"text_faint": "#3a5a55", "accent": "#ffe08a"})

    failing = {args[:2] for args in _theme_warnings(caplog)}
    assert ("text_faint", "surface_raised") in failing
    # An accent without its own contrast colour gets white text in the UI.
    assert ("accent_contrast", "accent") in failing
    assert ("text", "surface_raised") not in failing


def _page(response):
    """The title and the img attributes of an HTML page."""

    class Page(HTMLParser):
        title, imgs, _in_title = "", [], False

        def handle_starttag(self, tag, attrs):
            self._in_title = tag == "title"
            if tag == "img":
                self.imgs.append(dict(attrs))

        def handle_endtag(self, tag):
            self._in_title = False

        def handle_data(self, data):
            if self._in_title:
                self.title += data

    page = Page()
    page.imgs = []
    page.feed(response.text)
    return page


def test_branding_reaches_sign_in_manifest_and_icons_before_sign_in(load_theme, client):
    load_theme({})
    default_title = _page(client.get("/auth/login")).title
    load_theme(
        {
            "name": "Coastal Atlas",
            "logo": "atlas.svg",
            "favicon": "atlas-icon.png",
            "surface_app": "#101820",
        }
    )

    signin = _page(client.get("/auth/login"))
    assert signin.title == f"{default_title} · Coastal Atlas"
    assert {"src": "/branding/logo", "alt": ""} in signin.imgs

    logo = client.get("/branding/logo")
    assert logo.status_code == 200
    assert logo.content == LOGO
    assert logo.headers["content-type"].startswith("image/svg+xml")
    assert logo.headers["x-content-type-options"] == "nosniff"
    assert "sandbox" in logo.headers["content-security-policy"]
    for path in ("/branding/favicon", "/favicon.ico"):
        assert client.get(path).content == FAVICON

    # The manifest the served page links, resolved as the browser does under /web/.
    index = (REPO / "frontend/web/index.html").read_text()
    href = re.search(r'<link rel="manifest" href="([^"]+)"', index).group(1)
    manifest = client.get(urljoin("/web/", href)).json()
    assert (manifest["name"], manifest["short_name"]) == ("Coastal Atlas",) * 2
    assert (manifest["background_color"], manifest["theme_color"]) == ("#101820",) * 2
    assert all(icon["src"].startswith("/web/") for icon in manifest["icons"])


def test_without_branding_every_place_keeps_its_default(load_theme, client):
    load_theme({})
    default_manifest = json.loads(
        (REPO / "frontend/web/public/manifest.webmanifest").read_text()
    )

    assert _page(client.get("/auth/login")).imgs == []
    assert client.get("/branding/logo").status_code == 404
    manifest = client.get("/web/manifest.webmanifest").json()
    for key in ("name", "short_name", "background_color", "theme_color"):
        assert manifest[key] == default_manifest[key]
