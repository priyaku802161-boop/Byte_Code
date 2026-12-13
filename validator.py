"""
TimeOptima - Independent Conflict Detection & Validation Engine.
Performs pre-generation feasibility checks and independent post-generation / manual-edit
verification against all Hard Constraints (H1-H15) with actionable suggestions.
"""

import sqlite3
from typing import List, Dict, Any, Tuple, Set
from collections import defaultdict


def _parse_days(text: str) -> Set[str]:
    if not text:
        return set()
    return {tok.strip().lower() for tok in str(text).replace(";", ",").split(",") if tok.strip()}


def pre_generation_validation(
    conn: sqlite3.Connection,
    config: Dict[str, Any],
    selected_sections: List[str] = None,
    selected_teachers: List[str] = None,
    selected_subjects: List[str] = None,
    institution_id: int = 1,
) -> Dict[str, Any]:
    """
    Runs a thorough pre-generation audit before invoking OR-Tools.
    Returns structured issues (errors & warnings) with corrective suggestions.
    """
    cur = conn.cursor()
    working_days = config.get("working_days") or ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"]
    working_days_lower = {d.lower() for d in working_days}

    cur.execute("SELECT * FROM teachers ORDER BY name")
    teachers = [dict(r) for r in cur.fetchall()]
    cur.execute("SELECT * FROM rooms ORDER BY id")
    rooms = [dict(r) for r in cur.fetchall()]
    cur.execute("SELECT * FROM labs ORDER BY id")
    labs = [dict(r) for r in cur.fetchall()]
    cur.execute("SELECT * FROM sections ORDER BY name")
    sections = [dict(r) for r in cur.fetchall()]
    cur.execute("SELECT * FROM subjects ORDER BY code")
    subjects = [dict(r) for r in cur.fetchall()]
    cur.execute("SELECT * FROM timeslots ORDER BY order_index ASC, time ASC")
    timeslots = [dict(r) for r in cur.fetchall()]

    if selected_sections:
        sel_s = {s.strip().lower() for s in selected_sections}
        sections = [s for s in sections if s["name"].strip().lower() in sel_s]
        subjects = [sub for sub in subjects if sub["section"].strip().lower() in sel_s]
    if selected_subjects:
        sel_c = {c.strip().lower() for c in selected_subjects}
        subjects = [sub for sub in subjects if sub["code"].strip().lower() in sel_c]
    if selected_teachers:
        sel_t = {t.strip().lower() for t in selected_teachers}
        teachers = [t for t in teachers if t["name"].strip().lower() in sel_t]

    teaching_slots = [ts for ts in timeslots if (ts.get("type") or "Teaching").lower() == "teaching"]
    issues: List[Dict[str, Any]] = []

    def add_issue(severity: str, ctype: str, desc: str, suggestion: str, entity_ref: str = ""):
        issues.append({
            "severity": severity,
            "conflict_type": ctype,
            "description": desc,
            "suggestion": suggestion,
            "entity_ref": entity_ref,
        })

    if not teachers:
        add_issue("ERROR", "NO_TEACHERS", "No teachers are available for scheduling.", "Add at least one teacher in Teachers module.")
    if not rooms and not labs:
        add_issue("ERROR", "NO_ROOMS", "No classrooms or laboratories are configured.", "Add classrooms and laboratories in Classrooms & Labs.")
    if not sections:
        add_issue("ERROR", "NO_SECTIONS", "No class sections are configured.", "Add at least one section in Sections module.")
    if not teaching_slots:
        add_issue("ERROR", "NO_TEACHING_SLOTS", "No teaching time slots are configured.", "Configure working hours or add Teaching time slots.")

    if issues:
        return {"valid": False, "errors": [i for i in issues if i["severity"] == "ERROR"], "warnings": [], "issues": issues}

    teacher_map = {t["name"].strip().lower(): t for t in teachers}
    section_map = {s["name"].strip().lower(): s for s in sections}
    total_weekly_slots = len(working_days) * len(teaching_slots)

    # Longest unbroken block between breaks
    blocks = []
    cur_len = 0
    for ts in timeslots:
        if (ts.get("type") or "Teaching").lower() == "teaching":
            cur_len += 1
        else:
            if cur_len:
                blocks.append(cur_len)
                cur_len = 0
    if cur_len:
        blocks.append(cur_len)
    max_unbroken = max(blocks, default=len(teaching_slots))

    section_load = defaultdict(int)
    teacher_load = defaultdict(int)

    for sub in subjects:
        code = sub["code"]
        t_key = (sub.get("teacher") or "").strip().lower()
        s_key = (sub.get("section") or "").strip().lower()
        cpw = int(sub.get("classes_per_week") or 0)
        dur = max(1, int(sub.get("duration") or 1))
        is_prac = bool(sub.get("is_practical")) or (sub.get("type") or "").strip().lower() in ("lab", "practical")

        if cpw < 1:
            add_issue("ERROR", "INVALID_SESSIONS", f"Subject '{code}' ({sub['name']}) has 0 weekly sessions.", "Set weekly sessions to at least 1.", code)
        if dur > max_unbroken:
            add_issue("ERROR", "PRACTICAL_DURATION", f"Subject '{code}' requires {dur} consecutive periods, but max unbroken block is {max_unbroken}.", "Adjust break times or reduce practical duration.", code)
        if t_key not in teacher_map:
            add_issue("ERROR", "MISSING_TEACHER", f"Subject '{code}' is assigned to unknown teacher '{sub.get('teacher')}'.", "Assign an existing teacher to this subject.", code)
        if s_key not in section_map:
            add_issue("ERROR", "MISSING_SECTION", f"Subject '{code}' is assigned to unknown section '{sub.get('section')}'.", "Assign an existing section to this subject.", code)
            continue

        sec = section_map[s_key]
        strength = int(sec.get("strength") or 0)
        section_load[sec["name"]] += max(cpw, dur if dur > 1 else 1)
        if t_key in teacher_map:
            teacher_load[teacher_map[t_key]["name"]] += max(cpw, dur if dur > 1 else 1)

        # Room capacity & type check
        if is_prac:
            matching = [l for l in labs if int(l.get("capacity") or 0) >= strength]
            if not matching:
                add_issue("ERROR", "LAB_CAPACITY", f"Practical '{code}' for '{sec['name']}' (strength {strength}) has no laboratory with sufficient capacity.", "Add a larger laboratory or reduce section strength.", code)
        else:
            matching = [r for r in rooms if int(r.get("capacity") or 0) >= strength]
            if not matching:
                add_issue("ERROR", "ROOM_CAPACITY", f"Subject '{code}' for '{sec['name']}' (strength {strength}) has no classroom with sufficient capacity.", "Add a larger classroom or reduce section strength.", code)

        # Availability overlap check
        if t_key in teacher_map:
            t_days = _parse_days(teacher_map[t_key].get("availability") or "") & working_days_lower
            if not t_days:
                add_issue("ERROR", "TEACHER_AVAILABILITY", f"Teacher '{teacher_map[t_key]['name']}' has no available days within configured working days.", "Update teacher availability or working days.", teacher_map[t_key]["name"])

    for sec_name, cnt in section_load.items():
        if cnt > total_weekly_slots:
            add_issue("ERROR", "SECTION_OVERLOAD", f"Section '{sec_name}' requires {cnt} weekly periods, exceeding {total_weekly_slots} available teaching slots.", "Reduce subject sessions or add teaching periods.", sec_name)

    for t in teachers:
        cnt = teacher_load.get(t["name"], 0)
        cap = int(t.get("workload") or 0)
        if cnt > cap:
            add_issue("ERROR", "WORKLOAD_VIOLATION", f"Teacher '{t['name']}' has {cnt} assigned weekly periods, exceeding weekly cap of {cap}.", "Increase teacher's weekly workload cap or reassign a subject.", t["name"])

    errors = [i for i in issues if i["severity"] == "ERROR"]
    warnings = [i for i in issues if i["severity"] != "ERROR"]
    return {
        "valid": len(errors) == 0,
        "summary": {
            "teachers": len(teachers),
            "subjects": len(subjects),
            "sections": len(sections),
            "rooms": len(rooms),
            "labs": len(labs),
            "teaching_slots_per_day": len(teaching_slots),
            "working_days": len(working_days),
            "total_weekly_slots": total_weekly_slots,
            "error_count": len(errors),
            "warning_count": len(warnings),
        },
        "errors": errors,
        "warnings": warnings,
        "issues": issues,
    }


def validate_timetable_entries(
    conn: sqlite3.Connection,
    entries: List[Dict[str, Any]],
    config: Dict[str, Any],
    check_missing_sessions: bool = True,
    target_sections: List[str] = None,
) -> Dict[str, Any]:
    """
    Independently validates a list of timetable entries against ALL Hard Constraints (H1-H14).
    Used both after solver generation and before saving ANY manual edit.
    """
    cur = conn.cursor()
    cur.execute("SELECT * FROM teachers")
    teachers = {r["name"].strip().lower(): dict(r) for r in cur.fetchall()}
    cur.execute("SELECT * FROM rooms")
    rooms = {r["id"].strip().lower(): dict(r) for r in cur.fetchall()}
    cur.execute("SELECT * FROM labs")
    labs = {r["id"].strip().lower(): dict(r) for r in cur.fetchall()}
    cur.execute("SELECT * FROM sections")
    sections = {r["name"].strip().lower(): dict(r) for r in cur.fetchall()}
    cur.execute("SELECT * FROM subjects")
    subjects = {r["code"].strip().lower(): dict(r) for r in cur.fetchall()}
    cur.execute("SELECT * FROM timeslots ORDER BY order_index ASC, time ASC")
    timeslots = [dict(r) for r in cur.fetchall()]
    cur.execute("SELECT * FROM availability_rules WHERE rule_type = 'UNAVAILABLE'")
    unavail_rules = [dict(r) for r in cur.fetchall()]

    working_days = {d.lower() for d in (config.get("working_days") or ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"])}
    break_slots = {ts["time"].strip().lower() for ts in timeslots if (ts.get("type") or "").lower() == "break"}
    slot_order = {ts["time"].strip().lower(): idx for idx, ts in enumerate(timeslots)}

    unavail_set = {
        (r["entity_type"].lower(), r["entity_id"].strip().lower(), r["day"].strip().lower(), (r["slot_time"] or "").strip().lower())
        for r in unavail_rules
    }

    conflicts: List[Dict[str, Any]] = []

    def add_conflict(ctype: str, desc: str, suggestion: str, day: str = "", slot_time: str = "", entity_ref: str = "", severity: str = "ERROR"):
        conflicts.append({
            "severity": severity,
            "conflict_type": ctype,
            "description": desc,
            "suggestion": suggestion,
            "day": day,
            "slot_time": slot_time,
            "entity_ref": entity_ref,
        })

    teacher_occ = defaultdict(list)
    room_occ = defaultdict(list)
    section_occ = defaultdict(list)
    elective_occ = defaultdict(list)
    teacher_daily = defaultdict(int)
    teacher_weekly = defaultdict(int)
    section_daily = defaultdict(int)
    subject_scheduled = defaultdict(int)
    practical_positions = defaultdict(list)  # (subject_code, section, day) -> [(slot_idx, room_id, slot_time)]

    for e in entries:
        day = (e.get("day") or "").strip()
        day_l = day.lower()
        stime = (e.get("slot_time") or "").strip()
        stime_l = stime.lower()
        t_name = (e.get("teacher_name") or "").strip()
        t_l = t_name.lower()
        r_id = (e.get("room_id") or "").strip()
        r_l = r_id.lower()
        sec_name = (e.get("section_name") or "").strip()
        sec_l = sec_name.lower()
        sub_code = (e.get("subject_code") or "").strip()
        sub_l = sub_code.lower()
        sub_name = (e.get("subject_name") or "").strip()
        is_prac = bool(e.get("is_practical")) or (e.get("session_type") or "").lower() in ("lab", "practical")
        elec = (e.get("elective_group") or "").strip().lower()

        # H10: No lecture during breaks or outside working days
        if day_l not in working_days:
            add_conflict("OUTSIDE_WORKING_DAYS", f"Class '{sub_name}' ({sec_name}) is scheduled on non-working day '{day}'.", "Move this class to a configured working day.", day, stime, sec_name)
        if stime_l in break_slots:
            add_conflict("BREAK_OVERLAP", f"Class '{sub_name}' ({sec_name}) is scheduled during Break slot '{stime}' on {day}.", "Move this class to a Teaching period.", day, stime, sec_name)

        # Occupancy tracking for H1, H2, H3, H14
        if t_name and t_name != "-":
            teacher_occ[(day_l, stime_l, t_l)].append(e)
            teacher_daily[(t_l, day_l)] += 1
            teacher_weekly[t_l] += 1
        if r_id and r_id != "-":
            room_occ[(day_l, stime_l, r_l)].append(e)
        if sec_name:
            section_occ[(day_l, stime_l, sec_l)].append(e)
            section_daily[(sec_l, day_l)] += 1
        if elec:
            elective_occ[(day_l, stime_l, elec)].append(e)

        # H5: Teacher availability
        t_obj = teachers.get(t_l)
        if t_obj:
            t_days = _parse_days(t_obj.get("availability") or "")
            if t_days and day_l not in t_days:
                add_conflict("TEACHER_UNAVAILABLE", f"Teacher '{t_name}' is not available on {day} (scheduled for '{sub_name}').", f"Move '{sub_name}' to one of {t_name}'s available days.", day, stime, t_name)
            if ( "teacher", t_l, day_l, stime_l ) in unavail_set or ( "teacher", t_l, day_l, "" ) in unavail_set:
                add_conflict("TEACHER_UNAVAILABLE", f"Teacher '{t_name}' has an unavailability rule on {day} {stime}.", "Choose another time slot or substitute teacher.", day, stime, t_name)

        # H6, H7, H8: Room availability, capacity, lab suitability
        res_obj = labs.get(r_l) if is_prac else (rooms.get(r_l) or labs.get(r_l))
        if is_prac and r_l not in labs:
            add_conflict("WRONG_LAB_ALLOCATION", f"Practical '{sub_name}' ({sec_name}) is assigned to non-laboratory venue '{r_id}'.", "Reassign this practical to a suitable laboratory.", day, stime, r_id)
        if res_obj:
            r_days = _parse_days(res_obj.get("availability") or "")
            if r_days and day_l not in r_days:
                add_conflict("ROOM_UNAVAILABLE", f"Room '{r_id}' is not available on {day}.", "Select another available room.", day, stime, r_id)
            if ("room", r_l, day_l, stime_l) in unavail_set or ("room", r_l, day_l, "") in unavail_set:
                add_conflict("ROOM_UNAVAILABLE", f"Room '{r_id}' is marked unavailable on {day} {stime}.", "Select another available room.", day, stime, r_id)
            sec_obj = sections.get(sec_l)
            if sec_obj and int(res_obj.get("capacity") or 0) < int(sec_obj.get("strength") or 0):
                add_conflict("ROOM_CAPACITY", f"Room '{r_id}' (capacity {res_obj['capacity']}) is too small for section '{sec_name}' (strength {sec_obj['strength']}).", "Assign a room with higher seating capacity.", day, stime, r_id)

        if ("section", sec_l, day_l, stime_l) in unavail_set or ("section", sec_l, day_l, "") in unavail_set:
            add_conflict("SECTION_UNAVAILABLE", f"Section '{sec_name}' is marked unavailable on {day} {stime}.", "Move class to an available slot for this section.", day, stime, sec_name)

        if sub_l:
            subject_scheduled[(sub_l, sec_l)] += 1
        if is_prac and int(e.get("duration") or 1) > 1:
            practical_positions[(sub_l or sub_name.lower(), sec_l, day_l, int(e.get("duration") or 1))].append((slot_order.get(stime_l, -1), r_l, stime))

    # H1: Teacher double booking
    for (day_l, stime_l, t_l), items in teacher_occ.items():
        if len(items) > 1:
            desc_parts = [f"{i['section_name']} ({i['subject_name']})" for i in items]
            add_conflict("TEACHER_DOUBLE_BOOKING", f"Teacher '{items[0]['teacher_name']}' is double-booked on {items[0]['day']} at {items[0]['slot_time']}: {', '.join(desc_parts)}.", "Move one of the conflicting classes to a different time slot or assign another eligible teacher.", items[0]["day"], items[0]["slot_time"], items[0]["teacher_name"])

    # H2: Room double booking
    for (day_l, stime_l, r_l), items in room_occ.items():
        if len(items) > 1:
            desc_parts = [f"{i['section_name']} ({i['subject_name']})" for i in items]
            add_conflict("ROOM_DOUBLE_BOOKING", f"Room '{items[0]['room_id']}' is double-booked on {items[0]['day']} at {items[0]['slot_time']}: {', '.join(desc_parts)}.", "Reassign one of the classes to a free classroom or laboratory.", items[0]["day"], items[0]["slot_time"], items[0]["room_id"])

    # H3: Section overlap
    for (day_l, stime_l, sec_l), items in section_occ.items():
        if len(items) > 1:
            subs = [i["subject_name"] for i in items]
            add_conflict("SECTION_OVERLAP", f"Section '{items[0]['section_name']}' has overlapping classes on {items[0]['day']} at {items[0]['slot_time']}: {', '.join(subs)}.", "Move one class to a free period for this section.", items[0]["day"], items[0]["slot_time"], items[0]["section_name"])

    # H14: Shared elective group overlap
    for (day_l, stime_l, elec), items in elective_occ.items():
        if len(items) > 1:
            subs = [f"{i['subject_name']} ({i['section_name']})" for i in items]
            add_conflict("ELECTIVE_OVERLAP", f"Elective group '{elec}' has overlapping classes on {items[0]['day']} at {items[0]['slot_time']}: {', '.join(subs)}.", "Reschedule one elective to a non-overlapping period.", items[0]["day"], items[0]["slot_time"], elec)

    # H12: Teacher daily & weekly workload limits
    global_daily_cap = int(config.get("max_teacher_daily_workload") or 6)
    for (t_l, day_l), cnt in teacher_daily.items():
        t_obj = teachers.get(t_l)
        t_daily_cap = int((t_obj.get("max_daily_workload") if t_obj and t_obj.get("max_daily_workload") else global_daily_cap))
        if cnt > t_daily_cap:
            add_conflict("TEACHER_DAILY_WORKLOAD", f"Teacher '{t_obj['name'] if t_obj else t_l}' has {cnt} classes on {day_l.title()}, exceeding daily limit of {t_daily_cap}.", "Redistribute a class to another day.", day_l.title(), "", t_obj["name"] if t_obj else t_l)

    for t_l, cnt in teacher_weekly.items():
        t_obj = teachers.get(t_l)
        if t_obj and cnt > int(t_obj.get("workload") or 999):
            add_conflict("TEACHER_WEEKLY_WORKLOAD", f"Teacher '{t_obj['name']}' has {cnt} weekly classes, exceeding weekly cap of {t_obj['workload']}.", "Reassign a subject or increase workload cap.", "", "", t_obj["name"])

    # H13: Section daily lecture limits
    global_sec_daily = int(config.get("max_lectures_per_day_section") or 8)
    for (sec_l, day_l), cnt in section_daily.items():
        sec_obj = sections.get(sec_l)
        sec_cap = int((sec_obj.get("max_daily_lectures") if sec_obj and sec_obj.get("max_daily_lectures") else global_sec_daily))
        if cnt > sec_cap:
            add_conflict("SECTION_DAILY_LIMIT", f"Section '{sec_obj['name'] if sec_obj else sec_l}' has {cnt} lectures on {day_l.title()}, exceeding daily limit of {sec_cap}.", "Move a lecture to another day.", day_l.title(), "", sec_obj["name"] if sec_obj else sec_l)

    # H11: Practical consecutive periods
    for (sub_k, sec_l, day_l, dur), pos_list in practical_positions.items():
        pos_list.sort(key=lambda x: x[0])
        if len(pos_list) % dur != 0:
            add_conflict("INVALID_PRACTICAL_BLOCK", f"Practical '{sub_k.upper()}' for '{sec_l}' on {day_l.title()} has {len(pos_list)} slot(s), not a multiple of duration {dur}.", "Ensure practical sessions occupy consecutive periods of full duration.", day_l.title(), "", sub_k)
        else:
            for i in range(0, len(pos_list), dur):
                block = pos_list[i:i + dur]
                for offset in range(dur):
                    if block[offset][0] != block[0][0] + offset or block[offset][1] != block[0][1]:
                        add_conflict("NON_CONSECUTIVE_PRACTICAL", f"Practical '{sub_k.upper()}' for '{sec_l}' on {day_l.title()} is split across non-consecutive slots or different labs.", "Place all periods of this practical consecutively in the same lab.", day_l.title(), block[0][2], sub_k)
                        break

    # H4: Missing weekly sessions
    if check_missing_sessions:
        target_set = {s.strip().lower() for s in target_sections} if target_sections else None
        for sub_l, sub in subjects.items():
            sec_l = (sub.get("section") or "").strip().lower()
            if target_set is not None and sec_l not in target_set:
                continue
            req = int(sub.get("classes_per_week") or 0)
            got = subject_scheduled.get((sub_l, sec_l), 0)
            if got != req:
                add_conflict("MISSING_SESSIONS", f"Subject '{sub['code']}' ({sub['name']}) for '{sub['section']}' has {got}/{req} weekly sessions scheduled.", "Regenerate the timetable or manually schedule the missing session(s).", "", "", sub["code"])

    return {
        "valid": len([c for c in conflicts if c["severity"] == "ERROR"]) == 0,
        "conflict_count": len(conflicts),
        "conflicts": conflicts,
    }
