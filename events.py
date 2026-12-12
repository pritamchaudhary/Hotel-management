import logging
from typing import Optional

from api_client import (
    booking_from_dict,
    event_from_dict,
    message_from_event,
    parse_booking_status,
    parse_room_type,
    parse_time_to_minutes,
)
from cleaning import handle_cleaning_finished, mark_room_dirty
from models import BookingStatus, Event, EventType, HotelState
from notice_handler import register_notice
from repairs import handle_repair_finished

logger = logging.getLogger(__name__)


def _apply_booking_changes(booking, changes: dict):
    if "room_type" in changes:
        booking.guest.room_type = parse_room_type(changes["room_type"])
    if "step_free" in changes:
        booking.guest.step_free = bool(changes["step_free"])
    if "children" in changes and changes["children"] is not None:
        booking.guest.children = int(changes["children"])
    if "nights" in changes and changes["nights"] is not None:
        booking.guest.nights = int(changes["nights"])
    if "comment" in changes:
        booking.comment = str(changes["comment"] or "")
    if "status" in changes:
        booking.status = parse_booking_status(changes["status"])
    if "arrival_time" in changes:
        booking.arrival_time = parse_time_to_minutes(changes["arrival_time"])
    if "checkout_due" in changes:
        booking.checkout_due = parse_time_to_minutes(changes["checkout_due"])
    if "room" in changes:
        val = changes["room"]
        booking.room = int(val) if val is not None and str(val).strip() != "" else None
    if "guest" in changes and isinstance(changes["guest"], str):
        booking.guest.name = changes["guest"]


def process_event(state: HotelState, event: Event, api_client=None) -> bool:
    if event.event_id and event.event_id in state.seen_event_ids:
        return False

    if event.event_id:
        state.seen_event_ids.add(event.event_id)
        # Keep backward-compatible numeric tracking when event_id is numeric
        digits = event.event_id[1:] if event.event_id.startswith("E") else event.event_id
        if digits.isdigit():
            state.last_event_id = max(state.last_event_id, int(digits))

    data = event.data or {}

    if event.type == EventType.BOOKING_CREATED:
        payload = data.get("booking") if isinstance(data.get("booking"), dict) else data
        booking = booking_from_dict(payload)
        if booking:
            if booking.booking_id in state.cancelled_booking_ids:
                booking.status = BookingStatus.CANCELLED
                booking.room = None
            elif booking.booking_id in state.checked_out_bookings:
                booking.status = BookingStatus.CHECKED_OUT
                booking.checked_out_at = state.checked_out_bookings[booking.booking_id]
                booking.room = None
            elif booking.booking_id in state.pending_arrivals:
                booking.status = BookingStatus.ARRIVED
                booking.arrived_at = state.pending_arrivals.pop(booking.booking_id)
            state.bookings[booking.booking_id] = booking
            if booking.room and booking.status == BookingStatus.ARRIVED and booking.room in state.rooms:
                state.rooms[booking.room].occupied_by = booking.booking_id

    elif event.type == EventType.BOOKING_CHANGED:
        booking_id = data.get("booking_id")
        booking = state.bookings.get(str(booking_id)) if booking_id else None
        if booking:
            changes = data.get("changes") if isinstance(data.get("changes"), dict) else data
            _apply_booking_changes(booking, changes)

    elif event.type == EventType.BOOKING_CANCELLED:
        booking_id = str(data.get("booking_id") or "")
        if booking_id:
            state.cancelled_booking_ids.add(booking_id)
            state.pending_arrivals.pop(booking_id, None)
        booking = state.bookings.get(booking_id) if booking_id else None
        if booking:
            was_arrived = booking.status == BookingStatus.ARRIVED
            old_room = booking.room
            booking.status = BookingStatus.CANCELLED
            booking.room = None
            if old_room and old_room in state.rooms:
                room = state.rooms[old_room]
                if room.occupied_by == booking.booking_id:
                    room.occupied_by = None
                if was_arrived:
                    mark_room_dirty(state, old_room, since_time=event.occurred_at)

    elif event.type == EventType.GUEST_ARRIVED:
        booking_id = str(data.get("booking_id", ""))
        booking = state.bookings.get(booking_id)
        if booking:
            booking.status = BookingStatus.ARRIVED
            if booking.arrived_at is None:
                booking.arrived_at = event.occurred_at
            event_room = data.get("room")
            if event_room is not None and str(event_room).strip() != "":
                rnum = int(event_room)
                booking.room = rnum
                if rnum in state.rooms:
                    state.rooms[rnum].occupied_by = booking_id
        elif booking_id and booking_id not in state.cancelled_booking_ids and booking_id not in state.checked_out_bookings:
            state.pending_arrivals[booking_id] = event.occurred_at

    elif event.type == EventType.GUEST_CHECKED_OUT:
        booking_id = str(data.get("booking_id", ""))
        if booking_id:
            state.checked_out_bookings[booking_id] = event.occurred_at
            state.pending_arrivals.pop(booking_id, None)
        room_number = data.get("room")
        booking = state.bookings.get(booking_id)
        if booking:
            if room_number is None:
                room_number = booking.room
            booking.status = BookingStatus.CHECKED_OUT
            booking.checked_out_at = event.occurred_at
            booking.room = None
        if room_number is not None:
            rnum = int(room_number)
            if rnum in state.rooms:
                state.rooms[rnum].occupied_by = None
            mark_room_dirty(state, rnum, since_time=event.occurred_at)

    elif event.type == EventType.MESSAGE_RECEIVED:
        if "message_id" in data:
            msg = message_from_event(data, event.occurred_at)
            if msg.message_id not in state.messages:
                state.messages[msg.message_id] = msg

    elif event.type == EventType.CLEANING_FINISHED:
        room_number = data.get("room")
        handle_cleaning_finished(state, room_number)

    elif event.type == EventType.REPAIR_FINISHED:
        room_number = data.get("room")
        handle_repair_finished(state, room_number)

    elif event.type == EventType.NOTICE:
        text = str(data.get("text") or "")
        if text:
            register_notice(state, text, event.occurred_at)

    return True


def poll_events(state: HotelState, api_client, max_pages: int = 20) -> list[Event]:
    """Fetch all new events across paginated /events responses."""
    all_events: list[Event] = []
    for _ in range(max_pages):
        response = api_client.get_events(state.events_cursor)
        if not isinstance(response, dict):
            break
        events_data = response.get("events", [])
        next_cursor = response.get("next")

        for raw in events_data:
            ev = event_from_dict(raw)
            if ev.event_id not in state.seen_event_ids:
                all_events.append(ev)

        if next_cursor is not None and next_cursor != state.events_cursor and len(events_data) > 0:
            state.events_cursor = next_cursor
        else:
            if next_cursor is not None:
                state.events_cursor = next_cursor
            break

    return all_events
