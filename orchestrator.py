import logging
import time
from pathlib import Path
from typing import Optional
import requests

from api_client import (
    APIClient,
    DayFinishedError,
    booking_from_dict,
    format_hotel_time,
    parse_time_to_minutes,
    room_from_dict,
)
from cleaning import assign_cleaning_tasks, get_dirty_rooms, mark_room_dirty
from config import config
from events import poll_events, process_event
from messages import get_overdue_messages, process_messages
from models import BookingStatus, HotelState
from notice_handler import enforce_active_notices
from repairs import assign_repair_tasks, get_overdue_repairs
from room_assignment import (
    find_best_room,
    get_arriving_bookings,
    should_move_guest,
    should_wait_for_better_room,
)


def setup_logging():
    log_path = Path(__file__).parent / "hotel_run.log"
    handlers = [
        logging.StreamHandler(),
        logging.FileHandler(log_path, mode="a", encoding="utf-8"),
    ]
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        handlers=handlers,
        force=True,
    )


logger = logging.getLogger(__name__)


class HotelOrchestrator:
    def __init__(self):
        self.api = APIClient()
        self.state = HotelState()
        self.last_room_sync = 0.0
        self.last_booking_sync = 0.0
        self.stats = {
            "rooms_assigned": 0,
            "guests_moved": 0,
            "cleanings_started": 0,
            "repairs_started": 0,
            "messages_replied": 0,
            "notices_received": 0,
        }

    def parse_hotel_time(self, time_str) -> int:
        parsed = parse_time_to_minutes(time_str)
        return parsed if parsed is not None else 0

    def _ht(self) -> str:
        return format_hotel_time(self.state.current_time)

    def wait_for_day_start(self):
        logger.info("Waiting for hotel day to start...")
        while True:
            try:
                status = self.api.get_status()
                hotel_time = self.parse_hotel_time(status.get("hotel_time", 0))
                finished = bool(status.get("finished", True))
                if not finished and hotel_time >= 0:
                    self.state.current_time = hotel_time
                    self.state.day_finished = False
                    logger.info(f"Day started! Hotel time: {self._ht()} ({hotel_time})")
                    return
                logger.info(
                    f"Day not started yet (hotel_time={format_hotel_time(hotel_time)}, finished={finished}). Waiting..."
                )
            except DayFinishedError:
                logger.info("Server reports previous day is over. Waiting for new day to start...")
            except Exception as e:
                logger.warning(f"Error checking status: {e}")
            time.sleep(3)

    def sync_rooms(self):
        rooms_response = self.api.get_rooms()
        rooms_data = (
            rooms_response.get("rooms", rooms_response)
            if isinstance(rooms_response, dict)
            else rooms_response
        )
        if not isinstance(rooms_data, list):
            return

        active_cleaner_rooms: set[int] = set()
        for room_data in rooms_data:
            parsed = room_from_dict(room_data, current_time=self.state.current_time)
            if not parsed:
                continue
            existing = self.state.rooms.get(parsed.number)
            if existing:
                existing.floor = parsed.floor
                existing.room_type = parsed.room_type
                existing.occupied_by = parsed.occupied_by
                existing.clean = parsed.clean
                existing.cleaner_inside = parsed.cleaner_inside
                if existing.clean:
                    existing.dirty_since = None
                elif existing.occupied_by is None and existing.dirty_since is None:
                    existing.dirty_since = self.state.current_time
            else:
                self.state.rooms[parsed.number] = parsed

            if parsed.cleaner_inside:
                active_cleaner_rooms.add(parsed.number)

            # Reconcile booking.room from ground-truth occupancy
            if parsed.occupied_by and parsed.occupied_by in self.state.bookings:
                b = self.state.bookings[parsed.occupied_by]
                b.room = parsed.number
                if b.status == BookingStatus.BOOKED:
                    b.status = BookingStatus.ARRIVED

        # Reconcile local Cleaner trackers with actual cleaner_inside rooms
        for cleaner in self.state.cleaners:
            if cleaner.current_room is not None and cleaner.current_room not in active_cleaner_rooms:
                cleaner.current_room = None
                cleaner.busy_until = 0
        tracked_rooms = {c.current_room for c in self.state.cleaners if c.current_room is not None}
        for rnum in active_cleaner_rooms - tracked_rooms:
            idle = next((c for c in self.state.cleaners if c.current_room is None), None)
            if idle:
                idle.current_room = rnum
                idle.busy_until = self.state.current_time + 30

        self.last_room_sync = time.monotonic()

    def sync_bookings(self, initial: bool = False):
        page = 1
        all_bookings_data: list = []
        while True:
            bookings_response = self.api.get_bookings(page=page) if page > 1 else self.api.get_bookings()
            if isinstance(bookings_response, dict):
                page_items = bookings_response.get("bookings", [])
                if isinstance(page_items, list):
                    all_bookings_data.extend(page_items)
                total_pages = int(bookings_response.get("pages") or 1)
                if page >= total_pages:
                    break
                page += 1
            elif isinstance(bookings_response, list):
                all_bookings_data.extend(bookings_response)
                break
            else:
                break

        for booking_data in all_bookings_data:
            parsed = booking_from_dict(booking_data)
            if not parsed:
                continue
            if parsed.booking_id in self.state.cancelled_booking_ids:
                parsed.status = BookingStatus.CANCELLED
                parsed.room = None
            elif parsed.booking_id in self.state.checked_out_bookings:
                parsed.status = BookingStatus.CHECKED_OUT
                parsed.checked_out_at = self.state.checked_out_bookings[parsed.booking_id]
                parsed.room = None
            elif parsed.booking_id in self.state.pending_arrivals:
                parsed.status = BookingStatus.ARRIVED
                parsed.arrived_at = self.state.pending_arrivals.pop(parsed.booking_id)

            existing = self.state.bookings.get(parsed.booking_id)
            if not existing or initial:
                self.state.bookings[parsed.booking_id] = parsed
            else:
                # Merge static/hourly fields without clobbering fresher event-driven status
                if existing.arrival_time is None and parsed.arrival_time is not None:
                    existing.arrival_time = parsed.arrival_time
                if existing.checkout_due is None and parsed.checkout_due is not None:
                    existing.checkout_due = parsed.checkout_due
                if not existing.comment and parsed.comment:
                    existing.comment = parsed.comment

        self.last_booking_sync = time.monotonic()

    def initialize(self):
        logger.info("Initializing hotel system...")
        self.wait_for_day_start()

        self.sync_rooms()
        self.sync_bookings(initial=True)

        # Replay all events from the beginning so state is completely up to date
        events = poll_events(self.state, self.api)
        for event in events:
            process_event(self.state, event, self.api)
            if event.type.value == "notice":
                self.stats["notices_received"] += 1

        # Re-sync rooms after event replay to guarantee ground-truth alignment
        self.sync_rooms()
        self.update_hotel_time()

        logger.info(
            f"[{self._ht()}] Initialized: {len(self.state.rooms)} rooms, "
            f"{len(self.state.bookings)} bookings, {len(events)} historical events replayed"
        )

    def update_hotel_time(self):
        status = self.api.get_status()
        self.state.current_time = self.parse_hotel_time(
            status.get("hotel_time", self.state.current_time)
        )
        self.state.day_finished = bool(status.get("finished", False))

    def process_events(self):
        events = poll_events(self.state, self.api)
        for event in events:
            processed = process_event(self.state, event, self.api)
            if processed:
                logger.info(
                    f"[{format_hotel_time(event.occurred_at)}] Event {event.type.value} ({event.event_id}): {event.data}"
                )
                if event.type.value == "notice":
                    self.stats["notices_received"] += 1
                elif event.type.value == "guest.arrived":
                    bid = str(event.data.get("booking_id", ""))
                    if bid and bid not in self.state.bookings:
                        self.sync_bookings(initial=False)
                        if bid in self.state.bookings:
                            b = self.state.bookings[bid]
                            b.status = BookingStatus.ARRIVED
                            if b.arrived_at is None:
                                b.arrived_at = event.occurred_at

    def assign_rooms_for_arrivals(self):
        arriving = get_arriving_bookings(self.state)
        for booking in arriving:
            if booking.room is not None:
                continue

            arrived_at = (
                booking.arrived_at if booking.arrived_at is not None else booking.arrival_time
            )
            waited = (self.state.current_time - arrived_at) if arrived_at is not None else 0

            room_number = find_best_room(
                self.state.rooms, booking, self.state, allow_relaxed_comments=False
            )
            if room_number is not None and should_wait_for_better_room(self.state, booking, room_number):
                logger.info(
                    f"[{self._ht()}] Delaying assignment of Floor 1 room {room_number} for "
                    f"{booking.booking_id} (waited {waited}m) while upper floor finishes cleaning"
                )
                continue

            if room_number is None and waited >= 18:
                # Urgent fallback before 30-minute walkout deadline
                room_number = find_best_room(
                    self.state.rooms, booking, self.state, allow_relaxed_comments=True
                )

            if room_number is None:
                if waited >= 10:
                    logger.warning(
                        f"[{self._ht()}] No suitable clean room yet for {booking.booking_id} "
                        f"({booking.guest.room_type.value}, step_free={booking.guest.step_free}, waited={waited}m)"
                    )
                continue

            try:
                result = self.api.assign_room(booking.booking_id, room_number)
            except Exception as exc:
                logger.error(f"[{self._ht()}] Failed assigning room {room_number} to {booking.booking_id}: {exc}")
                continue

            if not isinstance(result, dict) or result.get("success", True):
                booking.room = room_number
                booking.status = BookingStatus.ARRIVED
                room = self.state.rooms[room_number]
                room.occupied_by = booking.booking_id
                self.stats["rooms_assigned"] += 1
                logger.info(
                    f"[{self._ht()}] Assigned room {room_number} to {booking.guest.name} "
                    f"({booking.booking_id}, type={booking.guest.room_type.value}, "
                    f"step_free={booking.guest.step_free}, comment={booking.comment!r})"
                )

    def handle_room_moves(self):
        for booking in list(self.state.bookings.values()):
            if booking.status != BookingStatus.ARRIVED or booking.room is None:
                continue
            current_room = self.state.rooms.get(booking.room)
            if not current_room:
                continue
            better_room = should_move_guest(current_room, booking, self.state)
            if better_room and better_room != booking.room:
                try:
                    result = self.api.assign_room(booking.booking_id, better_room)
                except Exception as exc:
                    logger.error(f"[{self._ht()}] Failed moving {booking.booking_id} -> {better_room}: {exc}")
                    continue

                if not isinstance(result, dict) or result.get("success", True):
                    old_num = current_room.number
                    current_room.occupied_by = None
                    mark_room_dirty(self.state, old_num)
                    new_room = self.state.rooms[better_room]
                    new_room.occupied_by = booking.booking_id
                    booking.room = better_room
                    self.stats["guests_moved"] += 1
                    logger.info(
                        f"[{self._ht()}] Moved {booking.booking_id} from {old_num} -> {better_room}"
                    )

    def run_cleaning_cycle(self):
        assigned = assign_cleaning_tasks(self.state, self.api)
        for room_num in assigned:
            self.stats["cleanings_started"] += 1
            logger.info(f"[{self._ht()}] Started cleaning room {room_num}")

    def run_repair_cycle(self):
        assigned = assign_repair_tasks(self.state, self.api)
        for room_num in assigned:
            self.stats["repairs_started"] += 1
            logger.info(f"[{self._ht()}] Started repair in room {room_num}")

    def run_message_cycle(self):
        replied = process_messages(self.state, self.api)
        for msg_id in replied:
            self.stats["messages_replied"] += 1
            logger.info(f"[{self._ht()}] Replied to message {msg_id}")

    def check_overdue_items(self):
        for msg in get_overdue_messages(self.state):
            logger.warning(
                f"[{self._ht()}] OVERDUE message {msg.message_id} from booking {msg.booking_id}"
            )
        for req in get_overdue_repairs(self.state):
            logger.warning(
                f"[{self._ht()}] OVERDUE repair in room {req.room_number}"
            )

    def run_single_iteration(self):
        self.update_hotel_time()
        if self.state.day_finished:
            return

        self.process_events()

        now_mono = time.monotonic()
        if now_mono - self.last_room_sync >= config.room_sync_interval_seconds:
            self.sync_rooms()
        if now_mono - self.last_booking_sync >= config.booking_sync_interval_seconds:
            self.sync_bookings(initial=False)

        enforce_active_notices(self.state, self.api)
        self.handle_room_moves()
        self.assign_rooms_for_arrivals()
        self.run_message_cycle()
        self.run_repair_cycle()
        self.run_cleaning_cycle()
        self.check_overdue_items()

    def write_run_summary(self):
        summary_path = Path(__file__).parent / "run_summary.txt"
        lines = [
            "=== HOTEL RUN SUMMARY ===",
            f"Final hotel time : {self._ht()}",
            f"Rooms assigned   : {self.stats['rooms_assigned']}",
            f"Guests moved     : {self.stats['guests_moved']}",
            f"Cleanings started: {self.stats['cleanings_started']}",
            f"Repairs started  : {self.stats['repairs_started']}",
            f"Messages replied : {self.stats['messages_replied']}",
            f"Notices received : {self.stats['notices_received']}",
        ]
        if self.state.notices:
            lines.append("\n--- Notices ---")
            for n in self.state.notices:
                lines.append(
                    f"[{format_hotel_time(n.occurred_at)} | deadline {format_hotel_time(n.deadline)}] "
                    f"{n.text} -> actions={n.actions_taken}"
                )
        text = "\n".join(lines) + "\n"
        try:
            summary_path.write_text(text, encoding="utf-8")
        except Exception as exc:
            logger.warning(f"Failed writing run_summary.txt: {exc}")
        logger.info("\n" + text)

    def run(self, max_iterations: Optional[int] = None):
        logger.info("Starting hotel operations...")
        self.initialize()

        iteration = 0
        while not self.state.day_finished:
            try:
                self.run_single_iteration()
                iteration += 1
                if max_iterations and iteration >= max_iterations:
                    logger.info(f"Reached max iterations ({max_iterations})")
                    break
                time.sleep(config.poll_interval_seconds)
            except DayFinishedError:
                logger.info("Hotel day ended (410).")
                self.state.day_finished = True
                break
            except requests.exceptions.HTTPError as e:
                status_code = e.response.status_code if e.response is not None else None
                if status_code in (409, 410):
                    logger.warning(f"Day status changed (HTTP {status_code}). Checking status...")
                    try:
                        self.update_hotel_time()
                    except DayFinishedError:
                        self.state.day_finished = True
                    if self.state.day_finished:
                        break
                else:
                    logger.error(f"HTTP error in iteration {iteration}: {e}")
                time.sleep(config.poll_interval_seconds)
            except Exception as e:
                logger.exception(f"Unexpected error in iteration {iteration}: {e}")
                time.sleep(config.poll_interval_seconds)

        self.write_run_summary()
        logger.info("Hotel day finished")


def main():
    setup_logging()
    orchestrator = HotelOrchestrator()
    orchestrator.run()


if __name__ == "__main__":
    main()
