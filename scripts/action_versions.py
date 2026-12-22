"""Report workflow release drift independently of Dependabot PR scheduling."""
import json
import os
from pathlib import Path
import re
import subprocess

PIN = re.compile(r"^\s*(?:- )?uses:\s+([\w.-]+/[\w.-]+)@([0-9a-f]{40})\b", re.M)


def latest(repo):
    def api(suffix):
        return json.loads(subprocess.check_output(
            ["gh", "api", f"repos/{repo}/{suffix}"], timeout=30))

    tag = api("releases/latest")["tag_name"]
    if not re.fullmatch(r"v?[0-9]+(?:\.[0-9]+){1,2}", tag):
        raise ValueError(f"{repo}: unexpected stable tag")
    return tag, api("commits/" + tag)["sha"]


def main():
    pins = {pin for path in Path(".github/workflows").glob("*.yml")
            for pin in PIN.findall(path.read_text())}
    if not pins:
        raise ValueError("no pinned workflows found")
    lines = ["### GitHub Actions release check"]
    for repo, sha in sorted(pins):
        tag, expected = latest(repo)
        status = "current" if expected == sha else "update available"
        lines.append(f"- {repo} at {sha[:10]} — {status} ({tag})")
        if expected != sha:
            print(f"::warning::{repo} has a newer release {tag}. Check the Dependabot group.")
    summary = "\n".join(lines)
    print(summary)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as out:
            print(summary, file=out)


if __name__ == "__main__":
    main()
