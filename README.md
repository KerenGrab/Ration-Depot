# Ration Depot

**Packet Pantry** · Intro to Computer Networks 2026 · *The Last Hackathon on Earth*, v1.0

**Technical Final** · [151/151 tests passed in each of three Linux runs](docs/TEST_REPORT.md#recorded-environments) · [Windows checks](docs/TEST_REPORT.md#windows-checks) · [Remaining checks](docs/TEST_REPORT.md#remaining-checks)

A citizen submits a petition for one ration. A Terminal discovers a Depot over UDP and sends the petition over TCP. The Depot pairs two petitions, asks the Overseer over HTTP and sends each Terminal a personal verdict. **Ration Pass** displays the round as a citizen card or a live Depot dashboard.

[Hebrew guide](START_HERE_HE.md) · [Architecture and protocol](docs/ARCHITECTURE.md) · [Test report](docs/TEST_REPORT.md) · [Changelog](docs/CHANGELOG.md) · [Magic cookie and Offer layout](docs/ARCHITECTURE.md#magic-cookie-and-the-corrected-offer)

| Citizen view | Depot dashboard |
| --- | --- |
| [![Ration Pass citizen card with petition and round status](docs/Ration_Pass_Terminal.png)](docs/Ration_Pass_Terminal.png) | [![Depot dashboard with pairing and verdict counters](docs/Ration_Pass_Depot.png)](docs/Ration_Pass_Depot.png) |

> **Practice petitions**
>
> Technical Final ships with two sample files. The Depot reads `worst-petition.txt` at startup and can send it automatically when a citizen waits alone. Keep private drafts outside the project. The programs never read `best-petition.txt`.

## First run

Use Python 3.11 or newer for this project. All dependencies are in the standard library. Run commands from the directory containing `depot.py`. On Windows, `py -3` can replace `python`. In the course workspace use `python3`.

Close any running project sessions before starting the local demo.

```shell
python tools/local_demo.py
```

The demo starts a practice judge and a Depot on loopback, discovers the Depot twice, submits two petitions and shuts down. Ada should see `GRANTED` and Noa should see `DENIED`. The final line confirms that all three network steps completed.

```text
LOCAL CHECK PASSED | 2 UDP discoveries, 2 TCP replies, 1 HTTP decision
```

### Choose a run mode

| Goal | How to start | Network scope |
| --- | --- | --- |
| Inspect eight sample screens | `python preview.py` | No sockets |
| Try one complete round | `python tools/local_demo.py` | Loopback with a temporary judge |
| Enter petitions interactively | [Three terminal tabs](#interactive-practice) | Loopback with a judge inside the Depot process |
| Control judge failures | [Four PowerShell tabs](#four-powershell-tabs) | Loopback with a separate judge on port 8000 |
| Replay a recorded outcome with [local data](#tests-and-replays) | `python tools/replay_trial.py N20` | Loopback TCP and HTTP with discovery disabled |
| Work with the staff service | [Course workspace](#course-workspace) | Shared discovery and the course Overseer |

## Interactive practice

Open three tabs in the project directory and run one command per tab.

| Tab | Command | Example input |
| --- | --- | --- |
| 1 | `python practice.py depot` | Leave the dashboard running. |
| 2 | `python practice.py terminal` | Name `Ada`, then `I repaired the water pump for my district.` |
| 3 | `python practice.py terminal` | Name `Noa`, then `I need a ration.` |

Submit the second petition within 30 seconds of the first. Check that the two clients found the same Depot. The practice judge waits about three seconds, selects the longer text by character count and breaks ties in favor of the first petition. The staff judge makes its own decisions.

To try a solo round, submit only one petition. After at least 30 seconds the Depot introduces `Comrade Nobody` and requests a decision. **Either citizen can win.** Press Ctrl+C in each tab to stop the session.

### Input and display

- A name occupies at most **32 UTF-8 bytes**. If it is too long, review the proposed prefix. Type `y` to accept or press Enter to retype. Enter at the next round's name prompt reuses the accepted name.
- Enter a nonblank petition of **1-1,024 UTF-8 bytes**. An invalid petition prompts for that field again. Type `/name` at the petition prompt to edit the name or `//name` to send the literal text `/name`.
- For a scripted client, use `python practice.py terminal --name Ada --petition "I fixed the pump." --rounds 1` with the practice Depot running. Scripted clients use a transcript, shorten long names with a warning and treat petition text literally.
- The preview accepts Enter for next, `B` for back, `1`-`8` to jump and `Q` to quit. Confirm each choice with Enter. Exit the preview before typing shell commands.
- Use a Unicode terminal around 100 columns by 32 rows for portraits. Use `--plain` or set `NO_COLOR` for a transcript. A limited display can substitute characters on screen without changing the bytes sent.

### PyCharm Community

Open the inner `Ration_Depot` directory with **File → Open** and select a Python interpreter. The [shared run configurations](.run/) use project-relative paths. Use **00 Local Demo** to check the network flow.

For portraits on Windows, open PowerShell in a separate Windows Terminal window, maximize it and run `python preview.py` from the project directory. In our [Windows checks](docs/TEST_REPORT.md#windows-checks), PyCharm sometimes clipped portraits or left gaps between rows. The external window displayed them correctly. Use `python preview.py --plain` for text output. The preview reads navigation keys interactively. Piped input displays only the selected page.

| Run configuration | Purpose |
| --- | --- |
| **00 Ration Pass Preview** / **00 Local Demo** | Static screens or the automatic network check |
| **Local Stack (Overseer + Depot + 2 Terminals)** | Start the four local processes together |
| **1 Fake Overseer**, **2 Depot**, **3a Terminal A**, **3b Terminal B** | Start the same processes individually, in this order |
| **3 Terminal** | Start another local client |
| **0 Replay Trial 38** | Inspect a contradictory explanation using the local `trials.jsonl` file |
| **All tests** | Run the `unittest` suite with both [local replay files](#tests-and-replays) available |

### Four PowerShell tabs

Use this setup when you want to change the practice judge's behavior. Close other sessions first. In tab 1, start the judge.

```powershell
python tools/fake_overseer.py --port 8000 --mode slow --delay 3
```

In tab 2, start the Depot.

```powershell
$env:RATION_LOCAL = "1"
python depot.py
```

Run the following in **each** of tabs 3 and 4. PowerShell environment settings apply to the current shell and its child processes.

```powershell
$env:RATION_LOCAL = "1"
python terminal.py
```

If port 8000 is busy, stop the previous practice judge or use the three-tab launcher, which selects a free HTTP port. The [practice judge](tools/fake_overseer.py) also supports `ok`, `ratelimit`, `flaky`, `error` and `badjson`. To observe a failed round, start it with `--mode error`. Both clients should receive `0xF` after the Depot exhausts its attempts. Close these tabs when finished.

## Reading the result

| Overseer decision | First petition | Second petition |
| --- | --- | --- |
| `winner = 0` | `0x1` GRANTED | `0x0` DENIED |
| `winner = 1` | `0x0` DENIED | `0x1` GRANTED |
| No usable decision | `0xF` UNAVAILABLE | `0xF` UNAVAILABLE |

The HTTP winner identifies a position in the pair. The TCP result describes the recipient's own outcome. A conflicting explanation cannot change the result. An unavailable round counts towards mean wait time and stays outside the win-rate calculation.

## Tests and replays

Close running sessions before testing. With a fresh Git checkout, the demo and these seven protocol checks work without private data.

```shell
python tools/local_demo.py
python -m unittest -v tests.test_release.MagicCookieTests
```

**Full suite.** Two of the 151 test methods replay 166 cases. They read `tests/fixtures/trials.jsonl` (cases 1-90) and `tests/fixtures/research.jsonl` (N01-N76). Both files stay outside Git. Use a workspace containing both files for the full suite. Each replay command needs its corresponding file.

```shell
python -m unittest discover -s tests -t . -v
python tools/replay_trial.py 38
python tools/replay_trial.py N20
```

**Course results.** Our Depot completed a two-citizen round and a solo round with the staff Overseer. Both of our Terminals also completed a round with another team's Depot. The [remaining checks](docs/TEST_REPORT.md#remaining-checks) include connecting another team's Terminal to our Depot.

## Course workspace

The course brief assigns coding, testing and Git work to the personal lab workspace, accessible via BGU Wi-Fi or VPN. Use fresh shells there, with `RATION_LOCAL`, `OVERSEER_URL` and `BROADCAST_ADDRESS` unset. Direct launches use the lab defaults.

| Shell | Command |
| --- | --- |
| Depot | `python3 depot.py` |
| First Terminal | `python3 terminal.py` |
| Second Terminal | `python3 terminal.py` |

Other teams can receive Offers and petitions on the shared network. Use practice data. Compare the Depot name, IP address and advertised TCP port on both clients. A pair can form only inside one Depot. If a peer sends a complete petition and calls `shutdown(SHUT_WR)`, see the [TCP compatibility policy](docs/ARCHITECTURE.md#tcp-half-close).

### Troubleshooting

| Symptom | First check |
| --- | --- |
| The preview repeats a page after a command | Press `Q` and Enter. Wait for the shell prompt. |
| A Terminal keeps looking for Offers | Check that the Depot is running in the same mode and that UDP port 13137 is available. |
| Two clients each meet a fake rival | Compare the selected IP and TCP port, then check the interval between completed submissions. |
| Both clients receive `0xF` | Inspect `depot.log` for the HTTP status, deadline or invalid response. A healthy startup check alone cannot establish that a round succeeded. |
| A client returns to discovery | Inspect `terminal.log`. A failed TCP exchange temporarily excludes that endpoint and preserves the input. |
| PyCharm shows an empty suite | Check the project root, interpreter and `tests/__init__.py`. Use the discovery command above from the root. |

## Before submission

1. Check the course forum for updates to v1.0. Coordinate a round with another team's Terminal connecting to our Depot. See the [remaining checks](docs/TEST_REPORT.md#remaining-checks) for the name limit and TCP half-close cases.
2. Preserve the team's existing repository and genuine history. Use meaningful commits and branches with contributions from all team members. The isolated workspace cannot push to GitHub. Keep any separate remote private while the project contains unpublished research or contest text.
3. Put one final petition of at most 1,024 **characters** in each of `best-petition.txt` and `worst-petition.txt`. Restart the Depot after changing its rival text. Review who can read the repository and its history.
4. Inspect the submission ZIP after extraction. It must contain the repository folder, the hidden `.git` directory and both final petition files. Exclude logs, captures, credentials, caches and drafts. [Ignore rules](.gitignore) affect untracked files and do not filter a ZIP made from a folder.
5. Submit once per team on Moodle by **5 January 2027, 23:59**, per the v1.0 brief, pages 1-2 and 9-10.
