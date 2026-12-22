# app/repositories/chats.py
"""Persistence for the telecom chat transcript (the agent's memory)."""
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Chat, ChatMessage


class ChatRepository:
    """Every database question about chats and their messages."""

    def __init__(self, session: AsyncSession):
        self.session = session

    async def start(self, customer_id: uuid.UUID, language: str) -> Chat:
        chat = Chat(id=uuid.uuid4(), customer_id=customer_id, language=language)
        self.session.add(chat)
        await self.session.flush()  # its messages will point at this row
        return chat

    async def get(self, chat_id: uuid.UUID) -> Chat | None:
        return await self.session.get(Chat, chat_id)

    async def recent(self, chat_id: uuid.UUID, limit: int) -> list[ChatMessage]:
        # Newest `limit` messages, then oldest-first: the order the model reads.
        query = (
            select(ChatMessage)
            .where(ChatMessage.chat_id == chat_id)
            .order_by(ChatMessage.id.desc())
            .limit(limit)
        )
        return list(reversed(list(await self.session.scalars(query))))

    def add(
        self,
        chat_id: uuid.UUID,
        message: dict,
        *,
        citations: list | None = None,
        grounding_status: str | None = None,
    ) -> None:
        self.session.add(
            ChatMessage(
                chat_id=chat_id,
                role=message["role"],
                content=message.get("content") or "",
                tool_calls=message.get("tool_calls"),
                tool_call_id=message.get("tool_call_id"),
                citations=citations,
                grounding_status=grounding_status,
            )
        )

    async def save(self) -> None:
        # Everything added in this turn is saved together: all of it, or none of it.
        await self.session.commit()
