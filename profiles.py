"""What the advisor knows that bank data can't say, kept in the database and edited on the
Household page: one profile for the household, one for each person in it, loans the banks
don't fully describe, the advice log, and the household's sorting rules.

Everyone who signs in sees the same household and every person's profile, and the Ask tab,
the Overview's insights and the monthly review all read the same picture, whoever is
asking. Anyone who isn't view-only may change the household's parts; a person's own
profile may be changed by that person or by an owner (can_edit_person).

Older installs kept these in data/household.toml, loans.toml, profile.toml and
advisor-feedback.md. import_files() copies each into the database once (only into a part
that is still empty) and renames the file with ".imported", so it's clear it is no longer
read. The personal details from profile.toml (income, retirement, benefits) and the
employer and work cards from household.toml go to the owner's profile (owner_person).
"""

import datetime
import json
import re
import tomllib

import db

HOUSEHOLD, RULES, PERSON = "household", "rules", "person:"
MAX_ITEMS, MAX_TEXT, MAX_LOANS, MAX_LOG = 40, 2000, 40, 500
DECISIONS = ("accepted", "declined", "done", "later", "noted")
LOAN_TYPES = ("mortgage", "car", "student", "card", "personal", "other")

# What each profile holds. Lists are one item per line on the page.
HOUSEHOLD_LISTS = ("goals", "context", "upcoming_changes", "open_items")
PERSON_LISTS = ("goals", "notes", "retirement_accounts", "employers", "work_card_issuers")
PERSON_NUMBERS = {"gross_annual_income": (0, 100_000_000), "retirement_contribution_percent": (0, 100),
                  # for the retirement projection (retirement.py)
                  "birth_year": (1900, 2100), "retirement_age": (30, 90), "retirement_savings_other": (0, 10_000_000_000)}
PERSON_TEXT = ("employer_match", "hsa_or_fsa")
# How we count things: the shape household_config._parse reads.
RULE_LISTS = ("loan_payees", "p2p_apps")


class ProfileError(ValueError):
    """Bad input. The message is safe to show to the person."""


def first_name(name) -> str | None:
    return str(name).split()[0].title() if name and str(name).split() else None


# --- reading and writing --------------------------------------------------------------

def _row(conn, scope: str):
    return conn.execute("SELECT data, updated_at, updated_by FROM profiles WHERE scope = ?", (scope,)).fetchone()


def get(conn, scope: str) -> dict:
    row = _row(conn, scope)
    return json.loads(row["data"]) if row else {}


def _put(conn, scope: str, data: dict, who: str | None) -> None:
    with conn:
        conn.execute("""INSERT INTO profiles (scope, data, updated_by) VALUES (?, ?, ?)
                        ON CONFLICT(scope) DO UPDATE SET data = excluded.data, updated_by = excluded.updated_by,
                        updated_at = datetime('now')""", (scope, json.dumps(data), who))


def _updated(conn, scope: str) -> str | None:
    row = _row(conn, scope)
    return row["updated_at"][:10] if row else None


# --- cleaning what people type ---------------------------------------------------------------

def _text(value, label: str, limit: int = MAX_TEXT) -> str:
    text = " ".join(str(value or "").split())
    if len(text) > limit:
        raise ProfileError(f"{label} is too long (up to {limit} characters).")
    return text


def _list(value, label: str) -> list[str]:
    """A list from a list or from text with one item per line; blank lines dropped."""
    items = value.splitlines() if isinstance(value, str) else list(value or [])
    out = [t for t in (_text(v, label) for v in items) if t]
    if len(out) > MAX_ITEMS:
        raise ProfileError(f"{label}: up to {MAX_ITEMS} lines.")
    return out


def _number(value, label: str, low: float, high: float) -> float | None:
    if value is None or str(value).strip() == "":
        return None
    try:
        n = float(str(value).replace(",", "").replace("$", "").replace("%", "").strip())
    except ValueError:
        raise ProfileError(f"{label} should be a number.") from None
    if not low <= n <= high:
        raise ProfileError(f"{label} should be between {low:g} and {high:,.0f}." if high >= 10_000 else f"{label} should be between {low:g} and {high:g}.")
    return int(n) if n == int(n) else n


def _date(value, label: str) -> str | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return datetime.date.fromisoformat(text[:10]).isoformat()
    except ValueError:
        raise ProfileError(f"{label} should be a date (YYYY-MM-DD).") from None


def clean_household(raw: dict) -> dict:
    out = {k: _list(raw.get(k), k.replace("_", " ").capitalize()) for k in HOUSEHOLD_LISTS}
    # The household's own rule, off unless they choose it: a month that drew on savings didn't pay for itself.
    if raw.get("savings_rule") in (True, "true", "on", 1, "1"):
        out["savings_rule"] = True
    home = raw.get("home_value")
    value, as_of = (home.get("value"), home.get("as_of")) if isinstance(home, dict) else (home, raw.get("home_value_as_of"))
    value = _number(value, "Home value", 0, 1_000_000_000)
    if value is not None:
        out["home_value"] = {"value": value, "as_of": _date(as_of, "The date you looked up the home value")}
    fees = {}
    for mask, when in (raw.get("annual_fee_removed") or {}).items():
        mask = re.sub(r"\D", "", str(mask))
        if not mask:
            continue
        if len(mask) > 6:
            raise ProfileError("For a card whose annual fee was removed, enter its last 4 digits.")
        fees[mask] = _date(when, f"The date the fee was removed from the card ending {mask}") or datetime.date.today().isoformat()
    if fees:
        out["annual_fee_removed"] = fees
    return out


def clean_person(raw: dict) -> dict:
    labels = {"goals": "Goals", "notes": "Notes", "retirement_accounts": "Retirement accounts",
              "employers": "Employers", "work_card_issuers": "Work cards"}
    out = {k: _list(raw.get(k), labels[k]) for k in PERSON_LISTS}
    names = {"gross_annual_income": "Yearly income before tax", "retirement_contribution_percent": "Retirement contribution",
             "birth_year": "Year of birth", "retirement_age": "Age to retire", "retirement_savings_other": "Retirement savings not linked here"}
    for k, (low, high) in PERSON_NUMBERS.items():
        n = _number(raw.get(k), names[k], low, high)
        if n is not None:
            out[k] = n
    for k in PERSON_TEXT:
        t = _text(raw.get(k), "Employer match" if k == "employer_match" else "HSA or FSA", 200)
        if t:
            out[k] = t
    return out


def _upper(values, label: str) -> list[str]:
    return [v.upper() for v in _list(values, label)]


def _parse_bonus(value) -> list[dict]:
    """Bonus categories from a list, or from text like "FOOD_AND_DRINK_GROCERIES 6 6000; TRANSPORTATION_GAS 3"
    (category code, percent back, and an optional yearly cap)."""
    if isinstance(value, list):
        return value
    out = []
    for part in re.split(r"[;\n]", str(value or "")):
        words = part.replace("%", " ").replace("$", "").replace(",", "").split()
        if not words:
            continue
        nums = [w for w in words[1:] if w.lower() not in ("up", "to", "cap")]
        try:
            entry = {"prefix": words[0].upper(), "rate": float(nums[0])}
            if len(nums) > 1:
                entry["cap"] = float(nums[1])
        except (IndexError, ValueError):
            raise ProfileError(f'Bonus category "{part.strip()}": write the category code, then the percent back, '
                               'then the yearly cap if there is one.') from None
        out.append(entry)
    return out


def clean_rules(raw: dict, strict: bool = True) -> dict:
    """strict=False (importing an old file) drops a half-filled entry instead of refusing it."""
    out = {"loan_payees": _upper(raw.get("loan_payees"), "Loan payees"),
           "p2p_apps": _upper(raw.get("p2p_apps") if raw.get("p2p_apps") is not None else ["VENMO", "PAYPAL"],
                              "Payment apps")}
    groups = raw.get("merchant_groups") or {}
    if isinstance(groups, list):
        groups = {g.get("merchant"): g.get("group") for g in groups}
    out["merchant_groups"] = {}
    for merchant, group in groups.items():
        merchant, group = _text(merchant, "Merchant", 80).upper(), _text(group, "Category", 60)
        if merchant and group:
            out["merchant_groups"][merchant] = group
        elif (merchant or group) and strict:
            raise ProfileError("Each merchant fix needs both the merchant's name and the category.")
    out["shared_bill_share"] = []
    for s in raw.get("shared_bill_share") or []:
        amounts = s.get("amounts")
        if isinstance(amounts, str):
            amounts = [a for a in re.split(r"[,\s]+", amounts.replace("$", "")) if a]
        try:
            amounts = sorted({round(float(a), 2) for a in amounts or []})
        except ValueError:
            raise ProfileError("Shared bill amounts should be numbers, separated by commas.") from None
        label, group = _text(s.get("label"), "Shared bill name", 60), _text(s.get("group"), "Category", 60)
        if amounts:
            out["shared_bill_share"].append({"label": label or "Shared bill share", "group": group or "Utilities",
                                             "amounts": amounts})
    out["card_rewards"] = []
    for c in raw.get("card_rewards") or []:
        name, account = _text(c.get("name"), "Card name", 60), _text(c.get("account"), "Account name", 60)
        if not name and not account:
            continue
        if not name or not account:
            if not strict:
                continue
            raise ProfileError("Each rewards card needs a name and part of the account's name.")
        out["card_rewards"].append({
            "name": name, "account": account,
            "annual_fee": _number(c.get("annual_fee"), f"{name}: annual fee", 0, 10_000) or 0,
            "base_rate": _number(c.get("base_rate") if c.get("base_rate") not in (None, "") else 1,
                                 f"{name}: base percent back", 0, 20),
            "category": [{"prefix": _text(b.get("prefix"), "Category code", 80).upper(),
                          "rate": _number(b.get("rate"), f"{name}: percent back", 0, 20) or 0,
                          **({"cap": _number(b["cap"], f"{name}: yearly cap", 0, 10_000_000)} if b.get("cap") else {})}
                         for b in _parse_bonus(c.get("category"))]})
    legacy = _text(raw.get("legacy_apple_owner"), "Apple Card owner", 30).lower()
    if legacy:
        out["legacy_apple_owner"] = legacy
    return out


def clean_loan(raw: dict) -> dict:
    name = _text(raw.get("name"), "Loan name", 60)
    if not name:
        raise ProfileError("Give each loan a name.")
    kind = (_text(raw.get("type"), "Loan type", 20) or "other").lower()
    mask = re.sub(r"\D", "", str(raw.get("account_mask") or raw.get("plaid_mask") or ""))
    return {"name": name, "type": kind if kind in LOAN_TYPES else "other",
            "match": _text(raw.get("match"), f"{name}: payee", 80).upper(),
            "account_mask": mask[-6:] or None,
            "balance": _number(raw.get("balance"), f"{name}: balance", 0, 100_000_000),
            "apr": _number(raw.get("apr"), f"{name}: interest rate", 0, 100),
            "escrow": _number(raw.get("escrow"), f"{name}: escrow", 0, 1_000_000),
            "promo_ends": _date(raw.get("promo_ends"), f"{name}: promotion end date")}


# --- saving ---------------------------------------------------------------------------------

def save_household(conn, raw: dict, who: str | None) -> None:
    _put(conn, HOUSEHOLD, clean_household(raw), who)


def save_person(conn, name: str, raw: dict, who: str | None) -> None:
    person = first_name(name)
    if not person:
        raise ProfileError("Choose whose profile this is.")
    _put(conn, PERSON + person, clean_person(raw), who)


def save_rules(conn, raw: dict, who: str | None) -> None:
    _put(conn, RULES, clean_rules(raw), who)


def loans(conn) -> list[dict]:
    return [dict(r) for r in conn.execute(
        "SELECT id, name, type, match, account_mask, balance, apr, escrow, promo_ends, updated_at FROM loans ORDER BY id")]


def save_loans(conn, items: list, who: str | None) -> None:
    """Replace the list of loans with these (the page sends them all)."""
    cleaned = [clean_loan(x) for x in items or [] if any(str(v or "").strip() for v in x.values())]   # blank rows dropped
    if len(cleaned) > MAX_LOANS:
        raise ProfileError(f"Up to {MAX_LOANS} loans.")
    names = [c["name"].lower() for c in cleaned]
    if len(names) != len(set(names)):
        raise ProfileError("Two loans have the same name; give each its own.")
    with conn:
        conn.execute("DELETE FROM loans")
        for c in cleaned:
            conn.execute("""INSERT INTO loans (name, type, match, account_mask, balance, apr, escrow, promo_ends, updated_by)
                            VALUES (:name, :type, :match, :account_mask, :balance, :apr, :escrow, :promo_ends, :who)""",
                         {**c, "who": who})


def advice_log(conn, limit: int = MAX_LOG) -> list[dict]:
    return [dict(r) for r in conn.execute(
        "SELECT id, logged_on, decision, recommendation, note, who FROM advice_log ORDER BY logged_on DESC, id DESC LIMIT ?",
        (limit,))]


def log_advice(conn, decision: str, recommendation: str, note: str | None, who: str | None,
               on: str | None = None) -> dict:
    decision = str(decision or "").lower()
    if decision not in DECISIONS:
        raise ProfileError("Choose what was decided.")
    rec = _text(recommendation, "The advice", MAX_TEXT)
    if not rec:
        raise ProfileError("Write down the advice this is about.")
    entry = {"logged_on": on or datetime.date.today().isoformat(), "decision": decision, "recommendation": rec,
             "note": _text(note, "The note", 300) or None, "who": first_name(who) if who else None}
    with conn:
        entry["id"] = conn.execute("""INSERT INTO advice_log (logged_on, decision, recommendation, note, who)
                                      VALUES (:logged_on, :decision, :recommendation, :note, :who)""", entry).lastrowid
    return entry


def delete_advice(conn, entry_id: int) -> bool:
    with conn:
        return conn.execute("DELETE FROM advice_log WHERE id = ?", (entry_id,)).rowcount > 0


def advice_line(e: dict) -> str:
    """One decision as the advisor reads it: '2026-12-01 · declined · Alex: refinance (note: ...)'."""
    parts = [e["logged_on"], e["decision"]] + ([e["who"]] if e.get("who") else [])
    return " · ".join(parts) + f": {e['recommendation']}" + (f" (note: {e['note']})" if e.get("note") else "")


# --- people and who may change what ---------------------------------------------------------

def people(conn) -> list[str]:
    """Everyone with a profile: the household's people (classify.household) and anyone who already has one."""
    import classify
    names = set(classify.household(conn))
    names |= {r[0][len(PERSON):] for r in conn.execute("SELECT scope FROM profiles WHERE scope LIKE 'person:%'")}
    return sorted(n for n in names if n)


def can_edit_person(user: dict, person: str) -> bool:
    """That person, or an owner. View-only people change nothing (the server refuses them first)."""
    if not user or user.get("role") == "viewer":
        return False
    return user.get("role", "owner") == "owner" or first_name(user.get("name")) == first_name(person)


# --- what everyone reads -----------------------------------------------------------------------

def advisor_view(conn) -> dict:
    """The household's profile, every person's, and the decisions on past advice: the one picture
    the Ask tab, the insights and the monthly review all use, whoever is asking."""
    household = {**get(conn, HOUSEHOLD), "updated": _updated(conn, HOUSEHOLD)}
    persons = {}
    for name in people(conn):
        data = get(conn, PERSON + name)
        if data:
            persons[name] = {**data, "updated": _updated(conn, PERSON + name)}
    # The goals tracked on the Goals tab (with an amount and a date) sit with whoever they belong to, next to the
    # goals written here, which have no number yet: one list of goals, the tracked ones first.
    import goals
    for g in goals.summary(conn):
        line = f"{g['name']} ({g['what']})"
        if g["person"]:
            persons.setdefault(g["person"], {}).setdefault("tracked_goals", []).append(line)
        else:
            household.setdefault("tracked_goals", []).append(line)
    return {"household": household, "people": persons,
            "advice_decisions": [advice_line(e) for e in advice_log(conn, 50)][::-1]}


def savings_rule(conn) -> bool:
    """The household counts a month that moved money from savings into checking as not paying for itself."""
    return bool(get(conn, HOUSEHOLD).get("savings_rule"))


SAVINGS_RULE_NOTE = ("from_savings is money moved from linked savings into checking that month. The household's own rule: "
                     "any month with from_savings above 0 did not pay for itself, even if net looks positive or checking "
                     "never went negative.")
SAVINGS_PLAIN_NOTE = ("from_savings is money moved from linked savings into checking that month. Mention it when it is large "
                      "or happens month after month, but it isn't a shortfall by itself: moving savings to pay for something "
                      "saved up for is normal.")


def savings_note(conn) -> str:
    return SAVINGS_RULE_NOTE if savings_rule(conn) else SAVINGS_PLAIN_NOTE


def anyone_has(view: dict, key: str) -> bool:
    return any(str(p.get(key, "")).strip() for p in view["people"].values())


def page_view(conn, user: dict) -> dict:
    """Everything the Household page shows, with what this person may change."""
    import classify
    me = first_name(user.get("name")) if user else None
    persons = [{"name": n, "data": get(conn, PERSON + n), "updated": _updated(conn, PERSON + n),
                "you": n == me, "can_edit": can_edit_person(user, n)} for n in people(conn)]
    persons.sort(key=lambda p: (not p["you"], p["name"]))
    import goals
    import settings
    tracked = goals.summary(conn)
    return {"household": get(conn, HOUSEHOLD), "household_updated": _updated(conn, HOUSEHOLD),
            "named": settings.people(conn), "tracked_goals": tracked,
            "people": persons, "loans": _loans_with_goals(conn, tracked), "advice": advice_log(conn),
            "rules": clean_rules(get(conn, RULES)), "categories": classify.all_categories(conn),
            "decisions": list(DECISIONS), "loan_types": list(LOAN_TYPES),
            "can_edit": bool(user) and user.get("role") != "viewer"}


def _loans_with_goals(conn, tracked: list[dict]) -> list[dict]:
    """Each loan with the pay-off goal that covers it, if there is one: an entered loan is the goal's
    position "loan:<name>", a linked one is the account with its last digits."""
    out = []
    for loan in loans(conn):
        keys = {"loan:" + loan["name"]}
        if loan["account_mask"]:
            keys |= {r[0] for r in conn.execute("SELECT account_id FROM accounts WHERE mask = ? AND type IN ('loan', 'credit')",
                                                (loan["account_mask"],))}
        goal = next((g["name"] for g in tracked if g["kind"] == "payoff" and keys & set(g["accounts"])), None)
        out.append({**loan, "goal": goal})
    return out


# --- moving over from the old files ----------------------------------------------------------

def owner_person(conn, env: str = "production") -> str | None:
    """Whose profile the single-person details from the old files go to: the first owner who signs
    in with a password, if they are one of the household's people, else the first person named."""
    import classify
    import settings
    household = classify.household(conn)
    row = None
    try:
        import households
        hid = db.current_household()
        sconn = db.server(env)
        try:
            found = [m for m in households.members(sconn, hid if hid is not None else households.default_id(env))
                     if m["role"] == "owner" and m["local_id"] is not None]
        finally:
            sconn.close()
        row = (found[0]["name"],) if found else None
    except Exception:
        row = None
    if row and first_name(row[0]) in household:
        return first_name(row[0])
    named = [first_name(n) for n in settings.people(conn)] + [first_name(n) for n in get(conn, RULES).get("people", [])]
    return next((n for n in named if n), household[0] if household else None)


def _empty(conn, scope: str) -> bool:
    return not get(conn, scope)


def _done(path) -> None:
    target = path.with_name(path.name + ".imported")
    n = 1
    while target.exists():
        n += 1
        target = path.with_name(f"{path.name}.imported-{n}")
    path.rename(target)


FEEDBACK_LINE = re.compile(r"^- (\d{4}-\d{2}-\d{2}) · (\w+)(?: · ([^:]+))?: (.*?)(?: \(note: (.*)\))?$")


def import_files(conn, data_dir=None, env: str = "production") -> tuple[list[str], list[str]]:
    """Copy household.toml, profile.toml, loans.toml and advisor-feedback.md into the database once.
    Each goes in only while its part of the database is empty; the file is then renamed *.imported.
    A file that can't be read is left where it is and reported. Returns (what was imported, problems)."""
    data_dir = data_dir or db.household_dir(env)
    done, problems = [], []
    personal = {}   # details for the owner's profile, gathered from both files
    for name, step in (("household.toml", _import_household), ("profile.toml", _import_profile),
                       ("loans.toml", _import_loans), ("advisor-feedback.md", _import_feedback)):
        path = data_dir / name
        if not path.exists():
            continue
        try:
            if step(conn, path, personal):
                _done(path)
                done.append(name)
        except (ValueError, OSError) as e:   # TOML errors and ProfileError are ValueErrors
            problems.append(f"{name}: {e}")
    by_person = personal.pop("by_person", {})
    if personal:
        owner = owner_person(conn, env)
        if owner:
            _merge_person(conn, owner, personal)
            done.append(f"personal details to {owner}'s profile")
        else:   # nobody named yet: keep them with the household so the advisor still sees them
            house = get(conn, HOUSEHOLD)
            house["context"] = list(house.get("context") or []) + [f"{k.replace('_', ' ')}: {v}" for k, v in personal.items()]
            _put(conn, HOUSEHOLD, clean_household(house), "imported")
    for name, details in by_person.items():
        _merge_person(conn, name, details)
        done.append(f"{name}'s own details")
    return done, problems


def _merge_person(conn, name: str, details: dict) -> None:
    """Add imported details to a person's profile: lists are added to, empty fields filled. A number
    that can't be read (e.g. "about 90k") is kept as a note instead of stopping the import."""
    mine = get(conn, PERSON + name)
    for k, v in details.items():
        if k in PERSON_LISTS:
            have = list(mine.get(k) or [])
            mine[k] = have + [x for x in (v if isinstance(v, list) else [v]) if x not in have]
        elif mine.get(k) in (None, "", []):
            if k in PERSON_NUMBERS:
                try:
                    _number(v, k, *PERSON_NUMBERS[k])
                except ProfileError:
                    mine["notes"] = list(mine.get("notes") or []) + [f"{k.replace('_', ' ')}: {v}"]
                    continue
            mine[k] = v
    _put(conn, PERSON + name, clean_person(mine), "imported")


def _import_household(conn, path, personal) -> bool:
    import settings
    if not _empty(conn, RULES):
        return False
    raw = tomllib.loads(path.read_text())
    names = [first_name(n) for n in raw.get("people", []) if first_name(n)]
    have = settings.people(conn)
    merged = have + [n for n in names if n.lower() not in {first_name(h).lower() for h in have}]
    if merged != have:
        settings.put(conn, people=merged[:settings.MAX_PEOPLE])
    for k in ("employers", "work_card_issuers"):
        if raw.get(k):
            personal[k] = raw[k]
    _put(conn, RULES, clean_rules({k: v for k, v in raw.items() if k not in ("people", "employers", "work_card_issuers")},
                                  strict=False), "imported")
    return True


def _import_profile(conn, path, personal) -> bool:
    if not _empty(conn, HOUSEHOLD):
        return False
    raw = tomllib.loads(path.read_text())
    known = set(HOUSEHOLD_LISTS) | {"home_value", "annual_fee_removed", "advisor_feedback", "profile_updated"}
    known |= set(PERSON_NUMBERS) | set(PERSON_TEXT) | {"retirement_accounts"}
    house = {k: raw.get(k) for k in HOUSEHOLD_LISTS}
    # Keys of their own (the file allowed any) become context lines, so nothing is lost.
    house["context"] = list(house.get("context") or []) + [f"{k.replace('_', ' ')}: {v}" for k, v in raw.items()
                                                           if k not in known]
    house["home_value"], house["annual_fee_removed"] = raw.get("home_value"), raw.get("annual_fee_removed")
    _put(conn, HOUSEHOLD, clean_household(house), "imported")
    for k in (*PERSON_NUMBERS, *PERSON_TEXT, "retirement_accounts"):
        v = raw.get(k)
        if v in (None, "", [], {}):
            continue
        if isinstance(v, dict) and "value" in v:   # { value = ..., as_of = ... }
            personal[k] = v["value"]
        elif isinstance(v, dict):                    # one value per person: { alex = ..., blair = ... }
            for who, val in v.items():
                if first_name(who):
                    personal.setdefault("by_person", {}).setdefault(first_name(who), {})[k] = val
        else:
            personal[k] = v
    # This step runs once (only while the household profile is empty), so its decisions go in even if
    # the advice file was imported first.
    on = str(raw.get("profile_updated") or "")[:10] or None
    for line in raw.get("advisor_feedback") or []:
        if str(line).strip():
            log_advice(conn, "noted", str(line), None, None, on=_date(on, "date") if on else None)
    return True


def _import_loans(conn, path, personal) -> bool:
    if loans(conn):
        return False
    save_loans(conn, tomllib.loads(path.read_text()).get("loan", []), "imported")
    return True


def _import_feedback(conn, path, personal) -> bool:
    for line in path.read_text().splitlines():
        if not line.startswith("- "):
            continue
        m = FEEDBACK_LINE.match(line.strip())
        if m and m.group(2).lower() in DECISIONS:
            on, decision, who, rec, note = m.groups()
        else:
            on, decision, who, rec, note = None, "noted", None, line[2:], None
        log_advice(conn, decision, rec, note, who, on=on)
    return True
