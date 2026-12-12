"""Route a screened Slack report using its parsed thread ID."""
from collections import defaultdict
from datetime import datetime
import re
from typing import Literal

from pydantic import BaseModel, Field


class SlackReport(BaseModel):
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,79}$")
    kind: Literal["slack_report"]
    at: datetime
    thread_id: str | None = None
    text: str = Field(max_length=4500)


def route_report(thread_id, text, topics):
    """Keep an unlinked report under its header, outside every job."""
    topic=topics.get(thread_id) if thread_id else None
    if topic:
        return topic,None
    match=re.match(r"^\s*(\[[^\[\]\n]{1,90}\])",text)
    return None,match.group(1) if match else "[태그 없음]"


def render_unassigned(reports, *, markdown=True):
    groups=defaultdict(list)
    for report in reports:
        if tag:=report.get("unassigned_tag"):
            detail=report["text"].lstrip().removeprefix(tag).lstrip()
            title=next((line.strip() for line in detail.splitlines() if line.strip()),"")
            groups[tag].append(f"- {report['at']} · {title[:300]}")
    lines=[f"{'# ' if markdown else ''}배정되지 않은 보고"]
    for tag,entries in sorted(groups.items()):
        lines.extend(["",f"{'## ' if markdown else ''}{tag}","",*entries])
    return "\n".join(lines)+"\n"
