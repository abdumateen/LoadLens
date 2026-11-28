#!/usr/bin/env python3
"""
Load observations from the API miner's JSONL output and run the Stage 1 fit.

The API miner outputs flat dicts with features, but Observation expects a Bundle object.
This script converts the flat dicts into Bundle objects, wraps them in Observations,
and feeds them to fit().

Usage:
    python scripts/run_fit_on_api_data.py --input data/stage1_observations.jsonl --out docs/stage1-results.md
"""

import argparse
import json
from pathlib import Path

from loadlens.schema import Bundle
from loadlens.stage1.fit import fit
from loadlens.stage1.mine import Observation
from loadlens.stage1.report import render


def flat_to_bundle(data: dict) -> Bundle:
    """Convert a flat feature dict from the API miner into a Bundle object."""
    features = data["features"]
    missing = data["missing"]

    # Build the Bundle with available features
    bundle_dict = {
        "schema_version": "0.1.0",
        "bundle_id": data["sha"],
        "produced_by": "api-miner",
        "change_id": data["sha"],
        "files_touched": features.get("files_touched", 0),
        "hunks": features.get("hunks", 0),
        "changed_lines": {
            "added": features.get("changed_lines", 0) // 2,  # rough split
            "removed": features.get("changed_lines", 0) // 2,
            "total": features.get("changed_lines", 0),
        },
        "checks": [],
        "capture_bytes": {
            "stdout": 0,
            "stderr": 0,
            "total": 0,
            "raw_total": None,
            "cap_per_file": None,
        },
        "failure_classes": [],
        "unverified_claims": 0,
        "file_order": [],
        "ownership_spread": {"directories": 0, "teams": None},
        "provenance": {"started_at": "", "ended_at": ""},
        "missing_mask": {
            "files_touched": "files_touched" in missing,
            "hunks": "hunks" in missing,
            "changed_lines": "changed_lines" in missing,
            "checks": True,
            "capture_bytes": "capture_density" in missing,
            "failure_classes": "failure_classes_present" in missing,
            "unverified_claims": "unverified_claims" in missing,
            "file_order": "order_entropy" in missing,
        },
    }

    return Bundle.from_json(bundle_dict)


def main():
    parser = argparse.ArgumentParser(description="Run Stage 1 fit on API-mined data")
    parser.add_argument("--input", required=True, help="JSONL file from API miner")
    parser.add_argument("--out", required=True, help="Output Markdown report path")
    args = parser.parse_args()

    print(f"Loading observations from {args.input}...", file=sys.stderr)

    observations = []
    with Path(args.input).open() as f:
        for _line_num, line in enumerate(f, 1):
            data = json.loads(line)

            # Convert flat dict to Bundle
            bundle = flat_to_bundle(data)

            # Wrap in Observation
            obs = Observation(
                repo=data["repo"],
                sha=data["sha"],
                label=data["label"],
                bucket=tuple(data["buckets"].values()),  # (files_bucket, lines_bucket)
                committed_at=0,  # not available from API miner
                bundle=bundle,
            )
            observations.append(obs)

    print(f"Loaded {len(observations)} observations", file=sys.stderr)
    print(f"Positives: {sum(1 for o in observations if o.label == 1)}", file=sys.stderr)
    print(f"Negatives: {sum(1 for o in observations if o.label == 0)}", file=sys.stderr)
    print(f"Repos: {len({o.repo for o in observations})}", file=sys.stderr)

    print("\nFitting model...", file=sys.stderr)
    result = fit(observations)

    print("Rendering report...", file=sys.stderr)
    report = render(result)

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(report)

    print(f"\nWrote report to {args.out}", file=sys.stderr)
    print("\n" + "=" * 80, file=sys.stderr)
    print(report, file=sys.stderr)


if __name__ == "__main__":
    import sys

    main()
