"""Bridge network events to Ration Pass. This module never touches a socket."""
from contextlib import contextmanager
from dataclasses import replace
import logging
import queue
import threading
import time

import protocol
import ui
from .console import Screen
from .views import Board, Citizen, depot_page, terminal_page

log = logging.getLogger("display")

# A burst of connections is shown as one frame. Ten per second is plenty.
MIN_FRAME_INTERVAL = 0.1
# Refresh clocks twice per second during a round. An idle board wakes less
# often, and an incoming queue event wakes it immediately in either state.
CLOCK_INTERVAL = 0.5
IDLE_BOARD_INTERVAL = 1.0
NOTICE_SECONDS = 6.0


class CitizenDisplay:
    """The user types on a stationary page. Only a network wait starts a clock."""

    def __init__(self, stats, mode):
        self.screen = Screen()
        self.stats = stats
        self.mode = mode
        self.notice = ""
        self.available = True

    def disable(self):
        """Called from an except block. The round continues with the transcript."""
        self.available = False
        log.exception("Display failed. Switching to text.")
        ui.warn("Display unavailable. Continuing in text mode.")

    def snapshot(self, phase, name="", text="", offer=None, **fields):
        """Show the name exactly as it fits in the protocol's 32-byte field.

        Returns None after a failure. draw() then has nothing to show.
        """
        try:
            return Citizen(
                name=protocol.wire_name(name), text=text, phase=phase,
                depot=offer.name if offer else "",
                endpoint=f"{offer.ip}:{offer.port}" if offer else "",
                wins=self.stats.wins, losses=self.stats.losses,
                unavailable=self.stats.unavailable, average=self.stats.average_seconds(), **fields)
        except Exception:
            self.disable()
            return None

    def draw(self, page, tick=0):
        if not self.available or page is None:
            return
        try:
            rows = terminal_page(*self.screen.dimensions(), page, self.mode, tick)
            self.screen.draw(rows, fresh=tick == 0, scroll=page.code is not None)
        except Exception:
            self.disable()

    @contextmanager
    def waiting(self, name, text, offer=None):
        """A single sleeping worker refreshes the screen while the main thread blocks.

        A validated offer starts CONNECT. sendall signals WAIT. Pairing and HTTP
        are private to the Depot, so the Terminal cannot display those phases.
        """
        phase = "CONNECT" if offer else "DISCOVERY"
        page = self.snapshot(phase, name, text, offer, note=self.notice)
        self.notice = ""
        if page is None:
            yield lambda: None  # no clock, but the caller's round goes on
            return
        stop = threading.Event()
        sent = threading.Event()
        start = time.monotonic()

        def refresh():
            tick = 0
            while self.available and not stop.wait(CLOCK_INTERVAL):
                tick += 1
                if sent.is_set():
                    page.phase = "WAIT"
                page.seconds = time.monotonic() - start
                self.draw(page, tick)

        self.draw(page)
        worker = None
        try:
            worker = threading.Thread(target=refresh, name="pass-clock", daemon=True)
            worker.start()
        except Exception:
            worker = None  # a thread that never started cannot be joined
            self.disable()
        try:
            yield sent.set
        finally:
            # The next prompt or decision owns the console again.
            stop.set()
            if worker is not None:
                worker.join()


class DepotDisplay:
    """One console writer consumes small notifications from the socket handlers."""

    def __init__(self, mode):
        self.mode = mode
        self.screen = Screen()
        self.events = queue.SimpleQueue()
        self.active = 0
        self.fakes = 0
        self.serial = 0
        self.inflight = {}
        self.last = None
        self.notice = ""
        self.until = 0.0

    def post(self, kind, payload):
        """Called from any handler, without drawing or waiting for the console."""
        if kind != "info":
            self.events.put((kind, payload))

    def update(self, kind, payload):
        """Only the dashboard thread modifies these local counters and portraits."""
        if kind == "open":
            self.active += 1
        elif kind == "close":
            self.active = max(0, self.active - 1)
        elif kind == "judging":
            key, started, first, second, fake = payload
            self.serial += 1
            self.fakes += int(fake)
            self.inflight[key] = (started, Board("", "", "JUDGING", first, second,
                                                 pair=self.serial, fake=fake))
        elif kind == "decision":
            key, codes, explanation, elapsed = payload
            entry = self.inflight.pop(key, None)
            if entry:
                failed = codes[0] == protocol.RESULT_OVERSEER_UNAVAILABLE
                self.last = replace(entry[1], phase="UNAVAILABLE" if failed else "DECIDED",
                                    codes=codes, explanation=explanation, seconds=elapsed)
        elif kind in ("warn", "error"):
            self.notice, self.until = payload, time.monotonic() + NOTICE_SECONDS

    def snapshot(self, depot, address):
        """Take short snapshots under existing locks, then render outside them."""
        now = time.monotonic()
        first = depot.coordinator.first_waiting()
        received, sent, failed, pairs, errors, slowest = depot.stats.snapshot()
        # Focus the oldest active review, then the queue, then the last result.
        if self.inflight:
            started, current = next(iter(self.inflight.values()))
            page = replace(current, seconds=now-started)
        elif first:
            page = Board("", "", "WAITING", first.citizen_name,
                         seconds=now-first.arrival_time,
                         note=f"Fake rival after {depot.wait_for_rival:g}s if still waiting")
        else:
            page = self.last or Board("", "")
        return replace(page, name=depot.name, address=address,
                       active=self.active, judging=len(self.inflight), waiting=int(first is not None),
                       received=received, sent=sent, send_errors=failed, pairs=pairs, errors=errors,
                       slowest=slowest, fakes=self.fakes,
                       note=self.notice if now < self.until else page.note)

    def run(self, depot, address):
        """Block for new events or the next clock tick, coalescing bursts.

        Only this thread sleeps to limit the frame rate. Handlers just post.
        """
        tick = 0
        while True:
            frame = self.snapshot(depot, address)
            rows = depot_page(*self.screen.dimensions(), frame, self.mode, tick)
            self.screen.draw(rows)
            drawn = time.monotonic()
            tick += 1
            try:
                interval = CLOCK_INTERVAL if self.inflight else IDLE_BOARD_INTERVAL
                self.update(*self.events.get(timeout=interval))
                time.sleep(max(0.0, drawn + MIN_FRAME_INTERVAL - time.monotonic()))
                # Take what is queued now. Later events belong to the next frame.
                for _ in range(self.events.qsize()):
                    self.update(*self.events.get_nowait())
            except queue.Empty:
                pass
