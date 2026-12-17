"""OFX / QFX statements (what most banks and card issuers offer as "Quicken" or "Money"
downloads). Reads both the old SGML form (tags without closing tags) and OFX 2 XML,
with the standard library only.

OFX amounts are positive for money in; the app uses Plaid's sign (positive = money out),
so amounts are flipped. Each transaction's own FITID becomes its id, so re-importing an
overlapping download never duplicates.
"""

import datetime
import html
import re

from .base import Account, SourceError, Statement

_SEGMENT = re.compile(r"<(STMTRS|CCSTMTRS)>", re.I)
_TYPES = {"CHECKING": "checking", "SAVINGS": "savings", "MONEYMRKT": "money market", "CREDITLINE": "line of credit",
          "CD": "cd"}


def _tag(block: str, name: str) -> str | None:
    m = re.search(rf"<{name}>\s*([^<\r\n]*)", block, re.I)
    return html.unescape(m.group(1).strip()) if m and m.group(1).strip() else None


def _date(raw: str | None) -> str:
    if not raw or not re.match(r"\d{8}", raw):
        raise SourceError(f"A transaction has a date I can't read ({raw!r}).")
    return datetime.datetime.strptime(raw[:8], "%Y%m%d").date().isoformat()


def looks_like_ofx(text: str) -> bool:
    head = text[:2000].upper()
    return "<OFX>" in head or "OFXHEADER" in head


def parse(text: str) -> list[Statement]:
    if not looks_like_ofx(text):
        raise SourceError("This doesn't look like an OFX or QFX file.")
    org = _tag(text, "ORG") or _tag(text, "FID") or "Imported account"
    starts = [m for m in _SEGMENT.finditer(text)]
    if not starts:
        raise SourceError("The file has no bank or credit card statements in it.")
    out = []
    for i, m in enumerate(starts):
        seg = text[m.start(): starts[i + 1].start() if i + 1 < len(starts) else len(text)]
        is_card = m.group(1).upper() == "CCSTMTRS"
        acct_id = _tag(seg, "ACCTID")
        if not acct_id:
            raise SourceError("A statement in the file has no account number.")
        kind = (_tag(seg, "ACCTTYPE") or "").upper()
        cur = (_tag(seg, "CURDEF") or "USD").upper()
        mask = acct_id[-4:]
        if is_card:
            acct = Account(key=acct_id, name=f"{org} card ···{mask}", type="credit", subtype="credit card",
                           mask=mask, currency=cur)
        else:
            sub = _TYPES.get(kind, "checking")
            acct = Account(key=acct_id, name=f"{org} {sub} ···{mask}",
                           type="depository", subtype=sub, mask=mask, currency=cur)
        bal = re.search(r"<LEDGERBAL>.*?<BALAMT>\s*([-+\d.,]+)", seg, re.I | re.S)
        if bal:
            v = float(bal.group(1).replace(",", ""))
            acct.balance = -v if is_card else v   # a card's OFX balance is negative when you owe
        txns = []
        for blk in re.findall(r"<STMTTRN>(.*?)(?=</STMTTRN>|<STMTTRN>|</BANKTRANLIST>|$)", seg, re.I | re.S):
            amt = _tag(blk, "TRNAMT")
            if amt is None:
                continue
            try:
                value = float(amt.replace(",", ""))
            except ValueError:
                raise SourceError(f"A transaction has an amount I can't read ({amt!r}).") from None
            name = _tag(blk, "NAME") or _tag(blk, "MEMO") or "Unnamed"
            txns.append({"date": _date(_tag(blk, "DTPOSTED")), "name": name, "amount": -value,
                         "fitid": _tag(blk, "FITID"), "category": _tag(blk, "TRNTYPE") or ""})
        out.append(Statement(institution=org, account=acct, txns=txns))
    return out
