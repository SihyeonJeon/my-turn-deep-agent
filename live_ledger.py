"""Read T3 and refresh the local standing task list."""
import argparse
import json
import os
import re
import subprocess
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

from agent import fingerprint
from live_dogfood import RELAY_HEADERS, RULES, append, saved_sources, thread_messages
from ledger_view import standing_text
from redact import screen
from notice_policy import delivery_messages, drain, job_notices, register, timing_value
from preferences import DEFAULT_FILE, read_preferences
from task_ledger import HAIKU, Incoming, list_jobs, load, locked, run_event, save

KST=timezone(timedelta(hours=9))


def make_event(settings,thread,item,identity,now):
    raw=item.get("text") or ""
    role=item.get("role")
    if not raw.strip() or raw.startswith(RELAY_HEADERS) or role not in {"user","assistant"}:
        return None
    counts=Counter()
    sources=saved_sources(raw,thread.get("sources",[]),counts)
    for alias in settings.get("private_aliases",[]):
        raw,n=re.subn(re.escape(alias),"[operator]",raw,flags=re.I)
        counts["alias"]+=n
    return Incoming(
        id=fingerprint([thread["thread"],identity])[:32],topic=thread["topic"],at=now,
        kind="reference" if role=="user" else "worker",
        job_label=thread.get("label",""),
        text=screen(raw,counts)[:4400],source="작성자가 미확인된 T3 입력" if role=="user" else "T3 작업자 보고",
        rules=thread.get("rules",RULES),sources=sources,
    )


def write_standing(output,state,stamp,timing,config):
    unread=[load(path) for path in sorted((state/"jobs").glob("*/unread/*.json"))]
    snapshot={"at":stamp.isoformat(),"jobs":list_jobs(state),"unread":unread}
    snapshot["timing"]=timing
    save(output/"standing-list.json",snapshot)
    save(output/f"standing-list-{stamp.date()}.json",snapshot)
    labels={t["topic"]:t["label"] for t in config["threads"] if "label" in t}
    text=standing_text(snapshot,labels)
    (output/"standing-list.md").write_text(text,encoding="utf-8")
    return snapshot


def record_read_result(state,event,result):
    """Retain a failed report independently of the committed task ledger."""
    job=state/"jobs"/event.topic
    with locked(job):
        receipt=job/"unread"/f"{event.id}.json"
        if result["state"]=="error":
            save(receipt,{**result,"kind":event.kind})
        else:
            receipt.unlink(missing_ok=True)


def read_event(state,event,model,*,bootstrap=False,cascade=False):
    try:
        result=run_event(state,event,model,timing="wait",bootstrap=bootstrap,buffered=True,cascade=cascade)
    except ValueError as error:
        # An input rejected before run_event opens its trace is still retryable.
        # Keep the event address only. The source body failed validation.
        result={"event":event.id,"topic":event.topic,"at":event.at.isoformat(),"state":"error",
                "error":type(error).__name__,"detail":"Input rejected before judgment.",
                "usage":{},"notices":[]}
    record_read_result(state,event,result)
    return result


def snapshot_event(thread,stamp,aliases):
    entries=thread.get("bootstrap_sources",[])
    if not entries:
        return None
    counts=Counter()
    captured=saved_sources("snapshot",entries,counts)
    if not captured:
        return None
    excerpt="\n\n".join(doc.text for doc in captured.values())
    for alias in aliases:
        excerpt=re.sub(re.escape(alias),"[operator]",excerpt,flags=re.I)
    excerpt=screen(excerpt,counts)[:4100]
    return Incoming(
        id="seed-"+fingerprint([thread["topic"],excerpt])[:28],topic=thread["topic"],
        at=stamp,kind="snapshot",source="기존 업무 기록",job_label=thread.get("label",""),
        text="초기 목록 작성용 현재 업무 기록입니다. 선택 사항은 준비 중으로 두세요.\n"+excerpt,
        rules=thread.get("rules",RULES),
    )


def seed_topic(thread,rows,config,state,stamp,timing,model,daily,from_tail,*,cascade=False):
    snapshot=snapshot_event(thread,stamp,config.get("private_aliases",[]))
    if snapshot:
        seeds=[snapshot]
    elif from_tail:
        # The T3 CLI provides row order but no per-message times.
        tail=rows[-thread.get("bootstrap_tail",12):]
        seeds=[event for n,row in enumerate(tail) if (event:=make_event(
            config,thread,row,f"bootstrap-{fingerprint(row)}-{n}",stamp+timedelta(microseconds=n)
        )) is not None]
    else:
        seeds=[]
    failures=0
    for event in seeds:
        result=read_event(state,event,model,bootstrap=True,cascade=cascade)
        append(daily,{"kind":"bootstrap_event","topic":thread["topic"],"input_kind":event.kind,
                      "result":result})
        failures+=result["state"]=="error"
    return len(seeds),failures


def run(config,output,timing,model,include_current=False,limit=1000,seed_open=False,owner_events=(),owner_activity=None,
        quiet_hours=None, deliver_at=(), cascade=False):
    output.mkdir(mode=0o700,parents=True,exist_ok=True)
    cursor=output/"ledger-cursor.json"
    old=json.loads(cursor.read_text()) if cursor.is_file() else {}
    state=output/"ledger-state"
    stamp=datetime.now(KST)
    daily=output/f"ledger-{stamp.date()}.jsonl"
    errors=0
    checked_topics = []
    for thread in config["threads"]:
        tid=thread["thread"]
        try:
            rows=thread_messages(tid,limit)
        except (ValueError,OSError,subprocess.SubprocessError) as error:
            append(daily,{"kind":"intake_error","topic":thread["topic"],"error":type(error).__name__})
            errors+=1
            continue
        verified=sorted((e for e in owner_events if e.topic==thread["topic"]),key=lambda e:e.at)
        supplied=[datetime.fromisoformat(value) for value in (owner_activity or {}).get(thread["topic"],[])]
        supplied.extend(event.at for event in verified)
        if supplied:
            job=state/"jobs"/thread["topic"]
            with locked(job):
                path=job/"owner-activity.json"
                if any(t.utcoffset() is None for t in supplied):
                    raise ValueError("Verified activity needs a time zone.")
                prior=[datetime.fromisoformat(value) for value in load(path,[])]
                save(path,[t.isoformat() for t in sorted(set(prior+supplied)) if t<=stamp])
        seen=set(old.get(tid,[]))
        versions=Counter()
        committed=[]
        count=0
        baseline=tid not in old and not include_current
        if baseline or seed_open:
            seeded, failures=seed_topic(thread,rows,config,state,stamp,timing,model,daily,
                                        from_tail=baseline,cascade=cascade)
            if failures and baseline:
                continue
        else:
            seeded=0
        for original in verified:
            if original.kind!="operator":
                raise ValueError("Verified owner input must have kind=operator.")
            event=original.model_copy(update={
                "at":max(original.at,stamp),
                "job_label":thread.get("label",""),
                "text":f"기록된 답변의 시각: {original.at.isoformat()}\n"+original.text[:4200],
            })
            result=read_event(state,event,model,cascade=cascade)
            append(daily,{"kind":"verified_operator_event","topic":thread["topic"],
                          "original_at":original.at.isoformat(),"result":result})
        for item in rows:
            key=fingerprint([item.get("runId"),item.get("role"),item.get("text")])
            versions[key]+=1
            identity=f"{key}-{versions[key]}"
            if baseline or identity in seen:
                committed.append(identity)
                continue
            event=make_event(config,thread,item,identity,stamp+timedelta(microseconds=count))
            if event:
                result=read_event(state,event,model,cascade=cascade)
                append(daily,{"kind":"transition","event_kind":event.kind,"topic":event.topic,
                              "observed_at":stamp.isoformat(),"result":result})
                if result["state"]=="error":
                    continue
                register(state,event,result)
                count+=1
            committed.append(identity)
        tick_at=datetime.now(KST)
        tick=Incoming(id=f"tick-{tick_at:%Y%m%d-%H%M%S%f}",topic=thread["topic"],at=tick_at,kind="tick",text="")
        result=run_event(state,tick,model,timing="wait",buffered=True)
        if not deliver_at:
            checks=drain(state,thread["topic"],tick_at,timing,quiet_hours)
            for verdict in checks:
                append(daily,{"kind":"notice_check","topic":thread["topic"],"result":verdict})
            for notice in job_notices(thread["topic"],thread.get("label"),tick_at,checks):
                append(daily,{"kind":"job_notice","topic":thread["topic"],"result":{"notice":notice}})
        checked_topics.append(thread["topic"])
        append(daily,{"kind":"tick","topic":thread["topic"],"result":result})
        append(daily,{"kind":"intake","topic":thread["topic"],"read":len(rows),"processed":count,
                      "cursor_only":baseline,"read_limit_hit":len(rows)>=limit})
        old[tid]=list(dict.fromkeys([*old.get(tid,[]),*committed]))[-2500:]
        save(cursor,old)
    snapshot = write_standing(output,state,stamp,timing,config)
    if deliver_at:
        checked_at = datetime.now(KST)
        labels = {thread["topic"]: thread.get("label") or thread["topic"] for thread in config["threads"]}
        checks = {}
        for topic in checked_topics:
            checks[topic] = drain(state, topic, checked_at, timing, quiet_hours, deliver_at)
            for verdict in checks[topic]:
                append(daily, {"kind": "notice_check", "topic": topic, "result": verdict})
        for message in delivery_messages(checks, {**snapshot, "at": checked_at.isoformat()}, labels,
                                         unassigned=sum(1 for _ in (state/"unassigned-slack").glob("*.json"))):
            append(daily, {"kind": "delivery_message", "result": {"notice": message}})
    print(daily)
    return bool(errors)


def main():
    os.umask(0o077)
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config",type=Path)
    parser.add_argument("output",type=Path)
    parser.add_argument("--timing",type=timing_value)
    parser.add_argument("--preferences",type=Path,default=DEFAULT_FILE)
    parser.add_argument("--model",default=os.getenv("MODEL"))
    parser.add_argument("--include-current",action="store_true")
    parser.add_argument("--seed-open",action="store_true")
    parser.add_argument("--owner-events",type=Path)
    parser.add_argument("--owner-activity",type=Path)
    parser.add_argument("--limit",type=int,default=1000)
    args=parser.parse_args()
    verified=[]
    if args.owner_events:
        verified=[Incoming.model_validate(row).checked() for row in json.loads(args.owner_events.read_text())]
        if any(row.kind!="operator" for row in verified):
            parser.error("Verified owner input must have kind=operator.")
    activity=json.loads(args.owner_activity.read_text()) if args.owner_activity else None
    preferences=read_preferences(args.preferences)
    timing=args.timing if args.timing is not None else str(preferences.wait_minutes)
    return run(json.loads(args.config.read_text()),args.output,timing,args.model or HAIKU,
               include_current=args.include_current,limit=args.limit,seed_open=args.seed_open,
               owner_events=verified,owner_activity=activity,quiet_hours=preferences.quiet_hours,
               deliver_at=preferences.active_delivery_times,cascade=args.model is None)


if __name__=="__main__":
    raise SystemExit(main())
