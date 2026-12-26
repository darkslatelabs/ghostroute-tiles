#!/usr/bin/env python3
"""
Pick the states the daily camera build tries again on a fresh machine: those whose camera file in
the cameras-latest release was not replaced since --since, the start of the run.

It checks the release, not the job results, so a state counts as done only when its new file is
really there, whatever made its job fail.

Prints `matrix=` and `count=` lines for $GITHUB_OUTPUT. Tests: test_states_to_retry.py.
"""
import argparse
import json
import sys
from datetime import datetime


def parse(iso):
    return datetime.fromisoformat(iso.replace("Z", "+00:00"))


def without_new_file(rows, assets, since):
    done = {a["name"] for a in assets if a["state"] == "uploaded" and parse(a["updated_at"]) >= parse(since)}
    return [r for r in rows if f"cameras-{r['id']}.json" not in done]


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--matrix", required=True, help="the run's build matrix (JSON)")
    p.add_argument("--release", required=True, help="file with the cameras-latest release as the GitHub API returns it")
    p.add_argument("--since", required=True, help="when the run started (ISO time)")
    p.add_argument("--summary", help="file to add a line to, normally $GITHUB_STEP_SUMMARY")
    a = p.parse_args()
    rows = json.loads(a.matrix)["include"]
    with open(a.release) as f:
        again = without_new_file(rows, json.load(f)["assets"], a.since)
    if again:
        line = (f"{len(again)} of {len(rows)} states have no new camera file yet, trying them again on fresh "
                f"machines: {', '.join(r['id'] for r in again)}")
    else:
        line = f"All {len(rows)} states have a new camera file."
    print(line, file=sys.stderr)
    if a.summary:
        with open(a.summary, "a") as f:
            f.write(line + "\n\n")
    print("matrix=" + json.dumps({"include": again}))
    print(f"count={len(again)}")
