"""Replay the latest telecom chat from the database, step by step.

    uv run python -m labs.trace                  # newest chat
    uv run python -m labs.trace <chat_id>

For each turn: what the customer said, which tools the model requested (with
sensitive arguments masked), what every tool returned, the agent reply, and its
verified citations. This is how we locate a tool-selection, retrieval or
grounding failure.
"""
import asyncio
import json
import sys
import textwrap
import uuid

from sqlalchemy import select

from app.core.config import get_settings
from app.db.database import make_engine, make_sessions
from app.db.models import Chat, ChatMessage
from app.services.tools import masked

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

WIDTH = 100


def short(text: str, size: int = 300) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= size else text[:size] + " …"


def result_text(content: str) -> str:
    """Short tool output; evidence is shown as its numbered labels."""
    try:
        result = json.loads(content)
    except ValueError:
        return short(content)
    if isinstance(result, dict) and "evidence" in result:
        parts = []
        for item in result["evidence"] or []:
            label = item.get("label") or item.get("source") or item.get("citation") or ""
            parts.append(f"[{item.get('number', '?')}] {short(label, 60)}")
        if not parts:
            return "found no evidence"
        shown = parts[:5]
        extra = len(parts) - len(shown)
        suffix = f" … (+{extra} more)" if extra > 0 else ""
        return "evidence: " + " | ".join(shown) + suffix
    return short(json.dumps(result, ensure_ascii=False, default=str))


def show(label: str, text: str) -> None:
    lines = textwrap.wrap(text, WIDTH - 12) or [""]
    print(f"  {label:<9} {lines[0]}")
    for line in lines[1:]:
        print(f"  {'':<9} {line}")


async def main(chat_id: str | None) -> None:
    engine = make_engine(get_settings().DATABASE_URL)
    async with make_sessions(engine)() as session:
        if chat_id is None:
            chat = await session.scalar(
                select(Chat).order_by(Chat.started_at.desc(), Chat.id.desc()).limit(1)
            )
        else:
            try:
                chat = await session.get(Chat, uuid.UUID(chat_id))
            except ValueError:
                chat = None
        if chat is None:
            raise SystemExit("No such chat.")

        messages = list(
            await session.scalars(
                select(ChatMessage)
                .where(ChatMessage.chat_id == chat.id)
                .order_by(ChatMessage.id)
            )
        )
        chat_data = (
            chat.id,
            chat.customer_id,
            chat.language,
            chat.pending_action,
        )
    await engine.dispose()

    chat_uuid, customer_id, language, pending_action = chat_data
    print(f"Chat {chat_uuid}")
    print(f"Customer {customer_id} · language {language}")

    turn = 0
    for message in messages:
        if message.role == "user":
            turn += 1
            print(f"\nTurn {turn}")
            show("You", message.content)
        elif message.role == "assistant" and message.tool_calls:
            if message.content.strip():
                show("model", message.content)
            for call in message.tool_calls:
                function = call["function"]
                show("model →", f"{function['name']} {masked(function['arguments'])}")
        elif message.role == "tool":
            show("tool ←", result_text(message.content))
        else:
            show("Agent", message.content)
            if message.citations:
                citations = "; ".join(
                    f"[{item.get('number', '?')}] {short(item.get('label', ''), 60)}"
                    for item in message.citations
                )
                show("citations", citations)
            if message.grounding_status and message.grounding_status != "verified":
                show("grounding", message.grounding_status)

    if pending_action:
        print(
            f"\n  (waiting for a yes: {pending_action.get('tool')} — "
            f"{pending_action.get('confirm', '')})"
        )


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else None))
