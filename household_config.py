"""The household's sorting rules, read from the database (profiles.py keeps them and the
Household page edits them): which payees are really loans, merchants the bank files under
the wrong category, shared-bill paybacks, rewards cards, payment apps, and each person's
employers and work cards.

The defaults are empty, so a fresh install classifies purely from the bank's own
categories until the household adds rules.
"""

import json

_cache = {"key": None, "cfg": None}


def _upper_list(values) -> tuple:
    return tuple(str(v).upper() for v in values or () if str(v).strip())


def _parse_cards(raw: dict) -> list:
    """[[card_rewards]] entries, with rates turned into fractions. Entries missing a
    name or account match are ignored."""
    cards = []
    for c in raw.get("card_rewards", []):
        name, match = str(c.get("name") or "").strip(), str(c.get("account") or "").strip().lower()
        if not name or not match:
            continue
        cats = []
        for cat in c.get("category", []):
            prefix, rate = str(cat.get("prefix") or "").strip().upper(), float(cat.get("rate") or 0)
            if prefix and rate > 0:
                cap = float(cat["cap"]) if cat.get("cap") else None
                cats.append((prefix, rate / 100, cap))
        cards.append({"name": name, "account": match, "annual_fee": float(c.get("annual_fee") or 0),
                      "base_rate": float(c.get("base_rate", 1)) / 100, "categories": cats})
    return cards


def _parse(raw: dict) -> dict:
    shares = []
    for s in raw.get("shared_bill_share", []):
        amounts = {round(float(a), 2) for a in s.get("amounts", [])}
        if amounts:
            shares.append({
                "label": s.get("label") or "Shared bill share",
                "group": s.get("group") or "Utilities",
                "amounts": amounts,
            })
    return {
        # First names of the people in the household (transactions can belong to
        # any of them). Card members found in the data are added automatically.
        "people": tuple(" ".join(str(n).split()).title() for n in raw.get("people", []) if str(n).strip()),
        # Whose Apple Card statements were imported before cards had owners; that
        # card keeps its original account and row ids. Leave empty on a new install.
        "legacy_apple_owner": str(raw.get("legacy_apple_owner") or "").strip().lower(),
        # Payees the bank labels as transfers that are really loan payments.
        "loan_payees": _upper_list(raw.get("loan_payees")),
        # Merchants the bank puts in the wrong category: {"PRICELINE": "Travel"}.
        "merchant_groups": {str(k).upper(): str(v)
                            for k, v in (raw.get("merchant_groups") or {}).items()},
        # Work expenses paid personally and reimbursed by an employer.
        "employers": _upper_list(raw.get("employers")),
        "work_card_issuers": _upper_list(raw.get("work_card_issuers")),
        # Money friends or family pay back for a shared bill, by fixed amount.
        "shared_bill_shares": shares,
        # Rewards cards, for the "what did this card earn" insight.
        "card_rewards": _parse_cards(raw),
        # Apps where money received is someone paying you back.
        "p2p_apps": _upper_list(raw.get("p2p_apps", ["VENMO", "PAYPAL"])),
    }


def load(conn=None) -> dict:
    """The parsed rules. With a connection they are read from the database (and re-parsed only when
    they changed); without one, the rules read last, which is how classification's per-transaction
    helpers see what classify(conn) just loaded."""
    if conn is None:
        return _cache["cfg"] or _parse({})
    rows = conn.execute("SELECT scope, data FROM profiles WHERE scope = 'rules' OR scope LIKE 'person:%' "
                        "ORDER BY scope").fetchall()
    key = tuple((r[0], r[1]) for r in rows)
    if _cache["cfg"] is None or _cache["key"] != key:
        raw, employers, cards = {}, [], []
        for scope, data in key:
            data = json.loads(data)
            if scope == "rules":
                raw = data
            else:   # each person's employers and work cards count for the whole household
                employers += data.get("employers") or []
                cards += data.get("work_card_issuers") or []
        _cache["cfg"], _cache["key"] = _parse({**raw, "employers": employers, "work_card_issuers": cards}), key
    return _cache["cfg"]
