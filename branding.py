"""Name, currency and region settings read once from the environment.

Kept in one small module so the server, the background jobs and the CLI agree.
All values are sanitized, so they are safe to put into HTML, JSON and JavaScript.
"""

import os
import re

# What the app calls itself on pages, notifications and the Plaid Link screen.
# Letters, digits, spaces and . - ' only.
APP_NAME = re.sub(r"[^\w .'-]", "", os.environ.get("APP_NAME", "")).strip()[:40] or "RexBank"

# ISO 4217 code and a BCP 47 locale, used to format money on the pages.
CURRENCY = os.environ.get("CURRENCY", "").strip().upper()
if not re.fullmatch(r"[A-Z]{3}", CURRENCY):
    CURRENCY = "USD"
LOCALE = os.environ.get("LOCALE", "")
if not re.fullmatch(r"[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})*", LOCALE):
    LOCALE = "en-US"

# Countries Plaid Link offers banks from (two-letter codes, comma separated).
PLAID_COUNTRIES = [c for c in (s.strip().upper() for s in os.environ.get("PLAID_COUNTRIES", "US").split(","))
                   if re.fullmatch(r"[A-Z]{2}", c)] or ["US"]

# Which year-end tax summary to show: "us" or "none". See taxes.py.
TAX_REGION = os.environ.get("TAX_REGION", "us").strip().lower()
