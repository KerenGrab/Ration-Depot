# Ration Depot changelog

[Project guide](../README.md) · [Architecture](ARCHITECTURE.md) · [Test report](TEST_REPORT.md)

This log follows the project milestones recorded in December 2026. The names identify development snapshots. Dates refer to documented work or verification. Use the team's actual Git history to identify individual commits, contributors and branches.

## Documentation update · 23 December 2026

### Added

- [Architecture](ARCHITECTURE.md) traces a round across UDP, TCP and HTTP, with the corrected packet offsets, queue ownership and recovery rules.
- [Test report](TEST_REPORT.md) connects the 151 test methods to their source files, explains the 166 replay cases and separates the two final Linux runs from earlier lab sessions.
- This changelog records the reasons for changes between snapshots.

### Updated

- [README](../README.md) separates the offline preview, local demo, interactive practice, replay and shared lab modes. It includes PowerShell and PyCharm instructions, common symptoms and a submission checklist.
- [Ignore rules](../.gitignore) cover local tooling, coverage data, environment variants, generated ZIPs and a root-level private draft directory. The shared run configurations, both fixture files and the required root petition paths remain eligible for tracking.

The update preserves the Python code, tests, fixtures, portraits, screenshots, practice files, PyCharm configurations and [Hebrew guide](../START_HERE_HE.md). It adds three documents and revises two existing files.

## Technical Final · 23 December 2026

### Changed

- **Names and user input.** Previously, the Terminal warned about a long name but used its shortened form immediately. A petition pasted into the wrong field could become the displayed name. The interactive Terminal now previews the exact UTF-8 prefix and asks for confirmation. Users can revise the name with `/name`, send a literal `/name` with `//name`, and correct a petition while keeping an accepted name. Scripts validate both fields before discovery.
- **Wire consistency.** [protocol.py](../protocol.py) derives the fixed name fields from a shared width. `wire_name` gives prompts, portraits and the receiving peer the same spelling. The 39-byte Offer and the staff-confirmed offset of 7 remain unchanged.
- **TCP completion.** [depot.py](../depot.py) applies the same FIN policy during the waiting period and immediately before pairing. The default frees an unpaired slot. The optional `--allow-half-close` flag supports clients that finish writing and keep reading. Incomplete packets stay outside the FIFO under both policies.
- **Runtime settings.** [config.py](../config.py) centralizes shutdown waits, HTTP read size and related settings. The startup line prefers an explicit bind address. The 30-second minimum rival wait and 60-second judging budget remain in effect.
- **Practice and replay.** Practice launchers share the three-second judge delay. The replay reader's allowance increased from four to nine seconds to cover both its queue wait and HTTP budget. This change applies only to the replay tool.

### Added and verified

- [18 input, name and settings tests](../tests/test_input_and_names.py) and [7 TCP completion tests](../tests/test_tcp_finish.py) brought the suite from 126 to 151 methods. Both recorded Linux runs passed.
- The technical archive contained 53 files before this documentation update. Relative to the clean Integrated tree, 35 were unchanged, 16 were revised and two test modules were added. The export omitted caches, machine-specific IDE state and runtime logs.

## Integrated with Ration Pass · 23 December 2026

- Added an eight-screen preview, six deterministic local portrait tiles, interactive citizen cards, a concurrent Depot dashboard and a three-tab practice launcher.
- Isolated dashboard drawing from network handlers. The dashboard combines bursts of events and caps redraws at ten frames per second. Client sockets close before the display receives a close event.
- Preserved each verdict in scripted transcripts. Drawing failures fall back to text. Unsupported display characters leave transmitted text intact.
- Preserved the reviewed protocol, pairing, judge client and configuration modules during integration. Twelve layout and display tests first brought the suite to 103. Another 23 UI integration tests brought it to 126.
- Recorded an isolated course-workspace session with the real staff judge, including a solo citizen, cancellation while waiting and two overlapping pairs. The [test report](TEST_REPORT.md#earlier-integrated-sessions) identifies the build and network boundary for those observations.

## Reviewed · 22 December 2026

- Separated each official result from the Overseer's explanation after observing conflicting responses. The ordered `winner` index drives the personal codes, including when the explanation names the other citizen.
- Extended loopback regression coverage with neutral examples derived from 76 research decisions. The replay data preserves order, response category and lengths while keeping private drafts separate.
- Covered shared rate limits, response deadlines and verification of the Offer against literal bytes. The Windows suite reached 91 passing tests on a complete rerun. The earlier intermittent failure is retained in the [test record](TEST_REPORT.md#recorded-environments).

## Early design and working builds · December 2026

- Mapped the course brief into a three-state Terminal and a threaded Depot. UDP handles discovery, TCP carries one petition and one reply, and HTTP carries an ordered pair to the Overseer.
- Established the common cookie, network byte order, exact stream reads, UTF-8 limits and a per-Depot FIFO. Added the solo rival and a separate unavailable result for rounds without a usable decision.
- Captured 42 exploratory cases and another 48 submissions across 24 scenarios in both orders. Those cases became the first 90 replay inputs.
- The prototype contained 39 statically counted tests. The early visual guide describes 41. The Working snapshot reached 73 tests before the Reviewed build.

The development report records the milestones on page 18, the interface work on pages 27–29 and the verification history on pages 30–41. The Phase A change report provides the Technical Final file comparison.
