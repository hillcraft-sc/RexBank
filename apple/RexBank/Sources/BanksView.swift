import AuthenticationServices
import SwiftUI
import UniformTypeIdentifiers
import RexBankKit

// The web's Banks page: linked banks and syncing, linking (Plaid Hosted Link, Enable Banking, SimpleFIN),
// file imports, demo data, and the devices and security activity.

struct BanksView: View {
    enum Part: String, CaseIterable { case banks = "Your accounts", add = "Add accounts" }
    @Environment(AppModel.self) private var model
    @Environment(\.webAuthenticationSession) private var webAuth
    @State private var part: Part = .banks
    @State private var items: JSON = .null
    @State private var eb: JSON = .null
    @State private var note: (String, Bool)?
    @State private var syncing = false
    /// The bank an owner asked to remove (confirmed first).
    @State private var confirmRemove: JSON?
    /// A Plaid link that hadn't finished when its sheet closed; asked about again when this screen opens (the server keeps it an hour).
    @AppStorage("plaid-pending-session") private var pendingSession = ""

    var body: some View {
        Page(title: "Banks") {
            PillPicker(options: Part.allCases.map { ($0, $0.rawValue) }, selection: $part)
            if let note { Text(note.0).font(.callout).foregroundStyle(note.1 ? Theme.good : Theme.critical).fixedSize(horizontal: false, vertical: true) }
            LookOnlyNote()
            switch part {
            case .banks: banks()
            case .add: AddAccountsPart(items: items, eb: eb, link: { await linkPlaid(nil, label: nil) }, connectEB: { b, c, l in await connectEB(bank: b, country: c, linkId: l) },
                                       done: { text, ok in note = (text, ok); await load() }, reload: load)
            }
        }
        .task { await load() }
    }

    private func load() async {
        if !pendingSession.isEmpty, model.canEdit { await finishPlaid(pendingSession, label: nil, tries: 1) }
        async let i = try? model.get("/api/items")
        async let e = try? model.get("/api/enablebanking")
        items = await i ?? .null
        eb = await e ?? .null
        syncing = items["status"]["running"].truthy
    }

    @ViewBuilder private func banks() -> some View {
        Card(title: "Linked banks") {
            let s = items["status"]
            Sub(s["running"].truthy ? (s["running"].str == "sync" ? "Syncing…" : "Writing the monthly review…")
                : s["last_sync"].truthy ? "Last sync \(s["last_sync"].str)" + (s["last_sync_ok"] == .bool(false) ? " (some banks failed)" : "") : "")
            if model.canEdit {
                AsyncButton { await sync() } label: { Label("Sync now", systemImage: "arrow.clockwise") }
                    .buttonStyle(.borderedProminent).tint(Theme.accent).disabled(syncing)
            }
            if !items.isNull {
                Sub(items["plaid_ready"].truthy
                    ? "Plaid is set up on this server, so banks in the US and Canada connect automatically (under Add accounts)."
                    : "Plaid isn't set up on this server. You can still import files or connect through SimpleFIN or Enable Banking under Add accounts.")
            }
            let list = items["items"].array
            if items.isNull { ProgressView() }
            else if list.isEmpty { Sub("No banks linked yet. Add one under Add accounts.") }
            ForEach(list, id: \.self) { it in itemRow(it) }
        }
        .confirmationDialog(removeQuestion, isPresented: Binding(get: { confirmRemove != nil }, set: { if !$0 { confirmRemove = nil } }),
                            titleVisibility: .visible) {
            Button(removeLabel, role: .destructive) { if let it = confirmRemove { Task { await removeBank(it) } } }
        } message: {
            Text(confirmRemove?["item_id"].str.hasPrefix("manual-") == true
                 ? "Its accounts and the transactions imported from files are deleted here. Your files aren't touched."
                 : "Plaid is told to stop reaching it, and its accounts and transactions are deleted here. To bring it back later, connect it again.")
        }
        let maint = items["maintenance"].array
        if !maint.isEmpty {
            Card(title: "Things to renew") {
                ForEach(maint, id: \.self) { m in
                    let soon = m["days_left"].num <= m["warn_days"].num
                    VStack(alignment: .leading, spacing: 2) {
                        HStack { Text(m["what"].str).font(.callout.weight(.semibold)); if soon { Pill(text: "Renew soon", tone: .bad) } }
                        Text((m["days_left"].num < 0 ? "Expired \(m["expires"].str)" : "Expires \(m["expires"].str) (\(m["days_left"].int ?? 0) days)") + (soon ? " · " + m["action"].str : ""))
                            .font(.caption).foregroundStyle(Theme.muted)
                    }
                }
            }
        }
    }

    @ViewBuilder private func itemRow(_ it: JSON) -> some View {
        let id = it["item_id"].str
        let feed = id.hasPrefix("manual-simplefin-") ? "SimpleFIN" : id.hasPrefix("manual-enablebanking-") ? "Enable Banking" : id.hasPrefix("manual-") ? "Imported from files" : nil
        HStack(alignment: .top) {
            VStack(alignment: .leading, spacing: 3) {
                HStack(spacing: 6) {
                    Text(it["institution_name"].str).font(.callout.weight(.semibold))
                    if let feed { Pill(text: feed, tone: .info) } else { state(it) }
                }
                let when = it["last_synced_local"].string ?? "never"
                Text(feed == "Imported from files" ? "No live connection · last import \(when)"
                     : "\(it["accounts"].int ?? 0) account(s) · last synced \(when)" + (it["consent_expires_at"].truthy ? " · approval renews by \(it["consent_expires_at"].str.prefix(10))" : ""))
                    .font(.caption).foregroundStyle(Theme.muted)
                if feed == nil, it["last_error"].truthy { Text(it["last_error"].str).font(.caption).foregroundStyle(Theme.critical) }
                if feed == "Imported from files" && model.canEdit {
                    ForEach(it["file_accounts"].array, id: \.self) { a in BalanceRow(account: a) { await load() } }
                }
            }
            Spacer()
            if feed == nil && model.canEdit && items["plaid_ready"].truthy {
                AsyncButton { await linkPlaid(id, label: it["institution_name"].str) } label: { Text("Repair") }.buttonStyle(.bordered)
                    .help("Log in again to fix this connection (keeps all history)")
            }
            if model.isOwner && (feed == nil || feed == "Imported from files") {
                Button(feed == nil ? "Disconnect" : "Remove") { confirmRemove = it }.buttonStyle(.bordered)
            }
        }
        Divider()
    }

    private var removeLabel: String { confirmRemove?["item_id"].str.hasPrefix("manual-") == true ? "Remove" : "Disconnect" }
    private var removeQuestion: String { "\(removeLabel) \(confirmRemove?["institution_name"].str ?? "")?" }

    private func removeBank(_ it: JSON) async {
        do {
            let r = try await model.change("/api/items/remove", ["item_id": it["item_id"]])
            note = ("\(r["removed"].str) is removed.", true)
            await load()
        } catch { note = ("Couldn't remove it: " + message(error), false) }
    }

    @ViewBuilder private func state(_ it: JSON) -> some View {
        if it["last_error"].truthy { Pill(text: "Needs repair", tone: .bad) }
        else if !it["last_synced_at"].truthy { Pill(text: "Waiting for first update", tone: .info) }
        else if let d = Self.utc.date(from: it["last_synced_at"].str), Date().timeIntervalSince(d) > 3 * 86400 {
            Pill(text: "Not updated in \(Int(Date().timeIntervalSince(d) / 86400)) days", tone: .bad)
        } else { Pill(text: "Connected", tone: .good) }
    }
    static let utc: DateFormatter = { let f = DateFormatter(); f.dateFormat = "yyyy-MM-dd HH:mm:ss"; f.timeZone = .gmt; f.locale = Locale(identifier: "en_US_POSIX"); return f }()

    private func sync() async {
        do {
            let r = try await model.change("/api/sync", [:], refresh: false)
            note = (r["started"].truthy ? "Sync started. This usually takes under a minute." : "Something is already running.", true)
            syncing = true
            for _ in 0..<120 {
                try await Task.sleep(for: .seconds(2))
                let s = try await model.get("/api/status")
                if !s["running"].truthy {
                    note = s["last_sync_ok"].truthy ? ("Sync finished. Everything is up to date.", true) : ("Sync finished, but some banks failed (see below).", false)
                    break
                }
            }
            await model.refresh()
        } catch { note = ("Couldn't sync: " + message(error), false) }
        await load()
    }

    /// Plaid Hosted Link in a secure sign-in sheet. The server keeps the link token; the app only holds a session id.
    private func linkPlaid(_ itemId: String?, label: String?) async {
        do {
            let start = try await model.change("/api/link/hosted", itemId.map { ["item_id": .string($0)] } ?? [:], refresh: false)
            guard let url = URL(string: start["url"].str) else { return }
            _ = try? await webAuth.authenticate(using: url, callbackURLScheme: "rexbank")
            await finishPlaid(start["session"].str, label: label, tries: 6)
        } catch { note = ("Couldn't link: " + message(error), false) }
        await load()
    }

    /// Asks the server for the link's result: Plaid may still be saving it for a moment after the sheet closes.
    private func finishPlaid(_ session: String, label: String?, tries: Int) async {
        do {
            var r: JSON = .null
            for i in 0..<tries {
                if i > 0 { try await Task.sleep(for: .seconds(2)) }
                r = try await model.change("/api/link/hosted/finish", ["session": .string(session)], refresh: false)
                if r["state"].str != "open" { break }
            }
            pendingSession = r["state"].str == "open" ? session : ""
            if r["institution"].truthy || r["repaired"].truthy { await model.refresh() }
            note = r["repaired"].truthy ? ("\(label ?? "The bank") is fixed. Catching up on transactions now.", true)
                : r["institution"].truthy ? ("Linked \(r["institution"].str) (\(r["accounts"].int ?? 0) account(s)). Importing history in the background.", true)
                : r["state"].str == "open" ? ("Plaid hasn't finished yet. If you completed the bank sign-in, open this screen again in a minute to finish; otherwise start again.", false)
                : tries > 1 ? ("Nothing was linked. You can start again at any time.", false) : note
        } catch {
            pendingSession = ""   // the server refused it (too old, someone else's, or already done): nothing left to finish
            note = ("Couldn't link: " + message(error), false)
        }
    }

    /// Enable Banking: the bank's site in a sign-in sheet, which comes back to rexbank://bank-done with the code.
    private func connectEB(bank: String, country: String, linkId: String?) async {
        do {
            var body: JSON = ["bank": .string(bank), "country": .string(country)]
            if let linkId { body["link_id"] = .string(linkId) }
            let r = try await model.change("/api/enablebanking/start", body, refresh: false)
            guard let url = URL(string: r["url"].str) else { return }
            let back = try await webAuth.authenticate(using: url, callbackURLScheme: "rexbank")
            let f = try await model.change("/api/enablebanking/finish", ["url": .string(back.absoluteString)])
            note = f["warning"].truthy ? ("Connected \(f["bank"].str), but the first update didn't finish: \(f["warning"].str)", false)
                : ("Connected \(f["bank"].str): \(f["rows"].int ?? 0) transactions.", true)
        } catch let e as ASWebAuthenticationSessionError where e.code == .canceledLogin {
            note = ("Stopped before the bank approved access.", false)
        } catch { note = ("Couldn't connect: " + message(error), false) }
        await load()
    }
}

// MARK: Add accounts

private struct AddAccountsPart: View {
    @Environment(AppModel.self) private var model
    let items: JSON
    let eb: JSON
    let link: () async -> Void
    let connectEB: (String, String, String?) async -> Void
    let done: (String, Bool) async -> Void
    let reload: () async -> Void

    var body: some View {
        if !model.canEdit { Sub("This device can look but not change anything.") }
        else {
            FileImportCard(done: done)
            if WalletSync.compiledIn { WalletCard(people: items["people"].array.map(\.str)) }
            AppleCardImport(people: items["people"].array.map(\.str), done: done)
            Card(title: "Banks in the US or Canada (Plaid)") {
                if items["plaid_ready"].truthy {
                    Sub("Plaid is set up on this server. It opens in a secure sheet: sign in to your bank there; the app never sees your bank password. Access is read-only.")
                    AsyncButton { await link() } label: { Label("Connect a bank", systemImage: "plus") }.buttonStyle(.borderedProminent).tint(Theme.accent)
                } else {
                    Sub("Plaid isn't set up on this server, so this way isn't available. Use a file import, SimpleFIN or Enable Banking instead, or ask whoever runs the server to set up Plaid.")
                }
            }
            SimpleFINCard(links: items["simplefin"].array, done: done)
            EnableBankingCard(eb: eb, connect: connectEB, reload: reload)
            Card(title: "Demo data") {
                Sub("A made-up household to try the app with. Clearing it removes only the demo accounts.")
                HStack {
                    AsyncButton { await demo("seed", "added") } label: { Text("Add demo data") }.buttonStyle(.bordered)
                    AsyncButton(role: .destructive) { await demo("clear", "removed") } label: { Text("Remove demo data") }.buttonStyle(.bordered)
                }
            }
        }
    }

    private func demo(_ action: String, _ word: String) async {
        do { _ = try await model.change("/api/demo", ["action": .string(action)]); await done("Demo data \(word).", true) }
        catch { await done("Couldn't do that: " + message(error), false) }
    }
}

private struct EnableBankingCard: View {
    @Environment(AppModel.self) private var model
    let eb: JSON
    let connect: (String, String, String?) async -> Void
    let reload: () async -> Void
    @State private var country = ""
    @State private var banks: [String] = []
    @State private var bank = ""
    @State private var appId = ""
    @State private var msg: (String, Bool)?
    @State private var confirmRemove: JSON?

    var body: some View {
        Card(title: "European and UK banks (Enable Banking)") {
            if eb.isNull { Sub("Not available on this server.") }
            else {
                ForEach(eb["links"].array, id: \.self) { l in
                    HStack(alignment: .top) {
                        VStack(alignment: .leading, spacing: 2) {
                            Text(l["bank"].str).font(.callout.weight(.semibold))
                            Text("\(l["accounts"].int ?? 0) account(s) · approved until \(l["valid_until"].str) · last synced \(l["last_synced_local"].string ?? "never")").font(.caption).foregroundStyle(Theme.muted)
                            if l["last_error"].truthy { Text(l["last_error"].str).font(.caption).foregroundStyle(Theme.critical) }
                        }
                        Spacer()
                        AsyncButton { await connect(l["bank"].str, l["country"].str, l["link_id"].str) } label: { Text("Reconnect") }.buttonStyle(.bordered)
                        Button("Disconnect") { confirmRemove = l }.buttonStyle(.bordered)
                    }
                    Divider()
                }
                if eb["app_id"].truthy {
                    Picker("Country", selection: $country) { ForEach(eb["countries"].array.map(\.str), id: \.self) { Text($0).tag($0) } }.fixedSize()
                    AsyncButton { await find() } label: { Text("Find banks") }.buttonStyle(.bordered)
                    if !banks.isEmpty {
                        Picker("Bank", selection: $bank) { ForEach(banks, id: \.self) { Text($0).tag($0) } }
                        AsyncButton { await connect(bank, country, nil) } label: { Text("Connect") }.buttonStyle(.borderedProminent).tint(Theme.accent).disabled(bank.isEmpty)
                    }
                } else {
                    Sub("Each household registers its own free Enable Banking application. 1. Create the key here. 2. At enablebanking.com, make an application, upload the certificate below and add this return address: \(eb["redirect_url"].str). 3. Paste the application's ID here.")
                    AsyncButton { await key() } label: { Text("Create the key") }.buttonStyle(.bordered).disabled(eb["has_key"].truthy)
                    if eb["certificate"].truthy {
                        ShareLink(item: eb["certificate"].str, preview: SharePreview("Enable Banking certificate")) { Label("Share the certificate", systemImage: "square.and.arrow.up") }
                        Text(eb["certificate"].str).font(.caption2.monospaced()).lineLimit(4).textSelection(.enabled)
                    }
                    TextField("Application ID", text: $appId).textFieldStyle(.roundedBorder)
                    AsyncButton { await save() } label: { Text("Save") }.buttonStyle(.borderedProminent).tint(Theme.accent).disabled(appId.isEmpty)
                }
                if let msg { Text(msg.0).font(.callout).foregroundStyle(msg.1 ? Theme.good : Theme.critical) }
            }
        }
        .onAppear { if country.isEmpty { country = eb["countries"].array.first?.str ?? "" } }
        .onChange(of: eb) { _, e in if country.isEmpty { country = e["countries"].array.first?.str ?? "" } }
        .confirmationDialog("Disconnect \(confirmRemove?["bank"].str ?? "")?", isPresented: Binding(get: { confirmRemove != nil }, set: { if !$0 { confirmRemove = nil } }), titleVisibility: .visible) {
            Button("Disconnect", role: .destructive) { if let l = confirmRemove { Task { await remove(l) } } }
        } message: { Text("Transactions already imported stay, but no new ones will arrive.") }
    }

    private func find() async {
        do {
            banks = try await model.get("/api/enablebanking/banks", query: ["country": country])["banks"].array.map { $0["name"].str }
            bank = banks.first ?? ""
            msg = banks.isEmpty ? ("No banks found for that country.", false) : ("\(banks.count) banks found.", true)
        } catch { msg = ("Couldn't list banks: " + message(error), false) }
    }
    private func key() async {
        do { _ = try await model.change("/api/enablebanking/key", [:], refresh: false); await reload(); msg = ("Key created. Upload the certificate at Enable Banking.", true) }
        catch { msg = ("Couldn't create the key: " + message(error), false) }
    }
    private func save() async {
        do { _ = try await model.change("/api/enablebanking/app", ["app_id": .string(appId)], refresh: false); await reload(); msg = ("Saved. Now pick your bank.", true) }
        catch { msg = ("Couldn't save: " + message(error), false) }
    }
    private func remove(_ l: JSON) async {
        do { _ = try await model.change("/api/enablebanking/remove", ["link_id": l["link_id"]]); await reload() }
        catch { msg = ("Couldn't disconnect: " + message(error), false) }
    }
}

private struct SimpleFINCard: View {
    @Environment(AppModel.self) private var model
    let links: [JSON]
    let done: (String, Bool) async -> Void
    @State private var token = ""
    @State private var label = ""
    @State private var confirmRemove: JSON?

    var body: some View {
        Card(title: "SimpleFIN") {
            Sub("Paste a Setup Token from SimpleFIN Bridge. It is used once to get a private access address, kept on the server.")
            ForEach(links, id: \.self) { l in
                HStack(alignment: .top) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text(l["label"].str).font(.callout.weight(.semibold))
                        Text("Last synced \(l["last_synced_local"].string ?? "never")").font(.caption).foregroundStyle(Theme.muted)
                        if l["last_error"].truthy { Text(l["last_error"].str).font(.caption).foregroundStyle(Theme.critical) }
                    }
                    Spacer()
                    Button("Disconnect") { confirmRemove = l }.buttonStyle(.bordered)
                }
                Divider()
            }
            SecureField("Setup Token", text: $token).textFieldStyle(.roundedBorder)
            TextField("Name (optional)", text: $label).textFieldStyle(.roundedBorder)
            AsyncButton { await connect() } label: { Text("Connect") }.buttonStyle(.borderedProminent).tint(Theme.accent).disabled(token.isEmpty)
        }
        .confirmationDialog("Disconnect \(confirmRemove?["label"].str ?? "")?", isPresented: Binding(get: { confirmRemove != nil }, set: { if !$0 { confirmRemove = nil } }), titleVisibility: .visible) {
            Button("Disconnect", role: .destructive) {
                if let l = confirmRemove { Task {
                    do { _ = try await model.change("/api/simplefin/remove", ["link_id": l["link_id"]]); await done("Disconnected.", true) }
                    catch { await done("Couldn't disconnect: " + message(error), false) }
                } }
            }
        } message: { Text("Transactions already imported stay, but no new ones will arrive.") }
    }

    private func connect() async {
        do {
            let r = try await model.change("/api/simplefin/connect", ["token": .string(token.trimmingCharacters(in: .whitespacesAndNewlines)), "label": .string(label)])
            token = ""; label = ""
            await done(r["warning"].truthy ? "Connected, but the first update didn't finish: \(r["warning"].str)" : "Connected: \(r["accounts"].int ?? 0) account(s), \(r["rows"].int ?? 0) transactions.", !r["warning"].truthy)
        } catch { await done("Couldn't connect: " + message(error), false) }
    }
}

/// Reads a picked file as text (the file picker hands out a security-scoped address).
func readPicked(_ result: Result<URL, Error>, limit: Int) throws -> String? {
    let url = try result.get()
    let scoped = url.startAccessingSecurityScopedResource()
    defer { if scoped { url.stopAccessingSecurityScopedResource() } }
    let data = try Data(contentsOf: url)
    if data.count > limit { throw ImportProblem.tooLarge }
    return String(decoding: data, as: UTF8.self)
}
enum ImportProblem: LocalizedError {
    case tooLarge
    var errorDescription: String? { "That file is too large. Split it by year." }
}

private struct FileImportCard: View {
    @Environment(AppModel.self) private var model
    let done: (String, Bool) async -> Void
    @State private var picking = false
    @State private var text = ""
    @State private var preview: JSON = .null
    @State private var error: String?
    @State private var institution = ""
    @State private var account = ""
    @State private var type = "depository|checking"
    @State private var twoColumns = false
    @State private var cols: [String: String] = [:]
    @State private var sign = "negative"
    @State private var balance = ""
    @State private var saveAs = ""

    var body: some View {
        Card(title: "Add accounts from a file") {
            Sub("A CSV, OFX or QFX file downloaded from your bank's website, or an export from Mint, Monarch or YNAB. You see what was found before anything is saved.")
            Button("Choose a file") { picking = true }.buttonStyle(.bordered)
            ErrorLine(text: error)
            if preview["kind"].str == "ofx" || preview["kind"].str == "migrate" {
                Sub((preview["kind"].str == "migrate" ? "This is a \(preview["from_app"].str) export. " : "") + "Found " + preview["accounts"].array.map { "\($0["name"].str) (\($0["rows"].int ?? 0) transactions, \($0["first_date"].str) to \($0["last_date"].str))" }.joined(separator: "; ") + ".")
                AsyncButton { await commit() } label: { Text("Import") }.buttonStyle(.borderedProminent).tint(Theme.accent)
            } else if preview["kind"].str == "csv" { csv() }
        }
        .fileImporter(isPresented: $picking, allowedContentTypes: [.commaSeparatedText, .plainText, .data]) { r in
            Task { await read(r) }
        }
    }

    @ViewBuilder private func csv() -> some View {
        let headers = preview["headers"].array.map(\.str)
        Sub("Found \(preview["rows"].int ?? 0) rows." + (preview["profile"].truthy ? " Using your saved layout \"\(preview["profile"].str)\"." : " Check that the columns below are right."))
        TextField("Bank name", text: $institution).textFieldStyle(.roundedBorder)
        TextField("Account name", text: $account).textFieldStyle(.roundedBorder)
        Picker("Kind of account", selection: $type) {
            Text("Checking").tag("depository|checking"); Text("Savings").tag("depository|savings")
            Text("Credit card").tag("credit|credit card"); Text("Loan").tag("loan|loan")
        }
        column("Date column", "date", headers)
        column("Description column", "description", headers)
        Picker("Amounts", selection: $twoColumns) { Text("One column (positive and negative)").tag(false); Text("Two columns (money out, money in)").tag(true) }
        if twoColumns { column("Money out column", "debit", headers); column("Money in column", "credit", headers) }
        else {
            column("Amount column", "amount", headers)
            Picker("In this column, spending is", selection: $sign) { Text("negative (a minus sign)").tag("negative"); Text("positive").tag("positive") }
        }
        column("Category column (optional)", "category", headers, optional: true)
        MoneyField(title: "Current balance (optional)", value: $balance).textFieldStyle(.roundedBorder)
        TextField("Save this layout as (optional)", text: $saveAs).textFieldStyle(.roundedBorder)
        if let sample = preview["sample"].array.first {
            Text(headers.prefix(5).map { "\($0): \(sample[$0].str)" }.joined(separator: " · ")).font(.caption).foregroundStyle(Theme.muted)
        }
        AsyncButton { await commit() } label: { Text("Import") }.buttonStyle(.borderedProminent).tint(Theme.accent).disabled(institution.isEmpty || account.isEmpty)
    }

    private func column(_ title: String, _ key: String, _ headers: [String], optional: Bool = false) -> some View {
        Picker(title, selection: Binding(get: { cols[key] ?? "" }, set: { cols[key] = $0 })) {
            if optional { Text("None").tag("") }
            ForEach(headers, id: \.self) { Text($0).tag($0) }
        }
    }

    private func read(_ r: Result<URL, Error>) async {
        error = nil; preview = .null
        do {
            guard let t = try readPicked(r, limit: 5_000_000) else { return }
            text = t
            preview = try await model.change("/api/import/preview", ["content": .string(t)], refresh: false)
            let m = preview["mapping"], headers = preview["headers"].array.map(\.str)
            for k in ["date", "description", "amount", "debit", "credit"] { cols[k] = m[k].string.flatMap { headers.contains($0) ? $0 : nil } ?? headers.first ?? "" }
            cols["category"] = m["category"].string ?? ""
            twoColumns = m["debit"].truthy || m["credit"].truthy
            sign = m["spend_sign"].string ?? "negative"
        } catch { self.error = "Couldn't read that file: " + message(error) }
    }

    private func commit() async {
        var body: JSON = ["content": .string(text)]
        if preview["kind"].str == "csv" {
            let parts = type.split(separator: "|").map(String.init)
            body["institution"] = .string(institution); body["account"] = .string(account)
            body["type"] = .string(parts[0]); body["subtype"] = .string(parts[1])
            body["mapping"] = ["date": .string(cols["date"] ?? ""), "description": .string(cols["description"] ?? ""),
                               "amount": twoColumns ? .null : .string(cols["amount"] ?? ""),
                               "debit": twoColumns ? .string(cols["debit"] ?? "") : .null, "credit": twoColumns ? .string(cols["credit"] ?? "") : .null,
                               "category": (cols["category"] ?? "").isEmpty ? .null : .string(cols["category"]!),
                               "merchant": .null, "spend_sign": .string(sign), "date_format": .null]
            body["balance"] = .string(balance.replacingOccurrences(of: ",", with: "")); body["save_profile"] = .string(saveAs)
        }
        do {
            let r = try await model.change("/api/import/commit", body)
            preview = .null; text = ""
            await done(r["results"].array.map { "\($0["account"].str): \($0["rows"].int ?? 0) transactions (\($0["first_date"].str) to \($0["last_date"].str)): \($0["added"].int ?? 0) new, \($0["updated"].int ?? 0) already there." }.joined(separator: " "), true)
        } catch { self.error = "Couldn't import: " + message(error) }
    }
}

private struct AppleCardImport: View {
    @Environment(AppModel.self) private var model
    let people: [String]
    let done: (String, Bool) async -> Void
    @State private var owner = ""
    @State private var picking = false
    @State private var error: String?

    var body: some View {
        Card(title: "Apple Card statements") {
            Sub("Apple Card comes in only from its statement. Once a month, export its statement as CSV in the Wallet app (Apple Card → Card Balance → the month → Export), then pick it here.")
            Picker("Whose card", selection: $owner) { ForEach(people, id: \.self) { Text($0).tag($0) } }
            Button("Choose a statement") { picking = true }.buttonStyle(.bordered).disabled(owner.isEmpty)
            ErrorLine(text: error)
        }
        .onAppear { if owner.isEmpty { owner = people.first ?? "" } }
        .fileImporter(isPresented: $picking, allowedContentTypes: [.commaSeparatedText, .plainText]) { r in
            Task {
                error = nil
                do {
                    guard let t = try readPicked(r, limit: 2_000_000) else { return }
                    let x = try await model.change("/api/import/apple-card", ["content": .string(t), "owner": .string(owner)])
                    await done("\(x["card"].str): imported \(x["rows"].int ?? 0) transactions (\(x["first_date"].str) to \(x["last_date"].str)): \(x["added"].int ?? 0) new, \(x["updated"].int ?? 0) already there.", true)
                } catch { self.error = "Couldn't import: " + message(error) }
            }
        }
    }
}

// MARK: Apple Wallet (FinanceKit)

/// Switch on reading Apple Card, Apple Cash and Savings from Wallet. Shown only in builds that carry Apple's
/// FinanceKit entitlement (WalletSync.compiledIn); the statement import below stays as the alternative.
private struct WalletCard: View {
    @Environment(AppModel.self) private var model
    let people: [String]
    @State private var wallet = WalletSync.shared

    var body: some View {
        Card(title: "Apple Card, Cash and Savings from Wallet") {
            if wallet.enabled {
                Sub("On. This iPhone reads these accounts from Wallet and sends them to your server whenever you open the app (at most once an hour). Nothing goes anywhere else.")
                if let last = wallet.lastSync { Sub("Last sync: \(last.formatted(date: .abbreviated, time: .shortened))") }
                if !people.isEmpty {
                    Picker("Whose accounts are on this iPhone", selection: $wallet.owner) {
                        if wallet.owner.isEmpty { Text("Choose…").tag("") }
                        ForEach(people, id: \.self) { Text($0).tag($0) }
                    }
                    .onChange(of: wallet.owner) { _, new in if !new.isEmpty { Task { await wallet.sync(model: model, force: true) } } }
                }
                HStack {
                    AsyncButton { await wallet.sync(model: model, force: true) } label: { Label("Sync now", systemImage: "arrow.triangle.2.circlepath") }
                        .buttonStyle(.bordered).disabled(wallet.running)
                    AsyncButton { await wallet.disable(model: model, forget: false) } label: { Text("Stop syncing") }.buttonStyle(.bordered)
                }
                AsyncButton(role: .destructive) { await wallet.disable(model: model, forget: true) } label: { Text("Stop and remove this phone\u{2019}s accounts from the server") }
                    .buttonStyle(.borderless)
            } else {
                Sub("Instead of exporting a statement every month, let this iPhone read Apple Card, Apple Cash and Savings from Wallet, with your permission, and send them to your server. Read-only; you can stop at any time. You can also keep importing statements below.")
                if !people.isEmpty {
                    Picker("Whose accounts are on this iPhone", selection: $wallet.owner) {
                        if wallet.owner.isEmpty { Text("Choose…").tag("") }
                        ForEach(people, id: \.self) { Text($0).tag($0) }
                    }
                }
                AsyncButton { await wallet.enable(model: model) } label: { Label("Use Wallet", systemImage: "wallet.pass") }
                    .buttonStyle(.borderedProminent).tint(Theme.accent)
                    .disabled(!people.isEmpty && wallet.owner.isEmpty)
            }
            ErrorLine(text: wallet.message)
        }
        .onAppear { if !people.contains(wallet.owner) { wallet.owner = "" } }   // never guess whose phone it is
    }
}

// MARK: Devices and security

/// Apps and devices signed in, and recent security events: under Settings.
struct DevicesView: View {
    var body: some View { Page(title: "Devices and security") { DevicesPart() } }
}

private struct DevicesPart: View {
    @Environment(AppModel.self) private var model
    @State private var tokens: JSON = .null
    @State private var sessions: JSON = .null
    @State private var events: [JSON] = []
    @State private var error: String?

    static let labels = [
        "sign_in": "Signed in", "sign_out": "Signed out", "sign_in_refused": "Sign-in refused (not in an allowed group)",
        "devices_signed_out": "Signed out other devices", "signed_out_everyone": "Everyone signed out (from the server)",
        "data_changed": "Changed", "account_created": "Account created", "account_reset": "Account reset", "account_removed": "Account removed",
        "invite_created": "Invitation made", "sign_in_failed": "Sign-in failed", "account_locked": "Account locked after wrong tries",
        "pairing_code_made": "Pairing code made", "app_paired": "App paired", "app_removed": "App removed", "app_signed_out": "App signed out",
        "pairing_failed": "Pairing failed (wrong, used or expired code)", "key_rotated": "Bank-token key rotated",
        "bank_linked": "Bank linked", "bank_repaired": "Bank repaired", "bank_removed": "Bank removed"]

    var body: some View {
        Group {
            ErrorLine(text: error)
            Card(title: "Apps signed in") {
                Sub("Your phones and Macs using the app. An app is removed after \(tokens["idle_days"].int ?? 0) days without use. To add one, make a pairing code on the web's Banks page.")
                ForEach(tokens["tokens"].array, id: \.self) { x in
                    HStack(alignment: .top) {
                        VStack(alignment: .leading, spacing: 2) {
                            Text(x["label"].str + (x["scope"].str == "read" ? " · look only" : "") + (x["current"].truthy ? " (this device)" : "")).font(.callout.weight(.semibold))
                            Text([Self.ago(x["last_used"].num), "added " + Self.when(x["paired"].num), x["ip"].string].compactMap { $0 }.joined(separator: " · ")).font(.caption).foregroundStyle(Theme.muted)
                        }
                        Spacer()
                        if !x["current"].truthy {
                            AsyncButton { await post("/api/tokens/revoke", ["id": x["id"]]) } label: { Text("Remove") }.buttonStyle(.bordered)
                        }
                    }
                }
            }
            Card(title: "Signed in on the web") {
                Sub("A browser is signed out after \(sessions["idle_hours"].int ?? 0) hours without use. Sign out any you don't recognize.")
                let list = sessions["sessions"].array
                if list.isEmpty { Sub("No browsers are signed in.") }
                ForEach(list, id: \.self) { x in
                    HStack(alignment: .top) {
                        VStack(alignment: .leading, spacing: 2) {
                            Text(x["device"].str).font(.callout.weight(.semibold))
                            Text([Self.ago(x["last_active"].num), "signed in " + Self.when(x["signed_in"].num), x["ip"].string].compactMap { $0 }.joined(separator: " · ")).font(.caption).foregroundStyle(Theme.muted)
                        }
                        Spacer()
                        AsyncButton { await post("/api/sessions/end", ["id": x["id"]]) } label: { Text("Sign out") }.buttonStyle(.bordered)
                    }
                }
                if list.count > 1 {
                    AsyncButton(role: .destructive) { await post("/api/sessions/end", ["id": "others"]) } label: { Text("Sign out all of them") }.buttonStyle(.bordered)
                }
            }
            Card(title: "Security activity") {
                if events.isEmpty { Sub("Nothing yet. Sign-ins and bank changes will show up here.") }
                ForEach(Array(events.enumerated()), id: \.offset) { _, e in
                    let kind = e["kind"].str, detailInTitle = kind.hasPrefix("bank") || kind == "data_changed"
                    VStack(alignment: .leading, spacing: 2) {
                        Text((Self.labels[kind] ?? kind) + (detailInTitle && e["detail"].truthy ? ": " + e["detail"].str : ""))
                            .font(.callout.weight(.semibold)).foregroundStyle(kind == "sign_in_refused" || kind == "bank_removed" ? Theme.critical : .primary)
                        Text([Self.when(e["at"].num), e["email"].str.split(separator: "@").first.map(String.init), e["device"].string, e["ip"].string, detailInTitle ? nil : e["detail"].string]
                            .compactMap { $0 }.filter { !$0.isEmpty }.joined(separator: " · ")).font(.caption).foregroundStyle(Theme.muted)
                    }
                }
            }
        }
        .task { await load() }
    }

    static func when(_ secs: Double) -> String { Date(timeIntervalSince1970: secs).formatted(.dateTime.month(.abbreviated).day().hour().minute()) }
    static func ago(_ secs: Double) -> String {
        let m = Int((Date().timeIntervalSince1970 - secs) / 60)
        return m < 2 ? "active now" : m < 60 ? "active \(m) min ago" : m < 1440 ? "active \(m / 60) h ago" : "active " + when(secs)
    }

    private func load() async {
        async let t = try? model.get("/api/tokens")
        async let s = try? model.get("/api/sessions")
        async let e = try? model.get("/api/security-events")
        tokens = await t ?? .null
        sessions = await s ?? .null
        events = (await e)?["events"].array ?? []
    }
    private func post(_ path: String, _ body: JSON) async {
        error = nil
        do { _ = try await model.change(path, body, refresh: false) } catch { self.error = message(error) }
        await load()
    }
}


/// A file-imported account has no balance of its own: type it (for a card or loan, what is owed).
struct BalanceRow: View {
    @Environment(AppModel.self) private var model
    let account: JSON
    var done: () async -> Void
    @State private var text = ""
    @State private var error: String?

    var body: some View {
        let owed = ["credit", "loan"].contains(account["type"].str)
        HStack {
            Text((owed ? "Amount owed on " : "Balance of ") + account["name"].str).font(.caption).foregroundStyle(Theme.muted)
            MoneyField(title: "Not set", value: $text).textFieldStyle(.roundedBorder).frame(maxWidth: 120)
            AsyncButton {
                do { _ = try await model.change("/api/accounts/balance", ["account_id": account["account_id"], "balance": .string(text.replacingOccurrences(of: ",", with: ""))]); error = nil; await done() }
                catch { self.error = message(error) }
            } label: { Text("Save") }.buttonStyle(.bordered)
        }
        .onAppear { if let b = account["balance"].double { text = String(b) } }
        ErrorLine(text: error)
    }
}
