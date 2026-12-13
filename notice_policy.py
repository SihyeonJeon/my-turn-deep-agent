"""Queue, check, and record notices from the local task ledger."""
import re
from datetime import datetime, timedelta

from agent import fingerprint
from ledger_view import standing_text
from task_ledger import Incoming, KST, OPEN, items, load, locked, notice_deadline, render_notice, save


def timing_value(value):
    if re.fullmatch(r"[0-9]{1,4}", value):
        return str(int(value))
    if re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", value):
        return value
    raise ValueError("Use a number of minutes or a KST clock time (HH:MM).")


def next_delivery(due, slots):
    local = due.astimezone(KST)
    times = []
    for slot in slots:
        hour, minute = map(int, slot.split(":"))
        same_day = local.replace(hour=hour, minute=minute, second=0, microsecond=0)
        times.append(same_day if same_day >= local else same_day + timedelta(days=1))
    return min(times)


def schedule_for(item, timing):
    start = datetime.fromisoformat(item["updated"])
    if item.get("not_before"):
        start=max(start,datetime.fromisoformat(item["not_before"]))
    if ":" in timing:
        return next_delivery(start, [timing]), False
    end = start+timedelta(minutes=int(timing))
    limit = datetime.fromisoformat(item["deadline"]) if item.get("deadline") else None
    return (start, True) if limit and start<=limit<=end else (end, False)


def quiet_release(due, quiet_hours):
    if quiet_hours is None:
        return due
    local=due.astimezone(KST)
    def clock(value):
        hour,minute=map(int,value.split(":"))
        return local.replace(hour=hour,minute=minute,second=0,microsecond=0)
    start,end=clock(quiet_hours.start),clock(quiet_hours.end)
    if start<end:
        return end if start<=local<end else due
    if local>=start:
        return end+timedelta(days=1)
    return end if local<end else due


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


def drain(root, topic, at, timing, quiet_hours=None, deliver_at=()):
    """Record due revisions that are still open and have no verified owner activity."""
    path=root/"jobs"/topic
    sent=[]
    with locked(path):
        queued=sorted((path/"notice-queue").glob("*.json"))
        if not queued:
            return sent
        current=items(path)
        events=history(path,at)
        verified_activity={e.at for e in events if e.kind=="operator"}
        verified_activity.update(datetime.fromisoformat(value) for value in load(path/"owner-activity.json",[]))
        results=path/"notice-results"
        near_deadlines=set()
        for file in results.glob("*.json"):
            notice=load(file).get("notice",{})
            if deadline:=notice_deadline(notice):
                near_deadlines.add((notice["item"],deadline))
        for entry in queued:
            done=results/entry.name
            if done.is_file():
                entry.unlink()
                continue
            row=load(entry)
            item=current.get(row["key"])
            verdict={"key":row["key"],"checked_at":at.isoformat()}
            if row.get("held_until"):
                verdict.update(held_until=row["held_until"],due_before_quiet_hours=row["due_before_quiet_hours"])
            if row.get("held_until_delivery"):
                verdict["held_until_delivery"] = row["held_until_delivery"]
            if item is None or item["status"] not in OPEN or item["updated"]!=row["updated"]:
                verdict["state"]="settled_or_revised"
            else:
                due,override=schedule_for(item,timing)
                if due>at:
                    continue
                start=datetime.fromisoformat(item["updated"])
                deadline=datetime.fromisoformat(item["deadline"]) if item.get("deadline") else None
                release=quiet_release(due,quiet_hours)
                if release>due and (deadline is None or deadline>=release):
                    if at<release and not (not override and any(start<=time<=at for time in verified_activity)):
                        if row.get("held_until")!=release.isoformat():
                            row.update(held_until=release.isoformat(),due_before_quiet_hours=due.isoformat())
                            save(entry,row)
                            sent.append({**verdict,"state":"quiet_held","held_until":row["held_until"],
                                         "due_before_quiet_hours":row["due_before_quiet_hours"]})
                        continue
                    due=release
                batch_at = next_delivery(due, deliver_at) if deliver_at else None
                delivery_override = bool(batch_at and deadline and deadline < batch_at)
                if batch_at and not delivery_override:
                    due = batch_at
                    if at < due and not (not override and any(start <= time <= at for time in verified_activity)):
                        if row.get("held_until_delivery") != due.isoformat():
                            row["held_until_delivery"] = due.isoformat()
                            save(entry, row)
                            sent.append({**verdict, "state": "batch_held", "held_until_delivery": due.isoformat()})
                        continue
                if deadline and deadline<at:
                    verdict["state"]="expired"
                elif not override and any(start<=time<=min(at,due) for time in verified_activity):
                    verdict["state"]="owner_active"
                elif override and (item["key"],deadline) in near_deadlines:
                    verdict["state"]="deadline_already_notified"
                else:
                    tick=Incoming(id="notice-"+entry.stem,topic=topic,at=at,kind="tick",text="")
                    reason="near" if override else ("new" if item["updated"]==item["since"] else "changed")
                    verdict.update(state="notified",deadline_override=override,notice=render_notice(item,reason,tick))
                    if batch_at:
                        if delivery_override:
                            verdict["delivery_deadline_override"] = True
                        else:
                            verdict["batch_at"] = batch_at.isoformat()
                    if override:
                        near_deadlines.add((item["key"],deadline))
            save(done,verdict)
            entry.unlink()
            sent.append(verdict)
    return sent


def job_notices(topic, label, at, checks):
    """Present the due item receipts as one notice for this job check."""
    notices=[row["notice"] for row in checks if "notice" in row]
    if len(notices)<2:
        return notices
    bundle={
        "event":"notice-group-"+fingerprint([topic,at.isoformat(),[row["event"] for row in notices]])[:24],
        "topic":topic,"at":at.isoformat(),"reason":"grouped",
        "items":[row["item"] for row in notices],"item_notices":notices,
        "text":f"{label or topic} · 알림 {len(notices)}건\n\n"+"\n\n".join(row["text"] for row in notices),
    }
    return [bundle]


def delivery_messages(checks_by_topic, snapshot, labels, *, unassigned=0):
    """Collect item receipts for one check into urgent job messages and scheduled batches."""
    at = datetime.fromisoformat(snapshot["at"])
    batches = {}
    messages = []
    for topic, checks in checks_by_topic.items():
        direct = []
        for check in checks:
            if "notice" not in check:
                continue
            if slot := check.get("batch_at"):
                batches.setdefault(slot, {}).setdefault(topic, []).append(check)
            else:
                direct.append(check)
        messages.extend(job_notices(topic, labels.get(topic), at, direct))
    for slot, topics in sorted(batches.items()):
        heading = datetime.fromisoformat(slot).strftime("%m/%d %H:%M")
        groups = []
        for topic, checks in sorted(topics.items()):
            notices = [check["notice"] for check in checks]
            groups.append({"topic": topic, "label": labels.get(topic, topic), "notices": notices})
        sections = [f"{group['label']}\n\n" + "\n\n".join(n["text"] for n in group["notices"])
                    for group in groups]
        body = "\n\n".join([f"{heading} · 모아 보는 알림", *sections,
                             standing_text(snapshot, labels, markdown=False, counts_only=True,
                                           unassigned=unassigned).strip()])
        messages.append({"reason": "batch", "at": snapshot["at"], "batch_at": slot,
                         "jobs": groups, "text": body})
    return messages
