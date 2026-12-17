# RexBank for iPhone and Mac

A native SwiftUI app with the same screens as the web pages: Today, the Plan, Track and Understand groups
(Month plan, Goals, Check-up, Spending, Transactions, Cash flow, Debt & accounts, Overview, Advisor, Ask, Taxes)
and Banks and devices, Reminders and alerts, Household, People, Settings and Help. Whatever the signed-in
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
- **A pairing code or QR code**, only if the server's admin set `APP_PAIRING=1`: on the web page open **Banks > Apps** and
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

- **Apple Card from Wallet (FinanceKit).** After the first App Store release: let the iPhone app read Apple Card
  (and Apple Cash and Savings) transactions from Wallet with the person's permission, through Apple's FinanceKit,
  and send them to the server, so the monthly CSV export is no longer needed. Needs Apple's FinanceKit
  entitlement for the app; check what history it gives and whether the Mac app can use it. Until then, Apple Card
  comes in only from its CSV statement.
