"""
TimeOptima - Upgraded Google OR-Tools CP-SAT Timetable Generation Engine.
Dynamically loads institution configuration, enforces Hard Constraints H1-H15,
optimizes configurable Soft Constraints S1-S10, runs independent post-generation
validation, and saves new DRAFT timetable versions transactionally without
ever modifying existing PUBLISHED timetables.
"""

import json
import math
import re
import sqlite3
import time
from collections import defaultdict
from typing import Dict, Any, List, Optional, Tuple, Set
from ortools.sat.python import cp_model

from config_manager import get_active_config, generate_slots_from_config
from validator import pre_generation_validation, validate_timetable_entries

NO_EQUIP_SET = {"", "none", "n/a", "na", "not required", "nil", "-", "any", "all", "null"}


def _days_set(val: Optional[str]) -> Set[str]:
    if not val:
        return set()
    return {tok.strip().lower() for tok in str(val).replace(";", ",").split(",") if tok.strip()}


def _equip_ok(required: Optional[str], available: Optional[str], lab_id: str = "") -> bool:
    if not required or str(required).strip().lower() in NO_EQUIP_SET:
        return True
    tokens = [t.strip().lower() for t in re.split(r"[,;+&/]+", str(required)) if t.strip()]
    tokens = [t for t in tokens if t not in NO_EQUIP_SET]
    if not tokens:
        return True
    hay = f"{available or ''} {lab_id or ''}".lower()
    return all(t in hay for t in tokens)


def run_cp_sat_generation(
    conn: sqlite3.Connection,
    username: str = "admin@college.edu",
    version_name: str = "",
    config_override: Optional[Dict[str, Any]] = None,
    selected_sections: Optional[List[str]] = None,
    selected_teachers: Optional[List[str]] = None,
    selected_subjects: Optional[List[str]] = None,
    selected_rooms: Optional[List[str]] = None,
    institution_id: int = 1,
) -> Dict[str, Any]:
    """
    Executes the full 13-step CP-SAT generation pipeline:
    1. Load institution configuration
    2. Load academic data
    3. Generate/load available teaching slots
    4. Generate required weekly meeting instances
    5. Generate valid teacher-room-time candidates
    6. Remove impossible combinations
    7. Create Boolean decision variables
    8. Add hard constraints (H1-H15)
    9. Add soft constraints (S1-S10)
    10. Define optimization objectives
    11. Solve the model
    12. Independently validate the solution
    13. Save the new DRAFT timetable version transactionally
    """
    t0 = time.time()
    cur = conn.cursor()

    # 1. Load active institution configuration
    cfg = get_active_config(conn, institution_id)
    if config_override:
        for k, v in config_override.items():
            if v is not None:
                if k == "soft_constraints" and isinstance(v, dict):
                    merged_sc = dict(cfg.get("soft_constraints") or {})
                    merged_sc.update(v)
                    cfg["soft_constraints"] = merged_sc
                else:
                    cfg[k] = v

    working_days: List[str] = cfg.get("working_days") or ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"]
    working_days_lower = [d.lower() for d in working_days]
    config_version = int(cfg.get("version") or 1)

    # 2. Load academic data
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
    all_timeslots = [dict(r) for r in cur.fetchall()]
    cur.execute("SELECT * FROM availability_rules WHERE institution_id = ?", (institution_id,))
    avail_rules = [dict(r) for r in cur.fetchall()]

    if not all_timeslots:
        all_timeslots = generate_slots_from_config(cfg)

    # Optional wizard scoping
    if selected_sections:
        sel_sec = {s.strip().lower() for s in selected_sections}
        sections = [s for s in sections if s["name"].strip().lower() in sel_sec]
        subjects = [sub for sub in subjects if sub["section"].strip().lower() in sel_sec]
    if selected_subjects:
        sel_sub = {c.strip().lower() for c in selected_subjects}
        subjects = [sub for sub in subjects if sub["code"].strip().lower() in sel_sub]
    if selected_teachers:
        sel_t = {t.strip().lower() for t in selected_teachers}
        teachers = [t for t in teachers if t["name"].strip().lower() in sel_t]
    if selected_rooms:
        sel_r = {r.strip().lower() for r in selected_rooms}
        rooms = [r for r in rooms if r["id"].strip().lower() in sel_r]
        labs = [l for l in labs if l["id"].strip().lower() in sel_r]

    # Run pre-generation validation first
    pre_val = pre_generation_validation(conn, cfg, selected_sections, selected_teachers, selected_subjects, institution_id)
    if not pre_val["valid"]:
        return {
            "status": "error",
            "solver_status": "INFEASIBLE",
            "message": pre_val["errors"][0]["description"],
            "pre_validation": pre_val,
            "conflicts": pre_val["errors"],
        }

    # 3. Available teaching slots & consecutive adjacency
    teaching_slots = [ts for ts in all_timeslots if (ts.get("type") or "Teaching").lower() == "teaching"]
    ts_to_all_idx = {}
    for s_idx, ts in enumerate(teaching_slots):
        for all_idx, ats in enumerate(all_timeslots):
            if ats["time"] == ts["time"] and ats.get("order_index") == ts.get("order_index"):
                ts_to_all_idx[s_idx] = all_idx
                break

    next_consec = {}
    for s_idx in range(len(teaching_slots)):
        if s_idx + 1 < len(teaching_slots) and ts_to_all_idx.get(s_idx + 1) == ts_to_all_idx.get(s_idx, -10) + 1:
            next_consec[s_idx] = s_idx + 1
        else:
            next_consec[s_idx] = None

    # Availability rule lookup sets
    unavail_set = {
        (r["entity_type"].lower(), r["entity_id"].strip().lower(), r["day"].strip().lower(), (r["slot_time"] or "").strip().lower())
        for r in avail_rules if (r.get("rule_type") or "").upper() == "UNAVAILABLE"
    }
    pref_set = {
        (r["entity_type"].lower(), r["entity_id"].strip().lower(), r["day"].strip().lower(), (r["slot_time"] or "").strip().lower())
        for r in avail_rules if (r.get("rule_type") or "").upper() == "PREFERRED"
    }

    teacher_map = {t["name"].strip().lower(): t for t in teachers}
    section_map = {s["name"].strip().lower(): s for s in sections}

    def matching_resources(sub: Dict[str, Any], sec: Dict[str, Any]) -> List[Tuple[str, int, Dict[str, Any]]]:
        stype = (sub.get("type") or "Classroom").strip().lower()
        is_prac = bool(sub.get("is_practical")) or stype in ("lab", "practical")
        req_eq = sub.get("required_equipment") or ""
        strength = int(sec.get("strength") or 0)
        if is_prac:
            return [("lab", i, l) for i, l in enumerate(labs) if int(l.get("capacity") or 0) >= strength and _equip_ok(req_eq, l.get("equipment"), l.get("id", ""))]
        if stype == "library":
            libs = [("room", i, r) for i, r in enumerate(rooms) if ("lib" in r["id"].lower() or "lib" in (r.get("location") or "").lower()) and int(r.get("capacity") or 0) >= strength]
            if libs:
                return libs
        gen = [("room", i, r) for i, r in enumerate(rooms) if "lib" not in r["id"].lower() and "lib" not in (r.get("location") or "").lower() and int(r.get("capacity") or 0) >= strength]
        return gen if gen else [("room", i, r) for i, r in enumerate(rooms) if int(r.get("capacity") or 0) >= strength]

    # 4. Generate required weekly meeting instances
    classes: List[Tuple[Dict[str, Any], Dict[str, Any], Dict[str, Any], List[Tuple[str, int, Dict[str, Any]]], int]] = []
    continuous_pairs: List[Tuple[int, int]] = []

    for sub in subjects:
        t = teacher_map.get((sub.get("teacher") or "").strip().lower())
        s = section_map.get((sub.get("section") or "").strip().lower())
        if not t or not s:
            continue
        m_res = matching_resources(sub, s)
        if not m_res:
            return {
                "status": "error",
                "solver_status": "INFEASIBLE",
                "message": f"No suitable room/lab found for subject '{sub['code']}' ({sub['name']}) in section '{s['name']}'.",
                "conflicts": [{"severity": "ERROR", "conflict_type": "RESOURCE_MISMATCH", "description": f"No room/lab meets capacity ({s['strength']}) and equipment requirements for {sub['code']}.", "suggestion": "Add a matching room or laboratory."}],
            }
        dur = max(1, int(sub.get("duration") or 1))
        eff_cpw = max(int(sub.get("classes_per_week") or 1), dur if dur > 1 else 1)
        sub_indices = []
        for occ in range(eff_cpw):
            c_idx = len(classes)
            classes.append((sub, t, s, m_res, occ))
            sub_indices.append(c_idx)
        if dur > 1:
            for b_start in range(0, len(sub_indices), dur):
                blk = sub_indices[b_start:b_start + dur]
                for k in range(len(blk) - 1):
                    continuous_pairs.append((blk[k], blk[k + 1]))

    if not classes:
        return {
            "status": "error",
            "solver_status": "INFEASIBLE",
            "message": "No schedulable subjects found for the selected sections.",
            "conflicts": [{"severity": "ERROR", "conflict_type": "NO_SUBJECTS", "description": "0 subjects matched the selected scope.", "suggestion": "Assign subjects to your sections before generating."}],
        }

    # 5-7. Create Boolean decision variables pruning impossible combinations
    model = cp_model.CpModel()
    x: Dict[Tuple[int, int, int, int], cp_model.IntVar] = {}
    num_days = len(working_days)
    num_slots = len(teaching_slots)

    for c, (sub, teacher, section, m_res, _) in enumerate(classes):
        t_avail = _days_set(teacher.get("availability")) or set(working_days_lower)
        t_unavail_days = _days_set(teacher.get("unavailable_days"))
        t_avail = t_avail - t_unavail_days
        sub_avail = _days_set(sub.get("availability"))
        t_l = teacher["name"].strip().lower()
        sec_l = section["name"].strip().lower()

        for d, day_name in enumerate(working_days):
            day_l = day_name.lower()
            if day_l not in t_avail:
                continue
            if sub_avail and day_l not in sub_avail:
                continue
            if ("teacher", t_l, day_l, "") in unavail_set or ("section", sec_l, day_l, "") in unavail_set:
                continue

            for s_idx, ts in enumerate(teaching_slots):
                st_l = ts["time"].strip().lower()
                if ("teacher", t_l, day_l, st_l) in unavail_set or ("section", sec_l, day_l, st_l) in unavail_set:
                    continue
                for ri, (kind, real_idx, r_obj) in enumerate(m_res):
                    r_avail = _days_set(r_obj.get("availability")) or set(working_days_lower)
                    if day_l not in r_avail:
                        continue
                    r_l = r_obj["id"].strip().lower()
                    if ("room", r_l, day_l, "") in unavail_set or ("room", r_l, day_l, st_l) in unavail_set:
                        continue
                    x[(c, d, s_idx, ri)] = model.NewBoolVar(f"x_{c}_{d}_{s_idx}_{ri}")

    # 8. HARD CONSTRAINTS (H1-H14)
    # H4: Every required meeting instance allocated exactly once
    for c, (sub, teacher, section, _, _) in enumerate(classes):
        c_vars = [v for (cc, _, _, _), v in x.items() if cc == c]
        if not c_vars:
            return {
                "status": "error",
                "solver_status": "INFEASIBLE",
                "message": f"No valid time slots available for subject '{sub['code']}' ({sub['name']}) with teacher '{teacher['name']}'.",
                "conflicts": [{"severity": "ERROR", "conflict_type": "NO_CANDIDATE_SLOTS", "description": f"Availability rules leave 0 valid slots for {sub['code']}.", "suggestion": "Relax teacher, room, or section unavailability rules."}],
            }
        model.Add(sum(c_vars) == 1)

    # Index vars for fast constraint building
    by_teacher_ds = defaultdict(list)
    by_section_ds = defaultdict(list)
    by_room_ds = defaultdict(list)
    by_elective_ds = defaultdict(list)
    by_teacher_d = defaultdict(list)
    by_teacher_all = defaultdict(list)
    by_section_d = defaultdict(list)
    by_subject_d = defaultdict(list)

    for (c, d, s_idx, ri), v in x.items():
        sub, teacher, section, m_res, _ = classes[c]
        kind, real_idx, _ = m_res[ri]
        t_name = teacher["name"]
        sec_name = section["name"]
        by_teacher_ds[(t_name, d, s_idx)].append(v)
        by_section_ds[(sec_name, d, s_idx)].append(v)
        by_room_ds[(kind, real_idx, d, s_idx)].append(v)
        by_teacher_d[(t_name, d)].append(v)
        by_teacher_all[t_name].append(v)
        by_section_d[(sec_name, d)].append(v)
        by_subject_d[(sub["code"], d)].append(v)
        elec = (sub.get("elective_group") or "").strip().lower()
        if elec:
            by_elective_ds[(elec, d, s_idx)].append(v)

    # H1: Teacher no double booking
    for vars_list in by_teacher_ds.values():
        if len(vars_list) > 1:
            model.AddAtMostOne(vars_list)

    # H2: Room/Lab no double booking
    for vars_list in by_room_ds.values():
        if len(vars_list) > 1:
            model.AddAtMostOne(vars_list)

    # H3: Section no overlap
    for vars_list in by_section_ds.values():
        if len(vars_list) > 1:
            model.AddAtMostOne(vars_list)

    # H14: Shared elective student groups no overlap
    for vars_list in by_elective_ds.values():
        if len(vars_list) > 1:
            model.AddAtMostOne(vars_list)

    # H12: Teacher weekly & daily workload limits
    global_t_daily = int(cfg.get("max_teacher_daily_workload") or 6)
    for t in teachers:
        t_name = t["name"]
        if by_teacher_all[t_name]:
            model.Add(sum(by_teacher_all[t_name]) <= int(t.get("workload") or cfg.get("max_teacher_weekly_workload") or 30))
        t_daily_cap = int(t.get("max_daily_workload") or global_t_daily)
        for d in range(num_days):
            if by_teacher_d[(t_name, d)]:
                model.Add(sum(by_teacher_d[(t_name, d)]) <= t_daily_cap)

    # H13: Section daily lecture limits
    global_sec_daily = int(cfg.get("max_lectures_per_day_section") or num_slots)
    for sec in sections:
        sec_cap = int(sec.get("max_daily_lectures") or global_sec_daily)
        for d in range(num_days):
            if by_section_d[(sec["name"], d)]:
                model.Add(sum(by_section_d[(sec["name"], d)]) <= sec_cap)

    # H11: Practical consecutive periods in same lab
    for c1, c2 in continuous_pairs:
        for d in range(num_days):
            for s_idx in range(num_slots):
                s_next = next_consec.get(s_idx)
                for ri in range(len(classes[c1][3])):
                    v1 = x.get((c1, d, s_idx, ri))
                    if v1 is None:
                        continue
                    if s_next is None:
                        model.Add(v1 == 0)
                    else:
                        v2 = x.get((c2, d, s_next, ri))
                        if v2 is None:
                            model.Add(v1 == 0)
                        else:
                            model.Add(v1 == v2)

    # 9-10. SOFT CONSTRAINTS (S1-S10)
    sc = cfg.get("soft_constraints") or {}

    def sc_weight(key: str, default_w: int = 3) -> int:
        item = sc.get(key)
        if isinstance(item, dict):
            return int(item.get("weight", default_w)) if item.get("enabled", True) else 0
        return default_w

    obj_terms = []

    # Section-slot indicator y[sec, d, s]
    y_sec = {}
    for sec in sections:
        for d in range(num_days):
            for s_idx in range(num_slots):
                yv = model.NewBoolVar(f"ys_{sec['name']}_{d}_{s_idx}")
                vs = by_section_ds.get((sec["name"], d, s_idx), [])
                model.Add(yv == (sum(vs) if vs else 0))
                y_sec[(sec["name"], d, s_idx)] = yv

    # S1: Minimize student free periods (leading & internal gaps)
    w_s1 = sc_weight("minimize_student_gaps", 4)
    if w_s1 > 0:
        for sec in sections:
            for d in range(num_days):
                yd = [y_sec[(sec["name"], d, s)] for s in range(num_slots)]
                for s in range(num_slots):
                    act = model.NewBoolVar(f"sact_{sec['name']}_{d}_{s}")
                    model.AddMaxEquality(act, yd[s:])
                    obj_terms.append(-w_s1 * 30 * (act - yd[s]))

    # Teacher-slot indicator yt[t, d, s]
    y_t = {}
    for t in teachers:
        if not by_teacher_all[t["name"]]:
            continue
        for d in range(num_days):
            for s_idx in range(num_slots):
                yv = model.NewBoolVar(f"yt_{t['name']}_{d}_{s_idx}")
                vs = by_teacher_ds.get((t["name"], d, s_idx), [])
                model.Add(yv == (sum(vs) if vs else 0))
                y_t[(t["name"], d, s_idx)] = yv

    # S2: Minimize teacher idle periods
    w_s2 = sc_weight("minimize_teacher_idle", 3)
    if w_s2 > 0:
        for t in teachers:
            if not by_teacher_all[t["name"]]:
                continue
            for d in range(num_days):
                ytd = [y_t[(t["name"], d, s)] for s in range(num_slots)]
                for s in range(1, num_slots - 1):
                    he = model.NewBoolVar(f"te_{t['name']}_{d}_{s}")
                    hl = model.NewBoolVar(f"tl_{t['name']}_{d}_{s}")
                    model.AddMaxEquality(he, ytd[:s])
                    model.AddMaxEquality(hl, ytd[s + 1:])
                    tg = model.NewBoolVar(f"tg_{t['name']}_{d}_{s}")
                    model.Add(tg >= he + hl - 1 - ytd[s])
                    obj_terms.append(-w_s2 * 15 * tg)

    # S3 & S8: Distribute subjects across the week & avoid repeated same-subject lectures on same day
    w_s3 = sc_weight("distribute_subjects_across_week", 4)
    w_s8 = sc_weight("avoid_repeated_same_subject_day", 4)
    for sub in subjects:
        dur = max(1, int(sub.get("duration") or 1))
        for d in range(num_days):
            sv = by_subject_d.get((sub["code"], d), [])
            if not sv:
                continue
            if w_s3 > 0:
                active_sd = model.NewBoolVar(f"sd_{sub['code']}_{d}")
                model.AddMaxEquality(active_sd, sv)
                obj_terms.append(w_s3 * 12 * active_sd)
            if w_s8 > 0 and dur == 1 and len(sv) > 1:
                dup = model.NewIntVar(0, len(sv), f"dup_{sub['code']}_{d}")
                model.Add(dup >= sum(sv) - 1)
                obj_terms.append(-w_s8 * 25 * dup)

    # S4: Balance teacher workloads across days
    w_s4 = sc_weight("balance_teacher_workload", 3)
    if w_s4 > 0:
        for t in teachers:
            if not by_teacher_all[t["name"]]:
                continue
            for d in range(num_days):
                tv = by_teacher_d.get((t["name"], d), [])
                if tv:
                    da = model.NewBoolVar(f"td_{t['name']}_{d}")
                    model.AddMaxEquality(da, tv)
                    obj_terms.append(w_s4 * 8 * da)

    # S5: Avoid excessive consecutive lectures for teachers
    w_s5 = sc_weight("avoid_excessive_consecutive", 3)
    global_max_consec = int(cfg.get("max_consecutive_lectures") or 3)
    if w_s5 > 0:
        for t in teachers:
            if not by_teacher_all[t["name"]]:
                continue
            lim = int(t.get("max_consecutive") or global_max_consec)
            if lim < num_slots:
                for d in range(num_days):
                    for s in range(num_slots - lim):
                        win = [y_t[(t["name"], d, s + k)] for k in range(lim + 1)]
                        ex = model.NewBoolVar(f"tc_{t['name']}_{d}_{s}")
                        model.Add(sum(win) <= lim + ex)
                        obj_terms.append(-w_s5 * 20 * ex)

    # S6: Respect preferred teacher slots
    w_s6 = sc_weight("respect_preferred_teacher_slots", 3)
    if w_s6 > 0:
        for (c, d, s_idx, ri), v in x.items():
            _, teacher, _, _, _ = classes[c]
            t_l = teacher["name"].strip().lower()
            day_l = working_days[d].lower()
            st_l = teaching_slots[s_idx]["time"].strip().lower()
            pref_str = (teacher.get("preferred_periods") or "").lower()
            if ("teacher", t_l, day_l, st_l) in pref_set or (pref_str and st_l in pref_str):
                obj_terms.append(w_s6 * 15 * v)

    # S7: Prefer morning periods for selected subjects (and gentle morning gradient)
    w_s7 = sc_weight("prefer_morning_selected_subjects", 3)
    if w_s7 > 0:
        for (c, d, s_idx, ri), v in x.items():
            sub = classes[c][0]
            if bool(sub.get("prefer_morning")) or (sub.get("preferred_period") or "").strip().lower() == teaching_slots[s_idx]["time"].strip().lower():
                obj_terms.append(w_s7 * (num_slots - s_idx) * 10 * v)
            else:
                obj_terms.append(w_s7 * (num_slots - s_idx) * 2 * v)

    # S10: Distribute practical sessions across days
    w_s10 = sc_weight("distribute_practicals", 3)
    if w_s10 > 0:
        for sec in sections:
            for d in range(num_days):
                prac_vars = [
                    v for (c, dd, _, _), v in x.items()
                    if dd == d and classes[c][2]["name"] == sec["name"] and (bool(classes[c][0].get("is_practical")) or (classes[c][0].get("type") or "").lower() in ("lab", "practical"))
                ]
                if len(prac_vars) > 2:
                    p_ex = model.NewIntVar(0, len(prac_vars), f"pex_{sec['name']}_{d}")
                    model.Add(p_ex >= sum(prac_vars) - 2)
                    obj_terms.append(-w_s10 * 15 * p_ex)

    if obj_terms:
        model.Maximize(sum(obj_terms))

    # 11. Solve the CP-SAT model
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = float(cfg.get("solver_time_limit_seconds") or 15)
    solver.parameters.num_search_workers = 8
    status = solver.Solve(model)

    status_names = {
        cp_model.OPTIMAL: "OPTIMAL",
        cp_model.FEASIBLE: "FEASIBLE",
        cp_model.INFEASIBLE: "INFEASIBLE",
        cp_model.UNKNOWN: "UNKNOWN",
        cp_model.MODEL_INVALID: "MODEL_INVALID",
    }
    solver_status_str = status_names.get(status, "UNKNOWN")

    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return {
            "status": "error",
            "solver_status": solver_status_str,
            "message": f"Solver returned {solver_status_str}. The current constraints cannot be satisfied simultaneously.",
            "conflicts": [{
                "severity": "ERROR",
                "conflict_type": f"SOLVER_{solver_status_str}",
                "description": f"OR-Tools CP-SAT could not find a valid schedule ({solver_status_str}) within {cfg.get('solver_time_limit_seconds', 15)}s.",
                "suggestion": "Check teacher daily workload caps, lab availability, or add another classroom/period.",
            }],
        }

    # Extract entries
    entries: List[Dict[str, Any]] = []
    for (c, d, s_idx, ri), var in x.items():
        if solver.Value(var) == 1:
            sub, teacher, section, m_res, _ = classes[c]
            kind, _, r_obj = m_res[ri]
            stype = sub.get("type") or "Classroom"
            is_prac = 1 if (bool(sub.get("is_practical")) or stype.lower() in ("lab", "practical")) else 0
            entries.append({
                "day": working_days[d],
                "slot_time": teaching_slots[s_idx]["time"],
                "period_index": s_idx,
                "section_name": section["name"],
                "subject_code": sub["code"],
                "subject_name": sub["name"],
                "teacher_name": teacher["name"],
                "room_id": r_obj["id"],
                "room_type": r_obj.get("room_type") or ("Laboratory" if kind == "lab" else "Normal Classroom"),
                "session_type": stype,
                "duration": int(sub.get("duration") or 1),
                "is_practical": is_prac,
                "elective_group": sub.get("elective_group") or "",
                "department_name": sub.get("department") or section.get("branch") or "",
            })

    # 12. Independent post-generation validation
    post_val = validate_timetable_entries(
        conn, entries, cfg, check_missing_sessions=True,
        target_sections=[s["name"] for s in sections],
    )

    # 13. Save new DRAFT timetable version transactionally (H15: never modifies PUBLISHED timetables)
    cur.execute("SELECT COALESCE(MAX(version_number), 0) FROM timetable_versions WHERE institution_id = ?", (institution_id,))
    next_v = int(cur.fetchone()[0]) + 1
    cur.execute("SELECT id FROM academic_years WHERE institution_id = ? AND is_active = 1 LIMIT 1", (institution_id,))
    ay_row = cur.fetchone()
    ay_id = ay_row[0] if ay_row else None

    obj_score = int(solver.ObjectiveValue())
    elapsed = round(time.time() - t0, 2)
    v_name = version_name.strip() if version_name else f"Timetable v{next_v} ({solver_status_str})"
    initial_status = "VALIDATED" if post_val["valid"] else "DRAFT"

    summary = {
        "total_entries": len(entries),
        "sections_count": len(sections),
        "working_days": working_days,
        "elapsed_seconds": elapsed,
        "conflict_count": post_val["conflict_count"],
        "objective_score": obj_score,
    }

    cur.execute(
        """INSERT INTO timetable_versions
           (institution_id, academic_year_id, version_number, name, status, solver_status, objective_score, config_version, created_by, summary_json)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (institution_id, ay_id, next_v, v_name, initial_status, solver_status_str, obj_score, config_version, username, json.dumps(summary)),
    )
    version_id = cur.lastrowid

    for e in entries:
        cur.execute(
            """INSERT INTO timetable_entries
               (version_id, day, slot_time, period_index, section_name, subject_code, subject_name,
                teacher_name, room_id, room_type, session_type, duration, is_practical, elective_group, department_name)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                version_id, e["day"], e["slot_time"], e["period_index"], e["section_name"],
                e["subject_code"], e["subject_name"], e["teacher_name"], e["room_id"],
                e["room_type"], e["session_type"], e["duration"], e["is_practical"],
                e["elective_group"], e["department_name"],
            ),
        )

    for cf in post_val["conflicts"]:
        cur.execute(
            """INSERT INTO conflicts
               (version_id, severity, conflict_type, description, suggestion, day, slot_time, entity_ref)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (version_id, cf["severity"], cf["conflict_type"], cf["description"], cf["suggestion"], cf["day"], cf["slot_time"], cf["entity_ref"]),
        )

    conn.commit()

    return {
        "status": "success",
        "solver_status": solver_status_str,
        "version_id": version_id,
        "version_number": next_v,
        "lifecycle_status": initial_status,
        "name": v_name,
        "objective_score": obj_score,
        "elapsed_seconds": elapsed,
        "total_entries": len(entries),
        "validation": post_val,
        "message": f"Generated {v_name} ({solver_status_str}) with {len(entries)} scheduled classes and {post_val['conflict_count']} conflicts in {elapsed}s.",
    }
