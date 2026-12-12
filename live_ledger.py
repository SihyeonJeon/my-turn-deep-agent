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
from notice_policy import drain, register, review_standing, timing_value
from task_ledger import HAIKU, Incoming, SONNET, list_jobs, load, locked, run_event, save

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
        defaults=snapshot.get("defaults",{}).get(topic,[])
        expired=snapshot.get("expired",{}).get(topic,[])
        if not (tasks or defaults or expired):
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
            if review:=item.get("assessment"):
                for label,value,citation in (
                    ("멈추는 일",review["consequence"],review["evidence"]),
                    ("언제까지",review["by_when"],review["deadline_evidence"]),
                    ("작업자 진행안",review["worker_default"],review["default_evidence"]),
                ):
                    lines.append(f"  - {label} · {value} · “{citation['quote']}”" if citation else f"  - {label} · 자료 없음")
            else:
                lines.append(f"  “{item['source']['quote']}”")
        if defaults:
            lines.extend(["","**말 없으면 이렇게 갑니다**",""])
            for row in defaults:
                lines.append(f"- {row['worker_default']} · {row['effective'] or '시각 미정'}")
        if expired:
            lines.extend(["",f"기한 지남 {len(expired)}건 · "+", ".join(expired)])
        lines.append("")
    if not found:
        lines.append("남은 일 0건")
    return "\n".join(lines)+"\n"


def write_standing(output,state,stamp,timing,config,reviewed=None):
    snapshot=reviewed or {"at":stamp.isoformat(),"jobs":list_jobs(state)}
    snapshot["timing"]=timing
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
        result=run_event(state,event,model,timing="wait",bootstrap=True,buffered=True)
        append(daily,{"kind":"bootstrap_event","topic":thread["topic"],"input_kind":event.kind,
                      "result":result})
        failures+=result["state"]=="error"
    return len(seeds),failures


def run(config,output,timing,model,include_current=False,limit=1000,seed_open=False,owner_events=(),owner_activity=None,daily_review=False,review_model=HAIKU):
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
        if owner_activity and thread["topic"] in owner_activity:
            job=state/"jobs"/thread["topic"]
            with locked(job):
                path=job/"owner-activity.json"
                supplied=[datetime.fromisoformat(value) for value in owner_activity[thread["topic"]]]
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
            result=run_event(state,event,model,timing="wait",buffered=True)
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
                result=run_event(state,event,model,timing="wait",buffered=True)
                append(daily,{"kind":"transition","event_kind":event.kind,"topic":event.topic,
                              "observed_at":stamp.isoformat(),"result":result})
                if result["state"]=="error":
                    errors+=1
                    continue
                register(state,event,result)
                count+=1
            committed.append(identity)
        tick_at=datetime.now(KST)
        tick=Incoming(id=f"tick-{tick_at:%Y%m%d-%H%M%S%f}",topic=thread["topic"],at=tick_at,kind="tick",text="")
        result=run_event(state,tick,model,timing="wait",buffered=True)
        for verdict in drain(state,thread["topic"],tick_at,timing,review_model):
            append(daily,{"kind":"notice_check","topic":thread["topic"],"result":verdict})
            errors+=verdict["state"]=="review_error"
        append(daily,{"kind":"tick","topic":thread["topic"],"result":result})
        append(daily,{"kind":"intake","topic":thread["topic"],"read":len(rows),"processed":count,
                      "cursor_only":baseline,"read_limit_hit":len(rows)>=limit})
        old[tid]=list(dict.fromkeys([*old.get(tid,[]),*committed]))[-2500:]
        save(cursor,old)
    reviewed=review_standing(state,datetime.now(KST),review_model) if daily_review and not errors else None
    if reviewed:
        errors+=sum(bool(r["error"]) for r in reviewed["reviews"].values())
    if not daily_review or reviewed:
        write_standing(output,state,stamp,timing,config,reviewed)
    print(daily)
    return bool(errors)


def main():
    os.umask(0o077)
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config",type=Path)
    parser.add_argument("output",type=Path)
    parser.add_argument("--timing",type=timing_value,default="30")
    parser.add_argument("--daily-review",action="store_true")
    parser.add_argument("--model",default=os.getenv("MODEL",SONNET))
    parser.add_argument("--include-current",action="store_true")
    parser.add_argument("--seed-open",action="store_true")
    parser.add_argument("--owner-events",type=Path)
    parser.add_argument("--owner-activity",type=Path)
    parser.add_argument("--review-model",default=HAIKU)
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
