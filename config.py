"""
config.py - Runtime settings of the Terminal and the Depot, in one place.

Protocol constants that the course staff fixed for every team (magic cookie,
message types, UDP port 13137, field sizes) live in protocol.py.
Here are only the values that OUR team chooses.

A few values can be overridden with environment variables. This is only for
testing on a computer outside the lab (for example, pointing the Depot to a
fake Overseer). In the lab, the defaults below are used.
"""

import math
import os

# ---------------------------------------------------------------------------
# Team identity and local practice
# ---------------------------------------------------------------------------

# The team can change the public name in one place. The two programs
# agree on packet sizes even if they belong to different teams.
TEAM_NAME = os.environ.get("RATION_TEAM", "").strip() or "Packet Pantry"
DEPOT_NAME = TEAM_NAME              # announced in every Offer (max 32 bytes)

# ---------------------------------------------------------------------------
# Overseer (HTTP service run by the course staff)
# ---------------------------------------------------------------------------

# The two PyCharm practice configurations set this flag together. Bind
# the server and the discovery listener to this computer in that mode.
# In the lab the empty bind address lets us receive on all interfaces.
LOCAL_PRACTICE = os.environ.get("RATION_LOCAL") == "1"
LOOPBACK = "127.0.0.1"
UNSPECIFIED_IPV4 = "0.0.0.0"       # fallback for display when no route is known
BIND_ADDRESS = LOOPBACK if LOCAL_PRACTICE else ""
PRACTICE_PORT = 8000
PRACTICE_JUDGE_DELAY = 3.0          # seconds to make two local rounds easy to observe
LAB_URL = "http://172.30.0.1:8000"
OVERSEER_URL = (f"http://{LOOPBACK}:{PRACTICE_PORT}" if LOCAL_PRACTICE
                else os.environ.get("OVERSEER_URL", LAB_URL))
OVERSEER_TIMEOUT = 60.0             # max socket timeout, clamped to time left
OVERSEER_HEALTH_TIMEOUT = 3.0       # health is advisory, not a startup requirement
OVERSEER_MAX_ATTEMPTS = 5           # includes the first POST
OVERSEER_RESPONSE_LIMIT = 1024 * 1024  # bytes, allows escaped UTF-8 and JSON overhead
HTTP_READ_CHUNK = 64 * 1024        # upper bound on one read, not on the whole reply
OVERSEER_RETRY_BUDGET = 60.0        # total seconds we keep retrying one pair
OVERSEER_DEFAULT_RETRY_DELAY = 1.0  # first backoff when no Retry-After header
OVERSEER_MAX_RETRY_DELAY = 15.0     # cap for OUR backoff only; Retry-After is obeyed as sent

# ---------------------------------------------------------------------------
# Depot
# ---------------------------------------------------------------------------

DEPOT_TCP_PORT = 0                  # 0 = the OS picks a free port; we announce it
ACCEPT_TIMEOUT = 0.5                # lets the accept thread notice shutdown
THREAD_JOIN_TIMEOUT = 2.0           # shutdown allowance per listening thread
DEPOT_IDLE_SLEEP = 3600.0           # text mode has no dashboard loop to run
LISTEN_BACKLOG = 16                 # pending connections the OS may queue
BROADCAST_ADDRESS = (LOOPBACK if LOCAL_PRACTICE
                     else os.environ.get("BROADCAST_ADDRESS", "<broadcast>"))
OFFER_INTERVAL = 1.0                # seconds between Offers (spec: once every second)

# Explicit short waits are injected by offline tests only.
# Even if the environment contains a typo, infinity or NaN, a real
# round always gives the second Terminal at least thirty seconds.
MIN_RIVAL_WAIT = 30.0
try:
    WAIT_FOR_RIVAL = float(os.environ.get("WAIT_FOR_RIVAL", MIN_RIVAL_WAIT))
except ValueError:
    WAIT_FOR_RIVAL = MIN_RIVAL_WAIT
if not math.isfinite(WAIT_FOR_RIVAL) or WAIT_FOR_RIVAL < MIN_RIVAL_WAIT:
    WAIT_FOR_RIVAL = MIN_RIVAL_WAIT
POLL_INTERVAL = 1.0                 # how often a waiting handler checks for disconnect
READ_TIMEOUT = 10.0                 # max seconds to receive a whole petition
SEND_TIMEOUT = 10.0                 # max seconds to send a verdict

# Our Terminal keeps its write side open until the Verdict. With a peer that
# sends FIN after a complete Petition, start the Depot with --allow-half-close.
# The choice belongs to this Depot. It adds no field to the course protocol.
ALLOW_HALF_CLOSE = False

# Contest files and the judge API count characters. Only a petition
# travelling on a Terminal TCP connection has the stricter byte limit.
MAX_JUDGE_TEXT_CHARS = 1024
MAX_JUDGE_NAME_CHARS = 32
FAKE_RIVAL_NAME = "Comrade Nobody"
_HERE = os.path.dirname(os.path.abspath(__file__))
WORST_PETITION_FILE = os.path.join(_HERE, "worst-petition.txt")
DEFAULT_WORST_PETITION = "I want food. Reasons: none."   # used if the file is missing

# ---------------------------------------------------------------------------
# Terminal
# ---------------------------------------------------------------------------

LISTEN_STATUS_INTERVAL = 5.0        # show "still listening" every N seconds
CONNECT_TIMEOUT = 5.0               # seconds to open the TCP connection
# The first Terminal may wait through two phases in sequence. Include
# both the search for a rival and all HTTP attempts in its read budget.
# A larger configured rival wait therefore increases the client budget.
MIN_VERDICT_TIMEOUT = 180.0
VERDICT_SLACK = 15.0                # delivery and thread scheduling after judging
VERDICT_TIMEOUT = max(MIN_VERDICT_TIMEOUT,
                      WAIT_FOR_RIVAL + OVERSEER_RETRY_BUDGET + VERDICT_SLACK)
BAD_DEPOT_COOLDOWN = 15.0           # ignore a Depot that just failed us, for N seconds

# ---------------------------------------------------------------------------
# Logs (kept in files so they do not mix with the user interface)
# ---------------------------------------------------------------------------

DEPOT_LOG_FILE = os.environ.get("DEPOT_LOG_FILE", os.path.join(_HERE, "depot.log"))
TERMINAL_LOG_FILE = os.environ.get("TERMINAL_LOG_FILE", os.path.join(_HERE, "terminal.log"))
LOG_FORMAT = "%(asctime)s pid=%(process)d [%(threadName)s] %(levelname)s %(message)s"
