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
        kind="operator" if role=="user" else "worker",
        text=screen(raw,counts)[:4400],source="T3 사용자 입력" if role=="user" else "T3 작업자 보고",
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


def run(config,output,timing,model,include_current=False,limit=1000):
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
    parser.add_argument("--timing",choices=["immediate","digest","wait"],default="wait")
    parser.add_argument("--model",default=os.getenv("MODEL",SONNET))
    parser.add_argument("--include-current",action="store_true")
    parser.add_argument("--limit",type=int,default=1000)
    args=parser.parse_args()
    return run(json.loads(args.config.read_text()),args.output,args.timing,args.model,
               include_current=args.include_current,limit=args.limit)


if __name__=="__main__":
    raise SystemExit(main())
