import logging
import re
from pathlib import Path
from typing import Optional

from api_client import format_hotel_time, parse_time_to_minutes
from cleaning import mark_room_dirty
from models import BookingStatus, HotelState, NoticeRecord
from repairs import add_repair_request
from room_assignment import find_best_room, parse_comment_requirements

logger = logging.getLogger(__name__)

FLOOR_MAP = {
    "ground": 1, "first": 1, "1st": 1, "1": 1,
    "second": 2, "2nd": 2, "2": 2,
    "third": 3, "3rd": 3, "3": 3,
    "fourth": 4, "4th": 4, "4": 4,
    "top": 4,
}


def parse_notice_deadline(text: str, occurred_at: int) -> int:
    """Extract deadline in hotel minutes from plain-English notice text."""
    lower = text.lower()

    # Relative deadlines: "within 90 minutes", "within 2 hours", "in 45 mins"
    rel_min = re.search(r"(?:within|in)\s+(\d+)\s*(?:min|mins|minute|minutes)\b", lower)
    if rel_min:
        return occurred_at + int(rel_min.group(1))

    rel_hr = re.search(r"(?:within|in)\s+(\d+(?:\.\d+)?)\s*(?:hr|hrs|hour|hours)\b", lower)
    if rel_hr:
        return occurred_at + int(float(rel_hr.group(1)) * 60)

    # Absolute clock deadlines: "by 16:00", "at 16:49", "before 4:30 pm", "deadline 15:00"
    abs_match = re.search(
        r"(?:by|at|before|deadline(?:\s+is)?|no later than)\s+(\d{1,2}(?::\d{2})?\s*(?:am|pm)?)",
        lower,
    )
    if abs_match:
        parsed = parse_time_to_minutes(abs_match.group(1))
        if parsed is not None:
            return parsed

    # Fallback: any HH:MM or Xpm time mentioned
    any_time = re.search(r"\b(\d{1,2}:\d{2}\s*(?:am|pm)?|\d{1,2}\s*(?:am|pm))\b", lower)
    if any_time:
        parsed = parse_time_to_minutes(any_time.group(1))
        if parsed is not None and parsed > occurred_at:
            return parsed

    return occurred_at + 120


def parse_hold_duration_minutes(text: str) -> Optional[int]:
    """Extract hold duration like 'stay that way for one hour' or 'for 90 minutes'."""
    lower = text.lower()
    word_nums = {"one": 1, "two": 2, "three": 3, "four": 4, "half": 0.5}
    hr_match = re.search(r"(?:stay\s+that\s+way|keep\s+empty|remain\s+empty|stay\s+empty|hold)\s+for\s+(\d+|one|two|three|four|half)\s*(?:hr|hrs|hour|hours)\b", lower)
    if hr_match:
        val = hr_match.group(1)
        num = float(word_nums[val]) if val in word_nums else float(val)
        return int(num * 60)
    min_match = re.search(r"(?:stay\s+that\s+way|keep\s+empty|remain\s+empty|stay\s+empty|hold)\s+for\s+(\d+)\s*(?:min|mins|minute|minutes)\b", lower)
    if min_match:
        return int(min_match.group(1))
    return None


def extract_target_rooms_and_floors(text: str, state: HotelState) -> tuple[set[int], set[int]]:
    """Identify specific rooms and floors referenced in a notice."""
    lower = text.lower()
    target_rooms: set[int] = set()
    target_floors: set[int] = set()

    # Room ranges like "201-205" or "201 to 205"
    for m in re.finditer(r"\b([1-4]0[1-5])\s*(?:-|to|through)\s*([1-4]0[1-5])\b", lower):
        start, end = int(m.group(1)), int(m.group(2))
        for rnum in range(min(start, end), max(start, end) + 1):
            if rnum in state.rooms:
                target_rooms.add(rnum)

    # Individual room numbers
    for m in re.finditer(r"\b([1-4]0[1-5])\b", lower):
        rnum = int(m.group(1))
        if rnum in state.rooms:
            target_rooms.add(rnum)

    # Floor mentions: "floor 3", "floors 2 and 3", "3rd floor", "ground floor", "top floor"
    for m in re.finditer(r"(?:floor|floors)\s*([1-4](?:\s*(?:,|and|&)\s*[1-4])*)", lower):
        for d in re.findall(r"[1-4]", m.group(1)):
            target_floors.add(int(d))

    for m in re.finditer(r"\b(ground|first|1st|second|2nd|third|3rd|fourth|4th|top)\s+floor\b", lower):
        word = m.group(1)
        if word in FLOOR_MAP:
            target_floors.add(FLOOR_MAP[word])

    # Notices may refer to floors indirectly, e.g. "nobody can stay above that floor"
    # after naming floor 3. In this hotel that means the next floor (floor 4).
    if re.search(r"\babove\s+that\s+floor\b", lower) and target_floors:
        base_floor = max(target_floors)
        target_floors = set()
        next_floor = base_floor + 1
        if next_floor <= 4:
            target_floors.add(next_floor)

    return target_rooms, target_floors


def _write_notice_alert_file(record: NoticeRecord):
    alert_path = Path(__file__).parent / "NOTICE_ALERT.txt"
    content = (
        f"=== HOTEL NOTICE RECEIVED ===\n"
        f"Occurred at : {format_hotel_time(record.occurred_at)} ({record.occurred_at})\n"
        f"Deadline    : {format_hotel_time(record.deadline)} ({record.deadline})\n"
        f"Text        : {record.text}\n"
        f"Actions     : {'; '.join(record.actions_taken) if record.actions_taken else 'Pending'}\n"
        f"Handled     : {record.handled}\n"
    )
    try:
        alert_path.write_text(content, encoding="utf-8")
    except Exception as exc:
        logger.warning(f"Could not write NOTICE_ALERT.txt: {exc}")


def register_notice(state: HotelState, text: str, occurred_at: int) -> NoticeRecord:
    deadline = parse_notice_deadline(text, occurred_at)
    hold_mins = parse_hold_duration_minutes(text)
    release_at = (deadline + hold_mins) if hold_mins else None
    record = NoticeRecord(
        text=text,
        occurred_at=occurred_at,
        deadline=deadline,
        release_at=release_at,
    )
    state.notice = text
    state.notice_deadline = deadline
    state.notices.append(record)

    banner = (
        "\n" + "=" * 72 + "\n"
        f"  [MID-DAY NOTICE] @ {format_hotel_time(occurred_at)} | Deadline: {format_hotel_time(deadline)}\n"
        f"  {text}\n"
        + "=" * 72
    )
    logger.warning(banner)
    _write_notice_alert_file(record)
    return record


def _move_guest_out_of_room(state: HotelState, room_number: int, api_client, reason: str) -> Optional[int]:
    room = state.rooms.get(room_number)
    if not room or not room.is_occupied:
        return None

    booking = state.bookings.get(room.occupied_by)
    if not booking:
        booking = next(
            (b for b in state.bookings.values() if b.room == room_number and b.status == BookingStatus.ARRIVED),
            None,
        )
    if not booking:
        return None

    new_room_num = find_best_room(state.rooms, booking, state, allow_relaxed_comments=False)
    if new_room_num is None:
        new_room_num = find_best_room(state.rooms, booking, state, allow_relaxed_comments=True)

    if new_room_num is None or new_room_num == room_number:
        logger.warning(f"No clean suitable replacement room yet to move {booking.booking_id} from {room_number} ({reason})")
        return None

    try:
        result = api_client.assign_room(booking.booking_id, new_room_num)
    except Exception as exc:
        logger.error(f"API error moving {booking.booking_id} from {room_number} to {new_room_num}: {exc}")
        return None

    if not isinstance(result, dict) or result.get("success", True):
        room.occupied_by = None
        mark_room_dirty(state, room_number)
        new_room = state.rooms[new_room_num]
        new_room.occupied_by = booking.booking_id
        booking.room = new_room_num
        logger.info(f"Notice action ({reason}): moved booking {booking.booking_id} from {room_number} -> {new_room_num}")
        return new_room_num

    return None


def enforce_active_notices(state: HotelState, api_client):
    """Apply and continuously enforce active notices until resolved (without duplicating one-time tasks)."""
    for record in state.notices:
        text = record.text.lower()
        target_rooms, target_floors = extract_target_rooms_and_floors(record.text, state)

        # Auto-release time-bounded holds (e.g., "empty at 16:49 and stay that way for one hour")
        if record.release_at is not None and state.current_time >= record.release_at:
            for rnum in target_rooms:
                if rnum in state.rooms and state.rooms[rnum].out_of_service_reason == "notice_blocked":
                    state.rooms[rnum].out_of_service = False
                    state.rooms[rnum].out_of_service_reason = ""
            record.handled = True
            continue

        # Handle explicit reopening / clearance notices
        if any(w in text for w in ["reopened", "back in service", "cleared", "resolved", "fixed and ready"]):
            for f in target_floors:
                state.blocked_floors.discard(f)
            for rnum in target_rooms:
                if rnum in state.rooms:
                    state.rooms[rnum].out_of_service = False
                    state.rooms[rnum].out_of_service_reason = ""
            if "elevator" in text or "lift" in text:
                state.elevator_out = False
            record.handled = True
            continue

        # Determine affected rooms from explicit rooms or floors
        affected_rooms: set[int] = set(target_rooms)
        for rnum, room in state.rooms.items():
            if room.floor in target_floors:
                affected_rooms.add(rnum)

        vacate_keywords = [
            "vacate", "evacuate", "move", "moved", "clear", "empty", "out of order",
            "out of service", "close", "closed", "shut", "unusable",
            "stuck",
            "leak", "flood", "water", "heating", "power", "electric",
            "pest", "bedbug", "cockroach", "mold", "mould", "gas", "fumes",
            "unsafe", "smoke", "fire", "construction", "noisy work",
        ]
        # Note: exclude "inspector" / "inspection" from triggering room repairs
        repair_keywords = [
            "repair", "fix", "broken", "leak", "heating", "plumb",
            "electric", "power", "fault", "outage",
        ]
        # Only trigger extra cleaning when notice specifically asks to sanitize/deep-clean
        # (vacated rooms are already marked dirty automatically when moved!)
        deep_clean_keywords = [
            "sanitize", "sanitise", "deep clean", "deep-clean", "disinfect",
        ]

        is_elevator_issue = ("elevator" in text or "lift" in text) and any(
            w in text for w in ["out", "broken", "down", "not working", "repair", "closed", "maintenance"]
        )
        wants_vacate = any(k in text for k in vacate_keywords)
        wants_repair = any(k in text for k in repair_keywords) and not re.search(
            r"\bfixed\s+tomorrow\b", text
        )
        wants_deep_clean = any(k in text for k in deep_clean_keywords)

        all_resolved = True

        # 1. Elevator outage handling
        if is_elevator_issue:
            state.elevator_out = True
            for room in list(state.rooms.values()):
                if room.floor > 1 and room.is_occupied:
                    booking = state.bookings.get(room.occupied_by)
                    if not booking:
                        continue
                    reqs = parse_comment_requirements(booking.comment)
                    needs_floor_1 = (
                        booking.guest.step_free
                        or reqs["mobility_need"]
                        or "all guests" in text
                        or "evacuate" in text
                    )
                    if needs_floor_1:
                        moved_to = _move_guest_out_of_room(state, room.number, api_client, "elevator_out")
                        if moved_to:
                            record.actions_taken.append(f"Moved {booking.booking_id} from {room.number} to {moved_to} (elevator)")
                        else:
                            all_resolved = False

        # 2. Block and vacate affected floors / rooms
        if wants_vacate and affected_rooms:
            if target_floors and not target_rooms:
                state.blocked_floors.update(target_floors)

            for rnum in sorted(affected_rooms):
                room = state.rooms.get(rnum)
                if not room:
                    continue
                room.out_of_service = True
                if not room.out_of_service_reason:
                    room.out_of_service_reason = "repair_required" if wants_repair else "notice_blocked"

                if room.is_occupied:
                    moved_to = _move_guest_out_of_room(state, rnum, api_client, "notice_vacate")
                    if moved_to:
                        record.actions_taken.append(f"Vacated {rnum} -> {moved_to}")
                    else:
                        all_resolved = False

        # 3 & 4. One-time repair / deep-clean triggers (never re-trigger after completion!)
        if not record.initial_triggers_applied:
            if wants_repair and affected_rooms:
                for rnum in sorted(affected_rooms):
                    add_repair_request(
                        state,
                        rnum,
                        requested_at=record.occurred_at,
                        deadline=record.deadline,
                        priority=2,
                        reason="notice",
                    )
                record.actions_taken.append(f"Queued urgent repair for rooms {sorted(affected_rooms)}")

            if wants_deep_clean and affected_rooms:
                for rnum in sorted(affected_rooms):
                    room = state.rooms.get(rnum)
                    if room and not room.is_occupied and room.clean:
                        mark_room_dirty(state, rnum, since_time=record.occurred_at)
                record.actions_taken.append(f"Marked rooms {sorted(affected_rooms)} for deep clean")

            if any(k in text for k in ["reserve", "keep free", "hold room", "hold a"]):
                for rnum in sorted(affected_rooms):
                    room = state.rooms.get(rnum)
                    if room and not room.is_occupied:
                        room.reserved_for = "notice"
                record.actions_taken.append(f"Reserved rooms {sorted(affected_rooms)}")

            record.initial_triggers_applied = True

        if all_resolved:
            record.handled = True
        _write_notice_alert_file(record)
