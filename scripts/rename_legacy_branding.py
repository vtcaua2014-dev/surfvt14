#!/usr/bin/env python3
"""Rename legacy public SurfVT14 references to the Player14 namespace."""
import json
import os
import re
import urllib.request
from pathlib import Path

REPO = os.environ.get("GITHUB_REPOSITORY", "vtcaua2014-dev/surfvt14")
TOKEN = os.environ.get("GITHUB_TOKEN", "")
OUT = Path("branding-rename-output")
OUT.mkdir(exist_ok=True)
PATTERN = re.compile(r"surf[\s._-]*vt[\s._-]*14", re.I)
TEXT_EXT = {".html", ".htm", ".js", ".mjs", ".css", ".json", ".md", ".txt", ".xml", ".yaml", ".yml", ".ts", ".tsx", ".jsx", ".svg"}

def api(method, path, payload=None):
    url = "https://api.github.com" + path
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "Player14-brand-migration",
        "Authorization": "Bearer " + TOKEN,
    }
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    request = urllib.request.Request(url, data=body, headers=headers, method=method)
    with urllib.request.urlopen(request, timeout=90) as response:
        return json.loads(response.read().decode("utf-8"))

def raw_text(path, commit):
    url = f"https://raw.githubusercontent.com/{REPO}/{commit}/{path}"
    request = urllib.request.Request(url, headers={"User-Agent": "Player14-brand-migration"})
    with urllib.request.urlopen(request, timeout=180) as response:
        return response.read().decode("utf-8")

def replacement(match):
    old = match.group(0)
    if old.isupper():
        return "PLAYER14"
    if old.islower():
        return "player14"
    if old[0].isupper():
        return "Player14"
    return "player14"

def main():
    if not TOKEN:
        raise RuntimeError("GITHUB_TOKEN is required")
    repo_info = api("GET", f"/repos/{REPO}")
    branch = repo_info["default_branch"]
    ref_path = f"/repos/{REPO}/git/refs/heads/{branch}"
    ref = api("GET", ref_path)
    parent_sha = ref["object"]["sha"]
    commit_data = api("GET", f"/repos/{REPO}/git/commits/{parent_sha}")
    base_tree_sha = commit_data["tree"]["sha"]
    tree_data = api("GET", f"/repos/{REPO}/git/trees/{parent_sha}?recursive=1")
    blobs = [item for item in tree_data["tree"] if item.get("type") == "blob"]

    report = {
        "repository": REPO, "branch": branch, "parent": parent_sha,
        "files_checked": 0, "changed_files": [], "total_replacements": 0,
        "errors": [],
    }
    tree_updates = []

    for item in blobs:
        path = item["path"]
        ext = Path(path).suffix.lower()
        # Only alter public website/build wrappers and the user-facing README.
        if not (path == "README.md" or path.startswith("public/")) or ext not in TEXT_EXT:
            continue
        try:
            source = raw_text(path, parent_sha)
            report["files_checked"] += 1
            updated, count = PATTERN.subn(replacement, source)
            if not count:
                continue
            blob = api("POST", f"/repos/{REPO}/git/blobs", {
                "content": updated,
                "encoding": "utf-8",
            })
            tree_updates.append({
                "path": path, "mode": "100644", "type": "blob", "sha": blob["sha"]
            })
            report["changed_files"].append({
                "path": path, "replacements": count,
                "old_blob": item["sha"], "new_blob": blob["sha"],
            })
            report["total_replacements"] += count
            print(f"UPDATED_SOURCE={path} REPLACEMENTS={count}", flush=True)
        except Exception as exc:
            report["errors"].append({"path": path, "error": str(exc)[:500]})

    if report["errors"]:
        raise RuntimeError("One or more public source files could not be scanned; refusing partial rename")

    if tree_updates:
        latest_ref = api("GET", ref_path)
        if latest_ref["object"]["sha"] != parent_sha:
            raise RuntimeError("The default branch changed during migration; refusing to overwrite a newer commit")
        new_tree = api("POST", f"/repos/{REPO}/git/trees", {
            "base_tree": base_tree_sha,
            "tree": tree_updates,
        })
        commit = api("POST", f"/repos/{REPO}/git/commits", {
            "message": "Rename legacy public branding to Player14",
            "tree": new_tree["sha"],
            "parents": [parent_sha],
        })
        api("PATCH", ref_path, {"sha": commit["sha"], "force": False})
        report["commit"] = commit["sha"]
        report["commit_url"] = commit["html_url"]
        report["committed_files"] = len(tree_updates)
    else:
        report["commit"] = None
        report["committed_files"] = 0

    (OUT / "rename-report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print("RENAME_SUMMARY=" + json.dumps({
        "files_checked": report["files_checked"],
        "changed_files": len(report["changed_files"]),
        "total_replacements": report["total_replacements"],
        "commit": report["commit"],
        "errors": len(report["errors"]),
    }, ensure_ascii=False), flush=True)

    # Verify the branch after the commit (or current branch if no replacements).
    verify_ref = api("GET", ref_path)
    verify_sha = verify_ref["object"]["sha"]
    verify_tree = api("GET", f"/repos/{REPO}/git/trees/{verify_sha}?recursive=1")
    remaining = []
    for item in verify_tree["tree"]:
        path = item["path"]
        ext = Path(path).suffix.lower()
        if not (path == "README.md" or path.startswith("public/")) or ext not in TEXT_EXT:
            continue
        try:
            if PATTERN.search(raw_text(path, verify_sha)):
                remaining.append(path)
        except Exception as exc:
            raise RuntimeError(f"Post-commit verification failed for {path}: {exc}")
    if remaining:
        raise RuntimeError("Legacy branding remains in public source files: " + ", ".join(remaining))
    print("PUBLIC_SOURCE_VERIFICATION=clean", flush=True)

if __name__ == "__main__":
    main()
