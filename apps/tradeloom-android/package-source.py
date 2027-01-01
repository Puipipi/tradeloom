"""Export only reviewed source files. Never archive build state or local signing configuration."""
import hashlib
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parent
FILES = (
    ".gitattributes", ".gitignore", "AndroidManifest.xml", "build.py", "package-source.py",
    "signing.example.json", "README.md", "SOURCES.md", "DEVICE-CHECKS.md",
    "res/drawable/loom.xml", "res/mipmap-anydpi-v26/ic_launcher.xml",
    "res/raw/guard.js", "res/values/styles.xml",
    "tests/PolicyTest.java", "tests/guard.test.js", "tests/test_build.py", "tests/test_leave.py",
) + tuple("src/com/tradeloom/enterprise/"+name+".java" for name in
          ("Identity", "EnterpriseView", "LoomUI", "MainActivity", "Portal"))
EXAMPLE = {
    "keystore": "<local-keystore-path>",
    "passwordFile": "<local-password-file-path>",
    "alias": "<local-key-alias>",
    "certificateSha256": "<expected-certificate-sha256-64-hex>",
}


def main():
    files = {}
    for name in sorted(FILES):
        p = ROOT / name
        if not p.is_file() or p.resolve() != p or not p.is_relative_to(ROOT):
            raise SystemExit("Missing or redirected source file: "+name)
        files[name] = p.read_bytes()
    if json.loads(files["signing.example.json"]) != EXAMPLE:
        raise SystemExit("Restore the untouched signing template before export.")
    out = ROOT/"out"
    out.mkdir(exist_ok=True)
    if out.resolve() != out:
        raise SystemExit("Unexpected output location")
    dest = out/"TradeLoom-enterprise-source-124007.zip"
    sums = out/(dest.name+".sha256")
    if any(p.is_symlink() for p in (dest, sums)):
        raise SystemExit("Unexpected output file")
    with ZipFile(dest, "w", ZIP_DEFLATED) as z:
        for name, contents in files.items():
            info = ZipInfo(name)
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            z.writestr(info, contents, compress_type=ZIP_DEFLATED, compresslevel=9)
    with ZipFile(dest) as z:
        if z.testzip() is not None or z.namelist() != list(files) or any(z.read(n) != b for n,b in files.items()):
            raise SystemExit("Source archive verification failed")
    digest = hashlib.sha256(dest.read_bytes()).hexdigest()
    sums.write_text(digest+"  "+dest.name+"\n", encoding="utf8")
    print(len(files), "source files", dest.name, digest)


if __name__ == "__main__":
    main()
