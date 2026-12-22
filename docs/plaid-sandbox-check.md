# Checking Plaid in its sandbox

The sandbox is Plaid's test mode: made-up banks and fake logins, so nothing real is touched. Run this
checklist once on a throwaway install (or a test household) before trusting Plaid with real banks. It takes
about 30 minutes.

## Before you start

- [ ] A free Plaid account at plaid.com, and its **client ID** and **Sandbox secret** (Dashboard, Developers, Keys).
- [ ] A test install, not your real household: `PLAID_ENV=sandbox`, `PLAID_CLIENT_ID` and `PLAID_SECRET_SANDBOX`
      in its `.env` (see `.env.example`), or paste them on the Server admin page under Paid services.
- [ ] Restart it and sign in. Banks > Your accounts should now say Plaid is set up and in test mode.

## On the web

- [ ] **Link.** Banks > Add accounts > "My bank is in the US or Canada". Choose any bank, sign in with
      username `user_good` and password `pass_good` (if asked for a code: `1234`).
- [ ] **Accounts arrive.** The bank appears with its accounts and balances (checking, savings, a credit card, a loan).
- [ ] **Transactions arrive.** Press Sync now and wait a minute. Transactions appear under Transactions, with
      sensible categories, and the Spending totals aren't empty. (Sandbox data is made up, so only check that it is there.)
- [ ] **Sync again.** Press Sync now a second time: no duplicates appear.
- [ ] **Remove.** Disconnect the bank. Its accounts and transactions leave the dashboard, and Plaid's Dashboard
      (Activity) shows the item removed.

## In the iPhone and Mac apps

- [ ] **Link from the app.** Banks > Add accounts > US or Canada. Plaid's page opens in a secure window; sign in
      with the same test login. The window should close by itself and the app should show the bank as connected.
- [ ] **Cancel.** Start a link and close the window without finishing. Note what the app says, and check that no
      half-linked bank is left in the list.
- [ ] **Interrupted.** Start a link, force-quit the app before finishing, reopen it and open Banks: the app asks the server about the unfinished link, so it should finish or clear it.

## Things to look for

- Any error that mentions a token, a redirect or a link session: write down the exact words and when it happened.
- Balances that are the wrong sign (a card or loan shown as money you have).
- Transactions that stay "pending" forever, or never arrive after several syncs.
- The household's alerts: a "bank linked" notification should arrive on the phone, and the Security activity list
  (Settings > Devices and security) should show it.

## Not covered by the sandbox

- Banks that use OAuth (Chase, Amex, Capital One and others) behave differently in production. To try them on the
  web you must register `PUBLIC_URL/link/oauth-return` under Plaid's Allowed redirect URIs and set `PLAID_REDIRECT_URI`.
- The "needs repair" flow (a bank asking you to sign in again) is hard to trigger by hand in the sandbox. If you
  want to try it, Plaid's `/sandbox/item/reset_login` call forces it, but it needs the item's access token, which
  the app keeps encrypted.
- Production approval from Plaid, and real banks' own quirks.

If something fails, send the exact message and the step it happened on.
