"""Queue, check, and record notices from the local task ledger."""
import re
from datetime import datetime, timedelta
from pathlib import Path

from agent import fingerprint
from run import write_record
from task_ledger import Incoming, KST, OPEN, items, load, locked, render_notice, save


def timing_value(value):
    if re.fullmatch(r"[0-9]{1,4}", value):
        return str(int(value))
    if re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", value):
        return value
    raise ValueError("Use a number of minutes or a KST clock time (HH:MM).")


def schedule_for(item, timing):
    start = datetime.fromisoformat(item["updated"])
    if ":" in timing:
        hour, minute = map(int, timing.split(":"))
        local = start.astimezone(KST)
        due = local.replace(hour=hour, minute=minute, second=0, microsecond=0)
        return (due if due>=local else due+timedelta(days=1)), False
    end = start+timedelta(minutes=int(timing))
    limit = datetime.fromisoformat(item["deadline"]) if item.get("deadline") else None
    return (start, True) if limit and start<=limit<=end else (end, False)


def history(path, at):
    events = [Incoming.model_validate(load(file)) for file in sorted((path/"events").glob("*.json"))]
    return [event for event in events if event.at<=at]


def register(root, event, result):
    """Create idempotent queue entries from committed live item revisions."""
    if result["state"]!="ok" or event.kind in {"tick","reference","operator","snapshot"}:
        return
    path=root/"jobs"/event.topic
    with locked(path):
        for item in result["changes"]:
            if item["status"] in OPEN and item["source"]["event"]==event.id:
                revision=fingerprint([item["key"],item["updated"],event.id])[:24]
                entry=path/"notice-queue"/f"{revision}.json"
                if not entry.is_file() and not (path/"notice-results"/entry.name).is_file():
                    save(entry,{"key":item["key"],"updated":item["updated"]})


def drain(root, topic, at, timing, model, *, tapes=None, offline=False):
    """Review due revisions using the reports and verified replies available at the tick."""
    from digest_review import review_digest
    path=root/"jobs"/topic
    sent=[]
    with locked(path):
        current=items(path)
        events=history(path,at)
        verified_activity={e.at for e in events if e.kind=="operator"}
        verified_activity.update(datetime.fromisoformat(value) for value in load(path/"owner-activity.json",[]))
        label=next((e.job_label for e in reversed(events) if e.job_label),topic)
        for entry in sorted((path/"notice-queue").glob("*.json")):
            done=path/"notice-results"/entry.name
            if done.is_file():
                entry.unlink()
                continue
            row=load(entry)
            item=current.get(row["key"])
            verdict={"key":row["key"],"checked_at":at.isoformat()}
            if item is None or item["status"] not in OPEN or item["updated"]!=row["updated"]:
                verdict["state"]="settled_or_revised"
            else:
                due,override=schedule_for(item,timing)
                if due>at:
                    continue
                start=datetime.fromisoformat(item["updated"])
                deadline=datetime.fromisoformat(item["deadline"]) if item.get("deadline") else None
                if deadline and deadline<at:
                    verdict["state"]="expired"
                elif not override and any(start<=time<=due for time in verified_activity):
                    verdict["state"]="owner_active"
                else:
                    tape=load(tapes/entry.name) if tapes else None
                    if offline and not tape:
                        sent.append({**verdict,"state":"review_error","error":"MissingReviewRecording"})
                        continue
                    trace=path/"notice-traces"/entry.with_suffix(".jsonl").name
                    trace.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
                    with trace.open("a",encoding="utf-8") as stream:
                        review=review_digest(path/"notice-evidence"/entry.stem,entry.stem,label,at,
                                             {item["key"]:item},events,model,
                                             lambda kind,data:write_record(stream,kind,data),recording=tape)
                    verdict.update(trace=str(trace),review=review,deadline_override=override)
                    if review["error"]:
                        verdict["state"]="review_error"
                        sent.append(verdict)
                        continue
                    assessment=review["assessments"].get(item["key"],{})
                    verdict["state"]=assessment.get("state","unclear")
                    if verdict["state"]=="required":
                        tick=Incoming(id="notice-"+entry.stem,topic=topic,at=at,kind="tick",text="")
                        draft=render_notice(item,"near" if override else "new",tick)
                        proof=assessment["evidence"]["quote"]
                        draft["text"]+=f"\n멈추는 일 · {assessment['consequence']}\n“{proof}”"
                        verdict["notice"]=draft
            save(done,verdict)
            entry.unlink()
            sent.append(verdict)
    return sent


def review_standing(root, at, model):
    """Evaluate all open items for the daily list and retain the evidence receipts."""
    from digest_review import review_digest
    required = {}
    defaults = {}
    expired = {}
    judgments = {}
    shared = {}
    for path in sorted((root/"jobs").glob("*")):
        with locked(path):
            current=items(path)
            events=history(path,at)
            topic=path.name
            expired[topic]=[i["title"] for i in current.values() if i["status"]=="expired"]
            waiting={k:v for k,v in current.items() if v["status"] in OPEN}
            label=next((e.job_label for e in reversed(events) if e.job_label),topic)
            directory=path/"daily-review"/at.astimezone(KST).date().isoformat()
            directory.mkdir(mode=0o700,parents=True,exist_ok=True)
            with (directory/"trace.jsonl").open("a",encoding="utf-8") as trace:
                result=review_digest(directory/"files",directory.name,label,at,waiting,events,model,
                                     lambda kind,data:write_record(trace,kind,data))
            judgments[topic]=result
            required[topic]=[]
            defaults[topic]=[]
            for key,assessment in result["assessments"].items():
                item=waiting[key]
                state=assessment["state"]
                if state=="required":
                    row={**item,"assessment":assessment}
                    required[topic].append(row)
                    subject=re.sub(r"[^\w]+","",assessment["shared_subject"].casefold())
                    if subject:
                        shared.setdefault(subject,[]).append((topic,row))
                elif state=="default":
                    defaults[topic].append(assessment)
                elif state=="expired":
                    expired[topic].append(item["title"])
    for group in shared.values():
        if len({topic for topic,_ in group})<2:
            continue
        first=min(group,key=lambda pair:datetime.fromisoformat(pair[1]["since"]))
        for topic,item in group:
            if (topic,item)!=first:
                required[topic].remove(item)
    return {"at":at.isoformat(),"jobs":required,"defaults":defaults,"expired":expired,"reviews":judgments}
