"""Decide what each transaction means for cash flow.

flow:
  "internal" - money moving between your own linked accounts (card payments to
               linked cards, transfers between your own bank accounts). Excluded from
               spending and income so nothing is counted twice.
  "income"   - Plaid category INCOME (salary, interest, refunds from the IRS...).
  "inflow"   - other money into a bank account (deposits, transfers from
               your own untracked accounts). Not income.
  "invest"   - money moved into investment/crypto accounts, or into a savings account that
               isn't linked here (group "Savings"). Saving, not spending.
  "work"     - work expenses paid personally and reimbursed by the employer:
               payments to the work card and the matching reimbursement
               deposits. Excluded from spending and income.
  "spend"    - everything else. Positive = spent, negative = refund/credit.
               Includes mortgage, loan payments, payments to cards that are NOT
               linked here, and P2P transfers out, since that money leaves.
               Venmo/PayPal money received is a friend paying you back, so it
               is negative spend ("Reimbursements"), netting against spending.

group: a friendly category label for display.
"""

import json
import re
from collections import defaultdict
from datetime import date

import household_config
import settings

PAIR_WINDOW_DAYS = 5
# BANK_FEES is included because overdraft protection shows up as a "fee"
# withdrawal from savings paired with a deposit into checking.
MOVEMENT_PRIMARIES = {"TRANSFER_IN", "TRANSFER_OUT", "LOAN_PAYMENTS", "LOAN_DISBURSEMENTS", "BANK_FEES"}

# Household-specific facts (loan payees, employer, shared-bill shares, ...) come
# from the household's sorting rules in the database (household_config.load(conn); edited on the Household page).

# Groups shown as "debt payments" rather than everyday spending.
DEBT_GROUPS = {"Mortgage", "Loans & BNPL"}


PRIMARY_LABELS = {
    "FOOD_AND_DRINK": "Food & drink",
    "GENERAL_MERCHANDISE": "Shopping",
    "GENERAL_SERVICES": "Services",
    "HOME_IMPROVEMENT": "Home improvement",
    "RENT_AND_UTILITIES": "Utilities",
    "MEDICAL": "Medical",
    "TRAVEL": "Travel",
    "TRANSPORTATION": "Transportation",
    "ENTERTAINMENT": "Entertainment",
    "PERSONAL_CARE": "Personal care",
    "GOVERNMENT_AND_NON_PROFIT": "Government & donations",
    "BANK_FEES": "Fees",
    "TRANSFER_OUT": "Transfers & P2P",
    "TRANSFER_IN": "Transfers in",
    "INCOME": "Income",
    "LOAN_DISBURSEMENTS": "Loan disbursements",
    "OTHER": "Other",
}


def _group(t) -> str:
    detailed = t["category_detailed"] or ""
    primary = t["category_primary"] or ""
    name = (t["name"] or "").upper()
    cfg = household_config.load()
    if any(p in name for p in cfg["loan_payees"]):
        return "Loans & BNPL"
    for merchant, group in cfg["merchant_groups"].items():
        if merchant in name or merchant in (t["merchant_name"] or "").upper():
            return group
    if detailed == "MEDICAL_VETERINARY_SERVICES":
        return "Pets"
    if primary == "LOAN_PAYMENTS":
        if detailed == "LOAN_PAYMENTS_MORTGAGE_PAYMENT":
            return "Mortgage"
        if detailed == "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT":
            return "Unlinked card payments"
        return "Loans & BNPL"
    return PRIMARY_LABELS.get(primary, "Other")


_NAME_PREFIXES = re.compile(
    r"^(External (Withdrawal|Deposit)|Point Of Sale Withdrawal|Descriptive Deposit|"
    r"ATM (Withdrawal|Deposit)|Deposit|Withdrawal)\s+", re.I)


def original_name(t) -> str:
    """The merchant name as the data source gives it: Plaid's merchant name, else
    the bank description minus boilerplate. Custom names never change this."""
    if t.get("merchant_name"):
        return t["merchant_name"]
    name = _NAME_PREFIXES.sub("", t.get("name") or "").split(" / ")[0]
    return re.sub(r"\s+", " ", name).strip() or "Unknown"


# Broad categories the household can split into finer ones, using the detailed
# category the bank or card sends. Each child lists the detailed categories it
# takes; the child with None takes the rest. Turned on per parent (Fix categories
# categories, Transactions tab); merchant rules still win over a split.
SPLITS = {
    "Food & drink": [("Groceries", ("FOOD_AND_DRINK_GROCERIES", "FOOD_AND_DRINK_BEER_WINE_AND_LIQUOR")),
                     ("Dining out", None)],
    "Transportation": [("Gas", ("TRANSPORTATION_GAS",)), ("Rides, parking & tolls", None)],
    "Shopping": [("Clothing", ("GENERAL_MERCHANDISE_CLOTHING_AND_ACCESSORIES",)),
                 ("Electronics", ("GENERAL_MERCHANDISE_ELECTRONICS",)), ("Shopping", None)],
    "Entertainment": [("TV, movies & music", ("ENTERTAINMENT_TV_AND_MOVIES", "ENTERTAINMENT_MUSIC_AND_AUDIO")),
                      ("Entertainment", None)],
    "Services": [("Insurance", ("GENERAL_SERVICES_INSURANCE",)),
                 ("Auto service", ("GENERAL_SERVICES_AUTOMOTIVE",)),
                 ("Childcare & education", ("GENERAL_SERVICES_CHILDCARE", "GENERAL_SERVICES_EDUCATION")),
                 ("Services", None)],
}


def split_child(parent: str, detailed: str | None) -> str:
    rest = parent
    for child, codes in SPLITS[parent]:
        if codes is None:
            rest = child
        elif (detailed or "") in codes:
            return child
    return rest


def enabled_splits(conn) -> set[str]:
    return {r[0] for r in conn.execute("SELECT parent FROM category_splits")}


# Built-in categories a transaction can be shown under. The household can add
# their own (custom_categories); all_categories() returns both. Split children
# are always choosable, so a merchant can be put in "Groceries" without a split.
CATEGORIES = sorted(set(PRIMARY_LABELS.values()) | {"Mortgage", "Loans & BNPL", "Unlinked card payments",
                                                   "Pets", "Reimbursements", "Utilities"}
                    | {child for children in SPLITS.values() for child, _ in children})


def list_custom_categories(conn) -> list[dict]:
    """Custom categories with how many rename/recategorize rules use each."""
    return [dict(r) for r in conn.execute(
        """SELECT c.name, c.created_by, c.created_at,
                  (SELECT COUNT(*) FROM merchant_rules r WHERE r.category = c.name COLLATE NOCASE) AS used_by
           FROM custom_categories c ORDER BY c.name""")]


def all_categories(conn) -> list[str]:
    return sorted(set(CATEGORIES) | {c["name"] for c in list_custom_categories(conn)}, key=str.lower)


def add_category(conn, name: str, who: str | None) -> str | None:
    """Create a custom category. Returns an error message, or None on success."""
    name = " ".join(name.split())
    if not name or len(name) > 40:
        return "Category names can be 1 to 40 characters."
    if name.lower() in {c.lower() for c in all_categories(conn)}:
        return f"“{name}” already exists."
    with conn:
        _remember(conn, f"Added the category {_label(name)}", who, categories=[name])
        conn.execute("INSERT INTO custom_categories (name, created_by) VALUES (?, ?)", (name, who))
    return None


def delete_category(conn, name: str, who: str | None = None) -> str | None:
    """Remove a custom category if nothing uses it. Returns an error message, or None."""
    row = next((c for c in list_custom_categories(conn) if c["name"].lower() == name.lower()), None)
    if not row:
        return "Only categories you added can be removed."
    if row["used_by"]:
        return f"“{row['name']}” is used by {row['used_by']} rename/recategorize rule(s). Change those first."
    with conn:
        _remember(conn, f"Removed the category {_label(row['name'])}", who, categories=[row["name"]], budget_cats=[row["name"]])
        conn.execute("DELETE FROM custom_categories WHERE name = ?", (row["name"],))
        conn.execute("DELETE FROM budgets WHERE category = ?", (row["name"],))
    return None


# --- merchant renames ---------------------------------------------------------

def list_rules(conn) -> list[dict]:
    return [dict(r) for r in conn.execute(
        "SELECT id, match_type, match, custom_name, category, created_by, created_at FROM merchant_rules ORDER BY custom_name")]


# --- undo ----------------------------------------------------------------------------------------------------
# Every rename, recategorize and split is recorded as the rules and splits it touched, before it happened.
# Undo puts those back (and keeps what was there, so Redo can bring the change back). A new change clears
# the redo list, like an editor. Only the last HISTORY_KEEP changes are kept.

HISTORY_KEEP = 50


def _snapshot(conn, rule_keys=(), split_ids=(), budget_cats=(), merge_ids=(), categories=(), subs=()) -> dict:
    rules, splits = [], {}
    for mt, m in rule_keys:
        row = conn.execute("SELECT id, match_type, match, custom_name, category, created_by, created_at FROM merchant_rules "
                           "WHERE match_type = ? AND match = ?", (mt, m)).fetchone()
        rules.append({"key": [mt, m], "row": dict(row) if row else None})
    for tid in split_ids:
        splits[tid] = [dict(r) for r in conn.execute(
            "SELECT idx, amount, category, note, created_by, created_at FROM txn_splits WHERE transaction_id = ? ORDER BY idx", (tid,))]
    budgets = {c: (r["monthly"] if (r := conn.execute("SELECT monthly FROM budgets WHERE category = ?", (c,)).fetchone()) else None)
               for c in budget_cats}
    merges = {t: (r["keep_id"] if (r := conn.execute("SELECT keep_id FROM merged_txns WHERE transaction_id = ?", (t,)).fetchone()) else None)
              for t in merge_ids}
    cats = {c: (dict(r) if (r := conn.execute("SELECT name, created_by, created_at FROM custom_categories WHERE name = ?", (c,)).fetchone()) else None)
            for c in categories}
    subrows = {i: (dict(r) if (r := conn.execute("SELECT * FROM subscriptions WHERE id = ?", (i,)).fetchone()) else None) for i in subs}
    return {"rules": rules, "splits": splits, "budgets": budgets, "merges": merges, "categories": cats, "subs": subrows}


def _restore(conn, snap: dict) -> None:
    for item in snap["rules"]:
        mt, m = item["key"]
        conn.execute("DELETE FROM merchant_rules WHERE match_type = ? AND match = ?", (mt, m))
        r = item["row"]
        if r:
            conn.execute("INSERT INTO merchant_rules (id, match_type, match, custom_name, category, created_by, created_at) "
                         "VALUES (?, ?, ?, ?, ?, ?, ?)",
                         (r["id"], r["match_type"], r["match"], r["custom_name"], r["category"], r["created_by"], r["created_at"]))
    for tid, parts in snap["splits"].items():
        conn.execute("DELETE FROM txn_splits WHERE transaction_id = ?", (tid,))
        conn.executemany("INSERT INTO txn_splits (transaction_id, idx, amount, category, note, created_by, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                         [(tid, p["idx"], p["amount"], p["category"], p["note"], p["created_by"], p["created_at"]) for p in parts])
    for name, row in snap.get("categories", {}).items():
        conn.execute("DELETE FROM custom_categories WHERE name = ?", (name,))
        if row:
            conn.execute("INSERT INTO custom_categories (name, created_by, created_at) VALUES (?, ?, ?)", (row["name"], row["created_by"], row["created_at"]))
    for sid, row in snap.get("subs", {}).items():
        conn.execute("DELETE FROM subscriptions WHERE id = ?", (int(sid),))
        if row:
            cols = list(row)
            conn.execute(f"INSERT INTO subscriptions ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})", [row[c] for c in cols])
    for tid, keep in snap.get("merges", {}).items():
        if keep is None:
            conn.execute("DELETE FROM merged_txns WHERE transaction_id = ?", (tid,))
        else:
            conn.execute("INSERT OR REPLACE INTO merged_txns (transaction_id, keep_id) VALUES (?, ?)", (tid, keep))
    for cat, monthly in snap.get("budgets", {}).items():
        if monthly is None:
            conn.execute("DELETE FROM budgets WHERE category = ?", (cat,))
        else:
            conn.execute("""INSERT INTO budgets (category, monthly) VALUES (?, ?)
                            ON CONFLICT(category) DO UPDATE SET monthly = excluded.monthly, updated_at = datetime('now')""", (cat, monthly))


def _remember(conn, summary: str, who, rule_keys=(), split_ids=(), budget_cats=(), merge_ids=(), categories=(), subs=()) -> None:
    """Record what is about to change. Call inside the same transaction as the change itself."""
    conn.execute("DELETE FROM edit_history WHERE undone = 1")
    conn.execute("INSERT INTO edit_history (summary, before, created_by) VALUES (?, ?, ?)",
                 (summary[:200], json.dumps(_snapshot(conn, rule_keys, split_ids, budget_cats, merge_ids, categories, subs)), who))
    conn.execute("DELETE FROM edit_history WHERE id <= (SELECT MAX(id) FROM edit_history) - ?", (HISTORY_KEEP,))


def edit_history(conn) -> dict:
    """The recent changes, newest first, and what Undo and Redo would do next."""
    rows = [dict(r) for r in conn.execute("SELECT id, summary, undone, created_by, created_at FROM edit_history ORDER BY id DESC")]
    nxt_undo = next((r for r in rows if not r["undone"]), None)
    nxt_redo = min((r for r in rows if r["undone"]), key=lambda r: r["id"], default=None)
    return {"entries": [{"id": r["id"], "summary": r["summary"], "undone": bool(r["undone"]), "by": r["created_by"], "at": r["created_at"]}
                        for r in rows[:20]],
            "undo": nxt_undo["summary"] if nxt_undo else None, "redo": nxt_redo["summary"] if nxt_redo else None}


def _keys_of(snap: dict) -> dict:
    return {"rule_keys": [tuple(i["key"]) for i in snap["rules"]], "split_ids": list(snap["splits"]), "budget_cats": list(snap.get("budgets", {})),
            "merge_ids": list(snap.get("merges", {})), "categories": list(snap.get("categories", {})), "subs": list(snap.get("subs", {}))}


def undo(conn) -> str | None:
    """Reverse the newest change that is still in force. Returns what it was, or None when there is nothing to undo."""
    row = conn.execute("SELECT id, summary, before FROM edit_history WHERE undone = 0 ORDER BY id DESC LIMIT 1").fetchone()
    if not row:
        return None
    before = json.loads(row["before"])
    with conn:
        now = _snapshot(conn, **_keys_of(before))
        _restore(conn, before)
        conn.execute("UPDATE edit_history SET undone = 1, after = ? WHERE id = ?", (json.dumps(now), row["id"]))
    return row["summary"]


def redo(conn) -> str | None:
    """Bring back the change most recently undone."""
    row = conn.execute("SELECT id, summary, after FROM edit_history WHERE undone = 1 ORDER BY id LIMIT 1").fetchone()
    if not row:
        return None
    with conn:
        _restore(conn, json.loads(row["after"]))
        conn.execute("UPDATE edit_history SET undone = 0, after = NULL WHERE id = ?", (row["id"],))
    return row["summary"]


def _label(name: str) -> str:
    return name if len(name) <= 40 else name[:37] + "..."


def save_rule(conn, match_type: str, match: str, custom_name: str, category: str | None, who: str | None, record: bool = True) -> None:
    """custom_name may be '' (keep the original name) when a category is given. record=False leaves the history to the
    caller, which has already recorded the whole batch as one change."""
    what = (f"Renamed {_label(match)} to {_label(custom_name)}" if custom_name else f"Put {_label(match)} in {category}") \
        if match_type == "merchant" else (f"Renamed one {_label(match)} charge" if custom_name else f"Changed the category of one charge to {category}")
    if match_type == "transaction":
        t = conn.execute("SELECT name FROM transactions WHERE transaction_id = ?", (match,)).fetchone()
        if t:
            what = f"Renamed one {_label(t['name'])} charge to {_label(custom_name)}" if custom_name else f"Put one {_label(t['name'])} charge in {category}"
    with conn:
        if record:
            _remember(conn, what, who, rule_keys=[(match_type, match)])
        conn.execute(
            """INSERT INTO merchant_rules (match_type, match, custom_name, category, created_by)
               VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(match_type, match) DO UPDATE SET custom_name = excluded.custom_name,
                 category = excluded.category, created_by = excluded.created_by, created_at = datetime('now')""",
            (match_type, match, custom_name, category or None, who))


def save_transaction_rules(conn, txn_ids: list[str], custom_name: str, category: str | None,
                           who: str | None) -> int:
    """Bulk edit: one transaction rule per id. Fields left blank keep whatever an
    existing rule for that transaction already set."""
    existing = {r["match"]: r for r in list_rules(conn) if r["match_type"] == "transaction"}
    n = len(txn_ids)
    what = f"Put {n} transactions in {category}" if category and not custom_name else \
        f"Renamed {n} transactions to {_label(custom_name)}" if custom_name and not category else f"Changed {n} transactions"
    with conn:
        _remember(conn, what, who, rule_keys=[("transaction", t) for t in txn_ids])
        for tid in txn_ids:
            old = existing.get(tid)
            conn.execute(
                """INSERT INTO merchant_rules (match_type, match, custom_name, category, created_by)
                   VALUES ('transaction', ?, ?, ?, ?)
                   ON CONFLICT(match_type, match) DO UPDATE SET custom_name = excluded.custom_name,
                     category = excluded.category, created_by = excluded.created_by, created_at = datetime('now')""",
                (tid, custom_name or (old["custom_name"] if old else ""),
                 category or (old["category"] if old else None), who))
    return len(txn_ids)


def delete_rules(conn, rule_ids: list[int] = (), txn_ids: list[str] = (), who: str | None = None) -> int:
    """Remove rules by id, and/or the per-transaction rules for these transactions."""
    with conn:
        keys = [(r["match_type"], r["match"]) for rid in rule_ids
                for r in conn.execute("SELECT match_type, match FROM merchant_rules WHERE id = ?", (rid,))]
        keys += [("transaction", t) for t in txn_ids]
        if keys:
            _remember(conn, f"Removed {len(set(keys))} rename{'s' if len(set(keys)) != 1 else ''}", who, rule_keys=sorted(set(keys)))
        n = 0
        for rid in rule_ids:
            n += conn.execute("DELETE FROM merchant_rules WHERE id = ?", (rid,)).rowcount
        for tid in txn_ids:
            n += conn.execute("DELETE FROM merchant_rules WHERE match_type = 'transaction' AND match = ?",
                              (tid,)).rowcount
    return n


def delete_rule(conn, rule_id: int, who: str | None = None) -> bool:
    with conn:
        r = conn.execute("SELECT match_type, match, custom_name FROM merchant_rules WHERE id = ?", (rule_id,)).fetchone()
        if r:
            _remember(conn, f"Removed the rename of {_label(r['match'] if r['match_type'] == 'merchant' else r['custom_name'] or 'a charge')}",
                      who, rule_keys=[(r["match_type"], r["match"])])
        return conn.execute("DELETE FROM merchant_rules WHERE id = ?", (rule_id,)).rowcount > 0


# Card credits that are rewards or adjustments, not refunds of a purchase. The
# household files these under Fees (alongside interest and card fees).
CARD_ADJUSTMENT = re.compile(r"ADJUSTMENT|ADJUSTME\b|STATEMENT CREDIT|DAILY CASH|CASH ?BACK|CASH REWARD|REWARDS? (CREDIT|REDEMPTION)", re.I)
REFUND_WINDOW_DAYS = 180


def _first_word(t) -> str:
    m = re.match(r"[A-Za-z]{3,}", original_name(t))
    return m.group(0).upper() if m else ""


def _file_credits(rows) -> None:
    """Card lines stuck in "Other" (and not categorized by a rule): a refund takes the
    category of the purchase it reverses (same account and amount up to 6 months
    earlier, else the latest larger purchase from the same merchant); a card reward
    or adjustment, credit or clawback, goes to Fees. A refund of a purchase that is
    itself in Other stays in Other until that merchant is categorized."""
    purchases, by_account = defaultdict(list), defaultdict(list)
    for t in rows:
        if t["flow"] == "spend" and t["amount"] > 0 and not t["pending"]:
            purchases[(t["account_id"], round(t["amount"], 2))].append(t)
            by_account[t["account_id"]].append(t)
    for t in rows:
        if t["flow"] != "spend" or t["group"] != "Other" or t.get("rule_id"):
            continue
        text = f"{t.get('merchant_name') or ''} {t['name'] or ''}"
        if t["account_type"] == "credit" and CARD_ADJUSTMENT.search(text):  # either sign (cash back can be clawed back)
            t["original_group"], t["group"] = "Other", "Fees"
            continue
        if t["amount"] >= 0:
            continue
        d = date.fromisoformat(t["date"])
        in_window = lambda p: 0 <= (d - date.fromisoformat(p["date"])).days <= REFUND_WINDOW_DAYS
        candidates = [p for p in purchases.get((t["account_id"], round(-t["amount"], 2)), []) if in_window(p)]
        if not candidates:
            # A partial refund or trade-in credit: the latest earlier purchase from the
            # same merchant (first word of the name) on this card that was at least as large.
            word = _first_word(t)
            candidates = [p for p in by_account[t["account_id"]] if word and _first_word(p) == word
                          and p["amount"] >= -t["amount"] and in_window(p)]
        if candidates:
            bought = max(candidates, key=lambda p: p["date"])  # the most recent matching purchase
            if bought["group"] != "Other":
                t["original_group"], t["group"] = "Other", bought["group"]
                t["refund_of"] = bought["transaction_id"]


# --- split transactions --------------------------------------------------------

MAX_SPLIT_PARTS = 10


def load_splits(conn) -> dict[str, list[dict]]:
    out = defaultdict(list)
    for r in conn.execute("SELECT transaction_id, idx, amount, category, note FROM txn_splits ORDER BY transaction_id, idx"):
        out[r["transaction_id"]].append(dict(r))
    return out


def _expand_splits(conn, rows) -> list[dict]:
    """Replace each split transaction with its parts. A part is a copy of the
    transaction with its own id ("<id>~<n>"), amount, category and note; split_of
    points back to the original. Splits that no longer add up are skipped."""
    splits = load_splits(conn)
    if not splits:
        return rows
    out = []
    for t in rows:
        parts = splits.get(t["transaction_id"])
        if not parts or t["flow"] != "spend" or t["pending"]:
            out.append(t)
            continue
        if abs(sum(p["amount"] for p in parts) - t["amount"]) > 0.005:
            t["split_stale"] = True  # the bank's amount changed since the split was made
            out.append(t)
            continue
        for i, p in enumerate(parts):
            part = dict(t)
            part.update(transaction_id=f"{t['transaction_id']}~{i}", amount=round(p["amount"], 2),
                        split_of=t["transaction_id"], split_index=i, split_count=len(parts),
                        split_total=t["amount"], split_note=p["note"] or "")
            if p["category"] != t["group"]:
                part["original_group"] = t.get("original_group") or t["group"]
            part["group"] = p["category"]
            out.append(part)
    return out


def collapse_splits(rows) -> list[dict]:
    """The inverse view for things that reason about whole charges (recurring
    detection, forecast bills): one row per transaction at its full amount."""
    out = []
    for t in rows:
        if t.get("split_of") is None:
            out.append(t)
        elif t["split_index"] == 0:
            out.append({**t, "transaction_id": t["split_of"], "amount": t["split_total"]})
    return out


def save_split(conn, transaction_id: str, parts: list, who: str | None) -> str | None:
    """Validate and store a split. Returns an error message or None."""
    t = next((r for r in classify(conn, expand=False) if r["transaction_id"] == transaction_id), None)
    if not t:
        return "That transaction no longer exists. Reload and try again."
    if t["pending"]:
        return "Pending transactions can't be split yet; try again once it posts."
    if t["flow"] != "spend":
        return "Only spending (and refunds) can be split, not transfers or income."
    if not isinstance(parts, list) or not 2 <= len(parts) <= MAX_SPLIT_PARTS:
        return f"A split needs 2 to {MAX_SPLIT_PARTS} parts."
    valid = {c.lower(): c for c in all_categories(conn)}
    clean = []
    for p in parts:
        if not isinstance(p, dict):
            return "Bad split part."
        try:
            amount = round(float(p.get("amount")), 2)
        except (TypeError, ValueError):
            return "Each part needs an amount."
        category = valid.get(str(p.get("category") or "").lower())
        if not category:
            return "Each part needs a category."
        if amount == 0 or (amount > 0) != (t["amount"] > 0):
            return "Each part must be a non-zero amount in the same direction as the transaction."
        note = " ".join(str(p.get("note") or "").split())[:60]
        clean.append((amount, category, note))
    if abs(sum(a for a, _, _ in clean) - t["amount"]) > 0.005:
        return f"The parts add up to {sum(a for a, _, _ in clean):.2f}, not {t['amount']:.2f}."
    with conn:
        _remember(conn, f"Split {_label(t.get('custom_name') or original_name(t))} into {len(clean)} parts", who, split_ids=[transaction_id])
        conn.execute("DELETE FROM txn_splits WHERE transaction_id = ?", (transaction_id,))
        conn.executemany("INSERT INTO txn_splits (transaction_id, idx, amount, category, note, created_by) VALUES (?, ?, ?, ?, ?, ?)",
                         [(transaction_id, i, a, c, n or None, who) for i, (a, c, n) in enumerate(clean)])
    return None


def delete_split(conn, transaction_id: str, who: str | None = None) -> bool:
    with conn:
        if conn.execute("SELECT 1 FROM txn_splits WHERE transaction_id = ?", (transaction_id,)).fetchone():
            row = conn.execute("SELECT name FROM transactions WHERE transaction_id = ?", (transaction_id,)).fetchone()
            _remember(conn, f"Put {_label(row['name']) if row else 'a transaction'} back together", who, split_ids=[transaction_id])
        return conn.execute("DELETE FROM txn_splits WHERE transaction_id = ?", (transaction_id,)).rowcount > 0


# --- the same purchase seen twice -----------------------------------------------------------------------------

DUPLICATE_DAYS = 2


def _words(name: str) -> set[str]:
    return {w for w in re.findall(r"[a-z]{4,}", (name or "").lower())}


def _source(account_id: str) -> str:
    """'manual-mint' for an imported account, '' for a bank connection."""
    parts = account_id.split("-")
    return "-".join(parts[:2]) if account_id.startswith("manual-") else ""


def find_duplicates(rows) -> list[dict]:
    """Pairs that look like one purchase recorded twice: the same amount within a couple of days, with a word in
    common in the names, in two accounts that come from different places (an import and a bank connection, or
    two imports). Two accounts that both sync from the bank are never paired: those are really two purchases.
    Each transaction is in at most one pair; the bank connection's copy is the one kept."""
    cand = [t for t in rows if not t["pending"] and t["flow"] in ("spend", "income", "inflow") and t["amount"] != 0]
    by_amount = defaultdict(list)
    for t in cand:
        by_amount[round(t["amount"], 2)].append(t)
    used, pairs = set(), []
    for group in by_amount.values():
        group.sort(key=lambda t: (t["date"], t["transaction_id"]))
        for i, a in enumerate(group):
            if a["transaction_id"] in used:
                continue
            for b in group[i + 1:]:
                if (b["transaction_id"] in used or a["account_id"] == b["account_id"]
                        or _source(a["account_id"]) == _source(b["account_id"])
                        or abs((date.fromisoformat(a["date"]) - date.fromisoformat(b["date"])).days) > DUPLICATE_DAYS
                        or not (_words(a["name"]) & _words(b["name"]))):
                    continue
                keep, drop = (a, b) if not _source(a["account_id"]) or _source(b["account_id"]) else (b, a)
                used.update((a["transaction_id"], b["transaction_id"]))
                pairs.append({"keep": keep, "drop": drop})
                break
    pairs.sort(key=lambda p: p["keep"]["date"], reverse=True)
    return pairs


def merge_duplicates(conn, pairs: list[tuple[str, str]], who: str | None) -> int:
    """Merge each (keep_id, drop_id). Undo takes the whole merge back."""
    pairs = [(k, d) for k, d in pairs if k != d]
    if not pairs:
        return 0
    with conn:
        _remember(conn, f"Merged {len(pairs)} duplicate transaction{'s' if len(pairs) != 1 else ''}", who, merge_ids=[d for _, d in pairs])
        for keep, drop in pairs:
            conn.execute("INSERT OR REPLACE INTO merged_txns (transaction_id, keep_id, created_by) VALUES (?, ?, ?)", (drop, keep, who))
    return len(pairs)


def _apply_rules(conn, rows) -> None:
    rules = list_rules(conn)
    by_txn = {r["match"]: r for r in rules if r["match_type"] == "transaction"}
    by_merchant = {r["match"].lower(): r for r in rules if r["match_type"] == "merchant"}
    for t in rows:
        t["original_name"] = original_name(t)
        merchant_rule = by_merchant.get(t["original_name"].lower())
        txn_rule = by_txn.get(t["transaction_id"])
        category = None
        # Layered: a transaction rule overrides only the fields it sets, so a
        # category change on a few rows keeps the merchant-wide custom name.
        for rule in (merchant_rule, txn_rule):
            if not rule:
                continue
            if rule["custom_name"]:  # '' = keep the name from the layer below
                t["custom_name"] = rule["custom_name"]
            if rule["category"]:
                category = rule["category"]
        rule = txn_rule or merchant_rule
        if rule:
            t["rule_id"], t["rule_scope"], t["rule_category"] = rule["id"], rule["match_type"], category
        if category and category != t["group"]:
            t["original_group"], t["group"] = t["group"], category


# --- who spent it -------------------------------------------------------------
# Each transaction belongs to a person or to the household: the card member when
# the card reports one per charge (Amex, Apple Card statements), otherwise who the
# account is set to be used by (account_users, Net worth and debt tab), else Shared.
SHARED = "Shared"


def first_name(owner: str | None) -> str | None:
    """'ALEX D SMITH 4008' or 'Alex Smith' -> 'Alex'."""
    return owner.split()[0].title() if owner and owner.split() else None


def account_users(conn) -> dict[str, str]:
    return {r[0]: r[1] for r in conn.execute("SELECT account_id, used_by FROM account_users")}


SAVINGS_WORDS = re.compile(r"\bSAVINGS?\b|\bSAV\b")


def _to_savings(t: dict, name: str, detailed: str) -> bool:
    """An outgoing transfer the bank calls a savings transfer, or one whose description says savings
    ("TRANSFER TO SAVINGS", "ONLINE XFER TO SAV 1234"). Only transfers: a payment or purchase never counts."""
    return detailed == "TRANSFER_OUT_SAVINGS" or (t["category_primary"] == "TRANSFER_OUT" and bool(SAVINGS_WORDS.search(name)))


def household(conn) -> list[str]:
    """The people transactions can belong to: those named in Settings, card
    members seen in the data, and anyone an account is set to."""
    names = set(household_config.load(conn)["people"]) | {first_name(n) for n in settings.people(conn)}
    names |= {first_name(r[0]) for r in conn.execute(
        "SELECT DISTINCT json_extract(raw, '$.account_owner') FROM transactions "
        "WHERE json_extract(raw, '$.account_owner') IS NOT NULL")}
    names |= {v for v in account_users(conn).values() if v != SHARED}
    return sorted(n for n in names if n)


def accounts_with_card_members(conn) -> set[str]:
    return {r[0] for r in conn.execute(
        "SELECT DISTINCT account_id FROM transactions WHERE json_extract(raw, '$.account_owner') IS NOT NULL")}


def set_account_user(conn, account_id: str, used_by: str, who: str | None) -> str | None:
    """Set who uses an account. Returns an error message, or None."""
    if not conn.execute("SELECT 1 FROM accounts WHERE account_id = ?", (account_id,)).fetchone():
        return "unknown account"
    allowed = {n.lower(): n for n in household(conn) + [SHARED]}
    if (used_by or "").lower() not in allowed:
        return f"Choose one of: {', '.join(allowed.values())}."
    with conn:
        conn.execute("""INSERT INTO account_users (account_id, used_by, updated_by) VALUES (?, ?, ?)
                        ON CONFLICT(account_id) DO UPDATE SET used_by = excluded.used_by,
                        updated_by = excluded.updated_by, updated_at = datetime('now')""",
                     (account_id, allowed[used_by.lower()], who))
    return None


def _on_p2p(t) -> bool:
    """A linked Venmo/PayPal account (they report themselves as checking)."""
    return any(app in (t.get("institution") or "").upper() for app in household_config.load()["p2p_apps"])


def _person_payment(t) -> bool:
    """Venmo/PayPal activity with a person: these carry a memo in quotes
    (e.g. Name "dinner"), even when the feed labels them as transfers."""
    return _on_p2p(t) and '"' in (t.get("name") or "")


def _is_movement(t) -> bool:
    return t["category_primary"] in MOVEMENT_PRIMARIES and not _person_payment(t)


def classify(conn, expand: bool = True) -> list[dict]:
    """Return every transaction as a dict with `flow` and `group` added. Split
    transactions come back as their parts unless expand=False."""
    cfg = household_config.load(conn)   # the helpers below read the same rules
    p2p_apps = cfg["p2p_apps"]
    rows = [dict(r) for r in conn.execute(
        """SELECT t.transaction_id, t.account_id, t.date, t.name, t.merchant_name,
                  t.amount, t.category_primary, t.category_detailed, t.pending,
                  a.type AS account_type, a.subtype AS account_subtype,
                  i.institution_name AS institution,
                  json_extract(t.raw, '$.account_owner') AS account_owner,
                  CASE WHEN json_valid(t.raw) THEN
                    json_extract(t.raw, '$.payment_meta.payment_processor') = 'PayPal'
                    OR EXISTS (SELECT 1 FROM json_each(t.raw, '$.counterparties')
                               WHERE json_extract(value, '$.type') = 'payment_app'
                                 AND json_extract(value, '$.name') = 'PayPal')
                  END AS via_paypal
           FROM transactions t JOIN accounts a USING (account_id) JOIN items i USING (item_id)
           -- Loan accounts only mirror payments already counted from checking.
           WHERE a.type != 'loan'
           ORDER BY t.date"""
    )]

    used = account_users(conn)
    for t in rows:
        t["spent_by"] = first_name(t["account_owner"]) or used.get(t["account_id"], SHARED)

    internal: set[str] = set()
    merged = {r[0] for r in conn.execute("SELECT transaction_id FROM merged_txns")}
    internal |= merged

    # Pair an outflow on one linked account with an equal inflow on another
    # within a few days: a transfer between your own accounts.
    inflows = defaultdict(list)
    for t in rows:
        if t["amount"] < 0 and not t["pending"] and _is_movement(t):
            inflows[round(-t["amount"], 2)].append(t)
    for t in rows:
        if t["amount"] <= 0 or t["pending"] or not _is_movement(t):
            continue
        d = date.fromisoformat(t["date"])
        for cand in inflows.get(round(t["amount"], 2), []):
            if (cand["account_id"] != t["account_id"]
                    and cand["transaction_id"] not in internal
                    and abs((date.fromisoformat(cand["date"]) - d).days) <= PAIR_WINDOW_DAYS):
                internal.update((t["transaction_id"], cand["transaction_id"]))
                t["pair_account"], cand["pair_account"] = cand["account_id"], t["account_id"]
                break

    # Card-side payment credits are never spending or income. Banks label them
    # differently (Chase uses "transfer in"), so any payment-type credit counts.
    for t in rows:
        if t["account_type"] != "credit":
            continue
        payment_label = "PAYMENT" in (t["name"] or "").upper()
        if (t["category_detailed"] == "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT"
                or (t["amount"] < 0 and t["category_primary"] in ("TRANSFER_IN", "LOAN_PAYMENTS") and payment_label)):
            internal.add(t["transaction_id"])

    # A bank withdrawal that funded a purchase on a linked PayPal/Venmo account:
    # the purchase (with its real merchant) is the spending; the withdrawal is
    # just money moving. Match same amount within the window; each purchase once.
    # Payments to people count too (the feed files them as transfers out), and so
    # do Venmo payments listed without a memo.
    wallet_buys = defaultdict(list)
    for t in rows:
        if _on_p2p(t) and t["amount"] > 0 and not t["pending"] and t["transaction_id"] not in internal:
            wallet_buys[round(t["amount"], 2)].append(t)
    used: set[str] = set()
    for t in rows:
        name = (t["name"] or "").upper()
        if (t["amount"] <= 0 or t["pending"] or _on_p2p(t) or t["account_type"] == "credit"
                or t["transaction_id"] in internal or not any(app in name for app in p2p_apps)):
            continue
        d = date.fromisoformat(t["date"])
        for buy in wallet_buys.get(round(t["amount"], 2), []):
            if (buy["transaction_id"] not in used and name.find((buy["institution"] or "").split()[0].upper()) >= 0
                    and abs((date.fromisoformat(buy["date"]) - d).days) <= PAIR_WINDOW_DAYS):
                used.add(buy["transaction_id"])
                internal.add(t["transaction_id"])
                t["pair_account"] = buy["account_id"]
                break

    # The reverse: money that arrived on a linked PayPal/Venmo account (a friend
    # paying you back, a refund) and was then moved to the bank. It was counted
    # when it arrived, so the bank deposit is just money moving.
    wallet_gets = defaultdict(list)
    for t in rows:
        if _on_p2p(t) and t["amount"] < 0 and not t["pending"] and t["transaction_id"] not in internal:
            wallet_gets[round(t["amount"], 2)].append(t)
    for t in rows:
        name = (t["name"] or "").upper()
        if (t["amount"] >= 0 or t["pending"] or _on_p2p(t) or t["account_type"] == "credit"
                or t["transaction_id"] in internal or not any(app in name for app in p2p_apps)):
            continue
        d = date.fromisoformat(t["date"])
        for got in wallet_gets.get(round(t["amount"], 2), []):
            if (got["transaction_id"] not in used and name.find((got["institution"] or "").split()[0].upper()) >= 0
                    and 0 <= (d - date.fromisoformat(got["date"])).days <= PAIR_WINDOW_DAYS):
                used.add(got["transaction_id"])
                internal.add(t["transaction_id"])
                t["pair_account"] = got["account_id"]
                break

    # A PayPal payment funded by a linked card shows up twice: on the PayPal
    # account the same day, and on the card a day or so later with the card
    # marking PayPal as the processor. The card charge is the spending (it's
    # on the statement and says whose card); the PayPal copy is a mirror.
    paypal_copies = defaultdict(list)
    for t in rows:
        # Any kind of PayPal entry: Plaid files some as loans (Uplift) or transfers.
        if _on_p2p(t) and "PAYPAL" in (t["institution"] or "").upper() and not t["pending"] \
                and t["transaction_id"] not in internal:
            paypal_copies[round(t["amount"], 2)].append(t)
    mirrors: dict[str, dict] = {}  # card charge id -> its PayPal copy
    for t in rows:
        if t["account_type"] != "credit" or t["pending"] or not t["via_paypal"] or t["transaction_id"] in internal:
            continue
        d = date.fromisoformat(t["date"])
        near = [c for c in paypal_copies.get(round(t["amount"], 2), [])
                if c["transaction_id"] not in internal and -1 <= (d - date.fromisoformat(c["date"])).days <= PAIR_WINDOW_DAYS]
        if near:
            copy = min(near, key=lambda c: abs((d - date.fromisoformat(c["date"])).days))
            internal.add(copy["transaction_id"])
            copy["pair_account"], copy["paid_by_card"] = t["account_id"], True
            mirrors[t["transaction_id"]] = copy

    # Money moved from a linked savings account into checking. The household's
    # rule: a month with any of this didn't pay for itself.
    subtype = {t["account_id"]: t["account_subtype"] for t in rows}
    acct_type = {t["account_id"]: t["account_type"] for t in rows}
    for t in rows:
        t["from_savings"] = (t["transaction_id"] in internal and t["amount"] < 0
                             and t["account_subtype"] == "checking"
                             and subtype.get(t.get("pair_account")) == "savings")

    splits = enabled_splits(conn)
    for t in rows:
        t["group"] = _group(t)
        if t["group"] in splits:
            t["group"] = split_child(t["group"], t["category_detailed"])
        name = (t["name"] or "").upper()
        detailed = t["category_detailed"] or ""
        on_bank = t["account_type"] != "credit"
        # A linked Venmo/PayPal account: money people send you lands here first.
        from_person = (_on_p2p(t) and t["amount"] < 0
                       and (t["category_primary"] != "TRANSFER_IN" or _person_payment(t)))
        if t["transaction_id"] in internal:
            t["flow"] = "internal"
            # Money moving between the household's own linked accounts. Label it for what it
            # is, not by the bank's category (which would say "Unlinked card payments").
            card = (t["account_type"] == "credit" or detailed == "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT"
                    or acct_type.get(t.get("pair_account")) == "credit")
            t["group"] = ("Merged duplicate" if t["transaction_id"] in merged
                          else "Paid with a linked card" if t.get("paid_by_card")
                          else "Card payment" if card else "Transfer")
        elif detailed in ("TRANSFER_OUT_INVESTMENT_AND_RETIREMENT_FUNDS", "TRANSFER_OUT_CRYPTO"):
            t["flow"], t["group"] = "invest", "Investing"
        elif on_bank and t["amount"] > 0 and _to_savings(t, name, detailed):
            # To a savings account that isn't linked (a linked one pairs up as "internal" above): the money is
            # saved, not spent. The way back in is already "inflow", not income.
            t["flow"], t["group"] = "invest", "Savings"
        elif (on_bank and any(e in name for e in cfg["employers"])
                and detailed != "INCOME_SALARY" and t["amount"] < 0):
            t["flow"], t["group"] = "work", "Work expenses (reimbursed)"
        elif (on_bank and any(c in name for c in cfg["work_card_issuers"])
                and detailed == "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT"):
            t["flow"], t["group"] = "work", "Work expenses (reimbursed)"
        elif (share := next((s for s in cfg["shared_bill_shares"]
                             if on_bank and t["amount"] < 0 and round(-t["amount"], 2) in s["amounts"]
                             and ("MOBILE CHECK" in name or any(app in name for app in p2p_apps)
                                  or from_person)), None)):
            t["flow"], t["group"] = "spend", share["group"]
            t["merchant_name"] = share["label"]
        elif t["category_primary"] == "INCOME":
            t["flow"] = "income"
        elif (on_bank and t["amount"] < 0 and t["category_primary"] == "TRANSFER_IN"
                and any(app in name for app in p2p_apps)) or from_person:
            t["flow"], t["group"] = "spend", "Reimbursements"
        elif t["amount"] < 0 and on_bank:
            t["flow"] = "inflow"
        else:
            t["flow"] = "spend"
    _apply_rules(conn, rows)
    by_id = {t["transaction_id"]: t for t in rows}
    for card_id, copy in mirrors.items():
        card = by_id[card_id]
        # A rule set on the PayPal copy (its merchant name is usually clearer)
        # carries over to the card charge, unless the charge has its own.
        if copy.get("rule_id") and not card.get("rule_id"):
            card["custom_name"] = card.get("custom_name") or copy.get("custom_name") or copy["original_name"]
            if copy.get("rule_category"):
                card["original_group"], card["group"] = card["group"], copy["rule_category"]
        elif not card.get("custom_name") and copy.get("merchant_name"):
            card["custom_name"] = copy["merchant_name"]  # "Rapidseedbox LTD", not "Rseedbox"
        copy["group"] = "Paid with a linked card"
    _file_credits(rows)  # after rules, so a refund follows its purchase's household-chosen category
    return _expand_splits(conn, rows) if expand else rows
