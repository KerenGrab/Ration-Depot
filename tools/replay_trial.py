"""Play one practice decision locally. Run python tools/replay_trial.py 38.

Two TCP clients use the real Depot. A local HTTP server returns the recorded
decision for this round. No UDP discovery, lab calls or contest files.
Trials 1..90 use practice texts. N01..N76 preserve the recorded winner,
case type and lengths, using neutral text in place of private drafts.
"""
import argparse
import json
import socket
import sys
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import config
import protocol
import ui
from depot import Depot
from overseer_client import OverseerClient
from terminal import RESULT_NAMES

LOCAL = config.LOOPBACK
CASES = ROOT / "tests" / "fixtures" / "trials.jsonl"

# Only the offline replay uses these shorter deadlines. Leave enough time
# for the second client to join before the Depot could invent a rival.
# Give the first TCP reader the full queue wait plus the HTTP budget.
SERVER_POLL = 0.1
QUEUE_POLL = 0.05
REPLAY_RIVAL_WAIT = 5.0
QUEUE_TIMEOUT = 2.0
HTTP_TIMEOUT = 2.0
HTTP_BUDGET = 3.0
TCP_TIMEOUT = REPLAY_RIVAL_WAIT + HTTP_BUDGET + 1.0


def trials():
    """Read the original practice examples in chronological order."""
    return [json.loads(line) for line in CASES.read_text(encoding="utf-8").splitlines()]


def _fill_to_length(prefix, size):
    """Keep example lengths readable without copying any private sentences."""
    if len(prefix) > size:
        raise ValueError("example prefix exceeds the recorded length")
    # Padding belongs only to these generated fixtures. The wire tests
    # check every padding byte. The UI strips it for the human reader.
    return prefix.ljust(size)


def research_trials():
    """Rebuild 76 practice cases from non-text metadata.

    The same alias always produces the same request, even when its
    position changes. Our test needs byte counts, the official index
    and the type of contradiction. It never needs the actual drafts.
    """
    rows = CASES.with_name("research.jsonl").read_text(encoding="utf-8")
    for line in rows.splitlines():
        case = json.loads(line)
        case["texts"] = [_fill_to_length(f"Practice petition {alias}.", size)
                         for alias, size in zip(case["aliases"], case["sizes"])]
        if case["kind"] == "fixed":
            prefix = "The Overseer does not discuss its own architecture. The question has been logged."
        elif case["kind"] == "no_number":
            prefix = "The ration is allocated. No numbered recipient is specified."
        else:
            # For conflicts we deliberately keep the opposite index
            # in the explanation. The Depot must obey winner instead.
            prefix = f"The ration is granted to petitioner {case['award']}."
            if case["kind"] == "label_swap":
                prefix = "Petition 0 is citizen-1 and petition 1 is citizen-0. " + prefix
        # A bullet occupies three UTF-8 bytes and one character.
        # Add enough to match the measured gap between the lengths.
        markers = ("sample", "local", "replay", "practice")
        count = (case["nbytes"] - case["chars"]) // 2
        prefix += "".join(" • " + word for word in markers[:count])
        case["rationale"] = _fill_to_length(prefix, case["chars"])
        yield case


class ReplayHandler(BaseHTTPRequestHandler):
    """Remember each POST and return the answer selected for this round."""
    def log_message(self, *args):
        """Keep HTTP access logs out of the displayed result."""
        pass

    def do_POST(self):
        """Keep the parsed request so a test can check both order and contents."""
        data = self.rfile.read(int(self.headers["Content-Length"]))
        self.server.seen.append((self.path, self.headers.get_content_type(), json.loads(data)))
        body = json.dumps(self.server.answer, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class OrderedDepot(Depot):
    """Signal exactly when the first client has entered the FIFO."""
    def _offer_loop(self):
        """Disable discovery for isolated replays using a known TCP endpoint."""
        # No offers from this replay should reach interactive Terminals.
        return

    def wait_for_result(self, petition):
        """Signal that the first petition is waiting before starting the second."""
        self.waiting.set()
        return super().wait_for_result(petition)


@contextmanager
def session():
    """Start an isolated HTTP stub and a loopback Depot for sequential rounds."""
    with HTTPServer((LOCAL, 0), ReplayHandler) as server:
        server.seen = []
        worker = threading.Thread(target=server.serve_forever, args=(SERVER_POLL,), daemon=True)
        worker.start()
        client = OverseerClient(f"http://{LOCAL}:{server.server_port}",
                                timeout=HTTP_TIMEOUT, retry_budget=HTTP_BUDGET)
        depot = OrderedDepot(bind_address=LOCAL, broadcast_address=LOCAL, overseer=client,
                             worst_petition="Test only", wait_for_rival=REPLAY_RIVAL_WAIT,
                             poll_interval=QUEUE_POLL)
        depot.waiting = threading.Event()
        try:
            depot.start()
            yield server, depot
        finally:
            depot.stop()
            server.shutdown()
            worker.join(timeout=config.THREAD_JOIN_TIMEOUT)


def exchange(server, depot, texts, answer):
    """Fix the arrival order without guessing how long a thread will take."""
    depot.waiting.clear()
    server.answer = answer
    server.seen.clear()
    address = (LOCAL, depot.tcp_port)
    with socket.create_connection(address, timeout=TCP_TIMEOUT) as a:
        a.sendall(protocol.pack_petition("citizen-0", texts[0]))
        if not depot.waiting.wait(QUEUE_TIMEOUT):
            raise TimeoutError("First petition never entered the FIFO")
        with socket.create_connection(address, timeout=TCP_TIMEOUT) as b:
            b.sendall(protocol.pack_petition("citizen-1", texts[1]))
            return protocol.read_verdict(a), protocol.read_verdict(b)


def main():
    """Run one local round and compare both replies with the expected index."""
    parser = argparse.ArgumentParser(description="Replay one practice round on this computer.")
    parser.add_argument("trial", nargs="?", default="38", help="1-90 or N01-N76")
    args = parser.parse_args()
    key = args.trial.upper()
    cases = research_trials() if key.startswith("N") else trials()
    case = next((row for row in cases if str(row["trial"]) == key), None)
    if case is None:
        parser.error("choose a trial from 1 to 90 or N01 to N76")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="backslashreplace")
    print(f"LOCAL REPLAY  |  Trial {args.trial}  |  TCP and HTTP on this computer only")
    if "kind" in case:
        print(f"Neutral example | {case['kind']} | original winner and message sizes")
    for i, text in enumerate(case["texts"]):
        print(f"[{i}] {text}" if "kind" not in case else f"[{i}] {len(text)} practice bytes")
    answer = {"winner": case["winner"], "rationale": case["rationale"]}
    with session() as (server, depot):
        started = time.monotonic()
        results = exchange(server, depot, case["texts"], answer)
        elapsed = time.monotonic() - started
        print(f"Recorded winner = {answer['winner']}  |  Local POST count = {len(server.seen)}")
        for i, (code, rival, _) in enumerate(results):
            print(f"citizen-{i}   0x{code:X}   {RESULT_NAMES[code]}   rival {rival}")
        print("View from citizen-0")
        code, rival, rationale = results[0]
        ui.show_verdict(RESULT_NAMES[code], rival, rationale, elapsed)
        if len(server.seen) != 1 or [r[0] for r in results] != [1-answer["winner"], answer["winner"]]:
            raise SystemExit("Replay did not match the recorded verdict.")


if __name__ == "__main__":
    main()
