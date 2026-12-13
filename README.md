# Welcome to Vincent Roger's website

Here you will find the code used to generate website.vincent-roger.fr

## Installation

To install all tools locally, you can do:

```bash
uv sync
```

And prek to ensure quality.

```zsh
uv run prek install
```

To build the complete bilingual site (English at `/`, French at `/fr/`):

```bash
uv run python scripts/build_site.py
```

To build and preview it locally:

```bash
uv run python scripts/build_site.py --serve
```

Zensical does not support `mkdocs-static-i18n` yet, so the build script builds
each language separately and merges the result. For a quick English-only
preview with live reload, you can also run:

```bash
uv run zensical serve
```
