"""CSV import: rooms.csv and workload.csv -> DB records."""
import csv
import re
import io
import math
from collections import defaultdict

from backend.models import (db, Room, Faculty, Program, Enrollment, Section,
                             LabGroup, Subject, TeachingAssignment)
from backend.validators import normalize_room_name, RoomNameError


def _split_evenly(total, n):
    base = total // n
    rem = total % n
    return [base + 1] * rem + [base] * (n - rem)


_ROOM_HEADER_ALIASES = {
    "name": "name", "room": "name", "room_name": "name", "room_no": "name",
    "room_number": "name",
    "room_type": "room_type", "type": "room_type", "kind": "room_type",
    "capacity": "capacity", "seats": "capacity", "size": "capacity",
    "equipment_count": "equipment_count", "equipment": "equipment_count",
    "computers": "equipment_count", "systems": "equipment_count",
    "workstations": "equipment_count",
}
_ROOM_TYPE_ALIASES = {
    "theory": "theory", "classroom": "theory", "class": "theory",
    "lecture": "theory", "lecture hall": "theory", "hall": "theory",
    "seminar": "theory", "tutorial": "theory",
    "lab": "lab", "laboratory": "lab", "practical": "lab",
    "computer lab": "lab", "workshop": "lab",
}


def _norm_header(h):
    key = "_".join((h or "").strip().lower().replace("-", " ").split())
    return _ROOM_HEADER_ALIASES.get(key, key)


def _int_cell(raw, field):
    import re as _re
    m = _re.search(r"\d+", raw or "")
    if not m:
        raise ValueError(f"{field} must be a number, got '{(raw or '').strip()}'")
    return int(m.group())


def import_rooms_csv(file_storage, commit=True):
    text = file_storage.read().decode("utf-8-sig")
    reader = csv.DictReader(io.StringIO(text))
    created, updated, errors = 0, 0, []
    existing_by_key = {r.name.casefold(): r for r in Room.query.all()}
    for i, raw_row in enumerate(reader, start=2):
        row = {_norm_header(k): (v or "") for k, v in raw_row.items() if k is not None}
        if not any(v.strip() for v in row.values()):
            continue  # blank line
        try:
            if "name" not in row:
                raise KeyError("missing 'name' column")
            name = normalize_room_name(row["name"])
            rt_raw = " ".join(row.get("room_type", "").strip().lower().split())
            room_type = _ROOM_TYPE_ALIASES.get(rt_raw)
            if room_type is None and rt_raw.endswith("lab"):
                room_type = "lab"
            if room_type is None:
                raise ValueError(
                    f"room_type must be 'theory' or 'lab' (got '{rt_raw or 'blank'}')")
            capacity = _int_cell(row.get("capacity"), "capacity")
            if capacity <= 0:
                raise ValueError("capacity must be greater than 0")
            equip_raw = row.get("equipment_count", "").strip()
            equipment_count = _int_cell(equip_raw, "equipment_count") if equip_raw else None
        except (KeyError, ValueError, RoomNameError) as ex:
            msg = ex.args[0] if ex.args else str(ex)
            errors.append(f"Row {i}: {msg}")
            continue

        existing = existing_by_key.get(name.casefold())
        if existing:
            existing.room_type = room_type
            existing.capacity = capacity
            existing.equipment_count = equipment_count
            updated += 1
        else:
            room = Room(name=name, room_type=room_type, capacity=capacity,
                        equipment_count=equipment_count)
            db.session.add(room)
            existing_by_key[name.casefold()] = room
            created += 1
    if commit:
        db.session.commit()
    else:
        db.session.flush()
    return {"created": created, "updated": updated}, errors


def _truthy(v):
    return (v or "").strip().lower() in ("1", "y", "yes", "true", "elective")


def import_workload_csv(file_storage, cfg, commit=True):
    text = file_storage.read().decode("utf-8-sig")
    reader = csv.DictReader(io.StringIO(text))

    programs, enrollments, sections, subjects, faculty = {}, {}, {}, {}, {}
    lab_groups_by_section = {}
    counts = defaultdict(int)
    errors = []

    required = ["program", "year_label", "total_students", "faculty_name",
                "subject_code", "subject_name", "session_type", "periods_per_week", "block_length"]

    rows = list(reader)
    # A row with no section is a whole year (e.g. "BCA, Sem 5, 230 students"):
    # split it into sections A, B, C... of at most max_section_size students,
    # repeating the row (subject, teacher, hours) for every section.
    max_sec = max(1, int(getattr(cfg, "max_section_size", None) or 80))
    expanded = []
    for row in rows:
        if (row.get("section") or "").strip() == "" and (row.get("total_students") or "").strip().isdigit():
            total = int(row["total_students"])
            n_sec = max(1, math.ceil(total / max_sec))
            for size, letter in zip(_split_evenly(total, n_sec), "ABCDEFGHIJKLMNOPQRSTUVWXYZ"):
                name = f"{(row.get('program') or '').strip()} {(row.get('year_label') or '').strip()} {letter}".strip()
                expanded.append(dict(row, section=name, total_students=str(size)))
        else:
            expanded.append(row)
    rows = expanded
    # Lab groups come from lab equipment: a lab seats max_lab_group_size
    # students (40), so a bigger class is split into G1, G2, ... and every
    # group gets its own lab. Practical hours in a load sheet are the
    # teacher's TOTAL for the class ("Lab, 4 hrs" for 2 groups = one 2-hour
    # lab each); when that's less than one lab per group, every group
    # still gets one lab.
    min_blocks_by_section = {}

    for i, row in enumerate(rows, start=2):
        missing = [c for c in required if c not in row or row[c] is None or row[c].strip() == ""]
        if missing:
            errors.append(f"Row {i}: missing/empty column(s): {', '.join(missing)}")
            continue
        try:
            program_name = row["program"].strip()
            year_label = row["year_label"].strip()
            section_name = (row.get("section") or "").strip()
            if not section_name:
                raise ValueError("section is empty and total_students isn't a number")
            total_students = int(row["total_students"])
            faculty_name = row["faculty_name"].strip()
            faculty_type = (row.get("faculty_type") or "regular").strip() or "regular"
            subject_code = row["subject_code"].strip()
            subject_name = row["subject_name"].strip()
            session_type = row["session_type"].strip().lower()
            credits = int(row.get("credits") or 3)
            periods_per_week = int(row["periods_per_week"])
            block_length = int(row["block_length"])
            if session_type not in ("theory", "practical"):
                raise ValueError(f"session_type must be 'theory' or 'practical', got '{session_type}'")
            if block_length < 1 or block_length > periods_per_week:
                raise ValueError(f"block_length ({block_length}) can't exceed periods_per_week ({periods_per_week})")
        except ValueError as ex:
            errors.append(f"Row {i}: {ex}")
            continue

        # ---- Program ----
        prog = programs.get(program_name)
        if not prog:
            prog = Program.query.filter_by(name=program_name).first()
            if not prog:
                prog = Program(name=program_name)
                db.session.add(prog)
                db.session.flush()
                counts["programs"] += 1
            programs[program_name] = prog

        # ---- Enrollment (program + year) ----
        ekey = (prog.id, year_label)
        enr = enrollments.get(ekey)
        if not enr:
            enr = Enrollment.query.filter_by(program_id=prog.id, year_label=year_label).first()
            if not enr:
                enr = Enrollment(program_id=prog.id, year_label=year_label, total_students=0)
                db.session.add(enr)
                db.session.flush()
                counts["enrollments"] += 1
            enrollments[ekey] = enr

        # ---- Section (exact student count from the CSV, as given) ----
        skey = (enr.id, section_name)
        sec = sections.get(skey)
        if not sec:
            sec = Section.query.filter_by(enrollment_id=enr.id, name=section_name).first()
            if not sec:
                sec = Section(enrollment_id=enr.id, name=section_name, student_count=total_students,
                              is_elective=_truthy(row.get("elective")))
                db.session.add(sec)
                db.session.flush()
                enr.total_students = (enr.total_students or 0) + total_students
                counts["sections"] += 1
            sections[skey] = sec

        if sec.id not in lab_groups_by_section:
            existing_groups = LabGroup.query.filter_by(section_id=sec.id).all()
            if existing_groups:
                lab_groups_by_section[sec.id] = existing_groups
            else:
                n_groups = max(1, math.ceil(sec.student_count / cfg.max_lab_group_size))
                # Optional explicit 'lab_groups' column wins over the guess.
                explicit = (row.get("lab_groups") or "").strip()
                if explicit.isdigit() and int(explicit) >= 1:
                    n_groups = min(int(explicit), max(1, sec.student_count))
                sizes = _split_evenly(sec.student_count, n_groups)
                groups = []
                for gi, size in enumerate(sizes, start=1):
                    lg = LabGroup(section_id=sec.id, name=f"{sec.name}-G{gi}", student_count=size)
                    db.session.add(lg)
                    groups.append(lg)
                db.session.flush()
                counts["lab_groups"] += len(groups)
                lab_groups_by_section[sec.id] = groups

        # ---- Subject ----
        subkey = (enr.id, subject_code)
        subj = subjects.get(subkey)
        if not subj:
            subj = Subject.query.filter_by(enrollment_id=enr.id, code=subject_code).first()
            if not subj:
                subj = Subject(code=subject_code, name=subject_name, enrollment_id=enr.id, credits=credits)
                db.session.add(subj)
                db.session.flush()
                counts["subjects"] += 1
            subjects[subkey] = subj

        # ---- Faculty ----
        fac = faculty.get(faculty_name)
        if not fac:
            fac = Faculty.query.filter_by(name=faculty_name).first()
            if not fac:
                fac = Faculty(name=faculty_name, faculty_type=faculty_type)
                db.session.add(fac)
                db.session.flush()
                counts["faculty"] += 1
            faculty[faculty_name] = fac

        # ---- Teaching assignment(s) ----
        if session_type == "theory":
            exists = TeachingAssignment.query.filter_by(
                faculty_id=fac.id, subject_id=subj.id, session_type="theory", section_id=sec.id
            ).first()
            if not exists:
                db.session.add(TeachingAssignment(
                    faculty_id=fac.id, subject_id=subj.id, session_type="theory",
                    section_id=sec.id, periods_per_week=periods_per_week, block_length=block_length,
                ))
                counts["assignments"] += 1
        else:
            target = (row.get("lab_group") or "").strip().lower()
            if target in ("all", "whole", "section"):
                # One shared lab for the whole class (all groups together).
                exists = TeachingAssignment.query.filter_by(
                    faculty_id=fac.id, subject_id=subj.id, session_type="practical",
                    section_id=sec.id, lab_group_id=None).first()
                if not exists:
                    db.session.add(TeachingAssignment(
                        faculty_id=fac.id, subject_id=subj.id, session_type="practical",
                        section_id=sec.id, periods_per_week=periods_per_week,
                        block_length=min(block_length, periods_per_week)))
                    counts["assignments"] += 1
                continue
            groups = lab_groups_by_section[sec.id]
            if target:
                m = re.match(r"^(?:g|gp|group)?\s*(\d+)$", target)
                idx = int(m.group(1)) - 1 if m else -1
                if not 0 <= idx < len(groups):
                    errors.append(f"Row {i}: lab_group '{row.get('lab_group')}' doesn't exist "
                                  f"(this class has {len(groups)} lab group(s)).")
                    continue
                lg = groups[idx]
                exists = TeachingAssignment.query.filter_by(
                    faculty_id=fac.id, subject_id=subj.id, session_type="practical",
                    lab_group_id=lg.id).first()
                if not exists:
                    db.session.add(TeachingAssignment(
                        faculty_id=fac.id, subject_id=subj.id, session_type="practical",
                        lab_group_id=lg.id, periods_per_week=periods_per_week,
                        block_length=min(block_length, periods_per_week)))
                    counts["assignments"] += 1
                continue
            # Split the section's lab hours across its lab groups in whole
            # blocks (any odd remainder goes to the first group).
            blocks = periods_per_week // block_length
            remainder = periods_per_week - blocks * block_length
            share = []
            for gi in range(len(groups)):
                b = blocks // len(groups) + (1 if gi < blocks % len(groups) else 0)
                share.append(b * block_length + (remainder if gi == 0 else 0))
            if blocks < len(groups):
                # Fewer blocks than groups (rare: groups were made for a
                # bigger practical): every group still gets its lab.
                share = [periods_per_week] * len(groups)
            for lg, ppw in zip(groups, share):
                if ppw <= 0:
                    continue
                exists = TeachingAssignment.query.filter_by(
                    faculty_id=fac.id, subject_id=subj.id, session_type="practical", lab_group_id=lg.id
                ).first()
                if not exists:
                    db.session.add(TeachingAssignment(
                        faculty_id=fac.id, subject_id=subj.id, session_type="practical",
                        lab_group_id=lg.id, periods_per_week=ppw,
                        block_length=min(block_length, ppw),
                    ))
                    counts["assignments"] += 1

    if commit:
        db.session.commit()
    else:
        db.session.flush()
    return dict(counts), errors
