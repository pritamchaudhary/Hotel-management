import logging
import re
import time
from typing import Any, Optional
import requests

from config import config
from models import (
    Room, RoomType, Booking, BookingStatus, Guest,
    Event, EventType, Message, MessageTopic
)

logger = logging.getLogger(__name__)


class DayFinishedError(Exception):
    """Raised when the hotel day has ended (HTTP 410 or finished=True)."""


class DayNotStartedError(Exception):
    """Raised when the hotel day has not started yet (HTTP 409)."""


class APIClient:
    def __init__(self):
        self.session = requests.Session()
        self.session.headers.update({
            "Authorization": f"Bearer {config.api_key}",
            "Content-Type": "application/json",
        })
        self.last_request_time = 0.0
        self.last_hotel_time: Optional[int] = None

    def _rate_limit(self):
        elapsed = time.monotonic() - self.last_request_time
        min_interval = 1.0 / config.max_requests_per_second
        if elapsed < min_interval:
            time.sleep(min_interval - elapsed)
        self.last_request_time = time.monotonic()

    def _request(self, method: str, endpoint: str, max_retries: int = 3, **kwargs) -> Any:
        url = f"{config.api_base_url}{endpoint}"
        last_exc: Optional[Exception] = None

        for attempt in range(max_retries):
            self._rate_limit()
            try:
                response = self.session.request(
                    method, url, timeout=config.request_timeout, **kwargs
                )
            except requests.exceptions.RequestException as exc:
                last_exc = exc
                wait = 0.5 * (2 ** attempt)
                logger.warning(f"Network error on {method} {endpoint} (attempt {attempt + 1}): {exc}")
                time.sleep(wait)
                continue

            if response.status_code == 410:
                raise DayFinishedError(response.text)

            if response.status_code == 409:
                # 409 can mean day hasn't started or a state conflict
                try:
                    body = response.json()
                    err = str(body.get("error", "")).lower()
                    if "over" in err or "finished" in err or "ended" in err:
                        raise DayFinishedError(response.text)
                except ValueError:
                    pass
                response.raise_for_status()

            if response.status_code == 429 or response.status_code >= 500:
                retry_after = response.headers.get("Retry-After")
                wait = float(retry_after) if retry_after and retry_after.replace(".", "").isdigit() else (0.6 * (2 ** attempt))
                logger.warning(f"HTTP {response.status_code} on {method} {endpoint}; retrying in {wait:.2f}s")
                time.sleep(wait)
                last_exc = requests.exceptions.HTTPError(response=response)
                continue

            response.raise_for_status()
            data = response.json()
            if isinstance(data, dict) and "hotel_time" in data:
                parsed_t = parse_time_to_minutes(data["hotel_time"])
                if parsed_t is not None:
                    self.last_hotel_time = parsed_t
            return data

        if last_exc:
            raise last_exc
        raise RuntimeError(f"Request failed after {max_retries} attempts: {method} {endpoint}")

    def get_status(self) -> dict:
        return self._request("GET", "/status")

    def get_rooms(self) -> Any:
        return self._request("GET", "/rooms")

    def get_bookings(self, page: Optional[int] = None) -> Any:
        endpoint = "/bookings" if page is None else f"/bookings?page={page}"
        return self._request("GET", endpoint)

    def get_events(self, after: str | int = 0) -> dict:
        return self._request("GET", f"/events?after={after}")

    def assign_room(self, booking_id: str, room: int) -> dict:
        return self._request("POST", "/assign", json={"booking_id": booking_id, "room": int(room)})

    def clean_room(self, room: int) -> dict:
        return self._request("POST", "/clean", json={"room": int(room)})

    def repair_room(self, room: int) -> dict:
        return self._request("POST", "/repair", json={"room": int(room)})

    def reply_message(
        self,
        message_id: str,
        text: str,
        topics: list[str],
        escalate: bool,
    ) -> dict:
        return self._request(
            "POST",
            "/reply",
            json={
                "message_id": message_id,
                "text": text,
                "topics": topics,
                "escalate": bool(escalate),
            },
        )


def format_hotel_time(minutes: Optional[int]) -> str:
    if minutes is None:
        return "??:??"
    hours = (minutes // 60) % 24
    mins = minutes % 60
    return f"{hours:02d}:{mins:02d}"


def parse_time_to_minutes(time_val: Any) -> Optional[int]:
    if time_val is None:
        return None
    if isinstance(time_val, bool):
        return None
    if isinstance(time_val, (int, float)):
        return int(time_val)
    if isinstance(time_val, str):
        s = time_val.strip().lower()
        if not s:
            return None

        # Handle ISO timestamps like 2026-12-12T09:30:00
        iso_match = re.search(r"t(\d{1,2}):(\d{2})", s)
        if iso_match:
            return int(iso_match.group(1)) * 60 + int(iso_match.group(2))

        ampm_match = re.match(r"^(\d{1,2})(?::(\d{2}))?\s*(am|pm)?$", s)
        if ampm_match:
            hour = int(ampm_match.group(1))
            minute = int(ampm_match.group(2) or 0)
            meridiem = ampm_match.group(3)
            if meridiem == "pm" and hour < 12:
                hour += 12
            elif meridiem == "am" and hour == 12:
                hour = 0
            if meridiem is None and ":" not in s:
                # Plain integer string like "540"
                return int(s)
            return hour * 60 + minute

        if s.isdigit():
            return int(s)
    return None


def parse_room_type(type_str: Optional[str]) -> RoomType:
    if not type_str:
        return RoomType.SINGLE
    mapping = {
        "single": RoomType.SINGLE,
        "double": RoomType.DOUBLE,
        "family": RoomType.FAMILY,
    }
    return mapping.get(str(type_str).strip().lower(), RoomType.SINGLE)


def parse_booking_status(status_str: Optional[str]) -> BookingStatus:
    if not status_str:
        return BookingStatus.BOOKED
    mapping = {
        "booked": BookingStatus.BOOKED,
        "confirmed": BookingStatus.BOOKED,
        "pending": BookingStatus.BOOKED,
        "expected": BookingStatus.BOOKED,
        "arrived": BookingStatus.ARRIVED,
        "in_house": BookingStatus.ARRIVED,
        "checked_in": BookingStatus.ARRIVED,
        "staying": BookingStatus.ARRIVED,
        "checked_out": BookingStatus.CHECKED_OUT,
        "departed": BookingStatus.CHECKED_OUT,
        "cancelled": BookingStatus.CANCELLED,
        "canceled": BookingStatus.CANCELLED,
        "no_show": BookingStatus.CANCELLED,
    }
    return mapping.get(str(status_str).strip().lower(), BookingStatus.BOOKED)


def parse_event_type(type_str: Optional[str]) -> EventType:
    if not type_str:
        return EventType.UNKNOWN
    try:
        return EventType(str(type_str).strip())
    except ValueError:
        return EventType.UNKNOWN


def parse_message_topic(topic_str: str) -> MessageTopic:
    try:
        return MessageTopic(topic_str)
    except ValueError:
        return MessageTopic.QUESTION


def room_from_dict(data: Any, current_time: int = 360) -> Optional[Room]:
    if not isinstance(data, dict):
        return None
    room_val = data.get("room", data.get("number"))
    if room_val is None:
        return None
    room_num = int(room_val)
    floor = int(data.get("floor", room_num // 100))
    clean = bool(data.get("clean", True))
    occupied_by = data.get("occupied_by") or None
    cleaner_inside = bool(data.get("cleaner_inside", False))
    dirty_since = None if (clean or occupied_by is not None) else current_time

    return Room(
        number=room_num,
        floor=floor,
        room_type=parse_room_type(data.get("type")),
        occupied_by=occupied_by,
        clean=clean,
        cleaner_inside=cleaner_inside,
        dirty_since=dirty_since,
    )


def booking_from_dict(data: Any) -> Optional[Booking]:
    if not isinstance(data, dict):
        return None
    booking_id = data.get("booking_id")
    if not booking_id:
        return None

    guest_raw = data.get("guest", "Guest")
    if isinstance(guest_raw, dict):
        guest_name = str(guest_raw.get("name") or "Guest")
        room_type_raw = data.get("room_type", guest_raw.get("room_type"))
        children = int(data.get("children", guest_raw.get("children")) or 0)
        step_free = bool(data.get("step_free", guest_raw.get("step_free")) or False)
        nights = int(data.get("nights", guest_raw.get("nights")) or 1)
    else:
        guest_name = str(guest_raw or "Guest")
        room_type_raw = data.get("room_type")
        children = int(data.get("children") or 0)
        step_free = bool(data.get("step_free") or False)
        nights = int(data.get("nights") or 1)

    guest = Guest(
        name=guest_name,
        room_type=parse_room_type(room_type_raw),
        children=children,
        step_free=step_free,
        nights=nights,
    )

    room_val = data.get("room")
    room_num = int(room_val) if room_val is not None and str(room_val).strip() != "" else None

    return Booking(
        booking_id=str(booking_id),
        guest=guest,
        status=parse_booking_status(data.get("status")),
        room=room_num,
        comment=str(data.get("comment") or ""),
        arrival_time=parse_time_to_minutes(data.get("arrival_time")),
        checkout_due=parse_time_to_minutes(data.get("checkout_due")),
    )


def event_from_dict(data: dict) -> Event:
    raw_id = data.get("event_id", "")
    occurred_at = parse_time_to_minutes(data.get("occurred_at"))
    if occurred_at is None:
        occurred_at = 0
    payload = data.get("data")
    if not isinstance(payload, dict):
        payload = {}
    return Event(
        event_id=str(raw_id),
        type=parse_event_type(data.get("type")),
        occurred_at=occurred_at,
        data=payload,
    )


def message_from_event(data: dict, occurred_at: int) -> Message:
    return Message(
        message_id=str(data["message_id"]),
        booking_id=str(data.get("booking_id", "")),
        text=str(data.get("text") or ""),
        received_at=occurred_at,
    )
