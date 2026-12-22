# ui/app.py
"""The telecom billing chat page. It talks to our API over HTTP, like any other client.

    uv run fastapi dev                            # the API, in one terminal
    uv run python -m streamlit run ui/app.py      # this page, in another: http://localhost:8501
"""
import html
import re

import streamlit as st
from pydantic_settings import BaseSettings, SettingsConfigDict

from ui.client import APIError, TelecomAPI

ARABIC = re.compile(r"[ء-ي]")
HELLO = (
    "Ask about your bill, usage, offers or policy documents, or arrange a callback with a human agent. "
    "In Arabic or English.\n\n"
    "اسأل عن فاتورتك أو استخدامك أو العروض أو مستندات السياسات، أو رتّب معاودة اتصال مع أحد الموظفين. "
    "بالعربية أو الإنجليزية."
)
CARD_TITLES = {
    "book_agent_callback": ("Book callback", "حجز معاودة اتصال"),
    "cancel_agent_callback": ("Cancel callback", "إلغاء معاودة الاتصال"),
}


class UISettings(BaseSettings):
    """The page's own settings, from the same .env. It needs only the API's address."""
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    TELECOM_API_URL: str = "http://localhost:8000"
    UI_TIMEOUT_SECONDS: float = 120  # the most we wait between two streamed pieces


@st.cache_resource
def get_api() -> TelecomAPI:
    settings = UISettings()
    return TelecomAPI(settings.TELECOM_API_URL, settings.UI_TIMEOUT_SECONDS)


def text_block(text: str, small: bool = False) -> None:
    """Show text escaped, with Arabic right-to-left; never treat model text as HTML."""
    safe = html.escape(text).replace("\n", "<br>")
    direction = "rtl" if ARABIC.search(text) else "ltr"
    if small:
        direction = "auto"  # a source can mix both languages
    style = "font-size: 0.85em; color: gray;" if small else ""
    st.markdown(
        f'<div dir="{direction}" style="{style}">{safe}</div>',
        unsafe_allow_html=True,
    )


def _confirm_parts(confirm) -> tuple[str | None, list]:
    """Support the structured new card while remaining tolerant of an old list."""
    if isinstance(confirm, dict):
        return confirm.get("action"), confirm.get("details", [])
    return None, confirm or []


def show(message: dict) -> None:
    """One message from the history, with its card and its evidence panel."""
    with st.chat_message(message["role"]):
        if message.get("error"):
            st.error(message["error"])
            return

        changed = message.get("changed")
        if changed:
            reference = changed.get("reference", "")
            if changed.get("booked"):
                st.success(
                    f"Callback booked · {reference} | تم حجز معاودة الاتصال · {reference}"
                )
            elif changed.get("cancelled"):
                st.success(
                    f"Callback cancelled · {reference} | تم إلغاء معاودة الاتصال · {reference}"
                )
            else:
                st.success(f"Done · {reference} | تم")

        confirm = message.get("confirm")
        if confirm:
            action, details = _confirm_parts(confirm)
            title = CARD_TITLES.get(action)
            heading = (
                f"**{title[0]} | {title[1]}**"
                if title
                else "**Please confirm | من فضلك أكّد**"
            )
            with st.container(border=True):
                st.markdown(heading)
                for label, value in details:
                    st.markdown(
                        f"**{html.escape(str(label))}:** {html.escape(str(value))}"
                    )
        else:
            text_block(message.get("text", ""))

        sources = message.get("sources") or []
        if sources:
            with st.expander(f"Sources | المصادر ({len(sources)})"):
                for source in sources:
                    number = source.get("number")
                    label = source.get("label") or source.get("source") or "Source"
                    heading = f"[{number}] {label}" if number is not None else str(label)
                    st.markdown(f"**{html.escape(heading)}**")
                    excerpt = source.get("excerpt") or source.get("text") or ""
                    if excerpt:
                        text_block(str(excerpt)[:500], small=True)


def send(text: str, phone: str) -> None:
    """Send one message and render status, verified answer, sources and confirmation as they arrive."""
    state = st.session_state
    state.history.append({"role": "user", "text": text})
    show(state.history[-1])
    reply = {
        "role": "assistant",
        "text": "",
        "sources": [],
        "confirm": None,
        "changed": None,
        "error": None,
    }
    with st.chat_message("assistant"):
        steps = st.status("Sending… | جاري الإرسال…")
        answer = st.empty()
        written = ""
        try:
            for event in get_api().chat(state.conversation_id, text, phone):
                if event.kind == "status":
                    steps.update(label=event.data["text"])
                    steps.write(event.data["text"])
                elif event.kind == "token":
                    written += event.data["text"]
                    answer.markdown(html.escape(written) + " ▌")
                elif event.kind == "sources":
                    reply["sources"] += event.data.get("sources", [])
                elif event.kind == "confirm":
                    reply["confirm"] = {
                        "action": event.data.get("action"),
                        "details": event.data.get("details", []),
                        "text": event.data.get("text", ""),
                    }
                elif event.kind == "done":
                    data = event.data
                    error = data.get("error")
                    if error:
                        reply["error"] = (
                            error.get("message", str(error))
                            if isinstance(error, dict)
                            else str(error)
                        )
                        state.waiting = False
                        continue
                    if data.get("reply"):
                        reply["text"] = data["reply"]  # the whole reply replaces what was streamed
                    if data.get("conversation_id"):
                        state.conversation_id = data["conversation_id"]
                    state.waiting = bool(data.get("waiting_for_confirmation"))
                    changed = data.get("changed")
                    if changed:
                        reply["changed"] = changed.get("result", changed)
                    # `sources` normally arrived just before the tokens; this is a safe fallback.
                    if not reply["sources"] and data.get("citations"):
                        reply["sources"] = data["citations"]
        except APIError as error:
            reply["error"] = error.message
        if not reply["text"] and not reply["error"]:
            reply["error"] = "The answer was cut off. Please try again."
        steps.update(
            label="Failed | فشل" if reply["error"] else "Done | تم",
            state="error" if reply["error"] else "complete",
        )
    state.history.append(reply)
    st.rerun()


# ===== The page. Streamlit reruns this file after every click or message =====

st.set_page_config(page_title="Telecom Billing Assistant", page_icon="📱")
state = st.session_state
state.setdefault("history", [])
state.setdefault("conversation_id", None)
state.setdefault("waiting", False)
state.setdefault("phone", "")
state.setdefault("identity_phone", "")

api_up = get_api().health()
with st.sidebar:
    st.header("Telecom Billing Assistant | مساعد فوترة الاتصالات")
    if api_up:
        st.success("Connected to the billing server | متصل بخادم الفوترة")
    else:
        st.error(
            "The billing server is not running. Start it with: uv run fastapi dev | "
            "خادم الفوترة غير قيد التشغيل."
        )

    st.text_input(
        "Customer phone | رقم هاتف العميل",
        key="phone",
        placeholder="+201000000001",
        help="Sent in the JSON request body, never in the URL.",
    )
    st.caption(
        "Billing data is read-only. Only callback bookings can change. | "
        "بيانات الفوترة للقراءة فقط. لا يتغير إلا حجز معاودة الاتصال."
    )
    if st.button("New conversation | محادثة جديدة", width="stretch"):
        state.history, state.conversation_id, state.waiting = [], None, False
        st.rerun()

# A different phone is a different customer: never reuse the previous customer's chat.
if state.phone != state.identity_phone:
    state.history, state.conversation_id, state.waiting = [], None, False
    state.identity_phone = state.phone

phone = state.phone.strip()
st.title("📱 Telecom billing assistant | مساعد فوترة الاتصالات")
if not state.history:
    st.info(HELLO)
for message in state.history:
    show(message)

if state.waiting:
    last_user = next(
        (
            message.get("text", "")
            for message in reversed(state.history)
            if message.get("role") == "user"
        ),
        "",
    )
    arabic = bool(ARABIC.search(last_user))
    yes, no = st.columns(2)
    if yes.button("Yes, go ahead | نعم", type="primary", width="stretch"):
        state.waiting = False
        send("نعم" if arabic else "yes", phone)
    if no.button("No | لا", width="stretch"):
        state.waiting = False
        send("لا" if arabic else "no", phone)

prompt = st.chat_input(
    "Write your message… | اكتب رسالتك…",
    max_chars=1000,
    disabled=not api_up or not phone,
    submit_mode="disable",
)
if prompt:
    if not phone:
        st.error("Enter the customer's phone first. | أدخل رقم هاتف العميل أولًا.")
    else:
        state.waiting = False
        send(prompt, phone)
