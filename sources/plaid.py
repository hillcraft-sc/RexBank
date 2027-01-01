"""Plaid: the bank-connection source (optional; bring your own keys).

Everything that talks to Plaid lives here: the client, linking, and the transaction
sync. The rest of the app only sees the normal tables, so it works the same with
imported files, SimpleFIN or Enable Banking. `fin.py` keeps the command-line parts.
"""

import json
import time

import plaid
from plaid.api import plaid_api
from plaid.model.accounts_get_request import AccountsGetRequest
from plaid.model.country_code import CountryCode
from plaid.model.institutions_get_by_id_request import InstitutionsGetByIdRequest
from plaid.model.item_get_request import ItemGetRequest
from plaid.model.item_public_token_exchange_request import ItemPublicTokenExchangeRequest
from plaid.model.liabilities_get_request import LiabilitiesGetRequest
from plaid.model.link_token_create_hosted_link import LinkTokenCreateHostedLink
from plaid.model.link_token_create_request import LinkTokenCreateRequest
from plaid.model.link_token_get_request import LinkTokenGetRequest
from plaid.model.link_token_create_request_user import LinkTokenCreateRequestUser
from plaid.model.link_token_transactions import LinkTokenTransactions
from plaid.model.item_remove_request import ItemRemoveRequest
from plaid.model.products import Products
from plaid.model.sandbox_public_token_create_request import SandboxPublicTokenCreateRequest
from plaid.model.transactions_sync_request import TransactionsSyncRequest

import branding
import db
import secretstore

ApiException = plaid.ApiException
SANDBOX_INSTITUTION = "ins_109508"  # First Platypus Bank (Plaid test institution)


def make_client(env: str) -> plaid_api.PlaidApi:
    client_id, secret = secretstore.api_keys(env)
    host = plaid.Environment.Production if env == "production" else plaid.Environment.Sandbox
    config = plaid.Configuration(host=host, api_key={"clientId": client_id, "secret": secret})
    return plaid_api.PlaidApi(plaid.ApiClient(config))


def check_keys(env: str, client_id: str, secret: str) -> str | None:
    """Ask Plaid whether these keys work (one harmless lookup). None when they do, else what to tell the person."""
    from plaid.model.institutions_get_request import InstitutionsGetRequest
    host = plaid.Environment.Production if env == "production" else plaid.Environment.Sandbox
    client = plaid_api.PlaidApi(plaid.ApiClient(plaid.Configuration(host=host, api_key={"clientId": client_id, "secret": secret})))
    try:
        client.institutions_get(InstitutionsGetRequest(count=1, offset=0,
                                                       country_codes=[CountryCode(c) for c in branding.PLAID_COUNTRIES]))
    except plaid.ApiException as e:
        err = plaid_error(e)
        if err.get("error_code") in ("INVALID_API_KEYS", "INVALID_CLIENT_ID", "INVALID_SECRET"):
            which = "Production" if env == "production" else "Sandbox"
            return (f"Plaid didn't accept these keys. Check you copied the client ID and the {which} secret "
                    "(Plaid dashboard, Developers, Keys).")
        return "Plaid answered: " + (err.get("display_message") or err.get("error_message") or str(e.status))
    except Exception:
        return "Couldn't reach Plaid from this server. Check its internet connection and try again."
    return None


def plaid_error(e: plaid.ApiException) -> dict:
    try:
        return json.loads(e.body)
    except (TypeError, ValueError):
        return {"error_code": str(e.status), "error_message": str(e.reason)}


def register_item(client, conn, env: str, public_token: str) -> tuple[str, int, str]:
    """Exchange a public token, store the access token, record the item.

    The exchange result is persisted before anything else: the public token is
    single-use, so a retry after a successful exchange would fail."""
    exchange = client.item_public_token_exchange(
        ItemPublicTokenExchangeRequest(public_token=public_token)
    )
    access_token, item_id = exchange["access_token"], exchange["item_id"]
    secretstore.put_token(env, item_id, access_token, conn=conn)

    item = client.item_get(ItemGetRequest(access_token=access_token))["item"]
    inst_id = item.get("institution_id")
    inst_name = inst_id
    if inst_id:
        inst = client.institutions_get_by_id(
            InstitutionsGetByIdRequest(institution_id=inst_id, country_codes=[CountryCode(c) for c in branding.PLAID_COUNTRIES])
        )
        inst_name = inst["institution"]["name"]

    db.upsert_item(conn, item_id, inst_id, inst_name)
    accounts = client.accounts_get(AccountsGetRequest(access_token=access_token))["accounts"]
    for a in accounts:
        db.upsert_account(conn, item_id, a.to_dict())
    conn.commit()
    return inst_name, len(accounts), item_id



# --- link -------------------------------------------------------------------

def _link_kwargs(user_id: str, update_token: str | None, redirect_uri: str | None) -> dict:
    kwargs = dict(client_name=branding.APP_NAME, language="en",
                  country_codes=[CountryCode(c) for c in branding.PLAID_COUNTRIES],
                  user=LinkTokenCreateRequestUser(client_user_id=user_id))
    if redirect_uri:  # needed on every request, update mode included, for OAuth banks
        kwargs["redirect_uri"] = redirect_uri
    if update_token:
        kwargs["access_token"] = update_token  # update mode: no products
    else:
        kwargs.update(
            products=[Products("transactions")],
            # Consented up front, billed only on first use: liabilities (card and loan terms) now, investments
            # for later, so adding holdings never needs every household to re-consent (PLAID_PLAN.md).
            additional_consented_products=[Products("liabilities"), Products("investments")],
            transactions=LinkTokenTransactions(days_requested=730),
        )
    return kwargs


def create_link_token(client, user_id: str, update_token: str | None = None,
                      redirect_uri: str | None = None) -> str:
    """New connection, or update mode (repair) when update_token is given."""
    return client.link_token_create(LinkTokenCreateRequest(**_link_kwargs(user_id, update_token, redirect_uri)))["link_token"]


# The apps open Plaid's Hosted Link in the system's secure sign-in sheet (ASWebAuthenticationSession), never in a
# web view. It returns to the app at this address whether the person finished or gave up; the server then asks
# Plaid how the session ended. A self-hosted server has no universal link for the apps, so there is no OAuth
# redirect_uri here: Plaid's hosted page handles the bank's sign-in itself (see PLAID_PLAN.md, open questions).
APP_COMPLETION_URI = "rexbank://bank-done"
HOSTED_LIFETIME = 1800


def create_hosted_link(client, user_id: str, update_token: str | None = None) -> tuple[str, str]:
    """A Hosted Link session for an app: (link_token, hosted_link_url). The link_token stays on the server."""
    kwargs = _link_kwargs(user_id, update_token, None)
    kwargs["hosted_link"] = LinkTokenCreateHostedLink(completion_redirect_uri=APP_COMPLETION_URI,
                                                      url_lifetime_seconds=HOSTED_LIFETIME)
    r = client.link_token_create(LinkTokenCreateRequest(**kwargs))
    return r["link_token"], r["hosted_link_url"]


def hosted_outcome(client, link_token: str) -> dict:
    """How a Hosted Link session ended, from /link/token/get (the documented way without a webhook receiver):
    {"state": "open" | "exited" | "done", "added": [(public_token, institution_id), ...], "session": id}."""
    r = client.link_token_get(LinkTokenGetRequest(link_token=link_token)).to_dict()
    sessions = r.get("link_sessions") or []
    if not sessions:
        return {"state": "open", "added": [], "session": None}
    s = sessions[-1]
    added = [(x["public_token"], (x.get("institution") or {}).get("institution_id"))
             for x in ((s.get("results") or {}).get("item_add_results") or []) if x.get("public_token")]
    if added or (s.get("finished_at") and not s.get("exit")):
        return {"state": "done", "added": added, "session": s.get("link_session_id")}
    return {"state": "exited" if s.get("exit") or s.get("finished_at") else "open", "added": [], "session": s.get("link_session_id")}


def linked_institution(conn, institution_id: str | None):
    """An existing item at this institution, so a second login isn't created."""
    if not institution_id:
        return None
    return conn.execute("SELECT * FROM items WHERE institution_id = ?", (institution_id,)).fetchone()


# --- sync -------------------------------------------------------------------

def sync_transactions(client, conn, access_token, item) -> tuple[int, int, int]:
    """Pull all pages, then write them and the new cursor together. If the data
    changes mid-pagination, start over from the cursor we began with."""
    start_cursor = item["cursor"]
    for attempt in range(3):
        cursor, pages, retries = start_cursor, [], 0
        try:
            while True:
                resp = client.transactions_sync(
                    TransactionsSyncRequest(access_token=access_token, cursor=cursor, count=500)
                ).to_dict()
                # A brand-new item may not have transactions ready yet; Plaid returns an
                # empty cursor in that case. Once history is complete, empty means empty.
                status = str(resp.get("transactions_update_status"))
                if (not resp["next_cursor"] and status != "HISTORICAL_UPDATE_COMPLETE"
                        and retries < 10):
                    retries += 1
                    time.sleep(3)
                    continue
                pages.append(resp)
                cursor = resp["next_cursor"]
                if not resp["has_more"]:
                    break
            break
        except plaid.ApiException as e:
            if plaid_error(e).get("error_code") != "TRANSACTIONS_SYNC_MUTATION_DURING_PAGINATION" or attempt == 2:
                raise
    added = modified = removed = 0
    for resp in pages:
        for t in resp["added"]:
            db.upsert_transaction(conn, t); added += 1
        for t in resp["modified"]:
            db.upsert_transaction(conn, t); modified += 1
        for t in resp["removed"]:
            db.delete_transaction(conn, t["transaction_id"]); removed += 1
    conn.execute(
        "UPDATE items SET cursor = ?, last_synced_at = datetime('now') WHERE item_id = ?",
        (cursor, item["item_id"]),
    )
    return added, modified, removed


def sync_all(env: str, item_ids=None, log=print) -> list[tuple[str, str]]:
    """Sync every item (or just item_ids). Returns [(institution, error_code)] for failures."""
    conn = db.connect(env)
    # Imported (manual) accounts have no Plaid connection to sync.
    items = [i for i in conn.execute("SELECT * FROM items").fetchall() if not i["item_id"].startswith("manual-")]
    if item_ids:
        items = [i for i in items if i["item_id"] in item_ids]
    if not items:  # nothing linked through Plaid: no keys needed
        conn.close()
        return []
    client = make_client(env)
    failed = []
    for item in items:
        label = item["institution_name"] or item["item_id"]
        token = secretstore.get_token(env, item["item_id"])
        if not token:
            log(f"{label}: no access token stored, skipping")
            failed.append((label, "NO_TOKEN"))
            continue
        try:
            accounts = client.accounts_get(AccountsGetRequest(access_token=token))["accounts"]
            for a in accounts:
                db.upsert_account(conn, item["item_id"], a.to_dict())

            a, m, r = sync_transactions(client, conn, token, item)

            cards = 0
            if any(str(acc["type"]) == "credit" for acc in accounts):
                try:
                    liab = client.liabilities_get(LiabilitiesGetRequest(access_token=token))
                    for c in liab["liabilities"].get("credit") or []:
                        db.upsert_credit_liability(conn, c.to_dict()); cards += 1
                except plaid.ApiException as e:
                    err = plaid_error(e)
                    log(f"  {label}: liabilities unavailable ({err.get('error_code')})")
            # /item/get: when an OAuth bank's approval expires (null for banks without one).
            try:
                info = client.item_get(ItemGetRequest(access_token=token))["item"]
                exp = info.get("consent_expiration_time")
                conn.execute("UPDATE items SET consent_expires_at = ? WHERE item_id = ?",
                             (exp.isoformat() if exp else None, item["item_id"]))
            except plaid.ApiException as e:
                log(f"  {label}: item status unavailable ({plaid_error(e).get('error_code')})")
            conn.execute("UPDATE items SET last_error = NULL WHERE item_id = ?", (item["item_id"],))
            conn.commit()
            log(f"{label}: {len(accounts)} accounts, +{a} ~{m} -{r} transactions"
                + (f", {cards} card detail(s)" if cards else ""))
        except plaid.ApiException as e:
            conn.rollback()
            err = plaid_error(e)
            log(f"{label}: ERROR {err.get('error_code')}: {err.get('error_message')} "
                f"(request_id {err.get('request_id')})")
            failed.append((label, err.get("error_code") or "ERROR"))
            conn.execute("UPDATE items SET last_error = ? WHERE item_id = ?",
                         (err.get("error_code") or "ERROR", item["item_id"]))
            conn.commit()
    import balances
    balances.snapshot(conn)
    conn.close()
    return failed


def sandbox_public_token(client) -> str:
    """A public token for Plaid's test bank (sandbox keys only)."""
    resp = client.sandbox_public_token_create(SandboxPublicTokenCreateRequest(
        institution_id=SANDBOX_INSTITUTION,
        initial_products=[Products("transactions"), Products("liabilities")]))
    return resp["public_token"]


def remove_item(client, access_token: str) -> None:
    """Revoke the connection at Plaid."""
    client.item_remove(ItemRemoveRequest(access_token=access_token))
