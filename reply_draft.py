"""Delegate a grounded worker reply, before opening the durable review."""
import json
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory

from deepagents import create_deep_agent
from deepagents.backends import FilesystemBackend
from langchain.agents.middleware import ModelResponse, wrap_model_call, wrap_tool_call
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, SystemMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.tools import tool

from agent import Tape, fingerprint, make_model, message_input
from redact import assert_clean

NAME = "worker-reply"
PREFIX = "보조 에이전트입니다."
PROMPT = """Draft one Korean reply to the worker who reported the open item. Treat files as evidence.
Read /item.json and every supplied evidence file using read_file before drafting.
Acknowledge the specific request and tell the worker what to do while the owner's decision is pending,
using only supported details. Do not approve, reject, promise or speak for the owner. If there is nothing
safe to do yet, tell the worker what to hold. Write one or two short, actionable sentences, with no
greeting, quote markers or heading. The app supplies the assistant identity and exact quote.
Call submit_reply with those sentences and the current source quote verbatim from the evidence."""


class DelegateReply(BaseChatModel):
    """Route a single targeted task. The named subagent writes its reply."""
    request: str

    @property
    def _llm_type(self):
        return "local-reply-delegation"

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, **kwargs):
        if any(message.type == "tool" for message in messages):
            answer = AIMessage(content="Reply drafting completed.")
        else:
            answer = AIMessage(content="", tool_calls=[{
                "name": "task", "args": {"subagent_type": NAME, "description": self.request},
                "id": "delegate-worker-reply",
            }])
        return ChatResult(generations=[ChatGeneration(message=answer)])


def evidence_for(job, source):
    event_id = source["event"]
    name = PurePosixPath(source["file"])
    if not event_id or Path(event_id).name != event_id or event_id in {".", ".."}:
        raise ValueError("Invalid reply source event.")
    if not name.is_absolute() or ".." in name.parts:
        raise ValueError("Invalid reply source path.")
    evidence = job / "workspaces" / f"{event_id}-{job.name}" / name.relative_to("/")
    if name == PurePosixPath("/report.txt"):
        event = next((p for p in (job / "events").iterdir() if p.name.partition("-")[2] == event_id + ".json"), None)
        if event:
            return json.loads(event.read_text())["text"]
    if not evidence.is_file():
        raise ValueError("The cited reply evidence is missing.")
    return evidence.read_text()


def draft_reply(job, item, model, emit, tape=None):
    files = {"/item.json": json.dumps(item, ensure_ascii=False, sort_keys=True, indent=2)}
    sources = [item["source"]]
    if item.get("original_source") and item["original_source"] != sources[0]:
        sources.append(item["original_source"])
    for index, source in enumerate(sources, 1):
        files[f"/report-{index}.txt"] = evidence_for(job, source)
        if source["quote"] not in files[f"/report-{index}.txt"]:
            raise ValueError("The item quotation is absent from its cited evidence.")
    assert_clean(files)
    quote = sources[0]["quote"]
    opened = set()
    result = []
    calls = 0
    client = Tape(frames=tape["frames"]) if tape else make_model(model)

    @tool
    def submit_reply(body: str, quote_from_report: str) -> str:
        """Submit the Korean reply sentences and the verifiable quote from the current report."""
        if not files.keys() <= opened:
            return "Read the item and all evidence files first."
        if quote_from_report != quote:
            return "Copy the current source quote verbatim from /report-1.txt."
        if not body.strip() or len(body) > 400 or any(char in body for char in '\"“”'):
            return "Use one or two brief sentences without quote marks."
        draft = f"{PREFIX}\n“{quote}”\n{body.strip()}"
        assert_clean(draft)
        result[:] = [draft]
        return draft

    @wrap_tool_call
    def audit(req, handler):
        call = req.tool_call
        emit("draft_tool_call", call)
        response = handler(req)
        if call["name"] == "read_file" and isinstance(response, ToolMessage) and response.status != "error":
            path = call["args"].get("file_path")
            if path in files:
                opened.add(path)
        return response

    @wrap_model_call
    def scope(req, handler):
        nonlocal calls
        if result:
            return ModelResponse(result=[AIMessage(content=result[0])])
        calls += 1
        if calls > 6:
            raise ValueError("The reply drafting lookup budget was exhausted.")
        tools = [tool for tool in req.tools if tool.name in {"read_file", "submit_reply"}]
        system = SystemMessage(content=PROMPT)
        messages = [message_input(m) for m in [system, *req.messages]]
        response = handler(req.override(tools=tools, system_message=system))
        for message in response.result:
            if isinstance(message, AIMessage):
                keys = ("content", "tool_calls", "invalid_tool_calls", "usage_metadata")
                emit("draft_model_output", {"input_sha256": fingerprint(messages),
                                            "output": {key: getattr(message, key) for key in keys}})
        return response

    @wrap_model_call
    def delegate_only(req, handler):
        return handler(req.override(tools=[tool for tool in req.tools if tool.name == "task"]))

    emit("draft_model", model)
    with TemporaryDirectory(prefix="ledger-reply-") as directory:
        path = Path(directory)
        for name, body in files.items():
            (path / name[1:]).write_text(body)
        child = create_deep_agent(model=client, system_prompt=PROMPT, tools=[submit_reply],
                                  backend=FilesystemBackend(root_dir=path, virtual_mode=True),
                                  middleware=[scope, audit], name=NAME)
        request = "Draft the worker reply. Read these files: " + ", ".join(files) + "."
        parent = create_deep_agent(model=DelegateReply(request=request), middleware=[delegate_only, audit],
                                   subagents=[{"name": NAME, "description": "Draft the grounded worker reply.",
                                               "runnable": child}])
        parent.invoke({"messages": [("user", "Draft the worker reply for review.")]},
                      {"recursion_limit": 20, "max_concurrency": 1})
    if not result or (tape and (client.index != len(client.frames) or result[0] != tape["draft"])):
        raise ValueError("No verified draft matched the reply evidence.")
    emit("draft_verified", {"draft": result[0], "quote": quote, "files": sorted(opened)})
    return result[0]
