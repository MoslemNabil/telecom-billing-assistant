# app/core/enums.py
from enum import StrEnum


class LogLevel(StrEnum):
    """How much the app writes to its log."""
    DEBUG = "DEBUG"
    INFO = "INFO"
    WARNING = "WARNING"
    ERROR = "ERROR"


class Role(StrEnum):
    """Who is speaking in a conversation with the model."""
    SYSTEM = "system"
    USER = "user"
    ASSISTANT = "assistant"
    TOOL = "tool"  # a tool's result, sent back to the model


class DocumentType(StrEnum):
    """The only accepted upload file types (an allowlist)."""
    PDF = "pdf"
    TXT = "txt"
    MD = "md"


class DocumentKind(StrEnum):
    """What a policy or source document is used for."""
    BILL = "bill"
    TERMS = "terms"
    OFFER_CATALOG = "offer_catalog"
    BILLING_FAQ = "billing_faq"
    PRIVACY = "privacy"
    COMPLAINT_POLICY = "complaint_policy"
    INTERNAL_GUIDANCE = "internal_guidance"


class ContentLanguage(StrEnum):
    """The language of a document. Chats and callbacks use only Arabic or English."""
    ARABIC = "ar"
    ENGLISH = "en"
    BILINGUAL = "bilingual"


class ToolName(StrEnum):
    """The seven telecom tools. Only the two callback tools may write."""
    GET_BILL_DETAILS = "get_bill_details"
    SEARCH_POLICY_DOCS = "search_policy_docs"
    CHECK_OFFER_ELIGIBILITY = "check_offer_eligibility"
    GET_USAGE_SUMMARY = "get_usage_summary"
    CHECK_AGENT_AVAILABILITY = "check_agent_availability"
    BOOK_AGENT_CALLBACK = "book_agent_callback"
    CANCEL_AGENT_CALLBACK = "cancel_agent_callback"


class EventKind(StrEnum):
    """What the agent tells the customer while it works. Each one is an SSE event name."""
    STATUS = "status"  # what it is doing now: "Looking up free times..."
    TOKEN = "token"  # a piece of the answer, as the model writes it
    SOURCES = "sources"  # numbered evidence used by a verified answer or callback preview
    CONFIRM = "confirm"  # a change waiting for the customer's yes, with its details
    DONE = "done"  # the whole reply: the last event
