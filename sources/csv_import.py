"""Generic CSV import with a column mapping.

Banks all export slightly different CSVs. `read()` splits the file, `guess_mapping()`
proposes which column is which (shown to the person to confirm or fix), `parse()` turns
rows into a Statement, and a confirmed mapping can be saved as a profile so the next
file with the same headers needs no questions.
"""

import csv
import datetime
import io
import json
import re
from dataclasses import asdict, dataclass

from .base import Account, SourceError, Statement

MAX_ROWS = 50_000

SYNONYMS = {
    "date": ["transaction date", "posting date", "posted date", "date", "trans date", "booking date"],
    "description": ["description", "payee", "name", "memo", "details", "narrative", "merchant", "transaction description"],
    "amount": ["amount", "transaction amount", "amt"],
    "debit": ["debit", "withdrawal", "withdrawals", "money out", "paid out"],
    "credit": ["credit", "deposit", "deposits", "money in", "paid in"],
    "category": ["category", "type"],
    "merchant": ["merchant", "merchant name"],
}
DATE_FORMATS = ["%Y-%m-%d", "%m/%d/%Y", "%m/%d/%y", "%Y/%m/%d", "%d/%m/%Y", "%d/%m/%y",
                "%b %d, %Y", "%d %b %Y", "%d-%b-%Y", "%m-%d-%Y", "%d.%m.%Y"]


@dataclass
class Mapping:
    date: str
    description: str
    amount: str | None = None      # one signed column, or
    debit: str | None = None       # separate money-out / money-in columns
    credit: str | None = None
    category: str | None = None
    merchant: str | None = None
    spend_sign: str = "negative"   # sign of spending in a single amount column: "negative" or "positive"
    date_format: str | None = None  # None = detect

    def problems(self, headers: list[str]) -> list[str]:
        out = []
        for field in ("date", "description", "amount", "debit", "credit", "category", "merchant"):
            col = getattr(self, field)
            if col and col not in headers:
                out.append(f"The column \"{col}\" isn't in the file.")
        if not self.date:
            out.append("Choose the date column.")
        if not self.description:
            out.append("Choose the description column.")
        if not self.amount and not (self.debit or self.credit):
            out.append("Choose the amount column, or the debit and credit columns.")
        if self.spend_sign not in ("negative", "positive"):
            out.append("Spending must be negative or positive.")
        return out

    @classmethod
    def from_dict(cls, d: dict) -> "Mapping":
        allowed = {f for f in cls.__dataclass_fields__}
        return cls(**{k: (v or None) if k not in ("spend_sign",) else v for k, v in d.items() if k in allowed})


def read(text: str) -> tuple[list[str], list[dict]]:
    """(headers, rows) from CSV text. Tolerates a BOM, a few title lines above the header,
    and ; or tab delimiters."""
    text = text.lstrip("﻿")
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if len(lines) < 2:
        raise SourceError("The file has no rows.")
    try:
        delim = csv.Sniffer().sniff("\n".join(lines[:20]), delimiters=",;\t|").delimiter
    except csv.Error:
        delim = ","
    parsed = list(csv.reader(lines, delimiter=delim))
    width = max(len(r) for r in parsed[:20])
    start = next((i for i, r in enumerate(parsed[:20]) if len(r) >= max(2, width - 1)), 0)
    headers = [h.strip() for h in parsed[start]]
    if len(set(headers)) != len(headers) or not all(headers):
        headers = [h or f"Column {i + 1}" for i, h in enumerate(headers)]
        seen = {}
        for i, h in enumerate(headers):
            seen[h] = seen.get(h, 0) + 1
            if seen[h] > 1:
                headers[i] = f"{h} ({seen[h]})"
    rows = []
    for r in parsed[start + 1:]:
        if not any(c.strip() for c in r):
            continue
        rows.append({h: (r[i].strip() if i < len(r) else "") for i, h in enumerate(headers)})
        if len(rows) > MAX_ROWS:
            raise SourceError(f"That file has more than {MAX_ROWS:,} rows. Split it by year.")
    if not rows:
        raise SourceError("The file has a header but no transactions.")
    return headers, rows


def parse_amount(text: str) -> float:
    s = (text or "").strip()
    if not s:
        raise ValueError("no amount")
    neg = s.startswith("(") and s.endswith(")") or s.endswith("-") or s.startswith("-")
    s = re.sub(r"[^\d.,]", "", s)
    if "," in s and "." in s:
        # whichever comes last is the decimal mark
        s = s.replace(".", "").replace(",", ".") if s.rfind(",") > s.rfind(".") else s.replace(",", "")
    elif "," in s:
        s = s.replace(",", ".") if re.fullmatch(r"\d+,\d{1,2}", s) else s.replace(",", "")
    if not s:
        raise ValueError(f"not an amount: {text!r}")
    v = float(s)
    return -v if neg else v


def detect_date_format(values: list[str]) -> str:
    vals = [v.strip() for v in values if v and v.strip()]
    for fmt in DATE_FORMATS:
        try:
            for v in vals:
                datetime.datetime.strptime(v, fmt)
            return fmt
        except ValueError:
            continue
    raise SourceError("Couldn't read the dates in that column. Pick the right date column.")


def guess_mapping(headers: list[str], rows: list[dict]) -> Mapping | None:
    low = {h.lower(): h for h in headers}

    def find(field):
        for name in SYNONYMS[field]:
            if name in low:
                return low[name]
        return None
    date, desc = find("date"), find("description")
    amount, debit, credit = find("amount"), find("debit"), find("credit")
    if not date or not desc or not (amount or debit or credit):
        return None
    if amount and (debit or credit):
        debit = credit = None
    cat = find("category")
    merchant = find("merchant")
    if merchant == desc:
        merchant = None
    if cat == desc:
        cat = None
    m = Mapping(date=date, description=desc, amount=amount, debit=debit, credit=credit,
                category=cat, merchant=merchant)
    if amount:
        # Which sign is spending? Paychecks and deposits are money in.
        inflow = []
        for r in rows[:500]:
            if re.search(r"payroll|direct dep|salary|deposit|interest", r.get(desc, ""), re.I):
                try:
                    inflow.append(parse_amount(r[amount]) > 0)
                except ValueError:
                    pass
        if inflow:
            m.spend_sign = "negative" if sum(inflow) > len(inflow) / 2 else "positive"
        else:
            vals = []
            for r in rows[:500]:
                try:
                    vals.append(parse_amount(r[amount]))
                except ValueError:
                    pass
            m.spend_sign = "negative" if sum(v < 0 for v in vals) >= sum(v > 0 for v in vals) else "positive"
    try:
        m.date_format = detect_date_format([r.get(date, "") for r in rows])
    except SourceError:
        pass
    return m


def parse(text: str, mapping: Mapping, institution: str, account_name: str,
          acct_type: str = "depository", subtype: str = "checking", currency: str = "USD") -> Statement:
    headers, rows = read(text)
    bad = mapping.problems(headers)
    if bad:
        raise SourceError(" ".join(bad))
    fmt = mapping.date_format or detect_date_format([r.get(mapping.date, "") for r in rows])
    txns = []
    for line, r in enumerate(rows, start=2):
        try:
            when = datetime.datetime.strptime(r[mapping.date].strip(), fmt).date().isoformat()
        except ValueError:
            raise SourceError(f"Row {line}: the date \"{r[mapping.date]}\" doesn't match the format {fmt}.") from None
        try:
            if mapping.amount:
                v = parse_amount(r[mapping.amount])
                amount = -v if mapping.spend_sign == "negative" else v   # Plaid: positive = money out
            else:
                out = parse_amount(r[mapping.debit]) if mapping.debit and r.get(mapping.debit, "").strip() else 0.0
                inn = parse_amount(r[mapping.credit]) if mapping.credit and r.get(mapping.credit, "").strip() else 0.0
                amount = abs(out) - abs(inn)
        except ValueError as e:
            raise SourceError(f"Row {line}: {e}.") from None
        name = r[mapping.description].strip()
        if not name:
            name = (r.get(mapping.merchant or "", "") or "Unnamed").strip()
        txns.append({"date": when, "name": name, "amount": amount,
                     "merchant_name": (r.get(mapping.merchant) or None) if mapping.merchant else None,
                     "category": r.get(mapping.category, "") if mapping.category else ""})
    acct = Account(key=account_name, name=account_name, type=acct_type, subtype=subtype, currency=currency)
    return Statement(institution=institution, account=acct, txns=txns)


# --- saved profiles ---------------------------------------------------------------

def save_profile(conn, name: str, headers: list[str], mapping: Mapping) -> None:
    name = " ".join(name.split())[:60]
    if not name:
        raise SourceError("Give the saved format a name.")
    with conn:
        conn.execute("""INSERT INTO import_profiles (name, headers, mapping) VALUES (?, ?, ?)
                        ON CONFLICT(name) DO UPDATE SET headers = excluded.headers, mapping = excluded.mapping,
                        updated_at = datetime('now')""",
                     (name, json.dumps(headers), json.dumps(asdict(mapping))))


def find_profile(conn, headers: list[str]) -> tuple[str, Mapping] | None:
    """A saved mapping whose headers equal this file's."""
    for r in conn.execute("SELECT name, headers, mapping FROM import_profiles ORDER BY updated_at DESC"):
        if json.loads(r["headers"]) == headers:
            return r["name"], Mapping.from_dict(json.loads(r["mapping"]))
    return None


def balance_hint(headers: list[str], rows: list[dict], date_col: str | None) -> float | None:
    """The account's balance after the most recent row, when the file has a running-balance column (many bank
    exports do). Files run newest-first or oldest-first, so the order comes from the dates. None when there's
    no such column or it can't be read: the person can still type it."""
    col = next((h for h in headers if "balance" in h.lower()), None)
    if not col or not date_col or not rows:
        return None
    try:
        fmt = detect_date_format([r.get(date_col, "") for r in rows])
        first = datetime.datetime.strptime(rows[0][date_col].strip(), fmt)
        last = datetime.datetime.strptime(rows[-1][date_col].strip(), fmt)
        newest = rows[0] if first > last else rows[-1]
        return parse_amount(newest.get(col, ""))
    except (SourceError, ValueError, KeyError):
        return None


def preview(text: str, conn=None) -> dict:
    """What the wizard shows: headers, a few rows, the proposed mapping (a saved profile
    wins over the guess) and whether it came from a profile."""
    headers, rows = read(text)
    prof = find_profile(conn, headers) if conn is not None else None
    mapping = prof[1] if prof else guess_mapping(headers, rows)
    return {"headers": headers, "sample": rows[:5], "rows": len(rows),
            "mapping": asdict(mapping) if mapping else None, "profile": prof[0] if prof else None,
            "balance": balance_hint(headers, rows, mapping.date if mapping else None)}
