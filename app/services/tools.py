# app/services/tools.py
"""The seven telecom tools: Pydantic forms, dispatch, and confirmation previews.

Billing reads are strictly SELECT-only. The only tools marked as writes are the
two callback tools, and AgentService never executes either one before an
explicit yes to a database-backed preview.
"""
import json
import logging
import re
import time
from dataclasses import asdict, dataclass
from datetime import date
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.enums import ToolName
from app.core.errors import AppError, ConflictError
from app.db.models import AgentSlot, Callback, Customer
from app.providers.llm.openai_compatible import ToolCall
from app.services.billing import BillingService
from app.services.callbacks import CallbackService
from app.services.citations import EvidenceLedger, evidence
from app.services.search import SearchService

logger = logging.getLogger(__name__)

MONTH_PATTERN = r"^\d{4}-(0[1-9]|1[0-2])$"
DATE_RANGE_PATTERN = r"^\d{4}-\d{2}-\d{2}/\d{4}-\d{2}-\d{2}$"
IDEMPOTENCY_KEY_PATTERN = r"^[A-Za-z0-9-]{8,64}$"
PHONE_LAST4_PATTERN = r"^\d{4}$"


def parse_date_range(value: str) -> tuple[date, date]:
    """Parse the inclusive YYYY-MM-DD/YYYY-MM-DD tool argument."""
    start_text, end_text = value.split("/")
    return date.fromisoformat(start_text), date.fromisoformat(end_text)


class StrictToolModel(BaseModel):
    """No extra arguments are accepted: the model's forms are exact contracts."""
    model_config = ConfigDict(extra="forbid")


# ===== The contracts: one form per tool. Docstrings are the model-facing descriptions. =====

class GetBillDetails(StrictToolModel):
    """Read the customer's bill totals and EVERY bill line for a month, or the latest bill when month is omitted."""
    customer_id: UUID = Field(description="The authenticated customer's id")
    month: str | None = Field(
        default=None,
        pattern=MONTH_PATTERN,
        description="Billing month as YYYY-MM. Omit to read the latest bill.",
    )


class SearchPolicyDocs(StrictToolModel):
    """Hybrid keyword and semantic search over current T&Cs, offer catalogues, billing FAQs, policy documents, and bill document chunks."""
    query: str = Field(
        min_length=2,
        max_length=500,
        description="What to look for, in the customer's words. Arabic or English.",
    )


class CheckOfferEligibility(StrictToolModel):
    """Determine whether a customer is eligible for an offer. Uses structured offer rules; never guess eligibility."""
    customer_id: UUID = Field(description="The authenticated customer's id")
    offer_id: UUID = Field(description="The offer_id supplied by a search_policy_docs citation or an offer record")


class GetUsageSummary(StrictToolModel):
    """Read the customer's usage-charge lines and total usage charges for one billing month."""
    customer_id: UUID = Field(description="The authenticated customer's id")
    month: str = Field(pattern=MONTH_PATTERN, description="Billing month as YYYY-MM")


class CheckAgentAvailability(StrictToolModel):
    """Read free human-agent callback slots for an inclusive UTC date range (maximum 31 days)."""
    date_range: str = Field(
        pattern=DATE_RANGE_PATTERN,
        description="Inclusive UTC range in the form YYYY-MM-DD/YYYY-MM-DD",
    )

    @field_validator("date_range")
    @classmethod
    def valid_date_range(cls, value: str) -> str:
        start, end = parse_date_range(value)
        if end < start:
            raise ValueError("date_range must not end before it starts")
        if (end - start).days > 30:
            raise ValueError("date_range must cover at most 31 days")
        return value


class BookAgentCallback(StrictToolModel):
    """Prepare a callback request for the system to show and ask the customer to confirm. This does not book until the customer says yes."""
    customer_id: UUID = Field(description="The authenticated customer's id")
    slot_id: UUID = Field(description="A free agent slot id returned by check_agent_availability")
    reason: str = Field(min_length=2, max_length=500, description="A short reason for the callback")
    idempotency_key: str = Field(
        pattern=IDEMPOTENCY_KEY_PATTERN,
        description="A fresh unique key for this callback attempt, 8-64 letters, digits, or dashes; reuse it only to retry the same attempt",
    )


class CancelAgentCallback(StrictToolModel):
    """Prepare a callback cancellation to show for confirmation. Requires the customer's phone last four digits; never guesses identity."""
    ticket_id: str = Field(
        min_length=3,
        max_length=100,
        description="The callback reference or linked support ticket ID shown to the customer",
    )
    phone_last4: str = Field(
        pattern=PHONE_LAST4_PATTERN,
        description="The last four digits of the phone number registered to the customer",
    )
    idempotency_key: str = Field(
        pattern=IDEMPOTENCY_KEY_PATTERN,
        description="A fresh unique key for this cancellation attempt, 8-64 letters, digits, or dashes; reuse it only to retry the same attempt",
    )


def without_refs(schema: dict) -> dict:
    """Put each shared definition ("$defs") where it is used ("$ref"). Not every server follows references."""
    definitions = schema.pop("$defs", {})

    def resolve(node):
        if isinstance(node, dict):
            if "$ref" in node:
                return resolve(definitions[node["$ref"].split("/")[-1]])
            return {key: resolve(value) for key, value in node.items()}
        if isinstance(node, list):
            return [resolve(item) for item in node]
        return node

    return resolve(schema)


@dataclass(frozen=True)
class Tool:
    """One thing the model may ask for: its name, the form for its arguments, and whether it changes anything."""
    name: ToolName
    form: type[BaseModel]
    writes: bool = False

    def spec(self) -> dict:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.form.__doc__,
                "parameters": without_refs(self.form.model_json_schema()),
            },
        }


TOOLS = {
    tool.name: tool
    for tool in [
        Tool(ToolName.GET_BILL_DETAILS, GetBillDetails),
        Tool(ToolName.SEARCH_POLICY_DOCS, SearchPolicyDocs),
        Tool(ToolName.CHECK_OFFER_ELIGIBILITY, CheckOfferEligibility),
        Tool(ToolName.GET_USAGE_SUMMARY, GetUsageSummary),
        Tool(ToolName.CHECK_AGENT_AVAILABILITY, CheckAgentAvailability),
        Tool(ToolName.BOOK_AGENT_CALLBACK, BookAgentCallback, writes=True),
        Tool(ToolName.CANCEL_AGENT_CALLBACK, CancelAgentCallback, writes=True),
    ]
}
SPECS = [tool.spec() for tool in TOOLS.values()]
WRITE_TOOLS = frozenset({ToolName.BOOK_AGENT_CALLBACK, ToolName.CANCEL_AGENT_CALLBACK})
if {tool.name for tool in TOOLS.values() if tool.writes} != WRITE_TOOLS:
    raise RuntimeError("Only book_agent_callback and cancel_agent_callback may be write tools")


# ===== Validation, logging, and shared presentation helpers =====

class ToolError(AppError):
    """The model called a tool the wrong way. The message goes back to the model so it can fix the call."""
    code = "tool_error"


PRIVATE = {"customer_id", "reason", "ticket_id", "phone_last4"}


def masked(arguments: str) -> str:
    """The arguments for the log, with account and contact details hidden."""
    try:
        values = json.loads(arguments)
    except json.JSONDecodeError:
        return "(not JSON)"
    return json.dumps(
        {key: "***" if key in PRIVATE else value for key, value in values.items()},
        ensure_ascii=False,
    )


def parse(call: ToolCall) -> BaseModel:
    tool = TOOLS.get(call.name)
    if tool is None:
        raise ToolError(
            f"There is no tool called {call.name}. The tools are: {', '.join(TOOLS)}."
        )
    try:
        return tool.form.model_validate_json(call.arguments or "{}")
    except ValidationError as error:
        problems = "; ".join(
            f"{'.'.join(map(str, problem['loc'])) or 'arguments'}: {problem['msg']}"
            for problem in error.errors()
        )
        raise ToolError(f"Wrong arguments for {call.name}: {problems}") from error


def as_json(result: dict) -> str:
    return json.dumps(result, ensure_ascii=False, default=str)


CONFIRM = {
    "en": 'Please confirm: {change}. Reply "yes" to continue, or tell me what to change.',
    "ar": 'من فضلك أكّد: {change}. اكتب "نعم" للمتابعة، أو أخبرني بما تريد تغييره.',
}
LABELS = {
    "en": {
        "action": "Change", "book": "Book callback", "cancel": "Cancel callback",
        "reference": "Callback reference", "agent": "Agent", "time": "Time",
        "reason": "Reason", "customer": "Customer", "phone": "Phone",
    },
    "ar": {
        "action": "التغيير", "book": "حجز معاودة اتصال", "cancel": "إلغاء معاودة الاتصال",
        "reference": "رقم معاودة الاتصال", "agent": "الموظف", "time": "الوقت",
        "reason": "السبب", "customer": "العميل", "phone": "الهاتف",
    },
}


def _masked_phone(phone: str) -> str:
    digits = re.sub(r"\D", "", phone)
    return f"••••{digits[-4:]}" if len(digits) >= 4 else "••••"


def _slot_time(slot: AgentSlot) -> str:
    return f"{slot.starts_at.isoformat()} to {slot.ends_at.isoformat()}"


def _slot_text(slot: AgentSlot) -> str:
    return f"{slot.agent_name} — {_slot_time(slot)}"


def _slot_evidence(slot: AgentSlot) -> dict:
    return evidence(
        label=f"Agent slot {slot.agent_name}, {slot.starts_at.isoformat()}",
        excerpt=(
            f"{slot.agent_name} can take a callback from {slot.starts_at.isoformat()} "
            f"to {slot.ends_at.isoformat()} UTC; languages {slot.languages}; skills {slot.skills}."
        ),
        citation={
            "source_kind": "agent_slot",
            "slot_id": str(slot.id),
            "agent_ref": slot.agent_ref,
            "starts_at": slot.starts_at.isoformat(),
            "ends_at": slot.ends_at.isoformat(),
        },
    )


def _callback_evidence(callback: Callback) -> dict:
    return evidence(
        label=f"Callback {callback.reference}: {callback.status}",
        excerpt=(
            f"Callback {callback.reference} is {callback.status}; "
            f"reason: {callback.reason_text or 'not supplied'}."
        ),
        citation={
            "source_kind": "callback",
            "callback_id": str(callback.id),
            "callback_reference": callback.reference,
            "customer_id": str(callback.customer_id),
            "slot_id": str(callback.agent_slot_id),
            "status": callback.status,
        },
    )


def _customer_evidence(customer: Customer) -> dict:
    return evidence(
        label=f"Customer {customer.external_id}",
        excerpt=f"Customer {customer.full_name}; plan {customer.plan_code}; region {customer.region}.",
        citation={
            "source_kind": "customer",
            "customer_id": str(customer.id),
            "external_customer_id": customer.external_id,
        },
    )


def _citation_label(citation) -> str:
    if citation.source_kind == "terms_clause":
        return f"{citation.document_name} clause {citation.clause_ref}"
    if citation.source_kind == "bill_line":
        bill = citation.bill_external_id or citation.bill_id
        return f"{citation.document_name} bill {bill} line {citation.bill_line_no}"
    if citation.source_kind == "offer":
        return f"{citation.document_name} offer {citation.offer_code}"
    return " › ".join(
        part for part in (citation.document_name, citation.section) if part
    )


class TelecomTools:
    """Run the seven model tool calls with read-only billing services and guarded callback writes."""

    def __init__(
        self,
        session: AsyncSession,
        billing: BillingService,
        callbacks: CallbackService,
        search: SearchService,
        settings: Settings,
    ):
        self.session = session
        self.billing = billing
        self.callbacks = callbacks
        self.search = search
        self.settings = settings
        self.customer_id: UUID | None = None
        self.ledger = EvidenceLedger()

    def bind_customer(self, customer_id: UUID) -> None:
        """Bind this request to the authenticated customer and start a fresh evidence ledger."""
        self.customer_id = customer_id
        self.ledger = EvidenceLedger()

    def _require_customer(self, customer_id: UUID) -> None:
        if self.customer_id is None or customer_id != self.customer_id:
            raise ToolError("The customer_id does not match the authenticated customer.")

    async def run(self, call: ToolCall) -> str:
        """Run one call. A mistake becomes JSON {"error": ...} for the model, never a crash."""
        start = time.perf_counter()
        try:
            args = parse(call)
            result = await getattr(self, call.name)(args, call.id)
        except AppError as error:
            result = {"error": error.message}
        finally:
            await self.end_reads()
        if isinstance(result, dict) and result.get("evidence"):
            result = {
                **result,
                "evidence": self.ledger.add_many(result["evidence"]),
            }
        outcome = f"error: {result['error']}" if "error" in result else "ok"
        logger.info(
            "Tool %s %s -> %s (%.2fs)",
            call.name, masked(call.arguments), outcome, time.perf_counter() - start,
        )
        return as_json(result)

    async def end_reads(self) -> None:
        # Close the SELECT-only transaction before a callback write opens its own.
        await self.session.commit()

    async def get_bill_details(self, args: GetBillDetails, call_id: str) -> dict:
        self._require_customer(args.customer_id)
        return await self.billing.get_bill_details(args.customer_id, args.month)

    async def search_policy_docs(self, args: SearchPolicyDocs, call_id: str) -> dict:
        result = await self.search.search(args.query, self.settings.SEARCH_TOP_K)
        if not result.hits:
            return {
                "found": False,
                "query": args.query,
                "message": "No policy document or bill chunk answers this query.",
                "evidence": [],
            }
        hits = []
        for hit in result.hits:
            citation = asdict(hit.citation)
            hits.append(
                {
                    "text": hit.chunk.text,
                    "score": round(hit.score, 4),
                    "citation": citation,
                    "evidence": evidence(
                        label=_citation_label(hit.citation),
                        excerpt=hit.chunk.text,
                        citation=citation,
                    ),
                }
            )
        return {
            "found": True,
            "query": args.query,
            "hits": [
                {
                    "text": hit["text"],
                    "score": hit["score"],
                    "citation": hit["citation"],
                }
                for hit in hits
            ],
            "evidence": [hit["evidence"] for hit in hits],
        }

    async def check_offer_eligibility(self, args: CheckOfferEligibility, call_id: str) -> dict:
        self._require_customer(args.customer_id)
        return await self.billing.check_offer_eligibility(args.customer_id, args.offer_id)

    async def get_usage_summary(self, args: GetUsageSummary, call_id: str) -> dict:
        self._require_customer(args.customer_id)
        return await self.billing.get_usage_summary(args.customer_id, args.month)

    async def check_agent_availability(self, args: CheckAgentAvailability, call_id: str) -> dict:
        start, end = parse_date_range(args.date_range)
        slots = await self.callbacks.free_slots(start, end)
        rows = [
            {
                "slot_id": str(slot.id),
                "agent_ref": slot.agent_ref,
                "agent_name": slot.agent_name,
                "starts_at": slot.starts_at.isoformat(),
                "ends_at": slot.ends_at.isoformat(),
                "languages": slot.languages,
                "skills": slot.skills,
                "timezone": slot.timezone,
                "delivery_channel": slot.delivery_channel,
            }
            for slot in slots
        ]
        return {
            "found": bool(rows),
            "date_range": args.date_range,
            "slots": rows,
            "evidence": [_slot_evidence(slot) for slot in slots],
        }

    async def book_agent_callback(self, args: BookAgentCallback, call_id: str) -> dict:
        self._require_customer(args.customer_id)
        customer = await self.billing.get_customer(args.customer_id)
        slot = await self.callbacks.get_slot(args.slot_id)
        # Let the write helper decide: it can return the original callback for
        # a same-key retry, or conflict for a different attempt.
        await self.end_reads()
        callback = await self.callbacks.book(
            customer_id=args.customer_id,
            agent_slot_id=args.slot_id,
            language=customer.preferred_language,
            reason=args.reason,
            idempotency_key=args.idempotency_key,
        )
        return {
            "booked": callback.status == "booked",
            "callback_id": str(callback.id),
            "reference": callback.reference,
            "status": callback.status,
            "slot": _slot_text(slot),
            "evidence": [_callback_evidence(callback), _slot_evidence(slot)],
        }

    async def cancel_agent_callback(self, args: CancelAgentCallback, call_id: str) -> dict:
        callback = await self.callbacks.resolve_cancel_target(
            args.ticket_id, args.phone_last4
        )
        self._require_customer(callback.customer_id)
        # The write helper treats a same-key retry as the same cancellation.
        await self.end_reads()
        cancelled = await self.callbacks.cancel(
            callback,
            ticket_id=callback.reference,
            phone_last4=args.phone_last4,
            idempotency_key=args.idempotency_key,
        )
        return {
            "cancelled": True,
            "callback_id": str(cancelled.id),
            "reference": cancelled.reference,
            "status": cancelled.status,
            "evidence": [_callback_evidence(cancelled), _slot_evidence(cancelled.agent_slot)],
        }

    # ===== Before a callback change: exact database-backed details for the yes/no card =====

    async def preview(self, call: ToolCall, language: str) -> dict:
        """Describe the exact callback change as localized rows; do not modify anything."""
        verb, label = CONFIRM[language], LABELS[language]
        try:
            args = parse(call)
            if call.name == ToolName.BOOK_AGENT_CALLBACK:
                self._require_customer(args.customer_id)
                customer = await self.billing.get_customer(args.customer_id)
                slot = await self.callbacks.get_slot(args.slot_id)
                if await self.callbacks.is_booked(args.slot_id):
                    raise ConflictError("This agent slot is already booked. Please choose another one.")
                change = (
                    f"{label['book']}: {_slot_text(slot)} · {customer.full_name} · {args.reason}"
                )
                rows = [
                    [label["action"], label["book"]],
                    [label["agent"], slot.agent_name],
                    [label["time"], _slot_time(slot)],
                    [label["customer"], customer.full_name],
                    [label["phone"], _masked_phone(customer.phone_e164)],
                    [label["reason"], args.reason],
                ]
                citations = [_slot_evidence(slot), _customer_evidence(customer)]
                exact = args
            elif call.name == ToolName.CANCEL_AGENT_CALLBACK:
                callback = await self.callbacks.resolve_cancel_target(
                    args.ticket_id, args.phone_last4
                )
                self._require_customer(callback.customer_id)
                if callback.status != "booked":
                    raise ConflictError(f"This callback is already {callback.status}.")
                change = f"{label['cancel']}: {callback.reference} · {_slot_text(callback.agent_slot)}"
                rows = [
                    [label["action"], label["cancel"]],
                    [label["reference"], callback.reference],
                    [label["agent"], callback.agent_slot.agent_name],
                    [label["time"], _slot_time(callback.agent_slot)],
                    [label["reason"], callback.reason_text or "—"],
                ]
                citations = [
                    _callback_evidence(callback),
                    _slot_evidence(callback.agent_slot),
                ]
                # Store the resolved callback reference, not an alias the model guessed.
                exact = args.model_copy(update={"ticket_id": callback.reference})
            else:
                raise ToolError("Only callback tools have a confirmation preview.")
        except AppError as error:
            logger.info(
                "Tool %s %s -> error: %s",
                call.name, masked(call.arguments), error.message,
            )
            return {"error": error.message}
        finally:
            await self.end_reads()

        logger.info("Tool %s %s -> waiting for the customer's yes", call.name, masked(call.arguments))
        return {
            "confirm": verb.format(change=change),
            "details": rows,
            "arguments": exact.model_dump_json(),
            "evidence": citations,
        }
