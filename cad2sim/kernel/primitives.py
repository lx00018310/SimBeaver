"""Composable process primitives: finite-capacity buffer with upstream blocking & single-lane shared mutex."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class FiniteBuffer:
    """Capacity-bounded buffer that blocks upstream admission when full."""

    buffer_id: str
    capacity: int
    occupants: list[tuple[str, float]] = field(default_factory=list)  # (object_id, release_time_s)
    events: list[dict[str, Any]] = field(default_factory=list)

    def admit(self, object_id: str, arrive_s: float, dwell_s: float) -> tuple[float, float]:
        """Admit an item, waiting if buffer is full; returns (admit_s, leave_s)."""
        if self.capacity < 1:
            raise ValueError("有限缓存容量必须 >= 1")
        # Evict items already departed by arrive_s
        self.occupants = [(oid, dep) for oid, dep in self.occupants if dep > arrive_s + 1e-9]
        admit_s = arrive_s
        if len(self.occupants) >= self.capacity:
            earliest_dep = min(dep for _, dep in self.occupants)
            if earliest_dep > arrive_s:
                self.events.append(
                    {
                        "time_s": round(arrive_s, 6),
                        "object_id": object_id,
                        "resource_id": self.buffer_id,
                        "action": "blocked",
                        "details": {"cause": "finite_buffer_full", "wait_until_s": round(earliest_dep, 6), "capacity": self.capacity},
                    }
                )
                admit_s = earliest_dep
            self.occupants = [(oid, dep) for oid, dep in self.occupants if dep > admit_s + 1e-9]
        leave_s = admit_s + dwell_s
        self.occupants.append((object_id, leave_s))
        self.events.append(
            {
                "time_s": round(admit_s, 6),
                "object_id": object_id,
                "resource_id": self.buffer_id,
                "action": "buffer_enter",
                "details": {"occupancy": len(self.occupants), "capacity": self.capacity},
            }
        )
        self.events.append(
            {
                "time_s": round(leave_s, 6),
                "object_id": object_id,
                "resource_id": self.buffer_id,
                "action": "buffer_exit",
                "details": {"capacity": self.capacity},
            }
        )
        return admit_s, leave_s


@dataclass
class SharedMutexSegment:
    """Single-lane mutual-exclusion resource (capacity=1, no passing/avoidance modeled)."""

    segment_id: str
    reservations: list[tuple[float, float, str]] = field(default_factory=list)  # (start_s, end_s, actor_id)
    events: list[dict[str, Any]] = field(default_factory=list)
    vehicle_passing_modeled: bool = False

    def reserve(self, actor_id: str, request_s: float, transit_s: float) -> tuple[float, float]:
        """Reserve exclusive access to the shared single-lane segment."""
        busy_until = max((end for _, end, _ in self.reservations), default=0.0)
        start_s = max(request_s, busy_until)
        if start_s > request_s + 1e-9:
            self.events.append(
                {
                    "time_s": round(request_s, 6),
                    "object_id": actor_id,
                    "resource_id": self.segment_id,
                    "action": "mutex_wait",
                    "details": {"cause": "shared_segment_occupied", "wait_until_s": round(start_s, 6)},
                }
            )
        end_s = start_s + transit_s
        self.reservations.append((start_s, end_s, actor_id))
        self.events.append(
            {
                "time_s": round(start_s, 6),
                "object_id": actor_id,
                "resource_id": self.segment_id,
                "action": "mutex_enter",
                "details": {"end_s": round(end_s, 6)},
            }
        )
        self.events.append(
            {
                "time_s": round(end_s, 6),
                "object_id": actor_id,
                "resource_id": self.segment_id,
                "action": "mutex_exit",
                "details": {},
            }
        )
        return start_s, end_s


def run_composite_process_instance(
    *,
    boxes: int = 4,
    buffer_capacity: int = 1,
    mutex_transit_s: float = 5.0,
    max_rework: int = 2,
    reject_exit: str = "reject_chute",
    fail_sequence: dict[str, list[bool]] | None = None,
) -> dict[str, Any]:
    """Executable composite instance exercising rework + finite-buffer blocking + shared mutex together."""
    from cad2sim.kernel.operations import simulate_rework_loop

    rw = simulate_rework_loop(
        boxes=boxes,
        max_rework=max_rework,
        reject_exit=reject_exit,
        fail_sequence=fail_sequence or {"box-3": [True, True, True]},
    )
    buf = FiniteBuffer("buf-out", capacity=buffer_capacity)
    mutex = SharedMutexSegment("lane-shared-1")

    handovers = [e for e in rw["events"] if e["action"] == "handover"]
    for idx, ho in enumerate(handovers):
        admit_s, leave_s = buf.admit(ho["object_id"], ho["time_s"], dwell_s=4.0)
        mutex.reserve(f"AGV-{(idx % 2) + 1}", leave_s, transit_s=mutex_transit_s)

    combined = list(rw["events"])
    for idx, ev in enumerate(buf.events + mutex.events, 1):
        combined.append(
            {
                "event_id": f"comp-{idx:06d}",
                "time_s": ev["time_s"],
                "object_id": ev["object_id"],
                "object_type": "agv" if ev["object_id"].startswith("AGV-") else "box",
                "order_id": "comp-order",
                "sku": "SKU-COMP",
                "resource_id": ev["resource_id"],
                "action": ev["action"],
                "source": "engine-native-primitives",
                "parent_id": None,
                "children_ids": [],
                "details": ev.get("details", {}),
            }
        )
    combined.sort(key=lambda e: (e["time_s"], e["event_id"]))
    return {
        "status": "ok",
        "rework_summary": {
            "delivered": rw["delivered"],
            "rejected": rw["rejected"],
            "total_reworks": rw["total_reworks"],
        },
        "buffer_blocked_events": sum(1 for e in buf.events if e["action"] == "blocked"),
        "mutex_reservations": mutex.reservations,
        "mutex_wait_events": sum(1 for e in mutex.events if e["action"] == "mutex_wait"),
        "uncovered_constraints": ["单通道互斥未覆盖双向会车避让"],
        "events": combined,
    }
