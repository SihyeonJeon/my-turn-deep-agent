"""Route a screened Slack report using its parsed thread ID."""
from collections import defaultdict
import re


def route_report(thread_id, text, topics):
    """Keep an unlinked report under its header, outside every job."""
    topic=topics.get(thread_id) if thread_id else None
    if topic:
        return topic,None
    match=re.match(r"^\s*(\[[^\[\]\n]{1,90}\])",text)
    return None,match.group(1) if match else "[태그 없음]"


def render_unassigned(reports):
    groups=defaultdict(list)
    for report in reports:
        if tag:=report.get("unassigned_tag"):
            title=next((line.strip() for line in report["text"].splitlines() if line.strip()),"")
            groups[tag].append(f"- {report['at']} · {title[:300]}")
    lines=["# 배정되지 않은 보고"]
    for tag,entries in sorted(groups.items()):
        lines.extend(["",f"## {tag}","",*entries])
    return "\n".join(lines)+"\n"
