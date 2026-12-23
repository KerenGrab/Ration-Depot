"""Ask the course judge to decide one ordered pair.

The Depot knows which TCP connection belongs to each citizen. Here we
only need two (name, text) tuples. Their positions stay fixed for the
entire call, including retries. An integer winner and a text rationale
go back to the Depot. A failure raises OverseerError so both clients can
receive the same unavailable result.

Every handler uses the same client object in a Depot. A 429 is relevant
to all of those handlers, so they share a short pause. Each handler still
has its own request body, connection, response, deadline and retry count.
The waiting list lock is already released when we enter this module.

The service uses HTTP and JSON. Its endpoints never receive a binary
magic cookie. The terminal protocol lives in protocol.py.
"""

from contextlib import contextmanager
import email.utils
import http.client
from http import HTTPStatus
import json
import logging
import math
import socket
import threading
import time
import urllib.error
import urllib.request

import config

log = logging.getLogger("overseer")
RETRYABLE_STATUS = (HTTPStatus.TOO_MANY_REQUESTS, HTTPStatus.INTERNAL_SERVER_ERROR,
                    HTTPStatus.BAD_GATEWAY, HTTPStatus.SERVICE_UNAVAILABLE,
                    HTTPStatus.GATEWAY_TIMEOUT)


class OverseerError(Exception):
    """No usable verdict. The Depot sends 0xF to each connected Terminal."""


def _parse_retry_after(value):
    """Return a delay in seconds for a numeric value or an HTTP date."""
    if not value:
        return None
    value = value.strip()
    try:
        seconds = float(value)
    except ValueError:
        try:
            when = email.utils.parsedate_to_datetime(value)
            return max(0.0, when.timestamp() - time.time())
        except (TypeError, ValueError, OverflowError, OSError, IndexError):
            return None
    return seconds if math.isfinite(seconds) and seconds >= 0 else None


def _unique_fields(pairs):
    """Keep each JSON key once so two conflicting winners cannot be hidden."""
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("duplicate JSON field")
        obj[key] = value
    return obj


def _interrupt(sock):
    """Wake an outstanding socket call if the attempt runs out of time."""
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        # The peer or the handler may already have finished this connection.
        pass


@contextmanager
def _open_request(request, timeout):
    """Open exactly the selected judge endpoint for one bounded exchange.

    Request stores the method, URL, headers and encoded JSON. We use
    http.client for direct transport so no redirect can send our pair
    to a different endpoint and no proxy handles a local replay.

    A socket timeout normally starts again on each blocking read. A
    server can spend most of the budget sending the header and then
    stall on the body. One timer covers both phases, even when bytes
    arrive one at a time. It never starts another POST or picks a winner.
    """
    deadline = time.monotonic() + timeout
    if request.type != "http" or not request.host:
        raise OverseerError("expected an HTTP judge URL")
    connection = http.client.HTTPConnection(request.host, timeout=timeout)
    try:
        connection.connect()
        # An HTTP/1.0 server can close its side after the reply. The HTTP
        # library may then detach the socket while the response still has
        # bytes to read. A duplicate gives the timer a valid handle to the
        # same connection without opening a second network connection.
        with connection.sock.dup() as interrupt_handle:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise OverseerError("connect deadline reached")
            timer = threading.Timer(remaining, _interrupt, args=(interrupt_handle,))
            timer.daemon = True
            timer.start()
            try:
                connection.request(request.get_method(), request.selector,
                                   body=request.data, headers=dict(request.header_items()))
                with connection.getresponse() as response:
                    # Preserve status and Retry-After. We never need to
                    # print or interpret an error page as a verdict.
                    if response.status != HTTPStatus.OK:
                        raise urllib.error.HTTPError(request.full_url, response.status,
                                                     response.reason, response.headers, None)
                    yield response
                    # A shutdown can look like EOF on a body with no
                    # Content-Length. Even valid JSON is late in this case.
                    if time.monotonic() >= deadline:
                        raise OverseerError("attempt deadline reached")
            finally:
                # A completed request must leave no timer behind. Join
                # before releasing its handle in case shutdown just began.
                timer.cancel()
                timer.join()
    finally:
        connection.close()


def _read_json(response, deadline):
    """Bound memory and check for a partial body, even if its prefix is valid JSON."""
    limit = config.OVERSEER_RESPONSE_LIMIT
    headers = getattr(response, "headers", {})
    length = headers.get("Content-Length")
    if hasattr(headers, "get_all") and len(headers.get_all("Content-Length", [])) > 1:
        raise OverseerError("multiple Content-Length fields")
    if length is not None and headers.get("Transfer-Encoding") is not None:
        raise OverseerError("conflicting body length fields")
    if length is not None:
        try:
            length = int(length)
        except ValueError as e:
            raise OverseerError("invalid Content-Length") from e
        if not 0 <= length <= limit:
            raise OverseerError("invalid response size")

    # With no declared size, read one extra byte at the limit. This
    # distinguishes a complete reply of exactly that size from overflow.
    data = bytearray()
    # read1 lets us recheck the clock as fragments arrive.
    while length is None or len(data) < length:
        if time.monotonic() >= deadline:
            raise OverseerError("response deadline reached")
        block = response.read1(min(config.HTTP_READ_CHUNK, limit + 1 - len(data)))
        if not block:
            break
        data.extend(block)
        if len(data) > limit:
            raise OverseerError("response too large")
    if length is not None and len(data) != length:
        raise OverseerError("incomplete HTTP response")
    try:
        obj = json.loads(data.decode("utf-8"), object_pairs_hook=_unique_fields)
    except (ValueError, RecursionError) as e:
        raise OverseerError("invalid UTF-8 or JSON") from e
    if not isinstance(obj, dict):
        raise OverseerError("expected a JSON object")
    return obj


def verdict_fields(obj):
    """Validate both fields before delivering either result to a Terminal."""
    winner = obj.get("winner")
    rationale = obj.get("rationale")
    # In Python True == 1 and 0.0 == 0. Only an integer index is valid here.
    if type(winner) is not int or winner not in (0, 1):
        raise OverseerError("invalid winner index")
    if not isinstance(rationale, str):
        raise OverseerError("missing or invalid rationale")
    try:
        rationale.encode("utf-8")  # JSON escapes can contain an unpaired surrogate.
    except UnicodeError as e:
        raise OverseerError("rationale cannot be encoded as UTF-8") from e
    return winner, rationale


class OverseerClient:
    """One instance per Depot. Only the short rate-limit update is locked."""

    def __init__(self, base_url=config.OVERSEER_URL,
                 timeout=config.OVERSEER_TIMEOUT,
                 retry_budget=config.OVERSEER_RETRY_BUDGET,
                 default_delay=config.OVERSEER_DEFAULT_RETRY_DELAY,
                 max_delay=config.OVERSEER_MAX_RETRY_DELAY):
        """Store per-Depot policy. Each call creates its own deadline."""
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.retry_budget = retry_budget
        self.default_delay = default_delay
        self.max_delay = max_delay
        # The condition only coordinates recovery from a rate limit.
        # During ordinary service independent pairs can run in parallel.
        self._gate = threading.Condition()
        self._probing = False
        self._not_before = 0.0

    def _request(self, request, deadline):
        """One bounded GET or POST. Non-2xx statuses normally raise HTTPError."""
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise OverseerError("request deadline reached")
        with _open_request(request, timeout=min(self.timeout, remaining)) as resp:
            # Our local test stream also obeys this response contract.
            status = getattr(resp, "status", HTTPStatus.OK)
            if status != HTTPStatus.OK:
                raise OverseerError(f"unexpected HTTP {status}")
            if getattr(resp, "url", request.full_url) != request.full_url:
                raise OverseerError("unexpected HTTP redirect")
            answer = _read_json(resp, deadline)
        if time.monotonic() >= deadline:
            raise OverseerError("late response")
        return answer

    def health(self):
        """An unavailable or malformed /health must not stop the Depot."""
        deadline = time.monotonic() + min(self.timeout, config.OVERSEER_HEALTH_TIMEOUT)
        try:
            req = urllib.request.Request(self.base_url + "/health")
            return self._request(req, deadline).get("status") == "online"
        except urllib.error.HTTPError as e:
            e.close()
            log.warning("health check returned HTTP %s", e.code)
        except (OSError, http.client.HTTPException, OverseerError, ValueError) as e:
            log.warning("health check failed: %s", e)
        return False

    def _wait_for_slot(self, earliest, deadline):
        """Wait outside the FIFO. Return True for the first call after a 429.

        Once the pause expires, let one waiting pair try first. Otherwise
        all waiting threads could wake together and immediately hit the
        same limit. Condition.wait releases the lock while it sleeps.
        """
        while True:
            with self._gate:
                now = time.monotonic()
                allowed = max(earliest, self._not_before)
                if allowed >= deadline or now >= deadline:
                    raise OverseerError("asked to wait more than our retry budget")
                if self._probing:
                    self._gate.wait(timeout=deadline - now)
                    continue
                delay = allowed - now
                if delay <= 0:
                    self._probing = self._not_before > 0
                    return self._probing
            # A second 429 can extend the pause while we sleep. Check
            # again under the lock before sending anything.
            time.sleep(delay)

    def _finish_attempt(self, was_probe, pause_until):
        """Share a rate limit and release the probe on every exit path."""
        with self._gate:
            if pause_until:
                self._not_before = max(self._not_before, pause_until)
            if was_probe:
                self._probing = False
                if self._not_before <= time.monotonic():
                    self._not_before = 0.0
                self._gate.notify_all()

    def adjudicate(self, petition0, petition1):
        """Submit a pair in order. Either return (index, text) or raise OverseerError."""
        # Encode the pair once. Reusing these bytes on a permitted retry
        # prevents a change of order and keeps quotes and Unicode intact.
        body = json.dumps({"petitions": [
            {"citizen": name, "text": text} for name, text in (petition0, petition1)
        ]}).encode("utf-8")
        deadline = time.monotonic() + self.retry_budget
        earliest = 0.0
        backoff = min(self.default_delay, self.max_delay)
        for attempt in range(1, config.OVERSEER_MAX_ATTEMPTS + 1):
            was_probe = self._wait_for_slot(earliest, deadline)
            pause_until = 0.0
            retry_after = None
            try:
                req = urllib.request.Request(self.base_url + "/adjudicate", data=body,
                                             headers={"Content-Type": "application/json"},
                                             method="POST")
                return verdict_fields(self._request(req, deadline))
            except urllib.error.HTTPError as e:
                status = e.code
                reason = f"HTTP {status}"
                try:
                    retry_after = _parse_retry_after((e.headers or {}).get("Retry-After"))
                finally:
                    e.close()
                if status not in RETRYABLE_STATUS:
                    raise OverseerError(reason) from e
                if status == HTTPStatus.TOO_MANY_REQUESTS:
                    pause_until = time.monotonic() + (retry_after or backoff)
            except (OSError, http.client.HTTPException, ValueError) as e:
                cause = getattr(e, "reason", e)
                reason = f"network error: {type(cause).__name__}"
                # A refused connection cannot have delivered this POST. After
                # a timeout/reset the judge might already have chosen a winner.
                if not isinstance(cause, (ConnectionRefusedError, socket.gaierror)):
                    raise OverseerError(reason) from e
            finally:
                # Even a malformed response or a timed-out probe must
                # release subsequent callers. A return also runs finally.
                self._finish_attempt(was_probe, pause_until)

            # A zero or invalid delay uses our backoff to avoid a tight loop.
            # Never shorten a positive server-specified Retry-After.
            wait = retry_after or backoff
            earliest = pause_until or (time.monotonic() + wait)
            if earliest >= deadline:
                raise OverseerError(f"{reason} (asked to wait more than our retry budget)")
            if attempt == config.OVERSEER_MAX_ATTEMPTS:
                break
            log.warning("attempt %d: %s, next attempt in %.2fs", attempt, reason, wait)
            backoff = min(2 * backoff, self.max_delay)
        raise OverseerError(f"{reason} (attempt limit reached)")
