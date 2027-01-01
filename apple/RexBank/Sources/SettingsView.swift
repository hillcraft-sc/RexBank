import SwiftUI
import RexBankKit

struct SettingsView: View {
    @Environment(AppModel.self) private var model
    @Environment(AppLock.self) private var lock
    @State private var confirmSignOut = false
    @State private var setup: JSON = .null
    @State private var currency = "USD"
    @State private var locale = "en-US"
    @State private var timezone = "UTC"
    @State private var aiOn = false
    @State private var displayNote: (String, Bool)?
    @State private var aiNote: (String, Bool)?
    @State private var houses: JSON = .null       // GET /api/households: invitations and whether one can be started
    @State private var newHouse = ""
    @State private var houseNote: (String, Bool)?
    @State private var confirmLeave = false
    @State private var confirmDelete = false
    @State private var deleteName = ""
    @State private var thisNote: String?

    static let currencies = [("USD", "US dollar", "en-US"), ("CAD", "Canadian dollar", "en-CA"), ("GBP", "British pound", "en-GB"),
        ("EUR", "Euro", "de-DE"), ("AUD", "Australian dollar", "en-AU"), ("NZD", "New Zealand dollar", "en-NZ"), ("CHF", "Swiss franc", "de-CH"),
        ("SEK", "Swedish krona", "sv-SE"), ("NOK", "Norwegian krone", "nb-NO"), ("DKK", "Danish krone", "da-DK"), ("PLN", "Polish złoty", "pl-PL"),
        ("CZK", "Czech koruna", "cs-CZ"), ("JPY", "Japanese yen", "ja-JP"), ("INR", "Indian rupee", "en-IN"), ("MXN", "Mexican peso", "es-MX"),
        ("BRL", "Brazilian real", "pt-BR")]
    static let locales = [("en-US", "1,234.56"), ("en-GB", "1,234.56 (UK)"), ("en-CA", "1,234.56 (Canada)"), ("en-AU", "1,234.56 (Australia)"),
        ("en-NZ", "1,234.56 (New Zealand)"), ("en-IN", "1,23,456.78 (India)"), ("de-DE", "1.234,56 (Germany)"), ("de-CH", "1’234.56 (Switzerland)"),
        ("fr-FR", "1 234,56 (France)"), ("es-ES", "1.234,56 (Spain)"), ("es-MX", "1,234.56 (Mexico)"), ("it-IT", "1.234,56 (Italy)"),
        ("nl-NL", "1.234,56 (Netherlands)"), ("pt-BR", "1.234,56 (Brazil)"), ("sv-SE", "1 234,56 (Sweden)"), ("nb-NO", "1 234,56 (Norway)"),
        ("da-DK", "1.234,56 (Denmark)"), ("pl-PL", "1 234,56 (Poland)"), ("cs-CZ", "1 234,56 (Czechia)"), ("ja-JP", "1,234.56 (Japan)")]

    private var preview: String {
        (1234.5).formatted(.currency(code: currency).locale(Locale(identifier: locale)))
    }

    private func adopt(_ s: JSON) {
        setup = s
        currency = s["currency"].string ?? "USD"; locale = s["locale"].string ?? "en-US"; timezone = s["timezone"].string ?? "UTC"
        aiOn = s["ai"]["enabled"].truthy
    }

    private func save(_ values: JSON, _ note: @escaping ((String, Bool)) -> Void) async {
        do { _ = try await model.change("/api/setup", values); adopt(try await model.get("/api/setup")); note(("Saved.", true)) }
        catch { note((message(error), false)) }
    }

    private func loadHouses() async { houses = (try? await model.get("/api/households")) ?? .null }

    /// Join (or start) from an invitation, or start a household, then look at it.
    private func enter(_ path: String, _ body: JSON) async {
        do {
            let answer = try await model.change(path, body, refresh: false)
            if let id = answer["current"].int { await model.switchHousehold(to: id) }
            houseNote = nil; newHouse = ""
            await loadHouses()
            if !model.needsHousehold, let s = try? await model.get("/api/setup") { adopt(s) }
        } catch { houseNote = (message(error), false) }
    }

    @ViewBuilder private var householdsSection: some View {
        let mine = model.me?.households ?? []
        let invites = houses["invitations"].array
        if mine.count > 1 || !invites.isEmpty || houses["can_start"].truthy || model.needsHousehold {
            Section {
                if mine.count > 1 {
                    Picker("Looking at", selection: Binding(get: { model.household ?? model.me?.household?.id ?? mine[0].id },
                                                             set: { id in Task { await model.switchHousehold(to: id); if let s = try? await model.get("/api/setup") { adopt(s) } } })) {
                        ForEach(mine) { Text($0.name).tag($0.id) }
                    }
                    .accessibilityLabel("Looking at")   // a Mac's grouped form leaves the pop-up itself unnamed
                } else if let h = model.me?.household {
                    LabeledContent("Household", value: h.name)
                }
                ForEach(Array(invites.enumerated()), id: \.offset) { _, i in
                    VStack(alignment: .leading, spacing: 8) {
                        Text(i["kind"].str == "new" ? "You're invited to start a household of your own."
                             : "You're invited to join \(i["household"].str) as \(i["role"].str).")
                        HStack {
                            AsyncButton { await enter("/api/households/accept", ["kind": i["kind"], "household_id": i["household_id"]]) } label: {
                                Text(i["kind"].str == "new" ? "Start it" : "Join")
                            }.buttonStyle(.borderedProminent)
                            AsyncButton {
                                do { _ = try await model.change("/api/households/decline", ["kind": i["kind"], "household_id": i["household_id"]], refresh: false); await loadHouses() }
                                catch { houseNote = (message(error), false) }
                            } label: { Text("No thanks") }.buttonStyle(.bordered)
                        }
                    }
                }
                if houses["can_start"].truthy {
                    TextField("Name of a new household", text: $newHouse)
                    AsyncButton { await enter("/api/households/start", ["name": .string(newHouse)]) } label: { Text("Start a new household") }
                }
                if let n = houseNote { Text(n.0).foregroundStyle(n.1 ? Theme.good : Theme.critical) }
            } header: { Text("Households") } footer: {
                Text(model.needsHousehold && invites.isEmpty && !houses["can_start"].truthy
                     ? "You aren't in a household on this server yet. Ask the person who runs it, or someone in a household, to invite \(model.me?.email ?? "your email")."
                     : "Each household's money is kept apart. A new household starts empty: set it up on the web page (\(model.server?.host() ?? "your server")/setup), or add an account under Banks.")
            }
        }
    }

    /// Leave the household being looked at, or (an owner) delete it for everyone, as in Settings on the web.
    @ViewBuilder private var thisHouseholdSection: some View {
        if let h = model.me?.household, model.canEdit {
            Section {
                Button("Leave this household", role: .destructive) { confirmLeave = true }
                if model.isOwner {
                    TextField("To delete it, type its name: \(h.name)", text: $deleteName)
                        .autocorrectionDisabled()
                    Button("Delete this household", role: .destructive) { confirmDelete = true }
                        .disabled(deleteName.trimmingCharacters(in: .whitespaces) != h.name)
                }
                if let thisNote { Text(thisNote).foregroundStyle(Theme.critical) }
            } header: { Text("This household") } footer: {
                Text("Leaving takes only you out; \(h.name) and its money stay for the others."
                     + (model.isOwner ? " Deleting it removes it for everyone: its banks (Plaid is told to stop), accounts, transactions and settings. That can't be undone." : ""))
            }
            .confirmationDialog("Leave \(h.name)?", isPresented: $confirmLeave, titleVisibility: .visible) {
                Button("Leave", role: .destructive) { Task { await gone("/api/households/leave", [:]) } }
            } message: { Text("You'll need a new invitation to come back.") }
            .confirmationDialog("Delete \(h.name) for everyone?", isPresented: $confirmDelete, titleVisibility: .visible) {
                Button("Delete", role: .destructive) { Task { await gone("/api/households/delete", ["confirm": .string(deleteName.trimmingCharacters(in: .whitespaces))]) } }
            } message: { Text("Everything in it is deleted. This can't be undone.") }
        }
    }

    private func gone(_ path: String, _ body: JSON) async {
        do {
            _ = try await model.change(path, body, refresh: false)
            thisNote = nil; deleteName = ""
            await model.householdGone()
            await loadHouses()
            if !model.needsHousehold, let s = try? await model.get("/api/setup") { adopt(s) }
        } catch { thisNote = message(error) }
    }

    var body: some View {
        @Bindable var lock = lock
        Form {
            householdsSection
            thisHouseholdSection
            if !model.needsHousehold {
                Section("More settings") {
                    NavigationLink { RemindersView() } label: { Label("Reminders and alerts", systemImage: "bell") }
                    NavigationLink { DevicesView() } label: { Label("Devices and security", systemImage: "lock.shield") }
                }
            }
            if !setup.isNull && !model.needsHousehold {
                Section {
                    Picker("Currency", selection: $currency) { ForEach(Self.currencies, id: \.0) { Text("\($0.0) · \($0.1)").tag($0.0) } }
                        .onChange(of: currency) { old, c in if old != c, let x = Self.currencies.first(where: { $0.0 == c }) { locale = x.2 } }
                    Picker("Number format", selection: $locale) { ForEach(Self.locales, id: \.0) { Text($0.1).tag($0.0) } }
                    Picker("Time zone", selection: $timezone) {
                        ForEach(Array(Set(TimeZone.knownTimeZoneIdentifiers + ["UTC", timezone])).sorted(), id: \.self) { Text($0.replacingOccurrences(of: "_", with: " ")).tag($0) }
                    }
                    LabeledContent("Looks like", value: preview)
                    if model.canEdit {
                        AsyncButton { await save(["currency": .string(currency), "locale": .string(locale), "timezone": .string(timezone)]) { displayNote = $0 } } label: { Text("Save display settings") }
                    }
                    if let n = displayNote { Text(n.0).foregroundStyle(n.1 ? Theme.good : Theme.critical) }
                } header: { Text("Display") } footer: { Text("For the whole household. Light or dark follows this device's own setting.") }
                .disabled(!model.canEdit)
                Section {
                    Toggle("Use AI", isOn: $aiOn).disabled(!setup["can_switch_ai"].truthy || !model.canEdit)
                    ForEach([("Ask and category suggestions", "ask"), ("Monthly written review", "review")], id: \.1) { name, key in
                        LabeledContent(name, value: setup["ai"][key]["why"].str)
                    }
                    if setup["can_switch_ai"].truthy && model.canEdit {
                        AsyncButton { await save(["ai_enabled": .bool(aiOn)]) { aiNote = $0 }; await model.refresh() } label: { Text("Save") }
                    }
                    if let n = aiNote { Text(n.0).foregroundStyle(n.1 ? Theme.good : Theme.critical) }
                } header: { Text("AI") } footer: {
                    Text((setup["can_switch_ai"].truthy ? "" : "Only an owner can switch this. ") + setup["ai"]["without"].str)
                }
            }
            Section("This device") {
                LabeledContent("Signed in as", value: model.me?.name ?? model.me?.email ?? "—")
                LabeledContent("Device name", value: model.me?.device ?? AppModel.deviceName)
                if model.me?.scope == "read" { LabeledContent("Access", value: "Look only") }
                LabeledContent("Server", value: model.server?.host() ?? "—")
                if let at = model.lastUpdated { LabeledContent("Last updated", value: at.formatted(date: .abbreviated, time: .shortened)) }
            }
            Section {
                Toggle("Lock the app", isOn: $lock.enabled).disabled(!lock.available)
            } footer: {
                Text(lock.available
                     ? "Asks for Face ID, Touch ID or your passcode when you come back to the app, and hides balances in the app switcher."
                     : "Turn on a passcode in the device settings to use this.")
            }
            Section {
                Button("Sign out and remove this device", role: .destructive) { confirmSignOut = true }
            } footer: {
                Text("The server forgets this device and the saved copy is deleted. To use the app again, sign in again.")
            }
            Section("About") {
                LabeledContent("Version", value: Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? "")
                Text("RexBank reads your accounts and keeps your plans, never your bank passwords. Nothing in this app can move money.").font(.footnote).foregroundStyle(.secondary)
            }
        }
        .formStyle(.grouped)
        .scrollContentBackground(.hidden)
        .pageBackground()
        .tint(Theme.accent)
        .navigationTitle("Settings")
        .task {
            await loadHouses()
            if !model.needsHousehold, let s = try? await model.get("/api/setup") { adopt(s) }
        }
        .confirmationDialog("Sign out of RexBank on this device?", isPresented: $confirmSignOut, titleVisibility: .visible) {
            Button("Sign out", role: .destructive) { Task { await model.signOut() } }
        }
    }
}
