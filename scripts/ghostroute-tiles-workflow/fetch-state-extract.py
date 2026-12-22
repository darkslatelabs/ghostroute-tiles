#!/usr/bin/env python3
"""
Download one state's map extract from Geofabrik for the daily camera build.

A lost or slow connection resumes where it stopped. Nothing cuts off a download that is still
moving: the 15-minute limit this replaces restarted California (1.3 GB) from zero every time, so
it never finished and its camera file stayed at 2026-12-12.

Safe to resume because "<state>-latest" is resolved once to its dated file, and the finished file
must match Geofabrik's checksum. A mismatch starts over, so two days' files are never joined.

Gives up (exit 1, no output file) after --no-progress seconds without a new byte, or at --deadline.
Gives up sooner, after --refused seconds, on a machine Geofabrik refuses outright: none of the 81
refused machines in the 10 runs measured 2026-12-10..22 got through in 11 to 15 minutes. build-cameras.yml
tries such a state again on a fresh machine.
Tests: test_fetch_state_extract.py.
"""
import argparse
import hashlib
import os
import subprocess
import sys
import time

REFUSED = 7  # curl's exit code for "could not connect"
RESTART_CODES = {"404", "410", "412", "416"}  # the dated file is gone, or our part no longer fits it


def curl(*args):
    return subprocess.run(["curl", "-fsS", "--connect-timeout", "30", *args], capture_output=True, text=True)


def size(path):
    return os.path.getsize(path) if os.path.exists(path) else 0


def remove(path):
    if os.path.exists(path):
        os.remove(path)


def dated_url(latest_url):
    r = curl("-IL", "--max-time", "60", "-o", os.devnull, "-w", "%{url_effective}", latest_url)
    return (r.stdout if r.returncode == 0 else None), r


def checksum_ok(url, path, state):
    r = curl("-L", "--max-time", "60", "--retry", "3", url + ".md5")
    if r.returncode != 0 or not r.stdout.split():
        print(f"::warning::{state}: no checksum available for {url}; accepting the complete download unchecked.")
        return True
    digest = hashlib.md5()
    with open(path, "rb") as f:
        while block := f.read(1 << 20):
            digest.update(block)
    return digest.hexdigest() == r.stdout.split()[0]


def fetch(latest_url, out, state, deadline, no_progress, refused, stall, retry_delay):
    part = out + ".part"
    remove(part)
    start = progress = time.monotonic()
    url, why = None, ""
    refused_only = True  # every connection so far was refused
    while True:
        now = time.monotonic()
        if refused_only and now - start >= refused:
            print(f"::error::{state}: Geofabrik refused every connection from this machine for "
                  f"{(now - start) / 60:.0f} min ({why}); the state keeps its previous camera file "
                  f"unless a fresh machine gets through.")
            remove(part)
            return 1
        if now - start >= deadline or now - progress >= no_progress:
            print(f"::error::{state}: download gave up after {(now - start) / 60:.0f} min with "
                  f"{size(part) / 1e6:.0f} MB ({why}); the state keeps its previous camera file.")
            remove(part)
            return 1
        if url is None:
            url, r = dated_url(latest_url)
            refused_only = refused_only and r.returncode == REFUSED
            if url is None:
                why = r.stderr.strip()
                print(f"{state}: {why}; trying again", flush=True)
                time.sleep(retry_delay)
                continue
            print(f"{state}: downloading {url}", flush=True)
        before = size(part)
        r = curl("-C", "-", "--speed-limit", "1", "--speed-time", str(max(1, round(stall))),
                 "--max-time", str(max(1, round(deadline - (now - start)))), "-o", part, "-w", "%{http_code}", url)
        if size(part) > before:
            progress = time.monotonic()
        complete = r.returncode == 0 or (r.stdout.endswith("416") and before > 0)
        if complete and checksum_ok(url, part, state):
            os.replace(part, out)
            print(f"{state}: {size(out) / 1e6:.0f} MB in {(time.monotonic() - start) / 60:.1f} min")
            return 0
        why = "the file did not match its checksum" if complete else r.stderr.strip()
        print(f"{state}: stopped at {size(part) / 1e6:.0f} MB: {why}", flush=True)
        if complete or r.returncode == 33 or r.stdout[-3:] in RESTART_CODES:  # 33: server cannot resume
            remove(part)
            url = None
        time.sleep(retry_delay)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("url", help="the <state>-latest.osm.pbf address")
    p.add_argument("out")
    p.add_argument("--state", required=True)
    p.add_argument("--deadline", type=float, default=3 * 3600, help="seconds in total")
    p.add_argument("--no-progress", type=float, default=15 * 60, help="seconds without a new byte before giving up")
    p.add_argument("--refused", type=float, default=2 * 60, help="seconds of nothing but refused connections before giving up")
    p.add_argument("--stall", type=float, default=60, help="seconds of silence before reconnecting")
    p.add_argument("--retry-delay", type=float, default=15)
    a = p.parse_args()
    sys.exit(fetch(a.url, a.out, a.state, a.deadline, a.no_progress, a.refused, a.stall, a.retry_delay))
