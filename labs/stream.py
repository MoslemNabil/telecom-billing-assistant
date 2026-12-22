"""Watch the telecom agent's events arrive, with the seconds. Compare with labs/chat.py.

    uv run python -m labs.stream +201000000001 "Why is my current bill higher?"
    uv run python -m labs.stream +201000000001 "Book a billing callback..." "yes"
"""
import sys
import time

from labs.helpers import API
from ui.client import APIError, TelecomAPI


def show(
    api: TelecomAPI,
    conversation_id: str | None,
    message: str,
    phone: str,
) -> str | None:
    print(f"You: {message}")
    start, writing = time.perf_counter(), False
    try:
        for event in api.chat(conversation_id, message, phone):
            at = f"{time.perf_counter() - start:5.1f}s"
            if event.kind == "token":
                if not writing:
                    print(f"{at}  token   ", end="")
                    writing = True
                print(event.data["text"], end="", flush=True)
                continue
            if writing:
                print()
                writing = False
            if event.kind == "status":
                print(f"{at}  status  {event.data['text']}")
            elif event.kind == "sources":
                labels = [
                    f"[{source.get('number', '?')}] {source.get('label', '')}".strip()
                    for source in event.data.get("sources", [])
                ]
                print(f"{at}  sources {', '.join(labels)}")
            elif event.kind == "confirm":
                print(
                    f"{at}  confirm "
                    + " · ".join(
                        f"{label}: {value}" for label, value in event.data["details"]
                    )
                )
            elif event.kind == "done":
                if event.data.get("error"):
                    error = event.data["error"]
                    print(f"{at}  error   {error.get('message', error)}")
                    return conversation_id
                print(
                    f"{at}  done    tools: "
                    f"{', '.join(event.data.get('tools_used', [])) or 'none'}"
                )
                if event.data.get("changed"):
                    print(f"          changed {event.data['changed'].get('result', {})}")
                return event.data["conversation_id"]
    except APIError as error:
        print(f"Could not send: {error.message}")
    return conversation_id


if __name__ == "__main__":
    if len(sys.argv) < 3:
        raise SystemExit("Usage: python -m labs.stream <phone> <message> [message ...]")
    phone = sys.argv[1]
    api = TelecomAPI(API, timeout_seconds=600)
    conversation_id = None
    for message in sys.argv[2:]:
        conversation_id = show(api, conversation_id, message, phone)
        print()
