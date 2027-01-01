import SwiftUI
import RexBankKit

// The web's Reminders and alerts, Household, People and Help pages.

/// A saved-state line under a form: "Saved." or the server's words.
struct SaveNote: View {
    let note: (String, Bool)?
    var body: some View {
        if let note { Text(note.0).font(.callout).foregroundStyle(note.1 ? Theme.good : Theme.critical).fixedSize(horizontal: false, vertical: true) }
    }
}

/// A box for a list, one item per line (the web's textareas).
struct LinesField: View {
    let title: String
    let help: String
    @Binding var text: String
    var placeholder = ""
    var editable = true
    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(title).font(.callout.weight(.semibold))
            if !help.isEmpty { Text(help).font(.caption).foregroundStyle(Theme.muted).fixedSize(horizontal: false, vertical: true) }
            TextField(placeholder, text: $text, axis: .vertical).lineLimit(2...8).textFieldStyle(.roundedBorder).disabled(!editable)
        }
    }
}

// MARK: Reminders

struct RemindersView: View {
    @Environment(AppModel.self) private var model
    @State private var view: JSON = .null
    @State private var kinds: [String: JSON] = [:]
    @State private var quietStart = 22
    @State private var quietEnd = 7
    @State private var note: (String, Bool)?
    @State private var billName = ""
    @State private var billURL = ""
    @State private var billNote: (String, Bool)?
    @State private var low = ""
    @State private var lowDefault = 0.0
    @State private var lowNote: (String, Bool)?

    var body: some View {
        Page(title: "Reminders and alerts") {
            LookOnlyNote()
            reminders()
            bills()
            warnings()
        }
        .task { await load() }
    }

    private func adopt(_ v: JSON) {
        view = v
        kinds = Dictionary(uniqueKeysWithValues: v["kinds"].array.map { ($0["kind"].str, $0) })
        quietStart = v["quiet"]["start"].int ?? 22; quietEnd = v["quiet"]["end"].int ?? 7
    }
    private func load() async {
        if let v = try? await model.get("/api/reminders") { adopt(v) }
        if let s = try? await model.get("/api/setup") { low = formatPlain(s["low_balance"].double); lowDefault = s["low_balance_default"].num }
    }

    private func binding(_ kind: String, _ key: String) -> Binding<JSON> {
        Binding(get: { kinds[kind]?[key] ?? .null }, set: { kinds[kind]?[key] = $0 })
    }
    private static func time(_ s: String) -> Date {
        let p = s.split(separator: ":").compactMap { Int($0) }
        return Calendar.current.date(bySettingHour: p.first ?? 9, minute: p.count > 1 ? p[1] : 0, second: 0, of: .now) ?? .now
    }
    private static func hhmm(_ d: Date) -> String {
        let c = Calendar.current.dateComponents([.hour, .minute], from: d)
        return String(format: "%02d:%02d", c.hour ?? 0, c.minute ?? 0)
    }

    @ViewBuilder private func reminders() -> some View {
        Sub("Gentle nudges to keep your money habits. They never include amounts. Anything already done (a reflection you've written, a plan you've made) isn't reminded.")
        // Where they go, as the server reports it: the household's own ntfy topic, the server's, or none (as on the web page).
        if !view.isNull {
            switch view["channel"].str {
            case "household":
                Sub("Reminders and alerts go to your household's ntfy topic \"\(view["own"]["topic"].str)\" on \(view["own"]["url"].str).")
            case "server":
                Sub("Reminders and alerts go to the phones subscribed to this server's notifications (ntfy).")
            default:
                Text(view["shared"].truthy
                     ? "Notifications aren't set up for this household yet, so reminders and alerts have nowhere to go. An owner can add an ntfy topic on the web page, under Reminders."
                     : "Notifications aren't set up yet, so reminders and alerts have nowhere to go. An owner can add an ntfy topic on the web page, under Reminders, or whoever runs the server can set NTFY_URL and NTFY_TOPIC.")
                    .font(.callout).foregroundStyle(Theme.critical)
            }
        }
        Card(title: "Reminders") {
            ForEach(view["kinds"].array.map { $0["kind"].str }, id: \.self) { k in
                let spec = kinds[k] ?? .null
                VStack(alignment: .leading, spacing: 6) {
                    Toggle(spec["label"].str, isOn: Binding(get: { binding(k, "enabled").wrappedValue.truthy }, set: { binding(k, "enabled").wrappedValue = .bool($0) }))
                        .font(.callout.weight(.semibold)).disabled(!model.canEdit)
                    HStack(spacing: 10) {
                        switch spec["shape"].str {
                        case "weekly":
                            Picker("Every", selection: Binding(get: { binding(k, "weekday").wrappedValue.int ?? 0 }, set: { binding(k, "weekday").wrappedValue = .number(Double($0)) })) {
                                ForEach(Array(view["weekdays"].array.enumerated()), id: \.offset) { i, d in Text(d.str).tag(i) }
                            }.fixedSize()
                        case "monthly":
                            Stepper("On day \(binding(k, "day").wrappedValue.int ?? 1) of the month",
                                    value: Binding(get: { binding(k, "day").wrappedValue.int ?? 1 }, set: { binding(k, "day").wrappedValue = .number(Double($0)) }), in: 1...28).fixedSize()
                        case "daily":
                            Text("When it happens,")
                        case "fresh":
                            Picker("How often", selection: Binding(get: { binding(k, "every").wrappedValue.str }, set: { binding(k, "every").wrappedValue = .string($0) })) {
                                Text("On New Year's Day").tag("year")
                                Text("On the 1st of every month").tag("month")
                            }.fixedSize()
                        case "renewal":
                            Stepper("\(binding(k, "days_before").wrappedValue.int ?? 3) days before it renews or ends",
                                    value: Binding(get: { binding(k, "days_before").wrappedValue.int ?? 3 }, set: { binding(k, "days_before").wrappedValue = .number(Double($0)) }), in: 0...14).fixedSize()
                        case "yearly":
                            Stepper("\(binding(k, "weeks_before").wrappedValue.int ?? 4) weeks before it's due",
                                    value: Binding(get: { binding(k, "weeks_before").wrappedValue.int ?? 4 }, set: { binding(k, "weeks_before").wrappedValue = .number(Double($0)) }), in: 1...8).fixedSize()
                        default:
                            Stepper("\(binding(k, "days_before").wrappedValue.int ?? 0) days before it usually comes out",
                                    value: Binding(get: { binding(k, "days_before").wrappedValue.int ?? 0 }, set: { binding(k, "days_before").wrappedValue = .number(Double($0)) }), in: 0...14).fixedSize()
                        }
                        DatePicker("at", selection: Binding(get: { Self.time(binding(k, "time").wrappedValue.str) }, set: { binding(k, "time").wrappedValue = .string(Self.hhmm($0)) }),
                                   displayedComponents: .hourAndMinute).fixedSize()
                    }
                    .font(.callout).disabled(!model.canEdit)
                    Text(spec["help"].str).font(.caption).foregroundStyle(Theme.muted).fixedSize(horizontal: false, vertical: true)
                }
                Divider()
            }
        }
        Card(title: "Quiet hours") {
            Sub("Nothing is sent between these hours (spending alerts follow the same rule). A reminder set for the night waits until morning.")
            HStack {
                Picker("From", selection: $quietStart) { ForEach(0..<24, id: \.self) { Text(String(format: "%02d:00", $0)).tag($0) } }.fixedSize()
                Picker("to", selection: $quietEnd) { ForEach(0..<24, id: \.self) { Text(String(format: "%02d:00", $0)).tag($0) } }.fixedSize()
            }.disabled(!model.canEdit)
            if model.canEdit {
                HStack {
                    AsyncButton { await save() } label: { Text("Save reminders") }.buttonStyle(.borderedProminent).tint(Theme.accent)
                    AsyncButton {
                        do { _ = try await model.change("/api/reminders/test", [:], refresh: false); note = ("Test sent. It should arrive in a moment.", true) }
                        catch { note = (message(error), false) }
                    } label: { Text("Send a test") }.buttonStyle(.bordered)
                }
            }
            SaveNote(note: note)
        }
    }

    private func save() async {
        var out: JSON = [:]
        for (k, spec) in kinds {
            var o: JSON = ["enabled": .bool(spec["enabled"].truthy), "time": spec["time"]]
            switch spec["shape"].str {
            case "weekly": o["weekday"] = spec["weekday"]
            case "monthly": o["day"] = spec["day"]
            case "yearly": o["weeks_before"] = spec["weeks_before"]
            case "daily": break
            case "fresh": o["every"] = spec["every"]
            default: o["days_before"] = spec["days_before"]
            }
            out[k] = o
        }
        do {
            adopt(try await model.change("/api/reminders", ["kinds": out, "quiet": ["start": .number(Double(quietStart)), "end": .number(Double(quietEnd))]], refresh: false))
            note = ("Saved.", true)
        } catch { note = (message(error), false) }
    }

    @ViewBuilder private func bills() -> some View {
        Card(title: "Bills to remind you about") {
            Sub("Add a bill by its name as it appears in Spending, under Repeating charges. If you save a link to the payee's own payment page (it must start with https://), the reminder opens it. The app never makes a payment: it only opens the page. Turn on “Bills coming up” under Reminders for these to be sent.")
            let list = view["bills"].array
            if list.isEmpty { Sub("No bills added yet.") }
            ForEach(list, id: \.self) { b in
                HStack {
                    VStack(alignment: .leading, spacing: 2) {
                        Text(b["name"].str).font(.callout.weight(.semibold))
                        if let u = b["url"].string, let url = URL(string: u), !u.isEmpty { Link(u, destination: url).font(.caption) }
                        else { Text("no pay link").font(.caption).foregroundStyle(Theme.muted) }
                    }
                    Spacer()
                    if model.canEdit {
                        AsyncButton {
                            do { adopt(try await model.change("/api/reminders/bill/remove", ["name": b["name"]], refresh: false)) } catch { billNote = (message(error), false) }
                        } label: { Text("Remove") }.buttonStyle(.bordered)
                    }
                }
                Divider()
            }
            if model.canEdit {
                TextField("Bill name, for example Fastnet Internet", text: $billName).textFieldStyle(.roundedBorder)
                TextField("Pay page (optional), https://", text: $billURL).textFieldStyle(.roundedBorder)
                    #if os(iOS)
                    .keyboardType(.URL).textInputAutocapitalization(.never)
                    #endif
                AsyncButton {
                    do {
                        adopt(try await model.change("/api/reminders/bill", ["name": .string(billName), "url": .string(billURL)], refresh: false))
                        billName = ""; billURL = ""; billNote = ("Added.", true)
                    } catch { billNote = (message(error), false) }
                } label: { Text("Add bill") }.buttonStyle(.bordered).disabled(billName.isEmpty)
            }
            SaveNote(note: billNote)
        }
    }

    @ViewBuilder private func warnings() -> some View {
        Card(title: "Low balance warning") {
            Sub("You are warned, on Today and on your phone, when checking is forecast to dip below this amount in the next five weeks.")
            MoneyField(title: "Warn me below", value: $low).textFieldStyle(.roundedBorder).frame(maxWidth: 220).disabled(!model.canEdit)
            Sub("Standard setting: \(model.money.whole(lowDefault)).")
            if model.canEdit {
                AsyncButton {
                    guard !low.isEmpty else { lowNote = ("Enter an amount, for example 500.", false); return }
                    do { _ = try await model.change("/api/setup", ["low_balance": .string(low.replacingOccurrences(of: ",", with: ""))]); lowNote = ("Saved.", true) }
                    catch { lowNote = (message(error), false) }
                } label: { Text("Save") }.buttonStyle(.borderedProminent).tint(Theme.accent)
            }
            SaveNote(note: lowNote)
        }
        Card(title: "Spending alerts") {
            Sub("These come on their own when something happens, never at night: a category limit nearly used up or passed, a charge much bigger than usual, a new subscription, a card payment due soon, and a bank connection that needs repair. Quiet hours apply to them too.")
        }
    }
}

// MARK: Household

/// One field of a repeated block (a loan, a card, a merchant rule).
struct FieldSpec: Identifiable {
    enum Kind { case text, number, date, options([(String, String)]) }
    let key: String
    let label: String
    var kind: Kind = .text
    var placeholder = ""
    var fallback = ""
    var id: String { key }
}

/// A list of blocks, one per item, each with the same fields and a Remove button.
struct BlockList: View {
    let specs: [FieldSpec]
    @Binding var rows: [[String: String]]
    var removeLabel = "Remove"
    var addLabel = "Add"
    var editable = true

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            if rows.isEmpty { Sub("None yet.") }
            ForEach(rows.indices, id: \.self) { i in
                VStack(alignment: .leading, spacing: 6) {
                    ForEach(specs) { s in field(s, i) }
                    if editable { Button(removeLabel, role: .destructive) { rows.remove(at: i) }.buttonStyle(.borderless).font(.callout) }
                }
                .padding(12).frame(maxWidth: .infinity, alignment: .leading)
                .background(Theme.surface2, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
                .disabled(!editable)
            }
            if editable { Button { rows.append(Dictionary(uniqueKeysWithValues: specs.map { ($0.key, $0.fallback) })) } label: { Label(addLabel, systemImage: "plus") }.buttonStyle(.bordered) }
        }
    }

    @ViewBuilder private func field(_ s: FieldSpec, _ i: Int) -> some View {
        let b = Binding(get: { i < rows.count ? rows[i][s.key] ?? "" : "" }, set: { if i < rows.count { rows[i][s.key] = $0 } })
        switch s.kind {
        case .options(let opts):
            Picker(s.label, selection: b) { ForEach(opts, id: \.0) { Text($0.1).tag($0.0) } }
        case .date:
            HStack {
                Text(s.label).font(.callout)
                TextField("YYYY-MM-DD", text: b).textFieldStyle(.roundedBorder).frame(maxWidth: 140)
            }
        case .number:
            LabeledContent(s.label) { MoneyField(title: s.placeholder, value: b).textFieldStyle(.roundedBorder).frame(maxWidth: 160) }.font(.callout)
        case .text:
            VStack(alignment: .leading, spacing: 2) {
                Text(s.label).font(.caption).foregroundStyle(Theme.muted)
                TextField(s.placeholder, text: b).textFieldStyle(.roundedBorder)
            }
        }
    }
}

private func lines(_ j: JSON) -> String { j.array.map(\.str).joined(separator: "\n") }
private func plain(_ j: JSON) -> String { j.string ?? (j.double.map { formatPlain($0) } ?? "") }
private func strings(_ d: [String: String]) -> JSON { .object(d.mapValues { .string($0.trimmingCharacters(in: .whitespaces)) }) }

struct HouseholdView: View {
    enum Part: String, CaseIterable { case members = "Members", profiles = "Each person", household = "Goals and plans", loans = "Loans", rules = "How we count things", advice = "Advice we've already handled" }
    @Environment(AppModel.self) private var model
    @State private var part: Part = .members
    @State private var v: JSON = .null
    @State private var loadError: String?
    // Household
    @State private var goals = ""
    @State private var context = ""
    @State private var upcoming = ""
    @State private var open = ""
    @State private var savingsRule = false
    @State private var home = ""
    @State private var homeAsOf = ""
    @State private var fees: [[String: String]] = []
    @State private var hNote: (String, Bool)?
    // People
    @State private var names: [String] = []
    @State private var namesNote: (String, Bool)?
    @State private var profiles: [String: [String: String]] = [:]
    @State private var pNote: [String: (String, Bool)] = [:]
    // Loans
    @State private var loans: [[String: String]] = []
    @State private var loansNote: (String, Bool)?
    // Advice
    @State private var decision = ""
    @State private var rec = ""
    @State private var adviceNote = ""
    @State private var aNote: (String, Bool)?
    // Rules
    @State private var payees = ""
    @State private var p2p = ""
    @State private var groups: [[String: String]] = []
    @State private var shares: [[String: String]] = []
    @State private var cards: [[String: String]] = []
    @State private var rNote: (String, Bool)?

    private var canEdit: Bool { model.canEdit && v["can_edit"].truthy }

    var body: some View {
        Page(title: "Household") {
            PillPicker(options: Part.allCases.map { ($0, $0.rawValue) }, selection: $part)
            LookOnlyNote()
            ErrorLine(text: loadError)
            if !v.isNull {
                switch part {
                case .household: householdPart()
                case .members: membersPart()
                case .profiles: profilesPart()
                case .loans: loansPart()
                case .advice: advicePart()
                case .rules: rulesPart()
                }
            }
        }
        .task { do { adopt(try await model.get("/api/household")) } catch { loadError = "Couldn't load the household profile: " + message(error) } }
    }

    private func adopt(_ view: JSON) {
        v = view
        let h = view["household"]
        goals = lines(h["goals"]); context = lines(h["context"]); upcoming = lines(h["upcoming_changes"]); open = lines(h["open_items"])
        savingsRule = h["savings_rule"].truthy
        home = plain(h["home_value"]["value"]); homeAsOf = h["home_value"]["as_of"].str
        fees = h["annual_fee_removed"].object.map { ["mask": $0.key, "date": $0.value.str] }.sorted { $0["mask"]! < $1["mask"]! }
        let named = view["named"].array.map(\.str), people = view["people"].array.map { $0["name"].str }
        names = !named.isEmpty ? named : !people.isEmpty ? people : [String((model.me?.name ?? "").split(separator: " ").first ?? "")]
        profiles = Dictionary(uniqueKeysWithValues: view["people"].array.map { p in
            (p["name"].str, Dictionary(uniqueKeysWithValues: Self.personKeys.map { k in (k, p["data"][k].array.isEmpty ? plain(p["data"][k]) : lines(p["data"][k])) }))
        })
        loans = view["loans"].array.map { l in Dictionary(uniqueKeysWithValues: Self.loanSpecs(view).map { ($0.key, plain(l[$0.key]).isEmpty ? $0.fallback : plain(l[$0.key])) }) }
        if decision.isEmpty { decision = view["decisions"].array.first?.str ?? "" }
        let r = view["rules"]
        payees = lines(r["loan_payees"]); p2p = lines(r["p2p_apps"])
        groups = r["merchant_groups"].object.map { ["merchant": $0.key, "group": $0.value.str] }.sorted { $0["merchant"]! < $1["merchant"]! }
        shares = r["shared_bill_share"].array.map { ["label": $0["label"].str, "group": $0["group"].str, "amounts": $0["amounts"].array.map { plain($0) }.joined(separator: ", ")] }
        cards = r["card_rewards"].array.map { c in
            ["name": c["name"].str, "account": c["account"].str, "annual_fee": plain(c["annual_fee"]), "base_rate": plain(c["base_rate"]),
             "category": c["category"].array.map { b in [b["prefix"].str, plain(b["rate"]), plain(b["cap"])].filter { !$0.isEmpty }.joined(separator: " ") }.joined(separator: "; ")]
        }
    }

    private func saving(_ path: String, _ body: JSON, _ note: @escaping ((String, Bool)) -> Void) async {
        do { adopt(try await model.change(path, body)); note(("Saved.", true)) } catch { note((message(error), false)) }
    }

    private func tracked(_ person: String?) -> some View {
        let list = v["tracked_goals"].array.filter { person == nil ? $0["person"].isNull : $0["person"].str == person }
        return VStack(alignment: .leading, spacing: 2) {
            ForEach(list, id: \.self) { g in Text("• \(g["name"].str) · \(g["kind_label"].str.lowercased()): \(g["what"].str)").font(.callout) }
            if list.isEmpty { Text("No tracked goals yet. Add one on the Goals screen.").font(.caption).foregroundStyle(Theme.muted) }
        }
    }

    @ViewBuilder private func householdPart() -> some View {
        Card(title: "Your household") {
            Sub(v["household_updated"].truthy ? "Last changed \(dayLabel(v["household_updated"].str))." : "Nothing saved yet.")
            Text("Goals").font(.callout.weight(.semibold))
            Sub("Goals with an amount are tracked on the Goals screen. Goals without a number yet go in the box, most important first. The advisor reads both.")
            tracked(nil)
            LinesField(title: "Goals without a number yet, one per line", help: "", text: $goals, editable: canEdit)
            LinesField(title: "How your accounts are used", help: "So ordinary things aren't flagged as problems. One per line.", text: $context, editable: canEdit)
            LinesField(title: "Changes coming up", help: "When a payment is about to end, the advisor says where that money could go next.", text: $upcoming, editable: canEdit)
            LinesField(title: "Open questions", help: "Things you still need to find out. The monthly review asks about them until you remove them.", text: $open, editable: canEdit)
            Toggle("Count a month that needed money from savings as one that didn't pay for itself", isOn: $savingsRule).disabled(!canEdit)
            Sub("Some households count any month that needed money moved from savings as a month that didn't pay for itself. Others save up on purpose and spend it later.")
            Text("Home value").font(.callout.weight(.semibold))
            Sub("Counted in your net worth. Leave it empty if you rent. A value older than about three months is shown as possibly out of date.")
            HStack {
                MoneyField(title: "Estimated value", value: $home).textFieldStyle(.roundedBorder)
                TextField("Looked up on (YYYY-MM-DD)", text: $homeAsOf).textFieldStyle(.roundedBorder)
            }.disabled(!canEdit)
            Text("Cards with the annual fee removed").font(.callout.weight(.semibold))
            Sub("If a card was switched to a no-fee version, only fees charged after that date are counted.")
            BlockList(specs: [FieldSpec(key: "mask", label: "Card's last 4 digits", placeholder: "e.g. 4321"), FieldSpec(key: "date", label: "Fee removed on", kind: .date)],
                      rows: $fees, addLabel: "Add a card", editable: canEdit)
            if canEdit {
                AsyncButton {
                    await saving("/api/household/profile", ["household": [
                        "goals": .string(goals), "context": .string(context), "upcoming_changes": .string(upcoming), "open_items": .string(open),
                        "savings_rule": .bool(savingsRule), "home_value": ["value": .string(home), "as_of": .string(homeAsOf)],
                        "annual_fee_removed": .object(Dictionary(fees.filter { !($0["mask"] ?? "").isEmpty }.map { ($0["mask"]!, JSON.string($0["date"] ?? "")) }, uniquingKeysWith: { $1 }))]]) { hNote = $0 }
                } label: { Text("Save") }.buttonStyle(.borderedProminent).tint(Theme.accent)
            }
            SaveNote(note: hNote)
        }
    }

    static let personKeys = ["goals", "notes", "gross_annual_income", "retirement_contribution_percent", "employer_match", "hsa_or_fsa",
                             "birth_year", "retirement_age", "retirement_savings_other",
                             "retirement_accounts", "employers", "work_card_issuers"]

    @ViewBuilder private func membersPart() -> some View {
        Card(title: "First names") {
            Sub("They show who spent what, and the advisor uses them. Just you? Keep one name. Cardholders found on your cards are added on their own.")
            ForEach(names.indices, id: \.self) { i in
                TextField("First name", text: Binding(get: { i < names.count ? names[i] : "" }, set: { if i < names.count { names[i] = $0 } }))
                    .textFieldStyle(.roundedBorder).disabled(!canEdit)
            }
            if canEdit {
                HStack {
                    Button { if names.count < 8 { names.append("") } } label: { Label("Add a person", systemImage: "plus") }.buttonStyle(.bordered)
                    AsyncButton {
                        let people = names.map { $0.trimmingCharacters(in: .whitespaces) }.filter { !$0.isEmpty }
                        guard !people.isEmpty else { namesNote = ("Enter at least one name.", false); return }
                        do { _ = try await model.change("/api/setup", ["people": .array(people.map { .string($0) })], refresh: false); adopt(try await model.get("/api/household")); namesNote = ("Saved.", true) }
                        catch { namesNote = (message(error), false) }
                    } label: { Text("Save") }.buttonStyle(.borderedProminent).tint(Theme.accent)
                }
            }
            SaveNote(note: namesNote)
        }
        // Who can open the household in the app: the owner's part of the same page.
        if model.me?.server?.people == true { PeopleView() }
    }

    @ViewBuilder private func profilesPart() -> some View {
        if v["people"].array.isEmpty { Sub("Add the people in your household under Members first.") }
        ForEach(v["people"].array, id: \.self) { p in personCard(p) }
    }

    @ViewBuilder private func personCard(_ p: JSON) -> some View {
        let name = p["name"].str, edit = canEdit && p["can_edit"].truthy
        let f = { (k: String) in Binding(get: { profiles[name]?[k] ?? "" }, set: { profiles[name, default: [:]][k] = $0 }) }
        Card(title: name + (p["you"].truthy ? " (you)" : "")) {
            Sub((p["updated"].truthy ? "Last changed \(dayLabel(p["updated"].str))." : "Nothing saved yet.") + (p["can_edit"].truthy ? "" : " Only \(name) or an owner can change it."))
            Text("Own goals").font(.callout.weight(.semibold))
            tracked(name)
            LinesField(title: "Other goals, one per line", help: "Goals that are this person's own, most important first.", text: f("goals"), placeholder: "e.g. Learn to invest", editable: edit)
            LinesField(title: "Notes", help: "Anything the advisor should know about this person's money.", text: f("notes"), placeholder: "e.g. Paid every other Friday", editable: edit)
            Text("Work and pay").font(.callout.weight(.semibold))
            Sub("Pay before tax lets the advisor include retirement savings that come out of pay before the bank sees it.")
            Group {
                LabeledContent("Yearly pay before tax") { MoneyField(title: "", value: f("gross_annual_income")).textFieldStyle(.roundedBorder).frame(maxWidth: 160) }
                LabeledContent("Retirement contribution (% of pay)") { MoneyField(title: "", value: f("retirement_contribution_percent")).textFieldStyle(.roundedBorder).frame(maxWidth: 160) }
                TextField("Employer match, e.g. 50% of the first 6%, or none", text: f("employer_match")).textFieldStyle(.roundedBorder)
                TextField("HSA or FSA, e.g. HSA through work, or none", text: f("hsa_or_fsa")).textFieldStyle(.roundedBorder)
            }.font(.callout).disabled(!edit)
            Text("Retirement").font(.callout.weight(.semibold))
            Sub("For the retirement projection on Goals. Savings in retirement accounts that aren't linked here are added to the ones that are.")
            Group {
                LabeledContent("Year of birth") { TextField("", text: f("birth_year")).textFieldStyle(.roundedBorder).frame(maxWidth: 160) }
                LabeledContent("Age to retire") { TextField("", text: f("retirement_age")).textFieldStyle(.roundedBorder).frame(maxWidth: 160) }
                LabeledContent("Retirement savings not linked here") { MoneyField(title: "", value: f("retirement_savings_other")).textFieldStyle(.roundedBorder).frame(maxWidth: 160) }
            }.font(.callout).disabled(!edit)
            LinesField(title: "Retirement accounts", help: "Including ones that aren't linked here.", text: f("retirement_accounts"), placeholder: "e.g. Roth IRA at a brokerage", editable: edit)
            LinesField(title: "Employers that pay back work expenses", help: "Their repayments, and payments to the work cards below, are left out of spending and income.", text: f("employers"), placeholder: "e.g. EXAMPLE CORP", editable: edit)
            LinesField(title: "Work cards", help: "Cards used only for work expenses that are paid back.", text: f("work_card_issuers"), placeholder: "e.g. AMEX", editable: edit)
            if edit {
                AsyncButton {
                    await saving("/api/household/person", ["name": .string(name), "profile": strings(profiles[name] ?? [:])]) { pNote[name] = $0 }
                } label: { Text("Save") }.buttonStyle(.borderedProminent).tint(Theme.accent)
            }
            SaveNote(note: pNote[name])
        }
    }

    static func loanSpecs(_ v: JSON) -> [FieldSpec] {
        [FieldSpec(key: "name", label: "Name", placeholder: "e.g. Car loan"),
         FieldSpec(key: "type", label: "Kind", kind: .options(v["loan_types"].array.map { ($0.str, $0.str.prefix(1).uppercased() + $0.str.dropFirst()) }), fallback: "other"),
         FieldSpec(key: "match", label: "Payee in your transactions", placeholder: "e.g. EXAMPLE AUTO FINANCE"),
         FieldSpec(key: "account_mask", label: "Linked account's last digits", placeholder: "If the bank is linked"),
         FieldSpec(key: "balance", label: "What you owe now", kind: .number),
         FieldSpec(key: "apr", label: "Interest rate (%)", kind: .number),
         FieldSpec(key: "escrow", label: "Escrow per payment", kind: .number),
         FieldSpec(key: "promo_ends", label: "Low-rate offer ends", kind: .date)]
    }

    @ViewBuilder private func loansPart() -> some View {
        Card(title: "Loans") {
            Sub("Loans your bank doesn't fully describe. Each one gets a payoff date, a “what if we paid extra” table and a place in your net worth on Net worth and debt, and you can track paying it off as a goal. The monthly payment is worked out from your transactions.")
            ForEach(v["loans"].array, id: \.self) { l in
                Text(l["name"].str + ": " + (l["goal"].truthy ? "pay-off goal \(l["goal"].str)" : "no pay-off goal yet (add one on Goals)")).font(.caption).foregroundStyle(Theme.muted)
            }
            BlockList(specs: Self.loanSpecs(v), rows: $loans, removeLabel: "Remove loan", addLabel: "Add a loan", editable: canEdit)
            if canEdit {
                AsyncButton { await saving("/api/household/loans", ["loans": .array(loans.map(strings))]) { loansNote = $0 } } label: { Text("Save loans") }
                    .buttonStyle(.borderedProminent).tint(Theme.accent)
            }
            SaveNote(note: loansNote)
        }
    }

    @ViewBuilder private func advicePart() -> some View {
        Card(title: "Advice we've already handled") {
            Sub("Decisions on past advice, so it isn't repeated. Ask adds to it when you press “Log it”, and you can add or remove entries here.")
            let list = v["advice"].array
            if list.isEmpty { Sub("Nothing logged yet.") }
            ForEach(list, id: \.self) { e in
                HStack(alignment: .top) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text([dayLabel(e["logged_on"].str), e["decision"].str, e["who"].str].filter { !$0.isEmpty }.joined(separator: " · ")).font(.caption).foregroundStyle(Theme.muted)
                        Text(e["recommendation"].str).font(.callout)
                        if e["note"].truthy { Text(e["note"].str).font(.caption).foregroundStyle(Theme.muted) }
                    }
                    Spacer()
                    if canEdit {
                        AsyncButton { await saving("/api/household/advice/delete", ["id": e["id"]]) { aNote = $0 } } label: { Text("Remove") }.buttonStyle(.bordered)
                            .accessibilityLabel("Remove: " + e["recommendation"].str)
                    }
                }
                Divider()
            }
            if canEdit {
                Picker("Decision", selection: $decision) { ForEach(v["decisions"].array.map(\.str), id: \.self) { Text($0.prefix(1).uppercased() + $0.dropFirst()).tag($0) } }.fixedSize()
                TextField("The advice", text: $rec).textFieldStyle(.roundedBorder)
                TextField("Note (optional)", text: $adviceNote).textFieldStyle(.roundedBorder)
                AsyncButton {
                    await saving("/api/household/advice", ["decision": .string(decision), "recommendation": .string(rec), "note": .string(adviceNote)]) { n in
                        aNote = n.1 ? ("Added.", true) : n
                        if n.1 { rec = ""; adviceNote = "" }
                    }
                } label: { Text("Add") }.buttonStyle(.bordered).disabled(rec.isEmpty)
            }
            SaveNote(note: aNote)
        }
    }

    @ViewBuilder private func rulesPart() -> some View {
        let cats = v["categories"].array.map(\.str)
        let catSpec = FieldSpec(key: "group", label: "Category", kind: .options([("", "Choose…")] + cats.map { ($0, $0) }))
        Card(title: "How we count things") {
            Sub("Facts that decide how transactions are counted. Names are matched against the transaction's description, in any capitals. Each person's employers and work cards are on their profile.")
            LinesField(title: "Loan payees", help: "Payees the bank calls transfers that are really loan payments. One per line.", text: $payees, editable: canEdit)
            LinesField(title: "Payment apps", help: "Apps where money you receive is someone paying you back. One per line.", text: $p2p, editable: canEdit)
            Text("Merchants in the wrong category").font(.callout.weight(.semibold))
            Sub("Every transaction from that merchant goes to the category you choose.")
            BlockList(specs: [FieldSpec(key: "merchant", label: "Merchant", placeholder: "e.g. SOME TRAVEL SITE"), catSpec], rows: $groups, addLabel: "Add a merchant", editable: canEdit)
            Text("Shared bills paid back").font(.callout.weight(.semibold))
            Sub("Money others pay you back for a shared bill, always the same amounts. It is taken off that bill's category.")
            BlockList(specs: [FieldSpec(key: "label", label: "Name", placeholder: "e.g. Streaming plan share"), catSpec,
                              FieldSpec(key: "amounts", label: "Amounts, separated by commas", placeholder: "e.g. 70, 180")], rows: $shares, addLabel: "Add a shared bill", editable: canEdit)
            Text("Rewards cards").font(.callout.weight(.semibold))
            Sub("To estimate what a card earned last year against its fee. Bonus categories: the category code from Transactions, the percent back and, if there is one, the yearly cap, separated by semicolons.")
            BlockList(specs: [FieldSpec(key: "name", label: "Card name"), FieldSpec(key: "account", label: "Part of the account's name"),
                              FieldSpec(key: "annual_fee", label: "Annual fee", kind: .number), FieldSpec(key: "base_rate", label: "Percent back on everything else", kind: .number),
                              FieldSpec(key: "category", label: "Bonus categories", placeholder: "e.g. FOOD_AND_DRINK_GROCERIES 6 6000; TRANSPORTATION_GAS 3")],
                      rows: $cards, removeLabel: "Remove card", addLabel: "Add a card", editable: canEdit)
            if canEdit {
                AsyncButton {
                    await saving("/api/household/rules", ["rules": [
                        "loan_payees": .string(payees), "p2p_apps": .string(p2p), "merchant_groups": .array(groups.map(strings)),
                        "shared_bill_share": .array(shares.map(strings)), "card_rewards": .array(cards.map(strings)),
                        "legacy_apple_owner": .string(v["rules"]["legacy_apple_owner"].str)]]) { rNote = $0 }
                } label: { Text("Save rules") }.buttonStyle(.borderedProminent).tint(Theme.accent)
            }
            SaveNote(note: rNote)
        }
    }
}

// MARK: People (owners, with the app's own sign-in)

struct PeopleView: View {
    @Environment(AppModel.self) private var model
    @State private var v: JSON = .null
    @State private var email = ""
    @State private var name = ""
    @State private var role = "member"
    @State private var link: String?
    @State private var note: (String, Bool)?
    @State private var confirmRemove: JSON?
    static let roles = [("owner", "Owner"), ("member", "Member"), ("viewer", "Viewer")]

    var body: some View {
        Group {
            Card(title: "Who can sign in") {
                Sub("Owners can do everything, including this page. Members can see and change the money. Viewers can only look.")
                ForEach(v["users"].array, id: \.self) { u in
                    HStack {
                        MerchantBadge(name: u["name"].str.isEmpty ? u["email"].str : u["name"].str)
                        VStack(alignment: .leading, spacing: 1) {
                            Text(u["name"].str).font(.callout.weight(.semibold))
                            Text(u["email"].str + (u["locked"].truthy ? " (locked for a few minutes)" : "")).font(.caption).foregroundStyle(Theme.muted)
                        }
                        Spacer()
                        Picker("Role of \(u["name"].str)", selection: Binding(get: { u["role"].str }, set: { r in Task { await call("/api/users/role", ["id": u["id"], "role": .string(r)]) } })) {
                            ForEach(Self.roles, id: \.0) { Text($0.1).tag($0.0) }
                        }.labelsHidden().fixedSize().disabled(!model.canEdit)
                        if u["email"].str == v["me"].str { Text("You").font(.caption).foregroundStyle(Theme.muted) }
                        else if model.canEdit { Button("Remove") { confirmRemove = u }.buttonStyle(.bordered) }
                    }
                    Divider()
                }
                ForEach(v["pending"].array, id: \.self) { p in Sub("Waiting for \(p["email"].str) (\(p["role"].str)) to accept their invitation.") }
            }
            if model.canEdit {
                Card(title: "Invite someone") {
                    TextField("Email", text: $email).textFieldStyle(.roundedBorder)
                        #if os(iOS)
                        .keyboardType(.emailAddress).textInputAutocapitalization(.never)
                        #endif
                    TextField("Name", text: $name).textFieldStyle(.roundedBorder)
                    Picker("Role", selection: $role) { ForEach(Self.roles, id: \.0) { Text($0.1).tag($0.0) } }.fixedSize()
                    AsyncButton {
                        do {
                            let r = try await model.change("/api/users/invite", ["email": .string(email), "name": .string(name), "role": .string(role)], refresh: false)
                            v = r["view"]; link = r["link"].str; note = ("Link made.", true); email = ""; name = ""
                        } catch { note = (message(error), false) }
                    } label: { Text("Make an invitation link") }.buttonStyle(.borderedProminent).tint(Theme.accent).disabled(email.isEmpty)
                    if let link {
                        Sub("Send this link. It works once and is shown only now.")
                        Text(link).font(.callout.monospaced()).textSelection(.enabled)
                        ShareLink(item: link) { Label("Share the link", systemImage: "square.and.arrow.up") }
                    }
                    SaveNote(note: note)
                }
            }
        }
        .task { await call(nil, nil) }
        .confirmationDialog("Remove \(confirmRemove?["name"].str ?? "")?", isPresented: Binding(get: { confirmRemove != nil }, set: { if !$0 { confirmRemove = nil } }), titleVisibility: .visible) {
            Button("Remove", role: .destructive) { if let u = confirmRemove { Task { await call("/api/users/delete", ["id": u["id"]]) } } }
        } message: { Text("They are signed out everywhere and can't sign in again unless invited.") }
    }

    private func call(_ path: String?, _ body: JSON?) async {
        do {
            if let path { v = try await model.change(path, body ?? [:], refresh: false) } else { v = try await model.get("/api/users") }
        }
        catch { note = (message(error), false) }
    }
}

// MARK: Help

struct HelpView: View {
    @Environment(AppModel.self) private var model
    @State private var sections: [JSON] = []
    @State private var search = ""
    @State private var open: Set<String> = []
    @State private var error: String?

    var body: some View {
        Page(title: "Help") {
            TextField("Search help", text: $search).textFieldStyle(.roundedBorder)
            ErrorLine(text: error)
            let shown = search.isEmpty ? sections : sections.filter { ($0["title"].str + " " + $0["markdown"].str).localizedCaseInsensitiveContains(search) }
            if sections.isEmpty && error == nil { ProgressView() }
            ForEach(shown, id: \.self) { s in
                let id = s["id"].str
                DisclosureGroup(isExpanded: Binding(get: { open.contains(id) || !search.isEmpty }, set: { if $0 { open.insert(id) } else { open.remove(id) } })) {
                    MarkdownView(text: s["markdown"].str).padding(.top, 6)
                } label: { Text(s["title"].str).font(.headline) }
                .tint(Theme.accentInk)
                .padding(14).cardBackground()
            }
        }
        .task {
            do { sections = try await model.get("/api/help")["sections"].array }
            catch { self.error = "Couldn't load help. An older server may not offer it to the app yet: " + message(error) }
        }
    }
}
