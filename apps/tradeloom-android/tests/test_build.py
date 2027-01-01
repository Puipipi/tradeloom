"""Exercise early CLI failures using synthetic paths. Never read a local signer."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT/"signing.example.json"


class BuildSelection(unittest.TestCase):
    def setUp(self):
        scratch = ROOT/"tmp"
        scratch.mkdir(exist_ok=True)
        temp = tempfile.TemporaryDirectory(dir=scratch)
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)
        self.local = self.work/"example.json"

    def rejected(self, expected, *args):
        proc = subprocess.run([sys.executable, "-I", "-B", str(ROOT/"build.py"), *args],
                              cwd=self.work, capture_output=True, text=True, encoding="utf8", errors="replace")
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn(expected, proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)
        self.assertNotIn("Workspace", proc.stdout)
        self.assertNotIn("Verified", proc.stdout)

    def test_no_implicit_mode(self):
        self.rejected("--unsigned")

    def test_cannot_fall_back_to_unsigned(self):
        self.rejected("not allowed", "--unsigned", "--signing-config", str(self.local))

    def test_missing_config(self):
        self.rejected("configuration missing", "--signing-config", str(self.local))

    def test_unchanged_template(self):
        self.rejected("example cannot sign", "--signing-config", str(EXAMPLE))
        self.local.write_bytes(EXAMPLE.read_bytes())
        self.rejected("placeholder", "--signing-config", self.local.name)

    def test_invalid_and_incomplete_config(self):
        self.local.write_text("{", encoding="utf8")
        self.rejected("Invalid signing configuration", "--signing-config", self.local.name)
        self.local.write_text("{}", encoding="utf8")
        self.rejected("Unexpected signing fields", "--signing-config", self.local.name)

    def test_invalid_pin_and_absent_files(self):
        config = {"keystore":"missing.p12", "passwordFile":"missing.pass",
                  "alias":"example", "certificateSha256":"not-a-digest"}
        self.local.write_text(json.dumps(config), encoding="utf8")
        self.rejected("Invalid certificate SHA-256", "--signing-config", self.local.name)
        config["certificateSha256"] = "0"*64
        self.local.write_text(json.dumps(config), encoding="utf8")
        self.rejected("Missing local signing file", "--signing-config", self.local.name)
        self.assertFalse((self.work/"missing.p12").exists())
        self.assertFalse((self.work/"missing.pass").exists())


if __name__ == "__main__":
    unittest.main()
