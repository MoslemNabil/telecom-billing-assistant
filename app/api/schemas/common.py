# app/api/schemas/common.py
from typing import Annotated

from pydantic import BaseModel, Field

PHONE_PATTERN = r"^\+?[0-9][0-9 -]{6,22}$"
IDEMPOTENCY_KEY_PATTERN = r"^[A-Za-z0-9-]{8,64}$"

PhoneNumber = Annotated[
    str,
    Field(
        pattern=PHONE_PATTERN,
        description="The customer's phone number. Send it only in the JSON body or an authenticated session.",
        examples=["+201000000001"],
    ),
]
IdempotencyKey = Annotated[
    str,
    Field(
        pattern=IDEMPOTENCY_KEY_PATTERN,
        description="Fresh unique key for this attempt; reuse only to retry the same attempt.",
    ),
]


class PhoneAccess(BaseModel):
    """A phone-based access check for GET endpoints; the phone is never a query/path parameter."""
    phone: PhoneNumber
