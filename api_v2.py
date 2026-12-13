"""
TimeOptima - v2 Modular FastAPI Router.
Implements full relational CRUD, dynamic configuration versioning, background OR-Tools
generation jobs, independent conflict detection, validated manual editing,
timetable lifecycle (DRAFT -> VALIDATED -> APPROVED -> PUBLISHED -> ARCHIVED),
and pure-Python PDF & Excel exports.
"""

import json
import os
import sqlite3
import threading
import uuid
from collections import defaultdict
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import unquote

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel, Field

from config_manager import (
    InstitutionConfigModel,
    activate_config_version,
    generate_slots_from_config,
    get_active_config,
    list_config_versions,
    save_new_config_version,
)
from exporters import export_timetable_pdf, export_timetable_xlsx
from solver_engine import run_cp_sat_generation
from validator import pre_generation_validation, validate_timetable_entries


# ==============================================================================
# Pydantic Models
# ==============================================================================
class InstitutionUpdate(BaseModel):
    name: str
    code: str = "TCE"
    address: str = ""


class AcademicYearIn(BaseModel):
    name: str
    start_date: str = ""
    end_date: str = ""
    is_active: bool = True


class DepartmentIn(BaseModel):
    code: str
    name: str
    head_of_department: str = ""


class ProgramIn(BaseModel):
    code: str
    name: str
    department_id: Optional[int] = None
    duration_years: int = Field(default=4, ge=1, le=8)


class SemesterIn(BaseModel):
    name: str
    number: int = Field(default=1, ge=1, le=12)
    program_id: Optional[int] = None
    academic_year_id: Optional[int] = None
    is_active: bool = True


class SectionV2In(BaseModel):
    name: str
    year: str = "3rd Year"
    branch: str = "Computer Science"
    section: str = "A"
    strength: int = Field(default=50, ge=1, le=500)
    department_id: Optional[int] = None
    program_id: Optional[int] = None
    semester_id: Optional[int] = None
    max_daily_lectures: int = Field(default=7, ge=1, le=14)


class TeacherV2In(BaseModel):
    name: str
    subject: str = ""
    workload: int = Field(default=18, ge=1, le=60)
    availability: str = "Monday,Tuesday,Wednesday,Thursday,Friday,Saturday"
    max_daily_workload: int = Field(default=5, ge=1, le=12)
    max_consecutive: int = Field(default=3, ge=1, le=8)
    preferred_periods: str = ""
    unavailable_days: str = ""
    department: str = ""
    email: str = ""


class SubjectV2In(BaseModel):
    code: str
    name: str
    teacher: str
    section: str
    type: str = "Classroom"
    classes_per_week: int = Field(default=3, ge=1, le=30)
    duration: int = Field(default=1, ge=1, le=4)
    required_equipment: str = ""
    department: str = ""
    semester: str = ""
    required_room_type: str = "Normal Classroom"
    eligible_teachers: str = ""
    elective_group: str = ""
    prefer_morning: bool = False
    is_practical: bool = False
    preferred_day: str = ""
    preferred_period: str = ""
    availability: str = ""


class RoomV2In(BaseModel):
    id: str
    kind: str = "room"  # "room" or "lab"
    capacity: int = Field(default=60, ge=1, le=1000)
    building: str = "Main Block"
    room_type: str = "Normal Classroom"
    facilities: str = ""
    availability: str = "Monday,Tuesday,Wednesday,Thursday,Friday,Saturday"


class AvailabilityRuleIn(BaseModel):
    entity_type: str  # teacher, room, section
    entity_id: str
    day: str
    slot_time: str = ""
    rule_type: str = "UNAVAILABLE"  # UNAVAILABLE or PREFERRED
    reason: str = ""


class HolidayIn(BaseModel):
    holiday_date: str
    name: str
    day_of_week: str = ""
    academic_year_id: Optional[int] = None


class GenerateRequest(BaseModel):
    version_name: str = ""
    config_override: Optional[Dict[str, Any]] = None
    selected_sections: Optional[List[str]] = None
    selected_teachers: Optional[List[str]] = None
    selected_subjects: Optional[List[str]] = None
    selected_rooms: Optional[List[str]] = None
    sync: bool = False


class EntryUpdateIn(BaseModel):
    day: Optional[str] = None
    slot_time: Optional[str] = None
    teacher_name: Optional[str] = None
    room_id: Optional[str] = None


class WizardDraftIn(BaseModel):
    step: int = Field(default=1, ge=1, le=8)
    draft: Dict[str, Any] = Field(default_factory=dict)


class ChangePasswordIn(BaseModel):
    current_password: str
    new_password: str = Field(min_length=6)


# ==============================================================================
# Router Factory
# ==============================================================================
def create_v2_router(
    get_db: Callable[[], sqlite3.Connection],
    get_current_user: Callable[..., Dict[str, Any]],
    hash_password: Callable[..., Any],
    verify_password: Callable[..., bool],
) -> APIRouter:
    router = APIRouter(prefix="/api/v2", tags=["TimeOptima v2"])

    # ------------------------------------------------------------------
    # 1. DASHBOARD STATISTICS (100% Live SQLite Queries)
    # ------------------------------------------------------------------
    @router.get("/dashboard")
    def get_dashboard(current_user: Dict[str, Any] = Depends(get_current_user)):
        conn = get_db()
        cur = conn.cursor()

        def count(tbl: str) -> int:
            cur.execute(f"SELECT COUNT(*) FROM {tbl}")
            return int(cur.fetchone()[0])

        cur.execute("SELECT * FROM institutions WHERE id = 1")
        inst_row = cur.fetchone()
        inst = dict(inst_row) if inst_row else {"id": 1, "name": "TimeOptima College", "code": "TCE"}

        cur.execute("SELECT * FROM academic_years ORDER BY is_active DESC, id DESC")
        academic_years = [dict(r) for r in cur.fetchall()]

        active_cfg = get_active_config(conn, 1)

        active_ay_name = academic_years[0]["name"] if academic_years else (active_cfg.get("academic_year") or "2026-2027")

        cur.execute(
            """SELECT id, version_number, name, status, solver_status, objective_score, created_at, published_at, summary_json
               FROM timetable_versions ORDER BY version_number DESC LIMIT 10"""
        )
        versions = []
        versions_by_id = {}
        for r in cur.fetchall():
            d = dict(r)
            try:
                d["summary"] = json.loads(d.pop("summary_json") or "{}")
            except Exception:
                d["summary"] = {}
            cur.execute("SELECT COUNT(*) FROM timetable_entries WHERE version_id = ?", (d["id"],))
            d["scheduled_sessions"] = int(cur.fetchone()[0])
            cur.execute("SELECT COUNT(*) FROM conflicts WHERE version_id = ? AND resolved = 0", (d["id"],))
            d["conflict_count"] = int(cur.fetchone()[0])
            cur.execute("SELECT DISTINCT department_name FROM timetable_entries WHERE version_id = ? AND COALESCE(department_name, '') != ''", (d["id"],))
            depts_in_v = [row[0] for row in cur.fetchall()]
            d["department"] = depts_in_v[0] if len(depts_in_v) == 1 else (f"{len(depts_in_v)} Departments" if depts_in_v else "All Departments")
            versions.append(d)
            versions_by_id[d["id"]] = d

        cur.execute(
            """SELECT id, status, progress, message, solver_status, version_id, config_json, created_at, completed_at
               FROM generation_jobs ORDER BY created_at DESC LIMIT 8"""
        )
        recent_jobs = []
        for r in cur.fetchall():
            j = dict(r)
            j.pop("config_json", None)
            v_ref = versions_by_id.get(j.get("version_id"))
            j["academic_year"] = active_ay_name
            j["department"] = v_ref["department"] if v_ref else "All Departments"
            j["scheduled_sessions"] = v_ref["scheduled_sessions"] if v_ref else 0
            j["conflict_count"] = v_ref["conflict_count"] if v_ref else 0
            j["version_number"] = v_ref["version_number"] if v_ref else None
            j["version_status"] = v_ref["status"] if v_ref else None
            recent_jobs.append(j)

        # Latest published or latest version for utilization & workload overview
        target_v = next((v for v in versions if v["status"] == "PUBLISHED"), versions[0] if versions else None)
        room_utilization = []
        teacher_workload = []
        alerts = []

        cur.execute("SELECT time, type FROM timeslots")
        ts_rows = [dict(r) for r in cur.fetchall()]
        teaching_per_day = max(1, len([t for t in ts_rows if (t.get("type") or "Teaching").lower() == "teaching"]))
        working_days_cnt = max(1, len(active_cfg.get("working_days") or []))
        weekly_cap_slots = teaching_per_day * working_days_cnt

        if target_v:
            vid = target_v["id"]
            cur.execute("SELECT room_id, room_type, COUNT(*) AS cnt FROM timetable_entries WHERE version_id = ? GROUP BY room_id ORDER BY cnt DESC", (vid,))
            booked_by_room = {r["room_id"].strip().lower(): (r["room_id"], r["room_type"] or "Classroom", int(r["cnt"])) for r in cur.fetchall()}
            cur.execute("SELECT id, COALESCE(room_type, 'Classroom') AS rtype FROM rooms")
            all_spaces = [(r["id"], r["rtype"] or "Classroom") for r in cur.fetchall()]
            cur.execute("SELECT id, COALESCE(room_type, 'Laboratory') AS rtype FROM labs")
            all_spaces.extend([(r["id"], r["rtype"] or "Laboratory") for r in cur.fetchall()])

            seen_rooms = set()
            for r_id, r_type in all_spaces:
                key = r_id.strip().lower()
                seen_rooms.add(key)
                booked = booked_by_room[key][2] if key in booked_by_room else 0
                avail = max(0, weekly_cap_slots - booked)
                room_utilization.append({
                    "room_id": r_id,
                    "room_type": booked_by_room[key][1] if key in booked_by_room else r_type,
                    "scheduled_periods": booked,
                    "available_periods": avail,
                    "weekly_capacity": weekly_cap_slots,
                    "utilization_pct": round((booked / weekly_cap_slots) * 100, 1),
                })
            for key, (r_id, r_type, booked) in booked_by_room.items():
                if key not in seen_rooms:
                    room_utilization.append({
                        "room_id": r_id,
                        "room_type": r_type,
                        "scheduled_periods": booked,
                        "available_periods": max(0, weekly_cap_slots - booked),
                        "weekly_capacity": weekly_cap_slots,
                        "utilization_pct": round((booked / weekly_cap_slots) * 100, 1),
                    })
            room_utilization.sort(key=lambda x: (-x["scheduled_periods"], x["room_id"]))

            cur.execute("SELECT teacher_name, COUNT(*) AS cnt FROM timetable_entries WHERE version_id = ? GROUP BY teacher_name", (vid,))
            t_sched = {r["teacher_name"].strip().lower(): int(r["cnt"]) for r in cur.fetchall()}
            cur.execute("SELECT name, workload, department FROM teachers ORDER BY name")
            for r in cur.fetchall():
                sched = t_sched.get(r["name"].strip().lower(), 0)
                cap = max(1, int(r["workload"] or 1))
                pct = round((sched / cap) * 100, 1)
                if sched > cap:
                    w_status = "Overloaded"
                elif pct >= 85:
                    w_status = "High Load"
                elif sched > 0:
                    w_status = "Balanced"
                else:
                    w_status = "Unassigned"
                teacher_workload.append({
                    "teacher": r["name"],
                    "department": r["department"] or "",
                    "scheduled": sched,
                    "capacity": cap,
                    "load_pct": pct,
                    "status": w_status,
                })
            teacher_workload.sort(key=lambda x: (-x["load_pct"], -x["scheduled"], x["teacher"]))

            cur.execute("SELECT * FROM conflicts WHERE version_id = ? AND resolved = 0 ORDER BY id DESC LIMIT 10", (vid,))
            alerts = [dict(r) for r in cur.fetchall()]
            if target_v["status"] == "DRAFT":
                alerts.append({
                    "severity": "WARNING",
                    "conflict_type": "PENDING_VALIDATION",
                    "description": f"Timetable v{target_v['version_number']} ({target_v['name']}) is still a DRAFT and has not been formally validated or approved.",
                    "suggestion": "Open the Timetable page and run Validate before approving and publishing.",
                })
            elif target_v["status"] == "VALIDATED":
                alerts.append({
                    "severity": "INFO",
                    "conflict_type": "PENDING_APPROVAL",
                    "description": f"Timetable v{target_v['version_number']} passed validation and is awaiting administrator approval.",
                    "suggestion": "Review the schedule and click Approve when ready.",
                })
            elif target_v["status"] == "APPROVED":
                alerts.append({
                    "severity": "INFO",
                    "conflict_type": "READY_TO_PUBLISH",
                    "description": f"Timetable v{target_v['version_number']} is approved and ready to publish.",
                    "suggestion": "Publish it from the Timetable page to make it the active schedule.",
                })
        else:
            alerts.append({
                "severity": "INFO",
                "conflict_type": "NO_TIMETABLE",
                "description": "No timetable has been generated yet.",
                "suggestion": "Use the Generate Timetable wizard to create your first schedule.",
            })

        # Add quick pre-gen check summary
        pre_val = pre_generation_validation(conn, active_cfg)
        for err in pre_val["errors"][:5]:
            alerts.append(err)

        # Real contextual metadata for KPI cards (no invented numbers)
        cur.execute("SELECT COUNT(DISTINCT LOWER(TRIM(teacher))) FROM subjects WHERE COALESCE(TRIM(teacher), '') != ''")
        assigned_teachers = int(cur.fetchone()[0])
        cur.execute("SELECT COUNT(*) FROM subjects WHERE is_practical = 1 OR LOWER(COALESCE(type, '')) IN ('lab', 'practical')")
        practical_subjects = int(cur.fetchone()[0])
        cur.execute("SELECT COALESCE(SUM(capacity), 0) FROM rooms")
        classroom_seats = int(cur.fetchone()[0])
        cur.execute("SELECT COALESCE(SUM(capacity), 0) FROM labs")
        lab_seats = int(cur.fetchone()[0])
        cur.execute("SELECT COUNT(*) FROM timetable_versions WHERE status = 'PUBLISHED'")
        published_timetables = int(cur.fetchone()[0])

        total_subjects = count("subjects")
        stats = {
            "teachers": count("teachers"),
            "subjects": total_subjects,
            "sections": count("sections"),
            "classrooms": count("rooms"),
            "laboratories": count("labs"),
            "timetables": count("timetable_versions"),
            "departments": count("departments"),
            "programs": count("programs"),
            "semesters": count("semesters"),
        }
        stats_context = {
            "assigned_teachers": assigned_teachers,
            "practical_subjects": practical_subjects,
            "theory_subjects": max(0, total_subjects - practical_subjects),
            "classroom_seats": classroom_seats,
            "lab_seats": lab_seats,
            "published_timetables": published_timetables,
            "validation_performed": bool(target_v and target_v["status"] in ("VALIDATED", "APPROVED", "PUBLISHED")),
        }
        conn.close()
        return {
            "institution": inst,
            "academic_years": academic_years,
            "stats": stats,
            "stats_context": stats_context,
            "active_version": target_v,
            "versions": versions,
            "recent_generations": recent_jobs,
            "room_utilization": room_utilization,
            "teacher_workload": teacher_workload,
            "alerts": alerts,
            "active_config_version": active_cfg.get("version", 1),
        }

    # ------------------------------------------------------------------
    # 2. INSTITUTION & ACADEMIC STRUCTURE CRUD
    # ------------------------------------------------------------------
    @router.get("/institution")
    def get_institution(current_user: Dict[str, Any] = Depends(get_current_user)):
        conn = get_db()
        cur = conn.cursor()
        cur.execute("SELECT * FROM institutions WHERE id = 1")
        row = cur.fetchone()
        conn.close()
        return dict(row) if row else {"id": 1, "name": "TimeOptima College", "code": "TCE", "address": ""}

    @router.put("/institution")
    def update_institution(body: InstitutionUpdate, current_user: Dict[str, Any] = Depends(get_current_user)):
        conn = get_db()
        cur = conn.cursor()
        cur.execute(
            "UPDATE institutions SET name = ?, code = ?, address = ? WHERE id = 1",
            (body.name.strip(), body.code.strip(), body.address.strip()),
        )
        conn.commit()
        cur.execute("SELECT * FROM institutions WHERE id = 1")
        row = dict(cur.fetchone())
        conn.close()
        return row

    # Academic Years
    @router.get("/academic-years")
    def list_academic_years(current_user: Dict[str, Any] = Depends(get_current_user)):
        conn = get_db()
        cur = conn.cursor()
        cur.execute("SELECT * FROM academic_years ORDER BY is_active DESC, id DESC")
        rows = [dict(r) for r in cur.fetchall()]
        conn.close()
        return rows

    @router.post("/academic-years")
    def create_academic_year(body: AcademicYearIn, current_user: Dict[str, Any] = Depends(get_current_user)):
        conn = get_db()
        cur = conn.cursor()
        try:
            if body.is_active:
                cur.execute("UPDATE academic_years SET is_active = 0 WHERE institution_id = 1")
            cur.execute(
                "INSERT INTO academic_years (institution_id, name, start_date, end_date, is_active) VALUES (1, ?, ?, ?, ?)",
                (body.name.strip(), body.start_date.strip(), body.end_date.strip(), 1 if body.is_active else 0),
            )
            conn.commit()
            cur.execute("SELECT * FROM academic_years WHERE id = ?", (cur.lastrowid,))
            row = dict(cur.fetchone())
            return row
        except sqlite3.IntegrityError:
            raise HTTPException(status_code=400, detail=f"Academic year '{body.name}' already exists.")
        finally:
            conn.close()

    @router.delete("/academic-years/{ay_id}")
    def delete_academic_year(ay_id: int, current_user: Dict[str, Any] = Depends(get_current_user)):
        conn = get_db()
        cur = conn.cursor()
        cur.execute("DELETE FROM academic_years WHERE id = ?", (ay_id,))
        if cur.rowcount == 0:
            conn.close()
            raise HTTPException(status_code=404, detail="Academic year not found.")
        conn.commit()
        conn.close()
        return {"status": "success"}

    # Departments
    @router.get("/departments")
    def list_departments(current_user: Dict[str, Any] = Depends(get_current_user)):
        conn = get_db()
        cur = conn.cursor()
        cur.execute("SELECT * FROM departments ORDER BY name")
        rows = [dict(r) for r in cur.fetchall()]
        conn.close()
        return rows

    @router.post("/departments")
    def create_department(body: DepartmentIn, current_user: Dict[str, Any] = Depends(get_current_user)):
        conn = get_db()
        cur = conn.cursor()
        try:
            cur.execute(
                "INSERT INTO departments (institution_id, code, name, head_of_department) VALUES (1, ?, ?, ?)",
                (body.code.strip().upper(), body.name.strip(), body.head_of_department.strip()),
            )
            conn.commit()
            cur.execute("SELECT * FROM departments WHERE id = ?", (cur.lastrowid,))
            return dict(cur.fetchone())
        except sqlite3.IntegrityError:
            raise HTTPException(status_code=400, detail="Department code or name already exists.")
        finally:
            conn.close()

    @router.put("/departments/{dept_id}")
    def update_department(dept_id: int, body: DepartmentIn, current_user: Dict[str, Any] = Depends(get_current_user)):
        conn = get_db()
        cur = conn.cursor()
        try:
            cur.execute(
                "UPDATE departments SET code = ?, name = ?, head_of_department = ? WHERE id = ?",
                (body.code.strip().upper(), body.name.strip(), body.head_of_department.strip(), dept_id),
            )
            if cur.rowcount == 0:
                raise HTTPException(status_code=404, detail="Department not found.")
            conn.commit()
            cur.execute("SELECT * FROM departments WHERE id = ?", (dept_id,))
            return dict(cur.fetchone())
        except sqlite3.IntegrityError:
            raise HTTPException(status_code=400, detail="Department code or name already exists.")
        finally:
            conn.close()

    @router.delete("/departments/{dept_id}")
    def delete_department(dept_id: int, current_user: Dict[str, Any] = Depends(get_current_user)):
        conn = get_db()
        cur = conn.cursor()
        cur.execute("DELETE FROM departments WHERE id = ?", (dept_id,))
        if cur.rowcount == 0:
            conn.close()
            raise HTTPException(status_code=404, detail="Department not found.")
        conn.commit()
        conn.close()
        return {"status": "success"}

    # Programs
    @router.get("/programs")
    def list_programs(current_user: Dict[str, Any] = Depends(get_current_user)):
        conn = get_db()
        cur = conn.cursor()
        cur.execute("""
            SELECT p.*, COALESCE(d.name, '') AS department_name
            FROM programs p LEFT JOIN departments d ON p.department_id = d.id
            ORDER BY p.name
        """)
        rows = [dict(r) for r in cur.fetchall()]
        conn.close()
        return rows

    @router.post("/programs")
    def create_program(body: ProgramIn, current_user: Dict[str, Any] = Depends(get_current_user)):
        conn = get_db()
        cur = conn.cursor()
        try:
            cur.execute(
                "INSERT INTO programs (institution_id, department_id, code, name, duration_years) VALUES (1, ?, ?, ?, ?)",
                (body.department_id, body.code.strip().upper(), body.name.strip(), body.duration_years),
            )
            conn.commit()
            cur.execute("SELECT * FROM programs WHERE id = ?", (cur.lastrowid,))
            return dict(cur.fetchone())
        except sqlite3.IntegrityError:
            raise HTTPException(status_code=400, detail="Program code already exists.")
        finally:
            conn.close()

    @router.put("/programs/{prog_id}")
    def update_program(prog_id: int, body: ProgramIn, current_user: Dict[str, Any] = Depends(get_current_user)):
        conn = get_db()
        cur = conn.cursor()
        cur.execute(
            "UPDATE programs SET department_id = ?, code = ?, name = ?, duration_years = ? WHERE id = ?",
            (body.department_id, body.code.strip().upper(), body.name.strip(), body.duration_years, prog_id),
        )
        if cur.rowcount == 0:
            conn.close()
            raise HTTPException(status_code=404, detail="Program not found.")
        conn.commit()
        cur.execute("SELECT * FROM programs WHERE id = ?", (prog_id,))
        row = dict(cur.fetchone())
        conn.close()
        return row

    @router.delete("/programs/{prog_id}")
    def delete_program(prog_id: int, current_user: Dict[str, Any] = Depends(get_current_user)):
        conn = get_db()
        cur = conn.cursor()
        cur.execute("DELETE FROM programs WHERE id = ?", (prog_id,))
        if cur.rowcount == 0:
            conn.close()
            raise HTTPException(status_code=404, detail="Program not found.")
        conn.commit()
        conn.close()
        return {"status": "success"}

    # Semesters
    @router.get("/semesters")
    def list_semesters(current_user: Dict[str, Any] = Depends(get_current_user)):
        conn = get_db()
        cur = conn.cursor()
        cur.execute("""
            SELECT s.*, COALESCE(p.name, '') AS program_name, COALESCE(ay.name, '') AS academic_year_name
            FROM semesters s
            LEFT JOIN programs p ON s.program_id = p.id
            LEFT JOIN academic_years ay ON s.academic_year_id = ay.id
            ORDER BY s.number ASC, s.name ASC
        """)
        rows = [dict(r) for r in cur.fetchall()]
        conn.close()
        return rows

    @router.post("/semesters")
    def create_semester(body: SemesterIn, current_user: Dict[str, Any] = Depends(get_current_user)):
        conn = get_db()
        cur = conn.cursor()
        try:
            cur.execute(
                "INSERT INTO semesters (institution_id, program_id, academic_year_id, number, name, is_active) VALUES (1, ?, ?, ?, ?, ?)",
                (body.program_id, body.academic_year_id, body.number, body.name.strip(), 1 if body.is_active else 0),
            )
            conn.commit()
            cur.execute("SELECT * FROM semesters WHERE id = ?", (cur.lastrowid,))
            return dict(cur.fetchone())
        except sqlite3.IntegrityError:
            raise HTTPException(status_code=400, detail="Semester already exists for this program.")
        finally:
            conn.close()

    @router.put("/semesters/{sem_id}")
    def update_semester(sem_id: int, body: SemesterIn, current_user: Dict[str, Any] = Depends(get_current_user)):
        conn = get_db()
        cur = conn.cursor()
        cur.execute(
            "UPDATE semesters SET program_id = ?, academic_year_id = ?, number = ?, name = ?, is_active = ? WHERE id = ?",
            (body.program_id, body.academic_year_id, body.number, body.name.strip(), 1 if body.is_active else 0, sem_id),
        )
        if cur.rowcount == 0:
            conn.close()
            raise HTTPException(status_code=404, detail="Semester not found.")
        conn.commit()
        cur.execute("SELECT * FROM semesters WHERE id = ?", (sem_id,))
        row = dict(cur.fetchone())
        conn.close()
        return row

    @router.delete("/semesters/{sem_id}")
    def delete_semester(sem_id: int, current_user: Dict[str, Any] = Depends(get_current_user)):
        conn = get_db()
        cur = conn.cursor()
        cur.execute("DELETE FROM semesters WHERE id = ?", (sem_id,))
        if cur.rowcount == 0:
            conn.close()
            raise HTTPException(status_code=404, detail="Semester not found.")
        conn.commit()
        conn.close()
        return {"status": "success"}

    # Enhanced Sections
    @router.get("/sections")
    def list_sections_v2(current_user: Dict[str, Any] = Depends(get_current_user)):
        conn = get_db()
        cur = conn.cursor()
        cur.execute("""
            SELECT s.*, COALESCE(d.name, s.branch) AS department_name,
                   COALESCE(p.name, '') AS program_name,
                   COALESCE(sem.name, '') AS semester_name
            FROM sections s
            LEFT JOIN departments d ON s.department_id = d.id
            LEFT JOIN programs p ON s.program_id = p.id
            LEFT JOIN semesters sem ON s.semester_id = sem.id
            ORDER BY s.name
        """)
        rows = [dict(r) for r in cur.fetchall()]
        conn.close()
        return rows

    @router.post("/sections")
    def create_section_v2(body: SectionV2In, current_user: Dict[str, Any] = Depends(get_current_user)):
        conn = get_db()
        cur = conn.cursor()
        try:
            cur.execute(
                """INSERT INTO sections (name, year, branch, section, strength, department_id, program_id, semester_id, max_daily_lectures, institution_id)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1)""",
                (body.name.strip(), body.year.strip(), body.branch.strip(), body.section.strip(), body.strength,
                 body.department_id, body.program_id, body.semester_id, body.max_daily_lectures),
            )
            conn.commit()
            cur.execute("SELECT * FROM sections WHERE name = ?", (body.name.strip(),))
            return dict(cur.fetchone())
        except sqlite3.IntegrityError:
            raise HTTPException(status_code=400, detail=f"Section '{body.name}' already exists.")
        finally:
            conn.close()

    @router.put("/sections/{section_name}")
    def update_section_v2(section_name: str, body: SectionV2In, current_user: Dict[str, Any] = Depends(get_current_user)):
        old_l = unquote(section_name).strip().lower()
        conn = get_db()
        cur = conn.cursor()
        cur.execute("SELECT name FROM sections WHERE LOWER(name) = ?", (old_l,))
        if not cur.fetchone():
            conn.close()
            raise HTTPException(status_code=404, detail="Section not found.")
        cur.execute(
            """UPDATE sections SET name = ?, year = ?, branch = ?, section = ?, strength = ?,
               department_id = ?, program_id = ?, semester_id = ?, max_daily_lectures = ?
               WHERE LOWER(name) = ?""",
            (body.name.strip(), body.year.strip(), body.branch.strip(), body.section.strip(), body.strength,
             body.department_id, body.program_id, body.semester_id, body.max_daily_lectures, old_l),
        )
        if body.name.strip().lower() != old_l:
            cur.execute("UPDATE subjects SET section = ? WHERE LOWER(section) = ?", (body.name.strip(), old_l))
        conn.commit()
        cur.execute("SELECT * FROM sections WHERE LOWER(name) = ?", (body.name.strip().lower(),))
        row = dict(cur.fetchone())
        conn.close()
        return row

    @router.delete("/sections/{section_name}")
    def delete_section_v2(section_name: str, current_user: Dict[str, Any] = Depends(get_current_user)):
        clean = unquote(section_name).strip().lower()
        conn = get_db()
        cur = conn.cursor()
        cur.execute("DELETE FROM subjects WHERE LOWER(section) = ?", (clean,))
        cur.execute("DELETE FROM sections WHERE LOWER(name) = ?", (clean,))
        if cur.rowcount == 0:
            conn.close()
            raise HTTPException(status_code=404, detail="Section not found.")
        conn.commit()
        conn.close()
        return {"status": "success"}

    # ------------------------------------------------------------------
    # 3. ENHANCED TEACHERS, SUBJECTS & ROOMS/LABS CRUD
    # ------------------------------------------------------------------
    @router.get("/teachers")
    def list_teachers_v2(q: str = "", current_user: Dict[str, Any] = Depends(get_current_user)):
        conn = get_db()
        cur = conn.cursor()
        cur.execute("SELECT * FROM teachers ORDER BY name")
        rows = [dict(r) for r in cur.fetchall()]
        cur.execute("SELECT teacher, code, name, section, classes_per_week FROM subjects")
        by_t = defaultdict(list)
        for s in cur.fetchall():
            by_t[(s["teacher"] or "").strip().lower()].append(dict(s))
        conn.close()

        out = []
        ql = q.strip().lower()
        for r in rows:
            assigned = by_t.get(r["name"].strip().lower(), [])
            r["assigned_subjects"] = assigned
            r["assigned_weekly_classes"] = sum(int(x["classes_per_week"] or 0) for x in assigned)
            if not ql or ql in r["name"].lower() or ql in (r.get("subject") or "").lower() or ql in (r.get("department") or "").lower():
                out.append(r)
        return out

    @router.post("/teachers")
    def create_teacher_v2(body: TeacherV2In, current_user: Dict[str, Any] = Depends(get_current_user)):
        conn = get_db()
        cur = conn.cursor()
        try:
            cur.execute(
                """INSERT INTO teachers (name, subject, workload, availability, max_daily_workload, max_consecutive, preferred_periods, unavailable_days, department, email, institution_id)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)""",
                (body.name.strip(), body.subject.strip(), body.workload, body.availability.strip(),
                 body.max_daily_workload, body.max_consecutive, body.preferred_periods.strip(),
                 body.unavailable_days.strip(), body.department.strip(), body.email.strip()),
            )
            conn.commit()
            cur.execute("SELECT * FROM teachers WHERE name = ?", (body.name.strip(),))
            return dict(cur.fetchone())
        except sqlite3.IntegrityError:
            raise HTTPException(status_code=400, detail=f"Teacher '{body.name}' already exists.")
        finally:
            conn.close()

    @router.put("/teachers/{teacher_name}")
    def update_teacher_v2(teacher_name: str, body: TeacherV2In, current_user: Dict[str, Any] = Depends(get_current_user)):
        old_l = unquote(teacher_name).strip().lower()
        conn = get_db()
        cur = conn.cursor()
        cur.execute("SELECT name FROM teachers WHERE LOWER(name) = ?", (old_l,))
        if not cur.fetchone():
            conn.close()
            raise HTTPException(status_code=404, detail="Teacher not found.")
        cur.execute(
            """UPDATE teachers SET name = ?, subject = ?, workload = ?, availability = ?,
               max_daily_workload = ?, max_consecutive = ?, preferred_periods = ?,
               unavailable_days = ?, department = ?, email = ?
               WHERE LOWER(name) = ?""",
            (body.name.strip(), body.subject.strip(), body.workload, body.availability.strip(),
             body.max_daily_workload, body.max_consecutive, body.preferred_periods.strip(),
             body.unavailable_days.strip(), body.department.strip(), body.email.strip(), old_l),
        )
        if body.name.strip().lower() != old_l:
            cur.execute("UPDATE subjects SET teacher = ? WHERE LOWER(TRIM(teacher)) = ?", (body.name.strip(), old_l))
        conn.commit()
        cur.execute("SELECT * FROM teachers WHERE LOWER(name) = ?", (body.name.strip().lower(),))
        row = dict(cur.fetchone())
        conn.close()
        return row

    @router.delete("/teachers/{teacher_name}")
    def delete_teacher_v2(teacher_name: str, current_user: Dict[str, Any] = Depends(get_current_user)):
        clean = unquote(teacher_name).strip().lower()
        conn = get_db()
        cur = conn.cursor()
        cur.execute("DELETE FROM subjects WHERE LOWER(TRIM(teacher)) = ?", (clean,))
        cur.execute("DELETE FROM teachers WHERE LOWER(name) = ?", (clean,))
        if cur.rowcount == 0:
            conn.close()
            raise HTTPException(status_code=404, detail="Teacher not found.")
        conn.commit()
        conn.close()
        return {"status": "success"}

    # Enhanced Subjects
    @router.get("/subjects")
    def list_subjects_v2(current_user: Dict[str, Any] = Depends(get_current_user)):
        conn = get_db()
        cur = conn.cursor()
        cur.execute("SELECT * FROM subjects ORDER BY code")
        rows = [dict(r) for r in cur.fetchall()]
        conn.close()
        return rows

    @router.post("/subjects")
    def create_subject_v2(body: SubjectV2In, current_user: Dict[str, Any] = Depends(get_current_user)):
        conn = get_db()
        cur = conn.cursor()
        cur.execute("SELECT name, workload FROM teachers WHERE LOWER(TRIM(name)) = LOWER(TRIM(?))", (body.teacher,))
        t_row = cur.fetchone()
        if not t_row:
            conn.close()
            raise HTTPException(status_code=400, detail=f"Teacher '{body.teacher}' does not exist.")
        cur.execute("SELECT name FROM sections WHERE LOWER(TRIM(name)) = LOWER(TRIM(?))", (body.section,))
        if not cur.fetchone():
            conn.close()
            raise HTTPException(status_code=400, detail=f"Section '{body.section}' does not exist.")
        if body.duration > 1 and body.classes_per_week < body.duration:
            conn.close()
            raise HTTPException(status_code=400, detail="Weekly periods must be at least equal to periods per session.")

        is_prac = 1 if (body.is_practical or body.type.strip().lower() in ("lab", "practical")) else 0
        try:
            cur.execute(
                """INSERT INTO subjects
                   (code, name, teacher, section, type, classes_per_week, required_equipment, duration,
                    preferred_day, preferred_period, availability, department, semester, required_room_type,
                    eligible_teachers, elective_group, prefer_morning, is_practical, institution_id)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)""",
                (body.code.strip(), body.name.strip(), t_row["name"], body.section.strip(), body.type.strip(),
                 body.classes_per_week, body.required_equipment.strip(), body.duration, body.preferred_day.strip(),
                 body.preferred_period.strip(), body.availability.strip(), body.department.strip(),
                 body.semester.strip(), body.required_room_type.strip(), body.eligible_teachers.strip(),
                 body.elective_group.strip(), 1 if body.prefer_morning else 0, is_prac),
            )
            cur.execute("INSERT OR IGNORE INTO teacher_subjects (teacher_name, subject_code, is_primary) VALUES (?, ?, 1)", (t_row["name"], body.code.strip()))
            conn.commit()
            cur.execute("SELECT * FROM subjects WHERE code = ?", (body.code.strip(),))
            return dict(cur.fetchone())
        except sqlite3.IntegrityError:
            raise HTTPException(status_code=400, detail=f"Subject code '{body.code}' already exists.")
        finally:
            conn.close()

    @router.put("/subjects/{code}")
    def update_subject_v2(code: str, body: SubjectV2In, current_user: Dict[str, Any] = Depends(get_current_user)):
        old_l = unquote(code).strip().lower()
        conn = get_db()
        cur = conn.cursor()
        cur.execute("SELECT code FROM subjects WHERE LOWER(code) = ?", (old_l,))
        if not cur.fetchone():
            conn.close()
            raise HTTPException(status_code=404, detail="Subject not found.")
        cur.execute("SELECT name FROM teachers WHERE LOWER(TRIM(name)) = LOWER(TRIM(?))", (body.teacher,))
        t_row = cur.fetchone()
        if not t_row:
            conn.close()
            raise HTTPException(status_code=400, detail=f"Teacher '{body.teacher}' does not exist.")
        is_prac = 1 if (body.is_practical or body.type.strip().lower() in ("lab", "practical")) else 0
        cur.execute(
            """UPDATE subjects SET code = ?, name = ?, teacher = ?, section = ?, type = ?, classes_per_week = ?,
               required_equipment = ?, duration = ?, preferred_day = ?, preferred_period = ?, availability = ?,
               department = ?, semester = ?, required_room_type = ?, eligible_teachers = ?, elective_group = ?,
               prefer_morning = ?, is_practical = ?
               WHERE LOWER(code) = ?""",
            (body.code.strip(), body.name.strip(), t_row["name"], body.section.strip(), body.type.strip(),
             body.classes_per_week, body.required_equipment.strip(), body.duration, body.preferred_day.strip(),
             body.preferred_period.strip(), body.availability.strip(), body.department.strip(),
             body.semester.strip(), body.required_room_type.strip(), body.eligible_teachers.strip(),
             body.elective_group.strip(), 1 if body.prefer_morning else 0, is_prac, old_l),
        )
        conn.commit()
        cur.execute("SELECT * FROM subjects WHERE LOWER(code) = ?", (body.code.strip().lower(),))
        row = dict(cur.fetchone())
        conn.close()
        return row

    @router.delete("/subjects/{code}")
    def delete_subject_v2(code: str, current_user: Dict[str, Any] = Depends(get_current_user)):
        clean = unquote(code).strip().lower()
        conn = get_db()
        cur = conn.cursor()
        cur.execute("DELETE FROM subjects WHERE LOWER(code) = ?", (clean,))
        if cur.rowcount == 0:
            conn.close()
            raise HTTPException(status_code=404, detail="Subject not found.")
        conn.commit()
        conn.close()
        return {"status": "success"}

    # Unified Rooms & Laboratories CRUD
    @router.get("/rooms")
    def list_rooms_unified(kind: str = "all", current_user: Dict[str, Any] = Depends(get_current_user)):
        conn = get_db()
        cur = conn.cursor()
        out = []
        if kind in ("all", "room"):
            cur.execute("SELECT * FROM rooms ORDER BY id")
            for r in cur.fetchall():
                d = dict(r)
                d["kind"] = "room"
                d["building"] = d.get("building") or d.get("location") or "Main Block"
                d["room_type"] = d.get("room_type") or "Normal Classroom"
                d["facilities"] = d.get("facilities") or ""
                out.append(d)
        if kind in ("all", "lab"):
            cur.execute("SELECT * FROM labs ORDER BY id")
            for r in cur.fetchall():
                d = dict(r)
                d["kind"] = "lab"
                d["building"] = d.get("building") or "Lab Block"
                d["room_type"] = d.get("room_type") or "Computer Lab"
                d["facilities"] = d.get("equipment") or ""
                out.append(d)
        conn.close()
        return out

    @router.post("/rooms")
    def create_room_unified(body: RoomV2In, current_user: Dict[str, Any] = Depends(get_current_user)):
        conn = get_db()
        cur = conn.cursor()
        is_lab = body.kind.lower() == "lab" or "lab" in body.room_type.lower()
        try:
            if is_lab:
                cur.execute(
                    "INSERT INTO labs (id, capacity, equipment, availability, room_type, building, institution_id) VALUES (?, ?, ?, ?, ?, ?, 1)",
                    (body.id.strip(), body.capacity, body.facilities.strip(), body.availability.strip(), body.room_type.strip(), body.building.strip()),
                )
            else:
                cur.execute(
                    "INSERT INTO rooms (id, capacity, location, availability, room_type, facilities, building, institution_id) VALUES (?, ?, ?, ?, ?, ?, ?, 1)",
                    (body.id.strip(), body.capacity, body.building.strip(), body.availability.strip(), body.room_type.strip(), body.facilities.strip(), body.building.strip()),
                )
            conn.commit()
            return {"status": "success", "id": body.id.strip(), "kind": "lab" if is_lab else "room"}
        except sqlite3.IntegrityError:
            raise HTTPException(status_code=400, detail=f"Room/Lab '{body.id}' already exists.")
        finally:
            conn.close()

    @router.put("/rooms/{room_id}")
    def update_room_unified(room_id: str, body: RoomV2In, current_user: Dict[str, Any] = Depends(get_current_user)):
        old_l = unquote(room_id).strip().lower()
        conn = get_db()
        cur = conn.cursor()
        if body.kind.lower() == "lab":
            cur.execute(
                "UPDATE labs SET id = ?, capacity = ?, equipment = ?, availability = ?, room_type = ?, building = ? WHERE LOWER(id) = ?",
                (body.id.strip(), body.capacity, body.facilities.strip(), body.availability.strip(), body.room_type.strip(), body.building.strip(), old_l),
            )
        else:
            cur.execute(
                "UPDATE rooms SET id = ?, capacity = ?, location = ?, availability = ?, room_type = ?, facilities = ?, building = ? WHERE LOWER(id) = ?",
                (body.id.strip(), body.capacity, body.building.strip(), body.availability.strip(), body.room_type.strip(), body.facilities.strip(), body.building.strip(), old_l),
            )
        if cur.rowcount == 0:
            conn.close()
            raise HTTPException(status_code=404, detail="Room/Lab not found.")
        conn.commit()
        conn.close()
        return {"status": "success", "id": body.id.strip()}

    @router.delete("/rooms/{kind}/{room_id}")
    def delete_room_unified(kind: str, room_id: str, current_user: Dict[str, Any] = Depends(get_current_user)):
        clean = unquote(room_id).strip().lower()
        tbl = "labs" if kind.lower() == "lab" else "rooms"
        conn = get_db()
        cur = conn.cursor()
        cur.execute(f"DELETE FROM {tbl} WHERE LOWER(id) = ?", (clean,))
        if cur.rowcount == 0:
            conn.close()
            raise HTTPException(status_code=404, detail="Room/Lab not found.")
        conn.commit()
        conn.close()
        return {"status": "success"}

    # ------------------------------------------------------------------
    # 4. AVAILABILITY & HOLIDAYS
    # ------------------------------------------------------------------
    @router.get("/availability")
    def list_availability_rules(entity_type: str = "", current_user: Dict[str, Any] = Depends(get_current_user)):
        conn = get_db()
        cur = conn.cursor()
        if entity_type:
            cur.execute("SELECT * FROM availability_rules WHERE LOWER(entity_type) = LOWER(?) ORDER BY day, slot_time", (entity_type,))
        else:
            cur.execute("SELECT * FROM availability_rules ORDER BY entity_type, entity_id, day")
        rows = [dict(r) for r in cur.fetchall()]
        conn.close()
        return rows

    @router.post("/availability")
    def add_availability_rule(body: AvailabilityRuleIn, current_user: Dict[str, Any] = Depends(get_current_user)):
        conn = get_db()
        cur = conn.cursor()
        try:
            cur.execute(
                """INSERT INTO availability_rules (institution_id, entity_type, entity_id, day, slot_time, rule_type, reason)
                   VALUES (1, ?, ?, ?, ?, ?, ?)""",
                (body.entity_type.strip().lower(), body.entity_id.strip(), body.day.strip(), body.slot_time.strip(), body.rule_type.strip().upper(), body.reason.strip()),
            )
            conn.commit()
            cur.execute("SELECT * FROM availability_rules WHERE id = ?", (cur.lastrowid,))
            return dict(cur.fetchone())
        except sqlite3.IntegrityError:
            raise HTTPException(status_code=400, detail="This availability rule already exists.")
        finally:
            conn.close()

    @router.delete("/availability/{rule_id}")
    def delete_availability_rule(rule_id: int, current_user: Dict[str, Any] = Depends(get_current_user)):
        conn = get_db()
        cur = conn.cursor()
        cur.execute("DELETE FROM availability_rules WHERE id = ?", (rule_id,))
        conn.commit()
        conn.close()
        return {"status": "success"}

    @router.get("/holidays")
    def list_holidays(current_user: Dict[str, Any] = Depends(get_current_user)):
        conn = get_db()
        cur = conn.cursor()
        cur.execute("SELECT * FROM holidays ORDER BY holiday_date ASC")
        rows = [dict(r) for r in cur.fetchall()]
        conn.close()
        return rows

    @router.post("/holidays")
    def add_holiday(body: HolidayIn, current_user: Dict[str, Any] = Depends(get_current_user)):
        conn = get_db()
        cur = conn.cursor()
        try:
            cur.execute(
                "INSERT INTO holidays (institution_id, academic_year_id, holiday_date, name, day_of_week) VALUES (1, ?, ?, ?, ?)",
                (body.academic_year_id, body.holiday_date.strip(), body.name.strip(), body.day_of_week.strip()),
            )
            conn.commit()
            cur.execute("SELECT * FROM holidays WHERE id = ?", (cur.lastrowid,))
            return dict(cur.fetchone())
        except sqlite3.IntegrityError:
            raise HTTPException(status_code=400, detail="Holiday for this date already exists.")
        finally:
            conn.close()

    @router.delete("/holidays/{holiday_id}")
    def delete_holiday(holiday_id: int, current_user: Dict[str, Any] = Depends(get_current_user)):
        conn = get_db()
        cur = conn.cursor()
        cur.execute("DELETE FROM holidays WHERE id = ?", (holiday_id,))
        conn.commit()
        conn.close()
        return {"status": "success"}

    # ------------------------------------------------------------------
    # 5. DYNAMIC INSTITUTION CONFIGURATION & VERSIONING
    # ------------------------------------------------------------------
    @router.get("/config")
    def get_config_endpoint(current_user: Dict[str, Any] = Depends(get_current_user)):
        conn = get_db()
        cfg = get_active_config(conn, 1)
        cfg["generated_slots_preview"] = generate_slots_from_config(cfg)
        conn.close()
        return cfg

    @router.post("/config")
    def save_config_endpoint(body: InstitutionConfigModel, current_user: Dict[str, Any] = Depends(get_current_user)):
        conn = get_db()
        res = save_new_config_version(conn, body, username=current_user["username"], institution_id=1)
        conn.close()
        return res

    @router.post("/config/preview-slots")
    def preview_config_slots(body: InstitutionConfigModel, current_user: Dict[str, Any] = Depends(get_current_user)):
        return {"slots": generate_slots_from_config(body.model_dump())}

    @router.get("/config/versions")
    def list_config_versions_endpoint(current_user: Dict[str, Any] = Depends(get_current_user)):
        conn = get_db()
        rows = list_config_versions(conn, 1)
        conn.close()
        return rows

    @router.post("/config/versions/{version_number}/activate")
    def activate_config_endpoint(version_number: int, current_user: Dict[str, Any] = Depends(get_current_user)):
        conn = get_db()
        cfg = activate_config_version(conn, version_number, 1)
        conn.close()
        if not cfg:
            raise HTTPException(status_code=404, detail=f"Configuration version {version_number} not found.")
        return cfg

    # ------------------------------------------------------------------
    # 6. WIZARD DRAFT SAVE & RESUME
    # ------------------------------------------------------------------
    @router.get("/wizard/draft")
    def get_wizard_draft(current_user: Dict[str, Any] = Depends(get_current_user)):
        conn = get_db()
        cur = conn.cursor()
        cur.execute("SELECT step, draft_json, updated_at FROM wizard_drafts WHERE username = ?", (current_user["username"],))
        row = cur.fetchone()
        conn.close()
        if not row:
            return {"exists": False, "step": 1, "draft": {}}
        return {"exists": True, "step": row["step"], "draft": json.loads(row["draft_json"] or "{}"), "updated_at": row["updated_at"]}

    @router.post("/wizard/draft")
    def save_wizard_draft(body: WizardDraftIn, current_user: Dict[str, Any] = Depends(get_current_user)):
        conn = get_db()
        cur = conn.cursor()
        cur.execute(
            """INSERT INTO wizard_drafts (username, step, draft_json, updated_at)
               VALUES (?, ?, ?, CURRENT_TIMESTAMP)
               ON CONFLICT(username) DO UPDATE SET step = excluded.step, draft_json = excluded.draft_json, updated_at = CURRENT_TIMESTAMP""",
            (current_user["username"], body.step, json.dumps(body.draft)),
        )
        conn.commit()
        conn.close()
        return {"status": "saved", "step": body.step}

    @router.delete("/wizard/draft")
    def clear_wizard_draft(current_user: Dict[str, Any] = Depends(get_current_user)):
        conn = get_db()
        cur = conn.cursor()
        cur.execute("DELETE FROM wizard_drafts WHERE username = ?", (current_user["username"],))
        conn.commit()
        conn.close()
        return {"status": "cleared"}

    # ------------------------------------------------------------------
    # 7. PRE-GENERATION VALIDATION & BACKGROUND SOLVER JOBS
    # ------------------------------------------------------------------
    @router.post("/validate/pre-generation")
    def run_pre_gen_validation(body: GenerateRequest, current_user: Dict[str, Any] = Depends(get_current_user)):
        conn = get_db()
        cfg = get_active_config(conn, 1)
        if body.config_override:
            cfg.update({k: v for k, v in body.config_override.items() if v is not None})
        res = pre_generation_validation(conn, cfg, body.selected_sections, body.selected_teachers, body.selected_subjects, 1)
        conn.close()
        return res

    def _run_job_thread(job_id: str, req_data: Dict[str, Any], username: str):
        conn = get_db()
        cur = conn.cursor()
        try:
            cur.execute("UPDATE generation_jobs SET status = 'RUNNING', progress = 25, message = 'Running OR-Tools CP-SAT solver...' WHERE id = ?", (job_id,))
            conn.commit()

            result = run_cp_sat_generation(
                conn=conn,
                username=username,
                version_name=req_data.get("version_name") or "",
                config_override=req_data.get("config_override"),
                selected_sections=req_data.get("selected_sections"),
                selected_teachers=req_data.get("selected_teachers"),
                selected_subjects=req_data.get("selected_subjects"),
                selected_rooms=req_data.get("selected_rooms"),
                institution_id=1,
            )

            if result["status"] == "success":
                cur.execute(
                    """UPDATE generation_jobs
                       SET status = 'COMPLETED', progress = 100, message = ?, solver_status = ?,
                           version_id = ?, diagnostics_json = ?, completed_at = CURRENT_TIMESTAMP
                       WHERE id = ?""",
                    (result["message"], result["solver_status"], result["version_id"], json.dumps(result.get("validation", {})), job_id),
                )
            else:
                cur.execute(
                    """UPDATE generation_jobs
                       SET status = 'FAILED', progress = 100, message = ?, solver_status = ?,
                           diagnostics_json = ?, completed_at = CURRENT_TIMESTAMP
                       WHERE id = ?""",
                    (result["message"], result.get("solver_status", "INFEASIBLE"), json.dumps(result.get("conflicts", [])), job_id),
                )
            conn.commit()
        except Exception as exc:
            cur.execute(
                "UPDATE generation_jobs SET status = 'FAILED', progress = 100, message = ?, completed_at = CURRENT_TIMESTAMP WHERE id = ?",
                (f"Internal solver error: {str(exc)[:200]}", job_id),
            )
            conn.commit()
        finally:
            conn.close()

    @router.post("/generate")
    def start_generation_job(body: GenerateRequest, current_user: Dict[str, Any] = Depends(get_current_user)):
        job_id = str(uuid.uuid4())
        conn = get_db()
        cur = conn.cursor()
        cur.execute(
            """INSERT INTO generation_jobs (id, institution_id, status, progress, message, config_json, created_by)
               VALUES (?, 1, 'PENDING', 5, 'Queued timetable generation...', ?, ?)""",
            (job_id, json.dumps(body.model_dump()), current_user["username"]),
        )
        conn.commit()
        conn.close()

        run_sync = bool(body.sync or os.environ.get("VERCEL") or os.environ.get("VERCEL_ENV"))
        if run_sync:
            _run_job_thread(job_id, body.model_dump(), current_user["username"])
            conn = get_db()
            cur = conn.cursor()
            cur.execute("SELECT * FROM generation_jobs WHERE id = ?", (job_id,))
            job = dict(cur.fetchone())
            conn.close()
            job["diagnostics"] = json.loads(job.pop("diagnostics_json") or "{}")
            return job

        t = threading.Thread(target=_run_job_thread, args=(job_id, body.model_dump(), current_user["username"]), daemon=True)
        t.start()
        return {"id": job_id, "status": "PENDING", "progress": 5, "message": "Generation job started in background."}

    @router.get("/jobs")
    def list_jobs(current_user: Dict[str, Any] = Depends(get_current_user)):
        conn = get_db()
        cur = conn.cursor()
        cur.execute("SELECT id, status, progress, message, solver_status, version_id, created_by, created_at, completed_at FROM generation_jobs ORDER BY created_at DESC LIMIT 20")
        rows = [dict(r) for r in cur.fetchall()]
        conn.close()
        return rows

    @router.get("/jobs/{job_id}")
    def get_job_status(job_id: str, current_user: Dict[str, Any] = Depends(get_current_user)):
        conn = get_db()
        cur = conn.cursor()
        cur.execute("SELECT * FROM generation_jobs WHERE id = ?", (job_id,))
        row = cur.fetchone()
        conn.close()
        if not row:
            raise HTTPException(status_code=404, detail="Generation job not found.")
        d = dict(row)
        d["diagnostics"] = json.loads(d.pop("diagnostics_json") or "{}")
        return d

    # ------------------------------------------------------------------
    # 8. TIMETABLE VERSIONS, MANUAL EDITING, VALIDATION & LIFECYCLE
    # ------------------------------------------------------------------
    @router.get("/timetables")
    def list_timetables(current_user: Dict[str, Any] = Depends(get_current_user)):
        conn = get_db()
        cur = conn.cursor()
        cur.execute("""
            SELECT tv.*,
                   (SELECT COUNT(*) FROM timetable_entries te WHERE te.version_id = tv.id) AS entry_count,
                   (SELECT COUNT(*) FROM conflicts c WHERE c.version_id = tv.id AND c.resolved = 0) AS conflict_count
            FROM timetable_versions tv
            ORDER BY tv.version_number DESC
        """)
        rows = []
        for r in cur.fetchall():
            d = dict(r)
            try:
                d["summary"] = json.loads(d.pop("summary_json") or "{}")
            except Exception:
                d["summary"] = {}
            rows.append(d)
        conn.close()
        return rows

    @router.get("/timetables/{version_id}")
    def get_timetable_version(version_id: int, current_user: Dict[str, Any] = Depends(get_current_user)):
        conn = get_db()
        cur = conn.cursor()
        cur.execute("SELECT * FROM timetable_versions WHERE id = ?", (version_id,))
        v_row = cur.fetchone()
        if not v_row:
            conn.close()
            raise HTTPException(status_code=404, detail="Timetable version not found.")
        version = dict(v_row)
        version["summary"] = json.loads(version.pop("summary_json") or "{}")

        cur.execute("""
            SELECT s.name, COALESCE(d.name, s.branch, '') AS department_name, COALESCE(sem.name, s.year, '') AS semester_name
            FROM sections s
            LEFT JOIN departments d ON s.department_id = d.id
            LEFT JOIN semesters sem ON s.semester_id = sem.id
        """)
        sec_meta = {r["name"].strip().lower(): dict(r) for r in cur.fetchall()}

        cur.execute("SELECT * FROM timetable_entries WHERE version_id = ? ORDER BY day, period_index, section_name", (version_id,))
        entries = []
        for r in cur.fetchall():
            e = dict(r)
            meta = sec_meta.get((e.get("section_name") or "").strip().lower(), {})
            if not e.get("department_name"):
                e["department_name"] = meta.get("department_name", "")
            e["semester_name"] = meta.get("semester_name", "")
            entries.append(e)

        cur.execute("SELECT * FROM conflicts WHERE version_id = ? ORDER BY id ASC", (version_id,))
        conflicts = [dict(r) for r in cur.fetchall()]

        cur.execute("SELECT time, type, order_index FROM timeslots ORDER BY order_index ASC, time ASC")
        timeslots = [dict(r) for r in cur.fetchall()]

        cfg = get_active_config(conn, 1)
        conn.close()
        return {
            "version": version,
            "entries": entries,
            "conflicts": conflicts,
            "timeslots": timeslots,
            "working_days": version["summary"].get("working_days") or cfg.get("working_days"),
        }

    @router.post("/timetables/{version_id}/validate")
    def validate_timetable_version(version_id: int, current_user: Dict[str, Any] = Depends(get_current_user)):
        conn = get_db()
        cur = conn.cursor()
        cur.execute("SELECT * FROM timetable_versions WHERE id = ?", (version_id,))
        v_row = cur.fetchone()
        if not v_row:
            conn.close()
            raise HTTPException(status_code=404, detail="Timetable version not found.")

        cur.execute("SELECT * FROM timetable_entries WHERE version_id = ?", (version_id,))
        entries = [dict(r) for r in cur.fetchall()]
        cfg = get_active_config(conn, 1)
        target_secs = sorted({e["section_name"] for e in entries})
        res = validate_timetable_entries(conn, entries, cfg, check_missing_sessions=True, target_sections=target_secs)

        cur.execute("DELETE FROM conflicts WHERE version_id = ?", (version_id,))
        for cf in res["conflicts"]:
            cur.execute(
                """INSERT INTO conflicts (version_id, severity, conflict_type, description, suggestion, day, slot_time, entity_ref)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (version_id, cf["severity"], cf["conflict_type"], cf["description"], cf["suggestion"], cf["day"], cf["slot_time"], cf["entity_ref"]),
            )
        if res["valid"] and v_row["status"] == "DRAFT":
            cur.execute("UPDATE timetable_versions SET status = 'VALIDATED' WHERE id = ?", (version_id,))
        elif not res["valid"] and v_row["status"] in ("VALIDATED", "APPROVED"):
            cur.execute("UPDATE timetable_versions SET status = 'DRAFT' WHERE id = ?", (version_id,))
        conn.commit()
        conn.close()
        return res

    @router.put("/timetables/{version_id}/entries/{entry_id}")
    def edit_timetable_entry(version_id: int, entry_id: int, body: EntryUpdateIn, current_user: Dict[str, Any] = Depends(get_current_user)):
        """
        Manual edit with strict pre-save validation:
        Validates every hard constraint BEFORE committing; never saves an invalid entry.
        """
        conn = get_db()
        cur = conn.cursor()
        cur.execute("SELECT status FROM timetable_versions WHERE id = ?", (version_id,))
        v_row = cur.fetchone()
        if not v_row:
            conn.close()
            raise HTTPException(status_code=404, detail="Timetable version not found.")
        if v_row["status"] in ("PUBLISHED", "ARCHIVED"):
            conn.close()
            raise HTTPException(status_code=400, detail=f"Cannot modify a {v_row['status']} timetable. Clone or generate a new DRAFT version instead.")

        cur.execute("SELECT * FROM timetable_entries WHERE version_id = ?", (version_id,))
        entries = [dict(r) for r in cur.fetchall()]
        target = next((e for e in entries if e["id"] == entry_id), None)
        if not target:
            conn.close()
            raise HTTPException(status_code=404, detail="Timetable entry not found.")

        old_snapshot = dict(target)
        if body.day is not None:
            target["day"] = body.day.strip()
        if body.slot_time is not None:
            target["slot_time"] = body.slot_time.strip()
            cur.execute("SELECT order_index FROM timeslots WHERE LOWER(time) = LOWER(?)", (target["slot_time"],))
            ts_r = cur.fetchone()
            if ts_r:
                target["period_index"] = max(0, int(ts_r["order_index"]) - 1)
        if body.teacher_name is not None:
            target["teacher_name"] = body.teacher_name.strip()
        if body.room_id is not None:
            target["room_id"] = body.room_id.strip()

        cfg = get_active_config(conn, 1)
        val = validate_timetable_entries(conn, entries, cfg, check_missing_sessions=False)
        if not val["valid"]:
            conn.close()
            raise HTTPException(
                status_code=409,
                detail={
                    "message": "Edit rejected: violates hard scheduling constraints.",
                    "conflicts": val["conflicts"],
                },
            )

        cur.execute(
            """UPDATE timetable_entries SET day = ?, slot_time = ?, period_index = ?, teacher_name = ?, room_id = ?
               WHERE id = ? AND version_id = ?""",
            (target["day"], target["slot_time"], target["period_index"], target["teacher_name"], target["room_id"], entry_id, version_id),
        )
        cur.execute("UPDATE timetable_versions SET status = 'DRAFT' WHERE id = ? AND status = 'APPROVED'", (version_id,))
        conn.commit()
        conn.close()
        return {"status": "updated", "entry": target, "previous": old_snapshot}

    @router.post("/timetables/{version_id}/approve")
    def approve_timetable(version_id: int, current_user: Dict[str, Any] = Depends(get_current_user)):
        conn = get_db()
        cur = conn.cursor()
        cur.execute("SELECT * FROM timetable_versions WHERE id = ?", (version_id,))
        v_row = cur.fetchone()
        if not v_row:
            conn.close()
            raise HTTPException(status_code=404, detail="Timetable version not found.")
        if v_row["status"] == "PUBLISHED":
            conn.close()
            return {"status": "PUBLISHED", "message": "Already published."}

        # Independent validation before approval
        cur.execute("SELECT * FROM timetable_entries WHERE version_id = ?", (version_id,))
        entries = [dict(r) for r in cur.fetchall()]
        cfg = get_active_config(conn, 1)
        val = validate_timetable_entries(conn, entries, cfg, check_missing_sessions=True, target_sections=sorted({e["section_name"] for e in entries}))
        if not val["valid"]:
            conn.close()
            raise HTTPException(status_code=400, detail={"message": "Cannot approve timetable with unresolved conflicts.", "conflicts": val["conflicts"]})

        cur.execute(
            "UPDATE timetable_versions SET status = 'APPROVED', approved_by = ? WHERE id = ?",
            (current_user["username"], version_id),
        )
        conn.commit()
        conn.close()
        return {"status": "APPROVED", "approved_by": current_user["username"]}

    @router.post("/timetables/{version_id}/publish")
    def publish_timetable(version_id: int, current_user: Dict[str, Any] = Depends(get_current_user)):
        conn = get_db()
        cur = conn.cursor()
        cur.execute("SELECT * FROM timetable_versions WHERE id = ?", (version_id,))
        v_row = cur.fetchone()
        if not v_row:
            conn.close()
            raise HTTPException(status_code=404, detail="Timetable version not found.")
        if v_row["status"] != "APPROVED":
            conn.close()
            raise HTTPException(
                status_code=400,
                detail=f"Timetable must be APPROVED before publishing (current status: {v_row['status']}). Validate and approve it first.",
            )

        # Archive currently published timetable(s) and publish this one atomically
        cur.execute("UPDATE timetable_versions SET status = 'ARCHIVED' WHERE institution_id = 1 AND status = 'PUBLISHED'")
        cur.execute(
            "UPDATE timetable_versions SET status = 'PUBLISHED', published_at = CURRENT_TIMESTAMP WHERE id = ?",
            (version_id,),
        )
        conn.commit()
        conn.close()
        return {"status": "PUBLISHED", "version_id": version_id, "message": "Timetable published successfully."}

    @router.post("/timetables/{version_id}/archive")
    def archive_timetable(version_id: int, current_user: Dict[str, Any] = Depends(get_current_user)):
        conn = get_db()
        cur = conn.cursor()
        cur.execute("UPDATE timetable_versions SET status = 'ARCHIVED' WHERE id = ?", (version_id,))
        if cur.rowcount == 0:
            conn.close()
            raise HTTPException(status_code=404, detail="Timetable version not found.")
        conn.commit()
        conn.close()
        return {"status": "ARCHIVED"}

    @router.delete("/timetables/{version_id}")
    def delete_timetable_version(version_id: int, current_user: Dict[str, Any] = Depends(get_current_user)):
        conn = get_db()
        cur = conn.cursor()
        cur.execute("SELECT status FROM timetable_versions WHERE id = ?", (version_id,))
        row = cur.fetchone()
        if not row:
            conn.close()
            raise HTTPException(status_code=404, detail="Timetable version not found.")
        if row["status"] == "PUBLISHED":
            conn.close()
            raise HTTPException(status_code=400, detail="Cannot delete the currently PUBLISHED timetable. Archive it first.")
        cur.execute("DELETE FROM timetable_versions WHERE id = ?", (version_id,))
        conn.commit()
        conn.close()
        return {"status": "deleted"}

    # ------------------------------------------------------------------
    # 9. PDF & EXCEL EXPORTS + REPORTS
    # ------------------------------------------------------------------
    @router.get("/timetables/{version_id}/export/pdf")
    def export_pdf_endpoint(
        version_id: int,
        mode: str = Query(default="section", pattern="^(section|teacher|room)$"),
        filter_value: str = "",
        current_user: Dict[str, Any] = Depends(get_current_user),
    ):
        conn = get_db()
        cur = conn.cursor()
        cur.execute("SELECT * FROM timetable_versions WHERE id = ?", (version_id,))
        v_row = cur.fetchone()
        if not v_row:
            conn.close()
            raise HTTPException(status_code=404, detail="Timetable version not found.")
        cur.execute("SELECT * FROM timetable_entries WHERE version_id = ?", (version_id,))
        entries = [dict(r) for r in cur.fetchall()]
        cur.execute("SELECT time, type, order_index FROM timeslots ORDER BY order_index ASC, time ASC")
        timeslots = [dict(r) for r in cur.fetchall()]
        cur.execute("SELECT name FROM institutions WHERE id = 1")
        inst_r = cur.fetchone()
        inst_name = inst_r["name"] if inst_r else "TimeOptima College"
        cfg = get_active_config(conn, 1)
        conn.close()

        summary = json.loads(v_row["summary_json"] or "{}")
        working_days = summary.get("working_days") or cfg.get("working_days")
        pdf_bytes = export_timetable_pdf(inst_name, dict(v_row), entries, timeslots, working_days, mode=mode, filter_value=filter_value)
        fname = f"timetable_v{v_row['version_number']}_{mode}.pdf"
        return Response(
            content=pdf_bytes,
            media_type="application/pdf",
            headers={"Content-Disposition": f'attachment; filename="{fname}"'},
        )

    @router.get("/timetables/{version_id}/export/excel")
    def export_excel_endpoint(version_id: int, current_user: Dict[str, Any] = Depends(get_current_user)):
        conn = get_db()
        cur = conn.cursor()
        cur.execute("SELECT * FROM timetable_versions WHERE id = ?", (version_id,))
        v_row = cur.fetchone()
        if not v_row:
            conn.close()
            raise HTTPException(status_code=404, detail="Timetable version not found.")
        cur.execute("SELECT * FROM timetable_entries WHERE version_id = ?", (version_id,))
        entries = [dict(r) for r in cur.fetchall()]
        cur.execute("SELECT * FROM conflicts WHERE version_id = ?", (version_id,))
        conflicts = [dict(r) for r in cur.fetchall()]
        cur.execute("SELECT time, type, order_index FROM timeslots ORDER BY order_index ASC, time ASC")
        timeslots = [dict(r) for r in cur.fetchall()]
        cur.execute("SELECT name FROM institutions WHERE id = 1")
        inst_r = cur.fetchone()
        inst_name = inst_r["name"] if inst_r else "TimeOptima College"
        cfg = get_active_config(conn, 1)
        conn.close()

        summary = json.loads(v_row["summary_json"] or "{}")
        working_days = summary.get("working_days") or cfg.get("working_days")
        xlsx_bytes = export_timetable_xlsx(inst_name, dict(v_row), entries, conflicts, timeslots, working_days)
        fname = f"timetable_v{v_row['version_number']}.xlsx"
        return Response(
            content=xlsx_bytes,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f'attachment; filename="{fname}"'},
        )

    @router.get("/reports/utilization")
    def utilization_report(version_id: Optional[int] = None, current_user: Dict[str, Any] = Depends(get_current_user)):
        conn = get_db()
        cur = conn.cursor()
        if not version_id:
            cur.execute("SELECT id FROM timetable_versions ORDER BY CASE WHEN status='PUBLISHED' THEN 0 ELSE 1 END, version_number DESC LIMIT 1")
            r = cur.fetchone()
            version_id = r["id"] if r else None
        if not version_id:
            conn.close()
            return {"version_id": None, "rooms": [], "teachers": [], "departments": []}

        cur.execute("SELECT * FROM timetable_entries WHERE version_id = ?", (version_id,))
        entries = [dict(r) for r in cur.fetchall()]
        cur.execute("SELECT time, type FROM timeslots")
        teaching_cnt = max(1, len([r for r in cur.fetchall() if (r["type"] or "Teaching").lower() == "teaching"]))
        cfg = get_active_config(conn, 1)
        total_slots = teaching_cnt * max(1, len(cfg.get("working_days") or []))

        room_c = defaultdict(int)
        room_t = {}
        t_c = defaultdict(int)
        dept_c = defaultdict(int)
        for e in entries:
            room_c[e["room_id"]] += 1
            room_t[e["room_id"]] = e.get("room_type") or "Classroom"
            t_c[e["teacher_name"]] += 1
            dept_c[e.get("department_name") or "General"] += 1

        cur.execute("SELECT name, workload FROM teachers")
        t_caps = {r["name"]: int(r["workload"] or 1) for r in cur.fetchall()}
        conn.close()

        return {
            "version_id": version_id,
            "weekly_capacity_per_room": total_slots,
            "rooms": [{"room_id": k, "room_type": room_t[k], "periods": v, "utilization_pct": round((v / total_slots) * 100, 1)} for k, v in sorted(room_c.items())],
            "teachers": [{"teacher": k, "periods": v, "capacity": t_caps.get(k, 20), "load_pct": round((v / max(1, t_caps.get(k, 20))) * 100, 1)} for k, v in sorted(t_c.items())],
            "departments": [{"department": k, "periods": v} for k, v in sorted(dept_c.items())],
        }

    # ------------------------------------------------------------------
    # 10. SETTINGS (PASSWORD CHANGE)
    # ------------------------------------------------------------------
    @router.post("/settings/change-password")
    def change_password(body: ChangePasswordIn, current_user: Dict[str, Any] = Depends(get_current_user)):
        conn = get_db()
        cur = conn.cursor()
        cur.execute("SELECT password_hash, salt FROM users WHERE LOWER(username) = LOWER(?)", (current_user["username"],))
        row = cur.fetchone()
        if not row or not verify_password(body.current_password, row["salt"], row["password_hash"]):
            conn.close()
            raise HTTPException(status_code=400, detail="Current password is incorrect.")
        new_h, new_s = hash_password(body.new_password)
        cur.execute("UPDATE users SET password_hash = ?, salt = ? WHERE LOWER(username) = LOWER(?)", (new_h, new_s, current_user["username"]))
        conn.commit()
        conn.close()
        return {"status": "success", "message": "Password updated successfully."}

    return router
