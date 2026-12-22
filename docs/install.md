# Install RexBank

This guide sets RexBank up from the ready-made image: no code to download, nothing to build. You need a machine
with Docker that stays on, such as a home server, a NAS, a Raspberry Pi 4 or 5, or a small cloud server. Both
kinds of chips work: x86 (most PCs and cloud servers) and ARM (Raspberry Pi, newer Macs). Give it at least 1 GB
of memory.

To change the code itself, see the Quick start in the [README](../README.md) instead: it builds from a checkout.

## 1. Start it

On the machine, in a terminal:

```sh
mkdir rexbank && cd rexbank
curl -fsSLO https://raw.githubusercontent.com/hillcraft-sc/RexBank/main/install/compose.yml
curl -fsSL https://raw.githubusercontent.com/hillcraft-sc/RexBank/main/.env.example -o .env && chmod 600 .env
docker compose up -d
```

`compose.yml` is the app; `.env` holds its settings. Every setting is explained in `.env`, and all but the
port and the time zone start switched off (the line begins with `#`), so it starts with sensible
defaults. To change one later, edit `.env` and run `docker compose up -d` again.

The first start downloads the image (about 400 MB) and takes a minute. Then it creates its data and its own
secret keys, and prints a one-time link for the first account:

```sh
docker compose logs finances | grep "first-run setup"
```

## 2. Create your account

The app listens only on the machine itself, at `http://localhost:8098`, until you give it an HTTPS address
(step 3). Choose one way in:

- **You're sitting at that machine:** open the link from the log in its browser.
- **It's another machine (a server, a Pi):** from your own computer, open a tunnel with
  `ssh -L 8098:localhost:8098 you@that-machine`, then open the link on your computer. It starts with
  `http://localhost:8098/...`, so it works through the tunnel.

On the link's page you choose a password and add the account to an authenticator app (any one, including the
ones built into password managers). A short setup follows: who is in the household, the currency and time zone,
and how to add accounts. You can import a file, connect a bank (below), or try the demo data first.

This first account runs the server (an **admin**) and owns the first household.

## 3. Give it an HTTPS address

Phones, other computers and the iPhone and Mac apps need a secure (https) address. Pick one way:

- **Caddy, with a domain you own.** Point the domain's DNS at this machine and open ports 80 and 443. Download
  the second file next to the first:

  ```sh
  curl -fsSLO https://raw.githubusercontent.com/hillcraft-sc/RexBank/main/install/compose.caddy.yml
  ```

  Then, in `.env`, turn on (remove the `#`) and fill in these lines, including `PUBLIC_URL`:

  ```sh
  COMPOSE_FILE=compose.yml:compose.caddy.yml
  DOMAIN=money.example.com
  PUBLIC_URL=https://money.example.com
  TRUSTED_PROXY_HEADER=x-forwarded-for
  ```

  Then run `docker compose up -d`. Caddy gets the certificate and renews it by itself. For a name that only
  exists on your own network, also add `CADDY_INTERNAL_CERTS=1`: Caddy then makes its own certificate, and each
  device must trust Caddy's root certificate (it's in the `caddy-data` volume, under
  `caddy/pki/authorities/local/root.crt`).
- **A Cloudflare Tunnel, Tailscale, or a reverse proxy you already run.** If it runs directly on the server, point
  it at `http://localhost:8098`. If it runs in a Docker container itself (a `cloudflared` container, for example),
  `localhost` there means its own container, so put both on one Docker network instead (see
  [Your own additions](#your-own-additions) below) and point it at `http://finances:8000`. Then, in `.env`, turn on
  `PUBLIC_URL` and `TRUSTED_PROXY_HEADER`, and run `docker compose up -d`:

  ```sh
  PUBLIC_URL=https://money.example.com
  TRUSTED_PROXY_HEADER=x-forwarded-for     # cf-connecting-ip behind Cloudflare
  ```

  `TRUSTED_PROXY_HEADER` names the header that carries a visitor's real address, which is used for sign-in
  limits and alerts. Set it only when a proxy sits in front: a visitor can send that header themselves.

After a change to `.env`, run `docker compose up -d` again.

### Your own additions

Changes of your own go in a file named `compose.override.yml` next to `compose.yml`, never in `compose.yml`
itself (a new version of it may replace yours). Docker Compose reads it by itself, unless `.env` has a
`COMPOSE_FILE` line: then add it there, for example `COMPOSE_FILE=compose.yml:compose.override.yml` (a
`COMPOSE_FILE` copied from another install that names files this folder doesn't have stops `docker compose`
until you fix it). Two common ones:

```yaml
services:
  finances:
    # A proxy in its own container: join its Docker network (here one named "proxy";
    # `docker network ls` shows yours). The proxy then reaches the app at http://finances:8000.
    networks: [default, proxy]
    # Keep the data in a folder next to this file instead of Docker's own storage, so a
    # backup of this folder includes it. Make the folder first: mkdir data && sudo chown 1000:1000 data
    volumes:
      - ./data:/app/data

networks:
  proxy:
    external: true
```

Keep only the parts you need, then run `docker compose up -d`. Moving the data from Docker's storage to a folder
starts with an empty folder: copy the data over first (see [Backups](backup.md)), or make the change before
setting anything up.

## 4. Optional settings

Each of these is already in `.env`, explained and switched off: remove the `#` at the start of its line, fill it
in, and run `docker compose up -d`.

| To | Set |
|---|---|
| Use another port on this machine (8098 is taken) | `PORT=8099` (the only place the port is set) |
| Connect US and Canadian banks through Plaid (your own Plaid keys) | Easiest in the app: setup, or This server > Paid services. Or `PLAID_CLIENT_ID`, `PLAID_SECRET_PRODUCTION` |
| AI: the Ask tab, category suggestions and the monthly review (Claude, ChatGPT, Gemini, a local model, ...) | Easiest in the app: Server admin > AI. Or `AI_SERVICE`, `AI_API_KEY`, `AI_MODEL` (see [AI](ai.md)); `AI_CHAT_MONTHLY_BUDGET` |
| Phone alerts for the server | `NTFY_URL`, `NTFY_TOPIC` (each household can also set its own in the app) |
| Sign in through Authentik, Authelia, Keycloak or another OpenID Connect service | `OIDC_ISSUER`, `OIDC_CLIENT_ID`, `OIDC_CLIENT_SECRET`, and optionally `ADMIN_EMAILS`, `ALLOWED_GROUPS` |
| Encrypt the databases on disk (x86 only) | `DB_KEY`: best before the first start; data that already exists is converted with `encrypt-db`. See [encryption](encryption.md) |
| Name the app | `APP_NAME` |

These need no keys at all: importing bank files (CSV, OFX, QFX), SimpleFIN Bridge, and Enable Banking for
European and UK banks (each household registers its own free application in the app).

## 5. Invite people

- **Into your household:** use **People** (the menu under your name). You get a link to send them.
- **People with their own household on your server:** use **Server admin** (admins only). You can start a
  household for someone, choose whether anyone who can sign in may start one, and choose who may use the services
  you pay for (Plaid, Ask, the monthly review).

The admin sees names and sizes, never anyone's money. Still, tell the people you host that whoever runs the server
can technically read everything on it. The [README](../README.md) has more on hosting several households.

## Keys and backups

On the first start the app made two secret keys and saved them in its data, in `keys.json`:

- `SESSION_SECRET` signs sign-ins. Losing it means everyone is invited again.
- `TOKEN_ENCRYPTION_KEY` encrypts bank connections. Losing it means every bank is linked again.

They are included in backups. To keep them apart from the data instead (stronger, and what the
[threat model](threat-model.md) recommends), copy both values from `keys.json` into `.env`. Settings in `.env`
always win.

Back up with the script that comes in the image. It makes consistent copies of every database, adds the rest of
the data, and encrypts the result with a public key, so the server alone can't read its own backups. You need
[age](https://age-encryption.org) on the machine:

```sh
docker compose cp finances:/app/scripts/backup.sh ./backup.sh
age-keygen -o ~/rexbank-backup-key.txt      # keep this private key somewhere else, then delete it here
BACKUP_DEST=/path/to/backups BACKUP_AGE_RECIPIENT=age1...yourpublickey sh backup.sh
```

Run it daily, from cron or a systemd timer. [Backups](backup.md) has the details and how to restore.

## Moving or restoring your data

The data lives in Docker's own storage (a volume), not in this folder. To put data into an install, for example
to restore a backup, to move to another machine, or to move from an install that kept its data in a `data`
folder (one built from the code), copy it into that volume while the app is stopped. This replaces everything
in the install, including any account you set up in it.

1. Have the data in a folder on this machine:
   - from a backup: `mkdir restore && age -d -i backup-key.txt rexbank-2026-12-11-020000.tar.age | tar -C restore -xf -`
   - from another install: its `data` folder (stop that app first, so its databases aren't copied in the middle of
     a change).
2. Find this install's volume with `docker volume ls`: it's this folder's name followed by `_rexbank-data`, for
   example `rexbank_rexbank-data`.
3. In this install's folder (put your folder and volume in the third line):

   ```sh
   docker compose stop
   docker run --rm -v rexbank_rexbank-data:/to -v /path/to/the/data:/from:ro alpine \
     sh -c 'find /to -mindepth 1 -delete && cp -a /from/. /to/ && chown -R 1000:1000 /to'
   docker compose up -d
   ```

   The middle command starts a throwaway container that empties the volume, copies the data in, makes it the
   app's own (the app runs as user 1000), and goes away.
   `:ro` means it only reads your folder.
4. `.env` must hold the same keys the data was made with. If the old install had `SESSION_SECRET`,
   `TOKEN_ENCRYPTION_KEY` or `DB_KEY` in its `.env`, copy those lines over: with a different
   `TOKEN_ENCRYPTION_KEY` every bank has to be linked again, and without the `DB_KEY` encrypted databases
   can't be opened. Keys the old install kept in `keys.json` come along with the data.

Bank connections come along too, so don't link the same banks again: some Plaid plans count every new
connection, even one you remove later.

## Updating

```sh
docker compose pull && docker compose up -d
```

The first start after an update brings older data up to date by itself. Back up before updating anyway. To stay
on one version instead, put `REXBANK_IMAGE` in `.env` with a
version number, for example `REXBANK_IMAGE=ghcr.io/hillcraft-sc/rexbank:1.4`.

## Removing it

`docker compose down` only stops it; the data stays, and `docker compose up -d` brings it back. To remove RexBank
completely:

1. **Disconnect banks first**, while it still runs: on the Banks page, press Disconnect next to each bank
   connected through Plaid, SimpleFIN or Enable Banking (an owner of the household can). That tells the service to
   stop. With Plaid, a bank left connected keeps counting toward your Plaid bill after the app is gone. (To remove
   just one household from a server that has several, its owner deletes it in Settings, under Your account, or an
   admin on the Server admin page: its Plaid banks are disconnected for you.)
2. **Keep a last backup** if you might want the data later (see Keys and backups above).
3. In the folder with `compose.yml`, delete everything Docker made for it: the app, its network, its data, and
   the downloaded images (with the HTTPS file, Caddy's certificates too):
   ```sh
   docker compose down --volumes --rmi all
   ```
   This **deletes all the data** and can't be undone.
4. Delete the folder itself (`compose.yml`, `.env`, and `backup.sh` if you copied it).

What's left is outside this machine, and yours to clean up if you want: your backups and the age key for them,
the DNS name you pointed here, the keys you made at Plaid, Anthropic or SimpleFIN, and the app on your phones
(it just can't reach the server any more).
