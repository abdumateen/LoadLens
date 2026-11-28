#!/usr/bin/env python3
"""
Mine revert commits from GitHub API for LoadLens Stage 1 calibration.

Usage:
    python scripts/mine_reverts_api.py --token ghp_YOUR_TOKEN --repos-list repos.txt --out stage1_observations.jsonl

repos.txt format (one org/repo per line):
    fastapi/fastapi
    pydantic/pydantic
    astral-sh/ruff
    ...

Output: JSONL file with one Observation per line, compatible with loadlens.stage1.fit
"""

import argparse
import json
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

import requests

GITHUB_API = "https://api.github.com"
REVERT_PATTERNS = [
    "This reverts commit",  # merge-commit style
    "Revert ",  # title-only style
    "Reverts .*#",  # squash-merge PR style
]


def fetch_commits(repo: str, token: str, since: datetime, per_page: int = 100) -> list[dict]:
    """Fetch commits from a repo since a date, paginated."""
    url = f"{GITHUB_API}/repos/{repo}/commits"
    params = {"since": since.isoformat() + "Z", "per_page": per_page}
    headers = {"Authorization": f"token {token}", "Accept": "application/vnd.github.v3+json"}

    commits = []
    page = 1
    while True:
        params["page"] = page
        resp = requests.get(url, headers=headers, params=params, timeout=30)

        if resp.status_code == 403:
            # Rate limit
            reset = int(resp.headers.get("X-RateLimit-Reset", time.time() + 60))
            wait = max(0, reset - int(time.time())) + 5
            print(f"Rate limited. Waiting {wait}s...", file=sys.stderr)
            time.sleep(wait)
            continue

        if resp.status_code != 200:
            print(f"Error fetching {repo} page {page}: {resp.status_code}", file=sys.stderr)
            break

        data = resp.json()
        if not data:
            break

        commits.extend(data)
        page += 1

        # Rate limit check
        remaining = int(resp.headers.get("X-RateLimit-Remaining", 0))
        if remaining < 10:
            reset = int(resp.headers.get("X-RateLimit-Reset", time.time() + 60))
            wait = max(0, reset - int(time.time())) + 5
            print(f"Rate limit low ({remaining}). Waiting {wait}s...", file=sys.stderr)
            time.sleep(wait)

    return commits


def is_revert(commit: dict) -> bool:
    """Check if a commit message matches any revert pattern."""
    msg = commit["commit"]["message"]
    return any(pattern in msg or msg.startswith(pattern) for pattern in REVERT_PATTERNS)


def extract_revert_target_sha(commit: dict) -> str | None:
    """Extract the SHA being reverted from the commit message."""
    msg = commit["commit"]["message"]

    # Pattern 1: "This reverts commit <sha>."
    if "This reverts commit" in msg:
        parts = msg.split("This reverts commit")
        if len(parts) > 1:
            sha_part = parts[1].strip().split()[0].rstrip(".")
            if len(sha_part) >= 7 and all(c in "0123456789abcdef" for c in sha_part):
                return sha_part

    # Pattern 2: "Reverts org/repo#1234"
    if "Reverts " in msg and "#" in msg:
        # This is a PR revert, not a commit revert — skip for now
        return None

    return None


def fetch_commit_stats(repo: str, sha: str, token: str) -> dict | None:
    """Fetch stats for a specific commit (files, additions, deletions)."""
    url = f"{GITHUB_API}/repos/{repo}/commits/{sha}"
    headers = {"Authorization": f"token {token}", "Accept": "application/vnd.github.v3+json"}

    resp = requests.get(url, headers=headers, timeout=30)
    if resp.status_code != 200:
        return None

    data = resp.json()
    return {
        "files_touched": len(data.get("files", [])),
        "added": sum(f.get("additions", 0) for f in data.get("files", [])),
        "removed": sum(f.get("deletions", 0) for f in data.get("files", [])),
    }


def bucket(value: int, boundaries: list[int]) -> int:
    """Assign a value to a bucket index."""
    for i, b in enumerate(boundaries):
        if value < b:
            return i
    return len(boundaries)


def main():
    parser = argparse.ArgumentParser(description="Mine revert commits via GitHub API")
    parser.add_argument("--token", required=True, help="GitHub personal access token")
    parser.add_argument("--repos-list", required=True, help="Path to file with org/repo per line")
    parser.add_argument("--out", required=True, help="Output JSONL file path")
    parser.add_argument(
        "--months-back", type=int, default=24, help="How many months to look back (default: 24)"
    )
    args = parser.parse_args()

    repos = [
        line.strip() for line in Path(args.repos_list).read_text().splitlines() if line.strip()
    ]
    since = datetime.now() - timedelta(days=args.months_back * 30)

    print(f"Mining {len(repos)} repos since {since.date()}...", file=sys.stderr)

    observations = []

    for repo in repos:
        print(f"\n{repo}:", file=sys.stderr)

        # Fetch commits
        commits = fetch_commits(repo, args.token, since)
        print(f"  Fetched {len(commits)} commits", file=sys.stderr)

        # Separate reverts from controls
        reverts = [c for c in commits if is_revert(c)]
        controls = [c for c in commits if not is_revert(c)]

        print(f"  Found {len(reverts)} reverts", file=sys.stderr)

        # For each revert, fetch the target commit's stats
        for revert in reverts:
            target_sha = extract_revert_target_sha(revert)
            if not target_sha:
                continue

            stats = fetch_commit_stats(repo, target_sha, args.token)
            if not stats:
                continue

            files_touched = stats["files_touched"]
            changed_lines = stats["added"] + stats["removed"]

            # Bucket-match a control
            files_bucket = bucket(files_touched, [5, 10, 20, 50])
            lines_bucket = bucket(changed_lines, [100, 500, 1000, 5000])

            # Find a control in the same bucket
            matching_controls = [
                c
                for c in controls
                if bucket(len(c.get("files", [])), [5, 10, 20, 50]) == files_bucket
                and bucket(
                    c["commit"].get("additions", 0) + c["commit"].get("deletions", 0),
                    [100, 500, 1000, 5000],
                )
                == lines_bucket
            ]

            if not matching_controls:
                continue

            # Sample one control
            control = matching_controls[0]
            control_stats = fetch_commit_stats(repo, control["sha"], args.token)
            if not control_stats:
                continue

            # Positive observation (the reverted commit)
            observations.append(
                {
                    "repo": repo,
                    "sha": target_sha,
                    "label": 1,  # positive
                    "features": {
                        "files_touched": files_touched,
                        "hunks": 0,  # not available via API without fetching patch
                        "changed_lines": changed_lines,
                        "capture_density": 0.0,  # not available
                        "failure_classes_present": 0,  # not available
                        "unverified_claims": 0,  # not available
                        "order_entropy": 0.0,  # not available without file order
                    },
                    "missing": [
                        "hunks",
                        "capture_density",
                        "failure_classes_present",
                        "unverified_claims",
                        "order_entropy",
                    ],
                    "buckets": {"files": files_bucket, "lines": lines_bucket},
                }
            )

            # Negative observation (the matched control)
            observations.append(
                {
                    "repo": repo,
                    "sha": control["sha"],
                    "label": 0,  # negative
                    "features": {
                        "files_touched": control_stats["files_touched"],
                        "hunks": 0,
                        "changed_lines": control_stats["added"] + control_stats["removed"],
                        "capture_density": 0.0,
                        "failure_classes_present": 0,
                        "unverified_claims": 0,
                        "order_entropy": 0.0,
                    },
                    "missing": [
                        "hunks",
                        "capture_density",
                        "failure_classes_present",
                        "unverified_claims",
                        "order_entropy",
                    ],
                    "buckets": {"files": files_bucket, "lines": lines_bucket},
                }
            )

    # Write output
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w") as f:
        for obs in observations:
            f.write(json.dumps(obs) + "\n")

    print(f"\nWrote {len(observations)} observations to {args.out}", file=sys.stderr)
    print(f"Positives: {sum(1 for o in observations if o['label'] == 1)}", file=sys.stderr)
    print(f"Negatives: {sum(1 for o in observations if o['label'] == 0)}", file=sys.stderr)
    print(f"Repos: {len({o['repo'] for o in observations})}", file=sys.stderr)


if __name__ == "__main__":
    main()
