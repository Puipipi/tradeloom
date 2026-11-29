import argparse
import hashlib
import json
import os
import shutil
import tempfile
import zipfile
from pathlib import Path, PurePosixPath

RELEASES = {
    "legacy": (
        "765b22621e1a1127a41a7bd38bacceff4def88541475f9817654a184adf54451",
        "2d33b2c4709d9e580fe6ff6321b0ae719523793bd76da4f66761b7cdb12d562f",
        "Personal/program-entry-manifest.json",
        "Personal/Workbench/app/",
    ),
    "stage6.17": (
        "7d45b4bf8f39b3c6f9f7bb3fa125c3446a600fe7e66741e6924939f760be5ec8",
        "feb5e10e80783cdc90837c2af790af2b22b4097b47c192e093597a7354d3b551",
        "program-entry-manifest.json",
        "program/app/",
    ),
}
CARRIER = "\u7ec7\u8d38\u52a9\u624b.exe"
ROOT_ASSETS = {CARRIER, "version", "resources/default_app.asar", "resources/app.asar"}
COMPANION_TREES = (
    "locales/",
    "resources/app.asar.unpacked/dsh/",
    "resources/runtime/primary-runtime/",
    "resources/tradeloom/business-shell/",
)
BUFFER_SIZE = 1024 * 1024


def selected(path):
    return (
        "/" not in path
        or path in ROOT_ASSETS
        or path.startswith(COMPANION_TREES)
    )


def release_manifest(program_manifest, archive_sha256, program_manifest_sha256):
    files = []
    for entry in program_manifest["files"]:
        path = entry["path"]
        if not path.startswith("app/") or not selected(path.removeprefix("app/")):
            continue
        relative = path.removeprefix("app/")
        files.append({"path": relative, "bytes": entry["bytes"], "sha256": entry["sha256"]})

    paths = {entry["path"] for entry in files}
    if (
        not ROOT_ASSETS <= paths
        or any(not any(path.startswith(prefix) for path in paths) for prefix in COMPANION_TREES)
        or len(paths) != len(files)
    ):
        raise ValueError("Original DSH program manifest is missing required assets")
    return {
        "schemaVersion": 1,
        "archiveSha256": archive_sha256,
        "programEntryManifestSha256": program_manifest_sha256,
        "files": files,
    }


def copy_pinned_asset(archive, archive_app, destination, entry):
    relative = entry["path"]
    parts = PurePosixPath(relative).parts
    if not parts or PurePosixPath(relative).is_absolute() or any(
        part == ".." or "\\" in part or ":" in part for part in parts
    ):
        raise ValueError(f"Invalid original DSH asset path: {relative}")
    target = destination.joinpath(*parts)
    info = archive.getinfo(archive_app + relative)
    if info.file_size != entry["bytes"]:
        raise ValueError(f"Unexpected original DSH asset size: {relative}")

    target.parent.mkdir(parents=True, exist_ok=True)
    sha = hashlib.sha256()
    with archive.open(info) as source, target.open("xb") as output:
        while chunk := source.read(BUFFER_SIZE):
            output.write(chunk)
            sha.update(chunk)
    if sha.hexdigest() != entry["sha256"]:
        raise ValueError(f"Unexpected original DSH asset hash: {relative}")


def staging_path(path):
    if os.name != "nt":
        return path
    absolute = str(path.resolve())
    if absolute.startswith("\\\\?\\"):
        return Path(absolute)
    # The release includes nested native-source files beyond the Windows MAX_PATH limit.
    if absolute.startswith("\\\\"):
        return Path("\\\\?\\UNC\\" + absolute[2:])
    return Path("\\\\?\\" + absolute)


def stage(source, destination, release):
    archive_sha256, program_manifest_sha256, program_manifest, archive_app = RELEASES[release]
    source, destination = staging_path(source), staging_path(destination)
    if destination.exists():
        raise ValueError("Original DSH staging destination already exists")

    with source.open("rb") as source_file:
        if hashlib.file_digest(source_file, "sha256").hexdigest() != archive_sha256:
            raise ValueError("Original DSH source ZIP does not match the approved release")
        source_file.seek(0)

        with zipfile.ZipFile(source_file) as archive:
            raw = archive.read(program_manifest)
            if hashlib.sha256(raw).hexdigest() != program_manifest_sha256:
                raise ValueError("Original DSH program manifest does not match the approved release")
            manifest = release_manifest(json.loads(raw), archive_sha256, program_manifest_sha256)
            manifest_bytes = (json.dumps(manifest, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")

            temporary = Path(tempfile.mkdtemp(prefix="dsh-", dir=destination.parent))
            try:
                for entry in manifest["files"]:
                    copy_pinned_asset(archive, archive_app, temporary, entry)
                (temporary / "release-manifest.json").write_bytes(manifest_bytes)
                temporary.rename(destination)
            finally:
                if temporary.exists():
                    shutil.rmtree(temporary)

    print(f"Original DSH assets: {len(manifest['files'])}")
    print(f"Original DSH release-manifest SHA-256: {hashlib.sha256(manifest_bytes).hexdigest()}")


def main():
    parser = argparse.ArgumentParser(description="Stage the approved original DSH Windows runtime")
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--release", choices=RELEASES, default="legacy")
    args = parser.parse_args()
    stage(args.source, args.destination, args.release)


if __name__ == "__main__":
    main()
