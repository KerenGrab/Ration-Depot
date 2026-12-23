# Ration Depot architecture

[Project guide](../README.md) · [Test evidence](TEST_REPORT.md) · [Change history](CHANGELOG.md)

The Terminal owns the user's input and one TCP connection per attempt. The Depot owns the waiting list and the mapping between each petition and its connection. Only the Depot contacts the Overseer. That boundary lets another team's client or server take either role using the same three binary messages.

## One round, end to end

In this example Ada submits the first complete petition. The Overseer returns `winner = 1`, so Noa receives the grant. The arrows show one possible delivery order. Each handler sends its reply independently.

```mermaid
sequenceDiagram
    participant A as Terminal A
    participant D as Depot
    participant B as Terminal B
    participant O as Overseer
    D-->>A: UDP Offer
    D-->>B: UDP Offer
    A->>D: TCP Petition from Ada
    Note over D: Store Ada in the FIFO
    B->>D: TCP Petition from Noa
    Note over D: Claim both and release the lock
    D->>O: POST /adjudicate with Ada then Noa
    Note over D: Other clients can connect
    O-->>D: HTTP 200 with winner 1 and rationale
    D-->>A: TCP Verdict 0x0 with rival Noa
    D-->>B: TCP Verdict 0x1 with rival Ada
```

The Depot binds and listens before starting separate Offer and accept threads. The accept thread creates one handler thread per connection. Binding TCP port `0` lets the operating system choose a port. The Depot reads the assigned port with `getsockname()` and advertises it once per second. The Terminal combines the **source IP of the UDP datagram** with the **TCP port in the Offer**. The UDP source port has no role in the TCP connection.

Each successful `accept()` yields a connected socket. The listening socket stays available. Two clients can share the same server IP and port because TCP distinguishes the connections by both endpoints, including each client's source IP and port.

## Code map

| Component | Responsibility | Read first |
| --- | --- | --- |
| [terminal.py](../terminal.py) | User session, discovery, TCP attempt, endpoint cooldown and statistics | `TerminalApp.run`, `OfferListener.next_offer`, `exchange_petition` |
| [protocol.py](../protocol.py) | Packet encoding, validation, UTF-8 byte limits and exact reads | `pack_offer`, `wire_name`, `recv_exact`, `read_petition`, `read_verdict` |
| [depot.py](../depot.py) | Offer and accept loops, connection ownership and personal replies | `Depot.handle_client`, `wait_for_result`, `judge_pair` |
| [pairing.py](../pairing.py) | Per-Depot FIFO, state changes and per-petition completion signals | `Petition`, `PairingCoordinator` |
| [overseer_client.py](../overseer_client.py) | Ordered JSON, HTTP deadlines, response checks and rate-limit coordination | `OverseerClient.adjudicate`, `verdict_fields` |
| [config.py](../config.py) | Team identity, network mode, timers and log locations | `LOCAL_PRACTICE`, `WAIT_FOR_RIVAL`, `VERDICT_TIMEOUT` |
| [ui.py](../ui.py) and [ration_ui/](../ration_ui/) | Prompts, transcript, visual snapshots and dashboard | `show_verdict`, `CitizenDisplay`, `DepotDisplay` |
| [practice.py](../practice.py) and [tools/](../tools/) | Local judge, network demo and controlled replays | [Practice judge](../tools/fake_overseer.py), [demo](../tools/local_demo.py), [replay](../tools/replay_trial.py) |

### Network modes

Settings are read when `config.py` is imported. The practice launcher sets `RATION_LOCAL=1` before importing the programs. Discovery and TCP then stay on loopback. The launcher starts a fake HTTP service on an available port and passes its client to the Depot. The separate PyCharm processes use a local judge on port 8000.

With fresh lab defaults the sockets bind on all interfaces, the Depot broadcasts to the shared network and the HTTP client uses the configured staff URL. An `OVERSEER_URL` override alone changes only the judge destination. It leaves discovery and TCP on their existing interfaces.

## Terminal state machine

```mermaid
stateDiagram-v2
    [*] --> STARTUP
    STARTUP --> STARTUP: Correct invalid input
    STARTUP --> LOOKING: Accept name and petition
    LOOKING --> LOOKING: Skip invalid or excluded Offer
    LOOKING --> WAITING: Select a valid endpoint
    WAITING --> LOOKING: Exchange failed, keep input
    WAITING --> STARTUP: Record a valid Verdict
    STARTUP --> [*]: End of input or round limit
```

1. **STARTUP** validates both fields before discovery. A declined name prefix returns to the name prompt. An invalid petition can be corrected independently. A scripted client exits on invalid arguments.
2. **LOOKING** creates a fresh UDP listener on port `13137`. It sets `SO_REUSEADDR` and attempts `SO_REUSEPORT` where available before binding. It accepts the first valid, eligible Offer. Closing the listener discards stale datagrams between attempts.
3. **WAITING** connects, sends one Petition, reads one Verdict and closes the socket on every path. A transport or framing failure preserves the input and excludes that IP/port for 15 seconds. A valid `0xF` completes the round. It never triggers an automatic retry by the Terminal.

The Terminal can observe connection, send and receipt. Only the Depot knows when a rival arrives and when HTTP begins. This is why the citizen screen shows a single wait while the dashboard can distinguish queuing from judging.

## Binary protocol

All offsets below are zero-based and inclusive. Python `struct` uses `!` for network byte order, standard field widths and no alignment padding. The two TCP sizes describe headers. The UDP size describes the entire datagram.

| Message | Direction | Format | Fixed bytes | Body |
| --- | --- | --- | ---: | --- |
| Offer | Depot to listeners over UDP | `!IBH32s` | 39 | None |
| Petition | Terminal to Depot over TCP | `!IB32sH` | 39 | 1–1,024 UTF-8 bytes |
| Verdict | Depot to one Terminal over TCP | `!IBB32sH` | 40 | 0–65,535 UTF-8 bytes |

| Field | Offer | Petition | Verdict |
| --- | --- | --- | --- |
| Magic cookie | 0–3 | 0–3 | 0–3 |
| Type at byte 4 | `0x02` | `0x03` | `0x04` |
| TCP port | 5–6 | — | — |
| Personal result | — | — | 5 |
| Fixed name | 7–38, Depot | 5–36, citizen | 6–37, rival |
| Body length | — | 37–38 | 38–39 |
| First body byte | — | 39 | 40 if present |

### Magic cookie and the corrected Offer

The public 32-bit identifier `0xABCDDCBA` occupies four binary bytes. It identifies the protocol on a shared network. It provides no sender authentication or payload integrity. The receiver also checks the expected type, lengths and allowed values. An Offer and a Petition header happen to occupy the same number of bytes, so a size check alone would confuse them.

For TCP port `4660` (`0x1234`) the first seven bytes are `AB CD DC BA 02 12 34`. The two port bytes consume indexes 5 and 6. The staff correction to page 5 places the name at **index 7 through 38**, or `packet[7:39]` in Python. The total is `4 + 1 + 2 + 32 = 39`. Reversing the cookie's byte order produces `BA DC CD AB` and fails validation. [Literal-byte tests](../tests/test_release.py) catch an offset error even if both encoder and decoder share it.

### Framing and text

- **UDP** preserves a datagram boundary. The listener skips malformed Offers, including the wrong size, cookie, type or a zero TCP port. The next datagram is independent.
- **TCP** carries a stream. `recv_exact` requests only the bytes still missing. Each reader validates the fixed header before trusting the length, then reads the body under the same monotonic deadline. EOF in either field leaves an incomplete packet. The owner closes that connection.
- **Names** use a 32-byte field. Encoding keeps the longest prefix that ends on a complete UTF-8 code point. The struct fills unused bytes with zeros. For example, 14 ordinary Hebrew letters of two bytes each plus a four-byte emoji fill the field. Other teams may handle Unicode differently. Plain ASCII names are useful for an initial compatibility check.
- **Petitions** must fit in their entirety. For example, `מים` is three characters and six UTF-8 bytes, so the TCP length is `00 06` and the packet totals 45 bytes. A damaged UTF-8 petition is rejected. Incoming names and Verdict text use replacement characters for invalid sequences.
- **Rationales** use an unsigned 16-bit length. The Depot shortens only an overflowing rationale, at a complete UTF-8 boundary after any label replacement.

The HTTP API limits each name to 32 characters and each text to 1,024 characters. The competition files use the character limit. A petition entered through a Terminal also has to fit the TCP byte limit.

## FIFO and concurrency

Each Depot has a separate `PairingCoordinator`. Its deque holds complete, validated petitions in the order that `submit` acquires the lock. Merely opening TCP reserves no place. Different connections with identical names remain separate entries.

| Event | Coordinator action under its lock | Work after the lock is released |
| --- | --- | --- |
| No rival is waiting | Move the new entry from `NEW` to `WAITING` and append it. | Its handler sleeps on the entry's `done` event between disconnect checks. |
| A second petition arrives | Remove the oldest waiting entry and mark both `JUDGING`. | The handler that completed the pair requests a verdict in FIFO order. |
| The minimum wait elapses | `claim_for_fake` removes the entry only if it is still `WAITING`. | Its handler supplies the fake rival at index 1 and requests an ordinary decision. |
| An unpaired client leaves | `cancel` removes a still-waiting entry and sets `CANCELLED`. | Its owner closes the socket. A different handler cancelling it signals the owner. |

A real arrival, a cancellation and a timeout can race. The first successful transition out of `WAITING` wins the claim. The lock protects the queue and state changes. Socket inspection, event waits, HTTP and drawing happen outside it.

The judging handler fills **both** result tuples before setting the real clients' events, even on a judge error. Every handler writes to its own client socket. A lost peer after pairing cannot revoke the other result. `done` stays set if a reply arrives before a waiting handler calls `wait()`.

### Solo rounds

The default wait is 30 seconds, measured from creation of the complete petition. Runtime settings clamp smaller or non-finite values to 30 seconds. The default one-second polling interval and scheduling can add a short delay. If the claim succeeds, the real citizen is index 0. `Comrade Nobody` is index 1 and has no TCP socket. The judge may grant the ration to either entry.

The Depot loads `worst-petition.txt` once at startup. Missing, unreadable, blank or overlong input selects the fallback in [config.py](../config.py). Restart the Depot to load a replacement. `best-petition.txt` is reserved for the competition.

### TCP half-close

A clean FIN ends the sender's direction. A client that called `shutdown(SHUT_WR)` may still read the Verdict. An ordinary close can present the same EOF to the Depot. The wire protocol has no extra message to distinguish those intentions.

| Observation | Default Depot | Depot with `--allow-half-close` |
| --- | --- | --- |
| EOF before the entire Petition arrives | Discard the partial packet. | Same |
| Clean EOF after a complete Petition, detected while waiting | Release the slot. | Keep the slot so the client can receive a reply. |
| Reset or socket error detected while waiting | Cancel the waiting entry. | Same |
| Failure after the pair was claimed | Finish judging and attempt the other delivery. | Same |

The check uses `select` and `MSG_PEEK` so it consumes no payload. Our Terminal keeps both directions open through receipt. For a peer that stops writing early, use `python3 depot.py --allow-half-close` in the workspace or `python practice.py depot --allow-half-close` in practice. This mode can spend a round on a citizen who has already left.

## Overseer contract

A startup `GET /health` expects HTTP 200 and `{"status":"online"}`. Failure produces a warning. Each pair still gets a chance to submit. The Depot sends `POST /adjudicate` with `Content-Type: application/json`. The following example uses the same order as the sequence diagram.

```json
{
  "petitions": [
    {"citizen": "Ada", "text": "I repaired the pump."},
    {"citizen": "Noa", "text": "I supplied the clinic."}
  ]
}
```

An example HTTP 200 response follows.

```json
{"winner": 1, "rationale": "Petition 1 supplied the clinic."}
```

The HTTP body contains JSON only. The client requires an integer winner of 0 or 1 and a UTF-8 encodable string rationale. Booleans, floats, duplicate keys, invalid bodies and ambiguous framing fail validation. The parser reads in chunks of up to 64 KiB with a 1 MiB response cap. It does not follow redirects.

| HTTP outcome | Reply to index 0 | Reply to index 1 |
| --- | --- | --- |
| `winner = 0` | `0x1` GRANTED | `0x0` DENIED |
| `winner = 1` | `0x0` DENIED | `0x1` GRANTED |
| No valid decision | `0xF` UNAVAILABLE | `0xF` UNAVAILABLE |

The opposing name accompanies each code. For distinct nonempty names, `personalize` substitutes numbered petition references in one pass. Equal names preserve the original indices. Only the structured winner drives the codes, even if the explanation awards the ration to someone else.

### Retry policy and time budgets

Each pair has its own request bytes, deadline and attempt count. The shared `OverseerClient` coordinates rate limits within one Depot process. It never caches a verdict for another pair.

| Condition | Action |
| --- | --- |
| Connection refused, address lookup failure, HTTP 429, 500, 502, 503 or 504 | Retry with the same serialized pair if time and attempts remain. |
| Positive `Retry-After` in seconds or as an HTTP date | Respect the delay. If it uses up the budget, complete the pair as unavailable. |
| Missing, zero or invalid delay | Back off for 1, 2, 4 and 8 seconds with the default five attempts. The configured backoff cap is 15 seconds. |
| HTTP 429 | Pause new adjudication attempts for this Depot. Allow one attempt after the pause, then wake the other handlers. Another 429 can extend the pause. |
| Timeout, reset, incomplete response, invalid JSON, redirect or other final error | End that adjudication. The service may already have processed the request. |

A lost Verdict can make the Terminal rediscover a Depot and submit the same text again. The protocol provides no end-to-end guarantee of exactly one decision for that text.

| Phase | Default | Scope |
| --- | ---: | --- |
| Health check | 3 s | Advisory at startup |
| TCP connect | 5 s | One endpoint |
| Petition receive / send timeout | 10 s | Whole incoming Petition or an individual send operation |
| Real rival wait | 30 s | Minimum before the fake rival becomes eligible |
| HTTP adjudication | 60 s | At most five attempts, including waits. The remaining budget bounds each attempt. |
| Terminal Verdict read | 180 s | `max(180, WAIT_FOR_RIVAL + OVERSEER_RETRY_BUDGET + 15)` in seconds |
| Endpoint cooldown | 15 s | One failed IP and port, local to the Terminal |

A timer can interrupt a stalled HTTP connection while reading headers or the body. Late responses are rejected. Deadlines control acceptance of results, while actual return time also depends on scheduling.

## Display and measurements

[The live bridge](../ration_ui/live.py) posts Depot events to a queue. One dashboard writer combines bursts and limits redraws to ten frames per second. The network handler closes its socket before posting the close event. A sleeping clock worker updates the citizen view during blocking calls. A display failure switches to a transcript where possible.

[Portrait selection](../ration_ui/art.py) uses `crc32(name.casefold().encode("utf-8")) % len(TILES)` on the accepted name. Six local tiles make repeats possible. No portrait data travels over the network. [The console](../ration_ui/console.py) handles screen width and printable characters, while [the views](../ration_ui/views.py) keep the official verdict separate from explanatory prose.

Terminal round time starts at the TCP attempt and includes the rival wait, judging, retries and delivery. Discovery time is excluded. Mean wait covers completed rounds including `0xF`. Win rate is `wins / (wins + losses)` when at least one round was decided. The Depot measures judging time separately and records send failures independently of judge failures.
