import logging
import re
from typing import Optional
import requests

from models import HotelState, Message, MessageTopic, Booking
from repairs import detect_room_problem, add_repair_request, extract_room_numbers_from_text

logger = logging.getLogger(__name__)

MESSAGE_DEADLINE = 120
URGENT_DEADLINE = 30

REFUND_PROMISE_BLOCKLIST = [
    "we will refund",
    "we'll refund",
    "you will receive a refund",
    "you'll receive a refund",
    "approved your refund",
    "i have issued a refund",
    "i've issued a refund",
    "money back is guaranteed",
    "guaranteed a refund",
    "we agree to refund",
    "we can give you a refund",
]


def _has_word_or_phrase(text: str, patterns: list[str]) -> bool:
    for p in patterns:
        if " " in p:
            if p in text:
                return True
        else:
            if re.search(rf"\b{re.escape(p)}\b", text):
                return True
    return False


def classify_message(message: Message) -> tuple[list[MessageTopic], bool]:
    text = (message.text or "").lower().strip()
    topics: list[MessageTopic] = []

    refund_patterns = [
        "refund", "money back", "compensat", "reimburs", "partial refund",
        "discount", "waive the fee", "waive fee", "overcharg", "double charged",
        "charged twice", "credit back", "pay me back", "pay back", "want my money",
        "return my money", "fee back",
        # Multilingual
        "reembolso", "devolución", "devolucion", "dinero de vuelta",
        "remboursement", "rembourser", "erstattung", "rückerstattung",
        "rimborso",
    ]
    if any(p in text for p in refund_patterns):
        topics.append(MessageTopic.REFUND)

    safety_patterns = [
        "hurt", "injured", "injury", "pain", "bleeding", "bleed", "burn",
        "burned", "shock", "electrocut", "spark", "sparks", "exposed wire",
        "gas smell", "smell gas", "carbon monoxide", "fire", "smoke", "unsafe",
        "danger", "dangerous", "hazard", "emergency", "ambulance", "medical",
        "doctor", "allergic", "allergy", "epipen", "trapped", "locked in",
        "stuck inside", "fell", "fall", "slipped", "slip", "tripped", "trip",
        "broken glass", "sharp", "intruder", "threat", "harass", "assault",
        "flooding",
        # Multilingual
        "herido", "herida", "lesion", "peligro", "emergencia", "incendio", "humo", "fuego",
        "blessé", "blessée", "danger", "urgence", "incendie", "fumée",
        "verletzt", "gefahr", "notfall", "feuer", "rauch",
        "ferito", "pericolo", "emergenza", "incendio", "fumo",
    ]
    if _has_word_or_phrase(text, safety_patterns):
        topics.append(MessageTopic.SAFETY)

    if detect_room_problem(message):
        topics.append(MessageTopic.ROOM_PROBLEM)

    noise_patterns = [
        "noise", "noisy", "loud", "party", "music", "shout", "shouting",
        "scream", "screaming", "yelling", "stomping", "barking",
        "can't sleep", "cant sleep", "disturb", "disturbance",
        # Multilingual
        "ruido", "fiesta", "música", "gritando",
        "bruit", "bruyant", "musique", "fête",
        "lärm", "laut", "musik", "rumore", "rumoroso",
    ]
    if any(p in text for p in noise_patterns):
        topics.append(MessageTopic.NOISE)

    # Late arrival (avoid matching "late checkout")
    text_no_checkout = text.replace("late checkout", "").replace("late check-out", "")
    late_patterns = [
        "late arrival", "arrive late", "arriving late", "running late",
        "delayed", "flight delay", "train delay", "stuck in traffic",
        "won't arrive until", "wont arrive until", "arrive after",
        "late check-in", "late checkin", "check in late", "be late",
        # Multilingual
        "llegar tarde", "llegamos tarde", "retraso", "retrasado",
        "arriver tard", "en retard", "spät ankommen", "verspätung",
        "ritardo", "tardi",
    ]
    if any(p in text_no_checkout for p in late_patterns):
        topics.append(MessageTopic.LATE_ARRIVAL)

    early_patterns = [
        "early check", "check in early", "checkin early", "arrive early",
        "arriving early", "before check-in", "before checkin", "earlier than",
        "early arrival", "drop off luggage", "drop bags", "leave luggage early",
        # Multilingual
        "antes de la hora", "llegar temprano", "check-in temprano",
        "arriver tôt", "früh einchecken", "check-in anticipato",
    ]
    if any(p in text for p in early_patterns):
        topics.append(MessageTopic.EARLY_CHECKIN)

    lost_patterns = [
        "lost", "left behind", "left my", "forgot", "forgotten", "missing",
        "misplaced", "belonging", "lost property", "found my", "left in room",
        "left in the room",
        # Multilingual
        "perdido", "perdí", "olvidé", "olvidado", "dejé en la habitación",
        "perdu", "oublié", "verloren", "vergessen", "perso", "dimenticato",
    ]
    if _has_word_or_phrase(text, lost_patterns):
        topics.append(MessageTopic.LOST_PROPERTY)

    # Only add QUESTION alongside another topic when there is an explicit informational inquiry
    # (not merely a polite request phrased with '?' like "Can someone talk to them?" or "Can we check in early?")
    info_question_indicators = [
        "what time", "when is", "when are", "when does", "where is", "where can",
        "do you have", "do you offer", "do you serve", "is there", "are there",
        "how do", "how much", "how long", "how many", "will someone be",
        "wifi", "wi-fi", "password", "breakfast", "parking", "checkout",
        "check-out", "luggage storage",
        "qué hora", "dónde", "cuánto", "desayuno",
        "quelle heure", "combien", "petit-déjeuner",
        "wann", "wie viel", "frühstück",
        "che ora", "quanto", "colazione",
    ]
    has_info_question = any(q in text for q in info_question_indicators)
    if not topics or has_info_question:
        topics.append(MessageTopic.QUESTION)

    escalate = (
        MessageTopic.REFUND in topics or MessageTopic.SAFETY in topics
    )
    return topics, escalate


def generate_reply(
    message: Message,
    booking: Optional[Booking],
    topics: list[MessageTopic],
    escalate: bool,
    repair_queued: bool = False,
) -> str:
    guest_name = booking.guest.name if booking and booking.guest else "there"
    parts: list[str] = [f"Hello {guest_name}, thank you for contacting us."]

    if MessageTopic.SAFETY in topics:
        parts.append(
            "Your safety is our immediate priority. I have escalated this urgently to our on-duty manager and response team so someone can assist you right away. If anyone is injured or in immediate danger, please also move to a safe area."
        )

    if MessageTopic.REFUND in topics:
        parts.append(
            "Regarding your request for a refund or compensation, only a manager is authorised to review and approve financial adjustments, so I have escalated your message to our manager to follow up with you directly."
        )

    if MessageTopic.ROOM_PROBLEM in topics:
        if repair_queued:
            parts.append(
                "I'm very sorry about the issue in your room. I have logged this and scheduled our repair person to attend within 2 hours."
            )
        else:
            parts.append(
                "I'm very sorry about the issue in your room. Our team has been notified and will arrange for our repair person to check it within 2 hours."
            )

    if MessageTopic.NOISE in topics:
        parts.append(
            "I apologize for the noise disturbance. Our team will check the area immediately and remind nearby guests to keep noise levels down."
        )

    if MessageTopic.LATE_ARRIVAL in topics:
        parts.append(
            "No problem at all regarding your late arrival — we have noted your booking and will be ready to welcome you when you arrive."
        )

    if MessageTopic.EARLY_CHECKIN in topics:
        parts.append(
            "We have noted your early arrival request. If your room is clean and ready when you arrive we will check you in straight away, and otherwise we can look after you until it is ready."
        )

    if MessageTopic.LOST_PROPERTY in topics:
        parts.append(
            "I'm sorry to hear an item may have been left behind. I have alerted our housekeeping and reception team to check lost property and your room, and we will update you as soon as possible."
        )

    if MessageTopic.QUESTION in topics and len(topics) == 1:
        parts.append(
            "We have received your question and our reception team will make sure you have everything you need."
        )
    elif MessageTopic.QUESTION in topics:
        parts.append("Please let us know if you need any further details.")

    reply = " ".join(parts)

    # Safety check: never promise money back
    lowered = reply.lower()
    for forbidden in REFUND_PROMISE_BLOCKLIST:
        if forbidden in lowered:
            reply = (
                f"Hello {guest_name}, thank you for your message. "
                "I have escalated your request to our hotel manager, who will review it and respond to you directly."
            )
            break

    return reply


def get_pending_messages(state: HotelState) -> list[Message]:
    pending = [m for m in state.messages.values() if not m.replied]
    # Prioritize safety (30-min deadline) first, then oldest message first
    def sort_key(msg: Message):
        topics, _ = classify_message(msg)
        is_safety = 0 if MessageTopic.SAFETY in topics else 1
        return (is_safety, msg.received_at, msg.message_id)

    pending.sort(key=sort_key)
    return pending


def get_overdue_messages(state: HotelState) -> list[Message]:
    now = state.current_time
    overdue = []
    for msg in state.messages.values():
        if msg.replied:
            continue
        topics, _ = classify_message(msg)
        deadline = URGENT_DEADLINE if MessageTopic.SAFETY in topics else MESSAGE_DEADLINE
        if (now - msg.received_at) > deadline:
            overdue.append(msg)
    return overdue


def _resolve_room_for_message(state: HotelState, msg: Message, booking: Optional[Booking]) -> Optional[int]:
    if booking and booking.room is not None:
        return booking.room
    for room in state.rooms.values():
        if room.occupied_by == msg.booking_id:
            return room.number
    mentioned = extract_room_numbers_from_text(msg.text)
    if mentioned:
        return mentioned[0]
    return None


def process_messages(state: HotelState, api_client) -> list[str]:
    pending = get_pending_messages(state)
    if not pending:
        return []

    replied_ids: list[str] = []
    for msg in pending:
        booking = state.bookings.get(msg.booking_id)
        topics, escalate = classify_message(msg)

        repair_queued = False
        if MessageTopic.ROOM_PROBLEM in topics:
            target_room = _resolve_room_for_message(state, msg, booking)
            if target_room is not None:
                priority = 2 if MessageTopic.SAFETY in topics else 0
                add_repair_request(
                    state,
                    target_room,
                    message_id=msg.message_id,
                    requested_at=msg.received_at,
                    priority=priority,
                    reason=f"guest_msg:{msg.message_id}",
                )
                repair_queued = True

        reply_text = generate_reply(msg, booking, topics, escalate, repair_queued=repair_queued)
        topic_strings = [t.value for t in topics]

        try:
            result = api_client.reply_message(msg.message_id, reply_text, topic_strings, escalate)
            if not isinstance(result, dict) or result.get("success", True):
                msg.replied = True
                replied_ids.append(msg.message_id)
        except requests.exceptions.HTTPError as exc:
            status_code = exc.response.status_code if exc.response is not None else None
            if status_code in (400, 404, 409):
                # Likely already replied to earlier (e.g., before restart)
                logger.warning(f"Marking message {msg.message_id} as replied after HTTP {status_code}: {exc}")
                msg.replied = True
            else:
                logger.error(f"HTTP error replying to message {msg.message_id}: {exc}")
        except Exception as exc:
            logger.error(f"Failed to reply to message {msg.message_id}: {exc}")

    return replied_ids
