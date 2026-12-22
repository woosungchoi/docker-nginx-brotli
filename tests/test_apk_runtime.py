import io
import json
import tarfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import apk_runtime as apk
from scripts.action_versions import PIN, latest
from scripts.dependency_policy import permitted_change
from scripts.update_versions import extract_pins, replace_pins


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.sbom = {p: {"SPDX": {"packages": [
            {"name": name, "versionInfo": "1", "externalRefs": [
                {"referenceLocator": "pkg:apk/alpine/" + name + "@1"}]}
            for name in sorted(apk.REQUIRED)]}} for p in apk.ARCHES}

    def test_runtime_only_refresh_and_no_churn(self):
        current = dict.fromkeys(apk.REQUIRED, "1")
        with patch.object(apk, "versions", return_value=current):
            self.assertEqual(apk.drift(self.sbom, "3.25"), {})
        self.assertEqual(apk.refresh_key({}, "old"), "old")
        with patch.object(apk, "versions", side_effect=lambda _, arch: (
                current | {"libssl3": "2"} if arch == "armhf" else current)):
            changes = apk.drift(self.sbom, "3.25")
        self.assertEqual(changes, {"linux/arm/v6/libssl3": ["1", "2"]})
        base = Path("Dockerfile").read_text()
        pins = extract_pins(base)
        key = apk.refresh_key(changes, pins["APK_REFRESH_SHA256"])
        self.assertEqual(key, apk.refresh_key(changes, key))
        head = replace_pins(base, pins | {"APK_REFRESH_SHA256": key})
        self.assertTrue(permitted_change(base, head))
        self.assertFalse(permitted_change(base, head.replace("apk upgrade", "apk list")))

    def test_fail_closed_for_partial_inventory(self):
        with patch.object(apk, "versions", return_value={}):
            with self.assertRaises(ValueError):
                apk.drift(self.sbom, "3.25")
        self.sbom["linux/amd64"]["SPDX"]["packages"].pop()
        with self.assertRaises(ValueError):
            apk.packages(self.sbom, "linux/amd64")

    def test_build_runtime_pair(self):
        report = "nginx version: nginx/1.30.9 (build)\nbuilt with OpenSSL 3.5.10"
        apk.verify_binary(report, "3.25.1", "1.30.9", "3.25")
        for text, version in [(report + " (running with OpenSSL 3.5.9)", "3.25.1"),
                              (report, "3.23.8"), (report, "3.250.1"),
                              (report.replace("1.30.9", "1.30.90"), "3.25.1"),
                              (report.splitlines()[0], "3.25.1")]:
            with self.subTest(text=text, version=version), self.assertRaises(ValueError):
                apk.verify_binary(text, version, "1.30.9", "3.25")

    def test_external_actions_are_detected_and_pinned(self):
        for path in Path(".github/workflows").glob("*.yml"):
            for line in path.read_text().splitlines():
                if "uses: " in line and "uses: ./" not in line and line.lstrip().startswith(("uses:", "- uses:")):
                    self.assertRegex(line, PIN)

    def test_index_parser(self):
        index = b"C:abc\nP:libssl3\nV:3.5.10-r0\nA:aarch64\n\nP:libapk\nV:3.0.14-r0\n"
        archive = io.BytesIO()
        with tarfile.open(mode="w:gz", fileobj=archive) as tar:
            entry = tarfile.TarInfo("APKINDEX")
            entry.size = len(index)
            tar.addfile(entry, io.BytesIO(index))
        archive.seek(0)
        with patch("urllib.request.urlopen", return_value=archive) as download:
            versions = apk.versions("3.25", "aarch64")
        self.assertIn("/v3.25/main/aarch64/", download.call_args.args[0])
        self.assertEqual(versions, {"libssl3": "3.5.10-r0", "libapk": "3.0.14-r0"})

    def test_digest_audit_and_no_tag_fallback(self):
        pins = extract_pins(Path("Dockerfile").read_text())
        report = "3.25.1\nnginx version: nginx/" + pins["NGINX_VERSION"] + "\nbuilt with OpenSSL 3.5.10"
        image = apk.IMAGE + "@sha256:" + "a" * 64
        with patch("subprocess.check_output", side_effect=[report, json.dumps(self.sbom)]) as calls:
            apk.audit_binary(image, "linux/arm/v7", pins["NGINX_VERSION"], "3.25")
            self.assertEqual(apk.inspect(image), self.sbom)
        for call in calls.call_args_list:
            self.assertIn(image, call.args[0])
        self.assertIn("linux/arm/v7", calls.call_args_list[0].args[0])

    def test_release_tag_is_resolved_to_commit(self):
        with patch("subprocess.check_output", side_effect=['{"tag_name":"v7.0.1"}', '{"sha":"abc"}']):
            self.assertEqual(latest("actions/checkout"), ("v7.0.1", "abc"))
        with patch("subprocess.check_output", return_value='{"tag_name":"untrusted/tag"}'):
            with self.assertRaises(ValueError):
                latest("actions/checkout")
