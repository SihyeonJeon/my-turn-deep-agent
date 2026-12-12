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
from redact import screen
from task_ledger import Incoming, SONNET, list_jobs, run_event, save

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


def standing_text(snapshot, labels):
    lines=[f"# {snapshot['at'][:10]} · 남은 일", ""]
    found=False
    for topic, tasks in snapshot["jobs"].items():
        if not tasks:
            continue
        found=True
        lines.extend([f"## {labels.get(topic,topic)}", ""])
        for item in sorted(tasks,key=lambda x:(not x["ready"], x["deadline"] or "9999", x["since"])):
            phase="" if item["ready"] else "준비 중 · "
            due_time=datetime.fromisoformat(item["deadline"]).astimezone(KST) if item["deadline"] else None
            due=f" · {due_time:%m/%d %H:%M} KST" if due_time else ""
            lines.append(f"- **{phase}{item['title']}**{due}")
            if item["action"]!=item["title"]:
                lines.append(f"  {item['action']}")
            lines.append(f"  “{item['source']['quote']}”")
        lines.append("")
    if not found:
        lines.append("남은 일 0건")
    return "\n".join(lines)+"\n"


def write_standing(output,state,stamp,timing,config):
    snapshot={"at":stamp.isoformat(),"timing":timing,"jobs":list_jobs(state)}
    save(output/"standing-list.json",snapshot)
    save(output/f"standing-list-{stamp.date()}.json",snapshot)
    labels={t["topic"]:t["label"] for t in config["threads"] if "label" in t}
    text=standing_text(snapshot,labels)
    (output/"standing-list.md").write_text(text,encoding="utf-8")
    return snapshot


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


def seed_topic(thread,rows,config,state,stamp,timing,model,daily,from_tail):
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
        result=run_event(state,event,model,timing=timing,bootstrap=True)
        append(daily,{"kind":"bootstrap_event","topic":thread["topic"],"input_kind":event.kind,
                      "result":result})
        failures+=result["state"]=="error"
    return len(seeds),failures


def run(config,output,timing,model,include_current=False,limit=1000,seed_open=False,owner_events=()):
    output.mkdir(mode=0o700,parents=True,exist_ok=True)
    cursor=output/"ledger-cursor.json"
    old=json.loads(cursor.read_text()) if cursor.is_file() else {}
    state=output/"ledger-state"
    stamp=datetime.now(KST)
    daily=output/f"ledger-{stamp.date()}.jsonl"
    errors=0
    for thread in config["threads"]:
        tid=thread["thread"]
        try:
            rows=thread_messages(tid,limit)
        except (ValueError,OSError,subprocess.SubprocessError) as error:
            append(daily,{"kind":"intake_error","topic":thread["topic"],"error":type(error).__name__})
            errors+=1
            continue
        seen=set(old.get(tid,[]))
        versions=Counter()
        committed=[]
        count=0
        baseline=tid not in old and not include_current
        if baseline or seed_open:
            seeded, failures=seed_topic(thread,rows,config,state,stamp,timing,model,daily,
                                        from_tail=baseline)
            errors+=failures
            if failures and baseline:
                continue
        else:
            seeded=0
        verified=sorted((e for e in owner_events if e.topic==thread["topic"]),key=lambda e:e.at)
        for original in verified:
            if original.kind!="operator":
                raise ValueError("Verified owner input must have kind=operator.")
            event=original.model_copy(update={
                "at":max(original.at,stamp),
                "job_label":thread.get("label",""),
                "text":f"기록된 답변의 시각: {original.at.isoformat()}\n"+original.text[:4200],
            })
            result=run_event(state,event,model,timing=timing)
            append(daily,{"kind":"verified_operator_event","topic":thread["topic"],
                          "original_at":original.at.isoformat(),"result":result})
            errors+=result["state"]=="error"
        for item in rows:
            key=fingerprint([item.get("runId"),item.get("role"),item.get("text")])
            versions[key]+=1
            identity=f"{key}-{versions[key]}"
            if baseline or identity in seen:
                committed.append(identity)
                continue
            event=make_event(config,thread,item,identity,stamp+timedelta(microseconds=count))
            if event:
                result=run_event(state,event,model,timing=timing)
                append(daily,{"kind":"transition","event_kind":event.kind,"topic":event.topic,
                              "observed_at":stamp.isoformat(),"result":result})
                if result["state"]=="error":
                    errors+=1
                    continue
                count+=1
            committed.append(identity)
        tick=Incoming(id=f"tick-{stamp:%Y%m%d-%H%M}",topic=thread["topic"],at=stamp+timedelta(microseconds=count),kind="tick",text="")
        result=run_event(state,tick,model,timing=timing)
        append(daily,{"kind":"tick","topic":thread["topic"],"result":result})
        append(daily,{"kind":"intake","topic":thread["topic"],"read":len(rows),"processed":count,
                      "cursor_only":baseline,"read_limit_hit":len(rows)>=limit})
        old[tid]=list(dict.fromkeys([*old.get(tid,[]),*committed]))[-2500:]
        save(cursor,old)
    write_standing(output,state,stamp,timing,config)
    print(daily)
    return bool(errors)


def main():
    os.umask(0o077)
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config",type=Path)
    parser.add_argument("output",type=Path)
    parser.add_argument("--timing",choices=["immediate","digest","wait"],default="digest")
    parser.add_argument("--model",default=os.getenv("MODEL",SONNET))
    parser.add_argument("--include-current",action="store_true")
    parser.add_argument("--seed-open",action="store_true")
    parser.add_argument("--owner-events",type=Path)
    parser.add_argument("--limit",type=int,default=1000)
    args=parser.parse_args()
    verified=[]
    if args.owner_events:
        verified=[Incoming.model_validate(row).checked() for row in json.loads(args.owner_events.read_text())]
    return run(json.loads(args.config.read_text()),args.output,args.timing,args.model,
               include_current=args.include_current,limit=args.limit,seed_open=args.seed_open,
               owner_events=verified)


if __name__=="__main__":
    raise SystemExit(main())
