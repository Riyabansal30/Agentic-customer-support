"""Run the ticket worker, or pause and resume it.

Examples:
    python -m worker
    python -m worker pause
    python -m worker resume
    python -m worker status
"""

import sys

from worker.control import is_paused, set_paused
from worker.runner import run_worker


def main() -> None:
    command = sys.argv[1] if len(sys.argv) > 1 else "run"
    if command == "run":
        run_worker()
        return
    if command == "pause":
        set_paused(True)
        print("Autonomous processing paused.")
        return
    if command == "resume":
        set_paused(False)
        print("Autonomous processing resumed.")
        return
    if command == "status":
        print("paused" if is_paused() else "running")
        return
    print("Usage: python -m worker [run|pause|resume|status]", file=sys.stderr)
    raise SystemExit(2)


if __name__ == "__main__":
    main()
