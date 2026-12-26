#!/usr/bin/env python3
"""
Tests for fetch-state-extract.py: the daily camera build's map-data download.

pytest-native (`python3 -m pytest test_fetch_state_extract.py -q`) and standalone
(`python3 test_fetch_state_extract.py`), matching test_camera_classify.py.

Every test runs the real script and the real curl against a small local server that answers
the way download.geofabrik.de does: "-latest" redirects to a dated file, the dated file
supports Range requests, and each file has an .md5 next to it.

WHY: the old step stopped every try after 15 minutes and started again from zero, so
California (1.3 GB) never finished and its camera file stayed at 2026-12-12 for days.
"""
import hashlib
import http.server
import os
import random
import socket
import subprocess
import sys
import tempfile
import threading
import time

_HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(_HERE, "fetch-state-extract.py")
SIZE = 300_000


class MapServer:
    """`plan` holds one dict per data request, in order; requests after that are served normally.
    Keys: drop (close after N bytes), stall (go silent after N bytes), status (HTTP error).
    `closed_for`: refuse every connection for that many seconds first."""

    def __init__(self, plan=(), rate=None, ranges=True, md5=True, on_request=None, closed_for=0):
        rnd = random.Random(7)
        self.files = {"261216": rnd.randbytes(SIZE), "261217": rnd.randbytes(SIZE)}
        self.day, self.plan, self.rate = "261216", list(plan), rate
        self.ranges_ok, self.md5_ok, self.on_request = ranges, md5, on_request
        self.served = []  # (day, first byte sent) per data request
        self.closed_for = closed_for
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_HEAD(self):
                self.answer(head=True)

            def do_GET(self):
                self.answer(head=False)

            def answer(self, head):
                name = self.path.rsplit("/", 1)[-1]
                if "-latest" in name:
                    self.send_response(307)
                    self.send_header("Location", self.path.replace("latest", outer.day))
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                day = name.split("-")[1].split(".")[0]
                data = outer.files.get(day)
                if data is None or (name.endswith(".md5") and not outer.md5_ok):
                    self.send_error(404)
                    return
                if name.endswith(".md5"):
                    body = f"{hashlib.md5(data).hexdigest()}  {name[:-4]}\n".encode()
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                if head:
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    return
                step = outer.plan.pop(0) if outer.plan else {}
                if "status" in step:
                    self.send_error(step["status"])
                    return
                want = self.headers.get("Range")
                first = int(want.split("=")[1].split("-")[0]) if want and outer.ranges_ok else 0
                if first >= len(data):
                    self.send_error(416)
                    return
                outer.served.append((day, first))
                self.send_response(206 if first else 200)
                if first:
                    self.send_header("Content-Range", f"bytes {first}-{len(data) - 1}/{len(data)}")
                self.send_header("Content-Length", str(len(data) - first))
                self.end_headers()
                body = data[first:]
                body = body[: step.get("drop", step.get("stall", len(body)))]
                try:
                    if outer.rate:
                        for i in range(0, len(body), outer.rate // 10):
                            self.wfile.write(body[i : i + outer.rate // 10])
                            self.wfile.flush()
                            time.sleep(0.1)
                    else:
                        self.wfile.write(body)
                        self.wfile.flush()
                    if outer.on_request:
                        outer.on_request(outer)
                    if "stall" in step:
                        time.sleep(20)
                except (BrokenPipeError, ConnectionResetError):
                    pass
                self.close_connection = True

        self.http = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.http.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.http.server_port}/us/testland/testland-latest.osm.pbf"

    def __enter__(self):
        self.serving, self.finished = False, False
        if self.closed_for:
            self.http.server_close()
            self.reopen_after(self.closed_for)
        else:
            self.serve()
        return self

    def serve(self):
        self.serving = True
        threading.Thread(target=self.http.serve_forever, daemon=True).start()

    def close_for(self, seconds):
        self.http.shutdown()
        self.http.server_close()
        self.serving = False
        self.reopen_after(seconds)

    def reopen_after(self, seconds):
        def reopen():
            time.sleep(seconds)
            if not self.finished:
                self.http = http.server.ThreadingHTTPServer(self.http.server_address, self.http.RequestHandlerClass)
                self.http.daemon_threads = True
                self.serve()

        threading.Thread(target=reopen, daemon=True).start()

    def __exit__(self, *a):
        self.finished = True
        if self.serving:  # shutdown() waits forever on a server that never started
            self.http.shutdown()


def refusing_url():
    """An address where nothing listens: every connection is refused, which is what Geofabrik
    does to some GitHub machines."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return f"http://127.0.0.1:{sock.getsockname()[1]}/us/testland/testland-latest.osm.pbf"


def fetch(url, deadline=20, no_progress=4, stall=1, retry_delay=0.1, refused=None):
    """Run the script. Returns (exit code, downloaded bytes or None, log, seconds)."""
    with tempfile.TemporaryDirectory() as d:
        out = os.path.join(d, "region.osm.pbf")
        t = time.monotonic()
        r = subprocess.run(
            [sys.executable, SCRIPT, url, out, "--state", "testland",
             "--deadline", str(deadline), "--no-progress", str(no_progress),
             "--stall", str(stall), "--retry-delay", str(retry_delay)]
            + (["--refused", str(refused)] if refused is not None else []),
            capture_output=True, text=True, timeout=60,
        )
        data = open(out, "rb").read() if os.path.exists(out) else None
        return r.returncode, data, r.stdout + r.stderr, time.monotonic() - t


def test_plain_download():
    with MapServer() as s:
        code, data, log, _ = fetch(s.url)
    assert code == 0, log
    assert data == s.files["261216"]


def test_dropped_connection_resumes_where_it_stopped():
    with MapServer(plan=[{"drop": 100_000}, {"drop": 100_000}]) as s:
        code, data, log, _ = fetch(s.url)
    assert code == 0, log
    assert data == s.files["261216"]
    assert [first for _, first in s.served] == [0, 100_000, 200_000], s.served


def test_slow_download_is_left_to_finish():
    # 300 KB at 100 KB/s: three times longer than the stall limit, but never silent.
    with MapServer(rate=100_000) as s:
        code, data, log, _ = fetch(s.url, stall=1)
    assert code == 0, log
    assert data == s.files["261216"]
    assert len(s.served) == 1, f"a steady download was cut off and restarted: {s.served}"


def test_silent_connection_is_dropped_and_resumed():
    with MapServer(plan=[{"stall": 120_000}]) as s:
        code, data, log, secs = fetch(s.url, stall=1)
    assert code == 0, log
    assert data == s.files["261216"]
    assert [first for _, first in s.served] == [0, 120_000], s.served
    # curl averages speed over ~5 s, so it notices silence after ~6 s; the server stays silent for 20.
    assert secs < 12, f"waited {secs:.1f} s on a silent connection"


def test_new_daily_file_midway_never_mixes_two_files():
    def publish_next_day(server):
        server.day = "261217"

    with MapServer(plan=[{"drop": 100_000}], on_request=publish_next_day) as s:
        code, data, log, _ = fetch(s.url)
    assert code == 0, log
    assert data in s.files.values(), "the result is a mix of two days"


def test_dated_file_removed_midway_starts_over_with_the_new_one():
    def replace_file(server):
        server.day = "261217"
        server.files.pop("261216", None)

    with MapServer(plan=[{"drop": 100_000}], on_request=replace_file) as s:
        code, data, log, _ = fetch(s.url)
    assert code == 0, log
    assert data == s.files["261217"]


def test_file_rewritten_under_the_same_name_is_caught_by_its_checksum():
    def rewrite(server):
        server.files["261216"] = random.Random(99).randbytes(SIZE)

    with MapServer(plan=[{"drop": 100_000}], on_request=rewrite) as s:
        code, data, log, _ = fetch(s.url)
    assert code == 0, log
    assert data == s.files["261216"], "accepted a file that does not match its checksum"


def test_missing_checksum_does_not_block_the_state():
    with MapServer(plan=[{"drop": 100_000}], md5=False) as s:
        code, data, log, _ = fetch(s.url)
    assert code == 0, log
    assert data == s.files["261216"]
    assert "::warning::" in log, log


def test_server_error_midway_keeps_what_was_downloaded():
    with MapServer(plan=[{"drop": 100_000}, {"status": 503}, {"status": 502}]) as s:
        code, data, log, _ = fetch(s.url)
    assert code == 0, log
    assert data == s.files["261216"]
    assert [first for _, first in s.served] == [0, 100_000], s.served


def test_server_that_cannot_resume_still_finishes():
    with MapServer(plan=[{"drop": 100_000}], ranges=False) as s:
        code, data, log, _ = fetch(s.url)
    assert code == 0, log
    assert data == s.files["261216"]


def test_refused_connection_gives_up_and_leaves_no_file():
    code, data, log, secs = fetch(refusing_url(), no_progress=2)
    assert code == 1, log
    assert data is None
    assert "::error::testland" in log, log
    assert 2 <= secs < 6, f"gave up after {secs:.1f} s"


def test_refused_machine_gives_up_early_so_another_can_try():
    code, data, log, secs = fetch(refusing_url(), no_progress=15, refused=1)
    assert code == 1, log
    assert data is None
    assert "::error::testland" in log and "refused" in log, log
    assert 1 <= secs < 5, f"gave up after {secs:.1f} s"


def test_short_refusal_is_waited_out():
    with MapServer(closed_for=0.7) as s:
        code, data, log, _ = fetch(s.url, refused=5)
    assert "curl: (7)" in log, f"the server never refused: {log}"
    assert code == 0, log
    assert data == s.files["261216"]


def test_refusals_after_data_arrived_do_not_end_the_download_early():
    def go_away(server):
        server.on_request = None
        server.close_for(2.5)

    with MapServer(plan=[{"drop": 100_000}], on_request=go_away) as s:
        code, data, log, _ = fetch(s.url, no_progress=15, refused=1)
    assert "curl: (7)" in log, f"the server never refused: {log}"
    assert code == 0, log
    assert data == s.files["261216"]
    assert [first for _, first in s.served] == [0, 100_000], s.served


def test_deadline_stops_a_download_that_would_take_too_long():
    with MapServer(rate=20_000) as s:  # needs 15 s
        code, data, log, secs = fetch(s.url, deadline=3)
    assert code == 1, log
    assert data is None, "left an unfinished file where the next step reads it"
    assert "::error::testland" in log, log
    assert secs < 6, f"ran {secs:.1f} s past a 3 s deadline"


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
