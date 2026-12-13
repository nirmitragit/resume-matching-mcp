"""Chat interface for the matching agent. Run: python chat.py

Type the job or request first, for example:
    Find me candidates with React and 3+ years experience
or the path to a job description file, for example:
    jd_senior_backend.txt   (relative to sample_data/)

Then talk to the agent. Type 'done' to finish. Use --trace to print the graph path after each turn.
"""

from __future__ import annotations

import argparse
import sys

from matching_agent import MatchingSession


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="Resume matching agent")
    parser.add_argument("--thread", default="cli", help="conversation id (keeps state between runs of one session)")
    args = parser.parse_args()

    session = MatchingSession(thread_id=args.thread)
    print("Resume matching agent. Describe the role to fill (or a JD file path). Type 'help' for commands.\n")
    while True:
        try:
            message = input("you> " if session.started else "role> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if not message:
            continue
        reply = session.send(message)
        print(f"\nagent> {reply}\n")
        if session.done or reply == "Session ended.":
            break


if __name__ == "__main__":
    main()
