from __future__ import annotations

import argparse
import time
from backend.app.services.dual_agent_pipeline import run_once


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the dual-agent HR demo heartbeat.")
    parser.add_argument("--interval", type=int, default=300, help="Seconds between agent sync runs.")
    parser.add_argument("--action", default="step", choices=["step", "fast-forward"], help="Action to run on each heartbeat.")
    parser.add_argument("--once", action="store_true", help="Run once and exit.")
    args = parser.parse_args()

    while True:
        result = run_once(args.action)
        print(result, flush=True)
        if args.once:
            break
        time.sleep(args.interval)


if __name__ == "__main__":
    main()
