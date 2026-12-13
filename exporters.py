"""
TimeOptima - Pure-Python Zero-Dependency PDF & Excel (.xlsx) Export Engine.
Generates standards-compliant PDF 1.4 documents (class-wise, teacher-wise,
room utilization, full weekly grid) and multi-sheet OOXML .xlsx workbooks
that open cleanly in Preview, Adobe Reader, Excel, LibreOffice, and Google Sheets.
"""

import io
import zipfile
from collections import defaultdict
from datetime import datetime
from typing import List, Dict, Any
from xml.sax.saxutils import escape as xml_escape


# ==============================================================================
# Pure-Python PDF 1.4 Generator (Landscape A4: 842 x 595 pt)
# ==============================================================================
def _pdf_esc(text: str) -> str:
    s = str(text or "")
    s = s.encode("latin-1", "replace").decode("latin-1")
    return s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _build_pdf_document(pages_streams: List[str], page_w: int = 842, page_h: int = 595) -> bytes:
    objects: List[bytes] = []

    def add_obj(body: bytes) -> int:
        objects.append(body)
        return len(objects)

    font_reg_id = add_obj(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    font_bold_id = add_obj(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >>")

    page_ids = []
    for stream_str in pages_streams:
        stream_bytes = stream_str.encode("latin-1", "replace")
        content_id = add_obj(
            f"<< /Length {len(stream_bytes)} >>\nstream\n".encode("ascii") + stream_bytes + b"\nendstream"
        )
        # Placeholder for Pages parent id (we'll patch after)
        page_ids.append((content_id, None))

    pages_obj_id = len(objects) + len(page_ids) + 1
    actual_page_ids = []
    for content_id, _ in page_ids:
        pid = add_obj(
            f"<< /Type /Page /Parent {pages_obj_id} 0 R /MediaBox [0 0 {page_w} {page_h}] "
            f"/Resources << /Font << /F1 {font_reg_id} 0 R /F2 {font_bold_id} 0 R >> >> "
            f"/Contents {content_id} 0 R >>".encode("ascii")
        )
        actual_page_ids.append(pid)

    kids_str = " ".join(f"{pid} 0 R" for pid in actual_page_ids)
    actual_pages_obj_id = add_obj(
        f"<< /Type /Pages /Kids [{kids_str}] /Count {len(actual_page_ids)} >>".encode("ascii")
    )
    assert actual_pages_obj_id == pages_obj_id

    catalog_id = add_obj(f"<< /Type /Catalog /Pages {pages_obj_id} 0 R >>".encode("ascii"))

    buf = io.BytesIO()
    buf.write(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = [0]
    for idx, body in enumerate(objects, 1):
        offsets.append(buf.tell())
        buf.write(f"{idx} 0 obj\n".encode("ascii"))
        buf.write(body)
        buf.write(b"\nendobj\n")

    xref_pos = buf.tell()
    buf.write(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
    buf.write(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        buf.write(f"{off:010d} 00000 n \n".encode("ascii"))

    buf.write(
        f"trailer\n<< /Size {len(objects) + 1} /Root {catalog_id} 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("ascii")
    )
    return buf.getvalue()


def _render_grid_page(
    title: str,
    subtitle: str,
    days: List[str],
    timeslots: List[Dict[str, Any]],
    cell_lookup: Dict[tuple, List[str]],
) -> str:
    """Renders a clean landscape A4 timetable grid page as a PDF content stream."""
    w, h = 842, 595
    margin = 32
    lines: List[str] = []

    # Top indigo banner
    lines.append("0.31 0.27 0.90 rg")
    lines.append(f"{margin} {h - 68} {w - 2 * margin} 40 re f")

    # Title & subtitle
    lines.append("1 1 1 rg")
    lines.append(f"BT /F2 14 Tf {margin + 14} {h - 46} Td ({_pdf_esc(title)}) Tj ET")
    lines.append(f"BT /F1 9 Tf {margin + 14} {h - 60} Td ({_pdf_esc(subtitle)}) Tj ET")

    ts_label = f"Generated {datetime.now().strftime('%Y-%m-%d %H:%M')}"
    lines.append(f"BT /F1 8 Tf {w - margin - 145} {h - 48} Td ({_pdf_esc(ts_label)}) Tj ET")

    # Grid geometry
    grid_top = h - 82
    grid_bottom = 42
    grid_w = w - 2 * margin
    grid_h = grid_top - grid_bottom

    day_col_w = 78
    num_cols = max(1, len(timeslots))
    col_w = (grid_w - day_col_w) / num_cols
    header_h = 26
    num_rows = max(1, len(days))
    row_h = min(68, (grid_h - header_h) / num_rows)

    # Header row background
    lines.append("0.94 0.95 0.98 rg")
    lines.append(f"{margin} {grid_top - header_h} {grid_w} {header_h} re f")

    # Grid borders
    lines.append("0.82 0.85 0.90 RG 0.6 w")
    total_h = header_h + row_h * num_rows
    lines.append(f"{margin} {grid_top - total_h} {grid_w} {total_h} re S")

    # Header text
    lines.append("0.10 0.14 0.25 rg")
    lines.append(f"BT /F2 8 Tf {margin + 8} {grid_top - 16} Td (DAY / TIME) Tj ET")

    for c_idx, ts in enumerate(timeslots):
        cx = margin + day_col_w + c_idx * col_w
        lines.append(f"{cx:.1f} {grid_top} m {cx:.1f} {grid_top - total_h} l S")
        t_lbl = ts["time"]
        is_brk = (ts.get("type") or "").lower() == "break"
        if is_brk:
            lines.append("0.99 0.95 0.88 rg")
            lines.append(f"{cx:.1f} {grid_top - total_h} {col_w:.1f} {total_h - header_h} re f")
            lines.append("0.60 0.35 0.05 rg")
        else:
            lines.append("0.10 0.14 0.25 rg")
        lines.append(f"BT /F2 7 Tf {cx + 4:.1f} {grid_top - 16} Td ({_pdf_esc(t_lbl[:16])}) Tj ET")

    # Rows
    for r_idx, day in enumerate(days):
        ry_top = grid_top - header_h - r_idx * row_h
        ry_bot = ry_top - row_h
        lines.append(f"{margin} {ry_bot:.1f} m {margin + grid_w} {ry_bot:.1f} l S")

        # Day label cell
        lines.append("0.10 0.14 0.25 rg")
        lines.append(f"BT /F2 8.5 Tf {margin + 8} {ry_top - row_h / 2 - 3:.1f} Td ({_pdf_esc(day)}) Tj ET")

        for c_idx, ts in enumerate(timeslots):
            cx = margin + day_col_w + c_idx * col_w
            is_brk = (ts.get("type") or "").lower() == "break"
            if is_brk:
                lines.append("0.60 0.35 0.05 rg")
                lines.append(f"BT /F2 7 Tf {cx + 8:.1f} {ry_top - row_h / 2 - 2:.1f} Td (BREAK) Tj ET")
                continue

            cell_lines = cell_lookup.get((day.lower(), ts["time"].strip().lower()), [])
            if cell_lines:
                lines.append("0.96 0.97 1.00 rg")
                lines.append(f"{cx + 1.5:.1f} {ry_bot + 1.5:.1f} {col_w - 3:.1f} {row_h - 3:.1f} re f")
                lines.append("0.10 0.14 0.25 rg")
                max_chars = max(12, int((col_w - 8) / 4.2))
                for li, txt in enumerate(cell_lines[:4]):
                    font = "/F2" if li == 0 else "/F1"
                    fsize = "7.2" if li == 0 else "6.5"
                    ty = ry_top - 12 - li * 10
                    if ty > ry_bot + 4:
                        lines.append(f"BT {font} {fsize} Tf {cx + 4:.1f} {ty:.1f} Td ({_pdf_esc(txt[:max_chars])}) Tj ET")

    # Footer
    lines.append("0.45 0.50 0.58 rg")
    lines.append(f"BT /F1 7.5 Tf {margin} 20 Td (TimeOptima College Timetable Management System) Tj ET")
    return "\n".join(lines)


def export_timetable_pdf(
    institution_name: str,
    version_info: Dict[str, Any],
    entries: List[Dict[str, Any]],
    timeslots: List[Dict[str, Any]],
    working_days: List[str],
    mode: str = "section",
    filter_value: str = "",
) -> bytes:
    """
    Exports a multi-page or filtered PDF:
      - mode='section': one page per class section (or filtered section)
      - mode='teacher': one page per teacher (or filtered teacher)
      - mode='room': Room Utilization Report table
    """
    pages: List[str] = []
    v_label = f"{version_info.get('name', 'Timetable')} | Status: {version_info.get('status', 'DRAFT')} | v{version_info.get('version_number', 1)}"

    if mode == "room":
        # Room utilization summary page
        room_counts = defaultdict(int)
        room_types = {}
        for e in entries:
            r = e["room_id"]
            room_counts[r] += 1
            room_types[r] = e.get("room_type") or "Classroom"
        teaching_cnt = len([ts for ts in timeslots if (ts.get("type") or "Teaching").lower() == "teaching"])
        total_avail = max(1, len(working_days) * teaching_cnt)

        w, h, m = 842, 595, 36
        lines = [
            "0.31 0.27 0.90 rg",
            f"{m} {h - 68} {w - 2 * m} 40 re f",
            "1 1 1 rg",
            f"BT /F2 14 Tf {m + 14} {h - 46} Td ({_pdf_esc(institution_name + ' - Room Utilization Report')}) Tj ET",
            f"BT /F1 9 Tf {m + 14} {h - 60} Td ({_pdf_esc(v_label)}) Tj ET",
            "0.94 0.95 0.98 rg",
            f"{m} {h - 106} {w - 2 * m} 24 re f",
            "0.10 0.14 0.25 rg",
            f"BT /F2 9 Tf {m + 10} {h - 97} Td (Room / Laboratory) Tj ET",
            f"BT /F2 9 Tf {m + 240} {h - 97} Td (Type) Tj ET",
            f"BT /F2 9 Tf {m + 420} {h - 97} Td (Scheduled Periods) Tj ET",
            f"BT /F2 9 Tf {m + 560} {h - 97} Td (Weekly Capacity) Tj ET",
            f"BT /F2 9 Tf {m + 680} {h - 97} Td (Utilization %) Tj ET",
        ]
        y = h - 126
        for r_id in sorted(room_counts.keys()):
            cnt = room_counts[r_id]
            pct = round((cnt / total_avail) * 100, 1)
            lines.append("0.15 0.20 0.30 rg")
            lines.append(f"BT /F1 9 Tf {m + 10} {y} Td ({_pdf_esc(r_id)}) Tj ET")
            lines.append(f"BT /F1 9 Tf {m + 240} {y} Td ({_pdf_esc(room_types[r_id])}) Tj ET")
            lines.append(f"BT /F1 9 Tf {m + 420} {y} Td ({cnt}) Tj ET")
            lines.append(f"BT /F1 9 Tf {m + 560} {y} Td ({total_avail}) Tj ET")
            lines.append(f"BT /F2 9 Tf {m + 680} {y} Td ({pct}%) Tj ET")
            lines.append("0.88 0.90 0.94 RG 0.5 w")
            lines.append(f"{m} {y - 6} m {w - m} {y - 6} l S")
            y -= 22
            if y < 60:
                break
        pages.append("\n".join(lines))
        return _build_pdf_document(pages)

    if mode == "teacher":
        teachers = sorted({e["teacher_name"] for e in entries if e.get("teacher_name")})
        if filter_value:
            teachers = [t for t in teachers if t.lower() == filter_value.strip().lower()] or teachers
        for t_name in teachers:
            lookup = {}
            for e in entries:
                if e["teacher_name"] == t_name:
                    tag = " [LAB]" if e.get("is_practical") else ""
                    lookup[(e["day"].lower(), e["slot_time"].strip().lower())] = [
                        f"{e['subject_name']}{tag}",
                        f"Sec: {e['section_name']}",
                        f"Room: {e['room_id']}",
                    ]
            pages.append(_render_grid_page(
                f"{institution_name} — Teacher Timetable: {t_name}",
                v_label, working_days, timeslots, lookup,
            ))
    else:
        sections = sorted({e["section_name"] for e in entries if e.get("section_name")})
        if filter_value:
            sections = [s for s in sections if s.lower() == filter_value.strip().lower()] or sections
        for sec_name in sections:
            lookup = {}
            for e in entries:
                if e["section_name"] == sec_name:
                    tag = " [LAB]" if e.get("is_practical") else ""
                    lookup[(e["day"].lower(), e["slot_time"].strip().lower())] = [
                        f"{e['subject_name']}{tag}",
                        f"{e['teacher_name']}",
                        f"{e['room_id']}",
                    ]
            pages.append(_render_grid_page(
                f"{institution_name} — Class Timetable: {sec_name}",
                v_label, working_days, timeslots, lookup,
            ))

    if not pages:
        pages.append(_render_grid_page(f"{institution_name} — Timetable", v_label, working_days, timeslots, {}))
    return _build_pdf_document(pages)


# ==============================================================================
# Pure-Python OOXML Excel (.xlsx) Generator
# ==============================================================================
def _col_letter(idx: int) -> str:
    res = ""
    n = idx + 1
    while n > 0:
        n, rem = divmod(n - 1, 26)
        res = chr(65 + rem) + res
    return res


def _build_sheet_xml(rows: List[List[Any]]) -> str:
    parts = [
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">',
        "<sheetData>",
    ]
    for r_idx, row in enumerate(rows, 1):
        parts.append(f'<row r="{r_idx}">')
        for c_idx, val in enumerate(row):
            ref = f"{_col_letter(c_idx)}{r_idx}"
            style_attr = ' s="1"' if r_idx == 1 else ""
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                parts.append(f'<c r="{ref}"{style_attr}><v>{val}</v></c>')
            else:
                txt = xml_escape(str(val if val is not None else ""))
                parts.append(f'<c r="{ref}" t="inlineStr"{style_attr}><is><t>{txt}</t></is></c>')
        parts.append("</row>")
    parts.append("</sheetData></worksheet>")
    return "".join(parts)


def export_timetable_xlsx(
    institution_name: str,
    version_info: Dict[str, Any],
    entries: List[Dict[str, Any]],
    conflicts: List[Dict[str, Any]],
    timeslots: List[Dict[str, Any]],
    working_days: List[str],
) -> bytes:
    """Creates a multi-sheet OOXML .xlsx workbook with Overview, Timetable, Teachers, Rooms, Conflicts."""
    overview_rows = [
        ["Metric", "Value"],
        ["Institution", institution_name],
        ["Timetable Name", version_info.get("name", "Timetable")],
        ["Version", version_info.get("version_number", 1)],
        ["Lifecycle Status", version_info.get("status", "DRAFT")],
        ["Solver Status", version_info.get("solver_status", "OPTIMAL")],
        ["Total Scheduled Classes", len(entries)],
        ["Active Conflicts", len(conflicts)],
        ["Exported At", datetime.now().strftime("%Y-%m-%d %H:%M:%S")],
    ]

    schedule_rows = [
        ["Day", "Period", "Time Slot", "Section", "Department", "Subject Code", "Subject Name", "Teacher", "Room", "Room Type", "Practical"]
    ]
    day_order = {d.lower(): i for i, d in enumerate(working_days)}
    sorted_entries = sorted(entries, key=lambda e: (day_order.get((e.get("day") or "").lower(), 99), int(e.get("period_index") or 0), e.get("section_name") or ""))
    for e in sorted_entries:
        schedule_rows.append([
            e.get("day", ""),
            int(e.get("period_index") or 0) + 1,
            e.get("slot_time", ""),
            e.get("section_name", ""),
            e.get("department_name", ""),
            e.get("subject_code", ""),
            e.get("subject_name", ""),
            e.get("teacher_name", ""),
            e.get("room_id", ""),
            e.get("room_type", ""),
            "Yes" if e.get("is_practical") else "No",
        ])

    t_counts = defaultdict(int)
    t_days = defaultdict(set)
    for e in entries:
        t_counts[e["teacher_name"]] += 1
        t_days[e["teacher_name"]].add(e["day"])
    teacher_rows = [["Teacher", "Weekly Classes", "Active Days"]]
    for t in sorted(t_counts.keys()):
        teacher_rows.append([t, t_counts[t], len(t_days[t])])

    r_counts = defaultdict(int)
    r_types = {}
    for e in entries:
        r_counts[e["room_id"]] += 1
        r_types[e["room_id"]] = e.get("room_type") or "Classroom"
    teaching_cnt = len([ts for ts in timeslots if (ts.get("type") or "Teaching").lower() == "teaching"])
    cap_total = max(1, len(working_days) * teaching_cnt)
    room_rows = [["Room / Lab", "Type", "Scheduled Periods", "Weekly Capacity", "Utilization %"]]
    for r in sorted(r_counts.keys()):
        room_rows.append([r, r_types[r], r_counts[r], cap_total, round((r_counts[r] / cap_total) * 100, 1)])

    conflict_rows = [["Severity", "Type", "Day", "Time Slot", "Entity", "Description", "Suggestion"]]
    for c in conflicts:
        conflict_rows.append([
            c.get("severity", "ERROR"),
            c.get("conflict_type", ""),
            c.get("day", ""),
            c.get("slot_time", ""),
            c.get("entity_ref", ""),
            c.get("description", ""),
            c.get("suggestion", ""),
        ])

    sheets = [
        ("Overview", overview_rows),
        ("Weekly Timetable", schedule_rows),
        ("Teacher Workload", teacher_rows),
        ("Room Utilization", room_rows),
        ("Conflicts", conflict_rows),
    ]

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        content_types = [
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">',
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>',
            '<Default Extension="xml" ContentType="application/xml"/>',
            '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>',
            '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>',
        ]
        wb_sheets = []
        wb_rels = [
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">',
            '<Relationship Id="rIdStyles" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>',
        ]
        for idx, (s_name, rows) in enumerate(sheets, 1):
            content_types.append(f'<Override PartName="/xl/worksheets/sheet{idx}.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>')
            wb_sheets.append(f'<sheet name="{xml_escape(s_name)}" sheetId="{idx}" r:id="rId{idx}"/>')
            wb_rels.append(f'<Relationship Id="rId{idx}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet{idx}.xml"/>')
            zf.writestr(f"xl/worksheets/sheet{idx}.xml", _build_sheet_xml(rows))

        content_types.append("</Types>")
        wb_rels.append("</Relationships>")

        zf.writestr("[Content_Types].xml", "".join(content_types))
        zf.writestr(
            "_rels/.rels",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
            "</Relationships>",
        )
        zf.writestr(
            "xl/workbook.xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            f"<sheets>{''.join(wb_sheets)}</sheets></workbook>",
        )
        zf.writestr("xl/_rels/workbook.xml.rels", "".join(wb_rels))
        zf.writestr(
            "xl/styles.xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            '<fonts count="2"><font><sz val="11"/><name val="Calibri"/></font><font><b/><sz val="11"/><name val="Calibri"/></font></fonts>'
            '<fills count="2"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="solid"><fgColor rgb="FFE8ECFF"/></patternFill></fill></fills>'
            '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
            '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
            '<cellXfs count="2"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
            '<xf numFmtId="0" fontId="1" fillId="1" borderId="0" xfId="0" applyFont="1" applyFill="1"/></cellXfs>'
            "</styleSheet>",
        )

    return buf.getvalue()
