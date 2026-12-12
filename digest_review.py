"""Review one job's standing list against source files before its daily digest."""
from datetime import datetime
from pathlib import Path
from typing import Literal

from deepagents import create_deep_agent
from deepagents.backends import FilesystemBackend
from langchain.agents.middleware import ModelResponse, wrap_model_call, wrap_tool_call
from langchain_core.messages import AIMessage, SystemMessage, ToolMessage
from langchain_core.tools import tool
from langsmith import tracing_context
from pydantic import BaseModel, Field

from agent import Tape, fingerprint, make_model, message_input, usage
from redact import assert_clean
from task_ledger import KEY, KST, deadline_found, encode, save

PROMPT = """You are reviewing a single job's daily task list. First plan your work with write_todos. Read /ledger.json, /delegation.txt, and the cited reports, including later reports since an obligation opened. /index.txt lists the time, type and a short preview for each source. Read the relevant /events/ files before quoting them.

Return an assessment for every item key. A required item needs a direct, verifiable consequence of no owner action. Name what stops, falls through, or proceeds contrary to a recorded preference. Cite an exact continuous quote showing the consequence or hard dependency. A recommendation, choice people can reverse, platform review, or work the worker can continue alone is not a required owner action. A stated fallback that actually proceeds is a worker default. State the concrete default and when it takes effect only if the source gives that time. Record a quoted time limit separately if present. A prior action may be complete, explicitly withdrawn, or made unnecessary by newer evidence. A final submission clears its prerequisite, not unrelated work or later replacement work. Mark expired only when a quoted deadline for that specific action has passed. A deadline passing is not completion. If the quote fails to establish the state, mark unclear. Match the correct person, job, card version, and phase.

Use a normalized shared subject only for work explicitly referring to a common external incident or transaction. Include the specific identifier or cross-reference from a read source. Within a job you can mark one item duplicate of another identical required action. Different stages and separate forms or accounts are distinct. Work locally. Submit one assessment batch. Write descriptions in Korean.
"""


class Citation(BaseModel):
    file: str
    quote: str = Field(min_length=4, max_length=240)


class Assessment(BaseModel):
    key: str = Field(pattern=KEY)
    state: Literal["required", "default", "done", "withdrawn", "non_owner", "duplicate", "expired", "unclear"]
    evidence: Citation | None = None
    consequence: str = Field(default="", max_length=220)
    by_when: str = Field(default="", max_length=100)
    deadline_evidence: Citation | None = None
    expires_at: datetime | None = None
    worker_default: str = Field(default="", max_length=180)
    effective: str = Field(default="", max_length=100)
    default_evidence: Citation | None = None
    duplicate_of: str | None = None
    shared_subject: str = Field(default="", max_length=140)
    shared_evidence: Citation | None = None


class Batch(BaseModel):
    items: list[Assessment]


def review_digest(directory: Path, event_id, job, at, standing, events, model_id, emit, recording=None):
    """Return checked dispositions for one timestamped job snapshot."""
    if not standing:
        return {"assessments": {}, "usage": {}, "error": None}
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    relevant = {item["source"]["event"] for item in standing.values()}
    relevant.update(item["original_source"]["event"] for item in standing.values())
    since = min(datetime.fromisoformat(item["since"]) for item in standing.values())
    files = {"/ledger.json": encode(standing)}
    index = []
    for event in events:
        if event.id not in relevant and event.at < since:
            continue
        if event.at > at or event.kind in {"tick", "reference"}:
            continue
        file = f"/events/{event.id}.txt"
        files[file] = f"{event.at.isoformat()} · {event.kind} · {event.source}\n{event.text}"
        index.append(f"{file} {event.at.isoformat()} {event.kind} {' '.join(event.text.split())[:120]}")
        for key, source in event.sources.items():
            path = f"/events/{event.id}-{len(files)}.txt"
            files[path] = source.title+"\n"+source.text
            index.append(f"{path} {event.at.isoformat()} saved source {source.title}")
    files["/index.txt"] = "\n".join(reversed(index))
    if events:
        files["/delegation.txt"] = events[-1].rules
    for name, text in files.items():
        target = directory / name.lstrip("/")
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    emit("digest_input", {"id":event_id,"job":job,"at":at.isoformat(),"keys":sorted(standing),"files":sorted(files)})
    opened, accepted, frames = {}, {}, []
    submitted = False
    calls = 0
    repairs = 0

    def verified(citation):
        return citation and citation.file.startswith("/events/") and citation.quote in opened.get(citation.file, "")

    @tool(args_schema=Batch)
    def submit_digest(**kwargs) -> str:
        """Record each open item's assessed owner dependency with exact source evidence."""
        nonlocal submitted, repairs
        for entry in Batch(**kwargs).items:
            if entry.key not in standing or entry.key in accepted:
                continue
            if entry.state != "unclear" and not verified(entry.evidence):
                emit("digest_discard", {"key":entry.key,"reason":"unverified_evidence"})
                continue
            if entry.state == "required" and not entry.consequence.strip():
                continue
            if entry.state == "default" and (not entry.worker_default.strip() or not verified(entry.default_evidence)):
                continue
            if not verified(entry.deadline_evidence):
                entry.by_when, entry.deadline_evidence = "", None
            if entry.state == "expired" and (entry.expires_at is None or entry.expires_at.utcoffset() is None
                or entry.expires_at>=at or not entry.deadline_evidence
                or not deadline_found(entry.expires_at.astimezone(KST),{"limit":entry.deadline_evidence.quote})):
                continue
            if not verified(entry.default_evidence):
                entry.worker_default, entry.effective, entry.default_evidence = "", "", None
            if not verified(entry.shared_evidence):
                entry.shared_subject, entry.shared_evidence = "", None
            if entry.state == "duplicate" and (
                entry.duplicate_of not in standing or entry.duplicate_of == entry.key
            ):
                continue
            result = entry.model_dump(mode="json")
            assert_clean(result)
            accepted[entry.key] = result
        missing = sorted(set(standing)-set(accepted))
        if missing and repairs == 0:
            repairs += 1
            return "Review still needs these keys. Use continuous quotations from opened event files, or leave them unclear: "+", ".join(missing)
        submitted = True
        return "검토 기록을 저장했습니다."

    @wrap_tool_call
    def trace_tool(request, handler):
        call = request.tool_call
        emit("tool_call", call)
        response = handler(request)
        if isinstance(response, ToolMessage):
            emit("tool_result", message_input(response))
            path = call["args"].get("file_path")
            if call["name"] == "read_file" and path in files and response.status != "error":
                opened[path] = opened.get(path, "")+"\n"+str(response.content)
        return response

    @wrap_model_call
    def trace_model(request, handler):
        nonlocal calls
        if submitted or calls == 8:
            return ModelResponse(result=[AIMessage(content="검토 종료")])
        calls += 1
        tools = [t for t in request.tools if getattr(t,"name",None) in {"read_file","glob","write_todos","submit_digest"}]
        system = SystemMessage(content=PROMPT)
        messages=[message_input(system),*[message_input(m) for m in request.messages]]
        emit("model_input", {"messages":messages,
                             "tools":[t.name for t in tools]})
        result = handler(request.override(system_message=system, tools=tools))
        for message in result.result:
            if isinstance(message, AIMessage):
                frame = {"input_sha256":fingerprint(messages),"output":{k:getattr(message,k) for k in
                                    ("content","tool_calls","invalid_tool_calls","usage_metadata")}}
                emit("model_output",frame)
                frames.append(frame)
        return result

    error = None
    try:
        if recording:
            if recording["review"]!=event_id:
                raise ValueError("Recorded review differs.")
            model_id=recording["model"]
            client=Tape(frames=recording["frames"])
        else:
            client=make_model(model_id)
        with tracing_context(enabled=False):
            agent = create_deep_agent(model=client, system_prompt=PROMPT,
                                      backend=FilesystemBackend(root_dir=directory, virtual_mode=True),
                                      tools=[submit_digest], middleware=[trace_model,trace_tool])
            task = f"Job {job}. Digest as of {at.isoformat()}. Review these keys: {', '.join(standing)}."
            agent.invoke({"messages":[("user",task)]},{"recursion_limit":24,"max_concurrency":1})
        if recording and (client.index!=len(client.frames) or accepted!=recording["assessments"]):
            raise ValueError("Recorded assessments differ.")
    except Exception as failure:
        error = type(failure).__name__
    if not submitted and not error:
        error = "MissingAssessment"
    result = {"assessments":accepted, "usage":usage(frames,model_id), "error":error}
    emit("digest_result", result)
    save(directory/"review.json",result)
    return result
