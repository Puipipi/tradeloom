"""Check the two desktop editions' private app inventory without importing the app."""
import argparse
import hashlib
import json
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
MARKER = "enterprise_portal/desktop-assets-v14.json"
INDEX = "enterprise_portal/desktop-business-v1.txt"
# Use the same exclusions as Copy-ServerProjectEntry. Retain historical markers
# in the package without requiring those obsolete lists in a private install.
LEGACY = re.compile(r"enterprise_portal/desktop-assets-v(?:[1-9]|1[0-3])\.json")
SKIP = re.compile(r"(?:enterprise_portal|workbench)/(?:tests|(?:test_|tests_).*\.py|tests\.py)")
EXTRA = re.compile(
    r"manage\.py|config/(?:[a-z0-9_-]+/)*[a-z0-9_-]+\.py|"
    r"(?:enterprise_portal|workbench)/(?:[a-z0-9_-]+/)*[a-z0-9_-]+\.(?:html|css|py)|"
    r"(?:enterprise_portal|workbench)/static/(?:[a-z0-9_-]+/)*[a-z0-9_-]+\.(?:js|svg)|"
    r"workbench/(?:native_artifact_validator\.mjs|workflow_definition_validator\.mjs|intent/(?:prompt\.md|rules\.json))"
)


def require(ok, detail):
    if not ok:
        raise ValueError(detail)


def names(root):
    def walk(p):
        key = p.relative_to(root).as_posix()
        if p.name == "__pycache__" or p.suffix.lower() in {".pyc", ".pyo"} or SKIP.fullmatch(key):
            return
        require(not p.is_symlink() and not getattr(p, "is_junction", lambda: False)(), f"Linked entry: {key}")
        if p.is_dir():
            for child in p.iterdir():
                yield from walk(child)
        elif not LEGACY.fullmatch(key) and key not in {INDEX, MARKER}:
            require(p.is_file() and p.stat().st_size <= 4 * 1024 * 1024, f"Invalid file: {key}")
            require(p.stat().st_size or p.name == "__init__.py", f"Empty file: {key}")
            yield key
    result = set()
    for name in ("manage.py", "config", "enterprise_portal", "workbench"):
        result.update(walk(root / name))
    return result


def inventory(root, *, write=False, package=None):
    marker, index = root / MARKER, root / INDEX
    for p in (marker, index):
        require(p.resolve() == p, f"Linked manifest: {p.name}")
    manifest = json.loads(marker.read_text("utf-8"))
    required, updates = manifest["required"], manifest["updateFiles"]
    require(manifest["desktop"] == "6.18.0-rc.61" and isinstance(required, list) and len(required) <= 192
            and isinstance(updates, list) and len(updates) == 84, "Unexpected desktop marker")
    original = required + updates
    require(len(set(original)) == len(original), "Duplicate legacy path")
    source = names(root)
    missing = set(original) - source
    require(not missing, f"Missing legacy files: {sorted(missing)}")
    for key in original:
        require((root / key).stat().st_size > 0, f"Empty required file: {key}")
    extra = sorted(source - set(original))
    for name in extra:
        require(len(name) <= 240 and EXTRA.fullmatch(name) and "//" not in name, f"Review new file type: {name}")
    body = "\n".join(extra) + "\n"
    require(0 < len(extra) <= 1024 and len(body) <= 65536, "Business list exceeds desktop bounds")
    payload = "\n".join(required + [""] + updates + [""]) + "\n" + body
    digest = hashlib.sha256(payload.encode("ascii")).hexdigest()
    if write:
        if index.exists():
            removed = set(index.read_text("ascii").splitlines()) - source
            require(not removed, f"Review removed files before regeneration: {sorted(removed)}")
        manifest["businessIndex"] = digest
        encoded = (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        if b"\r\n" in marker.read_bytes():
            encoded = encoded.replace(b"\n", b"\r\n")
        require(len(encoded) <= 16384, "Desktop marker exceeds 16 KiB")
        index.write_bytes(body.encode("ascii"))
        marker.write_bytes(encoded)
    require(marker.stat().st_size <= 16384 and manifest.get("businessIndex") == digest
            and index.is_file() and index.stat().st_size <= 65536
            and index.read_bytes().replace(b"\r\n", b"\n") == body.encode("ascii"),
            "Business inventory differs. Verify release sources and regenerate with --write.")
    if package is not None:
        staged = names(package)
        require(source == staged, f"Staged tree differs: {sorted(source ^ staged)}")
        for key in sorted(source | {MARKER, INDEX}):
            require((root / key).read_bytes() == (package / key).read_bytes(), f"Stale packaged file: {key}")
    return len(source), len(extra), digest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--write", action="store_true", help="Refresh the reviewed source inventory")
    mode.add_argument("--package", type=Path, help="Verify a copied Server or LocalOwner business tree")
    args = parser.parse_args()
    try:
        count, added, digest = inventory(ROOT, write=args.write, package=args.package)
    except (ValueError, OSError, KeyError, TypeError) as exc:
        parser.exit(1, f"Desktop business inventory failed: {exc}\n")
    print(f"Desktop business inventory OK. Files={count} supplementary={added} SHA256={digest}")
