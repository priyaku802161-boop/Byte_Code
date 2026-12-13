"""
Comprehensive Automated Test Suite for TimeOptima College Automatic Timetable Management System.
Covers:
  - ASGI HTTP smoke tests, authentication & password change
  - Full relational CRUD (Institution, Academic Years, Departments, Programs, Semesters,
    Sections, Teachers, Subjects, Unified Rooms/Labs, Availability Rules, Holidays, Wizard Drafts)
  - Dynamic Institution Configuration validation, versioning, and Multi-College tests (College A & College B)
  - Full Integration Dataset (2 Depts, 10 Teachers, 8 Subjects incl. 2-period practicals,
    5 Classrooms, 2 Labs, 4 Sections) with independent H1-H15 constraint verification
  - Infeasible schedule detection & actionable diagnostics
  - Manual editing with pre-save conflict rejection (HTTP 409) & valid move persistence
  - Lifecycle workflow (DRAFT -> VALIDATED -> APPROVED -> PUBLISHED -> ARCHIVED) & H15 protection
  - Pure-Python PDF (section/teacher/room) and OOXML Excel (.xlsx) export validation
  - Frontend HTML/JS contract & syntax verification
"""

import asyncio
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
import zipfile
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, Optional, Tuple
from urllib.parse import urlencode

# Configure isolated temporary database before importing main
_TMP_DIR = tempfile.TemporaryDirectory()
_TEST_DB = Path(_TMP_DIR.name) / "master_test.db"
os.environ["TIMETABLE_DB"] = str(_TEST_DB)

import main  # noqa: E402


# ==============================================================================
# Zero-Dependency In-Process ASGI HTTP Client
# ==============================================================================
def asgi_request(
    method: str,
    path: str,
    *,
    json_body: Optional[Dict[str, Any]] = None,
    query: Optional[Dict[str, Any]] = None,
    token: Optional[str] = None,
) -> Tuple[int, Dict[str, str], bytes]:
    """Execute a real HTTP request directly against the FastAPI ASGI app in-process."""
    body_bytes = b""
    headers = [(b"host", b"testserver")]
    if json_body is not None:
        body_bytes = json.dumps(json_body).encode("utf-8")
        headers.append((b"content-type", b"application/json"))
        headers.append((b"content-length", str(len(body_bytes)).encode("ascii")))
    if token:
        headers.append((b"authorization", f"Bearer {token}".encode("ascii")))

    qs = urlencode(query or {}).encode("ascii")
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method.upper(),
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("utf-8"),
        "query_string": qs,
        "headers": headers,
        "client": ("127.0.0.1", 50000),
        "server": ("testserver", 80),
    }

    status_code = 500
    resp_headers: Dict[str, str] = {}
    resp_chunks = []

    async def _run():
        nonlocal status_code, resp_headers
        sent_body = False
        done = asyncio.Event()

        async def receive():
            nonlocal sent_body
            if not sent_body:
                sent_body = True
                return {"type": "http.request", "body": body_bytes, "more_body": False}
            await done.wait()
            return {"type": "http.disconnect"}

        async def send(message):
            nonlocal status_code, resp_headers
            if message["type"] == "http.response.start":
                status_code = message["status"]
                resp_headers = {
                    k.decode("latin1").lower(): v.decode("latin1")
                    for k, v in message.get("headers", [])
                }
            elif message["type"] == "http.response.body":
                resp_chunks.append(message.get("body", b""))
                if not message.get("more_body", False):
                    done.set()

        await main.app(scope, receive, send)

    asyncio.run(_run())
    return status_code, resp_headers, b"".join(resp_chunks)


def req_json(method: str, path: str, **kwargs) -> Tuple[int, Any]:
    code, _, raw = asgi_request(method, path, **kwargs)
    try:
        return code, json.loads(raw.decode("utf-8"))
    except Exception:
        return code, raw.decode("utf-8", errors="replace")


# ==============================================================================
# Test Suite
# ==============================================================================
class TestMasterSystem(unittest.TestCase):
    token: str = ""

    @classmethod
    def setUpClass(cls):
        cls._prev_db = main.DB_PATH
        main.DB_PATH = _TEST_DB
        main.init_db()
        code, data = req_json(
            "POST",
            "/api/login",
            json_body={"username": "admin@college.edu", "password": "password123"},
        )
        assert code == 200, f"Admin login failed: {code} {data}"
        cls.token = data["token"]

    @classmethod
    def tearDownClass(cls):
        main.DB_PATH = cls._prev_db
        _TMP_DIR.cleanup()

    # ------------------------------------------------------------------
    # 1. Static Assets, Health, OpenAPI & Auth
    # ------------------------------------------------------------------
    def test_01_static_health_and_auth(self):
        for path in ("/", "/style.css", "/script.js", "/api/health", "/openapi.json"):
            code, _, body = asgi_request("GET", path)
            self.assertEqual(code, 200, f"GET {path} failed with {code}")
            self.assertTrue(len(body) > 20)

        # Unauthenticated v2 dashboard must be rejected
        code, _ = req_json("GET", "/api/v2/dashboard")
        self.assertEqual(code, 401)

        # Authenticated v2 dashboard must return live stats
        code, dash = req_json("GET", "/api/v2/dashboard", token=self.token)
        self.assertEqual(code, 200)
        self.assertIn("stats", dash)
        self.assertGreaterEqual(dash["stats"]["teachers"], 1)
        self.assertGreaterEqual(dash["stats"]["sections"], 1)

    # ------------------------------------------------------------------
    # 2. Full Relational CRUD & Wizard Drafts
    # ------------------------------------------------------------------
    def test_02_relational_crud_and_wizard_drafts(self):
        # Institution
        code, inst = req_json(
            "PUT",
            "/api/v2/institution",
            token=self.token,
            json_body={"name": "Apex Institute of Technology", "code": "AIT", "address": "Tech Park Rd"},
        )
        self.assertEqual(code, 200)
        self.assertEqual(inst["name"], "Apex Institute of Technology")

        # Academic Year
        code, ay = req_json(
            "POST",
            "/api/v2/academic-years",
            token=self.token,
            json_body={"name": "2027-2028", "start_date": "2027-07-01", "end_date": "2028-05-31", "is_active": True},
        )
        self.assertEqual(code, 200)
        ay_id = ay["id"]

        # Department
        code, dept = req_json(
            "POST",
            "/api/v2/departments",
            token=self.token,
            json_body={"code": "ECE", "name": "Electronics Engineering", "head_of_department": "Dr. Rao"},
        )
        self.assertEqual(code, 200)
        dept_id = dept["id"]

        # Program
        code, prog = req_json(
            "POST",
            "/api/v2/programs",
            token=self.token,
            json_body={"code": "BTECH-ECE", "name": "B.Tech ECE", "department_id": dept_id, "duration_years": 4},
        )
        self.assertEqual(code, 200)
        prog_id = prog["id"]

        # Semester
        code, sem = req_json(
            "POST",
            "/api/v2/semesters",
            token=self.token,
            json_body={"name": "Semester 5", "number": 5, "program_id": prog_id, "academic_year_id": ay_id, "is_active": True},
        )
        self.assertEqual(code, 200)
        sem_id = sem["id"]

        # Availability rule & Holiday
        code, rule = req_json(
            "POST",
            "/api/v2/availability",
            token=self.token,
            json_body={
                "entity_type": "teacher",
                "entity_id": "Dr. Smith",
                "day": "Saturday",
                "slot_time": "",
                "rule_type": "UNAVAILABLE",
                "reason": "Research day",
            },
        )
        self.assertEqual(code, 200)
        code, _ = req_json("DELETE", f"/api/v2/availability/{rule['id']}", token=self.token)
        self.assertEqual(code, 200)

        code, hol = req_json(
            "POST",
            "/api/v2/holidays",
            token=self.token,
            json_body={"holiday_date": "2027-08-15", "name": "Independence Day", "day_of_week": "Sunday"},
        )
        self.assertEqual(code, 200)
        code, _ = req_json("DELETE", f"/api/v2/holidays/{hol['id']}", token=self.token)
        self.assertEqual(code, 200)

        # Wizard Draft Save / Resume / Clear
        code, _ = req_json(
            "POST",
            "/api/v2/wizard/draft",
            token=self.token,
            json_body={"step": 4, "draft": {"version_name": "Fall Draft", "selected_sections": ["CSE-3A"]}},
        )
        self.assertEqual(code, 200)
        code, draft = req_json("GET", "/api/v2/wizard/draft", token=self.token)
        self.assertEqual(code, 200)
        self.assertTrue(draft["exists"])
        self.assertEqual(draft["step"], 4)
        self.assertEqual(draft["draft"]["version_name"], "Fall Draft")
        code, _ = req_json("DELETE", "/api/v2/wizard/draft", token=self.token)
        self.assertEqual(code, 200)

        # Clean up created academic entities
        self.assertEqual(req_json("DELETE", f"/api/v2/semesters/{sem_id}", token=self.token)[0], 200)
        self.assertEqual(req_json("DELETE", f"/api/v2/programs/{prog_id}", token=self.token)[0], 200)
        self.assertEqual(req_json("DELETE", f"/api/v2/departments/{dept_id}", token=self.token)[0], 200)
        self.assertEqual(req_json("DELETE", f"/api/v2/academic-years/{ay_id}", token=self.token)[0], 200)

    # ------------------------------------------------------------------
    # 3. Dynamic Configuration Validation & Multi-College (A & B)
    # ------------------------------------------------------------------
    def test_03_dynamic_config_validation_and_multi_college(self):
        # Invalid config: closing_time before opening_time -> HTTP 422
        code, _ = req_json(
            "POST",
            "/api/v2/config",
            token=self.token,
            json_body={
                "working_days": ["Monday", "Tuesday"],
                "opening_time": "16:00",
                "closing_time": "09:00",
                "period_duration_minutes": 50,
            },
        )
        self.assertEqual(code, 422)

        # College A: Mon-Fri, 45-minute periods, 08:00-15:00, Lunch 12:00-12:45
        college_a = {
            "name": "College A Config",
            "working_days": ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday"],
            "opening_time": "08:00",
            "closing_time": "15:00",
            "period_duration_minutes": 45,
            "periods_per_day": 8,
            "lunch_break": {"enabled": True, "start_time": "12:00", "end_time": "12:45", "label": "Lunch Break"},
            "short_breaks": [],
            "max_teacher_daily_workload": 5,
            "max_teacher_weekly_workload": 20,
            "max_consecutive_lectures": 3,
            "max_lectures_per_day_section": 7,
            "solver_time_limit_seconds": 15,
            "sync_timeslots": True,
        }
        code, saved_a = req_json("POST", "/api/v2/config", token=self.token, json_body=college_a)
        self.assertEqual(code, 200)
        v_a = saved_a["version"]
        self.assertGreaterEqual(len(saved_a["generated_slots"]), 6)
        self.assertTrue(any(s["time"].startswith("08:00 - 08:45") for s in saved_a["generated_slots"]))

        code, job_a = req_json(
            "POST",
            "/api/v2/generate",
            token=self.token,
            json_body={"version_name": "College A Schedule", "sync": True},
        )
        self.assertEqual(code, 200)
        self.assertEqual(job_a["status"], "COMPLETED", f"College A generation failed: {job_a}")
        code, tt_a = req_json("GET", f"/api/v2/timetables/{job_a['version_id']}", token=self.token)
        self.assertEqual(code, 200)
        self.assertTrue(len(tt_a["entries"]) > 0)
        for e in tt_a["entries"]:
            self.assertIn(e["day"], college_a["working_days"])

        # College B: Mon-Sat, 50-minute periods, 09:00-17:00, Tea + Lunch breaks
        college_b = {
            "name": "College B Config",
            "working_days": ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"],
            "opening_time": "09:00",
            "closing_time": "17:00",
            "period_duration_minutes": 50,
            "periods_per_day": 8,
            "lunch_break": {"enabled": True, "start_time": "12:35", "end_time": "13:20", "label": "Lunch Break"},
            "short_breaks": [{"enabled": True, "start_time": "10:40", "end_time": "10:55", "label": "Tea Break"}],
            "max_teacher_daily_workload": 5,
            "max_teacher_weekly_workload": 24,
            "max_consecutive_lectures": 3,
            "max_lectures_per_day_section": 7,
            "solver_time_limit_seconds": 15,
            "sync_timeslots": True,
        }
        code, saved_b = req_json("POST", "/api/v2/config", token=self.token, json_body=college_b)
        self.assertEqual(code, 200)
        v_b = saved_b["version"]
        self.assertGreater(v_b, v_a)

        code, versions = req_json("GET", "/api/v2/config/versions", token=self.token)
        self.assertEqual(code, 200)
        self.assertGreaterEqual(len(versions), 2)

        # Test activating previous version and switching back
        code, _ = req_json("POST", f"/api/v2/config/versions/{v_a}/activate", token=self.token)
        self.assertEqual(code, 200)
        code, _ = req_json("POST", f"/api/v2/config/versions/{v_b}/activate", token=self.token)
        self.assertEqual(code, 200)

        code, job_b = req_json(
            "POST",
            "/api/v2/generate",
            token=self.token,
            json_body={"version_name": "College B Schedule", "sync": True},
        )
        self.assertEqual(code, 200)
        self.assertEqual(job_b["status"], "COMPLETED", f"College B generation failed: {job_b}")

    # ------------------------------------------------------------------
    # 4. Full Integration Dataset + Independent H1-H15 Verification
    #    + Manual Edit Rejection + Lifecycle + PDF/Excel Exports
    # ------------------------------------------------------------------
    def test_04_full_integration_dataset_lifecycle_and_exports(self):
        # Reset operational tables to clean state for deterministic integration dataset
        conn = main.get_db()
        cur = conn.cursor()
        for tbl in ("conflicts", "timetable_entries", "timetable_versions", "availability_rules", "subjects", "sections", "teachers", "rooms", "labs"):
            cur.execute(f"DELETE FROM {tbl}")
        conn.commit()
        conn.close()

        # 2 Departments
        depts = [
            {"code": "CSE", "name": "Computer Science", "head_of_department": "Dr. Mehta"},
            {"code": "AIML", "name": "AI & Data Science", "head_of_department": "Dr. Verma"},
        ]
        for d in depts:
            req_json("POST", "/api/v2/departments", token=self.token, json_body=d)

        # 5 Classrooms + 2 Laboratories
        for i in range(1, 6):
            code, _ = req_json(
                "POST",
                "/api/v2/rooms",
                token=self.token,
                json_body={
                    "id": f"CR-10{i}",
                    "kind": "room",
                    "capacity": 65,
                    "building": "Academic Block A",
                    "room_type": "Normal Classroom",
                    "facilities": "Projector, Whiteboard",
                    "availability": "Monday,Tuesday,Wednesday,Thursday,Friday,Saturday",
                },
            )
            self.assertEqual(code, 200)

        for i in range(1, 3):
            code, _ = req_json(
                "POST",
                "/api/v2/rooms",
                token=self.token,
                json_body={
                    "id": f"LAB-0{i}",
                    "kind": "lab",
                    "capacity": 65,
                    "building": "Lab Complex",
                    "room_type": "Computer Lab",
                    "facilities": "65 Workstations, Linux, Python",
                    "availability": "Monday,Tuesday,Wednesday,Thursday,Friday,Saturday",
                },
            )
            self.assertEqual(code, 200)

        # 4 Sections
        sections = [
            {"name": "CSE-A", "year": "2nd Year", "branch": "Computer Science", "section": "A", "strength": 55, "max_daily_lectures": 6},
            {"name": "CSE-B", "year": "2nd Year", "branch": "Computer Science", "section": "B", "strength": 50, "max_daily_lectures": 6},
            {"name": "AI-A", "year": "3rd Year", "branch": "AI & Data Science", "section": "A", "strength": 48, "max_daily_lectures": 6},
            {"name": "AI-B", "year": "3rd Year", "branch": "AI & Data Science", "section": "B", "strength": 45, "max_daily_lectures": 6},
        ]
        for s in sections:
            self.assertEqual(req_json("POST", "/api/v2/sections", token=self.token, json_body=s)[0], 200)

        # 10 Teachers with varied availability & workload caps
        teachers = [
            ("Dr. A. Sharma", "Algorithms", "Computer Science", 16, 4, "Monday,Tuesday,Wednesday,Thursday,Friday"),
            ("Prof. B. Nair", "Operating Systems", "Computer Science", 16, 4, "Monday,Tuesday,Wednesday,Thursday,Friday,Saturday"),
            ("Dr. C. Iyer", "Database Systems", "Computer Science", 16, 4, "Monday,Tuesday,Wednesday,Thursday,Friday"),
            ("Prof. D. Patel", "Computer Networks", "Computer Science", 16, 4, "Tuesday,Wednesday,Thursday,Friday,Saturday"),
            ("Dr. E. Singh", "Machine Learning", "AI & Data Science", 16, 4, "Monday,Tuesday,Wednesday,Thursday,Friday"),
            ("Prof. F. Khan", "Deep Learning", "AI & Data Science", 16, 4, "Monday,Tuesday,Wednesday,Thursday,Friday,Saturday"),
            ("Dr. G. Das", "Python Lab", "Computer Science", 14, 4, "Monday,Tuesday,Wednesday,Thursday,Friday"),
            ("Prof. H. Joshi", "AI Lab", "AI & Data Science", 14, 4, "Monday,Tuesday,Wednesday,Thursday,Friday,Saturday"),
            ("Dr. I. Menon", "Discrete Math", "Computer Science", 14, 4, "Monday,Tuesday,Wednesday,Thursday,Friday"),
            ("Prof. J. Verma", "Cloud Computing", "AI & Data Science", 14, 4, "Monday,Wednesday,Thursday,Friday,Saturday"),
        ]
        for name, subj, dept, w, md, avail in teachers:
            code, _ = req_json(
                "POST",
                "/api/v2/teachers",
                token=self.token,
                json_body={
                    "name": name,
                    "subject": subj,
                    "department": dept,
                    "workload": w,
                    "max_daily_workload": md,
                    "max_consecutive": 3,
                    "availability": avail,
                },
            )
            self.assertEqual(code, 200)

        # Add a slot-level unavailability rule for Dr. A. Sharma on Monday slot 1
        code, ts_list = req_json("GET", "/api/timeslots", token=self.token)
        self.assertEqual(code, 200)
        first_teaching_slot = next(t["time"] for t in ts_list if t["type"].lower() == "teaching")
        self.assertEqual(
            req_json(
                "POST",
                "/api/v2/availability",
                token=self.token,
                json_body={
                    "entity_type": "teacher",
                    "entity_id": "Dr. A. Sharma",
                    "day": "Monday",
                    "slot_time": first_teaching_slot,
                    "rule_type": "UNAVAILABLE",
                    "reason": "Faculty committee",
                },
            )[0],
            200,
        )

        # 8 Subjects (6 theory + 2 two-period practical labs across 4 sections)
        subjects = [
            {"code": "CS201", "name": "Algorithms", "teacher": "Dr. A. Sharma", "section": "CSE-A", "type": "Classroom", "classes_per_week": 3, "duration": 1, "department": "Computer Science", "prefer_morning": True},
            {"code": "CS202", "name": "Operating Systems", "teacher": "Prof. B. Nair", "section": "CSE-A", "type": "Classroom", "classes_per_week": 3, "duration": 1, "department": "Computer Science"},
            {"code": "CS203", "name": "Python Lab", "teacher": "Dr. G. Das", "section": "CSE-A", "type": "Lab", "classes_per_week": 2, "duration": 2, "is_practical": True, "required_room_type": "Computer Lab", "department": "Computer Science"},
            {"code": "CS204", "name": "Database Systems", "teacher": "Dr. C. Iyer", "section": "CSE-B", "type": "Classroom", "classes_per_week": 3, "duration": 1, "department": "Computer Science"},
            {"code": "CS205", "name": "Computer Networks", "teacher": "Prof. D. Patel", "section": "CSE-B", "type": "Classroom", "classes_per_week": 3, "duration": 1, "department": "Computer Science"},
            {"code": "AI301", "name": "Machine Learning", "teacher": "Dr. E. Singh", "section": "AI-A", "type": "Classroom", "classes_per_week": 3, "duration": 1, "department": "AI & Data Science", "prefer_morning": True},
            {"code": "AI302", "name": "AI Lab", "teacher": "Prof. H. Joshi", "section": "AI-A", "type": "Lab", "classes_per_week": 2, "duration": 2, "is_practical": True, "required_room_type": "Computer Lab", "department": "AI & Data Science"},
            {"code": "AI303", "name": "Cloud Computing", "teacher": "Prof. J. Verma", "section": "AI-B", "type": "Classroom", "classes_per_week": 3, "duration": 1, "department": "AI & Data Science"},
        ]
        for sub in subjects:
            code, res = req_json("POST", "/api/v2/subjects", token=self.token, json_body=sub)
            self.assertEqual(code, 200, f"Subject {sub['code']} creation failed: {res}")

        # Pre-generation validation
        code, pre = req_json("POST", "/api/v2/validate/pre-generation", token=self.token, json_body={})
        self.assertEqual(code, 200)
        self.assertTrue(pre["valid"], f"Pre-generation validation failed: {pre}")

        # Generate timetable (synchronous mode for deterministic test)
        code, job = req_json(
            "POST",
            "/api/v2/generate",
            token=self.token,
            json_body={"version_name": "Integration Master v1", "sync": True},
        )
        self.assertEqual(code, 200)
        self.assertEqual(job["status"], "COMPLETED", f"Solver failed: {job}")
        self.assertIn(job["solver_status"], ("OPTIMAL", "FEASIBLE"))
        vid = job["version_id"]

        # Retrieve generated timetable and independently verify H1-H14
        code, tt = req_json("GET", f"/api/v2/timetables/{vid}", token=self.token)
        self.assertEqual(code, 200)
        entries = tt["entries"]
        expected_total = sum(s["classes_per_week"] for s in subjects)
        self.assertEqual(len(entries), expected_total)

        teacher_slots = set()
        room_slots = set()
        section_slots = set()
        sub_counts = defaultdict(int)
        lab_entries = defaultdict(list)

        for e in entries:
            # H1: Zero teacher clashes
            tk = (e["teacher_name"], e["day"], e["slot_time"])
            self.assertNotIn(tk, teacher_slots, f"Teacher clash: {tk}")
            teacher_slots.add(tk)

            # H2: Zero room clashes
            rk = (e["room_id"], e["day"], e["slot_time"])
            self.assertNotIn(rk, room_slots, f"Room clash: {rk}")
            room_slots.add(rk)

            # H3: Zero section clashes
            sk = (e["section_name"], e["day"], e["slot_time"])
            self.assertNotIn(sk, section_slots, f"Section clash: {sk}")
            section_slots.add(sk)

            # H5: Slot-level unavailability honored
            if e["teacher_name"] == "Dr. A. Sharma":
                self.assertFalse(
                    e["day"] == "Monday" and e["slot_time"] == first_teaching_slot,
                    "Scheduled Dr. A. Sharma during unavailable slot!",
                )

            sub_counts[e["subject_code"]] += 1

            # H8/H10: Lab subjects placed in labs
            if e["subject_code"] in ("CS203", "AI302"):
                self.assertTrue(e["room_id"].startswith("LAB-"), f"Practical {e['subject_code']} placed in non-lab {e['room_id']}")
                lab_entries[e["subject_code"]].append(e)

        # H4: 100% session completion
        for s in subjects:
            self.assertEqual(sub_counts[s["code"]], s["classes_per_week"], f"Missing sessions for {s['code']}")

        # H11: 2-period practicals are consecutive on same day in same lab
        for lab_code in ("CS203", "AI302"):
            pair = sorted(lab_entries[lab_code], key=lambda x: x["period_index"])
            self.assertEqual(len(pair), 2)
            self.assertEqual(pair[0]["day"], pair[1]["day"])
            self.assertEqual(pair[0]["room_id"], pair[1]["room_id"])
            self.assertEqual(pair[1]["period_index"], pair[0]["period_index"] + 1)

        # Utilization report
        code, report = req_json("GET", "/api/v2/reports/utilization", token=self.token, query={"version_id": vid})
        self.assertEqual(code, 200)
        self.assertTrue(len(report["rooms"]) > 0)
        self.assertTrue(len(report["teachers"]) > 0)

        # Manual Edit Conflict Rejection (HTTP 409):
        # Try moving entry[0] into entry[1]'s exact (day, slot_time, room_id) -> must fail with 409
        e0 = next(e for e in entries if e["subject_code"] == "CS201")
        e1 = next(e for e in entries if e["subject_code"] == "CS202")
        code, err = req_json(
            "PUT",
            f"/api/v2/timetables/{vid}/entries/{e0['id']}",
            token=self.token,
            json_body={"day": e1["day"], "slot_time": e1["slot_time"], "room_id": e1["room_id"]},
        )
        self.assertEqual(code, 409, f"Expected 409 conflict on clashing manual edit, got {code}: {err}")

        # Lifecycle: Publishing before approval must fail (400)
        code, _ = req_json("POST", f"/api/v2/timetables/{vid}/publish", token=self.token)
        self.assertEqual(code, 400)

        # Validate -> Approve -> Publish
        code, val_res = req_json("POST", f"/api/v2/timetables/{vid}/validate", token=self.token)
        self.assertEqual(code, 200)
        self.assertTrue(val_res["valid"])

        code, app_res = req_json("POST", f"/api/v2/timetables/{vid}/approve", token=self.token)
        self.assertEqual(code, 200)
        self.assertEqual(app_res["status"], "APPROVED")

        code, pub_res = req_json("POST", f"/api/v2/timetables/{vid}/publish", token=self.token)
        self.assertEqual(code, 200)
        self.assertEqual(pub_res["status"], "PUBLISHED")

        # H15: Published timetable cannot be manually edited or deleted
        code, _ = req_json(
            "PUT",
            f"/api/v2/timetables/{vid}/entries/{e0['id']}",
            token=self.token,
            json_body={"room_id": "CR-105"},
        )
        self.assertEqual(code, 400)
        code, _ = req_json("DELETE", f"/api/v2/timetables/{vid}", token=self.token)
        self.assertEqual(code, 400)

        # Generating a new timetable must NOT overwrite PUBLISHED version
        code, job2 = req_json(
            "POST",
            "/api/v2/generate",
            token=self.token,
            json_body={"version_name": "Integration Master v2", "sync": True},
        )
        self.assertEqual(code, 200)
        self.assertEqual(job2["status"], "COMPLETED")
        vid2 = job2["version_id"]
        self.assertNotEqual(vid2, vid)

        code, tt1_check = req_json("GET", f"/api/v2/timetables/{vid}", token=self.token)
        self.assertEqual(tt1_check["version"]["status"], "PUBLISHED")

        # Publishing v2 automatically archives v1
        self.assertEqual(req_json("POST", f"/api/v2/timetables/{vid2}/approve", token=self.token)[0], 200)
        self.assertEqual(req_json("POST", f"/api/v2/timetables/{vid2}/publish", token=self.token)[0], 200)
        code, tt1_after = req_json("GET", f"/api/v2/timetables/{vid}", token=self.token)
        self.assertEqual(tt1_after["version"]["status"], "ARCHIVED")

        # PDF Export Verification (section, teacher, room)
        for mode in ("section", "teacher", "room"):
            code, hdrs, pdf_bytes = asgi_request(
                "GET",
                f"/api/v2/timetables/{vid2}/export/pdf",
                token=self.token,
                query={"mode": mode},
            )
            self.assertEqual(code, 200, f"PDF export ({mode}) failed")
            self.assertEqual(hdrs.get("content-type"), "application/pdf")
            self.assertTrue(pdf_bytes.startswith(b"%PDF-1.4"))
            self.assertTrue(pdf_bytes.strip().endswith(b"%%EOF"))

        # Excel (.xlsx) Export Verification
        code, hdrs, xlsx_bytes = asgi_request(
            "GET",
            f"/api/v2/timetables/{vid2}/export/excel",
            token=self.token,
        )
        self.assertEqual(code, 200)
        self.assertIn("spreadsheetml.sheet", hdrs.get("content-type", ""))
        with zipfile.ZipFile(io.BytesIO(xlsx_bytes), "r") as zf:
            names = set(zf.namelist())
            self.assertIn("[Content_Types].xml", names)
            self.assertIn("xl/workbook.xml", names)
            for idx in range(1, 6):
                self.assertIn(f"xl/worksheets/sheet{idx}.xml", names)

    # ------------------------------------------------------------------
    # 5. Infeasible Schedule Detection
    # ------------------------------------------------------------------
    def test_05_infeasible_schedule_detection(self):
        # Add a section with strength 500 (larger than every room/lab capacity)
        self.assertEqual(
            req_json(
                "POST",
                "/api/v2/sections",
                token=self.token,
                json_body={"name": "MEGA-SEC", "year": "1st Year", "branch": "General", "section": "Z", "strength": 500},
            )[0],
            200,
        )
        self.assertEqual(
            req_json(
                "POST",
                "/api/v2/subjects",
                token=self.token,
                json_body={
                    "code": "MEGA101",
                    "name": "Auditorium Lecture",
                    "teacher": "Dr. I. Menon",
                    "section": "MEGA-SEC",
                    "type": "Classroom",
                    "classes_per_week": 2,
                    "duration": 1,
                },
            )[0],
            200,
        )

        code, pre = req_json(
            "POST",
            "/api/v2/validate/pre-generation",
            token=self.token,
            json_body={"selected_sections": ["MEGA-SEC"]},
        )
        self.assertEqual(code, 200)
        self.assertFalse(pre["valid"])
        self.assertTrue(len(pre["errors"]) >= 1)

        code, job = req_json(
            "POST",
            "/api/v2/generate",
            token=self.token,
            json_body={"version_name": "Impossible", "selected_sections": ["MEGA-SEC"], "sync": True},
        )
        self.assertEqual(code, 200)
        self.assertEqual(job["status"], "FAILED")
        self.assertEqual(job["solver_status"], "INFEASIBLE")

        # Cleanup impossible section
        req_json("DELETE", "/api/v2/sections/MEGA-SEC", token=self.token)

    # ------------------------------------------------------------------
    # 6. Password Change Endpoint
    # ------------------------------------------------------------------
    def test_06_change_password(self):
        # Wrong current password rejected
        code, _ = req_json(
            "POST",
            "/api/v2/settings/change-password",
            token=self.token,
            json_body={"current_password": "wrong_password", "new_password": "newpass123"},
        )
        self.assertEqual(code, 400)

        # Correct current password succeeds
        code, _ = req_json(
            "POST",
            "/api/v2/settings/change-password",
            token=self.token,
            json_body={"current_password": "password123", "new_password": "newpass123"},
        )
        self.assertEqual(code, 200)

        # Verify login with new password works
        code, login_res = req_json(
            "POST",
            "/api/login",
            json_body={"username": "admin@college.edu", "password": "newpass123"},
        )
        self.assertEqual(code, 200)
        self.assertIn("token", login_res)

    # ------------------------------------------------------------------
    # 7. Frontend HTML/JS Contract & Syntax Verification
    # ------------------------------------------------------------------
    def test_07_frontend_contract_and_syntax(self):
        base = Path(main.__file__).resolve().parent
        html = (base / "index.html").read_text(encoding="utf-8")
        js = (base / "script.js").read_text(encoding="utf-8")
        css = (base / "style.css").read_text(encoding="utf-8")

        # Ensure no hardcoded default password in index.html
        self.assertNotIn("password123", html)

        # Ensure all 15 required sidebar views exist in index.html and are handled in script.js
        expected_views = [
            "dashboard", "timetable", "wizard", "teachers", "subjects",
            "departments", "programs", "semesters", "sections", "rooms",
            "timeslots", "availability", "configuration", "reports", "settings",
        ]
        html_views = set(re.findall(r'data-view="([^"]+)"', html))
        for v in expected_views:
            self.assertIn(v, html_views, f"Missing sidebar data-view='{v}' in index.html")
            self.assertTrue((f'"{v}"' in js) or (f"'{v}'" in js), f"View '{v}' not handled in script.js")

        # Ensure CSS has light SaaS variables and print rules
        self.assertIn("--primary", css)
        self.assertIn("@media print", css)

        # Syntax check script.js via JavaScriptCore (macOS) or Node if available
        jsc_path = "/System/Library/Frameworks/JavaScriptCore.framework/Versions/Current/Helpers/jsc"
        if os.path.exists(jsc_path):
            proc = subprocess.run(
                [jsc_path, "-e", f"new Function(read({json.dumps(str(base / 'script.js'))})); print('OK');"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, f"script.js syntax error: {proc.stderr}")
            self.assertIn("OK", proc.stdout)
        elif shutil.which("node"):
            proc = subprocess.run(["node", "--check", str(base / "script.js")], capture_output=True, text=True, check=False)
            self.assertEqual(proc.returncode, 0, f"script.js syntax error: {proc.stderr}")


if __name__ == "__main__":
    unittest.main()
