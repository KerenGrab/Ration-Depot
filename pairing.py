"""Coordinate petitions that belong to one Depot.

There is one coordinator per server and one Petition per valid TCP request.
The handler that arrived first usually sleeps while the next handler
asks the Overseer about both petitions. They share the same Petition
objects, so the first handler can later read its own result.

We keep a FIFO queue and a lock together in this class. Checking the head
and claiming it must be one operation. Otherwise a new arrival and a timeout
could both use the same citizen. The winner of this race only decides who
starts the HTTP request. The Overseer decides who receives the ration.

The lock protects membership and state. A separate Event on each petition
announces that a reply is ready or that a waiting client was cancelled.
We never wait for an Event, perform HTTP or inspect sockets inside the lock.
"""

from collections import deque
import threading
import time

# Petition states (see the state machine we designed)
NEW = "NEW"              # created after a full valid packet, not yet in the list
WAITING = "WAITING"      # in the waiting list, looking for a rival
JUDGING = "JUDGING"      # out of the list, part of a pair sent to the Overseer
CANCELLED = "CANCELLED"  # removed without a verdict (the Terminal disconnected)


class Petition:
    """One petition inside the Depot.

    The identity of a petition is the object itself (and its connection),
    never the citizen name: two citizens may have the same name.
    """

    def __init__(self, citizen_name, text, conn=None, addr=None, is_fake=False):
        """Keep the request and its reply together for one round.

        A real handler owns conn. We keep only a reference so another
        handler can check for a closed peer before claiming a pair.
        A fake rival has data for HTTP but no TCP connection to answer.
        """
        self.citizen_name = citizen_name   # from the packet
        self.text = text                   # from the packet
        self.conn = conn                   # the TCP socket of this Terminal (None if fake)
        self.addr = addr                   # (ip, port) of the Terminal, for logs
        self.is_fake = is_fake             # True for the fake rival
        self.arrival_time = time.monotonic()
        self.state = NEW                   # changed ONLY by PairingCoordinator
        self.result = None                 # (result_code, rival_name, rationale)
        # Each citizen gets its own signal. An Event remains set even if
        # judging finishes before the waiting thread reaches wait().
        self.done = threading.Event()      # set when self.result is ready

    def __repr__(self):
        """Describe a queue entry for debugging without printing its petition."""
        who = "fake" if self.is_fake else self.addr
        return f"Petition({self.citizen_name!r}, {who}, {self.state})"


class PairingCoordinator:
    """Monitor around the shared waiting list (FIFO).

    Each operation holds the lock only while inspecting or changing state.
    Nothing slow (HTTP, socket I/O) ever happens while the lock is held.
    """

    def __init__(self):
        """Start with an empty queue local to this particular Depot."""
        self._lock = threading.Lock()
        # Pair as soon as the second request arrives. Usually only one
        # citizen waits. The two ends still make the FIFO policy explicit.
        self._waiting = deque()

    def first_waiting(self):
        """Snapshot only. cancel() rechecks WAITING after an external socket check."""
        with self._lock:
            return self._waiting[0] if self._waiting else None

    def submit(self, petition):
        """Add a new petition.

        Returns (older, petition) if it was paired with a waiting petition,
        or None if it now waits in the list. The caller that gets a pair is
        responsible for judging it.
        """
        with self._lock:
            if petition.state != NEW:
                raise ValueError("a petition can only be submitted once")
            # Another thread cannot claim the old petition between this
            # check and the removal. A return also releases the lock.
            if self._waiting:
                rival = self._waiting.popleft()          # FIFO: oldest waits least
                rival.state = JUDGING
                petition.state = JUDGING
                return rival, petition
            petition.state = WAITING
            self._waiting.append(petition)
            return None

    def claim_for_fake(self, petition):
        """Called when the wait for a rival ended.

        Returns True only if the petition was still WAITING: it is now out of
        the list and the caller must judge it against a fake rival.
        Returns False if another thread paired (or cancelled) it first.
        """
        with self._lock:
            if petition.state != WAITING:
                return False
            self._waiting.remove(petition)
            petition.state = JUDGING
            return True

    def cancel(self, petition):
        """Called when the Terminal disconnected while waiting.

        Returns True if the petition was WAITING and is now CANCELLED.
        Returns False if it is already being judged: then the pair goes on,
        because the rival must still get a verdict.
        """
        with self._lock:
            if petition.state != WAITING:
                return False
            self._waiting.remove(petition)
            petition.state = CANCELLED
            return True

    def waiting_count(self):
        """Take a snapshot for display. Only submit can reserve a rival."""
        with self._lock:
            return len(self._waiting)
