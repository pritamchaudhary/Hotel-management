import logging
from typing import Optional
import requests
from models import HotelState, Room, BookingStatus, RoomType

logger = logging.getLogger(__name__)

CLEANING_DURATION = 30
CLEANING_DEADLINE = 240


def get_dirty_rooms(state: HotelState) -> list[Room]:
    occupied_rooms = {
        b.room for b in state.bookings.values()
        if b.status == BookingStatus.ARRIVED and b.room is not None
    }
    return [
        room
        for room in state.rooms.values()
        if room.needs_cleaning
        and room.number not in occupied_rooms
        and state.repair_person.current_room != room.number
    ]


def get_rooms_past_deadline(state: HotelState) -> list[Room]:
    dirty_rooms = get_dirty_rooms(state)
    return [
        room
        for room in dirty_rooms
        if room.dirty_since is not None
        and (state.current_time - room.dirty_since) > CLEANING_DEADLINE
    ]


def _room_cleaning_priority(room: Room, state: HotelState) -> tuple:
    now = state.current_time
    dirty_since = room.dirty_since if room.dirty_since is not None else now
    age = now - dirty_since

    # 1. Critical deadline risk (>= 150 mins out of 240)
    urgent_deadline = 1 if age >= 150 else 0

    # 2. Upcoming or waiting demand match
    demand_score = 0
    for b in state.bookings.values():
        if b.room is not None:
            continue
        if b.status == BookingStatus.ARRIVED or (
            b.status == BookingStatus.BOOKED
            and (b.arrival_time is None or b.arrival_time <= now + 60)
        ):
            weight = 3 if b.status == BookingStatus.ARRIVED else 1
            if b.guest.step_free and room.floor == 1:
                demand_score += 5 * weight
            if b.guest.room_type == RoomType.FAMILY and room.room_type == RoomType.FAMILY:
                demand_score += 4 * weight
            elif b.guest.room_type == RoomType.DOUBLE and room.room_type == RoomType.DOUBLE:
                demand_score += 2 * weight
            elif b.guest.room_type == RoomType.SINGLE and room.room_type == RoomType.SINGLE:
                demand_score += 1 * weight

    # Out-of-service rooms can wait unless nearing 240m deadline
    usable_bonus = 0 if room.out_of_service else 1

    # Higher tuple sorts first when reverse=True
    return (urgent_deadline, usable_bonus, demand_score, age, -room.number)


def assign_cleaning_tasks(state: HotelState, api_client) -> list[int]:
    dirty_rooms = get_dirty_rooms(state)
    if not dirty_rooms:
        return []

    rooms_being_cleaned = {r.number for r in state.rooms.values() if r.cleaner_inside}
    if len(rooms_being_cleaned) >= len(state.cleaners):
        return []

    available_cleaners = [c for c in state.cleaners if c.is_available(state.current_time)]
    if not available_cleaners:
        return []

    dirty_rooms.sort(key=lambda r: _room_cleaning_priority(r, state), reverse=True)
    assigned: list[int] = []

    for cleaner in available_cleaners:
        if len(rooms_being_cleaned) >= len(state.cleaners):
            break
        for room in dirty_rooms:
            if room.number in assigned or room.cleaner_inside or room.is_occupied:
                continue

            try:
                result = api_client.clean_room(room.number)
            except requests.exceptions.HTTPError as exc:
                status_code = exc.response.status_code if exc.response is not None else None
                if status_code == 409:
                    logger.info(f"Cleaning conflict (409) on room {room.number}; pausing cleaner dispatch briefly")
                    cleaner.busy_until = state.current_time + 3
                    return assigned
                logger.warning(f"Failed to send cleaner to room {room.number}: {exc}")
                continue
            except Exception as exc:
                logger.warning(f"Failed to send cleaner to room {room.number}: {exc}")
                continue

            if not isinstance(result, dict) or result.get("success", True):
                cleaner.busy_until = state.current_time + CLEANING_DURATION
                cleaner.current_room = room.number
                room.cleaner_inside = True
                rooms_being_cleaned.add(room.number)
                assigned.append(room.number)
                break

    return assigned


def handle_cleaning_finished(state: HotelState, room_number: Optional[int]):
    if room_number is None:
        return
    room = state.rooms.get(int(room_number))
    if room:
        room.clean = True
        room.cleaner_inside = False
        room.dirty_since = None

    for cleaner in state.cleaners:
        if cleaner.current_room == int(room_number):
            cleaner.current_room = None
            cleaner.busy_until = 0
            break


def mark_room_dirty(state: HotelState, room_number: Optional[int], since_time: Optional[int] = None):
    if room_number is None:
        return
    room = state.rooms.get(int(room_number))
    if room:
        room.clean = False
        if room.dirty_since is None:
            room.dirty_since = since_time if since_time is not None else state.current_time
