"""Automatic home rooms: every regular class gets one theory room where all
of its theory lectures happen (students stay put, teachers move).

Rules (from the v8 department spec):
- a class's theory is always in its home room;
- the room is free for anyone else whenever its class isn't in it;
- rooms are only shared between classes when there are more classes than
  rooms that fit them, and then only while the combined theory hours leave
  slack in the week.

Classes that already have a home room keep it. Elective/track classes and
classes with no theory get none (their students come from several classes).
"""
from collections import defaultdict


def plan_home_rooms(sections, theory_hours, rooms, slots_per_week, fill=0.8):
    """Return {section_id: room_id} for sections that need a home room.

    sections: objects with id, student_count, is_elective,
              preferred_theory_room_id.
    theory_hours: {section_id: theory periods per week}.
    rooms: objects with id, room_type, capacity.
    """
    theory_rooms = sorted((r for r in rooms if r.room_type == "theory"),
                          key=lambda r: (r.capacity or 0, str(r.id)))
    load = defaultdict(int)
    for s in sections:
        rid = getattr(s, "preferred_theory_room_id", None)
        if rid:
            load[rid] += theory_hours.get(s.id, 0)
    limit = int(slots_per_week * fill)
    plan = {}
    todo = [s for s in sections
            if not getattr(s, "preferred_theory_room_id", None)
            and not getattr(s, "is_elective", False)
            and theory_hours.get(s.id, 0) > 0]
    # Biggest classes first: they have the fewest rooms that fit.
    todo.sort(key=lambda s: (-(s.student_count or 0), -theory_hours.get(s.id, 0), s.id))
    for s in todo:
        need = theory_hours[s.id]
        fits = [r for r in theory_rooms if (r.capacity or 0) >= (s.student_count or 0)]
        if not fits:
            continue  # no room big enough: leave it free to use any room
        free = [r for r in fits if load[r.id] == 0]
        if free:
            room = free[0]  # smallest unused room that fits
        else:
            shareable = [r for r in fits if load[r.id] + need <= limit]
            if not shareable:
                continue
            room = min(shareable, key=lambda r: (load[r.id], r.capacity or 0))
        plan[s.id] = room.id
        load[room.id] += need
    return plan
