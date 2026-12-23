"""Run a single practice round from PyCharm, without a VPN or other processes.

The sockets are real. Only the judge's policy is simulated. We inject the
loopback address and practice data here so that even a machine connected to
the lab cannot accidentally send our demo petitions to the course judge.
Each call to discover() listens for an actual UDP Offer on port 13137.
"""

import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
from pathlib import Path

# A direct run of this script places tools/ on the import path. Also
# include the project directory so PyCharm and the shell behave alike.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import config
import protocol
import ui
from depot import Depot
from overseer_client import OverseerClient
from terminal import OfferListener, RESULT_NAMES, exchange_petition
from tools.fake_overseer import start_in_thread

LOCAL = config.LOOPBACK
DISCOVERY_SECONDS = 5
VERDICT_SECONDS = 8
HTTP_SECONDS = 3
HTTP_BUDGET = 4
CITIZENS = (("Ada", "I restored water to the clinic this morning."),
            ("Noa", "One ration please."))


def discover(port):
    """Only accept the Offer sent by this run's own Depot.

    A different practice Depot might also be running on this computer.
    The regular Terminal accepts the first valid Offer. This demo knows
    which endpoint it just created and sends only to that endpoint.
    """
    deadline = time.monotonic() + DISCOVERY_SECONDS
    with closing(OfferListener(bind_address=LOCAL)) as listener:
        while True:
            offer = listener.next_offer(deadline - time.monotonic())
            if offer is None:
                raise TimeoutError("Close other practice windows and retry UDP discovery.")
            if (offer.ip, offer.port) == (LOCAL, port):
                return offer


def explain_offer(offer):
    """Re-encode the fields for a short, labelled look at the wire format."""
    data = protocol.pack_offer(offer.port, offer.name)
    print(f"UDP {protocol.OFFER_UDP_PORT} | Offer | {len(data)} bytes | reconstructed prefix")
    print(f"  bytes 0-3   Magic cookie   {data[:4].hex(' ').upper()}")
    print(f"  byte  4     Message type   {data[4]:02X}")
    print(f"  bytes 5-6   TCP port       {data[5:7].hex(' ').upper()} = {offer.port}")
    print(f"  bytes 7-38  Depot name     {offer.name!r} ({protocol.NAME_SIZE}-byte field)")


def main():
    """Exercise UDP, two TCP clients and one local HTTP decision, then stop."""
    ui.info(f"LOCAL DEMO | {LOCAL} only | the fake judge rewards the longer text")
    # Register cleanup as each resource is acquired. If a later assertion
    # fails, we still stop the Depot before closing the judge it uses.
    with ExitStack() as cleanup:
        server, url = start_in_thread()
        cleanup.callback(server.server_close)
        cleanup.callback(server.shutdown)
        client = OverseerClient(url, timeout=HTTP_SECONDS, retry_budget=HTTP_BUDGET)
        if not client.health():
            raise RuntimeError("Local judge did not answer /health.")
        depot = Depot(name="Practice Depot", bind_address=LOCAL,
                      broadcast_address=LOCAL, overseer=client,
                      worst_petition="Practice rival only.")
        cleanup.callback(depot.stop)
        depot.start()

        # Loopback unicast can deliver a datagram to only one of two
        # listeners sharing a port. Listen in turn, then overlap both
        # TCP calls so neither citizen has to wait for a fake rival.
        offers = [discover(depot.tcp_port) for _ in CITIZENS]
        explain_offer(offers[0])
        started = time.monotonic()
        with ThreadPoolExecutor(max_workers=len(CITIZENS)) as pool:
            pending = [pool.submit(exchange_petition, offer, name, text,
                                   verdict_timeout=VERDICT_SECONDS)
                       for offer, (name, text) in zip(offers, CITIZENS)]
            results = [job.result() for job in pending]
        elapsed = time.monotonic() - started
        for (name, _), (code, rival, explanation) in zip(CITIZENS, results):
            print(f"\nView from {name}")
            ui.show_verdict(RESULT_NAMES[code], rival, explanation, elapsed)

        # In this exercise Ada has the longer text. We can predict the
        # local answer independently of thread scheduling or FIFO order.
        expected = [(protocol.RESULT_GRANTED, "Noa"), (protocol.RESULT_DENIED, "Ada")]
        if [result[:2] for result in results] != expected or server.requests != 1:
            raise RuntimeError("Check the two personal outcomes and the number of POSTs.")
        if not results[0][2] or results[0][2] != results[1][2]:
            raise RuntimeError("The two replies must carry the same explanation.")
    ui.good("LOCAL CHECK PASSED | 2 UDP discoveries, 2 TCP replies, 1 HTTP decision")


if __name__ == "__main__":
    main()
