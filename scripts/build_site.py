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
import json
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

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
