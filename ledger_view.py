"""Render ledger receipts for a reader."""
from datetime import datetime, timedelta, timezone
import re

KST=timezone(timedelta(hours=9))


def excerpt(text, limit=65):
    first=next((line.strip() for line in text.splitlines() if line.strip()),"")
    first=re.sub(r"[\x00-\x1f\x7f-\x9f]","",first).lstrip("# ")
    if sentence:=re.search(r"[.!?](?=\s|$)",first[:limit]):
        first=first[:sentence.end()]
    return first if len(first)<=limit else first[:limit-1]+"…"


def event_line(event, result, timing, *, compact=False):
    if result["state"]=="skipped":
        at=event.at.astimezone(KST)
        return (f"{at:%m/%d %H:%M} · {event.job_label or event.topic} · 녹화본에 없는 입력 · 모델 호출이 필요합니다\n"
                "  바뀐 입력은 live 명령으로 실행하세요: task_ledger.py --state <폴더> live <이벤트 폴더>")
    kind={"worker":"작업자 보고","operator":"운영자 답변","tick":"시간 점검",
          "reference":"출처 기록","page":"공지 변경","snapshot":"기존 업무 기록"}[event.kind]
    labels=[]
    changes=result.get("changes",[])
    checks=result.get("notice_checks",[])
    notices=result.get("notices",[])
    if result["state"]=="error":
        labels.append("처리 실패")
    elif result.get("gate")=="exact_repeat":
        labels.append("같은 말이라 넘김")
    else:
        if event.kind!="tick" and any(row["status"] in {"new","waiting"} for row in changes):
            labels.append("목록에 올림")
        if event.kind!="tick" and any(row["status"]=="changed" for row in changes):
            labels.append("목록 갱신")
        if any(row["status"] in {"done","dropped"} for row in changes):
            labels.append("운영자 답으로 닫음" if event.kind=="operator" else
                          ("작업자가 거둠" if any(row["status"]=="dropped" for row in changes)
                           else "작업자 보고로 닫음"))
        if any(row["status"]=="expired" for row in changes):
            labels.append("기한 지남")
        if notices:
            labels.append("기한이 가까워 바로 알림" if any(row.get("deadline_override") or row.get("delivery_deadline_override") for row in checks)
                          else "알림 기록")
        elif labels and any(row["status"] in {"new","waiting","changed"} for row in changes):
            if ":" in timing:
                labels.append(f"{timing}까지 기다림")
            elif int(timing):
                labels.append(f"{timing}분 기다림")
        if any(row["state"]=="owner_active" for row in checks):
            labels.append("운영자가 스레드에 글을 써 알림 생략")
        if any(row["state"]=="quiet_held" for row in checks):
            labels.append("알림 제한 시간까지 보류")
        if any(row["state"]=="batch_held" for row in checks):
            labels.append("모아 알릴 때까지 보류")
    detail=excerpt(event.text)
    job=event.job_label or event.topic
    at=event.at.astimezone(KST)
    action=" / ".join(labels) or "변경 없음"
    if event.kind!="tick" and len(changes)==1:
        action+=f" · {excerpt(changes[0]['title'])}"
    line=f"{at:%m/%d %H:%M} · {job} · {action}"
    if not compact:
        line+=f"\n  {kind}"+(f" · {detail}" if detail else "")
    return line


def review_text(result):
    status={"approve":"회신을 승인했습니다.", "edit":"고친 회신을 승인했습니다.",
            "done":"운영자가 처리했습니다.",
            "reject":"회신을 폐기했습니다.", "cancel":"회신을 취소했습니다."}[result["status"]]
    if result["item_status"]=="done":
        return status+" 로컬 발송함에 넣고 항목을 닫았습니다."
    if result["item_status"]=="dropped":
        return status+" 항목을 닫았습니다."
    return status


def outbox_text(rows):
    if not rows:
        return "로컬 발송함 · 회신 0건"
    return "\n\n".join([f"로컬 발송함 · 회신 {len(rows)}건",
                        *(row["body"] for row in rows)])


def jobs_text(jobs, labels):
    sections=[]
    for topic, rows in jobs.items():
        lines=[labels.get(topic,topic)]
        if not rows:
            lines.append("열린 항목 없음")
        for item in rows:
            lines.append(f"- {item['title']}")
            if quote:=item.get("source",{}).get("quote"):
                lines.extend(f"  {line}" for line in f"“{quote}”".splitlines())
        sections.append("\n".join(lines))
    return "\n\n".join(sections)


def standing_text(snapshot, labels, *, markdown=True, counts_only=False, unassigned=0):
    lines=[f"{'# ' if markdown else ''}{snapshot['at'][:10]} · 남은 일", ""]
    found=False
    for topic, tasks in snapshot["jobs"].items():
        defaults=snapshot.get("defaults",{}).get(topic,[])
        expired=snapshot.get("expired",{}).get(topic,[])
        if not (tasks or defaults or expired):
            continue
        found=True
        lines.extend([f"{'## ' if markdown else ''}{labels.get(topic,topic)}", ""])
        for item in sorted(tasks,key=lambda x:(not x["ready"], x["deadline"] or "9999", x["since"])):
            phase="" if item["ready"] else "준비 중 · "
            due_time=datetime.fromisoformat(item["deadline"]).astimezone(KST) if item["deadline"] else None
            due=f" · {due_time:%m/%d %H:%M} KST" if due_time else ""
            title=phase+item["title"]
            lines.append(f"- {f'**{title}**' if markdown else title}{due}")
            if item["action"]!=item["title"]:
                lines.append(f"  {item['action']}")
            if review:=item.get("assessment"):
                for label,value,citation in (
                    ("멈추는 일",review["consequence"],review["evidence"]),
                    ("언제까지",review["by_when"],review["deadline_evidence"]),
                    ("작업자 진행안",review["worker_default"],review["default_evidence"]),
                ):
                    lines.append(f"  - {label} · {value} · “{citation['quote']}”" if citation else f"  - {label} · 인용 없음")
            else:
                lines.append(f"  “{item['source']['quote']}”")
        if defaults:
            lines.extend(["","**말 없으면 이렇게 갑니다**" if markdown else "말 없으면 이렇게 갑니다",""])
            for row in defaults:
                lines.append(f"- {row['worker_default']} · {row['effective'] or '시각 미정'}")
        if expired:
            lines.extend(["",f"기한 지남 {len(expired)}건 · "+", ".join(expired)])
        lines.append("")
    if not found:
        lines.extend(["남은 일 0건",""])
    if counts_only:
        lines.extend([f"읽지 못한 보고 {len(snapshot.get('unread', []))}건", f"배정 보류 {unassigned}건"])
        return "\n".join(lines)+"\n"
    if unread:=snapshot.get("unread"):
        lines.extend([f"{'## ' if markdown else ''}읽지 못한 보고 {len(unread)}건",""])
        for report in unread:
            at=datetime.fromisoformat(report["at"]).astimezone(KST)
            job=labels.get(report["topic"],report["topic"])
            lines.append(f"- {at:%m/%d %H:%M} · {job} · {report['event']}")
    return "\n".join(lines)+"\n"
