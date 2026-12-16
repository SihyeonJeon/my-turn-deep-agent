#!/usr/bin/env python3
"""Score a sample-week state against the shipped recorded event outcomes."""
import argparse
from collections import Counter, defaultdict
from datetime import datetime
import json
from pathlib import Path


EXPECTED = Path(__file__).resolve().parent / "sample-week" / "expected.json"
SILENT = {"closed", "unchanged", "skipped_repeat", "held_unassigned", "quiet_hold"}


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def listed_keys(receipt):
    return [item["key"] for item in receipt.get("changes", []) if item["status"] in {"new", "waiting"}]


def closed_keys(receipt):
    return [item["key"] for item in receipt.get("changes", []) if item["status"] in {"done", "dropped"}]


def outcome(receipt):
    """Get the primary event class and compare notice counts separately."""
    if receipt.get("state") in {"error", "missing", "skipped"}:
        return receipt["state"]
    if receipt.get("state") == "unassigned":
        return "held_unassigned"
    if receipt.get("gate") == "exact_repeat":
        return "skipped_repeat"
    if listed_keys(receipt):
        return "listed"
    if closed_keys(receipt):
        return "closed"
    if receipt.get("changes"):
        return "changed"
    if receipt.get("notices"):
        return "notice"
    if any(check["state"] == "quiet_held" for check in receipt.get("notice_checks", [])):
        return "quiet_hold"
    return "unchanged"


def state_records(state):
    records = {}
    for file in sorted(state.glob("jobs/*/receipts/*.json")):
        row = read(file)
        records[row["event"]] = row
    # Failed inference never commits a job receipt. It still writes a trace.
    for file in sorted(state.glob("jobs/*/traces/*.jsonl")):
        for line in file.read_text(encoding="utf-8").splitlines():
            trace = json.loads(line)
            if trace["kind"] == "result":
                row = trace["data"]
                records.setdefault(row["event"], row)
    for file in sorted(state.glob("unassigned-slack/*.json")):
        row = read(file)
        records[row["id"]] = {"event": row["id"], "state": "unassigned", "at": row["at"], "notices": []}
    return records


def notice_results(state, records):
    """Read the persisted delivery outcomes written after the job receipt."""
    checks = defaultdict(list)
    for row in records.values():
        if row.get("state") in {"ok", "unassigned"}:
            checks[row.get("topic"), datetime.fromisoformat(row["at"])].append(row)
    events_by_job = defaultdict(list)
    for topic, at in sorted(checks, key=lambda key: key[1]):
        events_by_job[topic].append(at)
    job_messages = defaultdict(list)
    batch_messages = defaultdict(list)
    for file in sorted(state.glob("jobs/*/notice-results/*.json")):
        row = read(file)
        topic = file.parents[1].name
        at = datetime.fromisoformat(row["checked_at"])
        if "notice" in row:
            if row.get("batch_at"):
                batch_messages[at, row["batch_at"]].append(row["notice"])
            else:
                job_messages[topic, at].append(row["notice"])
        add_quiet_hold(row, topic, at, checks, events_by_job)
    for file in sorted(state.glob("jobs/*/notice-queue/*.json")):
        add_quiet_hold(read(file), file.parents[1].name, None, checks, events_by_job)
    for key, messages in job_messages.items():
        rows = checks.get(key) or [row for (_, at), group in checks.items() if at == key[1] for row in group]
        if rows:
            rows[-1].setdefault("notices", []).append(messages)
    for (at, _), messages in batch_messages.items():
        rows = [row for (_, time), group in checks.items() if time == at for row in group]
        if rows:
            rows[-1].setdefault("notices", []).append(messages)


def add_quiet_hold(result, topic, end, checks, events_by_job):
    # Temporary holds are copied from the queue to the final notice result.
    # The first successful check in that job during the hold recorded it.
    if "due_before_quiet_hours" not in result:
        return
    due = datetime.fromisoformat(result["due_before_quiet_hours"])
    release = datetime.fromisoformat(result["held_until"])
    for at in events_by_job[topic]:
        if due <= at < release and (end is None or at < end):
            checks[topic, at][0].setdefault("notice_checks", []).append({"state": "quiet_held"})
            break


def score(state, expected):
    records = state_records(state)
    notice_results(state, records)
    totals = Counter()
    print("event | expected | got | 판정")
    for entry in expected:
        event = entry["event"]
        row = records.get(event, {"state": "missing"})
        wanted = entry["class"], entry["notices"]
        got = outcome(row), len(row.get("notices", []))
        equal = got == wanted
        extra = wanted[0] in SILENT and not wanted[1] and (got[0] == "listed" or got[1] > 0)
        missed = (wanted[0] == "listed" and got[0] != "listed") or got[1] < wanted[1]
        totals.update(equal=equal, extra=extra, missed=missed)
        verdict = "일치" if equal else "불일치"
        print(f"{event} | {wanted[0]} ({wanted[1]}) | {got[0]} ({got[1]}) | {verdict}")
    print(f"일치 {totals['equal']}/{len(expected)} · 넘쳐 알림 {totals['extra']} · 놓침 {totals['missed']}")
    return totals


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("state", type=Path)
    score(parser.parse_args().state, read(EXPECTED))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
