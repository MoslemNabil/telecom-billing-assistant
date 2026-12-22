# app/services/agent.py
"""The telecom billing agent: the model picks tools, our code runs them, within strict limits."""
import json
import logging
import re
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import date

from fastapi.concurrency import iterate_in_threadpool

from app.core.config import Settings
from app.core.enums import EventKind, Role, ToolName
from app.core.errors import NotFoundError
from app.db.models import Chat, ChatMessage
from app.prompts.loader import Prompt
from app.providers.llm.openai_compatible import LLMReply, OpenAICompatibleLLM, ToolCall
from app.repositories.chats import ChatRepository
from app.services.tools import SPECS, TOOLS, TelecomTools, as_json

logger = logging.getLogger(__name__)

ARABIC = re.compile("[ء-ي]")
YES = {"yes", "y", "ok", "okay", "sure", "confirm", "نعم", "أيوه", "ايوه", "تمام", "موافق", "أكيد", "اكيد"}
DONT_KNOW = {
    "en": "I don't know. I can't confirm that from the available billing records or policy documents.",
    "ar": "لا أعرف. لا أستطيع تأكيد ذلك من سجلات الفوترة أو مستندات السياسات المتاحة.",
}
GAVE_UP = {
    "en": "Sorry, I couldn't finish this. Please try again, or ask for a human callback.",
    "ar": "عذرًا، لم أستطع إكمال طلبك. حاول مرة أخرى، أو اطلب معاودة اتصال من أحد الموظفين.",
}
WAITING = {
    "status": "waiting_for_customer",
    "message": "Nothing is changed yet. The customer is asked to confirm.",
}

READING = {"en": "Reading your message…", "ar": "أقرأ رسالتك…"}
THINKING = {"en": "Reading what I found…", "ar": "أراجع ما وجدته…"}
DOING = {
    "en": {
        ToolName.GET_BILL_DETAILS: "Looking up your bill…",
        ToolName.SEARCH_POLICY_DOCS: "Searching the policy documents…",
        ToolName.CHECK_OFFER_ELIGIBILITY: "Checking the offer rules…",
        ToolName.GET_USAGE_SUMMARY: "Reviewing your usage…",
        ToolName.CHECK_AGENT_AVAILABILITY: "Checking callback times…",
        ToolName.BOOK_AGENT_CALLBACK: "Preparing the callback request…",
        ToolName.CANCEL_AGENT_CALLBACK: "Preparing the cancellation…",
    },
    "ar": {
        ToolName.GET_BILL_DETAILS: "أراجع فاتورتك…",
        ToolName.SEARCH_POLICY_DOCS: "أبحث في السياسات والشروط…",
        ToolName.CHECK_OFFER_ELIGIBILITY: "أراجع شروط أهلية العرض…",
        ToolName.GET_USAGE_SUMMARY: "أراجع استخدامك…",
        ToolName.CHECK_AGENT_AVAILABILITY: "أراجع مواعيد معاودة الاتصال…",
        ToolName.BOOK_AGENT_CALLBACK: "أجهّز طلب معاودة الاتصال…",
        ToolName.CANCEL_AGENT_CALLBACK: "أجهّز الإلغاء…",
    },
}
SAVING = {"en": "Saving the change…", "ar": "أحفظ التغيير…"}


def is_yes(text: str) -> bool:
    """Does the customer's message start with a yes? ("yes", "Yes, do it", "نعم")"""
    words = re.findall(r"\w+", text.lower())
    return bool(words) and words[0] in YES


def assistant_message(text: str, calls: list[ToolCall]) -> dict:
    message = {"role": Role.ASSISTANT, "content": text}
    if calls:
        message["tool_calls"] = [
            {"id": call.id, "type": "function", "function": {"name": call.name, "arguments": call.arguments}}
            for call in calls
        ]
    return message


def tool_message(call: ToolCall, result: str) -> dict:
    return {"role": Role.TOOL, "tool_call_id": call.id, "content": result}


def as_message(row: ChatMessage) -> dict:
    message = {"role": row.role, "content": row.content}
    if row.tool_calls:
        message["tool_calls"] = row.tool_calls
    if row.tool_call_id:
        message["tool_call_id"] = row.tool_call_id
    return message


def _token_pieces(text: str, size: int = 80) -> list[str]:
    """Split a verified answer for the existing SSE token event."""
    return [text[start:start + size] for start in range(0, len(text), size)]


@dataclass
class Turn:
    """Everything that happens between one customer message and our reply."""
    messages: list[dict]
    new: list[dict] = field(default_factory=list)
    tools_used: list[str] = field(default_factory=list)

    def add(self, message: dict) -> None:
        self.messages.append(message)
        self.new.append(message)


@dataclass(frozen=True)
class Event:
    kind: EventKind
    data: dict


def done(reply: str, *, waiting: bool = False, citations: list[dict] | None = None) -> Event:
    return Event(
        EventKind.DONE,
        {
            "reply": reply,
            "waiting_for_confirmation": waiting,
            "citations": citations or [],
        },
    )


@dataclass(frozen=True)
class AgentReply:
    conversation_id: uuid.UUID
    text: str
    waiting_for_confirmation: bool
    tools_used: list[str]
    citations: list[dict] = field(default_factory=list)
    changed: dict | None = None


class AgentService:
    """One customer message in, one grounded reply out, with guarded callback changes."""

    def __init__(
        self,
        llm: OpenAICompatibleLLM,
        prompt: Prompt,
        tools: TelecomTools,
        memory: ChatRepository,
        settings: Settings,
    ):
        self.llm = llm
        self.prompt = prompt
        self.tools = tools
        self.memory = memory
        self.settings = settings

    async def chat(
        self,
        conversation_id: uuid.UUID | None,
        text: str,
        customer_id: uuid.UUID | None = None,
    ) -> AgentReply:
        """The whole reply at once: run the stream and keep its last event."""
        final = None
        async for event in self.stream(conversation_id, text, customer_id):
            if event.kind == EventKind.DONE:
                final = event.data
        return AgentReply(
            uuid.UUID(final["conversation_id"]),
            final["reply"],
            final["waiting_for_confirmation"],
            final["tools_used"],
            final.get("citations", []),
            final.get("changed"),
        )

    async def stream(
        self,
        conversation_id: uuid.UUID | None,
        text: str,
        customer_id: uuid.UUID | None = None,
    ) -> AsyncIterator[Event]:
        """One customer message in; events out while the agent works. The last one is DONE."""
        language = "ar" if ARABIC.search(text) else "en"
        if conversation_id is None:
            if customer_id is None:
                raise ValueError("customer_id is required to start a new chat")
            chat = await self.memory.start(customer_id, language)
        else:
            chat = await self.memory.get(conversation_id)
            if chat is None:
                raise NotFoundError(f"There is no chat {conversation_id}. Start a new one.")
            if customer_id is not None and chat.customer_id != customer_id:
                raise NotFoundError(f"There is no chat {conversation_id}. Start a new one.")

        self.tools.bind_customer(chat.customer_id)
        stored = await self.memory.recent(chat.id, self.settings.AGENT_HISTORY_MESSAGES)
        history = [as_message(message) for message in stored]
        while history and history[0]["role"] != Role.USER:
            history.pop(0)  # never start with a tool result whose call was cut off

        turn = Turn(
            messages=[
                self.prompt.system(
                    today=date.today().isoformat(),
                    customer_id=str(chat.customer_id),
                ),
                *history,
            ]
        )
        turn.add(self.prompt.user(message=text))

        # A pending callback change runs only after a later explicit yes. Any other
        # message drops it and the model must gather the details again.
        changed = None
        pending, chat.pending_action = chat.pending_action, None
        if pending and pending.get("customer_id") not in (None, str(chat.customer_id)):
            pending = None
        if pending and is_yes(text):
            yield Event(EventKind.STATUS, {"text": SAVING[language]})
            call = ToolCall(id=pending["id"], name=pending["tool"], arguments=pending["arguments"])
            turn.add(assistant_message("", [call]))
            result = await self.tools.run(call)
            turn.add(tool_message(call, result))
            turn.tools_used.append(call.name)
            parsed = json.loads(result)
            if "error" not in parsed:
                changed = {"result": parsed, "details": pending["details"]}

        reply, waiting, citations = GAVE_UP[language], False, []
        async for event in self.loop(turn, chat, language):
            if event.kind == EventKind.DONE:
                reply = event.data["reply"]
                waiting = event.data["waiting_for_confirmation"]
                citations = event.data.get("citations", [])
            else:
                yield event

        final_message = {"role": Role.ASSISTANT, "content": reply}
        turn.add(final_message)
        for message in turn.new:
            is_final = message is final_message
            self.memory.add(
                chat.id,
                message,
                citations=citations if is_final else None,
                grounding_status=("verified" if citations else "refused") if is_final else None,
            )
        await self.memory.save()
        yield Event(
            EventKind.DONE,
            {
                "conversation_id": str(chat.id),
                "reply": reply,
                "waiting_for_confirmation": waiting,
                "tools_used": turn.tools_used,
                "citations": citations,
                "changed": changed,
            },
        )

    async def loop(
        self,
        turn: Turn,
        chat: Chat,
        language: str,
    ) -> AsyncIterator[Event]:
        tokens = 0
        for step in range(1, self.settings.AGENT_MAX_STEPS + 1):
            first = step == 1 and not turn.tools_used
            yield Event(EventKind.STATUS, {"text": READING[language] if first else THINKING[language]})
            reply = None
            # Buffer model text: only a citation-checked answer is sent as TOKEN events.
            async for piece in iterate_in_threadpool(self.llm.stream(turn.messages, SPECS)):
                if isinstance(piece, LLMReply):
                    reply = piece
            if reply is None:
                yield done(GAVE_UP[language])
                return
            tokens += reply.tokens_in + reply.tokens_out

            if not reply.tool_calls:
                raw = (reply.text or "").strip()
                if raw and self.tools.ledger.is_grounded(raw):
                    citations = self.tools.ledger.checked_sources(raw)
                    if citations:
                        yield Event(EventKind.SOURCES, {"sources": citations})
                        for piece in _token_pieces(raw):
                            yield Event(EventKind.TOKEN, {"text": piece})
                        yield done(raw, citations=citations)
                        return
                logger.info("Rejected an answer without valid evidence citations")
                fallback = DONT_KNOW[language]
                for piece in _token_pieces(fallback):
                    yield Event(EventKind.TOKEN, {"text": piece})
                yield done(fallback)
                return

            turn.add(assistant_message(reply.text, reply.tool_calls))
            for call in reply.tool_calls:
                logger.info("Step %d: the model asks for %s", step, call.name)
                turn.tools_used.append(call.name)
                yield Event(
                    EventKind.STATUS,
                    {"text": DOING[language].get(call.name, THINKING[language])},
                )
                tool = TOOLS.get(call.name)
                if tool is not None and tool.writes:
                    result = await self.propose(call, chat, language)
                else:
                    result = await self.tools.run(call)
                turn.add(tool_message(call, result))

            if chat.pending_action:
                pending = chat.pending_action
                citations = pending.get("citations", [])
                if citations:
                    yield Event(EventKind.SOURCES, {"sources": citations})
                yield Event(
                    EventKind.CONFIRM,
                    {
                        "text": pending["confirm"],
                        "details": pending["details"],
                        "action": pending["tool"],
                    },
                )
                yield done(pending["confirm"], waiting=True, citations=citations)
                return
            if tokens > self.settings.AGENT_TOKEN_BUDGET:
                logger.warning(
                    "Stopped: this message used %d tokens (budget %d)",
                    tokens,
                    self.settings.AGENT_TOKEN_BUDGET,
                )
                yield done(GAVE_UP[language])
                return

        logger.warning("Stopped after %d steps without an answer", self.settings.AGENT_MAX_STEPS)
        yield done(GAVE_UP[language])

    async def propose(self, call: ToolCall, chat: Chat, language: str) -> str:
        """Never execute a write when the model asks: store its exact preview and wait."""
        if chat.pending_action:
            return as_json({"error": "One change at a time. Wait for the customer's answer first."})
        preview = await self.tools.preview(call, language)
        if "error" in preview:
            return as_json(preview)
        citations = self.tools.ledger.add_many(preview.get("evidence", []))
        chat.pending_action = {
            "id": str(uuid.uuid4()),
            "tool": call.name,
            "arguments": preview["arguments"],
            "confirm": preview["confirm"],
            "details": preview["details"],
            "citations": citations,
            "customer_id": str(chat.customer_id),
        }
        return as_json(WAITING)
