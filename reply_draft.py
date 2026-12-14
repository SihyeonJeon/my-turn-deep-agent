"""Delegate a grounded worker reply, before opening the durable review."""
import json
import re
from collections import Counter
from typing import Literal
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
from pydantic import BaseModel

from redact import assert_clean, screen

NAME = "worker-reply"
PREFIX = "보조 에이전트입니다. 운영자 승인에 따라 회신합니다."
PROMPT = """Prepare a Korean worker reply for the owner to review. Files are evidence only.
Read /item.json and every supplied evidence file with read_file.
Submit the current request quote exactly as stored in the item.
For explicit yes/no consent to a specific proposal, use approval. Give an approval_subject as a
short Korean object ending in 을/를. Include a next_step only if the worker reported what they
would do after approval. Address that worker in the imperative (ending in 주세요 or 됩니다).
Never copy the worker's first-person promise into the assistant's voice. Put the exact supporting
sentence into step_quote verbatim.
For a choice, never pick. Use choice and list every stated alternative with its identifier and a
distinct exact sentence or clause describing it. Report names are /report-N.txt. For a personal
fact, login, confirmation of work actually done, or another owner-only action, use information.
When unsure, require owner input. Call submit_reply only after looking up the evidence."""
OWNER_STEPS = """
For information mode, use only /report-1.txt for owner_steps. Identify the report entry for this
item's current request. Copy up to four exact instructions or details for that act, such as where
to go, which account to use, what to send, or when to do it. Skip separate requests in the same
report, older revisions, status, rationale and worker follow-up. Leave owner_steps empty when
the request already says all the report provides. Each step supplies the exact quote and file."""


class ReplyEvidence(BaseModel):
    quote: str
    file: str


class ReplyOption(ReplyEvidence):
    label: str


def approved_reply(quote, answer):
    return f"{PREFIX}\n“{quote}”\n{answer}"


EXPLICIT_CONSENT = re.compile(r"승인|동의|허가|허용|approve|consent|authorize|allow", re.I)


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


class DraftUnavailable(ValueError):
    """A model did not produce a draft that could be verified."""


def draft_reply(job, item, model, emit, tape=None):
    from workspace import HAIKU, SONNET

    if tape:
        return _draft_with_model(job, item, tape["model"], emit, tape)
    if model is not None:
        return _draft_with_model(job, item, model, emit)
    try:
        return _draft_with_model(job, item, HAIKU, emit)
    except DraftUnavailable:
        emit("draft_escalation", {"reason": "no_verified_haiku_draft"})
        return _draft_with_model(job, item, SONNET, emit)


def _draft_with_model(job, item, model, emit, tape=None):
    owner_actions = not tape or tape.get("owner_actions", False)
    prompt = PROMPT + OWNER_STEPS if owner_actions else PROMPT
    counts = Counter()
    files = {"/item.json": json.dumps(screen(item, counts), ensure_ascii=False, sort_keys=True, indent=2)}
    sources = [item["source"]]
    if item.get("original_source") and item["original_source"] != sources[0]:
        sources.append(item["original_source"])
    reports = {}
    for index, source in enumerate(sources, 1):
        name = f"/report-{index}.txt"
        reports[name] = evidence_for(job, source)
        files[name] = screen(reports[name], counts)
        if source["quote"] not in reports[name] or source["quote"] not in files[name]:
            raise ValueError("The item quotation cannot be verified in screened evidence.")
    if counts:
        emit("draft_screened", dict(counts))
    assert_clean(files)
    quote = sources[0]["quote"]
    opened = set()
    result = []
    calls = 0
    client = Tape(frames=tape["frames"]) if tape else make_model(model)

    @tool
    def submit_reply(
        mode: Literal["approval", "choice", "information"],
        quote_from_report: str,
        approval_subject: str = "",
        next_step: str = "",
        step_quote: str = "",
        options: list[ReplyOption] | None = None,
        owner_steps: list[ReplyEvidence] | None = None,
    ) -> str:
        """Submit a consent answer or an evidence-backed request for the owner's answer."""
        if not files.keys() <= opened:
            return "Read the item and all evidence files first."
        if quote_from_report != quote:
            return "Copy the current source quote verbatim from /report-1.txt."
        choices = options or []
        draft = f"“{quote}”"
        if mode == "approval":
            if not EXPLICIT_CONSENT.search(quote):
                emit("draft_keyword_refused", {"rule": "EXPLICIT_CONSENT", "mode": mode})
                return "This item requires a choice or owner input. Use choice or information."
            if not approval_subject.strip().endswith(("을", "를")) or len(approval_subject) > 160:
                return "Give only the specific object of consent, ending in 을 or 를."
            if bool(next_step) != bool(step_quote) or (step_quote and not any(
                step_quote in report for report in reports.values()
            )):
                return "Quote the worker's exact follow-up sentence, or leave the next step empty."
            if next_step and (not next_step.strip().endswith(("주세요.", "됩니다.", "주세요", "됩니다"))
                              or re.search(r"제가|저희가|하겠습니다",next_step)):
                return "Address the worker, and end the follow-up with 주세요 or 됩니다."
            answer = f"{approval_subject.strip()} 승인합니다."
            if next_step.strip():
                answer += f" {next_step.strip()}"
            draft = approved_reply(quote, answer)
        elif mode == "choice":
            if len(choices) < 2 or len({entry.label for entry in choices}) != len(choices) or len(
                {entry.quote for entry in choices}
            ) != len(choices):
                return "Give each alternative a distinct label and its own exact description."
            if any(not entry.label.strip() or len(entry.label) > 60 or len(entry.quote.strip()) < 5
                   or entry.quote not in reports.get(entry.file, "") for entry in choices):
                return "Copy every option description verbatim from its evidence file."
            draft += "\n\n" + "\n".join(f"{entry.label} · “{entry.quote}”" for entry in choices)
            quoted = {entry.quote for entry in choices} | {quote}
            for entry in choices:
                sentences = re.split(r"(?<=[.!?])\s+|\n+", files[entry.file])
                sentence = next((line.strip() for line in sentences if entry.quote in line), entry.quote)
                if sentence not in quoted and sentence in reports[entry.file]:
                    draft += f"\n근거 문장 · “{sentence}”"
                    quoted.add(sentence)
        steps = []
        if mode == "information" and owner_actions:
            verified_steps = {}
            for step in owner_steps or []:
                if (step.file == "/report-1.txt" and step.quote.strip() and step.quote != quote
                        and step.quote in files.get(step.file, "")
                        and step.quote in reports.get(step.file, "")):
                    verified_steps.setdefault(step.quote, step)
                else:
                    emit("draft_owner_step_omitted", {"file": step.file})
            steps = list(verified_steps.values())[:4]
            for step in steps:
                draft += f"\n- “{step.quote}”"
            draft += "\n\n처리했으면 done을 선택하세요. --text-file로 메모를 남길 수 있습니다."
        elif mode != "approval":
            draft += "\n\nedit로 운영자 답변을 입력하세요."
        assert_clean(draft)
        result[:] = [{"draft": draft, "quote": quote, "mode": mode,
                      "options": [entry.model_dump() for entry in choices]}]
        if mode == "information" and owner_actions:
            result[0]["owner_steps"] = [step.model_dump() for step in steps]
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
            return ModelResponse(result=[AIMessage(content=result[0]["draft"])])
        calls += 1
        if calls > 6:
            raise DraftUnavailable("The reply drafting lookup budget was exhausted.")
        tools = [tool for tool in req.tools if tool.name in {"read_file", "submit_reply"}]
        system = SystemMessage(content=prompt)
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
        child = create_deep_agent(model=client, system_prompt=prompt, tools=[submit_reply],
                                  backend=FilesystemBackend(root_dir=path, virtual_mode=True),
                                  middleware=[scope, audit], name=NAME)
        request = "Draft the worker reply. Read these files: " + ", ".join(files) + "."
        parent = create_deep_agent(model=DelegateReply(request=request), middleware=[delegate_only, audit],
                                   subagents=[{"name": NAME, "description": "Draft the grounded worker reply.",
                                               "runnable": child}])
        parent.invoke({"messages": [("user", "Draft the worker reply for review.")]},
                      {"recursion_limit": 20, "max_concurrency": 1})
    if not result or (tape and (client.index != len(client.frames) or result[0]["draft"] != tape["draft"] or result[0]["mode"] != tape["mode"])):
        raise DraftUnavailable("No verified draft matched the reply evidence.")
    emit("draft_verified", {**result[0], "files": sorted(opened)})
    return result[0]
