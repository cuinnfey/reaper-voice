"""Preview objects. A Plan describes a bulk change and is applied only after confirm."""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field

from ..matching.tracks import DRUM_ORDER, ROLE_ORDER, is_folder, role_of, sort_key_in_role

ROLE_COLORS = {"drums": 0x1F77B4, "bass": 0x2CA02C, "guitars": 0xFF7F0E, "keys": 0x9467BD,
               "vocals": 0xD62728, "fx": 0x7F7F7F, "busses": 0x8C564B}


@dataclass
class Plan:
    kind: str
    summary: str
    payload: dict
    project_guid: str
    confirmed: bool = False
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])


class PlanStore:
    def __init__(self):
        self._plans: dict[str, Plan] = {}

    def add(self, plan: Plan) -> Plan:
        self._plans[plan.id] = plan
        return plan

    def get(self, plan_id: str) -> Plan | None:
        return self._plans.get(plan_id)

    def drop(self, plan_id: str) -> None:
        self._plans.pop(plan_id, None)


def organization_plan(tracks: list[dict], do: list[str]) -> dict:
    """Pure-Python heuristic: group by role, order roles, one folder per role with 2+ tracks."""
    existing_folders = {role_of(t["name"]): t for t in tracks if is_folder(t) and role_of(t["name"])}
    members: dict[str, list[dict]] = {}
    for t in tracks:
        if not is_folder(t):
            members.setdefault(role_of(t["name"]) or "other", []).append(t)
    order, before, after = [], [t["name"] for t in tracks], []
    do_order, do_folders, do_colors = "order" in do, "folders" in do, "colors" in do
    roles = [r for r in ROLE_ORDER if r in members] + (["other"] if "other" in members else [])
    if not do_order:  # keep original sequence of roles as first seen
        seen = []
        for t in tracks:
            r = role_of(t["name"]) or "other"
            if not is_folder(t) and r not in seen:
                seen.append(r)
        roles = seen
    for role in roles:
        ms = sorted(members[role], key=sort_key_in_role) if do_order and role == "drums" else \
            (sorted(members[role], key=lambda t: t.get("index", 0)))
        use_folder = do_folders and role != "other" and len(ms) >= 2
        color = ROLE_COLORS.get(role) if do_colors and role != "other" else None

        def entry(t, depth):
            e = {"guid": t["guid"], "depth": depth}
            if color is not None and not t.get("color"):
                e["color"] = color
            return e
        if use_folder:
            if role in existing_folders:
                f = existing_folders[role]
                order.append({"guid": f["guid"], "depth": 1, **({"color": color} if color is not None and not f.get("color") else {})})
                after.append(f["name"])
            else:
                order.append({"new_folder": role.title(), "depth": 1, **({"color": color} if color is not None else {})})
                after.append(role.title() + " (new folder)")
        for i, t in enumerate(ms):
            order.append(entry(t, -1 if use_folder and i == len(ms) - 1 else 0))
            after.append(t["name"])
    return {"order": order, "before": before, "after": after,
            "new_folders": [e["new_folder"] for e in order if "new_folder" in e]}
