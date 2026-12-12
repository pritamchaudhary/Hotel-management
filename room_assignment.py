import re
from typing import Optional
from models import Room, RoomType, Booking, HotelState, BookingStatus


ROOM_TYPE_ORDER = {
    RoomType.SINGLE: 1,
    RoomType.DOUBLE: 2,
    RoomType.FAMILY: 3,
}

FLOOR_WORDS = {
    "ground": 1,
    "first": 1,
    "1st": 1,
    "1": 1,
    "second": 2,
    "2nd": 2,
    "2": 2,
    "third": 3,
    "3rd": 3,
    "3": 3,
    "fourth": 4,
    "4th": 4,
    "4": 4,
    "top": 4,
}


def room_type_from_number(room_number: int) -> RoomType:
    last_digit = room_number % 10
    if last_digit in (1, 2):
        return RoomType.SINGLE
    if last_digit in (3, 4):
        return RoomType.DOUBLE
    return RoomType.FAMILY


def parse_comment_requirements(comment: str) -> dict:
    """Parse guest booking comments into structured room selection preferences."""
    text = (comment or "").lower().strip()
    reqs = {
        "require_floor": None,
        "min_floor": None,
        "max_floor": None,
        "avoid_floors": set(),
        "prefer_high_floor": False,
        "prefer_low_floor": False,
        "prefer_quiet": False,
        "mobility_need": False,
        "min_room_type": None,
        "preferred_rooms": set(),
        "avoid_rooms": set(),
        "near_guest_hint": None,
        "away_guest_hint": None,
    }
    if not text:
        return reqs

    # Negated floor mentions e.g. "not floor 1", "avoid ground floor", "not on the 1st floor"
    neg_floor_pattern = re.compile(
        r"(?:not|avoid|no|away from|off)\s+(?:on\s+)?(?:the\s+)?"
        r"(?:(ground|first|1st|second|2nd|third|3rd|fourth|4th|top)\s+floor|floor\s*([1-4]))"
    )
    for m in neg_floor_pattern.finditer(text):
        word = m.group(1) or m.group(2)
        if word in FLOOR_WORDS:
            reqs["avoid_floors"].add(FLOOR_WORDS[word])

    # Positive explicit floor mentions (only if not immediately preceded by negation)
    pos_floor_pattern = re.compile(
        r"(?:(ground|first|1st|second|2nd|third|3rd|fourth|4th|top)\s+floor|floor\s*([1-4]))"
    )
    matched_pos_floors: list[int] = []
    for m in pos_floor_pattern.finditer(text):
        prefix = text[max(0, m.start() - 18):m.start()]
        if re.search(r"(?:not|avoid|away from|off|no)\s+(?:on\s+)?(?:the\s+)?$", prefix):
            continue
        word = m.group(1) or m.group(2)
        if word in FLOOR_WORDS:
            floor_num = FLOOR_WORDS[word]
            if word == "top":
                reqs["min_floor"] = max(reqs["min_floor"] or 1, 4)
                reqs["prefer_high_floor"] = True
            else:
                matched_pos_floors.append(floor_num)

    if len(matched_pos_floors) == 1:
        reqs["require_floor"] = matched_pos_floors[0]
    elif len(matched_pos_floors) > 1:
        reqs["min_floor"] = min(matched_pos_floors)
        reqs["max_floor"] = max(matched_pos_floors)

    # Also handle "2nd or 3rd floor" where "floor" appears only at the end
    multi_floor = re.search(
        r"\b(ground|first|1st|second|2nd|third|3rd|fourth|4th)\s+(?:or|and|/)\s+"
        r"(ground|first|1st|second|2nd|third|3rd|fourth|4th)\s+floor\b",
        text,
    )
    if multi_floor:
        f1 = FLOOR_WORDS.get(multi_floor.group(1))
        f2 = FLOOR_WORDS.get(multi_floor.group(2))
        if f1 and f2:
            reqs["require_floor"] = None
            reqs["min_floor"] = min(f1, f2)
            reqs["max_floor"] = max(f1, f2)

    # Mobility / step-free hints in comment
    mobility_phrases = [
        "no stairs", "can't do stairs", "cannot do stairs", "cant do stairs",
        "avoid stairs", "difficulty with stairs", "wheelchair", "mobility",
        "crutches", "broken leg", "step free", "step-free", "elderly",
        "stroller", "buggy", "pram", "no lift", "no elevator", "bad knee", "bad hip",
    ]
    if any(p in text for p in mobility_phrases):
        reqs["mobility_need"] = True
        if reqs["require_floor"] is None:
            reqs["require_floor"] = 1

    # High / low floor preferences
    if any(p in text for p in ["high floor", "higher floor", "upper floor", "upstairs"]):
        reqs["min_floor"] = max(reqs["min_floor"] or 1, 3)
        reqs["prefer_high_floor"] = True
    elif any(p in text for p in ["good view", "nice view", "great view", "city view", "best view", "view"]):
        reqs["prefer_high_floor"] = True
        if reqs["min_floor"] is None:
            reqs["min_floor"] = 3

    if any(p in text for p in ["low floor", "lower floor", "scared of heights", "afraid of heights", "fear of heights"]):
        reqs["max_floor"] = min(reqs["max_floor"] or 4, 2)
        reqs["prefer_low_floor"] = True

    # "nothing above the second floor", "no higher than floor 2", "below 3rd floor"
    above_match = re.search(
        r"(?:nothing above|no higher than|not above|max)\s+(?:the\s+)?(?:(ground|first|1st|second|2nd|third|3rd|fourth|4th)\s+floor|floor\s*([1-4]))",
        text,
    )
    if above_match:
        w = above_match.group(1) or above_match.group(2)
        if w in FLOOR_WORDS:
            reqs["max_floor"] = min(reqs["max_floor"] or 4, FLOOR_WORDS[w])
            reqs["prefer_low_floor"] = True

    below_match = re.search(
        r"(?:below|under)\s+(?:the\s+)?(?:(second|2nd|third|3rd|fourth|4th)\s+floor|floor\s*([2-4]))",
        text,
    )
    if below_match:
        w = below_match.group(1) or below_match.group(2)
        if w in FLOOR_WORDS:
            reqs["max_floor"] = min(reqs["max_floor"] or 4, max(1, FLOOR_WORDS[w] - 1))
            reqs["prefer_low_floor"] = True

    # Quiet / away from lobby/street/noise
    if any(p in text for p in [
        "quiet", "light sleeper", "peaceful", "silent", "away from street",
        "away from the street", "away from road", "away from the road",
        "away from lobby", "away from the lobby", "away from reception",
        "away from the reception", "no noise", "sensitive to noise",
    ]):
        reqs["prefer_quiet"] = True
        reqs["avoid_floors"].add(1)

    # Room size / bed / cot requests
    if any(p in text for p in ["family room", "extra bed", "cot", "crib", "bunk", "travel cot", "rollaway"]):
        reqs["min_room_type"] = RoomType.FAMILY
    elif any(p in text for p in [
        "double bed", "double room", "bigger room", "larger room",
        "bigger bed", "larger bed", "queen bed", "king bed",
        "spacious", "extra space", "two beds",
    ]):
        if reqs["min_room_type"] is None:
            reqs["min_room_type"] = RoomType.DOUBLE

    # Specific room numbers e.g. "room 304", "not 101", "away from 203"
    for m in re.finditer(r"\b([1-4]0[1-5])\b", text):
        rnum = int(m.group(1))
        prefix = text[max(0, m.start() - 22):m.start()]
        if re.search(r"(?:not|avoid|away from|except|don't want|dont want|no)\s*(?:room\s*)?$", prefix):
            reqs["avoid_rooms"].add(rnum)
            if "away from" in prefix:
                reqs["avoid_rooms"].update({rnum - 1, rnum + 1})
        else:
            reqs["preferred_rooms"].add(rnum)

    # Proximity to another guest name e.g. "next to Smith", "near Jane Doe", "same floor as Bob"
    near_match = re.search(
        r"(?:near|next to|close to|adjacent to|same floor as|together with)\s+([a-z][a-z\s'-]{1,30})",
        text,
    )
    if near_match:
        hint = re.split(r"[.,;!]|(?:\band\b|\bbut\b|\bplease\b)", near_match.group(1))[0].strip()
        if hint and hint not in {"lift", "elevator", "stairs", "lobby", "reception", "exit"}:
            reqs["near_guest_hint"] = hint

    away_match = re.search(r"away from\s+([a-z][a-z\s'-]{1,30})", text)
    if away_match:
        hint = re.split(r"[.,;!]|(?:\band\b|\bbut\b|\bplease\b)", away_match.group(1))[0].strip()
        if hint and hint not in {"lift", "elevator", "stairs", "lobby", "reception", "street", "road", "noise"}:
            reqs["away_guest_hint"] = hint

    return reqs


def _find_guest_rooms_by_hint(state: Optional[HotelState], hint: Optional[str]) -> list[int]:
    if not state or not hint:
        return []
    hint_l = hint.lower().strip()
    matches = []
    for b in state.bookings.values():
        if b.room and b.status in (BookingStatus.ARRIVED, BookingStatus.BOOKED):
            if hint_l in b.guest.name.lower():
                matches.append(b.room)
    return matches


def room_suits_hard_requirements(
    room: Room, booking: Booking, state: Optional[HotelState] = None
) -> bool:
    """Hard rules that MUST never be violated for an assigned or occupied room."""
    if room.out_of_service:
        return False

    if state and room.floor in state.blocked_floors:
        return False

    if ROOM_TYPE_ORDER[room.room_type] < ROOM_TYPE_ORDER[booking.guest.room_type]:
        return False

    if booking.guest.step_free and room.floor != 1:
        return False

    if state and state.elevator_out:
        reqs = parse_comment_requirements(booking.comment)
        if reqs["mobility_need"] and room.floor != 1:
            return False

    return True


def room_meets_comment_constraints(
    room: Room, booking: Booking, state: Optional[HotelState] = None
) -> bool:
    """Check whether room satisfies soft/comment constraints."""
    reqs = parse_comment_requirements(booking.comment)

    if reqs["require_floor"] is not None and room.floor != reqs["require_floor"]:
        return False
    if room.floor in reqs["avoid_floors"]:
        return False
    if reqs["min_floor"] is not None and room.floor < reqs["min_floor"]:
        return False
    if reqs["max_floor"] is not None and room.floor > reqs["max_floor"]:
        return False
    if reqs["min_room_type"] is not None:
        if ROOM_TYPE_ORDER[room.room_type] < ROOM_TYPE_ORDER[reqs["min_room_type"]]:
            return False
    if reqs["preferred_rooms"] and room.number not in reqs["preferred_rooms"]:
        return False
    if room.number in reqs["avoid_rooms"]:
        return False

    return True


def room_meets_requirements(
    room: Room, booking: Booking, state: Optional[HotelState] = None
) -> bool:
    """Compatibility helper: room must be available AND satisfy hard + comment constraints."""
    if not room.is_available:
        return False
    if not room_suits_hard_requirements(room, booking, state):
        return False
    return room_meets_comment_constraints(room, booking, state)


def _upcoming_step_free_demand(state: Optional[HotelState], horizon_mins: int = 120) -> int:
    if not state:
        return 0
    now = state.current_time
    count = 0
    for b in state.bookings.values():
        if b.status == BookingStatus.BOOKED and b.room is None and b.guest.step_free:
            if b.arrival_time is None or b.arrival_time <= now + horizon_mins:
                count += 1
    return count


def _score_room(
    room: Room,
    booking: Booking,
    state: Optional[HotelState] = None,
    allow_relaxed_comments: bool = False,
) -> float:
    reqs = parse_comment_requirements(booking.comment)
    score = 0.0

    # 1. Exact vs upgraded room type (preserve larger rooms unless requested)
    desired_type = reqs["min_room_type"] or booking.guest.room_type
    if ROOM_TYPE_ORDER[desired_type] < ROOM_TYPE_ORDER[booking.guest.room_type]:
        desired_type = booking.guest.room_type

    tier_diff = ROOM_TYPE_ORDER[room.room_type] - ROOM_TYPE_ORDER[desired_type]
    if tier_diff == 0:
        score += 400
    elif tier_diff > 0:
        score -= 120 * tier_diff
    else:
        # Room is smaller than comment upgrade request (e.g. wanted family, only double free)
        score -= 1500

    # 2. Comment constraints
    if reqs["preferred_rooms"]:
        if room.number in reqs["preferred_rooms"]:
            score += 2000
        elif not allow_relaxed_comments:
            score -= 2000

    if room.number in reqs["avoid_rooms"]:
        score -= 2000

    if reqs["require_floor"] is not None:
        if room.floor == reqs["require_floor"]:
            score += 2000
        else:
            score -= 2000

    if room.floor in reqs["avoid_floors"]:
        score -= 1800

    if reqs["min_floor"] is not None:
        if room.floor >= reqs["min_floor"]:
            score += 600
        else:
            score -= 1600

    if reqs["max_floor"] is not None:
        if room.floor <= reqs["max_floor"]:
            score += 600
        else:
            score -= 1600

    if reqs["prefer_high_floor"] or reqs["prefer_quiet"]:
        score += room.floor * 80
    elif reqs["prefer_low_floor"]:
        score += (5 - room.floor) * 80

    # 3. Proximity to referenced guests
    near_rooms = _find_guest_rooms_by_hint(state, reqs["near_guest_hint"])
    if near_rooms:
        if any(abs(room.number - nr) == 1 for nr in near_rooms):
            score += 900
        elif any(room.floor == nr // 100 for nr in near_rooms):
            score += 500
        else:
            score -= 300

    away_rooms = _find_guest_rooms_by_hint(state, reqs["away_guest_hint"])
    if away_rooms:
        if any(room.floor == ar // 100 for ar in away_rooms):
            score -= 800

    # 4. Preserve Floor 1 for step-free guests!
    wants_floor_1 = (
        booking.guest.step_free
        or reqs["require_floor"] == 1
        or reqs["mobility_need"]
        or reqs["prefer_low_floor"]
    )
    if not wants_floor_1:
        if room.floor == 1:
            demand = _upcoming_step_free_demand(state)
            score -= 700 + (demand * 300)
        else:
            # Prefer middle-to-upper floors (2, 3, 4) smoothly so Floor 1 stays open
            score += room.floor * 15

    # 5. Respect reservation tag if room was held for someone else
    if room.reserved_for and room.reserved_for != booking.booking_id:
        score -= 1200

    # Deterministic tie-breaker
    score -= room.number * 0.01
    return score


def find_best_room(
    rooms: dict[int, Room],
    booking: Booking,
    state: Optional[HotelState] = None,
    allow_relaxed_comments: bool = False,
) -> Optional[int]:
    """Select the best currently available clean room for a booking."""
    candidates = [
        room
        for room in rooms.values()
        if room.is_available and room_suits_hard_requirements(room, booking, state)
    ]
    if not candidates:
        return None

    if not allow_relaxed_comments:
        comment_matched = [
            r for r in candidates if room_meets_comment_constraints(r, booking, state)
        ]
        if comment_matched:
            candidates = comment_matched
        else:
            return None

    candidates.sort(
        key=lambda r: _score_room(r, booking, state, allow_relaxed_comments),
        reverse=True,
    )
    return candidates[0].number


def should_wait_for_better_room(
    state: HotelState, booking: Booking, candidate_room_number: int
) -> bool:
    """
    Avoid burning a scarce Floor 1 room on a non-step-free guest if:
    - A step_free guest is waiting or arriving soon, AND
    - Another suitable non-Floor-1 room is currently being cleaned and will finish
      before this guest's 30-minute wait limit, AND
    - This guest still has plenty of wait buffer (< 18 mins waited).
    """
    candidate = state.rooms.get(candidate_room_number)
    if not candidate:
        return False

    arrived_at = booking.arrived_at if booking.arrived_at is not None else booking.arrival_time
    if arrived_at is None:
        return False
    waited = state.current_time - arrived_at
    if waited >= 18:
        return False

    reqs = parse_comment_requirements(booking.comment)
    wants_floor_1 = booking.guest.step_free or reqs["require_floor"] == 1 or reqs["mobility_need"]
    if candidate.floor == 1 and not wants_floor_1:
        step_free_waiting_or_soon = any(
            b.booking_id != booking.booking_id
            and b.room is None
            and b.status in (BookingStatus.BOOKED, BookingStatus.ARRIVED)
            and b.guest.step_free
            and (b.arrival_time is None or b.arrival_time <= state.current_time + 45)
            for b in state.bookings.values()
        )
        if step_free_waiting_or_soon:
            # Check if a non-Floor-1 room is currently being cleaned and will finish in time
            for r in state.rooms.values():
                if (
                    r.floor > 1
                    and r.cleaner_inside
                    and r.occupied_by is None
                    and room_suits_hard_requirements(r, booking, state)
                    and room_meets_comment_constraints(r, booking, state)
                ):
                    return True
    return False


def should_move_guest(
    current_room: Room, booking: Booking, state_or_rooms
) -> Optional[int]:
    """
    Determine if an already-checked-in guest MUST be moved for a good reason
    (e.g., room out of service, blocked floor, or booking changed to step_free).
    Never move a guest whose current room already satisfies hard requirements!
    """
    if isinstance(state_or_rooms, HotelState):
        state = state_or_rooms
        rooms = state.rooms
    else:
        state = None
        rooms = state_or_rooms

    if room_suits_hard_requirements(current_room, booking, state):
        return None

    # Current room violates a hard constraint -> find a valid replacement
    new_room = find_best_room(rooms, booking, state, allow_relaxed_comments=False)
    if new_room is None:
        new_room = find_best_room(rooms, booking, state, allow_relaxed_comments=True)
    return new_room


def get_arriving_bookings(state: HotelState) -> list[Booking]:
    """Return bookings that have arrived and still need a room (oldest arrival first)."""
    waiting = []
    for booking in state.bookings.values():
        if booking.status == BookingStatus.ARRIVED and booking.room is None:
            waiting.append(booking)
    waiting.sort(
        key=lambda b: (
            b.arrived_at if b.arrived_at is not None else (b.arrival_time or 0),
            not b.guest.step_free,  # prioritize step-free if arrived at same minute
        )
    )
    return waiting


def get_waiting_guests(state: HotelState) -> list[Booking]:
    """Alias for arrived guests still waiting without a room within the 30-min window."""
    now = state.current_time
    waiting = []
    for booking in get_arriving_bookings(state):
        arrived_at = booking.arrived_at if booking.arrived_at is not None else booking.arrival_time
        if arrived_at is None or (now - arrived_at) < 30:
            waiting.append(booking)
    return waiting
