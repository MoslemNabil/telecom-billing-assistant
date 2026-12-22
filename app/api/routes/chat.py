# app/api/routes/chat.py
import logging
from collections.abc import AsyncIterator

from fastapi import APIRouter
from fastapi.sse import EventSourceResponse, ServerSentEvent

from app.api.dependencies import AgentServiceDep, BillingServiceDep
from app.api.schemas.chat import ChatRequest
from app.api.schemas.errors import INVALID_INPUT, ErrorResponse
from app.core.enums import EventKind
from app.core.errors import AppError

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/chat", tags=["chat"], responses=INVALID_INPUT)


def _done_error(code: str, message: str) -> dict:
    """The HTTP error envelope, delivered inside the final SSE `done` event."""
    return {"error": {"code": code, "message": message, "details": []}}


@router.post("/stream", response_class=EventSourceResponse)
async def chat_stream(
    request: ChatRequest,
    agent: AgentServiceDep,
    billing: BillingServiceDep,
) -> AsyncIterator[ServerSentEvent]:
    """Stream the telecom agent with: status, token, sources, confirm and done.

    The phone travels in the JSON body and resolves the customer; it never appears
    in the URL or query string. Once streaming starts, HTTP status is already 200,
    so failures are the terminal `done` event containing the usual error envelope.
    """
    try:
        customer = await billing.get_customer_by_phone(request.phone)
        async for event in agent.stream(
            request.conversation_id,
            request.message,
            customer.id,
        ):
            yield ServerSentEvent(event=event.kind, data=event.data)
    except AppError as error:
        yield ServerSentEvent(
            event=EventKind.DONE,
            data=_done_error(error.code, error.message),
        )
    except Exception:
        logger.exception("The chat stream failed")
        yield ServerSentEvent(
            event=EventKind.DONE,
            data=_done_error("internal_error", "Something went wrong on our side."),
        )
