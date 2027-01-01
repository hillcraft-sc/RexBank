import SwiftUI
import RexBankKit

// The web's Subscriptions page: a list kept by hand, checked against the bank's charges.

struct SubscriptionsView: View {
    enum Part: String, CaseIterable { case list = "Your list", edit = "Add or change" }

    @Environment(AppModel.self) private var model
    @State private var part: Part = .list
    @State private var view: JSON = .null
    @State private var loadError: String?
    @State private var note: (String, Bool)?

    // The form. `editing` is the id being changed, nil for a new entry.
    @State private var editing: Int?
    @State private var name = ""
    @State private var category = ""
    @State private var amount = ""
    @State private var cadence = "monthly"
    @State private var boughtFrom = ""
    @State private var email = ""
    @State private var started: Date?
    @State private var renews: Date?
    @State private var ends: Date?
    @State private var reviewMonths = 6
    @State private var match = ""
    @State private var link = ""
    @State private var what = ""
    @State private var notes = ""
    @State private var autoRenews = true

    private static let cadences = [("weekly", "every week"), ("monthly", "every month"), ("quarterly", "every 3 months"), ("yearly", "every year")]
    private static let reviews = [(1, "every month"), (3, "every 3 months"), (6, "every 6 months"), (12, "every year")]

    var body: some View {
        Page(title: "Subscriptions") {
            PillPicker(options: Part.allCases.map { ($0, $0.rawValue) }, selection: $part)
            LookOnlyNote()
            ErrorLine(text: loadError)
            switch part {
            case .list: list()
            case .edit: form()
            }
        }
        .task { await load() }
    }

    private func load() async {
        do { view = try await model.get("/api/subscriptions"); loadError = nil }
        catch { loadError = "Couldn't load: " + message(error) + ". An older server may not have Subscriptions yet." }
    }

    private func adopt(_ v: JSON) { view = v }

    private func cadenceText(_ c: String) -> String { Self.cadences.first { $0.0 == c }?.1 ?? c }

    // MARK: The list

    @ViewBuilder private func list() -> some View {
        Sub("Everything you pay for on a schedule: streaming, a phone plan, lawn care, a gym. You keep the list; your bank data is used to check it, so you can see what is still charging, what changed price, and what you cancelled that still bills you.")
        if !view.isNull {
            let all = view["entries"].array
            let live = all.filter { $0["status"].str != "cancelled" }
            let ended = all.filter { $0["status"].str == "cancelled" }
            Card(title: "") {
                HStack(alignment: .top, spacing: 28) {
                    total("Active", "\(view["totals"]["active"].int ?? 0)")
                    total("Per month", model.money.exact(view["totals"]["per_month"].num))
                    total("Per year", model.money.exact(view["totals"]["per_year"].num))
                }
                Sub("Totals count active entries that have an amount. Paused and ended ones are left out.")
            }
            Card(title: "") {
                if live.isEmpty {
                    Sub(model.canEdit ? "Nothing here yet. Add the first one under “Add or change”, or add one of the charges found in your bank data below." : "Nothing here yet.")
                }
                ForEach(live, id: \.self) { e in entry(e); Divider() }
                SaveNote(note: note)
            }
            if !ended.isEmpty {
                Card(title: "") {
                    DisclosureGroup("Ended (\(ended.count))") {
                        ForEach(ended, id: \.self) { e in entry(e); Divider() }
                    }.tint(Theme.accentInk)
                }
            }
            let found = view["missing"].array
            if !found.isEmpty {
                Card(title: "Found in your bank data") {
                    Sub("These repeat in your bank data and have no entry yet. Add the ones that are subscriptions; nothing is added for you.")
                    ForEach(found, id: \.self) { m in
                        HStack {
                            VStack(alignment: .leading, spacing: 2) {
                                Text(m["name"].str).font(.callout.weight(.semibold))
                                Text("About \(model.money.exact(m["amount"].num)) \(cadenceText(m["cadence"].str)), last on \(dayLabel(m["last_charge"].str))")
                                    .font(.caption).foregroundStyle(Theme.muted)
                            }
                            Spacer()
                            if model.canEdit {
                                Button("Add to my list") { prefill(m); part = .edit }.buttonStyle(.bordered)
                            }
                        }
                        Divider()
                    }
                }
            }
        } else if loadError == nil {
            ProgressView().frame(maxWidth: .infinity).padding(30)
        }
    }

    private func total(_ title: String, _ value: String) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(value).font(.title2.weight(.bold)).monospacedDigit()
            Text(title).font(.caption).foregroundStyle(Theme.muted)
        }
    }

    @ViewBuilder private func entry(_ e: JSON) -> some View {
        let status = e["status"].str
        VStack(alignment: .leading, spacing: 6) {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                Text(e["name"].str).font(.headline)
                if let c = e["category"].string, !c.isEmpty { Pill(text: c) }
                if status == "paused" { Pill(text: "Paused") }
                if e["review_due"].truthy { Pill(text: "Time to review") }
                Spacer()
                if let a = e["amount"].double { Text("\(model.money.exact(a)) \(cadenceText(e["cadence"].str))").font(.callout.weight(.semibold)) }
            }
            var bits: [String] = []
            let _ = {
                if let d = e["description"].string, !d.isEmpty { bits.append(d) }
                if let f = e["purchased_from"].string, !f.isEmpty { bits.append("Bought from " + f) }
                if let m = e["email_used"].string, !m.isEmpty { bits.append("Email " + m) }
                if let s = e["started_on"].string, !s.isEmpty { bits.append("Since " + dayLabel(s)) }
                if let r = e["renews_on"].string, !r.isEmpty, status == "active" {
                    bits.append((e["auto_renews"].truthy ? "Renews " : "Renews, if you renew it, ") + dayLabel(r))
                }
                if let n = e["ends_on"].string, !n.isEmpty { bits.append((status == "cancelled" ? "Ended " : "Ends ") + dayLabel(n)) }
            }()
            if !bits.isEmpty { Text(bits.joined(separator: " · ")).font(.callout).foregroundStyle(Theme.text2).fixedSize(horizontal: false, vertical: true) }
            if let n = e["notes"].string, !n.isEmpty { Text(n).font(.callout).foregroundStyle(Theme.text2).fixedSize(horizontal: false, vertical: true) }
            bankLine(e)
            if status == "active" {
                let last = e["last_reviewed_on"].string.flatMap { $0.isEmpty ? nil : $0 }
                Text((last.map { "Last reviewed \(dayLabel($0)). " } ?? "Not reviewed yet. ") + "Next review \(dayLabel(e["next_review"].str)).")
                    .font(.caption).foregroundStyle(Theme.muted)
            }
            actions(e, status)
        }
        .padding(.vertical, 2)
    }

    /// What the bank says about one entry, in the web page's words.
    @ViewBuilder private func bankLine(_ e: JSON) -> some View {
        let state = e["state"].str
        VStack(alignment: .leading, spacing: 4) {
            switch state {
            case "seen":
                HStack { Pill(text: "Seen in your bank", tone: .good); Text("Last charge \(dayLabel(e["last_charge"].str)), \(model.money.exact(e["last_amount"].num)).").font(.callout) }
            case "not_seen":
                HStack { Pill(text: "Not seen lately", tone: .bad); Text("Last charge \(dayLabel(e["last_charge"].str)). Still using it, or did it stop?").font(.callout) }
            case "still_charging":
                HStack { Pill(text: "Cancelled, but still charging", tone: .bad)
                    Text("\(model.money.exact(e["last_amount"].num)) on \(dayLabel(e["last_charge"].str)). Check with \(e["purchased_from"].string.flatMap { $0.isEmpty ? nil : $0 } ?? "the company").").font(.callout) }
            case "unknown" where e["status"].str == "active":
                HStack { Pill(text: "Not in your bank data"); Text("No matching charge found. Paid in cash, from an account that isn't linked, or the name differs: set the statement text under Add or change.").font(.callout) }
            default: EmptyView()
            }
            if let change = e["price_change"].double, state != "still_charging" {
                Pill(text: (change > 0 ? "Up " : "Down ") + model.money.exact(abs(change)), tone: .bad)
            }
        }
        .fixedSize(horizontal: false, vertical: true)
    }

    @ViewBuilder private func actions(_ e: JSON, _ status: String) -> some View {
        let id = e["id"]
        HStack(spacing: 8) {
            if let u = e["url"].string, let url = URL(string: u), !u.isEmpty { Link("Manage or cancel", destination: url).buttonStyle(.bordered) }
            if model.canEdit {
                if status == "active" {
                    AsyncButton { await post("/api/subscriptions/reviewed", ["id": id]) } label: { Text("Still using it") }
                        .buttonStyle(.borderedProminent).tint(e["review_due"].truthy ? Theme.accent : Theme.muted)
                    AsyncButton { await post("/api/subscriptions/status", ["id": id, "status": "cancelled"]) } label: { Text("I cancelled it") }.buttonStyle(.bordered)
                    AsyncButton { await post("/api/subscriptions/status", ["id": id, "status": "paused"]) } label: { Text("Pause") }.buttonStyle(.bordered)
                }
                if status == "paused" {
                    AsyncButton { await post("/api/subscriptions/status", ["id": id, "status": "active"]) } label: { Text("Resume") }.buttonStyle(.bordered)
                }
                Button("Edit") { fill(e); part = .edit }.buttonStyle(.bordered)
            }
        }
        .font(.callout)
    }

    private func post(_ path: String, _ body: JSON) async {
        do { adopt(try await model.change(path, body, refresh: false)); note = nil }
        catch { note = (message(error), false) }
    }

    // MARK: The form

    @ViewBuilder private func form() -> some View {
        if !model.canEdit {
            Sub("This device can look but not change anything.")
        } else {
            Card(title: editing == nil ? "Add a subscription" : "Change a subscription") {
                TextField("Name, for example Streaming plan or Lawn care", text: $name).textFieldStyle(.roundedBorder)
                TextField("Kind (optional), for example Streaming, Home, Phone", text: $category).textFieldStyle(.roundedBorder)
                HStack {
                    MoneyField(title: "Amount each time", value: $amount).textFieldStyle(.roundedBorder)
                    Picker("How often it bills", selection: $cadence) { ForEach(Self.cadences, id: \.0) { Text($0.1).tag($0.0) } }.fixedSize()
                }
                TextField("Bought from: Apple, Google, a carrier, the company itself", text: $boughtFrom).textFieldStyle(.roundedBorder)
                TextField("Email used", text: $email).textFieldStyle(.roundedBorder)
                    #if os(iOS)
                    .keyboardType(.emailAddress).textInputAutocapitalization(.never).autocorrectionDisabled()
                    #endif
                optionalDate("Started", $started)
                optionalDate("Renews on", $renews)
                optionalDate("Ends on", $ends)
                Picker("Ask me whether I still need it", selection: $reviewMonths) { ForEach(Self.reviews, id: \.0) { Text($0.1).tag($0.0) } }
                TextField("Text on the bank statement (optional, defaults to the name)", text: $match).textFieldStyle(.roundedBorder)
                TextField("Manage or cancel link (optional), https://", text: $link).textFieldStyle(.roundedBorder)
                    #if os(iOS)
                    .keyboardType(.URL).textInputAutocapitalization(.never)
                    #endif
                TextField("What it is for", text: $what).textFieldStyle(.roundedBorder)
                TextField("Notes", text: $notes, axis: .vertical).lineLimit(2...6).textFieldStyle(.roundedBorder)
                Toggle("It renews by itself", isOn: $autoRenews)
                HStack {
                    AsyncButton { await save() } label: { Text("Save") }.buttonStyle(.borderedProminent).tint(Theme.accent).disabled(name.trimmingCharacters(in: .whitespaces).isEmpty)
                    Button("Clear the form") { clear() }.buttonStyle(.bordered)
                }
                SaveNote(note: note)
            }
        }
    }

    /// A date that can be left empty: a switch turns it on.
    private func optionalDate(_ title: String, _ date: Binding<Date?>) -> some View {
        HStack {
            Toggle(title, isOn: Binding(get: { date.wrappedValue != nil }, set: { date.wrappedValue = $0 ? (date.wrappedValue ?? .now) : nil })).fixedSize()
            if date.wrappedValue != nil {
                DatePicker(title, selection: Binding(get: { date.wrappedValue ?? .now }, set: { date.wrappedValue = $0 }), displayedComponents: .date).labelsHidden()
            }
        }
    }

    private static let iso: DateFormatter = {
        let f = DateFormatter(); f.calendar = Calendar(identifier: .gregorian); f.locale = Locale(identifier: "en_US_POSIX")
        f.dateFormat = "yyyy-MM-dd"; return f
    }()
    private func isoString(_ d: Date?) -> JSON { d.map { .string(Self.iso.string(from: $0)) } ?? .string("") }
    private func parsed(_ s: String?) -> Date? { s.flatMap { $0.isEmpty ? nil : Self.iso.date(from: $0) } }

    private func clear() {
        editing = nil; name = ""; category = ""; amount = ""; cadence = "monthly"; boughtFrom = ""; email = ""
        started = nil; renews = nil; ends = nil; reviewMonths = 6; match = ""; link = ""; what = ""; notes = ""; autoRenews = true
        note = nil
    }

    private func fill(_ e: JSON) {
        clear()
        editing = e["id"].int
        name = e["name"].str; category = e["category"].str; amount = formatPlain(e["amount"].double)
        cadence = e["cadence"].string ?? "monthly"; boughtFrom = e["purchased_from"].str; email = e["email_used"].str
        started = parsed(e["started_on"].string); renews = parsed(e["renews_on"].string); ends = parsed(e["ends_on"].string)
        reviewMonths = e["review_months"].int ?? 6; match = e["match"].str; link = e["url"].str
        what = e["description"].str; notes = e["notes"].str; autoRenews = e["auto_renews"].truthy
    }

    /// A charge found in the bank, ready to add.
    private func prefill(_ m: JSON) {
        clear()
        name = m["name"].str; amount = formatPlain(m["amount"].double); cadence = m["cadence"].string ?? "monthly"
        started = parsed(m["started_on"].string); match = m["name"].str
    }

    private func save() async {
        var body: JSON = [
            "name": .string(name), "category": .string(category), "amount": .string(amount), "cadence": .string(cadence),
            "purchased_from": .string(boughtFrom), "email_used": .string(email),
            "started_on": isoString(started), "renews_on": isoString(renews), "ends_on": isoString(ends),
            "review_months": .number(Double(reviewMonths)), "match": .string(match), "url": .string(link),
            "description": .string(what), "notes": .string(notes), "auto_renews": .bool(autoRenews),
        ]
        if let editing { body["id"] = .number(Double(editing)) }
        do {
            let wasEditing = editing != nil
            adopt(try await model.change("/api/subscriptions/save", body, refresh: false))
            clear(); note = (wasEditing ? "Saved." : "Added.", true); part = .list
        } catch { note = (message(error), false) }
    }
}
