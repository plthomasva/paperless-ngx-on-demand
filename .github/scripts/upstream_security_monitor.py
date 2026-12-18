#!/usr/bin/env python3
"""Upstream security monitor for upstream-blocked npm advisories.

Checks `npm audit --json` in `/` and `/docs` for tracked upstream-blocked
advisories (currently `minimatch` via `@stryker-mutator/core` in `/` and
`css-what` via `astro` in `/docs`).

When an upstream fix becomes available without a breaking downgrade, opens or
updates a single tracking issue (assigned to the repo owner), commenting only
when the set of actionable items changes. While all tracked advisories remain
blocked upstream or are resolved, closes any stale tracking issue.
"""

import argparse
import hashlib
import json
import shutil
import subprocess
import sys

TITLE = "Upstream security fixes available"
LABEL = "upstream-security-monitor"
MARKER = "<!-- upstream-security-monitor-fingerprint:"

TRACKED_TARGETS = (
    {
        "id": "root-minimatch",
        "scope": "/",
        "prefix": None,
        "package": "minimatch",
        "upstream": "@stryker-mutator/core",
    },
    {
        "id": "docs-css-what",
        "scope": "/docs",
        "prefix": "docs",
        "package": "css-what",
        "upstream": "astro / svgo / css-select",
    },
)


def gh(*args, input_text=None):
    result = subprocess.run(
        ["gh", *args], capture_output=True, text=True, input=input_text
    )
    if result.returncode != 0:
        raise RuntimeError(f"gh {' '.join(args)} failed: {result.stderr.strip()}")
    return result.stdout


def gh_json(*args):
    return json.loads(gh(*args) or "null")


def run_npm_audit(prefix=None):
    npm_bin = shutil.which("npm") or "npm"
    cmd = [npm_bin]
    if prefix:
        cmd += ["--prefix", prefix]
    cmd += ["audit", "--json"]
    result = subprocess.run(cmd, capture_output=True, text=True)
    if not result.stdout.strip():
        raise RuntimeError(f"{' '.join(cmd)} returned empty output: {result.stderr.strip()}")
    data = json.loads(result.stdout)
    if "error" in data:
        raise RuntimeError(f"{' '.join(cmd)} error: {data['error']}")
    return data


def classify_target(target, audit_data):
    """Classify a tracked advisory as resolved, fix-available, or blocked-upstream."""
    vulns = audit_data.get("vulnerabilities") or {}
    info = vulns.get(target["package"])
    if not info:
        return "resolved", "no longer reported by npm audit"

    fix = info.get("fixAvailable")
    if fix is True:
        return "fix-available", "non-breaking fix available via `npm audit fix`"
    if isinstance(fix, dict) and not fix.get("isSemVerMajor"):
        name = fix.get("name", target["package"])
        version = fix.get("version", "latest")
        return "fix-available", f"non-breaking update available: `{name}@{version}`"
    if isinstance(fix, dict) and fix.get("isSemVerMajor"):
        name = fix.get("name", target["package"])
        version = fix.get("version", "unknown")
        return (
            "blocked-upstream",
            f"only semver-major/downgrade fix reported (`{name}@{version}`)",
        )
    return "blocked-upstream", "no upstream fix available yet (`fixAvailable: false`)"


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", required=True)
    parser.add_argument("--assignee", default="")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    audits = {}
    actionable = []
    for target in TRACKED_TARGETS:
        key = target["prefix"] or "root"
        if key not in audits:
            audits[key] = run_npm_audit(target["prefix"])
        status, detail = classify_target(target, audits[key])
        print(
            f"[{target['scope']}] {target['package']} (via {target['upstream']}): "
            f"{status} — {detail}"
        )
        if status == "fix-available":
            actionable.append((target, detail))

    if args.dry_run:
        print(f"dry-run: {len(actionable)} actionable upstream fix(es)")
        return 0

    fingerprint = hashlib.sha256(
        json.dumps(sorted((t["id"], d) for t, d in actionable)).encode()
    ).hexdigest()[:16]

    existing = gh_json(
        "issue", "list", "-R", args.repo, "--state", "open",
        "--label", LABEL, "--json", "number,body,url",
    )
    issue = existing[0] if existing else None

    if not actionable:
        if issue:
            gh(
                "issue", "close", str(issue["number"]), "-R", args.repo,
                "--comment",
                "No actionable upstream fixes remain open (resolved or blocked upstream). Closing until a new upstream fix is detected.",
            )
            print(f"closed tracking issue #{issue['number']}")
        else:
            print("all tracked advisories still blocked or resolved; no tracking issue")
        return 0

    lines = [
        "Upstream fixes are now available for previously blocked security advisories:",
        "",
    ]
    for target, detail in sorted(actionable, key=lambda item: item[0]["id"]):
        lines.append(
            f"- [ ] `{target['scope']}` `{target['package']}` "
            f"(via `{target['upstream']}`): {detail}"
        )
    lines += [
        "",
        "Maintained by the upstream security monitor workflow; it comments only "
        "when this set changes and closes itself when no actionable items remain.",
        f"{MARKER} {fingerprint} -->",
    ]
    body = "\n".join(lines)

    if issue is None:
        gh(
            "label", "create", LABEL, "-R", args.repo,
            "--description", "Tracking issue maintained by the upstream security monitor",
            "--color", "0E8A16", "--force",
        )
        create = [
            "issue", "create", "-R", args.repo, "--title", TITLE,
            "--label", LABEL, "--body-file", "-",
        ]
        if args.assignee:
            create += ["--assignee", args.assignee]
        url = gh(*create, input_text=body).strip()
        print(f"created tracking issue {url}")
        return 0

    old_fingerprint = ""
    for line in (issue.get("body") or "").splitlines():
        if MARKER in line:
            old_fingerprint = line.split(MARKER)[1].strip().removesuffix("-->").strip()

    gh(
        "issue", "edit", str(issue["number"]), "-R", args.repo,
        "--body-file", "-", input_text=body,
    )
    if old_fingerprint != fingerprint:
        gh(
            "issue", "comment", str(issue["number"]), "-R", args.repo,
            "--body", "The set of available upstream security fixes changed; see the updated list above.",
        )
        print(f"updated tracking issue #{issue['number']} and commented (set changed)")
    else:
        print(f"updated tracking issue #{issue['number']} (set unchanged, no comment)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
