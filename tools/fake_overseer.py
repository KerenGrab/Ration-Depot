#!/usr/bin/env python3
"""
fake_overseer.py - A stand-in for the real Overseer, for testing OUTSIDE the lab.

NOT part of the Depot. The real Overseer runs at http://172.30.0.1:8000 and
only answers inside the lab; this lets us test the Depot's HTTP code and error
handling at home.

It follows the API in the spec (GET /health, POST /adjudicate) and checks
the specified character limits (2 petitions, text 1-1024
characters, citizen name up to 32 characters).

Modes:
    ok         answer every request (the longer petition wins)
    slow       like ok, after --delay seconds
    ratelimit  the first --fail requests get 429 with Retry-After, then ok
    flaky      the first --fail requests get 503 with Retry-After, then ok
    error      always 500 with {"error": ...}
    badjson    status 200 with a body that is not JSON

Run:  python3 tools/fake_overseer.py --port 8000 --mode ok
Then: RATION_LOCAL=1 python3 depot.py  (set RATION_LOCAL=1 on the Terminals too)
"""

import argparse
import json
import threading
import sys
from pathlib import Path
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import config


class FakeOverseer(ThreadingHTTPServer):
    """Serve independent pairs in separate threads, just on this computer."""
    daemon_threads = True

    def __init__(self, address, mode="ok", delay=0.0, fail=2, retry_after=1):
        """Choose a reproducible response policy shared by the request handlers."""
        super().__init__(address, _Handler)
        self.mode = mode
        self.delay = delay
        self.fail = fail
        self.retry_after = retry_after
        self.requests = 0
        self._lock = threading.Lock()

    def next_request_number(self):
        """Reserve a unique request number for the simulated failure sequence."""
        with self._lock:
            self.requests += 1
            return self.requests


class _Handler(BaseHTTPRequestHandler):
    """Handle one HTTP conversation without contacting an external service."""
    def log_message(self, fmt, *args):      # keep test output quiet
        """Suppress access lines so test output shows only useful diagnostics."""
        pass

    def _reply(self, status, obj=None, raw=None, headers=None):
        """Frame a JSON response or deliberately send a broken body for tests."""
        body = raw if raw is not None else json.dumps(obj).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass  # a slow-mode client can time out before we reply

    def do_GET(self):
        """Give the Depot an independent health check before any pairs arrive."""
        if self.path == "/health":
            self._reply(200, {"status": "online"})
        else:
            self._reply(404, {"error": "not found"})

    def do_POST(self):
        """Validate the two inputs, then apply the selected local scenario."""
        server = self.server
        if self.path != "/adjudicate":
            return self._reply(404, {"error": "not found"})
        n = server.next_request_number()
        try:
            length = int(self.headers.get("Content-Length", 0))
            data = json.loads(self.rfile.read(length).decode("utf-8"))
            petitions = data["petitions"]
            if not isinstance(petitions, list) or len(petitions) != 2:
                raise ValueError("expected a pair")
            for p in petitions:
                if not isinstance(p["text"], str) or not 1 <= len(p["text"]) <= config.MAX_JUDGE_TEXT_CHARS:
                    raise ValueError("invalid petition")
                if not isinstance(p["citizen"], str) or len(p["citizen"]) > config.MAX_JUDGE_NAME_CHARS:
                    raise ValueError("invalid citizen")
        except (ValueError, KeyError, TypeError):
            return self._reply(400, {"error": "invalid request"})

        mode = server.mode
        if mode == "error":
            return self._reply(500, {"error": "The Overseer is meditating."})
        if mode == "badjson":
            return self._reply(200, raw=b"<html>not json</html>")
        if mode in ("ratelimit", "flaky") and n <= server.fail:
            status = 429 if mode == "ratelimit" else 503
            return self._reply(status, {"error": "come back later"},
                               headers={"Retry-After": str(server.retry_after)})
        # A delayed response leaves other HTTP handlers free to answer.
        # The fake rule is only a reproducible way to check the TCP results.
        if mode == "slow":
            time.sleep(server.delay)

        t0, t1 = petitions[0]["text"], petitions[1]["text"]
        winner = 0 if len(t0) >= len(t1) else 1
        rationale = (f"Petition {winner} argued at greater length than "
                     f"petition {1 - winner}. Length is virtue.")
        self._reply(200, {"winner": winner, "rationale": rationale})


def start_in_thread(mode="ok", port=0, **kwargs):
    """Start a fake Overseer on 127.0.0.1 in a background thread (for tests)."""
    server = FakeOverseer((config.LOOPBACK, port), mode=mode, **kwargs)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://{config.LOOPBACK}:{server.server_address[1]}"


def main():
    """Run the practice judge until Ctrl+C and release its listening port."""
    parser = argparse.ArgumentParser(description="Fake Overseer for local testing")
    parser.add_argument("--port", type=int, default=config.PRACTICE_PORT)
    parser.add_argument("--mode", default="ok",
                        choices=["ok", "slow", "ratelimit", "flaky", "error", "badjson"])
    parser.add_argument("--delay", type=float, default=config.PRACTICE_JUDGE_DELAY)
    parser.add_argument("--fail", type=int, default=2)
    args = parser.parse_args()
    server = FakeOverseer((config.LOOPBACK, args.port), mode=args.mode,
                          delay=args.delay, fail=args.fail)
    print(f"Fake Overseer ({args.mode}) on http://{config.LOOPBACK}:{args.port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
