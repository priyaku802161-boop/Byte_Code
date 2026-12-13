"""
TimeOptima - Dynamic Institution Configuration Manager & Versioning.
Nothing related to college timings or workload is hardcoded.
Supports College A (Mon-Fri, 45m, 08:00-15:00), College B (Mon-Sat, 50m, 09:00-17:00),
or any custom institutional schedule with Pydantic validation and version history.
"""

import json
import re
import sqlite3
from typing import List, Dict, Any, Optional, Tuple
from pydantic import BaseModel, Field, field_validator, model_validator

from schema import DEFAULT_CONFIG

ALL_WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
ALL_WEEKDAYS_MAP = {d.lower(): d for d in ALL_WEEKDAYS}
TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


def time_to_minutes(t: str) -> int:
    m = TIME_RE.match((t or "").strip())
    if not m:
        raise ValueError(f"Invalid time format '{t}'. Expected HH:MM (24-hour).")
    return int(m.group(1)) * 60 + int(m.group(2))


def minutes_to_time(mins: int) -> str:
    h, m = divmod(mins, 60)
    return f"{h:02d}:{m:02d}"


class BreakWindow(BaseModel):
    enabled: bool = True
    start_time: str = "12:00"
    end_time: str = "13:00"
    label: str = "Lunch Break"

    @model_validator(mode="after")
    def check_order(self):
        if self.enabled:
            if time_to_minutes(self.start_time) >= time_to_minutes(self.end_time):
                raise ValueError(f"Break '{self.label}' start_time ({self.start_time}) must be before end_time ({self.end_time}).")
        return self


class SoftConstraintPref(BaseModel):
    enabled: bool = True
    weight: int = Field(default=3, ge=0, le=10)


class SoftConstraintsConfig(BaseModel):
    minimize_student_gaps: SoftConstraintPref = Field(default_factory=lambda: SoftConstraintPref(enabled=True, weight=4))
    minimize_teacher_idle: SoftConstraintPref = Field(default_factory=lambda: SoftConstraintPref(enabled=True, weight=3))
    distribute_subjects_across_week: SoftConstraintPref = Field(default_factory=lambda: SoftConstraintPref(enabled=True, weight=4))
    balance_teacher_workload: SoftConstraintPref = Field(default_factory=lambda: SoftConstraintPref(enabled=True, weight=3))
    avoid_excessive_consecutive: SoftConstraintPref = Field(default_factory=lambda: SoftConstraintPref(enabled=True, weight=3))
    respect_preferred_teacher_slots: SoftConstraintPref = Field(default_factory=lambda: SoftConstraintPref(enabled=True, weight=3))
    prefer_morning_selected_subjects: SoftConstraintPref = Field(default_factory=lambda: SoftConstraintPref(enabled=True, weight=3))
    avoid_repeated_same_subject_day: SoftConstraintPref = Field(default_factory=lambda: SoftConstraintPref(enabled=True, weight=4))
    minimize_room_changes: SoftConstraintPref = Field(default_factory=lambda: SoftConstraintPref(enabled=True, weight=2))
    distribute_practicals: SoftConstraintPref = Field(default_factory=lambda: SoftConstraintPref(enabled=True, weight=3))


class InstitutionConfigModel(BaseModel):
    name: str = "Standard Institutional Schedule"
    institution_name: str = "TimeOptima College of Engineering"
    academic_year: str = "2026-2027"
    working_days: List[str] = Field(default_factory=lambda: ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"])
    opening_time: str = "09:00"
    closing_time: str = "17:00"
    period_duration_minutes: int = Field(default=60, ge=20, le=180)
    periods_per_day: int = Field(default=7, ge=1, le=14)
    lunch_break: BreakWindow = Field(default_factory=BreakWindow)
    short_breaks: List[BreakWindow] = Field(default_factory=list)
    practical_duration_periods: int = Field(default=2, ge=1, le=4)
    max_lectures_per_day_section: int = Field(default=7, ge=1, le=14)
    max_teacher_daily_workload: int = Field(default=5, ge=1, le=12)
    max_teacher_weekly_workload: int = Field(default=24, ge=1, le=60)
    max_consecutive_lectures: int = Field(default=3, ge=1, le=8)
    solver_time_limit_seconds: int = Field(default=15, ge=1, le=120)
    soft_constraints: SoftConstraintsConfig = Field(default_factory=SoftConstraintsConfig)
    holidays: List[str] = Field(default_factory=list)
    sync_timeslots: bool = False

    @field_validator("working_days")
    @classmethod
    def validate_working_days(cls, v: List[str]) -> List[str]:
        if not v:
            raise ValueError("At least one working day is required.")
        canon = []
        for day in v:
            key = (day or "").strip().lower()
            if key not in ALL_WEEKDAYS_MAP:
                raise ValueError(f"Invalid working day '{day}'. Allowed: {', '.join(ALL_WEEKDAYS)}")
            d = ALL_WEEKDAYS_MAP[key]
            if d not in canon:
                canon.append(d)
        return canon

    @model_validator(mode="after")
    def validate_times(self):
        open_m = time_to_minutes(self.opening_time)
        close_m = time_to_minutes(self.closing_time)
        if open_m >= close_m:
            raise ValueError(f"opening_time ({self.opening_time}) must be earlier than closing_time ({self.closing_time}).")
        if close_m - open_m < self.period_duration_minutes:
            raise ValueError("Working window is shorter than a single period duration.")
        return self


def generate_slots_from_config(cfg: Dict[str, Any]) -> List[Dict[str, Any]]:
    """
    Dynamically generates ordered teaching & break time slots from an institution configuration.
    Handles arbitrary opening/closing times, period durations (e.g., 45m, 50m, 60m),
    lunch breaks, and short breaks without any hardcoded times.
    """
    open_m = time_to_minutes(cfg.get("opening_time", "09:00"))
    close_m = time_to_minutes(cfg.get("closing_time", "17:00"))
    dur = int(cfg.get("period_duration_minutes", 60))
    max_periods = int(cfg.get("periods_per_day", 7))

    breaks: List[Tuple[int, int, str]] = []
    lb = cfg.get("lunch_break") or {}
    if lb.get("enabled", True) and lb.get("start_time") and lb.get("end_time"):
        breaks.append((time_to_minutes(lb["start_time"]), time_to_minutes(lb["end_time"]), lb.get("label") or "Lunch Break"))

    for sb in cfg.get("short_breaks") or []:
        if sb.get("enabled", True) and sb.get("start_time") and sb.get("end_time"):
            breaks.append((time_to_minutes(sb["start_time"]), time_to_minutes(sb["end_time"]), sb.get("label") or "Short Break"))

    breaks.sort(key=lambda b: b[0])

    slots: List[Dict[str, Any]] = []
    cur = open_m
    order_idx = 1
    teaching_count = 0
    used_breaks = set()

    while cur + dur <= close_m and teaching_count < max_periods:
        # Check if a break starts before or during this candidate period
        inserted_break = False
        for bi, (b_start, b_end, b_label) in enumerate(breaks):
            if bi in used_breaks:
                continue
            if b_start <= cur < b_end or (cur < b_start < cur + dur):
                if cur < b_start and b_start - cur >= dur:
                    # Fits a period before break
                    continue
                used_breaks.add(bi)
                slots.append({
                    "time": f"{minutes_to_time(b_start)} - {minutes_to_time(b_end)}",
                    "type": "Break",
                    "order_index": order_idx,
                    "label": b_label,
                })
                order_idx += 1
                cur = max(cur, b_end)
                inserted_break = True
                break
        if inserted_break:
            continue

        end_m = cur + dur
        if end_m > close_m:
            break
        slots.append({
            "time": f"{minutes_to_time(cur)} - {minutes_to_time(end_m)}",
            "type": "Teaching",
            "order_index": order_idx,
            "label": f"Period {teaching_count + 1}",
        })
        order_idx += 1
        teaching_count += 1
        cur = end_m

    return slots


def get_active_config(conn: sqlite3.Connection, institution_id: int = 1) -> Dict[str, Any]:
    """Loads the active versioned institution configuration from SQLite."""
    cur = conn.cursor()
    cur.execute(
        """SELECT id, version, name, config_json, created_by, created_at
           FROM institution_configs
           WHERE institution_id = ? AND is_active = 1
           ORDER BY version DESC LIMIT 1""",
        (institution_id,),
    )
    row = cur.fetchone()
    if not row:
        cfg = dict(DEFAULT_CONFIG)
        cfg["config_id"] = 0
        cfg["version"] = 1
        cfg["name"] = "Default Configuration"
        return cfg

    data = dict(DEFAULT_CONFIG)
    try:
        loaded = json.loads(row["config_json"])
        data.update(loaded)
    except Exception:
        pass
    data["config_id"] = row["id"]
    data["version"] = row["version"]
    data["name"] = row["name"]
    data["created_by"] = row["created_by"]
    data["created_at"] = row["created_at"]
    return data


def save_new_config_version(
    conn: sqlite3.Connection,
    cfg_model: InstitutionConfigModel,
    username: str = "admin@college.edu",
    institution_id: int = 1,
) -> Dict[str, Any]:
    """Creates a new active version of the institution configuration transactionally."""
    cur = conn.cursor()
    cur.execute(
        "SELECT COALESCE(MAX(version), 0) AS max_v FROM institution_configs WHERE institution_id = ?",
        (institution_id,),
    )
    next_version = int(cur.fetchone()["max_v"]) + 1

    payload = cfg_model.model_dump(exclude={"sync_timeslots", "name"})
    cur.execute(
        "UPDATE institution_configs SET is_active = 0 WHERE institution_id = ?",
        (institution_id,),
    )
    cur.execute(
        """INSERT INTO institution_configs (institution_id, version, name, is_active, config_json, created_by)
           VALUES (?, ?, ?, 1, ?, ?)""",
        (institution_id, next_version, cfg_model.name, json.dumps(payload), username),
    )

    # Update institution name if changed
    if cfg_model.institution_name.strip():
        cur.execute(
            "UPDATE institutions SET name = ? WHERE id = ?",
            (cfg_model.institution_name.strip(), institution_id),
        )

    generated_slots = generate_slots_from_config(payload)
    if cfg_model.sync_timeslots and generated_slots:
        cur.execute("DELETE FROM timeslots")
        for s in generated_slots:
            cur.execute(
                "INSERT INTO timeslots (time, type, order_index) VALUES (?, ?, ?)",
                (s["time"], s["type"], s["order_index"]),
            )
        cur.execute("DELETE FROM timetable_state WHERE id = 1")

    conn.commit()
    result = get_active_config(conn, institution_id)
    result["generated_slots"] = generated_slots
    return result


def list_config_versions(conn: sqlite3.Connection, institution_id: int = 1) -> List[Dict[str, Any]]:
    cur = conn.cursor()
    cur.execute(
        """SELECT id, version, name, is_active, config_json, created_by, created_at
           FROM institution_configs
           WHERE institution_id = ?
           ORDER BY version DESC""",
        (institution_id,),
    )
    out = []
    for r in cur.fetchall():
        cfg = json.loads(r["config_json"]) if r["config_json"] else {}
        out.append({
            "id": r["id"],
            "version": r["version"],
            "name": r["name"],
            "is_active": bool(r["is_active"]),
            "created_by": r["created_by"],
            "created_at": r["created_at"],
            "working_days": cfg.get("working_days", []),
            "opening_time": cfg.get("opening_time", "09:00"),
            "closing_time": cfg.get("closing_time", "17:00"),
            "period_duration_minutes": cfg.get("period_duration_minutes", 60),
            "periods_per_day": cfg.get("periods_per_day", 7),
        })
    return out


def activate_config_version(conn: sqlite3.Connection, version_number: int, institution_id: int = 1) -> Optional[Dict[str, Any]]:
    cur = conn.cursor()
    cur.execute(
        "SELECT id FROM institution_configs WHERE institution_id = ? AND version = ?",
        (institution_id, version_number),
    )
    if not cur.fetchone():
        return None
    cur.execute("UPDATE institution_configs SET is_active = 0 WHERE institution_id = ?", (institution_id,))
    cur.execute(
        "UPDATE institution_configs SET is_active = 1 WHERE institution_id = ? AND version = ?",
        (institution_id, version_number),
    )
    conn.commit()
    return get_active_config(conn, institution_id)
