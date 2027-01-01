# RexBank for iPhone and Mac

A native SwiftUI app with the same screens as the web pages: Today, the Plan, Track and Insights groups
(Month plan, Goals, Quarterly review, Spending, Transactions, Cash flow, Net worth and debt, Advisor, Ask, Taxes)
and Banks and devices, Subscriptions, Reminders and alerts, Household, People, Settings and Help. Whatever the signed-in
person may change on the web, they can change here, including linking banks; nothing in it can move money. It talks to your own server through the device API in
[`docs/api.md`](../docs/api.md), with a per-device token it keeps in the Keychain.

| Folder | What it is |
|---|---|
| `RexBankKit/` | A Swift package with no screens: the API client, Keychain storage, the offline copy, and the calculations the web dashboard does in the browser (`Ledger`, checked against the web's own functions in the tests). `swift test` runs its tests. |
| `RexBank/` | The app (iOS 17+, macOS 14+), generated into an Xcode project by [XcodeGen](https://github.com/yonaskolb/XcodeGen) from `project.yml`. |

## Build it

```sh
brew install xcodegen
cd apple/RexBank && xcodegen generate && open RexBank.xcodeproj
```

Pick the **RexBank** scheme and an iPhone simulator or **My Mac**. The simulator needs no account.

To run on a real device, or to share a build, give Xcode your Apple developer team. Do it in a private
file so your team id never lands in the repository:

```sh
cat > apple/RexBank/Local.xcconfig <<'EOT'
DEVELOPMENT_TEAM = ABCDE12345
PRODUCT_BUNDLE_IDENTIFIER = com.yourname.rexbank
EOT
cd apple/RexBank && xcodegen generate
```

Your team id is on [developer.apple.com/account](https://developer.apple.com/account) under Membership
details, and in Xcode under Settings > Accounts. `Local.xcconfig` is ignored by git. Use your own bundle id
if you publish a build, because ids are unique across the App Store. A free Apple account can install on
your own devices (the app then expires after 7 days); TestFlight and the App Store need the paid program.

## TestFlight and the App Store

The iPhone and Mac apps are one target, so one archive per platform goes up the same way: in Xcode, **Product >
Archive** (with an iPhone or **Any Mac** as the destination), then **Distribute App > App Store Connect**.

- **Version and build number.** The version is `MARKETING_VERSION` in `project.yml`. App Store Connect refuses a
  second upload with the same build number, so raise it for each upload: put `CURRENT_PROJECT_VERSION = 2` (then
  3, and so on) in your `Local.xcconfig`, or pass it when archiving from the command line
  (`xcodebuild ... CURRENT_PROJECT_VERSION=$(date +%Y%m%d%H%M) archive`). Xcode's distribute window can also
  raise it for you ("Manage Version and Build Number").
- **Encryption.** The app uses only the encryption built into iOS and macOS (HTTPS through `URLSession`, the
  Keychain), so its Info.plist says `ITSAppUsesNonExemptEncryption = NO` and App Store Connect doesn't ask about
  export compliance for each build. Adding a library with its own encryption would change that answer.

## Sign in

Open the app and enter your server's address. The app asks the server how to sign in:

- **Email, password and authenticator code**: the same as on the web page (the default).
- **Single sign-on**, when the server uses an identity provider: a button opens the provider's page in a secure window.
- **A pairing code or QR code**, only if the server's admin set `APP_PAIRING=1`: on the web page open **Settings > Devices and security** and
  choose **Add an app with a code**, then scan it (iPhone) or type it. Opening the `rexbank://pair` link fills the form in.

The device then shows up on the Banks page and you can remove it at any time (the app's own **Sign out** does the same).

HTTPS is required, except for this computer and the local network while you try it out.

## What it keeps on the device

- The device token, in the Keychain (this device only, not synced to iCloud). On a Mac it uses the same
  data-protection keychain as the iPhone when the app is built with a developer team (`Local.xcconfig`), so macOS
  doesn't ask for your password after each new build. A build without a team can't use it and falls back to the
  login keychain, which asks once per build. A token saved by an older version is moved over the first time.
- One offline copy of the last dashboard (balances and transactions), with file protection, left out of
  backups, and deleted on sign out. The app does not use the system URL cache.
- Optional app lock (Face ID, Touch ID or passcode), which also hides balances in the app switcher.

## Tests

```sh
swift test --package-path apple/RexBankKit                    # unit tests
.venv/bin/python smoke/apple_client.py                         # the library against a real local server
APPLE_UI_TESTS=1 .venv/bin/python smoke/apple_app.py           # the app in a simulator against a real local server
```

The last one starts a throwaway server with demo data, creates a fresh simulator, signs in with a password and authenticator code, looks at every
screen and signs out, then checks that the server forgot the device. It takes a few minutes and is not run
by `scripts/check.sh` unless you set `APPLE_UI_TESTS=1`.

## Planned

- **Apple Card from Wallet (FinanceKit): built, waiting for Apple's entitlement.** See "Apple Wallet" below.

## Apple Wallet (FinanceKit)

The iPhone app can read Apple Card, Apple Cash and Savings from Wallet with the person's permission and send them to
their server (`Sources/WalletSync.swift`, `sources/wallet.py`, `POST /api/wallet/sync`). It is optional twice over:

- **Off in every build until you turn it on.** The system stops an app that asks for FinanceKit without Apple's
  entitlement, which Apple grants per developer account on request
  (developer.apple.com/contact/request/financekit; it needs an organization account and the Account Holder). Until it's
  granted, builds don't contain the code and the Banks page shows only the statement import, exactly as before.
- **Then still the person's choice.** After the entitlement is granted and its capability is on the App ID, put
  `REXBANK_FINANCEKIT = YES` in `Local.xcconfig` and rebuild: the iPhone app then carries the entitlement and shows
  "Apple Card, Cash and Savings from Wallet" on Banks > Add accounts. People who don't switch it on, and everyone in a
  region FinanceKit doesn't cover, keep using the monthly CSV import, which is never removed. The Mac app never has it.

Syncing runs when the app comes to the front, at most once an hour, or from "Sync now". Switching it off can also remove
the accounts it created.

Not yet checked on a real device (the simulator has no Wallet accounts): the sign of card transactions and balances, and
the Apple Card's merchant codes. Run through `docs/plaid-sandbox-check.md`'s style of walk-through once with a real card.
