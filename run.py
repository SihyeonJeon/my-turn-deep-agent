"""Run the agent, review local drafts, and replay recorded judgments."""
import argparse
import json
import os
import sys
import time
import uuid
from datetime import datetime
from pathlib import Path

import journal
from agent import Event, Tape, card, judge, make_model, profile, usage
from redact import assert_clean


def write_record(log, kind, data):
    log.write(json.dumps({"at": time.time(), "kind": kind, "data": data},
                         ensure_ascii=False, default=str) + "\n")
    log.flush()


def run_event(event, root, model_id=None, tape=None, trace=False):
    run_id = uuid.uuid4().hex
    directory = root / "traces"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = directory / f"{run_id}.jsonl"
    frames = []
    started = time.monotonic()
    result = {"event": event.id, "run_id": run_id, "trace": str(path)}
    with path.open("x", encoding="utf-8") as log:
        def emit(kind, data):
            if kind == "model_output":
                frames.append(data)
            write_record(log, kind, data)

        try:
            packet = event.model_dump(mode="json")
            assert_clean(packet)
            emit("event", packet)
            if tape is not None:
                if event.id != tape["event"]:
                    raise ValueError("이벤트와 녹화의 ID가 다릅니다.")
                model_id = tape["model"]
                model = Tape(frames=tape["frames"])
            else:
                model = make_model(model_id)
            emit("configuration", {"model": model_id, "recorded": tape is not None, "langsmith": trace})
            decision = judge(event, model, emit, trace=trace and tape is None)
            if tape is not None and (model.index != len(model.frames)
                                     or decision.model_dump(mode="json") != tape["judgment"]):
                raise ValueError("녹화와 현재 결과가 다릅니다.")
            proposal = card(event, decision)
            assert_clean(proposal)
            status = journal.save(root, run_id, proposal)
            result.update(card=proposal, status=status)
            emit("judgment", decision.model_dump(mode="json"))
        except Exception as error:
            failures = {"error": type(error).__name__}
            if (code := getattr(error, "status_code", None)) is not None:
                failures["http_status"] = code
            if isinstance(error, ValueError) and type(error) is ValueError:
                failures["detail"] = str(error)
            result.update(status="error", **failures)
            emit("error", failures)
        result.update(model=model_id, usage=usage(frames, model_id),
                      seconds=round(time.monotonic() - started, 3))
        emit("result", result)
    return result


def event_file(path):
    return Event.model_validate_json(path.read_text(encoding="utf-8"))


def show(result):
    if result["status"] == "error":
        print(json.dumps(result, ensure_ascii=False))
        return
    card = result["card"]
    heading = {"now": "지금 할 일", "digest": "모아보기 예정", "silent": "알림 생략",
               "settle": "작업자 회신 검토", "approval": "승인 요청"}[card["outcome"]]
    print(f"\n{heading} · {card['event']}")
    if card["action"]:
        print(card["action"])
    fields = []
    if card["account"]:
        fields.append(card["account"])
    if card["minutes"]:
        fields.append(f"약 {card['minutes']}분")
    if card["deadline"]:
        fields.append(f"기한 {card['deadline']}")
    if fields:
        print(" · ".join(fields))
    if card.get("digest_at"):
        print(f"모아보기 {card['digest_at']}")
    print(card["reason"])
    for item in card["evidence"]:
        print(f"  {item['title']}  “{item['quote']}”")
    if card["worker_draft"]:
        print(f"\n{card['worker_draft']}\n검토 번호 {result['run_id']}")
    print(f"기록 {result['trace']}")


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, default=Path("runs"))
    commands = parser.add_subparsers(dest="mode", required=True)
    for mode in ("recorded", "live", "events"):
        command = commands.add_parser(mode)
        command.add_argument("input", type=Path)
        command.add_argument("--tapes", type=Path, default=Path("tapes"))
        command.add_argument("--model", default=os.getenv("MODEL"))
        command.add_argument("--rules", type=Path)
        command.add_argument("--contact", choices=("immediate", "digest"))
        command.add_argument("--clear-history", action="store_true")
        command.add_argument("--json", action="store_true")
        command.add_argument("--trace", action=argparse.BooleanOptionalAction, default=None)
    review = commands.add_parser("review")
    review.add_argument("run_id")
    review.add_argument("answer", choices=("approve", "reject"))
    listing = commands.add_parser("list")
    listing.add_argument("kind", choices=("pending", "digest", "reviews", "outbox"))
    listing.add_argument("--through", type=datetime.fromisoformat)
    args = parser.parse_args()
    if args.mode == "review":
        try:
            result = journal.review(args.state, args.run_id, args.answer == "approve")
        except ValueError as error:
            parser.error(str(error))
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    if args.mode == "list":
        if args.through and args.through.utcoffset() is None:
            parser.error("--through에 시간대를 입력하세요.")
        print(json.dumps(journal.entries(args.state, args.kind, args.through),
                         ensure_ascii=False, indent=2))
        return 0
    if args.mode == "live" and not args.model:
        parser.error("live에는 --model 또는 MODEL이 필요합니다.")
    trace_ready = bool(args.mode != "recorded" and args.model and os.getenv("LANGSMITH_API_KEY"))
    if args.trace and not trace_ready:
        parser.error("--trace에는 라이브 모델과 LANGSMITH_API_KEY가 필요합니다.")
    trace = trace_ready if args.trace is None else args.trace
    paths = sorted(args.input.glob("*.json")) if args.mode == "events" and args.input.is_dir() else [args.input]
    if not paths:
        parser.error("이벤트 파일을 찾을 수 없습니다.")
    failed = False
    for path in paths:
        try:
            event = profile(event_file(path), args.rules, args.contact, args.clear_history)
            recorded = args.mode == "recorded" or not args.model
            tape = None
            if recorded:
                tape = json.loads((args.tapes / f"{path.stem}.json").read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            print(f"이벤트나 녹화 파일을 열 수 없습니다. {path.name} · {type(error).__name__}",
                  file=sys.stderr)
            failed = True
            continue
        result = run_event(event, args.state, args.model, tape, trace=trace)
        if args.json:
            print(json.dumps(result, ensure_ascii=False))
        else:
            show(result)
        failed |= result["status"] == "error"
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
