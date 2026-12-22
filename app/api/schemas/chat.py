import uuid

from pydantic import BaseModel, Field

from app.api.schemas.common import PhoneNumber


class ChatRequest(BaseModel):
    conversation_id: uuid.UUID | None = Field(
        default=None,
        description="Leave it out to start a new chat",
    )
    message: str = Field(
        min_length=1,
        max_length=1000,
        examples=["Why is my current bill higher than last month?"],
    )
    phone: PhoneNumber
