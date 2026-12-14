"""Institutional practical-list PDF generator in Gujarat Vidyapith monochrome format."""
from __future__ import annotations

import html
import os
import re
from io import BytesIO
from typing import Any

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_LEFT, TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import Image, KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from apps.academics.models import Assignment, Practical, Subject
from apps.accounts.models import Student

COLOR_TEXT = colors.black
COLOR_LINE = colors.black
COLOR_BG = colors.white

INST_NAME_STYLE = ParagraphStyle("InstName", fontName="Helvetica-Bold", fontSize=13, leading=16, alignment=TA_CENTER, textColor=COLOR_TEXT)
DEPT_NAME_STYLE = ParagraphStyle("DeptName", fontName="Helvetica-Bold", fontSize=11, leading=14, alignment=TA_CENTER, textColor=COLOR_TEXT)
HDR_FIELD_L = ParagraphStyle("HdrFieldL", fontName="Helvetica", fontSize=8.5, leading=11, alignment=TA_LEFT, textColor=COLOR_TEXT)
HDR_FIELD_C = ParagraphStyle("HdrFieldC", fontName="Helvetica", fontSize=8.5, leading=11, alignment=TA_CENTER, textColor=COLOR_TEXT)
HDR_FIELD_R = ParagraphStyle("HdrFieldR", fontName="Helvetica", fontSize=8.5, leading=11, alignment=TA_RIGHT, textColor=COLOR_TEXT)
UNIT_TITLE_STYLE = ParagraphStyle("UnitTitle", fontName="Helvetica-Bold", fontSize=11, leading=14, alignment=TA_CENTER, spaceBefore=4, spaceAfter=4, textColor=COLOR_TEXT)
TBL_HDR_STYLE = ParagraphStyle("TblHdr", fontName="Helvetica-Bold", fontSize=8, leading=10, alignment=TA_CENTER, textColor=COLOR_TEXT)
ACTIVITY_TITLE = ParagraphStyle("ActTitle", fontName="Helvetica-Bold", fontSize=8, leading=10.5, spaceAfter=2, textColor=COLOR_TEXT)
ACTIVITY_BODY = ParagraphStyle("ActBody", fontName="Helvetica", fontSize=7.5, leading=9.5, spaceAfter=1, textColor=COLOR_TEXT)
ACTIVITY_BULLET_1 = ParagraphStyle("ActB1", parent=ACTIVITY_BODY, leftIndent=10, firstLineIndent=-6, spaceAfter=1)
ACTIVITY_BULLET_2 = ParagraphStyle("ActB2", parent=ACTIVITY_BODY, leftIndent=18, firstLineIndent=-6, spaceAfter=1)
ACTIVITY_CODE = ParagraphStyle("ActCode", parent=ACTIVITY_BODY, fontName="Courier", fontSize=7, leading=8.5, leftIndent=8, spaceAfter=0.5)
CELL_CENTER = ParagraphStyle("CellCenter", fontName="Helvetica", fontSize=7.5, leading=9.5, alignment=TA_CENTER, textColor=COLOR_TEXT)
CELL_CENTER_BOLD = ParagraphStyle("CellCenterBold", fontName="Helvetica-Bold", fontSize=8, leading=10, alignment=TA_CENTER, textColor=COLOR_TEXT)
GRADE_HDR_STYLE = ParagraphStyle("GradeHdr", fontName="Helvetica-Bold", fontSize=8.5, leading=11, alignment=TA_CENTER, textColor=COLOR_TEXT)
GRADE_CELL_STYLE = ParagraphStyle("GradeCell", fontName="Helvetica", fontSize=8, leading=10.5, alignment=TA_CENTER, textColor=COLOR_TEXT)
SIGN_TEXT_STYLE = ParagraphStyle("SignText", fontName="Helvetica-Bold", fontSize=7, leading=9, alignment=TA_CENTER, textColor=COLOR_TEXT)
SIGN_DATE_STYLE = ParagraphStyle("SignDate", fontName="Helvetica", fontSize=6.5, leading=8, alignment=TA_CENTER, textColor=COLOR_TEXT)

BOX_DRAWING_MAP = {
    "├── ": "+-- ", "└── ": "\\-- ", "├──": "+--", "└──": "\\--",
    "│   ": "|   ", "│  ": "|  ", "│ ": "| ", "│": "|",
    "─": "-", "┌": "+", "└": "\\", "├": "+", "┬": "+", "┴": "+", "┼": "+",
}
ACTION_VERBS = {
    "create", "generate", "read", "display", "validate", "write", "accept", "identify", "check",
    "update", "implement", "define", "show", "calculate", "print", "import", "test", "configure",
    "setup", "install", "build", "develop", "load", "parse", "convert", "add", "remove", "delete",
    "modify", "extract", "save", "execute", "run", "prepare", "design", "verify", "demonstrate", "apply",
}
INTRO_PROMPTS = (
    "the application should", "the program should", "the project should", "perform the following",
    "follow the structure", "following tasks", "instructions:", "requirements:", "steps:", "procedure:",
)


def _format_signer_name(full_name: str) -> str:
    if not full_name:
        return "Faculty"
    cleaned_str = re.sub(r"\(.*?\)", "", full_name).strip()
    ignored = {"shri", "smt", "dr", "dr.", "prof", "prof.", "mr", "mr.", "mrs", "mrs.", "ms", "ms.", "admin", "administrator", "faculty", "user"}
    meaningful = [w for w in cleaned_str.split() if w.lower() not in ignored]
    if not meaningful:
        m = re.search(r"\((.*?)\)", full_name)
        return m.group(1).split(".")[0].capitalize() if m else "Faculty"
    return meaningful[0] if len(meaningful) == 1 else f"{meaningful[0]} {meaningful[-1]}"


class _NumberedCanvas(Canvas):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._saved_page_states: list[dict] = []

    def showPage(self):
        self._saved_page_states.append(dict(self.__dict__))
        self._startPage()

    def save(self):
        for state in self._saved_page_states:
            self.__dict__.update(state)
            self.setFont("Helvetica", 9)
            self.setFillColor(COLOR_TEXT)
            self.drawCentredString(A4[0] / 2, 18, str(self._pageNumber))
            Canvas.showPage(self)
        Canvas.save(self)


def _safe_xml(text: str) -> str:
    if not text:
        return ""
    s = html.escape(text, quote=False)
    for tag in ("b", "i"):
        s = s.replace(f"&lt;{tag}&gt;", f"<{tag}>").replace(f"&lt;/{tag}&gt;", f"</{tag}>")
    s = s.replace("&lt;br/&gt;", "<br/>").replace("&lt;br&gt;", "<br/>")
    return s


def _clean_box_chars(text: str) -> str:
    for k, v in BOX_DRAWING_MAP.items():
        text = text.replace(k, v)
    return text


def _build_activity_cell(practical: Practical) -> list:
    parts: list = []
    title = (practical.title or "").strip()
    description = (practical.description or "").strip()
    title_rendered = False
    if title and not description.startswith(title):
        parts.append(Paragraph(f"<b>{_safe_xml(title)}</b>", ACTIVITY_TITLE))
        title_rendered = True

    if description:
        lines: list[str] = []
        for l in description.splitlines():
            if len(l) > 350 and not any(c in l for c in ("├", "└", "│", "+-", "|-")):
                lines.extend(s for s in re.split(r"(?<=\.)\s+", l) if s)
            else:
                lines.append(l)

        in_tree_block = False
        in_sub_items = False
        for line_idx, raw_line in enumerate(lines):
            stripped = raw_line.strip()
            if not stripped:
                in_sub_items = False
                parts.append(Spacer(1, 2))
                continue
            leading = len(raw_line) - len(raw_line.lstrip(" "))
            if "\t" in raw_line[:leading]:
                leading += raw_line[:leading].count("\t") * 3
            cleaned = _clean_box_chars(raw_line)
            cleaned_stripped = cleaned.strip()

            has_box = any(c in raw_line for c in ("├", "└", "│", "─", "┌", "┬", "┴", "┼"))
            is_branch = cleaned_stripped.startswith(("+--", "|--", "\\--", "| ", "|", "+-", "\\-"))
            is_cli = cleaned_stripped.startswith(("$ ", "> ", "# ", "python ", "npm ", "pip ", "git ", "node "))
            is_root = stripped.endswith("/") and len(stripped.split()) == 1 and not any(stripped.lower().startswith(v) for v in ACTION_VERBS)

            if has_box or is_branch or is_cli or is_root or (in_tree_block and (stripped.endswith("/") or ("." in stripped and " " not in stripped))):
                in_tree_block = True
                in_sub_items = False
                parts.append(Paragraph(_safe_xml(cleaned.rstrip()), ACTIVITY_CODE))
                continue
            in_tree_block = False

            if line_idx == 0 and not title_rendered:
                parts.append(Paragraph(f"<b>{_safe_xml(stripped)}</b>", ACTIVITY_TITLE))
                title_rendered = True
                continue

            bullet_match = re.match(r"^([•●○■▪▫–—⁃\-\*\+]|&bull;)\s*(.*)$", stripped)
            num_match = re.match(r"^(\d+|[a-zA-Z]|[ivxIVX]+)[\.\)]\s*(.*)$", stripped)
            if bullet_match:
                content = bullet_match.group(2).strip()
                style = ACTIVITY_BULLET_2 if (leading >= 4 or in_sub_items) else ACTIVITY_BULLET_1
                parts.append(Paragraph(f"&bull;&nbsp;&nbsp;{_safe_xml(content)}", style))
                in_sub_items = content.endswith(":")
                continue
            if num_match:
                prefix, content = num_match.group(1), num_match.group(2).strip()
                style = ACTIVITY_BULLET_2 if (leading >= 4 or in_sub_items) else ACTIVITY_BULLET_1
                parts.append(Paragraph(f"{_safe_xml(prefix)}.&nbsp;&nbsp;{_safe_xml(content)}", style))
                in_sub_items = content.endswith(":")
                continue
            if leading >= 2:
                parts.append(Paragraph(f"&bull;&nbsp;&nbsp;{_safe_xml(stripped)}", ACTIVITY_BULLET_2))
                continue
            if any(p in stripped.lower() for p in INTRO_PROMPTS):
                in_sub_items = False
                parts.append(Paragraph(_safe_xml(stripped), ACTIVITY_BODY))
                continue

            first_word = stripped.split()[0].rstrip(":,.;").lower() if stripped.split() else ""
            ends_with_colon = stripped.endswith(":")
            if in_sub_items and first_word not in ACTION_VERBS and not ends_with_colon:
                parts.append(Paragraph(f"&bull;&nbsp;&nbsp;{_safe_xml(stripped)}", ACTIVITY_BULLET_2))
                continue
            if line_idx > 0 and (first_word in ACTION_VERBS or ends_with_colon):
                parts.append(Paragraph(f"&bull;&nbsp;&nbsp;{_safe_xml(stripped)}", ACTIVITY_BULLET_1))
                in_sub_items = ends_with_colon
                continue
            parts.append(Paragraph(_safe_xml(stripped), ACTIVITY_BODY))

    outcome = (practical.learning_outcome or "").strip()
    if outcome:
        outcome_style = ParagraphStyle("Outcome", parent=ACTIVITY_BODY, fontName="Helvetica-Oblique", leftIndent=0, spaceBefore=2)
        parts.append(Paragraph(f"<i>Outcome: {_safe_xml(outcome)}</i>", outcome_style))
    return parts if parts else [Paragraph("—", ACTIVITY_BODY)]


def _measure_activity_cell_height(flowables: list, col_width: float = 228.0) -> float:
    if not flowables:
        return 6.0
    probe = Table([[flowables]], colWidths=[col_width])
    probe.setStyle(TableStyle([
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ("LEFTPADDING", (0, 0), (-1, -1), 4),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
    ]))
    _, height = probe.wrap(col_width, 99999)
    return float(height)


def _chunk_activity_flowables(flowables: list, max_height: float = 735.0, col_width: float = 228.0) -> list[list]:
    if not flowables:
        return [[]]
    if _measure_activity_cell_height(flowables, col_width) <= max_height:
        return [flowables]

    inner_width = max(col_width - 8.0, 50.0)
    chunks: list[list] = []
    current: list = []
    cur_h = 6.0
    for f in flowables:
        try:
            _, h = f.wrap(inner_width, 99999)
            fh = h + max(getattr(f, "getSpaceAfter", lambda: 0)(), getattr(f, "getSpaceBefore", lambda: 0)())
        except Exception:
            fh = 10.0
        candidate = current + [f]
        would_exceed = cur_h + fh > max_height
        if not would_exceed and cur_h + fh > max_height - 25.0:
            would_exceed = _measure_activity_cell_height(candidate, col_width) > max_height
        if current and would_exceed:
            chunks.append(current)
            if isinstance(f, Spacer):
                current, cur_h = [], 6.0
            else:
                current, cur_h = [f], 6.0 + fh
        else:
            current = candidate
            cur_h += fh
    if current:
        chunks.append(current)
    return chunks if chunks else [flowables]


def _build_header_box(cfg: dict, enrollment_no: str, inner_width: float) -> Table:
    enrollment_val = f" {enrollment_no}" if enrollment_no else "________________"
    col_widths = [185, 135, inner_width - 185 - 135]
    rows = [
        [Paragraph(f"<b>{_safe_xml(cfg.get('institution_name') or 'Gujarat Vidyapith')}</b>", INST_NAME_STYLE), "", ""],
        [Paragraph(f"<b>{_safe_xml(cfg.get('department_name') or 'Department of Computer Science')}</b>", DEPT_NAME_STYLE), "", ""],
        [
            Paragraph(f"<b>Course :</b> {_safe_xml(cfg.get('course_name', ''))}", HDR_FIELD_L),
            Paragraph(f"<b>Year :</b> {_safe_xml(cfg.get('academic_year') or '2026-27')}", HDR_FIELD_C),
            Paragraph(f"<b>Subject Teacher :</b> {_safe_xml(cfg.get('subject_teacher', ''))}", HDR_FIELD_R),
        ],
        [
            Paragraph(f"<b>Sub :</b> {_safe_xml(cfg.get('subject_title', ''))}", HDR_FIELD_L),
            "",
            Paragraph(f"<b>Student Enrollment No.:</b>{_safe_xml(enrollment_val)}", HDR_FIELD_R),
        ],
    ]
    table = Table(rows, colWidths=col_widths, repeatRows=0)
    table.setStyle(TableStyle([
        ("BOX", (0, 0), (-1, -1), 0.75, COLOR_LINE),
        ("SPAN", (0, 0), (2, 0)), ("SPAN", (0, 1), (2, 1)), ("SPAN", (0, 3), (1, 3)),
        ("LINEBELOW", (0, 0), (2, 0), 0.5, COLOR_LINE),
        ("LINEBELOW", (0, 1), (2, 1), 0.5, COLOR_LINE),
        ("LINEBELOW", (0, 2), (2, 2), 0.5, COLOR_LINE),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 2.5), ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5),
        ("LEFTPADDING", (0, 0), (-1, -1), 6), ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ("BACKGROUND", (0, 0), (-1, -1), COLOR_BG),
    ]))
    return table


def _build_grade_scheme_table() -> Table:
    rows = [
        [Paragraph("Grade", GRADE_HDR_STYLE), Paragraph("Marks", GRADE_HDR_STYLE)],
        [Paragraph("A", GRADE_CELL_STYLE), Paragraph("18 - 20", GRADE_CELL_STYLE)],
        [Paragraph("B", GRADE_CELL_STYLE), Paragraph("14 - 17", GRADE_CELL_STYLE)],
        [Paragraph("C", GRADE_CELL_STYLE), Paragraph("11 - 13", GRADE_CELL_STYLE)],
        [Paragraph("D", GRADE_CELL_STYLE), Paragraph("8 - 10", GRADE_CELL_STYLE)],
        [Paragraph("E", GRADE_CELL_STYLE), Paragraph("5 - 7", GRADE_CELL_STYLE)],
        [Paragraph("F", GRADE_CELL_STYLE), Paragraph("1 - 4", GRADE_CELL_STYLE)],
        [Paragraph("S", GRADE_CELL_STYLE), Paragraph("Absent", GRADE_CELL_STYLE)],
    ]
    t = Table(rows, colWidths=[70, 95])
    t.setStyle(TableStyle([
        ("BOX", (0, 0), (-1, -1), 0.75, COLOR_LINE),
        ("INNERGRID", (0, 0), (-1, -1), 0.5, COLOR_LINE),
        ("BACKGROUND", (0, 0), (-1, -1), COLOR_BG),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 2.5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5),
    ]))
    return t


def _build_practicals_table(practicals, assignments_by_practical, evaluations_by_practical, header_cfg, page_width: float):
    col_widths = [46, 228, 50, 56, 52, 70, 36.5]
    header_row = [
        Paragraph("Practical<br/>No.", TBL_HDR_STYLE),
        Paragraph("Lab Activity", TBL_HDR_STYLE),
        Paragraph("Date<br/>Assigned", TBL_HDR_STYLE),
        Paragraph("Date<br/>Submission", TBL_HDR_STYLE),
        Paragraph("Sign", TBL_HDR_STYLE),
        Paragraph("Remarks", TBL_HDR_STYLE),
        Paragraph("Grade", TBL_HDR_STYLE),
    ]

    def _fmt_date(d) -> str:
        if d is None:
            return ""
        try:
            return f"{d.day}/{d.month}/{d.year}"
        except Exception:
            return str(d)

    unit_names = [p.unit_name.strip() for p in practicals if p.unit_name and p.unit_name.strip()]
    primary_unit = unit_names[0] if unit_names else ""
    multiple_units = len(set(unit_names)) > 1

    all_rows: list = [header_row]
    last_unit: str | None = None

    for p in sorted(practicals, key=lambda x: x.practical_number):
        current_unit = (p.unit_name or "").strip()
        if multiple_units and current_unit and current_unit != last_unit and last_unit is not None:
            all_rows.append([Paragraph(f"<b>{_safe_xml(current_unit)}</b>", TBL_HDR_STYLE), "", "", "", "", "", ""])
            last_unit = current_unit
        if last_unit is None and current_unit:
            last_unit = current_unit

        pcode = (p.practical_code or "").strip() or f"P{p.practical_number}"
        assigned_dt = _fmt_date(p.assigned_date)
        asgn = assignments_by_practical.get(p.id)
        if asgn:
            if not assigned_dt and asgn.assigned_at:
                assigned_dt = _fmt_date(asgn.assigned_at.date())
            sub = getattr(asgn, "submission", None)
            submission_dt = _fmt_date(sub.submitted_at.date()) if (sub and sub.submitted_at) else _fmt_date(p.submission_date)
        else:
            submission_dt = _fmt_date(p.submission_date)

        ev = evaluations_by_practical.get(p.id)
        if ev and ev.published:
            grade_val = ev.grade or ""
            remarks_val = ev.remarks or ""
            eval_dt = ev.evaluated_at.date() if ev.evaluated_at else None
            grading_date = _fmt_date(eval_dt) or _fmt_date(p.submission_date)
            evaluator_user = getattr(ev, "evaluator", None)
            if header_cfg and getattr(header_cfg, "subject_teacher", None) and header_cfg.subject_teacher.strip():
                signer_full = header_cfg.subject_teacher.strip()
            elif evaluator_user and evaluator_user.full_name:
                signer_full = evaluator_user.full_name.strip()
            else:
                signer_full = "Faculty"
            signer_display = _format_signer_name(signer_full)

            sig_path = None
            if header_cfg and header_cfg.signature_image_path and os.path.isfile(header_cfg.signature_image_path):
                sig_path = header_cfg.signature_image_path
            elif evaluator_user and getattr(evaluator_user, "signature_image_path", None) and os.path.isfile(evaluator_user.signature_image_path):
                sig_path = evaluator_user.signature_image_path

            if sig_path:
                try:
                    sign_cell = [
                        Image(sig_path, width=38, height=18),
                        Spacer(1, 1),
                        Paragraph(f"<font size=6.5>{_safe_xml(grading_date)}</font>", SIGN_DATE_STYLE),
                    ]
                except Exception:
                    sign_cell = [Paragraph(f"<b>{_safe_xml(signer_display)}</b>", SIGN_TEXT_STYLE), Paragraph(_safe_xml(grading_date), SIGN_DATE_STYLE)]
            else:
                sign_cell = [Paragraph(f"<b>{_safe_xml(signer_display)}</b>", SIGN_TEXT_STYLE), Paragraph(_safe_xml(grading_date), SIGN_DATE_STYLE)]
        else:
            grade_val, remarks_val = "", ""
            sign_cell = Paragraph("", CELL_CENTER)

        chunks = _chunk_activity_flowables(_build_activity_cell(p), max_height=735.0, col_width=col_widths[1])
        for c_idx, chunk in enumerate(chunks):
            is_first = (c_idx == 0)
            is_last = (c_idx == len(chunks) - 1)
            all_rows.append([
                Paragraph(f"<b>{_safe_xml(pcode)}</b>", CELL_CENTER_BOLD) if is_first else Paragraph(f"<font size=6.5><b>{_safe_xml(pcode)}</b><br/>(cont.)</font>", CELL_CENTER),
                chunk,
                Paragraph(_safe_xml(assigned_dt), CELL_CENTER) if is_first else Paragraph("", CELL_CENTER),
                Paragraph(_safe_xml(submission_dt), CELL_CENTER) if is_last else Paragraph("", CELL_CENTER),
                sign_cell if is_last else Paragraph("", CELL_CENTER),
                Paragraph(_safe_xml(remarks_val), CELL_CENTER) if is_last else Paragraph("", CELL_CENTER),
                Paragraph(f"<b>{_safe_xml(grade_val)}</b>" if grade_val else "", CELL_CENTER) if is_last else Paragraph("", CELL_CENTER),
            ])

    table = Table(all_rows, colWidths=col_widths, repeatRows=1, splitByRow=True)
    ts = TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), COLOR_BG), ("TEXTCOLOR", (0, 0), (-1, -1), COLOR_TEXT),
        ("BOX", (0, 0), (-1, -1), 0.75, COLOR_LINE), ("INNERGRID", (0, 0), (-1, -1), 0.5, COLOR_LINE),
        ("VALIGN", (0, 0), (-1, 0), "MIDDLE"), ("ALIGN", (0, 0), (-1, 0), "CENTER"),
        ("VALIGN", (0, 1), (0, -1), "MIDDLE"), ("VALIGN", (1, 1), (1, -1), "TOP"),
        ("VALIGN", (2, 1), (6, -1), "MIDDLE"),
        ("ALIGN", (0, 1), (0, -1), "CENTER"), ("ALIGN", (1, 1), (1, -1), "LEFT"), ("ALIGN", (2, 1), (6, -1), "CENTER"),
        ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ("LEFTPADDING", (0, 0), (-1, -1), 4), ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ("LEFTPADDING", (0, 0), (-1, 0), 2), ("RIGHTPADDING", (0, 0), (-1, 0), 2),
    ])
    for idx, r in enumerate(all_rows):
        if idx > 0 and len(r) == 7 and r[1] == "" and r[2] == "":
            ts.add("SPAN", (0, idx), (-1, idx))
            ts.add("ALIGN", (0, idx), (-1, idx), "CENTER")
            ts.add("VALIGN", (0, idx), (-1, idx), "MIDDLE")
    table.setStyle(ts)
    return table, primary_unit


def generate_practical_list_pdf(subject_id: int, student_id: int | None = None) -> BytesIO:
    subject = Subject.objects.select_related("department", "program", "header_config").filter(id=subject_id).first()
    if not subject:
        raise ValueError(f"Subject with id={subject_id} not found.")

    header_cfg = getattr(subject, "header_config", None)
    cfg = {
        "institution_name": header_cfg.institution_name if header_cfg else "Gujarat Vidyapith",
        "department_name": header_cfg.department_name if header_cfg else (subject.department.name if subject.department else "Department of Computer Science"),
        "course_name": header_cfg.course_name if header_cfg else f"{subject.program.code if subject.program else ''} Semester-{subject.semester}",
        "academic_year": header_cfg.academic_year if header_cfg else "2026-27",
        "subject_teacher": header_cfg.subject_teacher if header_cfg else "",
        "subject_title": header_cfg.subject_title if header_cfg else subject.name,
    }

    enrollment_no = ""
    student_obj = None
    if student_id is not None:
        student_obj = Student.objects.filter(id=student_id).first()
        if student_obj:
            enrollment_no = student_obj.enrollment_no

    practicals = list(Practical.objects.filter(subject_id=subject_id).order_by("practical_number"))
    if not practicals:
        raise ValueError(f"No practicals found for subject id={subject_id}.")

    assignments_by_practical: dict[int, Any] = {}
    evaluations_by_practical: dict[int, Any] = {}
    if student_obj:
        asgns = Assignment.objects.select_related(
            "submission", "submission__evaluation", "submission__evaluation__evaluator"
        ).filter(student=student_obj, practical__subject_id=subject_id)
        for a in asgns:
            assignments_by_practical[a.practical_id] = a
            sub = getattr(a, "submission", None)
            if sub and hasattr(sub, "evaluation") and sub.evaluation is not None:
                evaluations_by_practical[a.practical_id] = sub.evaluation

    output = BytesIO()
    margin = 28.35
    page_w, _ = A4
    inner_w = page_w - 2 * margin
    doc = SimpleDocTemplate(
        output,
        pagesize=A4,
        leftMargin=margin,
        rightMargin=margin,
        topMargin=margin,
        bottomMargin=margin,
        title=f"Practical List — {subject.name}",
        author=cfg["subject_teacher"] or "Faculty",
    )

    story: list = [_build_header_box(cfg, enrollment_no, inner_w)]
    prac_table, unit_title = _build_practicals_table(
        practicals, assignments_by_practical, evaluations_by_practical, header_cfg, inner_w
    )
    if unit_title:
        story.append(Paragraph(f"<b>{_safe_xml(unit_title)}</b>", UNIT_TITLE_STYLE))
    else:
        story.append(Spacer(1, 6))
    story.append(prac_table)
    story.append(Spacer(1, 14))

    outer_table = Table([[_build_grade_scheme_table()]], colWidths=[inner_w])
    outer_table.setStyle(TableStyle([("ALIGN", (0, 0), (-1, -1), "CENTER"), ("VALIGN", (0, 0), (-1, -1), "TOP")]))
    story.append(KeepTogether([outer_table]))

    doc.build(story, canvasmaker=_NumberedCanvas)
    output.seek(0)
    return output


def generate_blank_master_pdf(subject_id: int) -> BytesIO:
    return generate_practical_list_pdf(subject_id=subject_id, student_id=None)
