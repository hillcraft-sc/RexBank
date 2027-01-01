"""A savings plan: how much to set aside each month, and which goal gets it.

Takes the goals that need money (save-up and pay-off goals, not monthly-payment goals),
and an amount the household can set aside each month, then:

  1. Goals with a target date come first, earliest date first, each getting what it needs
     to arrive on time: (amount still to go) / (months left).
  2. Whatever is left is shared among the goals with no date, in proportion to what each
     still needs, never more than the goal needs.
  3. If the amount doesn't cover the dated goals, the plan says by how much it falls short
     and when each goal would really finish at what it gets.

One goal at a time (focus): instead of sharing the amount, it all goes to one goal until that goal is
reached, then to the next (dated goals by date, then the rest in their order). Each goal's finish date
counts the goals ahead of it, and a goal with a date that would arrive late says so. Soman & Zhao
(Journal of Marketing Research 2011) found one savings goal led to more saving than several, especially
for people who found saving hard; the choice is kept in settings (savings_focus).

The amount to start from: the saving amount in this month's Kakeibo plan if there is one,
otherwise what was left over on average in the last 3 full months. The what-if box on the
Goals tab changes it to see the effect. Everything is an estimate: it ignores interest and
assumes the same amount every month.
"""

import datetime

import goals as goals_mod
import insights
import settings


def focus_on(conn) -> bool:
    return settings.get(conn, "savings_focus") is True


def default_capacity(conn, advice: dict, today: datetime.date | None = None) -> tuple[float | None, str]:
    """(monthly amount, where it came from)."""
    today = today or datetime.date.today()
    row = conn.execute("SELECT savings_target FROM kakeibo_months WHERE month = ?", (insights.month_key(today),)).fetchone()
    if row and row["savings_target"]:
        return float(row["savings_target"]), "the saving amount in this month's Kakeibo plan"
    net = advice["summary"]["net"]["last3"]
    if net > 0:
        return round(net, -1) or round(net, 2), "what was left over on average in the last 3 full months"
    return None, "nothing left over lately, so enter an amount to try"


def build(goal_rows: list[dict], capacity: float | None, source: str = "", today: datetime.date | None = None,
          forecast: dict | None = None, focus: bool = False) -> dict:
    """The allocation. goal_rows are goals.status()["goals"]."""
    today = today or datetime.date.today()
    needy = [g for g in goal_rows if g["kind"] in ("save", "payoff") and (g.get("remaining") or 0) > 0.5
             and g["state"] != "done"]
    items = []
    for g in needy:
        due = g["target_date"]
        months_left = goals_mod._months_until(datetime.date.fromisoformat(due), today) if due else None
        need = None
        if due:
            need = g["remaining"] / months_left if months_left and months_left >= 0.5 else g["remaining"]
        items.append({"id": g["id"], "name": g["name"], "kind": g["kind"], "remaining": round(g["remaining"], 2),
                      "target_date": due, "needed": round(need, 2) if need is not None else None, "allocated": 0.0})
    if focus:
        return _focus(items, capacity, source, today, forecast)
    left = max(0.0, capacity or 0.0)
    dated = sorted((i for i in items if i["needed"] is not None), key=lambda i: i["target_date"])
    for i in dated:
        take = min(i["needed"], left)
        i["allocated"], left = round(take, 2), round(left - take, 2)
    undated = [i for i in items if i["needed"] is None]
    pool = sum(i["remaining"] for i in undated)
    spare = left
    for i in undated:
        if pool > 0 and spare > 0:
            take = min(i["remaining"], round(spare * i["remaining"] / pool, 2))
            i["allocated"] = take
            left = round(left - take, 2)
    required = round(sum(i["needed"] for i in dated), 2)
    for i in items:
        a = i["allocated"]
        if a > 0:
            months = i["remaining"] / a
            i["finish"] = (today + datetime.timedelta(days=months * 30.44)).isoformat()
            i["months"] = round(months, 1)
        else:
            i["finish"], i["months"] = None, None
        if i["needed"] is not None:
            i["on_time"] = a >= i["needed"] - 0.5
        i["status"] = ("on time" if i.get("on_time") else "short" if a > 0 and i["needed"] is not None else
                       "unfunded" if a <= 0 else "ok")
    notes = []
    if capacity is None or capacity <= 0:
        notes.append("Enter a monthly amount to see how it would be shared.")
    if dated and capacity is not None and capacity < required:
        notes.append(f"Goals with a date need {_m(required)} a month and you've set aside {_m(capacity)}: "
                     f"short by {_m(required - capacity)}. Move a date later, or find the difference.")
    if left > 0.5 and items:
        notes.append(f"{_m(left)} a month is left over after every goal is covered.")
    if not items:
        notes.append("No goals need money right now. Add a save-up or pay-off goal in Goals.")
    if forecast and forecast.get("below_threshold"):
        notes.append("Checking is forecast to dip below your buffer in the next few weeks: start the new transfers after it recovers.")
    return {"capacity": capacity, "source": source, "required": required, "left": round(max(0.0, left), 2),
            "items": items, "notes": notes, "focus": False}


def _focus(items: list[dict], capacity: float | None, source: str, today: datetime.date, forecast: dict | None) -> dict:
    """Everything to one goal at a time, in order: dated goals by date, then the rest."""
    order = sorted((i for i in items if i["target_date"]), key=lambda i: i["target_date"]) + [i for i in items if not i["target_date"]]
    cap = max(0.0, capacity or 0.0)
    done_by, left = 0.0, cap          # months until the goals so far are reached; money not yet given this month
    for n, i in enumerate(order):
        i["queue"] = n + 1
        take = min(i["remaining"], left)
        i["allocated"], left = round(take, 2), round(left - take, 2)
        if cap > 0:
            i["starts"] = (today + datetime.timedelta(days=done_by * 30.44)).isoformat()
            done_by += i["remaining"] / cap
            i["finish"] = (today + datetime.timedelta(days=done_by * 30.44)).isoformat()
            i["months"] = round(done_by, 1)
        else:
            i["starts"], i["finish"], i["months"] = None, None, None
        if i["target_date"]:
            i["on_time"] = bool(i["finish"]) and i["finish"] <= i["target_date"]
        i["status"] = ("unfunded" if not i["finish"] else "short" if i.get("on_time") is False
                       else "queued" if i["allocated"] <= 0 else "on time" if i.get("on_time") else "ok")
    notes = []
    if cap <= 0:
        notes.append("Enter a monthly amount to see how long each goal would take.")
    elif order:
        notes.append(f"One goal at a time: all {_m(cap)} a month goes to {order[0]['name']} until it's reached"
                     + (f", then to {order[1]['name']}" if len(order) > 1 else "") + (" and so on." if len(order) > 2 else "."))
        late = [i["name"] for i in order if i.get("on_time") is False]
        if late:
            notes.append(f"At this amount {', '.join(late)} would arrive after {'its' if len(late) == 1 else 'their'} target date. "
                         "Move a date later, save more, or share the amount between goals instead.")
    if not order:
        notes.append("No goals need money right now. Add a save-up or pay-off goal in Goals.")
    if forecast and forecast.get("below_threshold"):
        notes.append("Checking is forecast to dip below your buffer in the next few weeks: start the new transfers after it recovers.")
    return {"capacity": capacity, "source": source, "required": round(sum(i["needed"] or 0 for i in order), 2),
            "left": round(left, 2), "items": order, "notes": notes, "focus": True}


def _m(x: float) -> str:
    return f"${x:,.0f}"
