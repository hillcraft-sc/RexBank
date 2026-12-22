import Charts
import SwiftUI
import RexBankKit

// The Plan group, as the web dashboard's Month plan (Kakeibo), Goals and Quarterly review tabs.

private let bucketWhy = ["Needs": "What you must pay for.", "Wants": "What you'd like but could do without.",
                         "Culture": "Books, music, films, learning, hobbies.", "Extra": "The unexpected: repairs, fees, one-offs."]

private func monthName(_ m: String) -> String {
    guard let d = Dates.parse(m + "-15") else { return m }
    return d.formatted(.dateTime.month(.wide).year())
}

private func stateColor(_ s: String) -> Color {
    switch s { case "over": Theme.critical; case "pace", "near": Theme.warning; default: Theme.accent }
}

/// A progress bar with a marker for how far through the month we are, as the web page's budget bars.
struct PlanBar: View {
    let fraction: Double
    var color: Color = Theme.accent
    var today: Double? = nil
    var body: some View {
        GeometryReader { g in
            ZStack(alignment: .leading) {
                Capsule().fill(Theme.grid)
                Capsule().fill(color).frame(width: max(0, min(1, fraction)) * g.size.width)
                if let today { Rectangle().fill(Color.primary.opacity(0.6)).frame(width: 2).offset(x: min(1, max(0, today)) * g.size.width - 1) }
            }
        }
        .frame(height: 10)
        .accessibilityElement().accessibilityLabel("\(Int((fraction * 100).rounded())) percent")
    }
}

// MARK: Month plan

struct MonthPlanView: View {
    enum Part: String, CaseIterable { case plan = "Plan", yearly = "Yearly bills", month = "This month", limits = "Category limits", reflect = "Reflect", categories = "Categories" }
    @Environment(AppModel.self) private var model
    @State private var part: Part = .plan
    @State private var month: String?
    @State private var K: JSON = .null
    @State private var error: String?

    var body: some View {
        Page(title: "Month plan", subtitle: "Kakeibo: plan the month, watch it, look back.") {
            PillPicker(options: Part.allCases.map { ($0, $0.rawValue) }, selection: $part)
            if K.isNull { if let error { ErrorLine(text: error) } else { ProgressView().frame(maxWidth: .infinity) } }
            else {
                let nowMonth = String(K["today"].str.prefix(7))
                HStack {
                    Button { Task { await load(Dates.addMonths(K["month"].str, -1)) } } label: { Image(systemName: "chevron.left") }.accessibilityLabel("Previous month")
                    Text(monthName(K["month"].str)).font(.headline)
                    Button { Task { await load(Dates.addMonths(K["month"].str, 1)) } } label: { Image(systemName: "chevron.right") }
                        .disabled(K["month"].str >= Dates.addMonths(nowMonth, 1)).accessibilityLabel("Next month")
                    Spacer()
                }.buttonStyle(.bordered)
                switch part {
                case .plan:
                    PlanForm(K: K) { await load(nil) }
                    RaiseCard(K: K) { await load(nil) }
                case .yearly: YearlyBillsCard(K: K) { await load(nil) }
                case .month: buckets
                case .limits: CategoryLimitsCard()
                case .reflect: reflect
                case .categories: mapping
                }
                ErrorLine(text: error)
            }
        }
        .task { await load(nil) }
    }

    private func load(_ m: String?) async {
        if let m { month = m }
        do { K = try await model.get("/api/kakeibo", query: month.map { ["month": $0] } ?? [:]); error = nil }
        catch { self.error = message(error) }
    }

    @ViewBuilder private var buckets: some View {
        let m = model.money
        let todayFrac: Double? = K["current"].truthy ? Double(Int(K["today"].str.suffix(2)) ?? 1) / Double(Dates.daysInMonth(K["month"].str)) : nil
        Card(title: "Where it went") {
            ForEach(K["buckets"].array, id: \.self) { b in
                VStack(alignment: .leading, spacing: 6) {
                    Text(b["bucket"].str).font(.headline)
                    Text(bucketWhy[b["bucket"].str] ?? "").font(.caption).foregroundStyle(Theme.muted)
                    if b["target"].truthy {
                        PlanBar(fraction: (b["pct"].double ?? 0) / 100, color: stateColor(b["state"].string ?? "ok"), today: todayFrac)
                    }
                    HStack(alignment: .firstTextBaseline) {
                        Text(m.whole(b["spent"].num)).bold().monospacedDigit()
                        Text(b["target"].truthy ? "of \(m.whole(b["target"].num))" + (b["left"].num < 0 ? " · \(m.whole(-b["left"].num)) over" : " · \(m.whole(b["left"].num)) left")
                             : "spent · no target in this month's plan").font(.callout).foregroundStyle(Theme.muted)
                    }
                    let weeks = K["weeks"].array
                    Text(weeks.indices.map { i in
                        let w = weeks[i]
                        return "\(Dates.short(w["start"].str))\(w["start"] == w["end"] ? "" : "–" + (Dates.short(w["end"].str).split(separator: " ").last.map(String.init) ?? "")): \(m.whole(b["weekly"][i].num))"
                    }.joined(separator: "  ·  ")).font(.caption).foregroundStyle(Theme.muted)
                    let groups = b["groups"].array
                    if !groups.isEmpty { Text("Mostly: " + groups.prefix(4).map { "\($0["group"].str) \(m.whole($0["spent"].num))" }.joined(separator: ", ")).font(.caption).foregroundStyle(Theme.muted) }
                    let limits = b["limits"].array
                    if !limits.isEmpty {
                        Text("Category limits: " + limits.map { "\($0["category"].str) \(m.whole($0["spent"].num)) of \(m.whole($0["limit"].num))" }.joined(separator: ", ")).font(.caption).foregroundStyle(Theme.muted)
                        if b["target"].truthy && b["limits_total"].num > b["target"].num {
                            Text("The category limits in \(b["bucket"].str) add up to \(m.whole(b["limits_total"].num)), more than the \(m.whole(b["target"].num)) planned for it. Lower a limit or raise the plan.")
                                .font(.caption).foregroundStyle(Theme.critical)
                        }
                    }
                }
                Divider()
            }
        }
    }

    @ViewBuilder private var reflect: some View {
        let R = K["reflections"]
        let weeks = R["weeks"].array
        let lastDue = weeks.last { $0["due"].truthy && !$0["saved"].truthy }
        Card(title: "Look back and ask yourself") {
            Sub("The numbers are filled in from your accounts. The last question is yours.")
            ReflectBox(R: R, block: R["month"], label: "Month: \(monthName(K["month"].str))", open: R["month"]["due"].truthy && !R["month"]["saved"].truthy) { await load(nil) }
            ForEach(weeks.reversed(), id: \.self) { w in
                ReflectBox(R: R, block: w, label: "Week of \(Dates.short(w["start"].str)) – \(Dates.short(w["end"].str))", open: w == lastDue) { await load(nil) }
            }
        }
    }

    @ViewBuilder private var mapping: some View {
        Card(title: "Which bucket does each category belong to?") {
            Sub("Sensible starting choices are filled in. Move a category if it fits another bucket for your household, or leave it out of the plan.")
            let map = K["map"].object
            ForEach(map.keys.sorted { $0.localizedCaseInsensitiveCompare($1) == .orderedAscending }, id: \.self) { g in
                HStack {
                    Text(g)
                    Spacer()
                    Picker(g, selection: Binding(get: { map[g]?.str ?? "skip" }, set: { v in
                        Task { do { try await model.change("/api/kakeibo/map", ["group": .string(g), "bucket": .string(v)], refresh: false); await load(nil) } catch { self.error = message(error) } }
                    })) {
                        ForEach(K["buckets_list"].array.map(\.str), id: \.self) { Text($0).tag($0) }
                        Text("Leave out").tag("skip")
                    }.labelsHidden().fixedSize().disabled(!model.canEdit)
                }
            }
        }
    }
}

/// Save more when pay rises (raises.py on the server): decide now what share of a future raise goes to savings.
struct RaiseCard: View {
    static let names = [0: "Nothing set", 25: "A quarter", 50: "Half", 75: "Three quarters", 100: "All of it"]
    @Environment(AppModel.self) private var model
    let K: JSON
    var reload: () async -> Void
    @State private var error: String?

    var body: some View {
        let m = model.money
        let R = K["raises"]
        let share = R["share"].int ?? 0
        Card(title: "When pay goes up") {
            Sub("Decide now how much of a future raise to save, before it turns into everyday spending. When a regular paycheck goes up, the app shows it here and adds that share to Save first when you say so.")
            if model.canEdit {
                Picker("Save this much of a raise", selection: Binding(get: { share }, set: { v in
                    Task { await post("/api/kakeibo/raise-rule", ["share": .number(Double(v))]) }
                })) {
                    ForEach(R["shares"].array.compactMap(\.int), id: \.self) { v in Text(v == 0 ? Self.names[v]! : "\(Self.names[v] ?? "") (\(v)%)").tag(v) }
                }
            } else {
                Sub(share > 0 ? "Save \(share)% of a raise." : "No share chosen yet.")
            }
            ForEach(R["pending"].array, id: \.self) { r in
                VStack(alignment: .leading, spacing: 6) {
                    Text("Pay from \(r["name"].str) went up about \(m.whole(r["per_month"].num)) a month").font(.callout.weight(.semibold))
                    Text("Paychecks went from about \(m.whole(r["old"].num)) to \(m.whole(r["new"].num)) on \(Dates.short(r["since"].str))."
                         + (r["save"].double.map { " Your choice: save \(share)%, so \(m.whole($0)) more a month." } ?? " Choose a share above to save part of it."))
                        .font(.caption).foregroundStyle(Theme.muted)
                    if model.canEdit {
                        HStack {
                            if let save = r["save"].double, save > 0, !K["plan"].isNull {
                                AsyncButton { await post("/api/kakeibo/raise", ["id": r["id"], "month": K["month"], "add": .bool(true)]) } label: {
                                    Text("Add \(m.whole(save)) to Save first")
                                }.buttonStyle(.borderedProminent).tint(Theme.accent)
                            }
                            AsyncButton { await post("/api/kakeibo/raise", ["id": r["id"], "month": K["month"], "add": .bool(false)]) } label: { Text("Not now") }
                                .buttonStyle(.bordered)
                        }
                    }
                }
                .padding(10).background(Theme.surface2, in: RoundedRectangle(cornerRadius: 10))
            }
            ErrorLine(text: error)
        }
    }

    private func post(_ path: String, _ body: JSON) async {
        do { try await model.change(path, body, refresh: false); await reload(); error = nil }
        catch { self.error = message(error) }
    }
}

/// Yearly and other non-monthly bills (yearly.py on the server): each gets a monthly share, the shares are the plan's
/// "Yearly bills" line, and a bill's charge comes out of that line, not a bucket, the month it's paid.
struct YearlyBillsCard: View {
    static let every: [(Int, String)] = [(3, "every 3 months"), (6, "twice a year"), (12, "once a year"), (24, "every 2 years")]
    @Environment(AppModel.self) private var model
    let K: JSON
    var reload: () async -> Void
    @State private var editing: Int?
    @State private var name = ""
    @State private var amount = ""
    @State private var everyMonths = 12
    @State private var due = Date()
    @State private var match = ""
    @State private var error: String?

    var body: some View {
        let m = model.money
        let Y = K["yearly"]
        let bills = Y["bills"].array
        Card(title: "Yearly bills") {
            Sub("Bills that don't come every month, like insurance, registrations and memberships, are easy to forget until they arrive. Put a little aside each month and they're covered when they come. The month a bill is paid, it comes out of this line instead of a bucket.")
            if bills.isEmpty { Sub("No yearly bills yet. Add the ones you know about below; ones paid from your linked accounts appear on their own after a year.") }
            ForEach(bills, id: \.self) { b in
                HStack(alignment: .top) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text(b["name"].str).font(.callout.weight(.semibold))
                        Text("\(Self.every.first { $0.0 == b["every_months"].int }?.1 ?? "") · next due about \(Dates.short(b["next_due"].str))"
                             + (b["detected"].truthy ? " · found in your accounts" : "")).font(.caption).foregroundStyle(Theme.muted)
                    }
                    Spacer()
                    VStack(alignment: .trailing, spacing: 2) {
                        Text(m.whole(b["amount"].num)).monospacedDigit()
                        Text("\(m.whole(b["per_month"].num))/month").font(.caption).foregroundStyle(Theme.muted).monospacedDigit()
                    }
                }
                .contextMenu {
                    if model.canEdit {
                        if b["detected"].truthy {
                            Button("Not a bill") { Task { await post("/api/yearly/hide", ["name": b["name"], "hide": .bool(true)]) } }
                        } else {
                            Button("Edit") { fill(b) }
                            Button("Remove", role: .destructive) { Task { await post("/api/yearly/delete", ["id": b["id"]]) } }
                        }
                    }
                }
                Divider()
            }
            if !bills.isEmpty {
                let setAside = Y["set_aside"].num
                Sub("Together: about \(m.whole(setAside)) a month." + (K["set_aside"].isNull ? " This month's plan doesn't set any aside yet." : ""))
                if model.canEdit && !K["plan"].isNull && K["set_aside"].double != setAside {
                    AsyncButton { await useInPlan(setAside) } label: { Text("Use \(m.whole(setAside)) in this month's plan") }
                        .buttonStyle(.borderedProminent).tint(Theme.accent)
                }
                if model.canEdit { Sub("Touch and hold a bill to edit it, remove it, or leave a found one out.") }
            }
            let paid = Y["paid"].array
            if !paid.isEmpty { Sub("Paid this month from the set-aside: " + paid.map { "\($0["name"].str) \(m.whole($0["amount"].num))" }.joined(separator: ", ") + ".") }
        }
        let O = Y["one_offs"]
        if O["total"].num > 0 {
            Card(title: "One-off costs") {
                Sub("In the last \(O["months"].int ?? 12) months, one-off costs (the Extra bucket: repairs, fees, gifts and the like) came to \(m.whole(O["total"].num)), about \(m.whole(O["per_month"].num)) a month. Each felt unusual, but together they're a regular part of the year: the plan's Extra amount is where they go.")
                let top = O["top"].array
                if !top.isEmpty { Text("Biggest: " + top.map { "\($0["name"].str) \(m.whole($0["amount"].num)) (\(Dates.short($0["date"].str)))" }.joined(separator: ", ")).font(.caption).foregroundStyle(Theme.muted) }
            }
        }
        if model.canEdit {
            Card(title: editing == nil ? "Add a bill" : "Edit the bill") {
                Sub("For a bill the app hasn't found, or one paid by check. When a charge with this name and a similar amount comes through, the next due date moves on by itself.")
                TextField("Bill, e.g. Car insurance", text: $name).textFieldStyle(.roundedBorder)
                MoneyField(title: "Amount", value: $amount).textFieldStyle(.roundedBorder)
                Picker("How often", selection: $everyMonths) { ForEach(Self.every, id: \.0) { Text($0.1).tag($0.0) } }
                DatePicker("Next due", selection: $due, displayedComponents: .date)
                TextField("Name on the charge (optional)", text: $match).textFieldStyle(.roundedBorder)
                HStack {
                    AsyncButton { await save() } label: { Text(editing == nil ? "Add bill" : "Save bill") }.buttonStyle(.borderedProminent).tint(Theme.accent)
                    if editing != nil { Button("Cancel") { clear() } }
                }
                ErrorLine(text: error)
                let hidden = Y["hidden"].array.map(\.str)
                if !hidden.isEmpty {
                    Text("Left out as not bills (tap to put back):").font(.caption).foregroundStyle(Theme.muted)
                    ForEach(hidden, id: \.self) { n in
                        Button(n) { Task { await post("/api/yearly/hide", ["name": .string(n), "hide": .bool(false)]) } }.font(.caption)
                    }
                }
            }
        }
    }

    private static let iso: DateFormatter = { let f = DateFormatter(); f.calendar = Calendar(identifier: .gregorian); f.locale = Locale(identifier: "en_US_POSIX"); f.dateFormat = "yyyy-MM-dd"; return f }()

    private func fill(_ b: JSON) {
        editing = b["id"].int; name = b["name"].str; amount = formatPlain(b["amount"].double); everyMonths = b["every_months"].int ?? 12
        due = Self.iso.date(from: b["next_due"].str) ?? Date(); match = b["match"].str
    }
    private func clear() { editing = nil; name = ""; amount = ""; everyMonths = 12; due = Date(); match = ""; error = nil }

    private func post(_ path: String, _ body: JSON) async {
        do { try await model.change(path, body, refresh: false); await reload(); error = nil }
        catch { self.error = message(error) }
    }

    private func save() async {
        var body: JSON = ["name": .string(name), "amount": .string(amount), "every_months": .number(Double(everyMonths)),
                          "next_due": .string(Self.iso.string(from: due)), "match": .string(match)]
        if let editing { body["id"] = .number(Double(editing)) }
        do { try await model.change("/api/yearly/save", body, refresh: false); clear(); await reload() }
        catch { self.error = message(error) }
    }

    private func useInPlan(_ setAside: Double) async {
        let p = K["plan"]
        func v(_ k: String) -> JSON { p[k].isNull ? "" : p[k] }
        await post("/api/kakeibo/plan", ["month": K["month"], "income": v("income"), "savings_target": v("savings_target"), "set_aside": .number(setAside),
                                         "needs": v("needs"), "wants": v("wants"), "culture": v("culture"), "extra": v("extra"), "intention": .string(p["intention"].str)])
    }
}

struct PlanForm: View {
    @Environment(AppModel.self) private var model
    let K: JSON
    var reload: () async -> Void
    @State private var values: [String: String] = [:]
    @State private var intention = ""
    @State private var note: String?
    @State private var error: String?
    static let fields = [("income", "Money coming in"), ("savings_target", "Save first"), ("set_aside", "Yearly bills"), ("needs", "Needs"), ("wants", "Wants"), ("culture", "Culture"), ("extra", "Extra")]

    var body: some View {
        let m = model.money
        let p = K["plan"]
        Card(title: "The plan for the month") {
            if !p.isNull, let left = K["left"].double {
                Text(left < 0 ? "\(m.whole(-left)) over" : "\(m.whole(left)) left to spend").font(.system(size: 30, weight: .bold, design: .rounded))
                    .foregroundStyle(left < 0 ? Theme.critical : .primary)
                Sub("Income \(m.whole(K["income_plan"].num)) − saving \(m.whole(K["savings_target"].num)) first"
                    + (K["set_aside"].num > 0 ? " − \(m.whole(K["set_aside"].num)) for yearly bills" : "")
                    + " = \(m.whole(K["spend_budget"].num)) to spend. Spent so far \(m.whole(K["spent"].num))."
                    + (K["per_day"].double != nil && left > 0 ? " About \(m.whole(K["per_day"].num)) a day for the rest of the month." : ""))
                if p["intention"].truthy { Text("Intention: " + p["intention"].str).italic() }
            } else {
                Sub("Decide before you spend: what will come in, how much to put aside first, and how to share the rest between the four buckets.")
            }
            if model.canEdit {
                LazyVGrid(columns: [GridItem(.adaptive(minimum: 160), alignment: .leading)], alignment: .leading, spacing: 10) {
                    ForEach(Self.fields, id: \.0) { key, label in
                        VStack(alignment: .leading, spacing: 4) {
                            Text(label).font(.caption.weight(.semibold)).foregroundStyle(Theme.text2)
                            MoneyField(title: label, value: Binding(get: { values[key] ?? "" }, set: { values[key] = $0 })).textFieldStyle(.roundedBorder)
                        }
                    }
                }
                Text("Intention for the month").font(.caption.weight(.semibold)).foregroundStyle(Theme.text2)
                TextField("One sentence: what do you want this month to be about? e.g. Cook at home more.", text: $intention, axis: .vertical)
                    .lineLimit(2...4).textFieldStyle(.roundedBorder)
                HStack {
                    AsyncButton { await save() } label: { Text("Save plan") }.buttonStyle(.borderedProminent).tint(Theme.accent)
                    let sg = K["suggestion"]
                    if !sg["income"].isNull {
                        Button("Fill in a suggestion") {
                            for (k, _) in Self.fields where !sg[k].isNull { values[k] = formatPlain(sg[k].double) }
                            note = sg["basis"].string
                        }
                    }
                }
                if let note { Sub(note) }
                ErrorLine(text: error)
                Sub("The “Save first” amount is what your savings plan (Goals) shares between your goals. For more detail than the four buckets, set category limits inside them.")
            } else { LookOnlyNote() }
        }
        .task(id: K["month"].str) {
            for (k, _) in Self.fields { values[k] = formatPlain(p[k].double) }
            intention = p["intention"].str
        }
    }

    private func save() async {
        var body: [String: JSON] = ["month": K["month"], "intention": .string(intention)]
        for (k, _) in Self.fields { body[k] = .string(values[k] ?? "") }
        do { try await model.change("/api/kakeibo/plan", .object(body), refresh: false); await reload(); error = nil }
        catch { self.error = "Couldn't save: " + message(error) }
    }
}

struct ReflectBox: View {
    @Environment(AppModel.self) private var model
    let R: JSON
    let block: JSON
    let label: String
    let open: Bool
    var reload: () async -> Void
    @State private var expanded = false
    @State private var text = ""
    @State private var error: String?

    var body: some View {
        let n = block["numbers"]
        let q = R["questions"].array
        let m = model.money
        DisclosureGroup(isExpanded: $expanded) {
            VStack(alignment: .leading, spacing: 6) {
                Text("\(q[safe: 0]["text"].str)  \(m.whole(n["came_in"].num))")
                Text("\(q[safe: 1]["text"].str)  " + (n["want_to_save"].isNull ? "(set a saving amount in the plan)" : m.whole(n["want_to_save"].num)))
                Text("\(q[safe: 2]["text"].str)  \(m.whole(n["spent"].num))")
                Text(q[safe: 3]["text"].str).font(.callout.weight(.semibold))
                if model.canEdit {
                    TextField(q[safe: 3]["text"].str, text: $text, axis: .vertical).lineLimit(3...6).textFieldStyle(.roundedBorder)
                    AsyncButton {
                        do { try await model.change("/api/kakeibo/reflect", ["period": block["period"], "improve": .string(text)], refresh: false); await reload(); error = nil }
                        catch { self.error = message(error) }
                    } label: { Text(block["saved"].truthy ? "Update" : "Save") }.buttonStyle(.bordered)
                } else if block["saved"].truthy { Text(block["saved"]["improve"].str).italic() }
                ErrorLine(text: error)
            }.font(.callout).padding(.top, 6)
        } label: {
            Text(label + (block["saved"].truthy ? " ✓" : block["due"].truthy ? "" : " (not over yet)")).font(.callout.weight(.semibold))
        }
        .tint(Theme.accentInk)
        .task(id: block) { expanded = open; text = block["saved"]["improve"].str }
    }
}

extension Array where Element == JSON {
    subscript(safe i: Int) -> JSON { indices.contains(i) ? self[i] : .null }
}

/// Optional limits for single categories, inside the month plan (the web page's Budgets card).
struct CategoryLimitsCard: View {
    @Environment(AppModel.self) private var model
    @State private var editing: String?
    @State private var amount = ""
    @State private var addCategory = ""
    @State private var addAmount = ""
    @State private var choices = CategoryChoices()
    @State private var error: String?
    @State private var fillMonths = 6
    @State private var fillReplace = false
    @State private var fillPlan: JSON?

    var body: some View {
        let B = model.data["budgets"]
        let m = model.money
        let todayFrac = B["day"].num / max(1, B["days_in_month"].num)
        Card(title: "Category limits for \(monthName(B["month"].str))") {
            Sub("Optional limits for single categories, inside this month's plan. Spending counts net of refunds, including pending charges, across all accounts. The line marks how far through the month we are.")
            ForEach(B["budgets"].array, id: \.self) { b in
                let cat = b["category"].str
                VStack(alignment: .leading, spacing: 4) {
                    HStack {
                        Text(cat).font(.callout.weight(.semibold))
                        Spacer()
                        Text(m.whole(b["spent"].num)).bold().monospacedDigit()
                        Text("of \(m.whole(b["budget"].num))").foregroundStyle(Theme.muted)
                        if model.canEdit { Button("Edit") { editing = cat; amount = formatPlain(b["budget"].num) }.buttonStyle(.borderless) }
                    }
                    PlanBar(fraction: b["pct"].num / 100, color: stateColor(b["state"].str), today: todayFrac)
                    Text(note(b, B)).font(.caption).foregroundStyle(b["state"].str == "over" ? Theme.critical : Theme.muted)
                    if editing == cat {
                        HStack {
                            MoneyField(title: "Per month", value: $amount).textFieldStyle(.roundedBorder).frame(maxWidth: 140)
                            AsyncButton { await save(cat, amount) } label: { Text("Save") }.buttonStyle(.borderedProminent).tint(Theme.accent)
                            AsyncButton(role: .destructive) { await save(cat, "0") } label: { Text("Remove") }
                            Button("Cancel") { editing = nil }
                        }
                    }
                }
                Divider()
            }
            if B["budgets"].array.isEmpty { Sub(model.canEdit ? "No limits yet. Pick a category below; the amount starts at your typical month (last 3 full months)." : "No limits yet.") }
            if model.canEdit {
                let have = Set(B["budgets"].array.map { $0["category"].str.lowercased() })
                let suggestions = B["suggestions"].array
                let typical = Dictionary(suggestions.map { ($0["category"].str, $0["typical"].num) }, uniquingKeysWith: { a, _ in a })
                let others = choices.list.filter { !have.contains($0.lowercased()) && typical[$0] == nil && !Ledger.debtGroups.contains($0) }
                HStack {
                    Picker("Add a limit for", selection: $addCategory) {
                        Text("Add a limit for…").tag("")
                        Section("Your biggest categories") {
                            ForEach(suggestions.map { $0["category"].str }, id: \.self) { c in Text("\(c) · typical \(m.whole(typical[c] ?? 0))/mo").tag(c) }
                        }
                        Section("Other categories") { ForEach(others, id: \.self) { Text($0).tag($0) } }
                    }
                    .labelsHidden().fixedSize()
                    .onChange(of: addCategory) { _, c in if let t = typical[c] { addAmount = String(Int(max(10, (t / 10).rounded(.up) * 10))) } }
                    MoneyField(title: "Per month", value: $addAmount).textFieldStyle(.roundedBorder).frame(maxWidth: 120)
                    AsyncButton {
                        guard !addCategory.isEmpty else { error = "Pick a category."; return }
                        guard (amountValue(addAmount) ?? 0) >= 1 else { error = "Enter a monthly amount."; return }
                        await save(addCategory, addAmount); addCategory = ""; addAmount = ""
                    } label: { Text("Add") }.buttonStyle(.borderedProminent).tint(Theme.accent)
                }
            }
            ErrorLine(text: error)
        }
        if model.canEdit { fillCard }
    }

    private var fillCard: some View {
        let m = model.money
        return Card(title: "Fill in limits from past spending") {
            Sub("Sets a limit for each category from the monthly average you actually spent, rounded to the nearest $5. You see the list first, and Undo (Transactions, My categories and renames) takes it back.")
            Picker("Average over", selection: $fillMonths) {
                Text("Last 3 months").tag(3); Text("Last 6 months").tag(6); Text("Last 12 months").tag(12)
            }
            Toggle("Also replace limits I already set", isOn: $fillReplace)
            AsyncButton {
                do { fillPlan = try await model.get("/api/budgets/fill-preview?months=\(fillMonths)&replace=\(fillReplace)"); error = nil }
                catch { self.error = message(error) }
            } label: { Text("Show me") }
            if let plan = fillPlan {
                let rows = plan["rows"].array.filter { $0["change"].truthy }
                if rows.isEmpty { Sub("Nothing to fill in: every category that spends enough already has a limit.") }
                else {
                    Sub("Averaged over \(plan["months"].int ?? 0) months of data.")
                    ForEach(rows, id: \.self) { r in
                        HStack {
                            Text(r["category"].str)
                            Spacer()
                            Text("\(r["current"].isNull ? "none" : m.whole(r["current"].num)) → \(m.whole(r["proposed"].num))").monospacedDigit().foregroundStyle(Theme.muted)
                        }.font(.callout)
                    }
                    AsyncButton {
                        do { _ = try await model.change("/api/budgets/fill", ["months": .of(fillMonths), "replace": .bool(fillReplace)]); fillPlan = nil; error = nil }
                        catch { self.error = "Couldn't save: " + message(error) }
                    } label: { Text("Set \(rows.count) limit\(rows.count == 1 ? "" : "s")") }
                    .buttonStyle(.borderedProminent).tint(Theme.accent)
                }
            }
        }
        .task { await choices.load(model) }
    }

    private func note(_ b: JSON, _ B: JSON) -> String {
        let m = model.money
        let left = Int(B["days_in_month"].num - B["day"].num)
        if b["state"].str == "over" { return "\(m.whole(-b["left"].num)) over the limit" }
        var parts = ["\(m.whole(b["left"].num)) left" + (left > 0 ? " for \(left) more day\(left == 1 ? "" : "s")" : "")]
        if let p = b["projected"].double { parts.append("on pace for \(m.whole(p))") }
        if b["typical"].truthy { parts.append("typical month \(m.whole(b["typical"].num))") }
        return parts.joined(separator: " · ")
    }

    private func save(_ category: String, _ amount: String) async {
        do { try await model.change("/api/budgets/save", ["category": .string(category), "amount": .string(amount)]); editing = nil; error = nil }
        catch { self.error = "Couldn't save: " + message(error) }
    }
}

// MARK: Goals

struct GoalsView: View {
    @Environment(AppModel.self) private var model
    @State private var form: JSON?          // the goal being edited, or an empty object for a new one
    static let state = ["scheduled": "Not started yet", "done": "Done", "on_track": "On track", "behind": "Behind", "stalled": "Not moving",
                        "unknown": "Not enough history yet", "pending": "This month: not yet"]

    var body: some View {
        Page(title: "Goals") {
            NeedsData { d, _ in
                let G = model.data["goals"]
                Card(title: "Goals") {
                    if G["goals"].array.isEmpty {
                        Sub(model.canEdit ? "No goals yet. Add one: an emergency fund, a debt to pay off, or a monthly payment to keep up." : "No goals yet.")
                    }
                    ForEach(G["goals"].array, id: \.self) { g in goal(g, G, today: d.today); Divider() }
                    if model.canEdit { Button("＋ Add a goal") { form = [:] }.buttonStyle(.bordered) }
                }
                SavingsPlanCard()
            RetirementCard()
            }
        }
        .sheet(item: Binding(get: { form.map(IdentifiedJSON.init) }, set: { form = $0?.value })) { g in GoalForm(goal: g.value).environment(model) }
    }

    @ViewBuilder private func goal(_ g: JSON, _ G: JSON, today: String) -> some View {
        let m = model.money
        let st = g["state"].str
        let color = st == "done" ? Theme.good : st == "behind" || st == "stalled" ? Theme.warning : Theme.accent
        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 6) {
                Text(g["name"].str).font(.headline)
                Pill(text: g["kind_label"].str)
                if g["person"].truthy { Pill(text: g["person"].str + "'s") }
                Pill(text: Self.state[st] ?? st, tone: st == "done" || st == "on_track" ? .good : st == "behind" || st == "stalled" ? .bad : .info)
                Spacer()
                if model.canEdit {
                    Button("Edit") { form = g }.buttonStyle(.borderless)
                    RemoveGoalButton(id: g["id"])
                }
            }
            PlanBar(fraction: g["pct"].num / 100, color: color)
            var details: [String] = []
            switch g["kind"].str {
            case "save":
                Text("\(m.whole(g["current"].num)) of \(m.whole(g["target"].num))" + (g["target_months"].truthy ? " (\(formatPlain(g["target_months"].num)) months of essentials at \(m.whole(G["essentials_per_month"].num))/month)" : "") + " · \(Int(g["pct"].num.rounded()))%")
                    .font(.callout)
                let _ = {
                    if let pace = g["pace"].double { details.append("\(pace >= 0 ? "Growing" : "Shrinking") about \(m.whole(abs(pace)))/month (from recent \(g["pace_source"].str))") }
                    if g["projected"].truthy { details.append("at this pace, reached around \(Months.label(Months.key(g["projected"].str), withYear: true))") }
                }()
            case "payoff":
                Text("\(m.whole(g["paid"].num)) paid off of \(m.whole(g["start"].num)) · \(m.whole(g["current"].num)) left").font(.callout)
                let _ = {
                    if let pace = g["pace"].double {
                        details.append("\(pace >= 0 ? "Paying down" : "Growing by") about \(m.whole(abs(pace)))/month (from \(g["pace_source"].str == "loan schedule" ? "the loan's payment schedule" : "recent " + g["pace_source"].str))")
                    }
                    if g["projected"].truthy { details.append("debt-free around \(Months.label(Months.key(g["projected"].str), withYear: true))") }
                }()
            default:
                if st == "scheduled" {
                    Text("\(m.whole(g["target"].num))/month to \(g["payee"].str), starting \(Months.label(g["starts"].str, withYear: true))").font(.callout)
                } else {
                    Text("\(m.whole(g["current"].num)) of \(m.whole(g["target"].num)) to \(g["payee"].str) this month · "
                         + (g["months_counted"].truthy ? "\(g["months_met"].int ?? 0) of \(g["months_counted"].int ?? 0) months met" + ((g["streak"].int ?? 0) > 1 ? " · \(g["streak"].int!) in a row" : "") : "\(g["days_left"].int ?? 0) days left this month"))
                        .font(.callout)
                    HStack(spacing: 4) {
                        ForEach(g["months"].array, id: \.self) { mo in
                            let current = mo["month"].str == Months.key(today)
                            let met = mo["paid"].num >= g["target"].num - 0.5
                            Text("\(Months.label(mo["month"].str)) \(m.compact(mo["paid"].num))").font(.caption2)
                                .padding(.horizontal, 6).padding(.vertical, 3)
                                .background(current ? Theme.surface2 : met ? Theme.goodSoft : Theme.criticalSoft, in: Capsule())
                        }
                    }
                }
            }
            let _ = { if g["target_date"].truthy { details.append("target \(Months.label(Months.key(g["target_date"].str), withYear: true))" + (g["needed_per_month"].truthy ? ", needs about \(m.whole(g["needed_per_month"].num))/month" : "")) } }()
            if !details.isEmpty { Text((details.joined(separator: " · ").prefix(1).uppercased() + details.joined(separator: " · ").dropFirst()) + ".").font(.caption).foregroundStyle(Theme.muted) }
            let labels = g["account_labels"].array.map(\.str)
            if !labels.isEmpty {
                Text(labels.joined(separator: " · ") + ((g["missing_accounts"].int ?? 0) > 0 ? " · \(g["missing_accounts"].int!) account\(g["missing_accounts"].int == 1 ? "" : "s") no longer linked" : ""))
                    .font(.caption).foregroundStyle(Theme.muted)
            }
            let h = g["history"].array
            if h.count >= 14 {
                Chart {
                    ForEach(h.indices, id: \.self) { i in LineMark(x: .value("Day", Dates.parse(h[i]["d"].str) ?? .now), y: .value("Value", h[i]["v"].num)).foregroundStyle(color) }
                    if g["kind"].str == "save" { RuleMark(y: .value("Goal", g["target"].num)).foregroundStyle(Theme.muted).lineStyle(StrokeStyle(lineWidth: 1, dash: [4, 4])) }
                }
                .chartYAxis { AxisMarks { v in AxisGridLine(); AxisValueLabel { if let x = v.as(Double.self) { Text(m.compact(x)) } } } }
                .frame(height: 120).accessibilityLabel(g["name"].str)
            }
        }
    }
}

struct IdentifiedJSON: Identifiable { let value: JSON; var id: String { value["id"].string ?? "new" } }

struct RemoveGoalButton: View {
    @Environment(AppModel.self) private var model
    let id: JSON
    @State private var confirm = false
    var body: some View {
        Button("Remove", role: .destructive) { confirm = true }.buttonStyle(.borderless)
            .confirmationDialog("Remove this goal?", isPresented: $confirm) {
                Button("Remove", role: .destructive) { Task { try? await model.change("/api/goals/delete", ["id": id]) } }
            }
    }
}

struct GoalForm: View {
    @Environment(AppModel.self) private var model
    @Environment(\.dismiss) private var dismiss
    let goal: JSON
    @State private var kind = "save"
    @State private var name = ""
    @State private var person = ""
    @State private var accounts = Set<String>()
    @State private var byMonths = false
    @State private var amount = ""
    @State private var months = "3"
    @State private var hasDate = false
    @State private var date = Date()
    @State private var payee = ""
    @State private var start = ""
    @State private var error: String?

    private var isNew: Bool { goal["id"].isNull }

    var body: some View {
        let G = model.data["goals"]
        let m = model.money
        NavigationStack {
            Form {
                Section {
                    Picker("Kind", selection: $kind) {
                        ForEach(G["kinds"].keys, id: \.self) { k in Text(G["kinds"][k].str).tag(k) }
                    }.disabled(!isNew)
                    TextField("Name, e.g. Emergency fund", text: $name)
                    if (model.dashboard?.people.count ?? 0) > 1 {
                        Picker("Whose goal", selection: $person) {
                            Text("The household").tag("")
                            ForEach(model.dashboard?.people ?? [], id: \.self) { Text("\($0)'s own").tag($0) }
                        }
                    }
                }
                if kind == "save" || kind == "payoff" {
                    Section(kind == "save" ? "Accounts that hold this money" : "Debts to pay off") {
                        ForEach(G["positions"].array.filter { $0["kind"].str == (kind == "save" ? "asset" : "liability") }, id: \.self) { p in
                            Toggle(isOn: Binding(get: { accounts.contains(p["key"].str) }, set: { if $0 { accounts.insert(p["key"].str) } else { accounts.remove(p["key"].str) } })) {
                                HStack { Text(p["label"].str); Spacer(); Text(m.whole(p["balance"].num)).foregroundStyle(Theme.muted) }
                            }
                        }
                        if kind == "payoff" { Text("Progress is measured from today's balance. A loan that isn't listed? Add it on the Household page, under Loans.").font(.caption).foregroundStyle(Theme.muted) }
                    }
                }
                if kind == "save" {
                    Section("Target") {
                        Picker("Target", selection: $byMonths) {
                            Text("An amount").tag(false)
                            Text("Months of essential costs").tag(true)
                        }.pickerStyle(.segmented)
                        if byMonths {
                            TextField("Months", text: $months)
                            Text("About \(m.whole(G["essentials_per_month"].num))/month of essentials, so it follows your costs.").font(.caption).foregroundStyle(Theme.muted)
                        } else { MoneyField(title: "Amount", value: $amount) }
                        let b = G["own_buffer"]
                        if b.truthy {
                            Text((b["amount"].num >= 1
                                  ? "For an emergency fund: your toughest recent month (\(b["month_label"].str)) needed about \(m.whole(b["amount"].num)) more than usual" + (b["months"].truthy ? ", about \(formatPlain(b["months"].num)) months of essentials." : ".")
                                  : "For an emergency fund: in your recent history, no month needed more than usual.")
                                 + " For comparison, research on millions of households found about six weeks of take-home pay (for you, about \(m.whole(b["six_weeks"].num))) covers a month when income dips and spending jumps together.")
                                .font(.caption).foregroundStyle(Theme.muted)
                            if b["amount"].num >= 1 {
                                Button("Use \(m.whole(b["amount"].num))") { byMonths = false; amount = String(Int(b["amount"].num.rounded())) }
                            }
                            Button("Use \(m.whole(b["six_weeks"].num))") { byMonths = false; amount = String(Int(b["six_weeks"].num.rounded())) }
                        }
                    }
                }
                if kind == "payment" {
                    Section {
                        TextField("Payee, as it appears on statements", text: $payee)
                        MoneyField(title: "At least this much each month", value: $amount)
                        TextField("Starting month (optional, YYYY-MM)", text: $start)
                    } footer: { Text("Any payment whose description contains the payee counts toward the month. Leave the start blank for this month.") }
                }
                if kind != "payment" {
                    Section {
                        Toggle("Target date", isOn: $hasDate)
                        if hasDate { DatePicker("Date", selection: $date, displayedComponents: .date) }
                    }
                }
                ErrorLine(text: error)
            }
            .formStyle(.grouped)
            .navigationTitle(isNew ? "Add a goal" : "Edit goal")
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() } }
                ToolbarItem(placement: .confirmationAction) { AsyncButton { await save() } label: { Text(isNew ? "Add goal" : "Save") } }
            }
            .task {
                kind = goal["kind"].string ?? "save"; name = goal["name"].str; person = goal["person"].str
                accounts = Set(goal["accounts"].array.map(\.str))
                byMonths = goal["target_months"].truthy; months = goal["target_months"].truthy ? formatPlain(goal["target_months"].num) : "3"
                amount = formatPlain(goal["target_input"].double); payee = goal["payee"].str
                start = goal["start_date"].truthy ? String(goal["start_date"].str.prefix(7)) : ""
                if let d = Dates.parse(goal["target_date"].str) { hasDate = true; date = d }
            }
        }
        #if os(macOS)
        .frame(minWidth: 480, minHeight: 560)
        #endif
    }

    private func save() async {
        var req: [String: JSON] = ["id": goal["id"], "kind": .string(kind), "name": .string(name),
                                   "target_date": hasDate && kind != "payment" ? .string(String(ISO8601DateFormatter.string(from: date, timeZone: .current, formatOptions: [.withFullDate]))) : .null,
                                   "person": person.isEmpty ? .null : .string(person)]
        if kind == "save" || kind == "payoff" { req["accounts"] = .array(accounts.sorted().map(JSON.string)) }
        if kind == "save" { if byMonths { req["target_months"] = .string(months) } else { req["target"] = .string(amount) } }
        if kind == "payment" { req["payee"] = .string(payee); req["target"] = .string(amount); req["start_month"] = start.isEmpty ? .null : .string(start) }
        do { try await model.change("/api/goals/save", .object(req)); dismiss() } catch { self.error = message(error) }
    }
}

struct SavingsPlanCard: View {
    @Environment(AppModel.self) private var model
    @State private var plan: JSON = .null
    @State private var amount = ""
    @State private var info: String?
    @State private var error: String?

    var body: some View {
        let P = plan.isNull ? model.data["savings_plan"] : plan
        let m = model.money
        if !P.isNull {
            Card(title: "Savings plan") {
                Sub(P["source"].str)
                HStack {
                    MoneyField(title: "Per month", value: $amount).textFieldStyle(.roundedBorder).frame(maxWidth: 140)
                    AsyncButton {
                        do { plan = try await model.get("/api/savings-plan", query: ["amount": amount]); error = nil } catch { self.error = message(error) }
                    } label: { Text("Try this amount") }.buttonStyle(.bordered)
                    if model.canEdit {
                        AsyncButton { await keep() } label: { Text("Use in this month's plan") }.buttonStyle(.borderedProminent).tint(Theme.accent)
                    }
                }
                if model.canEdit {
                    Toggle("One goal at a time: the whole amount goes to one goal until it's reached, then the next", isOn: Binding(
                        get: { P["focus"].truthy },
                        set: { on in Task { await setFocus(on) } }))
                    .font(.callout)
                }
                if let info { Text(info).font(.callout).foregroundStyle(Theme.good) }
                ErrorLine(text: error)
                ForEach(P["notes"].array, id: \.self) { Sub($0.str) }
                ForEach(P["items"].array, id: \.self) { i in
                    VStack(alignment: .leading, spacing: 4) {
                        HStack {
                            Text(i["name"].str).font(.callout.weight(.semibold))
                            Spacer()
                            Text(m.whole(i["allocated"].num)).bold().monospacedDigit()
                            Text(i["needed"].isNull || P["focus"].truthy ? "· \(m.whole(i["remaining"].num)) to go" : "of \(m.whole(i["needed"].num)) needed").foregroundStyle(Theme.muted)
                        }
                        let focus = P["focus"].truthy
                        let pct = focus ? (i["allocated"].num > 0 ? 1 : 0) : i["needed"].truthy ? min(1, i["allocated"].num / i["needed"].num) : (i["allocated"].num > 0 ? 1 : 0)
                        let st = i["status"].str
                        PlanBar(fraction: pct, color: st == "on time" || st == "ok" || st == "queued" ? Theme.accent : st == "short" ? Theme.warning : Theme.critical)
                        Text(Self.note(i, focus: focus))
                            .font(.caption).foregroundStyle(st == "unfunded" || st == "short" ? Theme.critical : Theme.muted)
                    }
                }
            }
            .task(id: P["capacity"].double) { if amount.isEmpty { amount = formatPlain(P["capacity"].double) } }
        }
    }

    /// The line under each goal; the same wording as the web.
    static func note(_ i: JSON, focus: Bool) -> String {
        let when = { (d: String) in "\(Dates.short(d)) \(d.prefix(4))" }
        let st = i["status"].str
        guard i["finish"].truthy else { return "Nothing set aside for this yet." }
        let target = i["target_date"].truthy ? ", target \(i["target_date"].str)" : ""
        if focus {
            return (i["allocated"].num > 0 ? "Now: finishes around \(when(i["finish"].str)) (\(String(format: "%g", i["months"].num)) months)"
                    : "Next in line: starts around \(when(i["starts"].str)), finishes around \(when(i["finish"].str))")
                + target + (i["on_time"] == .bool(false) ? ", late" : "")
        }
        return "\(st == "on time" ? "On time" : st == "short" ? "Short of what it needs" : "Steady"): finishes around \(when(i["finish"].str)) (\(String(format: "%g", i["months"].num)) months)" + target
    }

    private func setFocus(_ on: Bool) async {
        do {
            try await model.change("/api/savings-plan/focus", ["on": .bool(on)])
            if !plan.isNull { plan = try await model.get("/api/savings-plan", query: ["amount": amount]) }
            error = nil
        } catch { self.error = message(error) }
    }

    /// One plan: the amount tried here becomes the "Save first" amount of this month's plan.
    private func keep() async {
        do {
            let K = try await model.get("/api/kakeibo")
            let p = K["plan"]
            func v(_ k: String) -> JSON { p[k].isNull ? "" : p[k] }
            try await model.change("/api/kakeibo/plan", ["month": K["month"], "income": v("income"), "needs": v("needs"), "wants": v("wants"),
                                                         "culture": v("culture"), "extra": v("extra"), "intention": .string(p["intention"].str), "savings_target": .string(amount)])
            info = "Saved: \(model.money.whole(amountValue(amount) ?? 0)) is now the “Save first” amount in this month's plan."; error = nil
        } catch { self.error = message(error) }
    }
}

/// Retirement projection (retirement.py on the server): the same table and words as the web.
struct RetirementCard: View {
    @Environment(AppModel.self) private var model
    @State private var tried: JSON = .null
    @State private var extra = ""
    @State private var error: String?

    var body: some View {
        let R = tried.isNull ? model.data["retirement"] : tried
        let m = model.money
        if !R.isNull {
            Card(title: "Retirement") {
                Sub("Where your retirement savings could be when each of you retires, in today's money: what's in retirement accounts now, plus what each person puts in from pay and the employer match, grown at three rates after inflation. These are assumptions, not a forecast. Government pensions (like Social Security), pensions paid as income, your home and other investments are left out.")
                ForEach(R["notes"].array, id: \.self) { Sub($0.str) }
                let milestones = R["milestones"].array
                if milestones.isEmpty {
                    Sub("Ages and savings that aren't linked are on the Household page.")
                } else {
                    if !R["missing"].array.isEmpty {
                        Sub("Not counted yet: \(R["missing"].array.map(\.str).joined(separator: " and ")), until a birth year and retirement age are added on the Household page.")
                    }
                    let rates = R["rates"].array.map { formatPlain($0.double) }
                    ForEach(milestones, id: \.self) { ms in
                        VStack(alignment: .leading, spacing: 6) {
                            Text("When \(ms["name"].str) retires at \(ms["age"].int ?? 0)").font(.callout.weight(.semibold))
                                + Text(" · \(ms["year"].int.map(String.init) ?? ""), in \(ms["years"].int ?? 0) years").font(.caption).foregroundColor(Theme.muted)
                            HStack(alignment: .top) {
                                ForEach(Array(rates.enumerated()), id: \.offset) { i, r in
                                    VStack(alignment: .leading, spacing: 2) {
                                        Text("\(["Cautious", "Middle", "Hopeful"][min(i, 2)]) (\(r)%)").font(.caption).foregroundStyle(Theme.muted)
                                        Text(m.whole(ms["balance"][r].num)).bold().monospacedDigit()
                                        Text("\(m.whole(ms["income"][r].num)) a year").font(.caption).foregroundStyle(Theme.muted).monospacedDigit()
                                    }.frame(maxWidth: .infinity, alignment: .leading)
                                }
                            }
                        }
                        .padding(10).background(Theme.surface2, in: RoundedRectangle(cornerRadius: 10))
                    }
                    Sub(Self.summary(R, m))
                    Sub("The \(formatPlain(R["withdrawal_percent"].double))% rule: taking that share of the savings in the first year of retirement, then the same amount raised with inflation, lasted at least 30 years in every past US period studied (Bengen, 1994). It's a rule of thumb, not a promise.")
                    HStack {
                        MoneyField(title: "Save this much more a month", value: $extra).textFieldStyle(.roundedBorder).frame(maxWidth: 200)
                        AsyncButton {
                            do { tried = try await model.get("/api/retirement", query: ["extra": extra.isEmpty ? "0" : extra]); error = nil } catch { self.error = message(error) }
                        } label: { Text("Try it") }.buttonStyle(.bordered)
                    }
                    ErrorLine(text: error)
                }
            }
        }
    }

    static func summary(_ R: JSON, _ m: MoneyFormat) -> String {
        var parts = [(R["milestones"].array.count > 1 ? "Savings are the household's together, and nothing is taken out until the last of you retires. " : "")
                     + "Starting from \(m.whole(R["start"].num)) in retirement savings."]
        for p in R["people"].array {
            parts.append("\(p["name"].str): \(m.whole(p["per_year"].num)) a year (\(formatPlain(p["contribution_percent"].double))% of pay"
                         + (p["match_percent"].num > 0 ? " plus a match of \(p["match_read"].str)" : "") + ").")
        }
        if R["extra_per_month"].num > 0 { parts.append("Plus \(m.whole(R["extra_per_month"].num)) more a month.") }
        if let spend = R["spend_per_year"].double, let last = R["milestones"].array.last, R["rates"].array.count > 1 {
            parts.append("For comparison, you spend about \(m.whole(spend)) a year now; the middle case would pay about \(m.whole(last["income"][formatPlain(R["rates"].array[1].double)].num)).")
        }
        if R["other_investments"].num > 0 { parts.append("Other investment accounts (\(m.whole(R["other_investments"].num))) aren't counted.") }
        return parts.joined(separator: " ")
    }
}

// MARK: Quarterly review

struct CheckupView: View {
    enum Part: String, CaseIterable { case summary = "Summary", adjust = "Adjustments", plan = "Plan vs actual", back = "Looking back", checklist = "Checklist" }
    @Environment(AppModel.self) private var model
    @State private var list: JSON = .null
    @State private var quarter = ""
    @State private var R: JSON = .null
    @State private var part: Part = .summary
    @State private var error: String?

    var body: some View {
        Page(title: "Quarterly review", subtitle: "Once a quarter: how the plan held, and what to change.") {
            if list.isNull { if let error { ErrorLine(text: error) } else { ProgressView().frame(maxWidth: .infinity) } }
            else {
                let reports = Set(list["reports"].array.map { $0["quarter"].str })
                let quarters = Array(Set([list["current"].str, list["next"].str] + reports)).filter { !$0.isEmpty }.sorted(by: >)
                HStack {
                    Picker("Quarter", selection: $quarter) {
                        ForEach(quarters, id: \.self) { q in Text(Self.label(q) + (reports.contains(q) ? " ✓" : "") + (q == list["current"].str ? " (so far)" : "")).tag(q) }
                    }.fixedSize()
                    if model.canEdit {
                        AsyncButton { await build(rebuild: reports.contains(quarter)) } label: { Text(reports.contains(quarter) ? "Rebuild with today's data" : "Build this review") }
                            .buttonStyle(.bordered)
                    }
                    Spacer()
                }
                ErrorLine(text: error)
                if !reports.contains(quarter) { Sub("There's no quarterly review for \(Self.label(quarter)) yet. Press “Build this review”.") }
                else if R.isNull { ProgressView() }
                else {
                    PillPicker(options: Part.allCases.map { ($0, $0.rawValue) }, selection: $part)
                    report
                }
            }
        }
        .task { await load(nil) }
        .onChange(of: quarter) { _, q in Task { await show(q) } }
    }

    static func label(_ q: String) -> String {
        let parts = q.split(separator: "-")
        guard parts.count == 2, let y = Int(parts[0]), let n = Int(parts[1].dropFirst()), (1...4).contains(n) else { return q }
        return "\(Months.names[(n - 1) * 3])–\(Months.names[(n - 1) * 3 + 2]) \(y)"
    }

    private func load(_ pick: String?) async {
        do {
            list = try await model.get("/api/audits")
            let want = pick ?? (quarter.isEmpty ? list["next"].str : quarter)
            if want != quarter { quarter = want } else { await show(want) }
            error = nil
        } catch { self.error = "Couldn't load quarterly reviews: " + message(error) }
    }

    private func show(_ q: String) async {
        R = .null
        guard list["reports"].array.contains(where: { $0["quarter"].str == q }) else { return }
        do { R = try await model.get("/api/audits/\(q)") } catch { self.error = message(error) }
    }

    private func build(rebuild: Bool) async {
        do { try await model.change("/api/audits/run", ["quarter": .string(quarter), "rebuild": .bool(rebuild)], refresh: false); await load(quarter) }
        catch { self.error = message(error) }
    }

    @ViewBuilder private var report: some View {
        let m = model.money
        let f = R["flow"], prev = R["previous"]
        let pct: (JSON) -> String = { $0.isNull ? "n/a" : "\(Int(($0.num * 100).rounded()))%" }
        switch part {
        case .summary:
            Card(title: R["label"].str + (R["partial"].truthy ? " (so far)" : "")) {
                LazyVGrid(columns: [GridItem(.adaptive(minimum: 150), alignment: .leading)], alignment: .leading, spacing: 14) {
                    tile("Came in", m.whole(f["income"].num), prev.isNull ? "" : "before: " + m.whole(prev["income"].num))
                    tile("Spent", m.whole(f["spent"].num), prev.isNull ? "" : "before: " + m.whole(prev["spent"].num))
                    tile("Kept", m.whole(f["kept"].num), "saving rate " + pct(f["rate"]) + (prev.isNull ? "" : ", before " + pct(prev["rate"])))
                    if R["net_worth"].isNull { tile("Net worth", "n/a", "needs balance history") }
                    else { tile("Net worth", m.signed(R["net_worth"]["change"].num), "\(R["net_worth"]["from"].str) to \(R["net_worth"]["to"].str)") }
                }
                let scores = R["scores"].array
                if !scores.isEmpty { Sub("Money score: " + scores.map { "\(Months.label($0["month"].str)) \($0["score"].int ?? 0)" }.joined(separator: " · ")) }
            }
        case .adjust:
            Card(title: "What to change") {
                ForEach(R["suggestions"].array, id: \.self) { s in
                    VStack(alignment: .leading, spacing: 3) {
                        Text(s["title"].str).bold()
                        Text(s["detail"].str).font(.callout).foregroundStyle(Theme.text2)
                    }
                    .padding(10).frame(maxWidth: .infinity, alignment: .leading)
                    .background(s["severity"].str == "action" ? Theme.criticalSoft : Theme.surface2, in: RoundedRectangle(cornerRadius: 12))
                }
            }
        case .plan:
            Card(title: "Did the plan hold?") {
                let kk = R["kakeibo"]
                if kk["months_with_plan"].truthy {
                    table(["Bucket", "Spent", "Planned", "Months over"], kk["buckets"].array.map {
                        [$0["bucket"].str, m.whole($0["spent"].num), $0["planned"].isNull ? "no plan" : m.whole($0["planned"].num),
                         $0["months_planned"].truthy ? "\($0["months_over"].int ?? 0) of \($0["months_planned"].int ?? 0)" : "n/a"]
                    })
                } else { Sub("No month plan was set for these months.") }
                let budgets = R["budgets"].array
                if !budgets.isEmpty {
                    table(["Category limit", "Monthly limit", "Average spent", "Months over"], budgets.map {
                        [$0["category"].str, m.whole($0["budget"].num), m.whole($0["average"].num), "\($0["months_over"].int ?? 0) of 3"]
                    })
                }
                let goals = R["goals"].array
                if !goals.isEmpty {
                    Text("Goals now").font(.headline)
                    table(["Goal", "Done", "State", "Target date"], goals.map {
                        [$0["name"].str, "\(Int(($0["pct"].double ?? 0).rounded()))%", $0["state"].str.replacingOccurrences(of: "_", with: " "), $0["target_date"].string ?? "none"]
                    })
                }
            }
        case .back:
            Card(title: "In your words") {
                let W = R["written"].array
                let RV = R["reviews"].array.filter { !$0["points"].array.isEmpty }
                if W.isEmpty { Sub("No intentions or reflections were written in these months.") }
                ForEach(W, id: \.self) { w in
                    Text(Months.label(w["month"].str, withYear: true)).font(.subheadline.weight(.semibold)).foregroundStyle(Theme.text2)
                    if w["intention"].truthy { line("Intention: ", w["intention"].str) }
                    ForEach(w["weeks"].array, id: \.self) { k in
                        line("Week of \(Dates.short(k["start"].str))–\(Dates.short(k["end"].str)): ", [k["improve"].string, k["note"].string].compactMap { $0 }.filter { !$0.isEmpty }.joined(separator: " "))
                    }
                    if w["month_end"].truthy {
                        line("Month end: ", [w["month_end"]["improve"].string, w["month_end"]["note"].string].compactMap { $0 }.filter { !$0.isEmpty }.joined(separator: " "))
                    }
                }
                if !RV.isEmpty {
                    Sub("What the monthly reviews recommended:")
                    ForEach(RV, id: \.self) { r in
                        Text("Review of " + Months.label(r["month"].str, withYear: true)).bold()
                        ForEach(Array(r["points"].array.enumerated()), id: \.offset) { i, p in Text("\(i + 1). \(p.str)").font(.callout) }
                    }
                }
            }
        case .checklist:
            Card(title: "Once a quarter, also check") {
                ForEach(R["checklist"].array, id: \.self) { Text("• " + $0.str).font(.callout) }
            }
        }
    }

    private func tile(_ label: String, _ value: String, _ sub: String) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(label).font(.caption).foregroundStyle(Theme.muted)
            Text(value).font(.title3.bold()).monospacedDigit()
            if !sub.isEmpty { Text(sub).font(.caption).foregroundStyle(Theme.muted) }
        }
    }

    private func line(_ head: String, _ text: String) -> some View {
        (Text(head).bold() + Text(text)).font(.callout)
    }

    private func table(_ head: [String], _ rows: [[String]]) -> some View {
        Grid(alignment: .leading, horizontalSpacing: 14, verticalSpacing: 6) {
            GridRow { ForEach(head, id: \.self) { Text($0).font(.caption.weight(.semibold)).foregroundStyle(Theme.muted) } }
            ForEach(rows.indices, id: \.self) { i in GridRow { ForEach(rows[i].indices, id: \.self) { j in Text(rows[i][j]).font(.callout) } } }
        }
    }
}
