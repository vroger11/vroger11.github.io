#!/usr/bin/env python3
"""Build the bilingual Vincent Roger website with Zensical.

Zensical has native support for most of the Material for MkDocs plugins used by
this site, but it does not yet support mkdocs-static-i18n. To keep English at
the site root and French under /fr/, this script builds each locale separately
and merges the generated sites.

Usage:
    uv run python scripts/build_site.py
    uv run python scripts/build_site.py --serve
"""

from __future__ import annotations

import argparse
import copy
import functools
import html
import json
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urljoin, urlsplit, urlunsplit

import tomllib
import yaml

ROOT = Path(__file__).resolve().parent.parent
CONFIG_FILE = ROOT / "zensical.toml"
DOCS_DIR = ROOT / "docs"
SITE_DIR = ROOT / "site"
BUILD_DIR = ROOT / ".build"
LOCALES = ("en", "fr")

SITEMAP_NS = "http://www.sitemaps.org/schemas/sitemap/0.9"
XHTML_NS = "http://www.w3.org/1999/xhtml"


# ---------------------------------------------------------------------------
# TOML serialization
# ---------------------------------------------------------------------------


def _toml_key(key: str) -> str:
    if key and all(char.isalnum() or char in "-_" for char in key):
        return key
    return json.dumps(key, ensure_ascii=False)


def _toml_value(value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int | float):
        return str(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, list):
        return "[" + ", ".join(_toml_value(item) for item in value) + "]"
    if isinstance(value, dict):
        if not value:
            return "{}"
        items = ", ".join(
            f"{_toml_key(key)} = {_toml_value(item)}"
            for key, item in value.items()
        )
        return "{ " + items + " }"
    raise TypeError(f"Unsupported TOML value: {value!r}")


def _emit_table(path: str, table: dict, lines: list[str]) -> None:
    if path:
        lines.append(f"[{path}]")

    # Scalars and arrays first, so sub-tables can follow them.
    for key, value in table.items():
        if not isinstance(value, dict):
            lines.append(f"{_toml_key(key)} = {_toml_value(value)}")

    for key, value in table.items():
        if isinstance(value, dict):
            if lines:
                lines.append("")
            child_path = f"{path}.{_toml_key(key)}" if path else _toml_key(key)
            _emit_table(child_path, value, lines)


def dump_config(config: dict) -> str:
    lines: list[str] = []
    _emit_table("project", config, lines)
    return "\n".join(lines).rstrip() + "\n"


# ---------------------------------------------------------------------------
# Navigation
# ---------------------------------------------------------------------------


def _read_nav(directory: Path) -> dict:
    nav_file = directory / ".nav.yml"
    if not nav_file.is_file():
        return {}
    return yaml.safe_load(nav_file.read_text(encoding="utf-8")) or {}


def _expand_nav(directory: Path, docs_dir: Path) -> list:
    entries = _read_nav(directory).get("nav")
    if entries is None:
        return []

    result: list = []
    for entry in entries:
        if isinstance(entry, str):
            target = directory / entry
            if target.is_dir():
                title = _read_nav(target).get("title") or entry
                result.append({title: _expand_nav(target, docs_dir)})
            else:
                result.append(target.relative_to(docs_dir).as_posix())
        elif isinstance(entry, dict) and len(entry) == 1:
            title, target_name = next(iter(entry.items()))
            target = directory / str(target_name)
            if target.is_dir():
                result.append({title: _expand_nav(target, docs_dir)})
            else:
                result.append({title: target.relative_to(docs_dir).as_posix()})
        else:
            raise ValueError(f"Unsupported navigation entry: {entry!r}")
    return result


# ---------------------------------------------------------------------------
# Build
# ---------------------------------------------------------------------------


def _deep_merge(base: dict, override: dict) -> dict:
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            _deep_merge(base[key], value)
        else:
            base[key] = copy.deepcopy(value)
    return base


def _project_for(locale: str, base: dict, locale_overrides: dict) -> dict:
    project = copy.deepcopy(base)
    _deep_merge(project, locale_overrides.get(locale, {}))

    project["docs_dir"] = "docs"
    project["site_dir"] = f".build/site-{locale}"

    if locale == "fr":
        project["nav"] = _expand_nav(DOCS_DIR / "fr", DOCS_DIR)

    return project


def _build_locale(locale: str, project: dict) -> Path:
    config_file = ROOT / f".zensical-build-{locale}.toml"
    config_file.write_text(dump_config(project), encoding="utf-8")

    site_dir = ROOT / project["site_dir"]
    if site_dir.exists():
        shutil.rmtree(site_dir)

    try:
        subprocess.run(
            [
                sys.executable,
                "-m",
                "zensical",
                "build",
                "--clean",
                "--config-file",
                str(config_file),
            ],
            cwd=ROOT,
            check=True,
        )
    finally:
        config_file.unlink(missing_ok=True)

    return site_dir


# ---------------------------------------------------------------------------
# Merging locales
# ---------------------------------------------------------------------------


def _merge_search_indexes(en_site: Path, fr_site: Path, output: Path) -> None:
    en_index = json.loads((en_site / "search.json").read_text(encoding="utf-8"))
    fr_index = json.loads((fr_site / "search.json").read_text(encoding="utf-8"))

    items: list[dict] = []
    seen: set[tuple] = set()
    for item in en_index.get("items", []) + fr_index.get("items", []):
        key = (
            item.get("location"),
            item.get("level"),
            item.get("title"),
            item.get("text"),
            tuple(item.get("path", [])),
        )
        if key not in seen:
            seen.add(key)
            items.append(item)

    config = dict(en_index.get("config", {}))
    config["lang"] = sorted(
        set(en_index.get("config", {}).get("lang", []))
        | set(fr_index.get("config", {}).get("lang", []))
    )

    payload = {"config": config, "items": items}
    output.write_text(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )


def _merge_sitemaps(en_site: Path, fr_site: Path, output: Path, site_url: str) -> None:
    ET.register_namespace("", SITEMAP_NS)
    ET.register_namespace("xhtml", XHTML_NS)

    def load(path: Path) -> dict[str, ET.Element]:
        root = ET.parse(path).getroot()
        entries: dict[str, ET.Element] = {}
        for url in root.findall(f"{{{SITEMAP_NS}}}url"):
            loc = url.find(f"{{{SITEMAP_NS}}}loc")
            if loc is not None and loc.text:
                entries[loc.text] = url
        return entries

    en_urls = load(en_site / "sitemap.xml")
    fr_urls = load(fr_site / "sitemap.xml")

    root = ET.Element(f"{{{SITEMAP_NS}}}urlset")

    def add_url(url: ET.Element, alternates: dict[str, str]) -> None:
        new_url = ET.SubElement(root, f"{{{SITEMAP_NS}}}url")
        for child in url:
            new_url.append(copy.deepcopy(child))
        for lang, href in alternates.items():
            ET.SubElement(
                new_url,
                f"{{{XHTML_NS}}}link",
                {"rel": "alternate", "hreflang": lang, "href": href},
            )

    prefix = site_url.rstrip("/") + "/"

    for loc, url in en_urls.items():
        relative = loc.removeprefix(prefix)
        fr_loc = prefix + "fr/" + relative
        alternates = {"en": loc}
        if fr_loc in fr_urls:
            alternates["fr"] = fr_loc
        add_url(url, alternates)

    for loc, url in fr_urls.items():
        relative = loc.removeprefix(prefix)
        en_loc = prefix + relative.removeprefix("fr/")
        alternates = {"fr": loc}
        if en_loc in en_urls:
            alternates["en"] = en_loc
        add_url(url, alternates)

    tree = ET.ElementTree(root)
    ET.indent(tree, space="  ")
    tree.write(output, encoding="utf-8", xml_declaration=True)


# ---------------------------------------------------------------------------
# Post-processing
# ---------------------------------------------------------------------------


_FEED_ITEM_RE = re.compile(
    r"(?P<prefix><item>.*?<description>)(?P<description>.*?)"
    r"(?P<suffix></description>.*?</item>)",
    re.S,
)
_FEED_LINK_RE = re.compile(r"<link>(.*?)</link>", re.S)
_HTML_ATTR_RE = re.compile(r'(?P<prefix>\b(?:href|src)=")(?P<url>[^"]+)(?P<suffix>")')


def _resolve_feed_url(item_url: str, url: str) -> str:
    """Resolve a relative link from a feed item to an absolute URL.

    Feed descriptions are generated from the beginning of a page, so relative
    Markdown links such as ``../2022/post.md`` would otherwise stay broken in
    feed readers. Resolve them relative to the source page directory and turn
    ``.md`` targets into directory URLs.
    """
    if not url or url.startswith(("#", "http:", "https:", "mailto:", "tel:", "data:", "javascript:", "//")):
        return url

    base = urlsplit(item_url)
    parent_path = base.path.rstrip("/").rsplit("/", 1)[0] + "/"
    parent_url = urlunsplit((base.scheme, base.netloc, parent_path, "", ""))
    resolved = urlsplit(urljoin(parent_url, url))
    path = resolved.path
    if path.endswith(".md"):
        path = path[:-3] + "/"
    return urlunsplit((resolved.scheme, resolved.netloc, path, resolved.query, resolved.fragment))


def _rewrite_feed_html(content: str, item_url: str) -> str:
    def replace(match: re.Match[str]) -> str:
        resolved = _resolve_feed_url(item_url, match.group("url"))
        return f'{match.group("prefix")}{html.escape(resolved, quote=True)}{match.group("suffix")}'

    return _HTML_ATTR_RE.sub(replace, content)


def _fix_xml_feed(path: Path) -> None:
    text = path.read_text(encoding="utf-8")

    def replace_item(match: re.Match[str]) -> str:
        body = match.group(0)
        link_match = _FEED_LINK_RE.search(body)
        if not link_match:
            return body
        item_url = html.unescape(link_match.group(1).strip())
        description = html.unescape(match.group("description"))
        rewritten = _rewrite_feed_html(description, item_url)
        escaped = html.escape(rewritten, quote=True)
        return f"{match.group('prefix')}{escaped}{match.group('suffix')}"

    path.write_text(_FEED_ITEM_RE.sub(replace_item, text), encoding="utf-8")


def _fix_json_feed(path: Path) -> None:
    data = json.loads(path.read_text(encoding="utf-8"))
    for item in data.get("items", []):
        item_url = item.get("url") or item.get("id") or ""
        if isinstance(item.get("content_html"), str):
            item["content_html"] = _rewrite_feed_html(item["content_html"], item_url)
    path.write_text(
        json.dumps(data, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )


def _fix_feeds(site_dir: Path) -> None:
    for path in sorted(site_dir.rglob("feed_rss_*.xml")):
        _fix_xml_feed(path)
    for path in sorted(site_dir.rglob("feed_json_*.json")):
        _fix_json_feed(path)


def _image_dimensions(path: Path) -> tuple[int, int] | None:
    """Return image dimensions using only the standard library."""
    suffix = path.suffix.lower()
    data = path.read_bytes()
    if suffix == ".webp":
        if data[:4] != b"RIFF" or data[8:12] != b"WEBP":
            return None
        pos = 12
        while pos + 8 <= len(data):
            fourcc = data[pos : pos + 4]
            size = int.from_bytes(data[pos + 4 : pos + 8], "little")
            payload = pos + 8
            if fourcc == b"VP8X":
                width = int.from_bytes(data[payload + 4 : payload + 7], "little") + 1
                height = int.from_bytes(data[payload + 7 : payload + 10], "little") + 1
                return width, height
            if fourcc == b"VP8 " and data[payload + 3 : payload + 6] == b"\x9d\x01\x2a":
                width = int.from_bytes(data[payload + 6 : payload + 8], "little") & 0x3FFF
                height = int.from_bytes(data[payload + 8 : payload + 10], "little") & 0x3FFF
                return width, height
            if fourcc == b"VP8L" and data[payload] == 0x2F:
                bits = int.from_bytes(data[payload + 1 : payload + 5], "little")
                width = (bits & 0x3FFF) + 1
                height = ((bits >> 14) & 0x3FFF) + 1
                return width, height
            pos = payload + size + (size & 1)
        return None
    if suffix == ".png" and data[:8] == b"\x89PNG\r\n\x1a\n":
        return (
            int.from_bytes(data[16:20], "big"),
            int.from_bytes(data[20:24], "big"),
        )
    if suffix == ".gif" and data[:3] == b"GIF":
        return (
            int.from_bytes(data[6:8], "little"),
            int.from_bytes(data[8:10], "little"),
        )
    if suffix == ".svg":
        text = data.decode("utf-8", errors="ignore")
        view_box = re.search(r'viewBox="([^"]+)"', text)
        if view_box:
            parts = view_box.group(1).replace(",", " ").split()
            if len(parts) == 4:
                return round(float(parts[2])), round(float(parts[3]))
        width = re.search(r'\bwidth="([0-9.]+)', text)
        height = re.search(r'\bheight="([0-9.]+)', text)
        if width and height:
            return round(float(width.group(1))), round(float(height.group(1)))
    return None


_IMG_TAG_RE = re.compile(r"<img\b[^>]*>")
_IMG_ATTR_RE = re.compile(r'([a-zA-Z_:][-a-zA-Z0-9_:.]*)(?:\s*=\s*"([^"]*)")?')
_SUPPORTED_IMAGE_SUFFIXES = {".webp", ".png", ".gif", ".svg"}


def _enhance_img_tag(tag: str, html_path: Path, site_dir: Path) -> str:
    inner = tag[4:-1].rstrip("/").strip()
    attributes: list[tuple[str, str | None]] = []
    for match in _IMG_ATTR_RE.finditer(inner):
        name = match.group(1).lower()
        value = match.group(2)
        if name in {"loading", "decoding"}:
            continue
        attributes.append((name, value))
    values = {name: value or "" for name, value in attributes}
    src = values.get("src", "")
    if not src or src.startswith(("http:", "https:", "data:", "//")):
        return tag
    if "assets/images/flags/" in src or "logo.svg" in src:
        return tag
    clean_src = src.split("#", 1)[0].split("?", 1)[0]
    target = (
        (site_dir / clean_src.lstrip("/")).resolve()
        if clean_src.startswith("/")
        else (html_path.parent / clean_src).resolve()
    )
    if not target.is_file() or target.suffix.lower() not in _SUPPORTED_IMAGE_SUFFIXES:
        return tag
    # Leave the hero portrait on the homepage eager and untouched.
    rel_html = html_path.relative_to(site_dir).as_posix()
    if rel_html in {"index.html", "fr/index.html"}:
        return tag
    if "style" in values and ("width" in values["style"] or "height" in values["style"]):
        return tag

    dimensions = _image_dimensions(target)
    if not dimensions:
        return tag
    intrinsic_w, intrinsic_h = dimensions
    existing_width = values.get("width", "")
    width_match = re.match(r"\s*([0-9]+)", existing_width)
    display_w = int(width_match.group(1)) if width_match else intrinsic_w
    display_h = round(display_w * intrinsic_h / intrinsic_w)

    new_attributes: list[tuple[str, str | None]] = [("loading", "lazy"), ("decoding", "async")]
    for name, value in attributes:
        if name in {"width", "height"}:
            continue
        new_attributes.append((name, value))
    new_attributes.append(("width", str(display_w)))
    new_attributes.append(("height", str(display_h)))
    rendered = " ".join(
        f'{name}="{value}"' if value is not None else name
        for name, value in new_attributes
    )
    return f"<img {rendered} />"


def _enhance_html_images(site_dir: Path) -> None:
    for html_path in sorted(site_dir.rglob("*.html")):
        relative_parts = html_path.relative_to(site_dir).parts
        if "assets" in relative_parts:
            continue
        text = html_path.read_text(encoding="utf-8", errors="ignore")
        updated = _IMG_TAG_RE.sub(
            lambda match: _enhance_img_tag(match.group(0), html_path, site_dir),
            text,
        )
        if updated != text:
            html_path.write_text(updated, encoding="utf-8")


def _remove_nav_artifacts(site_dir: Path) -> None:
    for nav_file in site_dir.rglob(".nav.yml"):
        nav_file.unlink()


def _merge_sites(en_site: Path, fr_site: Path, site_url: str) -> None:
    if SITE_DIR.exists():
        shutil.rmtree(SITE_DIR)

    shutil.copytree(en_site, SITE_DIR)
    shutil.copytree(fr_site / "fr", SITE_DIR / "fr", dirs_exist_ok=True)

    _merge_search_indexes(en_site, fr_site, SITE_DIR / "search.json")
    _merge_sitemaps(
        en_site,
        fr_site,
        SITE_DIR / "sitemap.xml",
        site_url,
    )
    cname = ROOT / "CNAME"
    if cname.is_file():
        shutil.copy2(cname, SITE_DIR / "CNAME")
    _remove_nav_artifacts(SITE_DIR)
    _enhance_html_images(SITE_DIR)
    _fix_feeds(SITE_DIR)

    # GitHub Pages should not run Jekyll on the generated site.
    (SITE_DIR / ".nojekyll").touch()


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def build() -> None:
    with CONFIG_FILE.open("rb") as file:
        raw = tomllib.load(file)

    base = raw.get("project", {})
    locale_overrides = raw.get("locales", {})

    sites: dict[str, Path] = {}
    for locale in LOCALES:
        project = _project_for(locale, base, locale_overrides)
        sites[locale] = _build_locale(locale, project)

    _merge_sites(sites["en"], sites["fr"], base["site_url"])
    print(f"\nSite written to {SITE_DIR}")


def serve(host: str, port: int) -> None:
    handler = functools.partial(
        SimpleHTTPRequestHandler, directory=str(SITE_DIR)
    )
    with ThreadingHTTPServer((host, port), handler) as server:
        print(f"Serving {SITE_DIR} at http://{host}:{port}/ (Ctrl+C to stop)")
        server.serve_forever()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--serve",
        action="store_true",
        help="serve the generated site after building it",
    )
    parser.add_argument("--host", default="localhost")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()

    build()
    if args.serve:
        serve(args.host, args.port)


if __name__ == "__main__":
    main()
