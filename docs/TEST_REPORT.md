# Ration Depot test report

[Project guide](../README.md) · [Architecture](ARCHITECTURE.md) · [Change history](CHANGELOG.md)

**Build under review** — Technical Final, 23 December 2026. This report includes recorded automated tests and live course workspace validation. Documentation changes did not modify executable files, tests or fixtures.

**Result** — All 151 test methods passed in each of three Linux runs. The staff Overseer judged a two-citizen round and a solo round through our Depot. Our Terminals also completed a round with another team's Depot. The [Windows checks](#windows-checks) covered the local demo, the preview and name correction. The [remaining checks](#remaining-checks) involve a peer Terminal and cross-team edge cases.

## Recorded environments

| Build | Environment | Scope | Outcome | Elapsed |
| --- | --- | --- | --- | ---: |
| Technical Final | Linux, Python 3.12.16 | Working copy, full `unittest` suite | 151 passed, 0 failed, 0 skipped | 44.538 s |
| Technical Final | Linux, Python 3.13.5 | Fresh extraction, full `unittest` suite | 151 passed, 0 failed, 0 skipped | 46.017 s |
| Technical Final | BGU course Linux workspace | Full `unittest` suite | 151 passed | 44.231 s |
| Technical Final | Windows 11, Python 3.11 | [Local demo, interactive preview and input](#windows-checks) | Demo and input passed. Preview displayed correctly in Windows Terminal. | — |
| Technical Final | Python 3.11 syntax target | Static check of 32 Python files | 32 files passed the syntax check | — |
| Integrated | Windows 11, Python 3.11.9 | Suite in three groups, plus test discovery | 126 passed | 25.5 s wall time |
| Reviewed | PyCharm Community on Windows, Python 3.11.9 | Full rerun after isolating a failure | 91 passed | 42.646 s |

Counts describe individual runs of successive builds. The same tests appear in several rows. The Python 3.11 syntax check and the Windows session covered different tasks. The three full Technical Final suite results above all come from Linux.

**Earlier failure worth retaining.** On Reviewed, the first PyCharm discovery attempt could not import the test directory. Recognizing [tests as a package](../tests/__init__.py) resolved discovery. A subsequent full run returned `(15, 15)` instead of `(0, 1)` in the UTF-8 and JSON boundary test. That test passed in isolation and the complete rerun passed. The initial pair of unavailable results has no confirmed root cause.

## What the 151 tests cover

The fourteen modules below are grouped by responsibility. Each count represents test methods. A method may exercise many packets or decisions through subtests.

| Test module | Methods | Behavior checked |
| --- | ---: | --- |
| [test_protocol.py](../tests/test_protocol.py) | 14 | Fixed sizes, padding, byte order, length limits, split and combined TCP writes |
| [test_release.py](../tests/test_release.py) | 11 | Literal Offer bytes, damaged cookies, wrong types, UDP filtering, 76 neutral replays, result display and file limits |
| [test_input_and_names.py](../tests/test_input_and_names.py) | 18 | Four field tests, eleven input tests and three runtime settings tests, including multibyte boundaries |
| [test_pairing.py](../tests/test_pairing.py) | 7 | FIFO order, equal names, cancellation, competing timeout and arrival |
| [test_depot.py](../tests/test_depot.py) | 10 | Discovery, normal and solo rounds, malformed inputs, disconnects and concurrent judging |
| [test_round_edges.py](../tests/test_round_edges.py) | 11 | Single submission, judge failure, fake rival, whole-frame deadlines and a lost peer |
| [test_tcp_finish.py](../tests/test_tcp_finish.py) | 7 | Default and compatibility FIN handling, partial frames, reset, non-consuming peek and half-close during judging |
| [test_overseer_client.py](../tests/test_overseer_client.py) | 10 | Health, delayed and failed replies, retry limits and server-directed waits |
| [test_http_edges.py](../tests/test_http_edges.py) | 15 | JSON types, response bounds, late results, retry safety and shrinking budgets |
| [test_shared_judge.py](../tests/test_shared_judge.py) | 7 | Shared 429 pause, a malformed first reply after a pause, redirects, ambiguous framing and four concurrent pairs |
| [test_lab_replay.py](../tests/test_lab_replay.py) | 3 | 90 recorded decisions, invalid winner values and UTF-8 with JSON escaping at both wire limits |
| [test_verdict_mapping.py](../tests/test_verdict_mapping.py) | 3 | Contradictory prose, unrelated explanations and unusable decisions |
| [test_ration_pass.py](../tests/test_ration_pass.py) | 12 | Screen sizes, stable portraits, long rationale, display controls and overlapping dashboard entries |
| [test_ui_integration.py](../tests/test_ui_integration.py) | 23 | Snapshot, drawing and clock failures, transcript mode, blocked display and preserved network data |
| **Total** | **151** | **126 retained and 25 added in Technical Final** |

The added methods are in `test_input_and_names.py` and `test_tcp_finish.py`. An early test for a partial packet depended on a suppressed log message. The revised test checks socket closure and the absence of a judge call directly.

### From the brief to a concrete check

The page references below use version 1.0 of the course brief. These examples connect a rule to the code path and to a check that could catch an implementation error.

| Requirement | Implementation | Example test or observation |
| --- | --- | --- |
| One-second discovery and a shared UDP port, pp. 4–5 and 9 | `Depot._offer_loop` and `OfferListener` | The concurrent-listener exercise recorded three datagrams per listener. |
| Cookie, type and corrected name offset, p. 5 plus staff clarification | `pack_offer` and `unpack_offer` | `test_staff_offer_example_all_39_bytes` checks against an independently specified byte string. |
| Length-prefixed TCP frames, pp. 5–6 | `recv_exact`, `read_petition` and `read_verdict` | `test_two_packets_in_one_send` verifies that the next frame remains available. |
| Keep accepting clients while judging, pp. 4–5 | `Depot._accept_loop` and `handle_client` | `test_judging_does_not_block_new_terminals` overlaps two pairs. |
| Solo petition after at least 30 seconds, p. 4 | `wait_for_result` and `claim_for_fake` | The full wait was measured separately. `test_timer_vs_arriving_rival` checks who can claim the entry. |
| Ordered winner and personal result, pp. 5–6 | `verdict_fields` and `judge_pair` | `test_conflicting_rationale` checks both possible winner indexes. |
| Handle service limits and errors, pp. 6–7 | `OverseerClient.adjudicate` | `test_many_pairs_share_a_429_and_only_one_resumes_first` checks rate-limit recovery. |
| Keep network activity independent of the UI, pp. 8–10 | `DepotDisplay.post` and `TerminalApp.request_verdict` | `test_blocked_dashboard_cannot_delay_two_independent_pairs` verifies delivery during a display stall. |

## Replaying 166 decisions

Two test methods inside the 151-method suite replay 166 cases. The cases use a real Depot, two loopback TCP clients and a local HTTP responder. [The replay tool](../tools/replay_trial.py) waits for the first submission to enter the FIFO before starting the second. It disables Offer broadcasts so that arrival order and the selected Depot are controlled.

| IDs | Cases | Source and fidelity |
| --- | ---: | --- |
| 1–42 | 42 | Reconstructed practice requests and decisions from the terminal transcript and the first field report |
| 43–90 | 48 | Saved results for 24 scenarios, each submitted in both orders |
| N01–N76 | 76 | Neutral text generated from recorded aliases, byte counts, pair order, winner, explanation category and rationale lengths |

The first two groups use `tests/fixtures/trials.jsonl` for practice texts and rationales. The third uses `tests/fixtures/research.jsonl` for metadata. See the [reproduction notes](#repository-and-reproduction-notes) for availability. Replays do not need the original research journal.

**What passed.** For all 166 cases the tests checked the ordered JSON sent to `/adjudicate`, the two personal result codes and rival names. The winning position received `0x1` and the other received `0x0`. These cases establish the translation from a supplied decision to TCP replies. They bypass UDP and cannot predict what the staff judge would choose on a new request.

| Case | Input to the decoder | Expected outcome |
| --- | --- | --- |
| `38` | Official winner 1, explanation favors 0 | Citizen 0 denied, citizen 1 granted |
| `N20` | Official winner 0, explanation favors 1 | Citizen 0 granted, citizen 1 denied |
| `N29` | Rationale of 701 characters and 709 UTF-8 bytes | Length preserved by the neutral example before name substitution, winner 1 granted |
| Invalid winner subtests | Boolean, float, string, null or out-of-range index | Both clients unavailable, decision prose discarded |

Among the 76 research cases, 34 explanations agreed with the winner, 30 were generic responses, six contradicted the winner, five lacked a clear number and one swapped labels. Seventeen explanations exceeded 500 characters. These observations motivated separate official and explanatory output and tests above 500 characters.

The original 76 spaced requests all returned HTTP 200. Median latency was 6.12 s, the 95th percentile was 8.58 s and the maximum was 11.30 s. This sample says little about simultaneous requests from many teams. Rate limiting and sustained failures were exercised under controlled local conditions.

## Additional Technical Final observations

The following measurements came from separate local exercises outside standard discovery. The package includes the demo and test suite. The timing and independent peer measurements used separate development scripts. The observations describe the recorded environment.

| Exercise | Recorded observation |
| --- | --- |
| Automatic loopback demo | Two UDP discoveries, two complementary TCP replies and one adjudication POST |
| Concurrent UDP listeners | Two listeners and an independent observer each received three 39-byte Offers. The observed gaps were 1.000 s and 1.001 s. |
| Independent TCP clients | Clients using separately packed frames received complementary verdicts from the project Depot. |
| Independent TCP server | The Terminal sent a Hebrew name and a six-byte petition. It decoded a Verdict delivered in two writes. |
| Full-length solo wait | A single citizen lost to `Comrade Nobody` after 30.031 s. Waiting caused a pairing, with the judge deciding the winner. |
| Half-close | A complete request followed by FIN freed the slot by default. In compatibility mode two clients that had ended their write side received their own replies. |
| Display and interaction | Eight preview screens, visual and plain three-process sessions, name correction, Unicode input, blank petition recovery and process exits were checked. |
| Idle CPU | Over separate 10-second samples with a 100 × 32 display, a waiting Terminal used 0.3% of one core and an idle Depot used 0.4%. Both exited with code 0 after interruption. |
| Packaging | The original 53-file technical ZIP matched its extracted copy. All ten PyCharm configuration files parsed and their local targets resolved. |

### When FIN and a second petition arrive together

A local exercise synchronized the first client's `shutdown(SHUT_WR)` with the second client's submission. It injected a 50 ms rival wait for this experiment. The program's normal minimum remains 30 seconds.

| Policy | Runs | First entry cancelled, second met fake rival | Two clients paired |
| --- | ---: | ---: | ---: |
| Default | 50 | 47 | 3 |
| `--allow-half-close` | 50 | 0 | 50 |

Every run produced exactly one mock adjudication and ended with an empty waiting queue. Those two conditions define success. The 47-to-3 split depends on scheduling and may differ on another machine.

## Earlier Integrated sessions

On 23 December the team isolated its own UDP and TCP traffic inside the lab workspace while the Depot used the staff HTTP service. The regular `practice.py` launcher uses a local judge, so it does not reproduce that setup.

| Scenario | Evidence from the Integrated build |
| --- | --- |
| Two citizens | Ada received a grant after about 8.3 s and Noa a denial after about 3.3 s. Ada had waited about five seconds for Noa. |
| One citizen | The Depot created the rival after 30.007 s. The staff decision followed 4.299 s later and granted Ada the ration. |
| Departure while waiting | The Depot logged Ada's cancellation about three seconds after receiving the petition. |
| Four citizens | Ada and Noa formed one pair. Daniel and Maya formed another. The second pair was complete roughly 3.08 s before the first verdict. Each pair received complementary outcomes. |

In a **separate local failure exercise**, the fake judge returned HTTP 500 five times. The Depot waited 1, 2, 4 and 8 seconds between attempts and returned `0xF` to both clients. A fresh round after restart succeeded. The failed round stayed unavailable.

## Reproduction guide

Use the project root and close existing sessions to avoid UDP contention. The full suite requires both [local replay files](#replaying-166-decisions). Case `N20` needs only `research.jsonl`. A fresh Git checkout supports the demo and the seven cookie checks without either file. All commands use the Python standard library.

| Goal | Command | Expected signal |
| --- | --- | --- |
| Full suite | `python -m unittest discover -s tests -t . -v` | 151 tests, `OK` for this build |
| Cookie and byte layout | `python -m unittest -v tests.test_release.MagicCookieTests` | Seven passing checks |
| Technical Final additions | `python -m unittest -v tests.test_input_and_names tests.test_tcp_finish` | 25 passing checks |
| Isolate the earlier boundary case | `python -m unittest -v tests.test_lab_replay.LabReplay.test_utf8_and_json_escaping_at_both_wire_limits` | One passing check |
| Reproduce a contradiction | `python tools/replay_trial.py N20` | Citizen 0 granted despite the prose |
| Include UDP discovery | `python tools/local_demo.py` | `LOCAL CHECK PASSED` |

For interactive sessions and simulated failures, see the [run instructions](../README.md#interactive-practice). Short test deadlines and the scheduling exercise apply only to the test setup.

## Course workspace validation - 2026-12-23

Build: Technical Final, commit `97b75ee`.
Environment: BGU course Linux workspace.

| Validation | Observed result |
|---|---|
| Full automated test suite | 151/151 passed in 44.231 seconds |
| Git repository integrity | Passed (`git fsck --full`) |
| Real Overseer health check | HTTP 200, online |
| Real pair | Two petitions, one pair, two replies |
| Pair verdicts | Ada granted (0x1), Noa denied (0x0) |
| Pair processing time | 4.6 seconds |
| Solo round | One petition, one fake rival, one reply |
| Solo verdict | Ada granted (0x1) |
| Solo total waiting time | 34.2 seconds |
| Solo pair processing time | 4.2 seconds |
| Send and judge errors | Zero in both isolated rounds |
| External Depot compatibility | Passed with user155-test |
| Shared discovery | Both Terminals selected the external Depot |
| Source integrity | No tracked files changed during testing |

### Live integration observations

Both isolated rounds used the real course Overseer at
`http://172.30.0.1:8000`.

The Depot and Terminals were isolated using temporary
in-memory loopback configuration overrides. No source
files were modified for these checks.

The solo round created one fake rival, Comrade Nobody.
The observed timing was consistent with the required
30-second waiting period, although the exact creation
timestamp was not independently measured.

The external Depot round returned complementary verdicts
and matching rival names to both Terminals.

Incoming cross-team compatibility remains unverified.
The external Depot's HTTP exchange was not independently
observed.

### Repository and reproduction notes

Research fixtures are intentionally excluded from Git
to protect private research data. They remain available
in the local course workspace and are required for the
full replay test suite.

A Git-only checkout therefore does not contain all
prerequisites for reproducing the full test suite.

No private petition text is included in this report.

## Windows checks

On 23 December 2026, the team checked Technical Final on Windows 11 with Python 3.11. PyCharm Community ran the local demo. Windows PowerShell 5.1 in a separate Windows Terminal window hosted the interactive checks.

| Check | What happened | Scope |
| --- | --- | --- |
| **00 Local Demo** | Ada received `GRANTED` and Noa received `DENIED`. The demo reported two UDP discoveries, two TCP replies and one HTTP decision, then exited with code 0. | Loopback with the local judge |
| **Ration Pass preview** | Portraits and text were aligned during interactive navigation in the external window. In PyCharm some portraits showed uneven row spacing or appeared cropped. | Manual inspection of simulated screens, with no network traffic |
| **Name correction** | The Terminal offered a 32-byte prefix for a 36-byte ASCII name. After `n`, it asked again, accepted `Ada` and displayed the petition prompt. | Input validation before discovery. No petition was sent. |

The cause of the PyCharm rendering issue remains unconfirmed. To inspect the portraits, maximize the external window, run `python preview.py` and use Enter to advance. Press `Q` and Enter to exit. The [preview](../preview.py) returns after one page when input is piped, so that shortcut cannot verify all eight screens.

To repeat the input check locally, launch `python practice.py terminal`, enter `ABCDEFGHIJKLMNOPQRSTUVWXYZ1234567890`, decline the shorter name and enter `Ada`. Press Ctrl+C at the petition prompt.

## Remaining checks

- [x] **Windows.** The local demo passed, the external preview displayed correctly and the Terminal accepted a corrected name. The PyCharm display limitation is [documented above](#windows-checks).
- [x] **Course workspace.** The staff Overseer returned decisions for a pair and a solo round.
- [x] **Shared discovery and outgoing compatibility.** Both of our Terminals selected the same external Depot, received complementary verdicts and identified each other as rivals.
- [ ] **Incoming compatibility.** Have another team's Terminal submit a practice petition to our Depot. Confirm that it receives the expected verdict and rival name.
- [ ] **Name boundary with a peer.** Check that a 32-byte UTF-8 name arrives intact and the peer reads the following field correctly.
- [ ] **TCP half-close with a peer.** If a peer calls `shutdown(SHUT_WR)` after a complete petition, record the timing and compare the default policy with [`--allow-half-close`](ARCHITECTURE.md#tcp-half-close).

The local boundary and half-close tests exercised controlled clients. Keep the cross-team items open until another implementation participates. Record the environment, outcome and limitations without including petition text.

## Evidence sources

The project development report covers build history on page 18, research on pages 19–25, recorded sessions on pages 30–38 and technical verification on pages 39–41. The separate Phase A change and test reports record the final file comparison, environments and timing samples. The source links above identify the corresponding tests in this project. The course reference is *The Last Hackathon on Earth*, v1.0, pages 4–10, with the staff correction to the Offer offset.
