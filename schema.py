"""
TimeOptima - Normalized Relational Schema & Safe Migrations.
Preserves all existing SQLite data while adding institutional hierarchy,
dynamic configuration versioning, granular availability, timetable lifecycle,
background generation jobs, and conflict tracking tables.
"""

import json
import sqlite3
from typing import Callable, Dict, Any

DEFAULT_CONFIG: Dict[str, Any] = {
    "institution_name": "TimeOptima College of Engineering",
    "academic_year": "2026-2027",
    "working_days": ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"],
    "opening_time": "09:00",
    "closing_time": "17:00",
    "period_duration_minutes": 60,
    "periods_per_day": 7,
    "lunch_break": {"enabled": True, "start_time": "12:00", "end_time": "13:00", "label": "Lunch Break"},
    "short_breaks": [],
    "practical_duration_periods": 2,
    "max_lectures_per_day_section": 7,
    "max_teacher_daily_workload": 5,
    "max_teacher_weekly_workload": 24,
    "max_consecutive_lectures": 3,
    "solver_time_limit_seconds": 15,
    "soft_constraints": {
        "minimize_student_gaps": {"enabled": True, "weight": 4},
        "minimize_teacher_idle": {"enabled": True, "weight": 3},
        "distribute_subjects_across_week": {"enabled": True, "weight": 4},
        "balance_teacher_workload": {"enabled": True, "weight": 3},
        "avoid_excessive_consecutive": {"enabled": True, "weight": 3},
        "respect_preferred_teacher_slots": {"enabled": True, "weight": 3},
        "prefer_morning_selected_subjects": {"enabled": True, "weight": 3},
        "avoid_repeated_same_subject_day": {"enabled": True, "weight": 4},
        "minimize_room_changes": {"enabled": True, "weight": 2},
        "distribute_practicals": {"enabled": True, "weight": 3},
    },
    "holidays": [],
}


def _add_column_if_missing(cursor: sqlite3.Cursor, table: str, column: str, definition: str) -> None:
    cursor.execute(f"PRAGMA table_info({table})")
    cols = {r[1] for r in cursor.fetchall()}
    if column not in cols:
        cursor.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def run_migrations(get_db: Callable[[], sqlite3.Connection]) -> None:
    """Safely migrates an existing or fresh SQLite database without losing data."""
    conn = get_db()
    cursor = conn.cursor()

    # 1. Core institutional hierarchy tables
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS institutions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL UNIQUE,
        code TEXT NOT NULL UNIQUE,
        address TEXT DEFAULT '',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )""")

    cursor.execute("""
    CREATE TABLE IF NOT EXISTS academic_years (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        institution_id INTEGER NOT NULL DEFAULT 1,
        name TEXT NOT NULL,
        start_date TEXT DEFAULT '',
        end_date TEXT DEFAULT '',
        is_active INTEGER NOT NULL DEFAULT 1,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(institution_id, name),
        FOREIGN KEY (institution_id) REFERENCES institutions(id) ON DELETE CASCADE
    )""")

    cursor.execute("""
    CREATE TABLE IF NOT EXISTS departments (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        institution_id INTEGER NOT NULL DEFAULT 1,
        code TEXT NOT NULL,
        name TEXT NOT NULL,
        head_of_department TEXT DEFAULT '',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(institution_id, code),
        UNIQUE(institution_id, name),
        FOREIGN KEY (institution_id) REFERENCES institutions(id) ON DELETE CASCADE
    )""")

    cursor.execute("""
    CREATE TABLE IF NOT EXISTS programs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        institution_id INTEGER NOT NULL DEFAULT 1,
        department_id INTEGER,
        code TEXT NOT NULL,
        name TEXT NOT NULL,
        duration_years INTEGER NOT NULL DEFAULT 4,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(institution_id, code),
        FOREIGN KEY (institution_id) REFERENCES institutions(id) ON DELETE CASCADE,
        FOREIGN KEY (department_id) REFERENCES departments(id) ON DELETE SET NULL
    )""")

    cursor.execute("""
    CREATE TABLE IF NOT EXISTS semesters (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        institution_id INTEGER NOT NULL DEFAULT 1,
        program_id INTEGER,
        academic_year_id INTEGER,
        number INTEGER NOT NULL DEFAULT 1,
        name TEXT NOT NULL,
        is_active INTEGER NOT NULL DEFAULT 1,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(institution_id, program_id, name),
        FOREIGN KEY (institution_id) REFERENCES institutions(id) ON DELETE CASCADE,
        FOREIGN KEY (program_id) REFERENCES programs(id) ON DELETE SET NULL,
        FOREIGN KEY (academic_year_id) REFERENCES academic_years(id) ON DELETE SET NULL
    )""")

    # 2. Dynamic institution configuration with versioning
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS institution_configs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        institution_id INTEGER NOT NULL DEFAULT 1,
        version INTEGER NOT NULL DEFAULT 1,
        name TEXT NOT NULL DEFAULT 'Default Configuration',
        is_active INTEGER NOT NULL DEFAULT 1,
        config_json TEXT NOT NULL,
        created_by TEXT DEFAULT 'admin@college.edu',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(institution_id, version),
        FOREIGN KEY (institution_id) REFERENCES institutions(id) ON DELETE CASCADE
    )""")

    # 3. Granular availability rules & holidays
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS availability_rules (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        institution_id INTEGER NOT NULL DEFAULT 1,
        entity_type TEXT NOT NULL,
        entity_id TEXT NOT NULL,
        day TEXT NOT NULL,
        slot_time TEXT DEFAULT '',
        rule_type TEXT NOT NULL DEFAULT 'UNAVAILABLE',
        reason TEXT DEFAULT '',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(institution_id, entity_type, entity_id, day, slot_time, rule_type),
        FOREIGN KEY (institution_id) REFERENCES institutions(id) ON DELETE CASCADE
    )""")

    cursor.execute("""
    CREATE TABLE IF NOT EXISTS holidays (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        institution_id INTEGER NOT NULL DEFAULT 1,
        academic_year_id INTEGER,
        holiday_date TEXT NOT NULL,
        name TEXT NOT NULL,
        day_of_week TEXT DEFAULT '',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(institution_id, holiday_date),
        FOREIGN KEY (institution_id) REFERENCES institutions(id) ON DELETE CASCADE,
        FOREIGN KEY (academic_year_id) REFERENCES academic_years(id) ON DELETE SET NULL
    )""")

    # 4. Eligible teacher-subject assignments
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS teacher_subjects (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        teacher_name TEXT NOT NULL,
        subject_code TEXT NOT NULL,
        is_primary INTEGER NOT NULL DEFAULT 1,
        UNIQUE(teacher_name, subject_code)
    )""")

    # 5. Timetable versions, normalized entries, jobs, conflicts, wizard drafts
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS timetable_versions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        institution_id INTEGER NOT NULL DEFAULT 1,
        academic_year_id INTEGER,
        version_number INTEGER NOT NULL DEFAULT 1,
        name TEXT NOT NULL DEFAULT 'Generated Timetable',
        status TEXT NOT NULL DEFAULT 'DRAFT',
        solver_status TEXT DEFAULT 'OPTIMAL',
        objective_score INTEGER DEFAULT 0,
        config_version INTEGER DEFAULT 1,
        created_by TEXT DEFAULT 'admin@college.edu',
        approved_by TEXT DEFAULT '',
        published_at TIMESTAMP,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        summary_json TEXT DEFAULT '{}',
        FOREIGN KEY (institution_id) REFERENCES institutions(id) ON DELETE CASCADE,
        FOREIGN KEY (academic_year_id) REFERENCES academic_years(id) ON DELETE SET NULL
    )""")

    cursor.execute("""
    CREATE TABLE IF NOT EXISTS timetable_entries (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        version_id INTEGER NOT NULL,
        day TEXT NOT NULL,
        slot_time TEXT NOT NULL,
        period_index INTEGER NOT NULL DEFAULT 0,
        section_name TEXT NOT NULL,
        subject_code TEXT DEFAULT '',
        subject_name TEXT NOT NULL,
        teacher_name TEXT NOT NULL,
        room_id TEXT NOT NULL,
        room_type TEXT DEFAULT 'Classroom',
        session_type TEXT DEFAULT 'Classroom',
        duration INTEGER NOT NULL DEFAULT 1,
        is_practical INTEGER NOT NULL DEFAULT 0,
        elective_group TEXT DEFAULT '',
        department_name TEXT DEFAULT '',
        FOREIGN KEY (version_id) REFERENCES timetable_versions(id) ON DELETE CASCADE
    )""")

    cursor.execute("""
    CREATE TABLE IF NOT EXISTS generation_jobs (
        id TEXT PRIMARY KEY,
        institution_id INTEGER NOT NULL DEFAULT 1,
        status TEXT NOT NULL DEFAULT 'PENDING',
        progress INTEGER NOT NULL DEFAULT 0,
        message TEXT DEFAULT '',
        solver_status TEXT DEFAULT '',
        version_id INTEGER,
        config_json TEXT DEFAULT '{}',
        diagnostics_json TEXT DEFAULT '{}',
        created_by TEXT DEFAULT 'admin@college.edu',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        completed_at TIMESTAMP,
        FOREIGN KEY (institution_id) REFERENCES institutions(id) ON DELETE CASCADE,
        FOREIGN KEY (version_id) REFERENCES timetable_versions(id) ON DELETE SET NULL
    )""")

    cursor.execute("""
    CREATE TABLE IF NOT EXISTS conflicts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        version_id INTEGER NOT NULL,
        severity TEXT NOT NULL DEFAULT 'ERROR',
        conflict_type TEXT NOT NULL,
        description TEXT NOT NULL,
        suggestion TEXT DEFAULT '',
        day TEXT DEFAULT '',
        slot_time TEXT DEFAULT '',
        entity_ref TEXT DEFAULT '',
        resolved INTEGER NOT NULL DEFAULT 0,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (version_id) REFERENCES timetable_versions(id) ON DELETE CASCADE
    )""")

    cursor.execute("""
    CREATE TABLE IF NOT EXISTS wizard_drafts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT NOT NULL UNIQUE,
        step INTEGER NOT NULL DEFAULT 1,
        draft_json TEXT NOT NULL DEFAULT '{}',
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )""")

    # 6. Safe column enrichments on existing tables (zero data loss)
    _add_column_if_missing(cursor, "teachers", "max_daily_workload", "INTEGER DEFAULT 6")
    _add_column_if_missing(cursor, "teachers", "max_consecutive", "INTEGER DEFAULT 3")
    _add_column_if_missing(cursor, "teachers", "preferred_periods", "TEXT DEFAULT ''")
    _add_column_if_missing(cursor, "teachers", "unavailable_days", "TEXT DEFAULT ''")
    _add_column_if_missing(cursor, "teachers", "department", "TEXT DEFAULT ''")
    _add_column_if_missing(cursor, "teachers", "email", "TEXT DEFAULT ''")
    _add_column_if_missing(cursor, "teachers", "institution_id", "INTEGER DEFAULT 1")

    _add_column_if_missing(cursor, "rooms", "room_type", "TEXT DEFAULT 'Normal Classroom'")
    _add_column_if_missing(cursor, "rooms", "facilities", "TEXT DEFAULT 'Projector, Whiteboard'")
    _add_column_if_missing(cursor, "rooms", "building", "TEXT DEFAULT 'Main Block'")
    _add_column_if_missing(cursor, "rooms", "institution_id", "INTEGER DEFAULT 1")

    _add_column_if_missing(cursor, "labs", "room_type", "TEXT DEFAULT 'Computer Lab'")
    _add_column_if_missing(cursor, "labs", "building", "TEXT DEFAULT 'Lab Block'")
    _add_column_if_missing(cursor, "labs", "institution_id", "INTEGER DEFAULT 1")

    _add_column_if_missing(cursor, "sections", "department_id", "INTEGER")
    _add_column_if_missing(cursor, "sections", "program_id", "INTEGER")
    _add_column_if_missing(cursor, "sections", "semester_id", "INTEGER")
    _add_column_if_missing(cursor, "sections", "max_daily_lectures", "INTEGER DEFAULT 7")
    _add_column_if_missing(cursor, "sections", "institution_id", "INTEGER DEFAULT 1")

    _add_column_if_missing(cursor, "subjects", "department", "TEXT DEFAULT ''")
    _add_column_if_missing(cursor, "subjects", "semester", "TEXT DEFAULT ''")
    _add_column_if_missing(cursor, "subjects", "required_room_type", "TEXT DEFAULT 'Normal Classroom'")
    _add_column_if_missing(cursor, "subjects", "eligible_teachers", "TEXT DEFAULT ''")
    _add_column_if_missing(cursor, "subjects", "elective_group", "TEXT DEFAULT ''")
    _add_column_if_missing(cursor, "subjects", "prefer_morning", "INTEGER DEFAULT 0")
    _add_column_if_missing(cursor, "subjects", "is_practical", "INTEGER DEFAULT 0")
    _add_column_if_missing(cursor, "subjects", "institution_id", "INTEGER DEFAULT 1")

    _add_column_if_missing(cursor, "users", "institution_id", "INTEGER DEFAULT 1")

    # 7. Indexes for fast queries & conflict detection
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_entries_version ON timetable_entries(version_id)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_entries_day_slot ON timetable_entries(version_id, day, slot_time)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_entries_teacher ON timetable_entries(version_id, teacher_name)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_entries_room ON timetable_entries(version_id, room_id)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_entries_section ON timetable_entries(version_id, section_name)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_avail_entity ON availability_rules(entity_type, entity_id)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_conflicts_version ON conflicts(version_id)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_jobs_status ON generation_jobs(status)")

    # 8. Seed default institution, academic year, and active config if missing
    cursor.execute("SELECT COUNT(*) FROM institutions")
    if cursor.fetchone()[0] == 0:
        cursor.execute(
            "INSERT INTO institutions (id, name, code, address) VALUES (1, ?, ?, ?)",
            ("TimeOptima College of Engineering", "TCE", "Main Campus"),
        )

    cursor.execute("SELECT COUNT(*) FROM academic_years")
    if cursor.fetchone()[0] == 0:
        cursor.execute(
            "INSERT INTO academic_years (institution_id, name, start_date, end_date, is_active) VALUES (1, '2026-2027', '2026-07-01', '2027-05-31', 1)"
        )

    cursor.execute("SELECT COUNT(*) FROM institution_configs")
    if cursor.fetchone()[0] == 0:
        cursor.execute(
            "INSERT INTO institution_configs (institution_id, version, name, is_active, config_json, created_by) VALUES (1, 1, 'Standard Institutional Schedule', 1, ?, 'admin@college.edu')",
            (json.dumps(DEFAULT_CONFIG),),
        )

    # 9. Backfill departments, programs, semesters from existing sections if empty
    cursor.execute("SELECT COUNT(*) FROM departments")
    if cursor.fetchone()[0] == 0:
        cursor.execute("SELECT DISTINCT TRIM(branch) FROM sections WHERE branch IS NOT NULL AND TRIM(branch) != ''")
        branches = [r[0] for r in cursor.fetchall()]
        if not branches:
            branches = ["Computer Science", "Civil Engineering"]
        for idx, b in enumerate(branches, 1):
            code = "".join(w[0].upper() for w in b.split()[:3]) or f"DEPT{idx}"
            cursor.execute(
                "INSERT OR IGNORE INTO departments (institution_id, code, name, head_of_department) VALUES (1, ?, ?, ?)",
                (code, b, ""),
            )

    cursor.execute("SELECT COUNT(*) FROM programs")
    if cursor.fetchone()[0] == 0:
        cursor.execute("SELECT id, code, name FROM departments ORDER BY id")
        for d_id, d_code, d_name in cursor.fetchall():
            cursor.execute(
                "INSERT OR IGNORE INTO programs (institution_id, department_id, code, name, duration_years) VALUES (1, ?, ?, ?, 4)",
                (d_id, f"BTECH-{d_code}", f"B.Tech {d_name}"),
            )

    cursor.execute("SELECT COUNT(*) FROM semesters")
    if cursor.fetchone()[0] == 0:
        cursor.execute("SELECT id FROM academic_years WHERE is_active = 1 LIMIT 1")
        ay_row = cursor.fetchone()
        ay_id = ay_row[0] if ay_row else 1
        cursor.execute("SELECT id, code FROM programs ORDER BY id")
        for p_id, p_code in cursor.fetchall():
            for sem_num in (1, 3, 5, 7):
                cursor.execute(
                    "INSERT OR IGNORE INTO semesters (institution_id, program_id, academic_year_id, number, name, is_active) VALUES (1, ?, ?, ?, ?, 1)",
                    (p_id, ay_id, sem_num, f"Semester {sem_num}"),
                )

    # Backfill is_practical and required_room_type on existing subjects
    cursor.execute("""
        UPDATE subjects
        SET is_practical = 1,
            required_room_type = CASE WHEN LOWER(COALESCE(required_room_type, '')) IN ('', 'normal classroom') THEN 'Computer Lab' ELSE required_room_type END
        WHERE LOWER(COALESCE(type, '')) IN ('lab', 'practical')
    """)
    cursor.execute("""
        UPDATE subjects
        SET required_room_type = 'Library'
        WHERE LOWER(COALESCE(type, '')) = 'library'
    """)

    # Backfill teacher_subjects from existing subjects
    cursor.execute("SELECT code, teacher FROM subjects WHERE teacher IS NOT NULL AND TRIM(teacher) != ''")
    for s_code, t_name in cursor.fetchall():
        cursor.execute(
            "INSERT OR IGNORE INTO teacher_subjects (teacher_name, subject_code, is_primary) VALUES (?, ?, 1)",
            (t_name.strip(), s_code.strip()),
        )

    # 10. Migrate existing timetable_state into timetable_versions (v1) if versions table is empty
    cursor.execute("SELECT COUNT(*) FROM timetable_versions")
    if cursor.fetchone()[0] == 0:
        cursor.execute("SELECT json_data FROM timetable_state WHERE id = 1")
        st_row = cursor.fetchone()
        if st_row and st_row[0]:
            try:
                data = json.loads(st_row[0])
                sec_tts = data.get("section_timetables") or {}
                if sec_tts:
                    cursor.execute("SELECT id FROM academic_years WHERE is_active = 1 LIMIT 1")
                    ay = cursor.fetchone()
                    ay_id = ay[0] if ay else 1
                    cursor.execute(
                        """INSERT INTO timetable_versions
                        (institution_id, academic_year_id, version_number, name, status, solver_status, objective_score, config_version, created_by, summary_json)
                        VALUES (1, ?, 1, 'Existing Active Timetable', 'VALIDATED', ?, 0, 1, 'admin@college.edu', ?)""",
                        (ay_id, data.get("solver_status") or "OPTIMAL", json.dumps({"migrated": True, "message": data.get("message", "")})),
                    )
                    v_id = cursor.lastrowid
                    for sec_name, days_list in sec_tts.items():
                        for day_obj in days_list:
                            day_name = day_obj.get("day", "")
                            for p_idx, slot in enumerate(day_obj.get("slots", [])):
                                if (slot.get("slot_type") or "").lower() == "break":
                                    continue
                                sessions = slot.get("sessions") or []
                                for sess in sessions:
                                    subj = (sess.get("subject") or "").strip()
                                    if not subj or subj.lower() in ("free", "break"):
                                        continue
                                    stype = sess.get("session_type") or "Classroom"
                                    is_prac = 1 if stype.lower() in ("lab", "practical") else 0
                                    cursor.execute(
                                        """INSERT INTO timetable_entries
                                        (version_id, day, slot_time, period_index, section_name, subject_code, subject_name,
                                         teacher_name, room_id, room_type, session_type, duration, is_practical, department_name)
                                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                                        (
                                            v_id,
                                            day_name,
                                            slot.get("time", ""),
                                            p_idx,
                                            sess.get("section") or sec_name,
                                            sess.get("subject_code") or "",
                                            subj,
                                            sess.get("teacher") or "-",
                                            sess.get("room") or "-",
                                            "Laboratory" if is_prac else "Classroom",
                                            stype,
                                            int(sess.get("duration") or 1),
                                            is_prac,
                                            sess.get("branch") or "",
                                        ),
                                    )
            except Exception:
                pass

    conn.commit()
    conn.close()
