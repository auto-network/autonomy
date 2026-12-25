"""One plan's page with invented figures: what GET /api/tokens/plan answers,
made by the code that answers it (plan.build). Writes plan_state.json beside
it; run it after a change here or there, from the repository's root."""
import json
import random
from pathlib import Path

from tools.dashboard.plugins.tokens import plan

NOW, SLOT, DAY = 1798056000, 900, 86400          # Wednesday 23 December 2026, 14:00 in Chicago
ENDS, RESET, NEW = NOW + 5 * DAY, NOW - 10 * 3600, NOW - 2 * DAY


def make():
    rnd, slots, points, used = random.Random(7), [], [], 24.0
    for at in range(NOW - 7 * DAY, NOW, SLOT):
        hour = (at - 6 * 3600) % DAY / 3600
        weight = round(rnd.uniform(.3, 1.7) * ((.10 if at < NEW else .55) if 8 <= hour < 23 else .02) * (1.4 if at >= RESET else 1), 3)
        slots.append([at, weight, round(weight * 20), 0])
        if at in (NEW, RESET):
            used = 0.0
            points.append({"at": at + 60, "used_percent": 0.0, "resets_at": ENDS if at >= NEW else ENDS - 7 * DAY})
        used += weight
        if not points or int(used) != points[-1]["used_percent"]:
            points.append({"at": at + SLOT - 30, "used_percent": float(int(used)), "resets_at": ENDS if at >= NEW else ENDS - 7 * DAY})
    reading = {"weekly_used_percent": points[-1]["used_percent"], "weekly_resets_at": ENDS, "weekly_fell_at": RESET + 60, "weekly_fell_to": 0.0}
    parts = [("Lending desk", .31), ("Garden website", .22), ("Volunteer rota", .17), ("Seed catalogue, with a title that is far too long for one line of a phone", .14)]
    who = [{"kind": "session", "id": f"auto-{i + 1}", "label": n, "weight": used * x} for i, (n, x) in enumerate(parts)]
    who.append({"kind": "use", "id": "librarian.disclosure_scanner", "label": "", "weight": used * .09})
    data = {"slots": slots, "who": who, "others": used * .07}
    return {"id": "a1", "name": "Work", "harness": "claude", "missing": [],
            **plan.build([{"label": "Desk", "machine_pub": "aa11" * 16, "data": data}], account={"reading": reading}, points=points, size=100.0, now=NOW,
                         label_of={"librarian.disclosure_scanner": "Checks for private information"}.get)}


if __name__ == "__main__":
    Path(__file__).with_name("plan_state.json").write_text(json.dumps(make(), separators=(",", ":")) + "\n")
