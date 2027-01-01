"""Build the ordinary enterprise client locally, without Gradle or network access."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from xml.etree import ElementTree as ET
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parent
PACKAGE = "com.tradeloom.enterprise"
VERSION = "124005"
TOOLS_VERSION = "35.0.0"
EXE = ".exe" if os.name == "nt" else ""
ANDROID = "{http://schemas.android.com/apk/res/android}"


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def check(condition, message):
    if not condition:
        raise ValueError(message)


def configure_signing(path):
    """Read paths only. Local passwords are consumed by apksigner, never by Python."""
    fields = {"keystore", "passwordFile", "alias", "certificateSha256"}
    check(path.is_file(), "Signing configuration missing. Use signing.example.json as a template.")
    check(path.resolve() != (ROOT / "signing.example.json").resolve(), "The example cannot sign an APK.")
    try:
        values = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        raise ValueError("Invalid signing configuration file.") from None
    check(isinstance(values, dict) and set(values) == fields, "Unexpected signing fields.")
    for value in values.values():
        check(isinstance(value, str) and value.strip() and not re.search(r"[<>\r\n\x00]", value),
              "Replace every signing placeholder with a local value.")
    check(re.fullmatch(r"[A-Fa-f0-9]{64}", values["certificateSha256"]), "Invalid certificate SHA-256.")
    for field in ("keystore", "passwordFile"):
        local = (path.resolve().parent / values[field]).resolve()
        check(local.is_file(), "Missing local signing file. No key was created.")
        values[field] = local
    check(values["keystore"] != values["passwordFile"], "Use separate local signing files.")
    return values


def options():
    cli = argparse.ArgumentParser(description=__doc__)
    mode = cli.add_mutually_exclusive_group(required=True)
    mode.add_argument("--unsigned", action="store_true", help="Compile and verify an unsigned APK")
    mode.add_argument("--signing-config", type=Path, metavar="FILE", help="Explicit local signing configuration")
    cli.add_argument("--sdk", type=Path, help="Android SDK directory (or ANDROID_HOME)")
    cli.add_argument("--android-jar", type=Path, help="Override Platform 35 android.jar")
    cli.add_argument("--tools", type=Path, help="Override Build Tools 35.0.0 directory")
    cli.add_argument("--jdk", type=Path, help="JDK directory (or JAVA_HOME or javac on PATH)")
    return cli.parse_args()


def main():
    args = options()
    signing = configure_signing(args.signing_config) if args.signing_config else None
    home = args.sdk or os.getenv("ANDROID_HOME") or os.getenv("ANDROID_SDK_ROOT")
    check(home or (args.android_jar and args.tools), "Provide --sdk or set ANDROID_HOME.")
    sdk = (args.android_jar or Path(home)/"platforms/android-35/android.jar").resolve()
    bt = (args.tools or Path(home)/"build-tools"/TOOLS_VERSION).resolve()
    java_home = args.jdk or os.getenv("JAVA_HOME")
    if not java_home:
        compiler = shutil.which("javac")
        check(compiler, "Provide --jdk or set JAVA_HOME.")
        java_home = Path(compiler).resolve().parents[1]
    jdk = Path(java_home).resolve()/"bin"
    java, javac = (jdk/(name+EXE) for name in ("java", "javac"))
    aapt, aapt2, align, dexdump = (bt/(name+EXE) for name in ("aapt", "aapt2", "zipalign", "dexdump"))
    d8, signer, stub = bt/"lib/d8.jar", bt/"lib/apksigner.jar", bt/"core-lambda-stubs.jar"
    inputs = [sdk, aapt, aapt2, align, dexdump, d8, signer, stub, java, javac]
    for tool in inputs:
        check(tool.is_file(), "Missing tool: "+tool.name)
    node = shutil.which("node")
    check(node, "Node.js required for the local draft guard tests.")
    out, tmp, evidence = ROOT/"out", ROOT/"tmp", ROOT/"evidence"
    for directory in (out, tmp, evidence, ROOT/"build"):
        directory.mkdir(exist_ok=True, mode=0o700)
        check(directory.resolve() == directory, "Unexpected build directory.")
    work = Path(tempfile.mkdtemp(prefix="native-", dir=ROOT/"build"))
    env = {k:v for k,v in os.environ.items() if k.upper() in ("PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "SYSTEMDRIVE")}
    env.update(TMP=str(tmp), TEMP=str(tmp), TMPDIR=str(tmp), HOME=str(tmp), USERPROFILE=str(tmp), JAVA_HOME=str(jdk.parent))
    jvm = ["-XX:-UsePerfData", "-Djava.io.tmpdir="+str(tmp), "-Duser.home="+str(tmp),
           "-Dfile.encoding=UTF-8", "-Duser.language=en", "-Duser.country=US"]
    jargs = ["-J"+s for s in jvm]

    def run(*cmd, sensitive=False):
        proc = subprocess.run(list(map(str,cmd)), capture_output=True, env=env, cwd=ROOT,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        text = (proc.stdout+proc.stderr).decode("utf-8", "replace").strip()
        if proc.returncode:
            if sensitive:
                raise ValueError("Local signing or verification failed. Check your local configuration.")
            raise ValueError(Path(cmd[0]).name+" failed: "+text[:900])
        return text

    src = ROOT/"src/com/tradeloom/enterprise"
    activity = (src/"MainActivity.java").read_text(encoding="utf8")
    check(activity.index("setContentView(root)") < activity.index("configureInsets();"), "Install content before insets")
    check("getWindow().getInsetsController()" not in activity and
          activity.index("root.post(") < activity.index("!root.isAttachedToWindow()") <
          activity.index("root.getWindowInsetsController()") < activity.index("if(ctl!=null)"), "Android 11 startup guard")
    meta = ET.parse(ROOT/"AndroidManifest.xml").getroot()
    check(meta.attrib["package"] == PACKAGE and meta.get(ANDROID+"versionCode") == VERSION, "Unexpected package or version")
    check([x.attrib[ANDROID+"name"] for x in meta.findall("uses-permission")] == ["android.permission.INTERNET"], "Permissions")
    companions = {"top.dshorb.app", "io.github.ccch1mneyyy.dsh_app"}
    check({x.attrib[ANDROID+"name"] for x in meta.findall("queries/package")} == companions, "Companion package queries")
    check(all(meta.find("application").get(ANDROID+k) == "false" for k in
              ("debuggable","allowBackup","usesCleartextTraffic")), "Application policy")
    tests, gen, classes, dex = (work/k for k in ("tests", "generated", "classes", "dex"))
    for folder in (tests, gen, classes, dex):
        folder.mkdir()
    run(javac, *jargs, "-encoding", "UTF-8", "--release", "8", "-Xlint:-options", "-cp", sdk,
        "-d", tests, src/"Portal.java", src/"Identity.java", "tests/PolicyTest.java")
    policy = run(java, *jvm, "-cp", str(tests)+os.pathsep+str(sdk), PACKAGE+".PolicyTest")
    guard = run(node, "tests/guard.test.js")
    print(policy, guard, sep="\n", flush=True)
    run(aapt2, "compile", "--dir", "res", "-o", work/"resources.zip")
    run(aapt2, "link", "-I", sdk, "--manifest", "AndroidManifest.xml", "--java", gen, "-o",
        work/"resources.apk", work/"resources.zip")
    files = sorted(src.glob("*.java")) + sorted(gen.rglob("*.java"))
    run(javac, *jargs, "-encoding", "UTF-8", "-source", "8", "-target", "8", "-Xlint:-options",
        "-parameters", "-bootclasspath", str(sdk)+os.pathsep+str(stub), "-d", classes, *files)
    with ZipFile(work/"classes.jar", "w", ZIP_DEFLATED) as jar:
        for f in sorted(classes.rglob("*.class")):
            jar.writestr(ZipInfo(f.relative_to(classes).as_posix()), f.read_bytes(), ZIP_DEFLATED)
    run(java, *jvm, "-cp", d8, "com.android.tools.r8.D8", "--min-api", "26", "--release", "--lib", sdk,
        "--output", dex, work/"classes.jar")
    check([p.name for p in dex.glob("*.dex")] == ["classes.dex"], "Unexpected DEX output")
    with ZipFile(work/"resources.apk", "a", ZIP_DEFLATED) as apk:
        apk.writestr(ZipInfo("classes.dex"), (dex/"classes.dex").read_bytes(), ZIP_DEFLATED)
    run(align, "-f", "4", work/"resources.apk", work/"aligned.apk")
    kind = "local" if signing else "unsigned"
    name = "TradeLoom-enterprise-"+kind+"-"+VERSION+".apk"
    dest = work/"aligned.apk"
    if signing:
        dest = work/name
        run(java, *jvm, "-jar", signer, "sign", "--ks", signing["keystore"],
            "--ks-key-alias", signing["alias"], "--ks-pass", "file:"+str(signing["passwordFile"]),
            "--v1-signing-enabled", "false", "--v2-signing-enabled", "true", "--v3-signing-enabled", "true",
            "--v4-signing-enabled", "false", "--out", dest, work/"aligned.apk", sensitive=True)
        ver = run(java, *jvm, "-jar", signer, "verify", "--verbose", "--print-certs",
                  "--min-sdk-version", "26", dest, sensitive=True)
        check(all(re.search("Verified using "+v+" scheme .*: true", ver) for v in ("v2","v3")), "Signature schemes")
        certs = re.findall(r"Signer #\d+ certificate SHA-256 digest: ([a-f0-9]+)", ver)
        check(certs == [signing["certificateSha256"].lower()], "Unexpected local signer.")
    run(align, "-c", "-v", "4", dest)
    # Legacy aapt on Windows cannot decode non-ASCII absolute project paths.
    relative = dest.relative_to(ROOT)
    badging = run(aapt, "dump", "badging", relative)
    perm = run(aapt, "dump", "permissions", relative)
    tree = run(aapt, "dump", "xmltree", relative, "AndroidManifest.xml")
    for token in ("versionCode='"+VERSION+"'", "versionName='1.0.0-test.5'", "name='"+PACKAGE+"'",
                  "sdkVersion:'26'", "targetSdkVersion:'35'", "launchable-activity: name='"+PACKAGE+".MainActivity'"):
        check(token in badging, "Missing metadata "+token)
    check(re.findall("uses-permission: name='([^']+)'", perm) == ["android.permission.INTERNET"], "Packaged permissions")
    check("application-debuggable" not in badging, "Unexpected debug mode")
    check(all(key in tree for key in companions), "Missing package visibility")
    with ZipFile(dest) as apk:
        check(apk.testzip() is None, "Archive integrity")
        names = apk.namelist()
        check(len(names)==len(set(names)) and all(n in ("AndroidManifest.xml","resources.arsc","classes.dex") or
              n.startswith("res/") for n in names), "Unexpected APK contents")
        check(apk.read("res/raw/guard.js") == (ROOT/"res/raw/guard.js").read_bytes(), "Script mismatch")
        check(apk.read("classes.dex") == (dex/"classes.dex").read_bytes(), "DEX mismatch")
        payload = {n:hashlib.sha256(apk.read(n)).hexdigest() for n in names}
    desc = run(dexdump, dex.relative_to(ROOT)/"classes.dex")
    for cls in ("EnterpriseView","MainActivity","Identity","Portal","LoomUI"):
        check("Lcom/tradeloom/enterprise/"+cls+";" in desc, "Missing "+cls)
    result = {"apk":name, "apkSHA256":digest(dest), "applicationId":PACKAGE, "versionCode":int(VERSION),
              "versionName":"1.0.0-test.5", "minSdk":26, "targetSdk":35, "compileSdk":35,
              "signing":"local v2/v3 verified" if signing else "unsigned", "permissions":["android.permission.INTERNET"],
              "payloadSHA256":payload, "tests":[policy,guard], "deviceLaunched":False, "productionContact":False,
              "buildTools":run(aapt2,"version"), "jdk":run(javac,*jargs,"-version"),
              "d8":run(java,*jvm,"-cp",d8,"com.android.tools.r8.D8","--version"),
              "toolsSHA256":{p.name:digest(p) for p in inputs}}
    shutil.copyfile(dest, out/name)
    check(digest(out/name) == result["apkSHA256"], "Output digest mismatch")
    (out/(name+".sha256")).write_text(result["apkSHA256"]+"  "+name+"\n", encoding="utf8")
    (evidence/(kind+".json")).write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n", encoding="utf8")
    print("Verified", kind, name, result["apkSHA256"])


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, ET.ParseError) as exc:
        raise SystemExit("Build stopped: "+(str(exc) if not isinstance(exc, OSError) else "Local file or tool unavailable."))
