#!/usr/bin/env python3
"""Report where a repo's Ruff or Biome config differs from the org copy (#784).

Usage: check-lint-drift.py <org-configs-dir> <repo-dir>
Prints one line per difference and exits 1; exits 0 when there is none.
Read-only.
"""

import json
import pathlib
import sys
import tomllib

# Settings a repo may set for itself (documented in DEVELOPMENT.md).
ALLOWED = {
    "ruff.toml": ("target-version", "lint.per-file-ignores", "lint.allowed-confusables"),
    "biome.json": ("files.includes",),
}
SOURCES = {"ruff.toml": (".py",), "biome.json": (".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx")}
SKIP = {".git", "node_modules", "vendor", "dist", "build"}


def load(path):
    text = path.read_text()
    return tomllib.loads(text) if path.suffix == ".toml" else json.loads(text)


def flatten(value, prefix=""):
    if not isinstance(value, dict):
        return {prefix: value}
    out = {}
    for key, child in value.items():
        out.update(flatten(child, f"{prefix}.{key}" if prefix else key))
    return out


def allowed(key, name):
    return any(key == a or key.startswith(a + ".") for a in ALLOWED[name])


def has_sources(repo, suffixes):
    return any(
        p.suffix in suffixes and not SKIP & set(p.relative_to(repo).parts[:-1])
        for p in repo.rglob("*")
    )


def drift(configs, repo):
    found = []
    for name in ALLOWED:
        copy = repo / name
        if not copy.exists():
            if has_sources(repo, SOURCES[name]):
                found.append(f"{name}: missing")
            continue
        try:
            org, own = flatten(load(configs / name)), flatten(load(copy))
        except ValueError as error:
            found.append(f"{name}: cannot be read ({error})")
            continue
        keys = sorted(
            k for k in org.keys() | own.keys() if org.get(k) != own.get(k) and not allowed(k, name)
        )
        found.extend(f"{name}: {k} differs" for k in keys)
    return found


if __name__ == "__main__":
    lines = drift(pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2]))
    print("\n".join(lines), end="\n" if lines else "")
    sys.exit(1 if lines else 0)
