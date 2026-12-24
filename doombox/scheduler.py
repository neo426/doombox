"""Fair Round-Robin Turn Hierarchy Scheduler & Missing Song Request Inbox for DoomBox."""

from __future__ import annotations

import re
import secrets
import threading
import time
from collections import deque
from dataclasses import asdict, dataclass
from typing import Any

from .config import DoomBoxConfig
from .library import Track


def _norm_user(name: str) -> str:
    clean = re.sub(r"\s+", " ", (name or "").strip())[:28]
    return clean or "Guest"


def _match_tokens(text: str) -> set[str]:
    stop = {"the", "a", "an", "by", "of", "and", "or", "in", "on", "to", "feat", "ft"}
    words = re.findall(r"[a-z0-9]+", text.lower())
    return {w for w in words if len(w) >= 2 and w not in stop}


@dataclass
class QueueItem:
    queue_id: str
    track: dict[str, Any]
    requester: str
    is_host: bool
    priority: bool
    added_at: float
    turn_slot: int = 1  # Computed dynamically for UI display (1..songs_per_turn)
    round_num: int = 1  # Computed dynamically for UI display

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class MissingRequest:
    request_id: str
    requester: str
    query: str
    artist: str
    title: str
    status: str  # "pending" | "ready" | "queued" | "dismissed"
    matched_track_id: str | None
    matched_label: str
    created_at: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class RoundRobinScheduler:
    """Strict fair-turn TouchTunes queue scheduler with Host Latverian overrides.

    Guarantees that if Host + Guest A + Guest B all drop songs in, playback strictly
    interleaves `songs_per_turn` (default 2) per person in arrival hierarchy order:
      Host (1/2) -> Host (2/2) -> Guest A (1/2) -> Guest A (2/2) -> Guest B (1/2) -> Guest B (2/2) -> Host ...
    """

    def __init__(self, config: DoomBoxConfig) -> None:
        self.config = config
        self._lock = threading.RLock()
        self._priority_queue: deque[QueueItem] = deque()
        self._turn_order: list[str] = []  # Canonical lowercase user keys in arrival order
        self._display_names: dict[str, str] = {}
        self._buckets: dict[str, deque[QueueItem]] = {}
        self._current_user_key: str | None = None
        self._current_turn_played: int = 0
        self._now_playing: QueueItem | None = None
        self._history: deque[dict[str, Any]] = deque(maxlen=40)
        self._missing_requests: list[MissingRequest] = []
        self._events: deque[dict[str, Any]] = deque(maxlen=60)

    def log_event(self, kind: str, message: str, level: str = "info") -> None:
        with self._lock:
            self._events.appendleft(
                {
                    "time": time.strftime("%H:%M:%S"),
                    "kind": kind,
                    "message": message,
                    "level": level,
                }
            )

    def _songs_per_turn(self) -> int:
        return max(1, min(5, int(self.config.get("songs_per_turn", 2))))

    def _is_duplicate_track(self, track_id: str) -> bool:
        if self._now_playing and self._now_playing.track.get("track_id") == track_id:
            return True
        if any(item.track.get("track_id") == track_id for item in self._priority_queue):
            return True
        for bucket in self._buckets.values():
            if any(item.track.get("track_id") == track_id for item in bucket):
                return True
        return False

    def enqueue(
        self,
        track: Track,
        requester: str,
        is_host: bool = False,
        priority: bool = False,
    ) -> QueueItem:
        settings = self.config.public_settings()
        if not is_host and settings["guest_queue_frozen"]:
            raise ValueError("Guest requests are currently paused by the Host.")

        max_min = int(settings["max_track_minutes"])
        if not is_host and max_min > 0 and track.duration_sec > max_min * 60:
            raise ValueError(f"Track exceeds the {max_min}-minute guest length limit.")

        clean_name = _norm_user(requester)
        user_key = clean_name.lower()

        with self._lock:
            if not is_host and settings["block_duplicates"] and self._is_duplicate_track(track.track_id):
                raise ValueError(f"'{track.title}' is already playing or in the queue.")

            item = QueueItem(
                queue_id=secrets.token_hex(6),
                track=track.to_dict(),
                requester=clean_name,
                is_host=is_host,
                priority=bool(priority and is_host),
                added_at=time.time(),
            )

            if item.priority:
                self._priority_queue.append(item)
                self.log_event("priority", f"Host Doom Priority: {track.artist} — {track.title}", level="warn")
            else:
                if user_key not in self._buckets:
                    self._buckets[user_key] = deque()
                if user_key not in self._turn_order:
                    self._turn_order.append(user_key)
                self._display_names[user_key] = clean_name
                self._buckets[user_key].append(item)
                self.log_event("queue", f"{clean_name} queued {track.artist} — {track.title}")

            return item

    def pop_next(self) -> QueueItem | None:
        """Pop the next track strictly honoring Host Priority + Fair Round-Robin turns."""
        with self._lock:
            if self._now_playing:
                self._history.appendleft(
                    {
                        "title": self._now_playing.track.get("title"),
                        "artist": self._now_playing.track.get("artist"),
                        "requester": self._now_playing.requester,
                        "played_at": time.strftime("%H:%M:%S"),
                    }
                )

            if self._priority_queue:
                nxt = self._priority_queue.popleft()
                nxt.turn_slot = 1
                self._now_playing = nxt
                return nxt

            spt = self._songs_per_turn()
            active_users = [u for u in self._turn_order if self._buckets.get(u)]
            if not active_users:
                self._now_playing = None
                self._current_user_key = None
                self._current_turn_played = 0
                return None

            chosen_key: str | None = None
            if (
                self._current_user_key in active_users
                and self._current_turn_played < spt
            ):
                chosen_key = self._current_user_key
                self._current_turn_played += 1
            else:
                # Advance to the next active user after _current_user_key in arrival order
                if self._current_user_key in self._turn_order:
                    cur_idx = self._turn_order.index(self._current_user_key)
                    ordered = self._turn_order[cur_idx + 1 :] + self._turn_order[: cur_idx + 1]
                    chosen_key = next((u for u in ordered if self._buckets.get(u)), active_users[0])
                else:
                    chosen_key = active_users[0]
                self._current_user_key = chosen_key
                self._current_turn_played = 1

            nxt = self._buckets[chosen_key].popleft()
            nxt.turn_slot = self._current_turn_played
            # Prune completely empty buckets from turn order only if not current user
            self._now_playing = nxt
            return nxt

    def preview_queue(self) -> list[dict[str, Any]]:
        """Simulate the exact upcoming interleaved turn order without mutating state."""
        with self._lock:
            spt = self._songs_per_turn()
            out: list[dict[str, Any]] = []

            for item in self._priority_queue:
                d = item.to_dict()
                d["turn_slot"] = 0
                d["round_num"] = 0
                out.append(d)

            sim_buckets = {u: deque(q) for u, q in self._buckets.items() if q}
            if not sim_buckets:
                return out

            sim_order = [u for u in self._turn_order if u in sim_buckets]
            sim_cur = self._current_user_key
            sim_played = self._current_turn_played
            round_counts: dict[str, int] = {u: 1 for u in sim_order}

            while any(sim_buckets.values()):
                if sim_cur in sim_buckets and sim_buckets[sim_cur] and sim_played < spt:
                    chosen = sim_cur
                    sim_played += 1
                else:
                    if sim_cur in self._turn_order:
                        idx = self._turn_order.index(sim_cur)
                        ordered = self._turn_order[idx + 1 :] + self._turn_order[: idx + 1]
                        chosen = next((u for u in ordered if sim_buckets.get(u)), None)
                    else:
                        chosen = next((u for u in sim_order if sim_buckets.get(u)), None)
                    if not chosen:
                        break
                    if sim_cur == chosen or (sim_cur is not None and chosen in round_counts and out):
                        # Track round transitions for display clarity
                        pass
                    sim_cur = chosen
                    sim_played = 1

                item = sim_buckets[chosen].popleft()
                d = item.to_dict()
                d["turn_slot"] = sim_played
                d["round_num"] = round_counts[chosen]
                if sim_played >= spt:
                    round_counts[chosen] += 1
                out.append(d)

            return out

    def remove_item(self, queue_id: str, actor: str = "Host") -> bool:
        with self._lock:
            for q in (self._priority_queue, *self._buckets.values()):
                for item in list(q):
                    if item.queue_id == queue_id:
                        q.remove(item)
                        self.log_event("veto", f"{actor} removed {item.track.get('title')} (queued by {item.requester}).", level="warn")
                        return True
            return False

    def promote_to_priority(self, queue_id: str) -> bool:
        with self._lock:
            for u, q in self._buckets.items():
                for item in list(q):
                    if item.queue_id == queue_id:
                        q.remove(item)
                        item.priority = True
                        self._priority_queue.appendleft(item)
                        self.log_event("priority", f"Promoted '{item.track.get('title')}' to Play Next.", level="warn")
                        return True
            return False

    def clear_guest_queues(self) -> int:
        removed = 0
        with self._lock:
            for u, q in list(self._buckets.items()):
                kept = deque([i for i in q if i.is_host])
                removed += len(q) - len(kept)
                self._buckets[u] = kept
            self.log_event("clear", f"Host cleared {removed} guest track(s) from the queue.", level="warn")
        return removed

    def submit_missing_request(self, requester: str, query: str, artist: str = "", title: str = "") -> MissingRequest:
        clean_req = _norm_user(requester)
        clean_query = query.strip()[:120]
        clean_artist = artist.strip()[:80]
        clean_title = title.strip()[:80]
        if not clean_query and not clean_title:
            raise ValueError("Please enter a song name or artist to request.")
        if not clean_query:
            clean_query = f"{clean_artist} - {clean_title}".strip(" -")

        req = MissingRequest(
            request_id=secrets.token_hex(5),
            requester=clean_req,
            query=clean_query,
            artist=clean_artist,
            title=clean_title,
            status="pending",
            matched_track_id=None,
            matched_label="",
            created_at=time.time(),
        )
        with self._lock:
            self._missing_requests.insert(0, req)
            if len(self._missing_requests) > 80:
                self._missing_requests = self._missing_requests[:80]
            self.log_event("request", f"{clean_req} requested missing track: {clean_query}", level="warn")
        return req

    def dismiss_missing_request(self, request_id: str) -> bool:
        with self._lock:
            for r in self._missing_requests:
                if r.request_id == request_id:
                    r.status = "dismissed"
                    return True
            return False

    def match_new_tracks(self, new_tracks: list[Track]) -> list[dict[str, Any]]:
        """Auto-detect when newly added files in ~/Music satisfy pending guest requests."""
        fulfilled: list[dict[str, Any]] = []
        auto_q = bool(self.config.get("auto_queue_fulfilled", True))
        with self._lock:
            pending = [r for r in self._missing_requests if r.status == "pending"]
            if not pending:
                return fulfilled

            for req in pending:
                req_tokens = _match_tokens(f"{req.artist} {req.title} {req.query}")
                if not req_tokens:
                    continue
                for track in new_tracks:
                    t_tokens = _match_tokens(f"{track.artist} {track.title} {track.album} {track.path}")
                    overlap = req_tokens & t_tokens
                    if len(overlap) >= min(len(req_tokens), 2) and (len(overlap) / len(req_tokens)) >= 0.65:
                        req.matched_track_id = track.track_id
                        req.matched_label = f"{track.artist} — {track.title}"
                        req.status = "ready"
                        self.log_event(
                            "fulfilled",
                            f"New file matched {req.requester}'s request: {req.matched_label}!",
                            level="success",
                        )
                        if auto_q:
                            try:
                                self.enqueue(track, requester=req.requester, is_host=False)
                                req.status = "queued"
                            except ValueError:
                                pass
                        fulfilled.append(req.to_dict())
                        break
        return fulfilled

    def now_playing(self) -> QueueItem | None:
        with self._lock:
            return self._now_playing

    def clear_now_playing(self) -> None:
        with self._lock:
            self._now_playing = None

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            participants = []
            for u in self._turn_order:
                cnt = len(self._buckets.get(u) or [])
                if cnt > 0 or u == self._current_user_key:
                    participants.append(
                        {
                            "name": self._display_names.get(u, u),
                            "queued_count": cnt,
                            "is_current_turn": u == self._current_user_key,
                        }
                    )
            return {
                "now_playing": self._now_playing.to_dict() if self._now_playing else None,
                "songs_per_turn": self._songs_per_turn(),
                "current_turn_user": self._display_names.get(self._current_user_key or "", ""),
                "current_turn_played": self._current_turn_played,
                "participants": participants,
                "queue": self.preview_queue(),
                "history": list(self._history),
                "missing_requests": [r.to_dict() for r in self._missing_requests if r.status != "dismissed"],
                "pending_request_count": sum(1 for r in self._missing_requests if r.status == "pending"),
                "events": list(self._events),
            }
