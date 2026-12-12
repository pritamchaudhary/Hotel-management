import logging
import re
from typing import Optional
import requests
from models import HotelState, Message, RepairRequest

logger = logging.getLogger(__name__)

REPAIR_DURATION = 45
REPAIR_DEADLINE = 120


def add_repair_request(
    state: HotelState,
    room_number: int,
    message_id: Optional[str] = None,
    requested_at: Optional[int] = None,
    deadline: Optional[int] = None,
    priority: int = 0,
    reason: str = "",
):
    room_number = int(room_number)
    for existing in state.pending_repairs:
        if existing.room_number == room_number and not existing.assigned:
            existing.priority = max(existing.priority, priority)
            if deadline is not None:
                existing.deadline = min(existing.deadline, deadline) if existing.deadline else deadline
            return
    if state.repair_person.current_room == room_number:
        return
    req_time = requested_at if requested_at is not None else state.current_time
    state.pending_repairs.append(
        RepairRequest(
            room_number=room_number,
            requested_at=req_time,
            message_id=message_id,
            deadline=deadline if deadline is not None else (req_time + REPAIR_DEADLINE),
            priority=priority,
            reason=reason,
        )
    )


def get_pending_repairs(state: HotelState) -> list[RepairRequest]:
    return [r for r in state.pending_repairs if not r.assigned]


def get_overdue_repairs(state: HotelState) -> list[RepairRequest]:
    now = state.current_time
    return [
        r
        for r in state.pending_repairs
        if not r.assigned and now > (r.deadline if r.deadline is not None else r.requested_at + REPAIR_DEADLINE)
    ]


def assign_repair_tasks(state: HotelState, api_client) -> list[int]:
    if not state.repair_person.is_available(state.current_time):
        return []

    pending = get_pending_repairs(state)
    if not pending:
        return []

    # Sort by: overdue/urgency (lowest slack first), highest priority, earliest request
    now = state.current_time
    pending.sort(
        key=lambda r: (
            -r.priority,
            (r.deadline if r.deadline is not None else r.requested_at + REPAIR_DEADLINE) - now,
            r.requested_at,
        )
    )

    for request in pending:
        room = state.rooms.get(request.room_number)
        if not room or room.cleaner_inside:
            continue

        try:
            result = api_client.repair_room(request.room_number)
        except requests.exceptions.HTTPError as exc:
            status_code = exc.response.status_code if exc.response is not None else None
            if status_code == 409:
                # Repair person is already busy on server (e.g. after restart); pause briefly
                state.repair_person.busy_until = state.current_time + 5
                logger.info(f"Repair person currently busy (409 on room {request.room_number}); waiting for repair.finished")
                return []
            logger.warning(f"Failed to send repair person to room {request.room_number}: {exc}")
            continue
        except Exception as exc:
            logger.warning(f"Failed to send repair person to room {request.room_number}: {exc}")
            continue

        if not isinstance(result, dict) or result.get("success", True):
            state.repair_person.busy_until = state.current_time + REPAIR_DURATION
            state.repair_person.current_room = request.room_number
            request.assigned = True
            return [request.room_number]

    return []


def handle_repair_finished(state: HotelState, room_number: Optional[int]):
    if room_number is None:
        return
    room_num = int(room_number)
    room = state.rooms.get(room_num)
    if room and room.out_of_service_reason == "repair_required":
        room.out_of_service = False
        room.out_of_service_reason = ""

    if state.repair_person.current_room == room_num:
        state.repair_person.current_room = None
        state.repair_person.busy_until = 0

    state.pending_repairs = [
        r for r in state.pending_repairs if r.room_number != room_num
    ]


def extract_room_numbers_from_text(text: str) -> list[int]:
    return [int(m) for m in re.findall(r"\b([1-4]0[1-5])\b", text or "")]


def detect_room_problem(message: Message) -> bool:
    text = (message.text or "").lower()
    problem_keywords = [
        # English
        "broken", "not working", "doesn't work", "doesnt work", "does not work",
        "won't turn on", "wont turn on", "won't flush", "wont flush", "won't lock",
        "won't open", "won't close", "stuck", "jammed",
        "leak", "leaking", "drip", "dripping", "flood", "clogged", "blocked",
        "no hot water", "cold water", "freezing", "too hot", "no heating",
        "heating", "radiator", "thermostat", "air conditioning", "air con", "a/c",
        "light", "bulb", "lamp", "flickering", "power", "outlet", "socket", "plug",
        "tv", "television", "remote", "wifi", "wi-fi", "internet",
        "shower", "toilet", "flush", "sink", "tap", "faucet", "drain", "water pressure",
        "rattl", "creak", "squeak", "beeping", "smoke detector", "alarm beeping",
        "smell", "odor", "odour", "mould", "mold", "damp", "wet",
        "lock", "keycard", "key card", "door handle", "window", "curtain", "blind",
        "safe", "minibar", "fridge", "kettle", "hairdryer", "hair dryer",
        "mattress", "bed frame", "broken glass", "spark", "exposed wire",
        # Spanish / Portuguese
        "no funciona", "estropead", "roto", "rota", "averiad", "arreglar",
        "ducha", "grifo", "lavabo", "inodoro", "váter", "agua caliente", "agua fría",
        "poca agua", "sin agua", "fuga", "gotea", "gotera", "aire acondicionado",
        "calefacción", "calefaccion", "enchufe", "bombilla", "luz", "cerradura",
        "chuveiro", "não funciona", "quebrad", "consertar",
        # French
        "ne fonctionne pas", "ne marche pas", "cassé", "cassée", "en panne",
        "réparer", "douche", "robinet", "toilette", "eau chaude", "eau froide",
        "fuite", "climatisation", "chauffage", "ampoule", "serrure",
        # German
        "funktioniert nicht", "kaputt", "defekt", "reparieren", "dusche",
        "wasserhahn", "heizung", "klimaanlage", "kein warmes wasser", "tropft",
        # Italian
        "non funziona", "rotto", "rotta", "guasto", "riparare", "doccia",
        "rubinetto", "acqua calda", "riscaldamento", "aria condizionata", "perdita",
    ]
    if any(keyword in text for keyword in problem_keywords):
        return True
    # Check standalone "ac" word (not matching words like "back", "place", "actually")
    if re.search(r"\bac\b", text):
        return True
    return False
