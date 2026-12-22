"""Data sources: ways transactions get into the app.

Every source turns what it reads into a `Statement` (one account plus Plaid-shaped
transaction dicts) and `base.store()` writes it to the normal tables, so classification,
insights and the chat treat all sources the same. Imported data lives under items whose
id starts with "manual-", which the bank sync skips.

Sources here: generic CSV with a column mapping (`csv_import`), OFX/QFX files (`ofx`)
and a synthetic household for trying the app (`demo`). Plaid (`plaid.py`), SimpleFIN and Enable Banking sync from a bank.
"""
