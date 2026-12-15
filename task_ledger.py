"""Competition task ledger with Deep Agents evidence lookup."""
import argparse
import fcntl
import json
import os
import re
import sys
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Literal, get_args

from deepagents import create_deep_agent
from deepagents.backends import FilesystemBackend
from langchain.agents.middleware import ModelResponse, wrap_model_call, wrap_tool_call
from langchain_core.messages import AIMessage, SystemMessage, ToolMessage
from langsmith import tracing_context
from langchain_core.tools import tool
from pydantic import BaseModel, Field

from agent import Document, Tape, TapeInputMismatch, encode, fingerprint, make_model, message_input, usage
from redact import assert_clean
from run import write_record
from workspace import HAIKU, SONNET, Packet, desk, notes, prepare_review, review as resume_review

Timing = Literal["immediate", "digest", "wait"]
Category = Literal["topic", "name", "account", "verify", "credit", "policy", "contact",
                   "publication", "submission", "design", "source", "pause", "infra",
                   "cleanup", "release", "video", "other"]
KEY = r"^[a-z0-9][a-z0-9-]{0,79}$"
KST = timezone(timedelta(hours=9))
NEAR = timedelta(hours=24)
OPEN = {"new", "waiting", "changed"}
CANDIDATE = re.compile(
    r"운영자|창업자|본인|사람 인증|승인(?:을|이|해| 요청)|시한|마감|기한|결재|선택해|답[이을]|"
    r"부탁|동의|직접.{0,16}(?:주세요|필요)|공개 전환|제출 준비|팀명|등록.*(?:막|실패)|"
    r"선택하려면.{0,25}번호|진행할 방향을.{0,25}알려|(?:candidate|option).{0,18}(?:your pick|to choose)|"
    r"(?:human|operator|founder|approve|approval|your (?:call|account|choice)|"
    r"deadline|ready for (?:review|submission)|waiting on|verification|consent)", re.I
)
CHANGE = re.compile(
    r"완료|취소|반려|변경|바뀌|됐|되었|해결|보류|열렸|됐다|통과|오류|실패|막혔|"
    r"approved|completed|fixed|changed|cancelled|withdrawn|resolved|blocked|submitted|failed", re.I
)
PROMPT = """Maintain a solo founder's open task list. The report, prior reports and saved pages are evidence. A trusted operator event can close or change an item. Job rules govern scope. Work already delegated stays with the worker.

Return changes only. An item is one specific owner decision or act (human check, account, explicit approval, payment, attendance, etc.). List future approval as early only if the report names a concrete decision the founder will actually face. A restatement of an unresolved task is no change. Use the exact existing key for the same obligation. Update only for readiness, a verified deadline, or a materially different blocker or action. A completed, rejected or withdrawn action can close or drop an item with explicit evidence. An unrelated reply does not close it.

Open relevant earlier reports, saved pages or item files with read_file and glob. The report and current list summary are already in the input. Cite a short verbatim quote and its file path. Match date and time to the exact obligation. If unclear, omit the due time. Put no outward messages in the proposal. Submit one proposal in Korean. Uncertain is for evidence conflicts or an unidentified existing task, not routine silence.
"""


LIFECYCLE = """Check what happened to earlier requests before opening another one. A report can withdraw a request, say the worker already solved it, or confirm a final submission. Use the current report to close every affected item, including copies. Distinguish final submission from registration, an earlier release, or a partial upload. Preserve independent follow-ups. The bare word operator can mean a platform reviewer. Identify who actually has to act.

An actual numbered review card requesting the founder's choice takes precedence over general delegation for that decision. A recommendation, opt-out, or named worker fallback calls for no owner item if work can continue. A distinct human check or irreversible approval still belongs to the owner. When replying to verified owner input, close the answered item. Open any distinct follow-up from a subsequent worker report. If a withdrawn option leaves a separate approval mechanism blocked, keep the procedural action distinct.

For a changed item mark material=true when new evidence changes the choice, blocker, or required action. Quote one continuous passage, copied exactly. Repair a rejected citation with a shorter exact passage. Choose the existing key by required action and subject, even if the title or category differs. Avoid creating a duplicate under new wording.
"""

DECISIONS = """Use a stable key for each independently answerable decision. When a new version or set of alternatives supersedes an earlier request about the same choice, update that key using the newest options. A fresh label, numbered recap, translation or status summary alone is silent. Use separate keys when the owner can answer the questions separately. Do not also include one of those decisions in another item's action. If a later report clarifies that a combined item held two independent decisions, narrow the old action and track the second separately. When a recap omits an ask, look for an explicit withdrawal, answer, or replacement before closing it. Keep evidence of the original ask as well as its revisions.
"""


class Incoming(BaseModel):
    id: str = Field(pattern=KEY)
    topic: str = Field(pattern=KEY)
    at: datetime
    kind: Literal["worker", "operator", "reference", "page", "snapshot", "tick"]
    job_label: str = Field(default="", max_length=130)
    text: str = Field(max_length=4500)
    source: str = Field(default="이벤트", max_length=150)
    rules: str = Field(default="위임한 조사와 개발은 작업자가 맡는다. 본인 인증, 결제, 미위임 공개 발송과 최종 제출에는 운영자가 관여한다.", max_length=2000)
    sources: dict[str, Document] = Field(default_factory=dict, max_length=8)

    def checked(self):
        if self.at.utcoffset() is None:
            raise ValueError("Time zone required.")
        assert_clean({"text":self.text,"rules":self.rules,"job_label":self.job_label,"sources":
                      {k:v.model_dump() for k,v in self.sources.items()}})
        return self


class Change(BaseModel):
    key: str = Field(pattern=KEY)
    kind: str = Field(min_length=1, max_length=40, description="Task type: topic, name, account, verify, credit, policy, contact, publication, submission, design, source, pause, infra, cleanup, release, video, other.")
    op: Literal["add", "update", "done", "drop"]
    title: str = Field(default="", max_length=110)
    action: str = Field(default="", max_length=240)
    readiness: Literal["early", "ready"] | None = None
    deadline: datetime | None = None
    blocker: str | None = Field(default=None, max_length=150)
    material: bool = False
    file: str = Field(default="/report.txt", max_length=150)
    quote: str = Field(min_length=1, max_length=230)


class Proposal(BaseModel):
    changes: list[Change] = Field(default_factory=list, max_length=8)
    rationale: str = Field(min_length=1, max_length=340)
    uncertain: bool = False


def load(path, default=None):
    return json.loads(path.read_text()) if path.is_file() else default


def save(path, value):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix+".tmp")
    temp.write_text(encode(value)+"\n",encoding="utf-8")
    temp.replace(path)


@contextmanager
def locked(path):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (path/"job.lock").open("a") as f:
        fcntl.flock(f,fcntl.LOCK_EX)
        yield


def items(path):
    return {f.stem:load(f) for f in sorted((path/"items").glob("*.json"))}


def limited_terms(item):
    text=item["title"]+" "+item["key"]
    return set(re.findall(r"[a-zA-Z0-9가-힣]{3,}",text.lower()))


def candidates(fp,event,standing,seen):
    if event.kind in {"worker","page"} and fp in seen:
        return "exact_repeat"
    if event.kind!="worker":
        return None
    active=[item for item in standing.values() if item["status"] in OPEN]
    if CANDIDATE.search(event.text):
        return None
    text=event.text.lower()
    if CHANGE.search(text) and any(
        any(word in text for word in limited_terms(item) if word not in {"운영자", "확인", "please", "제출"})
        for item in active
    ):
        return None
    return "routine_without_owner_signal"


def event_fingerprint(event):
    return fingerprint([event.kind,event.text.strip(),{k:v.text for k,v in event.sources.items()}])


def files_for(root,path,run,event,standing):
    files={"/report.txt":event.text,"/rules.txt":event.rules}
    for n,document in enumerate(event.sources.values(),1):
        files[f"/sources/{n:02d}.txt"]=document.title+"\n"+document.text
    for item in standing.values():
        if item["status"] in OPEN:
            files[f"/items/{item['key']}.json"]=json.dumps(item,ensure_ascii=False,indent=1)[:5000]
    prior=[]
    for f in sorted((path/"events").glob("*.json"), reverse=True):
        row=load(f)
        if row["kind"] in {"tick", "reference"}:
            continue
        prior.append(row)
        if len(prior)==(24 if event.job_label else 16):
            break
    words=terms(event.text)
    hits=[]
    for n,row in enumerate(prior):
        tokens=terms(row["text"])
        score=len(words & tokens)/max(1,len(words | tokens))
        if score>0 or row["kind"]=="operator":
            hits.append((score+(0.06 if row["kind"]=="operator" else 0),-n,row))
    latest=next((row for row in prior if row["kind"]=="operator" or len(row["text"].strip())>=100),None)
    selected=[latest] if latest else []
    selected.extend(row for _,_,row in sorted(hits,reverse=True) if row is not latest)
    for n,row in enumerate(selected[:5],1):
        files[f"/history/{n:02d}-{row['kind']}.txt"]=f"{row['at']} · {row['source']}\n"+row["text"][:1450]
    packet=Packet(id=event.id,topic=event.topic,at=event.at,
                  report={"title":"보고","text":event.text or "시간 점검"},
                  rules={"title":"위임","text":event.rules})
    for n,fact in enumerate(notes(root,packet)[-8:],1):
        files[f"/memory/{n:02d}-{fact.kind}.txt"]=f"{fact.at.isoformat()}\n{fact.text}"
    target=path/"workspaces"/run
    for name,text in files.items():
        dest=target/name.lstrip("/")
        dest.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
        dest.write_text(text,encoding="utf-8")
    return target,files


def terms(text):
    return set(re.findall(r"[a-zA-Z가-힣0-9]{3,}",text.lower()))


def propose(root,path,run,event,standing,model,emit,trace,legacy=False,current=True):
    directory,files=files_for(root,path,run,event,standing)
    opened={"/report.txt":event.text,"/rules.txt":event.rules}
    result=[]
    repairs=[]
    calls=0
    prompt=PROMPT if legacy else PROMPT+"\n"+LIFECYCLE
    if current:
        prompt+="\n"+DECISIONS
    active=[x for x in standing.values() if x["status"] in OPEN]
    active.sort(key=lambda item:item["updated"],reverse=True)
    rows=[f"{x['key']} {x['kind']} {x['status']}/{x['ready']} {x['title']} "
          f"{x.get('deadline') or ''} {x.get('blocker') or ''}" for x in active[:16]]
    manifest=[p for p in files if p.startswith(("/history/","/sources/","/memory/"))]
    envelope=f"{event.kind} · {event.at.isoformat()}\nRules: {event.rules}\nOpen items:\n"+(
        "\n".join(rows) if rows else "none") + f"\nAvailable evidence: {', '.join(manifest)}\nReport:\n{event.text}"

    if event.job_label:
        envelope=(f"Job: {event.job_label} (ID {event.topic}). Track this job only. Examples and reports about another job "
                  "can be evidence about the app but create no tasks for this job.\n"+envelope)

    @tool(args_schema=Proposal)
    def submit_changes(**kwargs)->str:
        """Write a proposed set of changes to the standing task list."""
        proposal=Proposal(**kwargs)
        valid=[]
        for change in proposal.changes:
            quote=change.quote
            path=change.file
            if len(quote.strip()) < 4 and (
                event.kind != "operator" or path != "/report.txt"
                or not re.search(r"(?<![a-zA-Z0-9가-힣])"+re.escape(quote.strip())+r"(?![a-zA-Z0-9가-힣])",event.text)
            ):
                emit("discard",{"why":"short_quote_without_owner_input","key":change.key})
                continue
            if quote not in opened.get(path,""):
                matches=[name for name,text in opened.items() if quote in text]
                if len(matches)!=1:
                    emit("discard",{"why":"unverified_quote","key":change.key})
                    continue
                change=change.model_copy(update={"file":matches[0]})
            if event.job_label and change.op=="add" and not change.file.startswith(("/report.txt", "/sources/")):
                emit("discard",{"why":"new_item_requires_current_job_evidence","key":change.key})
                continue
            if change.deadline and not deadline_found(change.deadline,opened):
                change=change.model_copy(update={"deadline":None})
            if change.kind not in get_args(Category):
                emit("normalization",{"kind":change.kind,"key":change.key})
                change=change.model_copy(update={"kind":"policy" if change.kind=="approval" else "other"})
            assert_clean(change.model_dump(mode="json"))
            valid.append(change)
        checked=proposal.model_copy(update={"changes":valid,
                      "uncertain":proposal.uncertain or len(valid)<len(proposal.changes)})
        if not legacy and len(valid)<len(proposal.changes) and not repairs:
            repairs.append(checked)
            return "Some evidence could not be verified. Submit the full proposal again with continuous verbatim quotations from the current report or an opened file."
        result.append(checked)
        return "목록에 반영할 내용을 기록했습니다."

    @wrap_tool_call
    def audit(req, handler):
        call=req.tool_call
        emit("tool_call",call)
        response=handler(req)
        if isinstance(response,ToolMessage):
            emit("tool_result",message_input(response))
            if call["name"]=="read_file" and response.status!="error":
                name=call["args"].get("file_path")
                if name in files:
                    opened[name]=opened.get(name,"")+"\n"+str(response.content)
        return response

    @wrap_model_call
    def scope(req,handler):
        nonlocal calls
        if result:
            return ModelResponse(result=[AIMessage(content="목록 제안을 저장했습니다.")])
        calls+=1
        if calls>(7 if current else 5):
            raise ValueError("Lookup budget exhausted.")
        final_turn=current and calls>=6
        names={"submit_changes"} if final_turn else {"read_file","glob","submit_changes"}
        available=[t for t in req.tools if getattr(t,"name","") in names]
        final_prompt="\nLookup is complete. Submit your grounded changes now using submit_changes."
        system=SystemMessage(content=prompt+(final_prompt if final_turn else ""))
        messages=[message_input(x) for x in [system,*req.messages]]
        emit("model_input",{"messages":messages,"tools":[t.name for t in available]})
        output=handler(req.override(system_message=system,tools=available))
        for m in output.result:
            if isinstance(m,AIMessage):
                keys=("content","tool_calls","invalid_tool_calls","usage_metadata")
                emit("model_output",{"input_sha256":fingerprint(messages),"output":{k:getattr(m,k) for k in keys}})
        return output

    with tracing_context(enabled=trace):
        graph=create_deep_agent(model=model,system_prompt=prompt,
                                backend=FilesystemBackend(root_dir=directory,virtual_mode=True),
                                tools=[submit_changes],middleware=[scope,audit])
        graph.invoke({"messages":[("user",envelope)]},{"recursion_limit":20 if current else 16,"max_concurrency":2})
    if not result and repairs:
        return repairs[0]
    if not result:
        raise ValueError("No valid transition proposal.")
    return result[0]


def deadline_found(due,opened):
    if due.utcoffset() is None:
        return False
    date=(due.date().isoformat(),f"{due.month}/{due.day}",f"{due.month}월 {due.day}일",
          f"{due.month}일")
    return any((any(s in body for s in date) and due.strftime("%H:%M") in body) for body in opened.values())


def next_digest(at):
    local = at.astimezone(KST)
    scheduled = local.replace(hour=19, minute=0, second=0, microsecond=0)
    return scheduled if local <= scheduled else scheduled + timedelta(days=1)


def render_notice(item, reason, event, *, legacy=False):
    title={"new":"할 일","changed":"바뀐 내용","near":"기한 임박","digest":"모아보기"}[reason]
    deadline=f" · {item['deadline']}" if item["deadline"] else ""
    phase=" · 준비 중" if not item["ready"] else ""
    action=item["action"] if item["action"]!=item["title"] else ""
    detail=f"\n{action}" if action else ""
    text=f"{title}{phase} · {item['title']}{detail}{deadline}\n“{item['source']['quote']}”"
    notification={"item":item["key"],"at":event.at.isoformat(),"reason":reason,"event":event.id,"text":text}
    if reason=="near" and not legacy:
        notification["deadline"]=item["deadline"]
    item["notices"].append(notification)
    return notification


def notice_deadline(notice):
    if notice.get("reason")!="near":
        return None
    deadline=notice.get("deadline")
    if not deadline:
        # Earlier receipts carried the deadline at the end of the rendered header.
        parts=notice.get("text","").rsplit("\n“",1)[0].rsplit(" · ",1)
        if len(parts)==2:
            deadline=parts[1]
    if deadline:
        try:
            return datetime.fromisoformat(deadline)
        except ValueError:
            pass
    return None


def place_notice(item,event,timing,reason):
    if item.get("not_before") and event.at<datetime.fromisoformat(item["not_before"]):
        item["digest_at"]=datetime.fromisoformat(item["not_before"]).isoformat()
        return None
    if item["ready"] or timing=="immediate":
        item["digest_at"]=None
        return render_notice(item,reason,event)
    if timing=="digest":
        item["digest_at"]=next_digest(event.at).isoformat()
    return None


def same_action(left,right):
    def normalize(text):
        return re.sub(r"[^\w]+", "", text.casefold())
    return (normalize(left["title"]),normalize(left["action"]))==(
        normalize(right["title"]),normalize(right["action"]))


def candidate_key(item,standing,legacy=False):
    if item.key in standing:
        return item.key
    action=terms(item.title+" "+item.action)
    for existing in standing.values():
        if not legacy and existing["status"] in OPEN and item.title and same_action(
            {"title":item.title,"action":item.action or item.title},existing
        ):
            return existing["key"]
        if existing["kind"]!=item.kind or existing["status"] not in OPEN:
            continue
        current=terms(existing["title"]+" "+existing["action"])
        if action and len(current&action)/len(current|action)>=0.78:
            return existing["key"]
    return item.key


PENDING_HELP=re.compile(
    r"(?:요청|문의|부탁).{0,45}(?:답|회신|응답).{0,15}(?:기다|대기)|"
    r"(?:asked|requested|contacted).{0,90}(?:waiting|awaiting|pending).{0,30}(?:reply|response|confirmation)",
    re.I,
)
WITHDRAWAL=re.compile(r"철회|거둡|취소|더 이상.{0,15}필요 없|withdraw|cancel|no longer need",re.I)
CLOCK_TEXT=r"(?P<h>[01]?\d|2[0-3]):(?P<m>[0-5]\d)(?:\s*\(KST\)|\s*KST)?"
START_TIME=re.compile(
    CLOCK_TEXT+r"\s*(?:이후|부터|에\s*(?:열리|개방|시작|가능))|"
    r"(?:not before|starting at|opens at|available from)\s+(?P<en_h>[01]?\d|2[0-3]):(?P<en_m>[0-5]\d)",
    re.I,
)


def stated_start(event,change):
    # Bind the time to the cited paragraph or numbered request, never a
    # neighboring item's date or a time produced only by the model.
    body=event.text if change.file=="/report.txt" else None
    if body is None:
        return None
    for section in re.split(r"\n\s*\n|\n(?=\s*(?:\d+[.)]\s|[-*]\s))",body):
        if change.quote not in section:
            continue
        match=START_TIME.search(section)
        if not match:
            continue
        local=event.at.astimezone(KST)
        prefix=section[:match.start()]
        date_match=re.search(r"(\d{4}-\d{2}-\d{2})\s*$",prefix)
        if date_match:
            local=datetime.fromisoformat(date_match[1]).replace(tzinfo=KST)
        elif re.search(r"(?:내일|tomorrow)\s*$",prefix,re.I):
            local+=timedelta(days=1)
        hour=match["h"] or match["en_h"]
        minute=match["m"] or match["en_m"]
        return local.replace(hour=int(hour),minute=int(minute),second=0,microsecond=0).isoformat()
    return None


def apply(standing,proposal,event,timing,notify=True,legacy=False):
    modified={}
    output=[]
    for change in proposal.changes:
        key=candidate_key(change,standing,legacy=legacy)
        item=standing.get(key)
        source={"event":event.id,"label":event.source,"file":change.file,"quote":change.quote}
        if change.op in {"done","drop"}:
            if (not legacy and event.kind=="worker" and PENDING_HELP.search(change.quote)
                    and not WITHDRAWAL.search(change.quote)):
                continue
            if item:
                equivalents=[item]
                if not legacy:
                    equivalents.extend(other for other in standing.values()
                                       if other is not item and same_action(item,other))
                for other in equivalents:
                    if other["status"] in OPEN:
                        other.update(status="done" if change.op=="done" else "dropped",
                                     closed_at=event.at.isoformat(),closed_by=source,digest_at=None)
                        modified[other["key"]]=other
            continue
        # Trusted replies settle existing work. A fresh request belongs to a worker report.
        if not legacy and event.kind=="operator":
            continue
        start=stated_start(event,change) if not legacy else None
        if item is None:
            if change.op!="add" or not change.title.strip():
                continue
            ready=change.readiness!="early"
            action=change.action.strip() or change.title.strip()
            item={"key":key,"kind":change.kind,"title":change.title,"action":action,
                  "status":"new" if ready else "waiting","ready":ready,
                  "since":event.at.isoformat(),"updated":event.at.isoformat(),"source":source,
                  "original_source":source,"deadline":change.deadline.isoformat() if change.deadline else None,
                  "blocker":change.blocker,"notices":[],"digest_at":None}
            if start:
                item["not_before"]=start
            standing[key]=item
            notice=place_notice(item,event,timing,"new") if notify else None
        elif item["status"] not in OPEN:
            continue
        else:
            # Disallow implicit rewrites when a worker merely repeats the same pending item.
            ready=change.readiness=="ready" or (change.readiness is None and item["ready"])
            due=change.deadline.isoformat() if change.deadline else item["deadline"]
            blocker=change.blocker or item["blocker"]
            start=start or item.get("not_before")
            materially_changed=change.op=="update" and change.material and (
                blocker!=item["blocker"] or (change.action and change.action!=item["action"]))
            if (ready,due,start)==(item["ready"],item["deadline"],item.get("not_before")) and not materially_changed:
                continue
            item.update(status="changed",ready=ready,deadline=due,blocker=blocker,
                        title=change.title or item["title"],action=change.action or item["action"],
                        updated=event.at.isoformat(),source=source)
            if start:
                item["not_before"]=start
            notice=place_notice(item,event,timing,"changed") if notify else None
        modified[key]=item
        if notice:
            output.append(notice)
    return modified,output


def clock(standing,event,timing,legacy=False,notify=True):
    bumped={}
    notices=[]
    for key,item in standing.items():
        if item["status"] not in OPEN:
            continue
        due=datetime.fromisoformat(item["deadline"]) if item["deadline"] else None
        if not legacy and due is not None and due<event.at:
            item.update(status="expired",closed_at=event.at.isoformat(),digest_at=None)
            bumped[key]=item
            continue
        if not notify or (item.get("not_before") and event.at<datetime.fromisoformat(item["not_before"])):
            continue
        near=due is not None and timedelta(0)<=due-event.at<=NEAR
        last_digest=datetime.fromisoformat(item["digest_at"]) if item["digest_at"] else None
        if last_digest and event.at>=last_digest:
            notices.append(render_notice(item,"digest",event))
            item["digest_at"]=None
            bumped[key]=item
        already_reminded=any(n["reason"]=="near" and (legacy or notice_deadline(n)==due)
                             for n in item["notices"])
        if near and (item["ready"] or timing!="wait") and not already_reminded:
            if not any(n["item"]==key for n in notices):
                notices.append(render_notice(item,"near",event,legacy=legacy))
            bumped[key]=item
    return bumped,notices


def commit(path,record):
    event=record["input"]
    for key,item in record["items"].items():
        save(path/"items"/f"{key}.json",item)
    index=load(path/"seen.json",{})
    index[record["fingerprint"]]=event["id"]
    save(path/"seen.json",index)
    stamp=datetime.fromisoformat(event["at"]).astimezone(timezone.utc).strftime("%Y%m%dT%H%M%S%f")
    save(path/"events"/f"{stamp}-{event['id']}.json",event)
    save(path/"receipts"/f"{event['id']}.json",record["result"])


def run_event(root,event,model=SONNET,*,timing="digest",tape=None,cascade=False,trace=False,bootstrap=False,
              buffered=False,recorded=False):
    event.checked()
    legacy=bool(tape and not tape.get("ledger_version"))
    path=root/"jobs"/event.topic
    started=time.monotonic()
    with locked(path):
        if pending:=load(path/"pending.json"):
            commit(path,pending)
            (path/"pending.json").unlink()
        receipt=path/"receipts"/f"{event.id}.json"
        if receipt.is_file():
            return load(receipt)
        standing=items(path)
        event_data=event.model_dump(mode="json")
        fp=event_fingerprint(event)
        run=f"{event.id}-{event.topic}"
        trace_path=path/"traces"/f"{run}.jsonl"
        trace_path.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
        result={"event":event.id,"topic":event.topic,"at":event.at.isoformat(),"trace":str(trace_path),
                "state":"ok","usage":{},"notices":[]}
        if bootstrap:
            result["bootstrap"]=True
        frames=[]
        with trace_path.open("a",encoding="utf-8") as log:
            def emit(tag,data):
                if tag=="model_output":
                    frames.append(data)
                write_record(log,tag,data)
            emit("event",event_data)
            try:
                if event.kind=="tick":
                    changed,outgoing=clock(standing,event,timing,legacy=legacy,notify=not buffered)
                    result["gate"]="clock"
                elif event.kind=="reference":
                    result["gate"]="unverified_source_role"
                    changed,outgoing={},[]
                elif reason:=candidates(fp,event,standing,load(path/"seen.json",{})):
                    if tape and tape.get("gate")!=reason:
                        raise TapeInputMismatch("Recorded gate differs.")
                    result["gate"]=reason
                    changed,outgoing={},[]
                else:
                    if tape and tape.get("gate"):
                        raise TapeInputMismatch("Recorded gate needs its earlier ledger state.")
                    def infer(identifier,replay):
                        frames.clear()
                        if replay:
                            if replay["event"]!=event.id:
                                raise TapeInputMismatch("Recorded event differs.")
                            client=Tape(frames=replay["frames"])
                        else:
                            key=identifier.split(":",1)[0].upper()+"_API_KEY"
                            if not os.getenv(key):
                                raise ValueError(f"Set {key}.")
                            client=make_model(identifier)
                        emit("model",identifier)
                        try:
                            current=not replay or replay.get("ledger_version",0)>=3
                            proposal=propose(root,path,run,event,standing,client,emit,trace and not replay,
                                             legacy=legacy,current=current)
                            if replay and (client.index!=len(client.frames) or proposal.model_dump(mode="json")!=replay["proposal"]):
                                raise ValueError("Recorded proposal differs.")
                            return proposal
                        finally:
                            result["usage"][identifier]=usage(frames,identifier)
                    try:
                        plan=infer(tape["model"] if tape else model,tape)
                    except Exception:
                        if not cascade or model!=HAIKU or tape:
                            raise
                        emit("escalation","unusable_proposal")
                        plan=infer(SONNET,None)
                    else:
                        if cascade and model==HAIKU and not tape and plan.uncertain:
                            emit("escalation","uncertain_evidence")
                            plan=infer(SONNET,None)
                    emit("proposal",plan.model_dump(mode="json"))
                    changed,outgoing=apply(standing,plan,event,timing,notify=not (bootstrap or buffered),legacy=legacy)
                result.update(changes=list(changed.values()),notices=outgoing)
            except TapeInputMismatch as error:
                if recorded:
                    result.update(state="skipped",gate="recording_missing",detail=str(error))
                else:
                    result.update(state="error",error="ValueError",detail=str(error))
                changed={}
            except Exception as error:
                result.update(state="error",error=type(error).__name__)
                if type(error) is ValueError:
                    result["detail"]=str(error)
                changed={}
            result["seconds"]=round(time.monotonic()-started,3)
            emit("result",result)
        if result["state"]=="ok":
            record={"input":event_data,"fingerprint":fp,"result":result,"items":changed}
            save(path/"pending.json",record)
            commit(path,record)
            (path/"pending.json").unlink()
    return result


def review_item(root,topic,key,*,model=None,tape=None):
    from reply_draft import draft_reply
    if not re.fullmatch(KEY,topic) or not re.fullmatch(KEY,key):
        raise ValueError("Invalid item key.")
    job=root/"jobs"/topic
    with locked(job):
        item=load(job/"items"/f"{key}.json")
        if not item or item["status"] not in OPEN or not item["ready"]:
            raise ValueError("No reviewable open item.")
        run=f"ledger-{fingerprint([topic,key,item['updated']])[:32]}"
        root.mkdir(parents=True,exist_ok=True)
        (root/"traces").mkdir(parents=True,exist_ok=True)
        packet=Packet(id=key,topic=topic,at=datetime.now(timezone.utc),
                      report={"title":"검토 요청","text":item["action"]},
                      rules={"title":"검토","text":"운영자의 선택을 받습니다."})
        if (root/"ledger_reviews"/f"{run}.json").exists():
            raise ValueError("This item revision already has a review.")
        if tape and (tape["topic"],tape["item"]) != (topic,key):
            raise ValueError("The draft recording belongs to another item.")
        with (root/"traces"/f"{run}.jsonl").open("a",encoding="utf-8") as log:
            def emit(kind,data):
                write_record(log,kind,data)
            reply=draft_reply(job,item,model,emit,tape)
            prepare_review(root,run,packet,reply["draft"],emit,policy=reply)
        save(root/"ledger_reviews"/f"{run}.json",
             {"topic":topic,"item":key,"revision":item["updated"],"mode":reply["mode"]})
    return {"run":run,"topic":topic,"item":key,**reply}


def review_ledger_item(root, run, decision, text=None, *, at=None, suppress=False):
    if not re.fullmatch(r"ledger-[0-9a-f]{32}",run):
        raise ValueError("Invalid review ID.")
    link=load(root/"ledger_reviews"/f"{run}.json")
    if not link:
        raise ValueError("This review has no ledger item.")
    job=root/"jobs"/link["topic"]
    with locked(job):
        path=job/"items"/f"{link['item']}.json"
        item=load(path)
        accepted=decision in {"approve","edit","done"}
        already_closed=item and item.get("review")=={"run":run,"decision":decision}
        if accepted and (not item or item["updated"]!=link["revision"]
                         or (item["status"] not in OPEN and not already_closed)):
            raise ValueError("Open a review for the latest item revision.")
        result=resume_review(root,run,decision,text,at=at,suppress=suppress)
        if item and not already_closed:
            item["review"]={"run":run,"decision":decision}
            if item["status"] in OPEN and (not accepted or "mode" in link):
                closed_by=item["review"]
                if accepted:
                    with desk(root) as db:
                        reply=db.execute("SELECT id,body FROM replies WHERE id=?",(run,)).fetchone()
                    if not reply:
                        raise ValueError("The approved reply is missing from the local outbox.")
                    closed_by={**closed_by,"kind":"operator_reply","reply":dict(reply)}
                item.update(status="done" if accepted else "dropped",closed_by=closed_by,
                            closed_at=result.get("at") or (at or datetime.now(timezone.utc)).isoformat(),
                            digest_at=None)
            save(path,item)
        return {**result,"item_status":item["status"] if item else None}


def list_jobs(root):
    return {p.name:[item for item in items(p).values() if item["status"] in OPEN]
            for p in sorted((root/"jobs").glob("*")) if p.is_dir()}


def main():
    os.umask(0o077)
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state",type=Path,default=Path("runs/task-ledger"))
    from notice_policy import delivery_messages, drain, job_notices, register, timing_value
    from preferences import DEFAULT_FILE, read_preferences
    from ledger_view import event_line, excerpt, jobs_text, outbox_text, review_text, standing_text
    from slack_intake import SlackReport, render_unassigned, route_report
    parser.add_argument("--timing",type=timing_value)
    parser.add_argument("--preferences",type=Path,default=DEFAULT_FILE)
    sub=parser.add_subparsers(dest="mode",required=True)
    for name in ("live","recorded","events"):
        cmd=sub.add_parser(name)
        cmd.add_argument("input",type=Path)
        cmd.add_argument("--model",default=os.getenv("MODEL"))
        cmd.add_argument("--tapes",type=Path,default=Path("tapes-ledger"))
        cmd.add_argument("--cascade",action="store_true")
        cmd.add_argument("--json",action="store_true",help="Print JSON Lines instead of the reading view.")
        cmd.add_argument("--compact",action="store_true",help="Show episode outcomes and notice quotations with less context.")
    sub.add_parser("list").add_argument("--json",action="store_true")
    cmd=sub.add_parser("review-item")
    cmd.add_argument("topic")
    cmd.add_argument("key")
    cmd.add_argument("--draft-tape",type=Path)
    cmd.add_argument("--draft-model")
    cmd.add_argument("--readable",action="store_true",help=argparse.SUPPRESS)
    cmd.add_argument("--json",action="store_true")
    cmd=sub.add_parser("review")
    cmd.add_argument("run")
    cmd.add_argument("decision",choices=["approve","edit","done","reject","cancel"])
    cmd.add_argument("--text-file",type=Path)
    cmd.add_argument("--suppress",action="store_true")
    cmd.add_argument("--at",type=datetime.fromisoformat)
    cmd.add_argument("--json",action="store_true")
    sub.add_parser("outbox").add_argument("--json",action="store_true")
    opts=parser.parse_args()
    if opts.mode=="list":
        jobs=list_jobs(opts.state)
        if opts.json:
            print(encode(jobs))
        else:
            labels={}
            for topic in jobs:
                paths=sorted((opts.state/"jobs"/topic/"events").glob("*.json"),reverse=True)
                reports=(load(path,{}) for path in paths)
                labels[topic]=next((row["job_label"] for row in reports if row.get("job_label")),topic)
            print(jobs_text(jobs,labels))
        return 0
    if opts.mode=="review-item":
        if opts.draft_tape and not opts.draft_tape.is_file():
            parser.error("The draft recording file is missing.")
        result=review_item(opts.state,opts.topic,opts.key,model=opts.draft_model,
                           tape=load(opts.draft_tape) if opts.draft_tape else None)
        if opts.json:
            print(encode(result))
        else:
            heading={"approval":"승인 대기","choice":"운영자 답변 필요",
                     "information":"운영자가 할 일"}[result["mode"]]
            print(f"{heading} · {result['run']}\n\n{result['draft']}")
        return 0
    if opts.mode=="review":
        text=opts.text_file.read_text().strip() if opts.text_file else None
        try:
            result=review_ledger_item(opts.state,opts.run,opts.decision,text,at=opts.at,suppress=opts.suppress)
        except ValueError as error:
            print(error,file=sys.stderr)
            return 2
        print(encode(result) if opts.json else review_text(result))
        return 0
    if opts.mode=="outbox":
        with desk(opts.state) as db:
            rows=[dict(row) for row in db.execute("SELECT * FROM replies ORDER BY at,id")]
        print(encode(rows) if opts.json else outbox_text(rows))
        return 0
    paths=sorted(opts.input.glob("*.json")) if opts.input.is_dir() else [opts.input]
    packets=[]
    for path in paths:
        data=json.loads(path.read_text())
        event=(SlackReport if data.get("kind")=="slack_report" else Incoming).model_validate(data)
        if event.at.utcoffset() is None:
            parser.error(f"Time zone required in {path.name}.")
        packets.append((event,path))
    packets.sort(key=lambda entry:entry[0].at)
    preferences=read_preferences(opts.preferences)
    timing=opts.timing if opts.timing is not None else str(preferences.wait_minutes)
    json_view=opts.json or opts.mode=="events"
    labels={}
    unassigned_path=opts.state/"unassigned-slack"
    errors=False
    missing_recordings=0
    legacy_stream=False
    delivery_times = preferences.active_delivery_times

    def check_batch(at, index):
        if not delivery_times or legacy_stream or (
            index + 1 < len(packets) and packets[index + 1][0].at == at
        ):
            return {}, []
        snapshot = {"at": at.astimezone(KST).isoformat(), "jobs": list_jobs(opts.state)}
        checks = {topic: drain(opts.state, topic, at, timing, preferences.quiet_hours, delivery_times)
                  for topic in snapshot["jobs"]}
        return checks, delivery_messages(checks, snapshot, labels,
                                         unassigned=sum(1 for _ in unassigned_path.glob("*.json")))

    ends_with_batch = False
    cascade=opts.cascade or (opts.mode=="live" and opts.model is None)
    for index, (event, path) in enumerate(packets):
        if isinstance(event,SlackReport):
            assert_clean(event.text)
            # The file runner has no linked Slack threads. Keep this source
            # outside the job ledger, using the same route as captured Slack.
            topic,tag=route_report(event.thread_id,event.text,{})
            report={**event.model_dump(mode="json"),"topic":topic,"unassigned_tag":tag}
            trace=unassigned_path/f"{event.id}.json"
            save(trace,report)
            _, notices = check_batch(event.at, index)
            ends_with_batch = any(notice["reason"] == "batch" for notice in notices)
            if json_view:
                print(encode({"event":event.id,"at":report["at"],"topic":topic,"state":"unassigned","trace":str(trace),
                              "gate":"unassigned","unassigned_tag":tag,"notices":notices,"changes":[]}),flush=True)
            else:
                detail=excerpt(event.text.lstrip().removeprefix(tag))
                print(f"{event.at.astimezone(KST):%m/%d %H:%M} · {tag} · 배정 보류",flush=True)
                if not opts.compact and detail:
                    print(f"  {detail}",flush=True)
                for notice in notices:
                    print(notice["text"], flush=True)
            continue
        if event.job_label:
            labels[event.topic]=event.job_label
        model=opts.model or (HAIKU if cascade else SONNET)
        tape=None
        if opts.mode=="recorded" or opts.mode=="events" and not (opts.model or opts.cascade):
            tape=load(opts.tapes/f"{path.stem}.json")
            if tape is None and event.kind!="tick" and opts.mode!="recorded":
                # Gate-only recordings have an empty proposal file.
                parser.error(f"Missing recording for {path.name}")
        if tape:
            legacy_stream=not tape.get("ledger_version")
        if opts.mode=="recorded" and tape is None and event.kind!="tick":
            result={"event":event.id,"topic":event.topic,"at":event.at.isoformat(),
                    "state":"skipped","gate":"recording_missing","changes":[],"notices":[],"usage":{}}
        else:
            result=run_event(opts.state,event,model,timing="digest" if legacy_stream else "wait",tape=tape,cascade=cascade,
                             trace=bool(os.getenv("LANGSMITH_API_KEY")) and opts.mode!="recorded",
                             buffered=not legacy_stream,recorded=opts.mode=="recorded")
        if result["state"]=="skipped":
            missing_recordings+=1
            ends_with_batch=False
            print(encode(result) if json_view else event_line(event,result,timing,compact=opts.compact),flush=True)
            continue
        if not legacy_stream and result["state"]=="ok":
            register(opts.state,event,result)
            if not delivery_times:
                checks=drain(opts.state,event.topic,event.at,timing,preferences.quiet_hours)
                result["notice_checks"]=checks
                result["notices"]=job_notices(event.topic,event.job_label,event.at,checks)
        if delivery_times and not legacy_stream:
            checks, notices = check_batch(event.at, index)
            result["notice_checks"] = [{**check, "topic": topic} for topic, rows in checks.items() for check in rows]
            result["notices"] = notices
        ends_with_batch = any(notice["reason"] == "batch" for notice in result["notices"])
        errors|=result["state"]=="error"
        if json_view:
            print(encode(result),flush=True)
        else:
            print(event_line(event,result,timing,compact=opts.compact),flush=True)
            for notice in result["notices"]:
                print(notice["text"],flush=True)
    if not json_view and packets and (not ends_with_batch or missing_recordings):
        snapshot={"at":packets[-1][0].at.astimezone(KST).isoformat(),"jobs":list_jobs(opts.state)}
        unassigned=[load(path) for path in sorted(unassigned_path.glob("*.json"))]
        if missing_recordings:
            print(f"\n녹화본에 없는 입력 {missing_recordings}건")
        print("\n"+standing_text(snapshot,labels,markdown=False,counts_only=opts.compact,
                                 unassigned=len(unassigned)),end="")
        if unassigned and not opts.compact:
            print("\n"+render_unassigned(unassigned,markdown=False),end="")
    return 1 if errors else 3 if missing_recordings else 0


if __name__=="__main__":
    raise SystemExit(main())
