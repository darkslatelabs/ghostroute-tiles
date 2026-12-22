#!/usr/bin/env python3
"""
Tests for states-to-retry.py: which states the daily camera build tries again on a fresh machine.

pytest-native (`python3 -m pytest test_states_to_retry.py -q`) and standalone
(`python3 test_states_to_retry.py`), matching test_camera_classify.py.

WHY: Geofabrik refuses some GitHub machines outright, and such a machine does not get through
however long it tries. Those states kept yesterday's cameras until the next daily run;
district-of-columbia was refused three days in a row from 2026-12-20.
"""
import json
import os
import subprocess
import sys
import tempfile

_HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(_HERE, "states-to-retry.py")
STARTED = "2026-12-22T04:10:51Z"
BEFORE, DURING = "2026-12-21T04:39:31Z", "2026-12-22T04:12:30Z"


def asset(state, updated_at, upload="uploaded"):
    return {"name": f"cameras-{state}.json", "updated_at": updated_at, "state": upload}


def run(states, assets):
    """Run the script. Returns (rows to try again, count, what it wrote to the run's summary)."""
    rows = [{"id": s, "path": f"north-america/us/{s}"} for s in states]
    with tempfile.TemporaryDirectory() as d:
        release, summary = os.path.join(d, "release.json"), os.path.join(d, "summary.md")
        with open(release, "w") as f:
            json.dump({"tag_name": "cameras-latest", "assets": assets}, f)
        r = subprocess.run(
            [sys.executable, SCRIPT, "--matrix", json.dumps({"include": rows}), "--release", release,
             "--since", STARTED, "--summary", summary],
            capture_output=True, text=True, timeout=30,
        )
        text = open(summary).read() if os.path.exists(summary) else ""
    assert r.returncode == 0, r.stderr
    out = dict(line.split("=", 1) for line in r.stdout.splitlines())
    return json.loads(out["matrix"])["include"], int(out["count"]), text


def test_only_the_state_without_a_new_file_is_tried_again():
    rows, count, summary = run(["arizona", "texas"], [asset("arizona", BEFORE), asset("texas", DURING)])
    assert rows == [{"id": "arizona", "path": "north-america/us/arizona"}]
    assert count == 1
    assert "arizona" in summary and "texas" not in summary, summary


def test_state_with_no_file_at_all_is_tried_again():
    rows, count, _ = run(["guam", "texas"], [asset("texas", DURING)])
    assert [r["id"] for r in rows] == ["guam"]
    assert count == 1


def test_half_uploaded_file_is_tried_again():
    rows, _, _ = run(["ohio"], [asset("ohio", DURING, upload="open")])
    assert [r["id"] for r in rows] == ["ohio"]


def test_nothing_is_tried_again_when_every_state_was_published():
    rows, count, _ = run(["texas", "ohio"], [asset("texas", DURING), asset("ohio", DURING)])
    assert rows == []
    assert count == 0


def test_states_this_run_did_not_build_are_left_alone():
    rows, count, _ = run(["texas"], [asset("texas", DURING), asset("arizona", BEFORE), asset("catalog", BEFORE)])
    assert rows == []
    assert count == 0


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    failed = 0
    for fn in fns:
        try:
            fn()
            print(f"ok   {fn.__name__}")
        except AssertionError as e:
            failed += 1
            print(f"FAIL {fn.__name__}: {str(e)[:300]}")
        except Exception as e:  # noqa: BLE001
            failed += 1
            print(f"ERR  {fn.__name__}: {type(e).__name__}: {e}")
    print(f"\n{len(fns) - failed}/{len(fns)} passed")
    sys.exit(1 if failed else 0)
