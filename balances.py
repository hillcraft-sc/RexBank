"""Daily balance snapshots and net worth.

After each sync, every account's balance (and each loan entered on the Household
page) is saved for today's date. Net worth = assets (cash, investments, and the
home's value if the household profile gives one) minus liabilities (card
balances, loans, mortgage). History starts from the first snapshot.
"""

import datetime

import profiles

ASSET_TYPES = {"depository": "Cash", "investment": "Investments"}
LIABILITY_TYPES = {"credit": "Credit cards", "loan": "Loans"}


def _manual_loans(conn) -> list[dict]:
    out = []
    for loan in profiles.loans(conn):
        if loan["account_mask"]:  # balance comes from the linked account
            continue
        bal = float(loan["balance"] or 0)
        if bal > 0:
            out.append({"key": "loan:" + loan["name"], "label": loan["name"], "balance": bal,
                        "category": "Mortgage" if loan["type"] == "mortgage" else "Loans"})
    return out


def _home_value(conn) -> float | None:
    v = profiles.get(conn, profiles.HOUSEHOLD).get("home_value")
    value = v.get("value") if isinstance(v, dict) else v
    try:
        return float(value) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None


def current_positions(conn) -> list[dict]:
    rows = []
    for a in conn.execute("""SELECT a.account_id, a.name, a.mask, a.type, a.balance_current, i.institution_name
                             FROM accounts a JOIN items i USING (item_id)"""):
        if a["balance_current"] is None:
            continue
        label = f"{a['institution_name']} {a['name']}" + (f" ··{a['mask']}" if a["mask"] else "")
        if a["type"] in ASSET_TYPES:
            rows.append({"key": a["account_id"], "label": label, "kind": "asset",
                         "category": ASSET_TYPES[a["type"]], "balance": abs(a["balance_current"])})
        elif a["type"] in LIABILITY_TYPES:
            rows.append({"key": a["account_id"], "label": label, "kind": "liability",
                         "category": LIABILITY_TYPES[a["type"]], "balance": abs(a["balance_current"])})
    for loan in _manual_loans(conn):
        rows.append({**loan, "kind": "liability"})
    home = _home_value(conn)
    if home:
        rows.append({"key": "home", "label": "Home (estimated value)", "kind": "asset", "category": "Home",
                     "balance": home})
    return rows


def snapshot(conn, day: datetime.date | None = None) -> int:
    """Save today's positions (replaces any earlier snapshot from the same day)."""
    day = (day or datetime.date.today()).isoformat()
    rows = current_positions(conn)
    with conn:
        conn.execute("DELETE FROM balance_snapshots WHERE date = ?", (day,))
        conn.executemany(
            "INSERT INTO balance_snapshots (date, key, label, kind, category, balance) VALUES (?, ?, ?, ?, ?, ?)",
            [(day, r["key"], r["label"], r["kind"], r["category"], round(r["balance"], 2)) for r in rows])
    return len(rows)


def net_worth(conn) -> dict:
    rows = current_positions(conn)
    def total(kind, cat=None):
        return round(sum(r["balance"] for r in rows if r["kind"] == kind and (cat is None or r["category"] == cat)), 2)
    history = [dict(r) for r in conn.execute(
        """SELECT date,
                  ROUND(SUM(CASE WHEN kind = 'asset' THEN balance ELSE 0 END), 2) AS assets,
                  ROUND(SUM(CASE WHEN kind = 'liability' THEN balance ELSE 0 END), 2) AS liabilities,
                  ROUND(SUM(CASE WHEN category = 'Cash' THEN balance ELSE 0 END), 2) AS cash,
                  ROUND(SUM(CASE WHEN kind = 'liability' AND category != 'Mortgage' THEN balance ELSE 0 END), 2) AS debt_excl_mortgage
           FROM balance_snapshots GROUP BY date ORDER BY date""")]
    for h in history:
        h["net"] = round(h["assets"] - h["liabilities"], 2)
    assets, liabilities = total("asset"), total("liability")
    return {
        "assets": assets, "liabilities": liabilities, "net": round(assets - liabilities, 2),
        "cash": total("asset", "Cash"), "investments": total("asset", "Investments"),
        "home": total("asset", "Home"), "home_included": any(r["category"] == "Home" for r in rows),
        "mortgage": total("liability", "Mortgage"), "cards": total("liability", "Credit cards"),
        "loans": total("liability", "Loans"), "history": history, "positions": rows,
    }
