"""Render a saved observation as one Korean message."""
from argparse import ArgumentParser
import json
from pathlib import Path

from ledger_view import standing_text


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("config", type=Path)
    parser.add_argument("--unassigned-dir", type=Path)
    args = parser.parse_args()
    snapshot = json.loads(args.snapshot.read_text())
    config = json.loads(args.config.read_text())
    labels = {thread["topic"]: thread.get("label") or thread["topic"] for thread in config["threads"]}
    unassigned = sum(1 for _ in args.unassigned_dir.glob("*.json")) if args.unassigned_dir else 0
    print(standing_text(snapshot, labels, markdown=False, counts_only=True, unassigned=unassigned), end="")


if __name__ == "__main__":
    main()
