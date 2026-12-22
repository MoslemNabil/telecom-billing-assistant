# app/api/dependencies.py
from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.repositories.chats import ChatRepository
from app.repositories.chunks import ChunkRepository
from app.services.agent import AgentService
from app.services.billing import BillingService
from app.services.callbacks import CallbackService
from app.services.search import SearchService
from app.services.tickets import TicketService
from app.services.tools import TelecomTools


async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    """One database session per request, closed when the request ends."""
    async with request.app.state.sessions() as session:
        yield session


async def get_memory_session(request: Request) -> AsyncIterator[AsyncSession]:
    """A second session only for chat memory, so saving messages never mixes with a callback write."""
    async with request.app.state.sessions() as session:
        yield session


SettingsDep = Annotated[Settings, Depends(get_settings)]
SessionDep = Annotated[AsyncSession, Depends(get_session)]
MemorySessionDep = Annotated[AsyncSession, Depends(get_memory_session)]


def get_billing_service(session: SessionDep) -> BillingService:
    return BillingService(session)


BillingServiceDep = Annotated[BillingService, Depends(get_billing_service)]


def get_callback_service(session: SessionDep) -> CallbackService:
    return CallbackService(session)


CallbackServiceDep = Annotated[CallbackService, Depends(get_callback_service)]


def get_ticket_service(session: SessionDep) -> TicketService:
    return TicketService(session)


TicketServiceDep = Annotated[TicketService, Depends(get_ticket_service)]


def get_search_service(request: Request, session: SessionDep, settings: SettingsDep) -> SearchService:
    # The two search models are loaded once at startup and shared; the repository is per request.
    state = request.app.state
    return SearchService(ChunkRepository(session), state.embeddings, state.reranker, settings)


SearchServiceDep = Annotated[SearchService, Depends(get_search_service)]


def get_agent_service(
    request: Request,
    session: SessionDep,
    billing: BillingServiceDep,
    callbacks: CallbackServiceDep,
    search: SearchServiceDep,
    memory: MemorySessionDep,
    settings: SettingsDep,
) -> AgentService:
    state = request.app.state
    tools = TelecomTools(session, billing, callbacks, search, settings)
    return AgentService(
        state.llm,
        state.agent_prompt,
        tools,
        ChatRepository(memory),
        settings,
    )


AgentServiceDep = Annotated[AgentService, Depends(get_agent_service)]
