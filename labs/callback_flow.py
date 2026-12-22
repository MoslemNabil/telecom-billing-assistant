"""Verify the callback preview gate, duplicate-slot safety, and phone-suffix identity check.

    uv run python -m labs.callback_flow

Run app.db.setup first. The API must be running.
"""
import sys
import uuid
from datetime import date, timedelta

import httpx

from labs.helpers import API, new_key
from ui.client import APIError, TelecomAPI

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

PHONE = "+201000000001"
WRONG_PHONE = "+201000000002"
CUSTOMER_ID = uuid.uuid5(
    uuid.NAMESPACE_URL,
    "telecom-billing-assistant:customer:CUST-0001",
)
REASON = "Duplicate charge on my bill"


def check(name: str, ok: bool) -> bool:
    print(f"  {'PASS' if ok else 'FAIL'}  {name}")
    return ok


def talk(
    api: TelecomAPI,
    conversation_id: str | None,
    message: str,
) -> tuple[dict, dict | None, list[dict]]:
    """Send one chat message; return done data, confirm payload, and evidence sources."""
    sources: list[dict] = []
    confirm = None
    done = None
    for event in api.chat(conversation_id, message, PHONE):
        if event.kind == "sources":
            sources += event.data.get("sources", [])
        elif event.kind == "confirm":
            confirm = event.data
        elif event.kind == "done":
            done = event.data
    if done is None:
        raise SystemExit("The stream ended without a done event.")
    if done.get("error"):
        raise SystemExit(f"The API answered: {done['error']['message']}")
    if not sources:
        sources = done.get("citations", [])
    return done, confirm, sources


def free_slots(client: httpx.Client) -> list[dict]:
    today = date.today()
    response = client.get(
        "/agent/slots",
        params={
            "date_from": today.isoformat(),
            "date_to": (today + timedelta(days=13)).isoformat(),
            "language": "en",
        },
    )
    if response.status_code != 200:
        raise SystemExit(f"Could not list agent slots: {response.status_code} {response.text}")
    return response.json()


def create_test_callback(
    client: httpx.Client,
    slot: dict,
    reason: str = REASON,
) -> dict:
    response = client.post(
        "/agent/book",
        json={
            "customer_id": str(CUSTOMER_ID),
            "phone": PHONE,
            "slot_id": slot["slot_id"],
            "reason": reason,
            "idempotency_key": new_key(),
        },
    )
    if response.status_code != 201:
        raise SystemExit(f"Could not create test callback: {response.status_code} {response.text}")
    return response.json()


def main() -> None:
    api = TelecomAPI(API, timeout_seconds=900)
    results: list[bool] = []

    try:
        with httpx.Client(base_url=API, timeout=60) as client:
            print("1. Availability")
            slots = free_slots(client)
            print(f"   {len(slots)} free English-language slots in the next 14 days")
            if not slots:
                raise SystemExit(
                    "No free slots. Run: uv run python -m app.db.setup"
                )
            results.append(check("availability returns at least one slot", bool(slots)))

            print("\n2. Ask for a callback; the agent must prepare a confirmation")
            request = (
                "I have a duplicate charge on my bill. Please check the next available "
                "callback times and book the earliest billing callback for me. "
                f"Reason: {REASON}"
            )
            proposal, confirm, _ = talk(api, None, request)
            print(f"You:   {request}")
            print(f"Agent: {proposal['reply']}")
            print(f"       tools: {', '.join(proposal['tools_used']) or 'none'}")
            results.append(check(
                "checked agent availability",
                "check_agent_availability" in proposal["tools_used"],
            ))
            results.append(check(
                "proposed book_agent_callback",
                "book_agent_callback" in proposal["tools_used"],
            ))
            results.append(check(
                "stopped and asked for explicit confirmation",
                bool(proposal["waiting_for_confirmation"]) and confirm is not None,
            ))
            action = confirm.get("action") if confirm else None
            results.append(check(
                "confirmation card is the Book callback flow",
                action == "book_agent_callback",
            ))
            rows = confirm.get("details", []) if confirm else []
            labels = {str(label).strip().lower(): str(value) for label, value in rows}
            results.append(check(
                "confirmation shows slot time and reason",
                bool(labels.get("time")) and REASON.lower() in labels.get("reason", "").lower(),
            ))
            results.append(check(
                "no callback exists before the yes",
                not proposal.get("changed") and not proposal.get("booked"),
            ))

            print("\n3. Explicit yes; the stored callback action executes")
            conversation_id = proposal["conversation_id"]
            confirmed, _, _ = talk(api, conversation_id, "yes")
            print(f"You:   yes")
            print(f"Agent: {confirmed['reply']}")
            changed = (confirmed.get("changed") or {}).get("result") or {}
            reference = changed.get("reference")
            results.append(check(
                "booked after the yes",
                bool(changed.get("booked")) and bool(reference),
            ))
            if not reference:
                raise SystemExit("The agent did not return a callback reference.")

            ticket_response = client.request(
                "GET",
                f"/tickets/{reference}",
                json={"phone": PHONE},
            )
            ticket = ticket_response.json() if ticket_response.status_code == 200 else {}
            slot_id = ticket.get("slot_id")
            results.append(check(
                "ticket is a real booked callback",
                ticket_response.status_code == 200
                and ticket.get("ticket_type") == "callback"
                and ticket.get("status") == "booked",
            ))

            print("\n4. A second callback request for the same slot must conflict")
            if slot_id:
                double = client.post(
                    "/agent/book",
                    json={
                        "customer_id": str(CUSTOMER_ID),
                        "phone": PHONE,
                        "slot_id": slot_id,
                        "reason": REASON,
                        "idempotency_key": new_key(),
                    },
                )
                print(f"   POST /agent/book -> {double.status_code}: {double.text}")
                results.append(check(
                    "duplicate-slot callback request returns conflict (409)",
                    double.status_code == 409
                    and double.json().get("error", {}).get("code") == "conflict",
                ))
            else:
                results.append(check("duplicate-slot callback request returns conflict (409)", False))

            print("\n5. Cancel with the correct phone")
            cancel = client.request(
                "DELETE",
                f"/agent/book/{reference}",
                json={"phone": PHONE, "idempotency_key": new_key()},
            )
            cancelled = cancel.json() if cancel.status_code == 200 else {}
            print(f"   DELETE /agent/book/{reference} -> {cancel.status_code}: {cancelled.get('status')}")
            results.append(check(
                "cancel with the correct phone succeeds",
                cancel.status_code == 200 and cancelled.get("status") == "cancelled",
            ))

            print("\n6. Cancel with the wrong phone suffix must be rejected")
            remaining = free_slots(client)
            if not remaining:
                raise SystemExit("No free slot for the wrong-suffix cancellation check.")
            second = create_test_callback(client, remaining[0], "Callback created to verify identity")
            second_ticket = second["ticket_id"]
            rejected = client.request(
                "DELETE",
                f"/agent/book/{second_ticket}",
                json={"phone": WRONG_PHONE, "idempotency_key": new_key()},
            )
            print(f"   DELETE /agent/book/{second_ticket} with wrong phone -> {rejected.status_code}: {rejected.text}")
            results.append(check(
                "cancel with the wrong phone suffix is rejected (404)",
                rejected.status_code == 404
                and rejected.json().get("error", {}).get("code") == "not_found",
            ))
            still_booked = client.request(
                "GET",
                f"/tickets/{second_ticket}",
                json={"phone": PHONE},
            )
            results.append(check(
                "rejected cancellation leaves the callback booked",
                still_booked.status_code == 200
                and still_booked.json().get("status") == "booked",
            ))
            # Leave the lab customer tidy after the failed attempt.
            client.request(
                "DELETE",
                f"/agent/book/{second_ticket}",
                json={"phone": PHONE, "idempotency_key": new_key()},
            )
    except APIError as error:
        raise SystemExit(f"Could not reach the API: {error.message}") from error

    print(f"\n{sum(results)} of {len(results)} checks passed")
    if not all(results):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
