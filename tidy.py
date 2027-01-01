"""Fix categories: suggest categories for purchases stuck in "Other", and
turn category splits (classify.SPLITS) on or off.

Suggestions come from two places:
  1. Your own data: a merchant you've already categorized elsewhere (another
     card, or a rename rule) gets the same category. Free.
  2. The server's AI service, on request, for what's left: merchant names only
     (no amounts, dates or accounts), to its quicker model if it has one. Its
     cost counts toward the household's monthly AI budget.
Nothing changes until the household approves; approved suggestions become
merchant-wide category rules, so future charges from that merchant land in
the right place too.
"""

import datetime
import json
import re
from collections import Counter, defaultdict

import budgets
import chat_router
import classify
import insights

# Payment processors and platforms whose name says nothing about what was bought.
GENERIC = {"SQ", "TST", "SP", "PAYPAL", "VENMO", "GOOGLE", "APPLE", "PY", "IN", "THE", "AMZN", "AMAZON MKTPL",
           "CASH APP", "ZELLE", "SQUARE", "TOAST", "CLOVER", "STRIPE"}
NOISE = {"INC", "LLC", "CO", "CORP", "STORE", "STORES", "COM", "WWW", "HTTPS", "THE", "OF", "AND", "NO"}
# Categories that make no sense as a suggestion for a purchase.
NOT_SUGGESTED = {"Other", "Income", "Transfers in", "Loan disbursements", "Reimbursements",
                 "Unlinked card payments", "Mortgage", "Loans & BNPL"}
MAX_AI_MERCHANTS = 150


def active_categories(conn) -> list[str]:
    """Categories in use right now: split children only once their split is on,
    and a split parent only while it's not split (unless it names "the rest").
    Categories a rule or budget already uses always stay."""
    enabled = classify.enabled_splits(conn)
    hidden = set()
    for parent, children in classify.SPLITS.items():
        names = {c for c, _ in children}
        hidden |= (names - {parent}) if parent not in enabled else ({parent} - names)
    used = {r["category"] for r in classify.list_rules(conn) if r["category"]} | set(budgets.list_budgets(conn))
    return [c for c in classify.all_categories(conn) if c not in hidden or c in used]


def offered_categories(conn) -> list[str]:
    return [c for c in active_categories(conn) if c not in NOT_SUGGESTED]


def _key(name: str) -> tuple[str, ...]:
    """'KROGER #0123 CHARLOTTE NC' -> ('KROGER', 'CHARLOTTE', 'NC'); 'Kroger' -> ('KROGER',)."""
    words = re.sub(r"[^A-Z0-9&' ]+", " ", name.upper().replace("*", " ")).split()
    return tuple(w for w in words if not any(c.isdigit() for c in w) and w not in NOISE)


def _other_spending(txns) -> dict[str, list[dict]]:
    """Purchases in "Other" with no rule yet, by original merchant name."""
    out = defaultdict(list)
    for t in txns:
        if t["flow"] == "spend" and t["group"] == "Other" and not t.get("rule_id") and not t["pending"]:
            out[t["original_name"]].append(t)
    return out


def _known(txns) -> dict[tuple, Counter]:
    """Merchant key -> categories it already has elsewhere in the data."""
    known = defaultdict(Counter)
    for t in txns:
        if t["flow"] == "spend" and t["amount"] > 0 and t["group"] not in NOT_SUGGESTED:
            for name in {t["original_name"], t.get("custom_name") or t["original_name"]}:
                k = _key(name)
                if k and " ".join(k) not in GENERIC:
                    known[k][(t["group"], t.get("institution") or "")] += 1
    return known


def _match(key: tuple, known: dict) -> tuple[str, str] | None:
    """Longest known merchant whose words start this merchant's words."""
    for n in range(len(key), 0, -1):
        prefix = key[:n]
        if " ".join(prefix) in GENERIC or (n == 1 and len(prefix[0]) < 4):
            continue
        counts = known.get(prefix)
        if not counts:
            continue
        by_group = Counter()
        for (group, _inst), c in counts.items():
            by_group[group] += c
        group, c = by_group.most_common(1)[0]
        if c / sum(by_group.values()) >= 0.6:
            where = sorted({inst for (g, inst) in counts if g == group and inst})
            return group, (f"{c} earlier charge{'s' if c != 1 else ''} at {' '.join(prefix).title()}"
                           + (f" on {', '.join(where[:2])}" if where else "") + f" are in {group}")
    return None


def suggestions(conn, txns=None) -> dict:
    txns = txns if txns is not None else classify.classify(conn)
    for t in txns:
        t.setdefault("original_name", classify.original_name(t))
    pending = _other_spending(txns)
    known = _known([t for t in txns if t["group"] != "Other"])
    merchants = []
    for name, rows in pending.items():
        m = _match(_key(name), known)
        merchants.append({
            "merchant": name, "count": len(rows), "total": round(sum(t["amount"] for t in rows), 2),
            "last_date": max(t["date"] for t in rows),
            "cards": sorted({t.get("institution") or "" for t in rows} - {""}),
            "suggested": m[0] if m else None, "why": m[1] if m else None, "source": "match" if m else None,
            # Newest first; the page looks these up in its own transaction list for the popout.
            "ids": [t["transaction_id"] for t in sorted(rows, key=lambda t: t["date"], reverse=True)],
        })
    merchants.sort(key=lambda m: (m["suggested"] is None, -m["total"]))
    return {"merchants": merchants, "categories": offered_categories(conn),
            "splits": split_options(conn, txns)}


AI_PROMPT = """You categorize card purchases for a household budget app in the United States. For each merchant name (as it appears on a card statement), pick the category from the list that the purchase most likely belongs to. Use the category "Other" only when the name gives no real clue. Set confident to false when the merchant could reasonably be more than one category. Return every merchant exactly as given."""


async def ai_suggestions(conn, merchant_names: list[str]) -> tuple[dict, float]:
    """{merchant: {"category", "confident"}} from the server's AI service, plus the dollar cost."""
    import ai_provider
    names = list(dict.fromkeys(n for n in merchant_names if isinstance(n, str) and n.strip()))[:MAX_AI_MERCHANTS]
    if not names:
        return {}, 0.0
    categories = offered_categories(conn) + ["Other"]
    schema = {"type": "object", "additionalProperties": False, "required": ["items"], "properties": {"items": {
        "type": "array", "items": {"type": "object", "additionalProperties": False,
                                   "required": ["merchant", "category", "confident"],
                                   "properties": {"merchant": {"type": "string"},
                                                  "category": {"type": "string", "enum": categories},
                                                  "confident": {"type": "boolean"}}}}}}
    cfg = ai_provider.config()
    model = chat_router.models(cfg)["quick"]
    r = await ai_provider.adapter(cfg).complete_json(
        model=model, system=AI_PROMPT, schema=schema,
        user="Categories: " + ", ".join(categories) + "\n\nMerchants (one per line):\n" + "\n".join(names))
    usage = r.usage or None
    cost = ai_provider.cost(cfg, model, usage)
    with conn:
        conn.execute("INSERT INTO ai_usage (purpose, model, usage, cost_usd) VALUES (?, ?, ?, ?)",
                     ("category suggestions", r.model or model, json.dumps(usage), cost))
    asked = set(names)
    out = {}
    parsed = json.loads(r.text)
    items = parsed.get("items", []) if isinstance(parsed, dict) else []
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        if item.get("merchant") in asked and item.get("category") in categories and item["category"] != "Other":
            out[item["merchant"]] = {"category": item["category"], "confident": bool(item.get("confident"))}
    return out, round(cost, 4)


def apply(conn, items: list[dict], who: str | None) -> int:
    """Save approved suggestions as merchant-wide category rules (names unchanged)."""
    valid = {c.lower(): c for c in classify.all_categories(conn)}
    existing = {r["match"].lower() for r in classify.list_rules(conn) if r["match_type"] == "merchant"}
    todo = []
    for item in items:
        merchant, category = (item.get("merchant") or "").strip(), valid.get((item.get("category") or "").lower())
        if not merchant or not category or merchant.lower() in existing or len(merchant) > 200:
            continue
        todo.append((merchant, category))
    if todo:
        with conn:   # one change in the history, so Undo takes the whole batch back
            classify._remember(conn, f"Tidy-up: put {len(todo)} merchant{'s' if len(todo) != 1 else ''} in categories", who,
                               rule_keys=[("merchant", m) for m, _ in todo])
        for merchant, category in todo:
            classify.save_rule(conn, "merchant", merchant, "", category, who, record=False)
    return len(todo)


# --- splits ------------------------------------------------------------------

def split_options(conn, txns) -> list[dict]:
    """Each splittable category with the last 12 months' spending per would-be child."""
    enabled = classify.enabled_splits(conn)
    since = insights.full_months_back(12, datetime.date.today())[0]
    totals = defaultdict(float)
    merchants = defaultdict(lambda: defaultdict(lambda: [0, 0.0]))  # (parent, child) -> name -> [count, total]
    for t in txns:
        if t["flow"] != "spend" or t["pending"] or t["date"][:7] < since or t.get("rule_category"):
            continue
        parent = classify._group(t)  # the category before any split
        if parent in classify.SPLITS and t["group"] in {c for c, _ in classify.SPLITS[parent]} | {parent}:
            key = (parent, classify.split_child(parent, t["category_detailed"]))
            totals[key] += t["amount"]
            m = merchants[key][t.get("custom_name") or t.get("original_name") or classify.original_name(t)]
            m[0] += 1
            m[1] += t["amount"]
    return [{"parent": parent, "enabled": parent in enabled,
             "children": [{"name": child, "last12": round(totals.get((parent, child), 0.0), 2),
                           "count": sum(c for c, _ in merchants[(parent, child)].values()),
                           "merchant_count": len(merchants[(parent, child)]),
                           "merchants": [{"name": n, "count": c, "total": round(v, 2)} for n, (c, v) in
                                         sorted(merchants[(parent, child)].items(), key=lambda x: -x[1][1])[:15]]}
                          for child, _ in children]}
            for parent, children in classify.SPLITS.items()]


def _informative(detailed: str | None) -> bool:
    return bool(detailed) and not detailed.startswith("OTHER") and "_OTHER_" not in detailed


def _move_rules(conn, parent: str, enabled: bool) -> int:
    """Rules follow a split: on, a rule pointing at the parent moves to the child
    its merchant belongs in; off, rules pointing at a child move back."""
    children = [c for c, _ in classify.SPLITS[parent]]
    rules = classify.list_rules(conn)
    moved = 0
    if not enabled:
        for r in rules:
            if r["category"] in children and r["category"] != parent:
                conn.execute("UPDATE merchant_rules SET category = ? WHERE id = ?", (parent, r["id"]))
                moved += 1
        conn.commit()
        return moved
    txns = classify.classify(conn)
    known = _known([t for t in txns if not t.get("rule_category")])
    for r in rules:
        if r["category"] != parent:
            continue
        if r["match_type"] == "merchant":
            rows = [t for t in txns if t["original_name"].lower() == r["match"].lower()]
            name = r["match"]
        else:
            rows = [t for t in txns if t["transaction_id"] == r["match"]]
            name = rows[0]["original_name"] if rows else ""
        votes = Counter(classify.split_child(parent, t["category_detailed"])
                        for t in rows if _informative(t["category_detailed"]))
        child = votes.most_common(1)[0][0] if votes else None
        if not child and name:  # e.g. Apple Card rows with no detail: use the same merchant elsewhere
            m = _match(_key(name), known)
            child = m[0] if m and m[0] in children else None
        if child and child != parent:
            conn.execute("UPDATE merchant_rules SET category = ? WHERE id = ?", (child, r["id"]))
            moved += 1
    conn.commit()
    return moved


def set_split(conn, parent: str, enabled: bool, who: str | None) -> str | None:
    """Turn a split on or off, carrying budgets and rules across. Returns an error or None."""
    if parent not in classify.SPLITS:
        return "That category can't be split."
    children = [c for c, _ in classify.SPLITS[parent]]
    have = budgets.list_budgets(conn)
    if enabled:
        with conn:
            conn.execute("INSERT OR IGNORE INTO category_splits (parent, enabled_by) VALUES (?, ?)", (parent, who))
        _move_rules(conn, parent, True)
        if parent in have:
            # Divide the parent's budget by each child's share of recent spending.
            # (Some splits keep the parent's name for "the rest", e.g. Shopping.)
            avg3, _ = budgets._typical(classify.classify(conn), datetime.date.today())
            shares = {c: max(0.0, avg3.get(c, 0.0)) for c in children}
            total = sum(shares.values())
            parts = {c: have[parent] * (shares[c] / total if total else 1 / len(children)) for c in children}
            for c, part in parts.items():
                if c == parent or c in have:
                    continue
                if part >= 1:
                    budgets.save(conn, c, round(part), who)
            budgets.save(conn, parent, round(parts[parent]) if parent in parts and parts[parent] >= 1 else 0, who)
    else:
        with conn:
            conn.execute("DELETE FROM category_splits WHERE parent = ?", (parent,))
        _move_rules(conn, parent, False)
        moved = [c for c in children if c in have and c != parent]
        if moved:
            budgets.save(conn, parent, round(sum(have[c] for c in moved) + have.get(parent, 0), 2), who)
            for c in moved:
                budgets.save(conn, c, 0, who)
    return None
