"""Compare the published runtime SBOM with Alpine main on every supported ABI."""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import re
import subprocess
import tarfile
import urllib.request
from pathlib import Path

from scripts.network_retry import read_with_retry

ARCHES = {"linux/amd64": "x86_64", "linux/arm64": "aarch64",
          "linux/arm/v6": "armhf", "linux/arm/v7": "armv7"}
REQUIRED = {"apk-tools", "busybox", "libssl3", "libcrypto3", "zlib"}
IMAGE = "ghcr.io/woosungchoi/nginx-http3"


def versions(branch, arch):
    url = f"https://dl-cdn.alpinelinux.org/alpine/v{branch}/main/{arch}/APKINDEX.tar.gz"

    def download():
        with urllib.request.urlopen(url, timeout=30) as response:
            return response.read()

    # Use the CDN index only as a change signal. Both build stages still use
    # apk's own signed repositories for package selection and installation.
    with tarfile.open(fileobj=io.BytesIO(read_with_retry(download)), mode="r:gz",
                      ignore_zeros=True) as tar:
        entry = tar.getmember("APKINDEX")
        if not entry.isfile() or entry.size > 64 * 1024 * 1024:
            raise ValueError("invalid Alpine package index")
        text = tar.extractfile(entry).read().decode()
    return dict(re.findall(r"^P:([^\n]+)\nV:([^\n]+)$", text, re.M))


def packages(sbom, platform):
    rows = sbom[platform]["SPDX"]["packages"]
    installed = {p["name"]: p["versionInfo"] for p in rows if any(
        ref.get("referenceLocator", "").startswith("pkg:apk/alpine/")
        for ref in p.get("externalRefs", []))}
    if not REQUIRED <= installed.keys():
        raise ValueError(f"{platform}: incomplete APK inventory")
    return installed


def drift(sbom, branch):
    changes = {}
    for platform, arch in ARCHES.items():
        current = packages(sbom, platform)
        available = versions(branch, arch)
        missing = sorted(current.keys() - available.keys())
        if missing:
            raise ValueError(f"{platform}: missing from Alpine {branch} main: {missing}")
        for name, old in sorted(current.items()):
            if old != available[name]:
                changes[f"{platform}/{name}"] = [old, available[name]]
        print(f"{platform}: checked {len(current)} runtime packages")
    return changes


def inspect(image):
    return json.loads(subprocess.check_output(
        ["docker", "buildx", "imagetools", "inspect", image, "--format", "{{json .SBOM}}"],
        timeout=180))


def refresh_key(changes, previous):
    if not changes:
        return previous
    return hashlib.sha256(json.dumps(changes, sort_keys=True).encode()).hexdigest()


def audit_binary(image, platform, nginx, branch):
    # The Dockerfile also checks the builder/runtime pair before publication.
    cmd = ["docker", "run", "--rm", "--pull=always", "--network", "none",
           "--platform", platform, image, "sh", "-ec",
           "cat /etc/alpine-release; nginx -V 2>&1"]
    output = subprocess.check_output(cmd, text=True, timeout=240)
    release, report = output.split("\n", 1)
    verify_binary(report, release, nginx, branch)
    print(platform, release, *report.splitlines()[:3])


def verify_binary(report, release, nginx, branch):
    if not re.search(r"^nginx version: nginx/" + re.escape(nginx) + r"(?:\s|$)", report, re.M):
        raise ValueError("unexpected nginx version")
    if not release.startswith(branch + "."):
        raise ValueError("unexpected Alpine branch")
    if "built with OpenSSL " not in report or "running with" in report:
        raise ValueError("unverified or mismatched OpenSSL runtime")


def main():
    from scripts.update_versions import extract_pins
    parser = argparse.ArgumentParser()
    parser.add_argument("--digest", required=True)
    args = parser.parse_args()
    if not re.fullmatch(r"sha256:[a-f0-9]{64}", args.digest):
        parser.error("expected published digest")
    image = IMAGE + "@" + args.digest
    pins = extract_pins(Path("Dockerfile").read_text())
    branch = pins["ALPINE_IMAGE"].split(":")[1].split("@")[0]
    for platform in ARCHES:
        audit_binary(image, platform, pins["NGINX_VERSION"], branch)
    changes = drift(inspect(image), branch)
    if changes:
        raise SystemExit(f"outdated runtime packages: {changes}")


if __name__ == "__main__":
    main()
