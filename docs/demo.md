# Running a public demo

`install/compose.demo.yml` runs RexBank as a showcase anyone can try, with the sample household and made-up data.

```
mkdir rexbank-demo && cd rexbank-demo
curl -fsSLO https://raw.githubusercontent.com/hillcraft-sc/RexBank/main/install/compose.demo.yml
docker compose -f compose.demo.yml up -d
```

It is then at `http://localhost:8099`. Put an HTTPS address in front of it as for a normal install, and set
`PUBLIC_URL` (and `TRUSTED_PROXY_HEADER` behind a proxy) in a `.env` file next to the compose file.

Everyone signs in as one account, `demo@example.com` with the password `demo`; the sign-in page says so, and asks
for no authenticator code. Use a separate machine or folder from your real RexBank.

What keeps it safe to leave open:

- The data folder is temporary, and the app quits at 04:00 every night (`DEMO_RESET_HOUR`, in the server's time
  zone) so the sample household comes back exactly as it was. Anything visitors change is gone by morning.
- The account is not the server's admin, and the demo refuses every change that reaches beyond the app's own
  data: linking banks, imports, AI and alert settings, people, devices, other households. Ordinary edits
  (categories, rules, budgets, goals, the monthly plan, subscriptions) work, so visitors can try them.
- There is no AI service and no bank connection, so it costs nothing to run and holds no secrets.

The iPhone and Mac apps can sign in to it with the same email and password (leave the code empty).
