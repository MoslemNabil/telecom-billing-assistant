# ui/client.py
"""How the chat page talks to the telecom API: plain HTTP. The UI never imports the app."""
import json
from collections.abc import Iterator
from dataclasses import dataclass

import httpx


@dataclass(frozen=True)
class Event:
    """One Server-Sent Event from /chat/stream: its name and its JSON data."""
    kind: str
    data: dict


class APIError(Exception):
    """The API could not do it. The message is safe to show to the customer."""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def read_events(lines: Iterator[str]) -> Iterator[Event]:
    """Turn stream lines into events: `event:` names it, `data:` carries JSON, a blank line ends it."""
    kind, data = "message", []
    for line in lines:
        if line == "":
            if data:
                yield Event(kind, json.loads("\n".join(data)))
            kind, data = "message", []
        elif line.startswith(":"):
            continue  # a comment/keep-alive ping
        elif line.startswith("event:"):
            kind = line.removeprefix("event:").strip()
        elif line.startswith("data:"):
            data.append(line.removeprefix("data:").removeprefix(" "))


def error_message(response: httpx.Response) -> str:
    """The API error envelope: {"error": {"message": ...}}."""
    try:
        return response.json()["error"]["message"]
    except (ValueError, KeyError, TypeError):
        return f"The server answered {response.status_code}."


class TelecomAPI:
    def __init__(self, base_url: str, timeout_seconds: float):
        # read: the most we wait between two streamed pieces (server pings while quiet)
        self.http = httpx.Client(
            base_url=base_url,
            timeout=httpx.Timeout(timeout_seconds, connect=5),
        )

    def health(self) -> bool:
        try:
            return self.http.get("/health").status_code == 200
        except httpx.HTTPError:
            return False

    def chat(
        self,
        conversation_id: str | None,
        message: str,
        phone: str,
    ) -> Iterator[Event]:
        """Send one message; get agent events as they happen. The phone is body-only."""
        payload = {
            "conversation_id": conversation_id,
            "message": message,
            "phone": phone,
        }
        try:
            with self.http.stream(
                "POST",
                "/chat/stream",
                json=payload,
            ) as response:
                if response.status_code != 200:
                    response.read()
                    raise APIError(error_message(response))
                yield from read_events(response.iter_lines())
        except httpx.ConnectError as error:
            raise APIError(
                "The billing server is not running. Start it, then try again."
            ) from error
        except httpx.TimeoutException as error:
            raise APIError(
                "The server took too long to answer. Please try again."
            ) from error


# labs/stream.py still imports this older name.
ClinicAPI = TelecomAPI
