"""Read T3 messages and record local cards. The first call establishes a cursor."""
import argparse
import json
import os
import re
import subprocess
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

from agent import Document, fingerprint
from redact import screen
from workspace import Fact, Packet, SONNET, add_fact, assess, utcnow

RELAY_HEADERS = ("[T3 Code", "Act as ", "A worker requested", "Resume ", "Continue ",
                 "Relayed from the operator", "Update from the operator", "From the operator session")
RULES = ("대회 조사, 후보 선택과 개발은 리드가 진행한다. "
         "본인 인증, 결제, 현장 참석, 위임하지 않은 공개 작업과 최종 제출은 운영자가 처리하거나 승인한다.")


def thread_messages(thread, limit):
    raw = subprocess.run(
        ["t3", "thread", "show", thread, "--json", "--messages", str(limit)],
        capture_output=True, text=True, check=True, timeout=25,
    )
    result = json.loads(raw.stdout)
    if result.get("error"):
        raise ValueError("T3 returned a read error.")
    return result["messages"]


def append(path, row):
    with path.open("a", encoding="utf-8") as log:
        log.write(json.dumps(row, ensure_ascii=False) + "\n")



def saved_sources(raw_report, index, counts):
    documents = {}
    for entry in index:
        if not re.search(entry["when"], raw_report, re.IGNORECASE):
            continue
        file = Path(entry["path"])
        if not file.is_file() or file.stat().st_size > 2_000_000:
            continue
        content = file.read_text(encoding="utf-8", errors="replace").splitlines()
        start = entry.get("start", 1) - 1
        last = entry.get("end", start + 160)
        excerpt = screen("\n".join(content[start:last]), counts)[:3700].strip()
        title = entry["title"]
        if excerpt:
            documents[entry["id"]] = Document(
                title=title,
                text=f"{title} · 저장 시각 {entry['as_of']}\n{excerpt}",
            )
    return documents


def log_trail(state, packet, result):
    at = packet.at
    topic = packet.topic
    if result["status"] == "error":
        return
    add_fact(state, topic, Fact(kind="notice", at=at, author="assistant",
                                text=f"T3에 표시된 작업자 원문:\n{packet.report.text[:1400]}"),
             key=f"t3-notice-{packet.id}")
    action = result.get("assessment", {}).get("action") or ""
    why = result.get("assessment", {}).get("reason") or result.get("gate", "")
    copied = screen(f"로컬 기록 {result['outcome']}: {action} {why}".strip(), Counter())
    add_fact(state, topic, Fact(kind="outcome", at=at, author="assistant", text=copied),
             key=f"local-disposition-{packet.id}")


def read_workspace(settings, output, model, include_current=False, limit=1000):
    output.mkdir(mode=0o700, parents=True, exist_ok=True)
    cursor_path = output / "cursor.json"
    cursors = json.loads(cursor_path.read_text()) if cursor_path.exists() else {}
    state = output / "state"
    received = utcnow()
    date = received.astimezone(timezone(timedelta(hours=9))).date()
    logfile = output / f"{date}.jsonl"
    failures = 0
    for thread in settings["threads"]:
        topic, thread_id = thread["topic"], thread["thread"]
        try:
            rows = thread_messages(thread_id, limit)
        except (OSError, ValueError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
            append(logfile, {"kind": "intake_error", "topic": topic, "type": type(error).__name__})
            failures += 1
            continue
        known = set(cursors.get(thread_id, []))
        bootstrapping = thread_id not in cursors and not include_current
        encountered = Counter()
        receipts = []
        for item in rows:
            body = item.get("text") or ""
            key = fingerprint([item.get("runId"), item.get("role"), body])
            encountered[key] += 1
            identity = f"{key}-{encountered[key]}"
            receipts.append(identity)
            if bootstrapping or identity in known:
                continue
            if not body.strip() or body.startswith(RELAY_HEADERS):
                continue
            counts = Counter()
            originals = saved_sources(body, thread.get("sources", []), counts)
            for alias in settings.get("private_aliases", []):
                body, occurrences = re.subn(re.escape(alias), "[operator]", body, flags=re.I)
                if occurrences:
                    counts["operator_alias"] += occurrences
            body = screen(body, counts).strip()
            if not body:
                continue
            # The CLI exposes run IDs and message order, with no per-message timestamps.
            # Process in source order and record the first observation time explicitly.
            if item["role"] == "user":
                append(logfile, {"kind": "operator_input", "topic": topic, "observed_at": received.isoformat(),
                                 "id": identity, "text": body, "redactions": counts})
                add_fact(state, topic, Fact(kind="input", at=received, author="unverified",
                                            text=f"T3 사용자 역할 메시지. 전달 권한 미검증.\n{body[:1800]}"),
                         key=f"t3-input-{identity}")
                continue
            if item["role"] != "assistant":
                continue
            packet = Packet(
                id=fingerprint([thread_id, identity])[:32], topic=topic, at=received,
                report={"title": "작업자 보고", "text": body[:4400]},
                rules={"title": "위임 내용", "text": thread.get("rules", RULES)},
                sources=originals, relay=thread.get("relay", "review"),
            )
            result = assess(state, packet, model, trace=False)
            append(logfile, {"kind": "judgment", "topic": topic, "observed_at": received.isoformat(),
                             "id": identity, "redactions": counts, "result": result})
            if result["status"] == "error":
                failures += 1
                receipts.pop()
            else:
                log_trail(state, packet, result)
        if len(rows) >= limit:
            append(logfile, {"kind": "read_limit", "topic": topic, "rows": len(rows)})
        append(logfile, {"kind": "intake", "topic": topic, "observed_at": received.isoformat(),
                         "rows": len(rows), "baseline_only": bootstrapping,
                         "new": len(set(receipts)-known)})
        cursors[thread_id] = list(dict.fromkeys([*cursors.get(thread_id, []), *receipts]))[-2500:]
        temporary = cursor_path.with_suffix(".tmp")
        temporary.write_text(json.dumps(cursors, ensure_ascii=False) + "\n")
        temporary.replace(cursor_path)
    return logfile, failures


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("settings", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--model", default=os.getenv("MODEL", SONNET))
    parser.add_argument("--include-current", action="store_true")
    parser.add_argument("--limit", type=int, default=1000)
    args = parser.parse_args()
    path, failures = read_workspace(json.loads(args.settings.read_text()), args.output, args.model,
                                    include_current=args.include_current, limit=args.limit)
    print(path)
    return bool(failures)


if __name__ == "__main__":
    raise SystemExit(main())
