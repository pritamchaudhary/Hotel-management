from dataclasses import dataclass, field
from enum import Enum
from typing import Optional


class RoomType(Enum):
    SINGLE = "single"
    DOUBLE = "double"
    FAMILY = "family"


class BookingStatus(Enum):
    BOOKED = "booked"
    ARRIVED = "arrived"
    CHECKED_OUT = "checked_out"
    CANCELLED = "cancelled"


class EventType(Enum):
    BOOKING_CREATED = "booking.created"
    BOOKING_CHANGED = "booking.changed"
    BOOKING_CANCELLED = "booking.cancelled"
    GUEST_ARRIVED = "guest.arrived"
    GUEST_CHECKED_OUT = "guest.checked_out"
    MESSAGE_RECEIVED = "message.received"
    CLEANING_FINISHED = "cleaning.finished"
    REPAIR_FINISHED = "repair.finished"
    NOTICE = "notice"
    UNKNOWN = "unknown"


class MessageTopic(Enum):
    ROOM_PROBLEM = "room_problem"
    NOISE = "noise"
    LATE_ARRIVAL = "late_arrival"
    EARLY_CHECKIN = "early_checkin"
    REFUND = "refund"
    LOST_PROPERTY = "lost_property"
    SAFETY = "safety"
    QUESTION = "question"


@dataclass
class Room:
    number: int
    floor: int
    room_type: RoomType
    occupied_by: Optional[str] = None
    clean: bool = True
    cleaner_inside: bool = False
    dirty_since: Optional[int] = None
    out_of_service: bool = False
    out_of_service_reason: str = ""
    reserved_for: Optional[str] = None

    @property
    def is_occupied(self) -> bool:
        return self.occupied_by is not None

    @property
    def is_available(self) -> bool:
        return (
            self.occupied_by is None
            and self.clean
            and not self.cleaner_inside
            and not self.out_of_service
        )

    @property
    def needs_cleaning(self) -> bool:
        return (
            not self.clean
            and not self.cleaner_inside
            and not self.is_occupied
        )


@dataclass
class Guest:
    name: str
    room_type: RoomType
    children: int = 0
    step_free: bool = False
    nights: int = 1


@dataclass
class Booking:
    booking_id: str
    guest: Guest
    status: BookingStatus
    room: Optional[int] = None
    comment: str = ""
    arrival_time: Optional[int] = None
    checkout_due: Optional[int] = None
    arrived_at: Optional[int] = None
    checked_out_at: Optional[int] = None


@dataclass
class Event:
    event_id: str
    type: EventType
    occurred_at: int
    data: dict


@dataclass
class Message:
    message_id: str
    booking_id: str
    text: str
    received_at: int
    replied: bool = False


@dataclass
class Cleaner:
    id: int
    busy_until: int = 0
    current_room: Optional[int] = None

    def is_available(self, current_time: int) -> bool:
        return self.current_room is None and current_time >= self.busy_until


@dataclass
class RepairPerson:
    busy_until: int = 0
    current_room: Optional[int] = None

    def is_available(self, current_time: int) -> bool:
        return self.current_room is None and current_time >= self.busy_until


@dataclass
class RepairRequest:
    room_number: int
    requested_at: int
    message_id: Optional[str] = None
    deadline: Optional[int] = None
    priority: int = 0  # higher = more urgent (e.g., safety=2, notice=2, normal=0)
    reason: str = ""
    assigned: bool = False


@dataclass
class NoticeRecord:
    text: str
    occurred_at: int
    deadline: Optional[int] = None
    release_at: Optional[int] = None
    handled: bool = False
    initial_triggers_applied: bool = False
    actions_taken: list[str] = field(default_factory=list)


@dataclass
class HotelState:
    rooms: dict[int, Room] = field(default_factory=dict)
    bookings: dict[str, Booking] = field(default_factory=dict)
    messages: dict[str, Message] = field(default_factory=dict)
    cleaners: list[Cleaner] = field(default_factory=lambda: [Cleaner(1), Cleaner(2)])
    repair_person: RepairPerson = field(default_factory=RepairPerson)
    pending_repairs: list[RepairRequest] = field(default_factory=list)
    current_time: int = 360
    day_finished: bool = False
    events_cursor: str | int = 0
    seen_event_ids: set[str] = field(default_factory=set)
    cancelled_booking_ids: set[str] = field(default_factory=set)
    checked_out_bookings: dict[str, int] = field(default_factory=dict)
    pending_arrivals: dict[str, int] = field(default_factory=dict)
    last_event_id: int = 0
    notice: Optional[str] = None
    notice_deadline: Optional[int] = None
    notices: list[NoticeRecord] = field(default_factory=list)
    blocked_floors: set[int] = field(default_factory=set)
    elevator_out: bool = False
