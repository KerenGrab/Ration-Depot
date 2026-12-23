#!/usr/bin/env python3
"""Run the real Ration Pass programs and a local judge with three terminal tabs."""
import argparse
import os


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("role", choices=("depot", "terminal"))
    args, rest = parser.parse_known_args()
    # Config is read when first imported. This affects only this Python process.
    os.environ["RATION_LOCAL"] = "1"
    if args.role == "terminal":
        import terminal
        terminal.main(rest)
        return

    import config
    import depot
    from tools.fake_overseer import start_in_thread
    from overseer_client import OverseerClient

    # A brief delay makes the in-flight review visible. Port 0 finds a free port.
    server, url = start_in_thread(mode="slow", delay=config.PRACTICE_JUDGE_DELAY, port=0)
    try:
        depot.main(rest, overseer=OverseerClient(base_url=url))
    finally:
        server.shutdown()
        server.server_close()


if __name__ == "__main__":
    main()
