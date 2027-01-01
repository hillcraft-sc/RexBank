import Charts
import SwiftUI
import RexBankKit

// The Track group, as the web dashboard's Spending, Transactions, Cash flow and Net worth and debt tabs.

// MARK: Spending

struct SpendingView: View {
    enum Part: String, CaseIterable { case month = "Month by month", categories = "Categories", trends = "Over time", report = "Custom report", recurring = "Repeating charges", ai = "AI usage" }
    @Environment(AppModel.self) private var model
    @Environment(SharedFilters.self) private var shared
    @State private var part: Part = .month
    var openTransactions: (String) -> Void = { _ in }

    var body: some View {
        @Bindable var shared = shared
        Page(title: "Spending") {
            NeedsData { d, l in
                let parts = Part.allCases.filter { $0 != .ai || model.me?.server?.chat == true }
                PillPicker(options: parts.map { ($0, $0.rawValue) }, selection: $part)
                if part != .recurring && part != .ai && part != .report { FilterBar(filters: $shared.filters) }
                switch part {
                case .categories: categories(l)
                case .trends: trends(l)
                case .month: OverviewView(which: .month)
                case .report: ReportCard(dashboard: d)
                case .recurring:
                    Sub("These are found automatically. To keep a list of what you pay for, with renewal reminders, use Subscriptions (under More).")
                    RecurringCard(recurring: d.recurring, data: model.data)
                case .ai: AIUsageCard()
                }
            }
        }
    }

    @ViewBuilder private func categories(_ l: Ledger) -> some View {
        let f = shared.filters
        let reimb = l.reimbursed(f)
        Card(title: "Spending by category") {
            Sub(reimb >= 1 ? "Spending totals are net of \(model.money.whole(reimb)) in Venmo/PayPal paybacks from friends. Work expenses reimbursed by your employer are left out entirely."
                : "Work expenses reimbursed by your employer are left out entirely. Tap a category to see its transactions.")
            Bars(rows: l.categories(f), active: shared.search.category) { key in
                shared.search.category = key
                openTransactions(key)
            }
        }
        Card(title: "Top merchants") { Bars(rows: l.merchants(f), color: Theme.spending) }
    }

    @ViewBuilder private func trends(_ l: Ledger) -> some View {
        let h = l.heatmap(shared.filters)
        Card(title: "Spending by category over time") {
            Sub("Each square is one month; darker means more. The trend compares the last 3 full months with the 3 before.")
            if h.rows.isEmpty { Text("No everyday spending in this range.").foregroundStyle(Theme.muted) }
            ScrollView(.horizontal) {
                Grid(alignment: .leading, horizontalSpacing: 3, verticalSpacing: 3) {
                    GridRow {
                        Text("Category").font(.caption.weight(.semibold)).foregroundStyle(Theme.muted)
                        ForEach(h.months, id: \.self) { m in
                            Text(String(Months.label(m).prefix(1))).font(.caption2).foregroundStyle(Theme.muted).frame(width: 18)
                                .accessibilityLabel(Months.label(m, withYear: true))
                        }
                        Text("Avg/mo").font(.caption.weight(.semibold)).foregroundStyle(Theme.muted)
                        Text("Trend").font(.caption.weight(.semibold)).foregroundStyle(Theme.muted)
                    }
                    ForEach(h.rows) { r in
                        GridRow {
                            Text(r.group).font(.callout).lineLimit(1).frame(minWidth: 110, alignment: .leading)
                            ForEach(h.months, id: \.self) { m in
                                let v = r.byMonth[m] ?? 0
                                RoundedRectangle(cornerRadius: 3)
                                    .fill(v > 0 ? Theme.accent.opacity(0.08 + 0.92 * v / h.max) : Theme.grid.opacity(0.5))
                                    .frame(width: 18, height: 18).opacity(m == l.nowMonth ? 0.6 : 1)
                                    .accessibilityLabel("\(r.group), \(Months.label(m, withYear: true)): \(model.money.whole(v))")
                            }
                            Text(model.money.whole(r.averagePerFullMonth)).font(.callout).monospacedDigit()
                            trend(r.trend)
                        }
                    }
                }
            }
        }
    }

    @ViewBuilder private func trend(_ t: HeatRow.Trend) -> some View {
        switch t {
        case .none: Text("—").foregroundStyle(Theme.muted)
        case .new: Text("new")
        case .steady: Text("≈ steady").foregroundStyle(Theme.muted)
        case .change(let p): Text(p > 0 ? "▲ +\(p)%" : "▼ −\(-p)%").foregroundStyle(p > 0 ? Theme.critical : Theme.good)
        }
    }
}

struct RecurringCard: View {
    @Environment(AppModel.self) private var model
    let recurring: [Recurring]
    let data: JSON

    var body: some View {
        let rows = data["recurring"].array
        let active = rows.filter { $0["status"].str != "stopped?" }
        let perYear = active.reduce(0) { $0 + $1["per_year"].num }
        let isUp: (JSON) -> Bool = { $0["change"].num >= max(1, $0["first_amount"].num * 0.03) }
        let ups = active.filter(isUp)
        Card(title: "Repeating charges") {
            if rows.isEmpty { Text("No recurring charges detected.").foregroundStyle(Theme.muted) }
            else {
                Sub("\(active.count) active recurring charge\(active.count == 1 ? "" : "s"), about \(model.money.whole(perYear / 12)) a month. "
                    + (ups.isEmpty ? "None have gone up in price." :
                        "\(ups.count == 1 ? "One has" : "\(ups.count) have") gone up in price since \(ups.count == 1 ? "it" : "they") first appeared: \(ups.map { niceName($0["name"].str) }.joined(separator: ", "))."))
                ForEach(rows.indices, id: \.self) { i in
                    let r = rows[i]
                    let nm = niceName(r["name"].str)
                    let moved = abs(r["change"].num) >= max(1, r["first_amount"].num * 0.03)
                    let status = r["status"].str.hasPrefix("next ~") ? "next around " + Months.label(String(r["status"].str.dropFirst(6)), withYear: true)
                        : r["status"].str == "stopped?" ? "may have stopped" : r["status"].str
                    HStack(alignment: .top, spacing: 12) {
                        MerchantBadge(name: nm)
                        VStack(alignment: .leading, spacing: 2) {
                            Text(nm).font(.callout.weight(.semibold))
                            Text([r["group"].string, r["freq"].string, status.isEmpty ? nil : status].compactMap { $0 }.joined(separator: " · "))
                                .font(.caption).foregroundStyle(Theme.muted)
                            if moved {
                                Text("\(r["change"].num > 0 ? "▲ +" : "▼ −")\(model.money.exact(abs(r["change"].num))) since \(Months.label(Months.key(r["first_date"].str), withYear: true))")
                                    .font(.caption).foregroundStyle(r["change"].num > 0 ? Theme.critical : Theme.good)
                            }
                        }
                        Spacer()
                        VStack(alignment: .trailing, spacing: 2) {
                            Text(model.money.exact(r["typical"].num)).font(.callout.weight(.semibold)).monospacedDigit()
                            Text("\(model.money.whole(r["per_year"].num))/yr").font(.caption).foregroundStyle(Theme.muted)
                        }
                    }
                    .opacity(r["status"].str == "stopped?" ? 0.55 : 1)
                }
                Divider()
                HStack { Text("Total (active)").bold(); Spacer(); Text("\(model.money.whole(perYear / 12))/mo · \(model.money.whole(perYear))/yr").bold().monospacedDigit() }
            }
        }
    }
}

struct AIUsageCard: View {
    @Environment(AppModel.self) private var model
    @State private var sp: JSON = .null
    @State private var error: String?

    var body: some View {
        Card(title: "AI usage this month") {
            if sp.isNull { if let error { ErrorLine(text: error) } else { ProgressView() } }
            else if sp["free"].truthy { Sub("Free: the AI runs on the server's own network, so there's nothing to count.") }
            else {
                let money = model.money
                HStack(alignment: .firstTextBaseline) {
                    Text(money.exact(sp["spent"].num)).font(.title2.bold()).monospacedDigit()
                    if sp["budget"].truthy { Text("of \(money.whole(sp["budget"].num))").foregroundStyle(Theme.muted) }
                }
                if sp["budget"].truthy {
                    let pct = min(1, sp["spent"].num / max(0.01, sp["budget"].num))
                    ProgressView(value: pct).tint(sp["exhausted"].truthy ? Theme.critical : sp["soft_capped"].truthy ? Theme.warning : Theme.accent)
                }
                let parts = ["Ask tab \(money.exact(sp["ask"].num))", "suggestions and reviews \(money.exact(sp["other"].num))", "last month \(money.exact(sp["last_month"].num))"]
                    + (sp["exhausted"].truthy ? ["budget used up: AI is paused until the 1st"] : sp["soft_capped"].truthy ? ["past 80%: answers stay on the quicker model unless you tick Deep analysis"] : [])
                Sub(parts.joined(separator: " · "))
            }
        }
        .task { do { sp = try await model.get("/api/ai-spend") } catch { self.error = message(error) } }
    }
}

// MARK: Transactions

struct TransactionsView: View {
    enum Part: String, CaseIterable { case list = "Transactions", tidy = "Fix categories", rules = "My categories and renames" }
    @Environment(AppModel.self) private var model
    @Environment(SharedFilters.self) private var shared
    @State private var part: Part = .list
    @State private var limit = 100
    @State private var selecting = false
    @State private var selected = Set<String>()
    @State private var editing: Txn?
    @State private var splitting: Txn?
    @State private var splitNext: Txn?
    @State private var bulk = false

    var body: some View {
        @Bindable var shared = shared
        Page(title: "Transactions") {
            NeedsData { d, l in
                if model.canEdit { PillPicker(options: Part.allCases.map { ($0, $0.rawValue) }, selection: $part) }
                switch part {
                case .list: list(d, l)
                case .tidy: TidyCard(); DuplicatesCard()
                case .rules: RulesCard()
                }
            }
        }
        // "Split…" in the rename sheet closes it, then opens the split sheet (one sheet at a time).
        .sheet(item: $editing, onDismiss: { if let t = splitNext { splitNext = nil; splitting = t } }) { t in
            RenameSheet(txn: t, onSplit: { splitNext = t; editing = nil }).environment(model)
        }
        .sheet(item: $splitting) { t in SplitSheet(txn: t).environment(model) }
        .sheet(isPresented: $bulk) { BulkSheet(ids: Array(selected)) { selected.removeAll(); selecting = false }.environment(model) }
    }

    @ViewBuilder private func list(_ d: Dashboard, _ l: Ledger) -> some View {
        @Bindable var shared = shared
        FilterBar(filters: $shared.filters)
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                Image(systemName: "magnifyingglass").foregroundStyle(Theme.muted)
                TextField("Search descriptions", text: $shared.search.query).textFieldStyle(.plain)
            }.padding(10).background(Theme.surface, in: RoundedRectangle(cornerRadius: 12))
            HStack {
                Picker("Category", selection: $shared.search.category) {
                    Text("All categories").tag(String?.none)
                    ForEach(l.spendCategories, id: \.self) { Text($0).tag(Optional($0)) }
                }.labelsHidden().fixedSize()
                Toggle("Show transfers", isOn: $shared.search.showTransfers).fixedSize()
                Spacer()
            }
            HStack {
                amountField("Min amount", value: $shared.search.min)
                amountField("Max amount", value: $shared.search.max)
                Spacer()
                if model.canEdit {
                    Button(selecting ? "Done" : "Select") { selecting.toggle(); if !selecting { selected.removeAll() } }
                }
            }
        }
        let rows = l.matching(shared.filters, shared.search)
        let total = rows.filter { $0.flow == "spend" }.reduce(0) { $0 + $1.amount }
        let months = l.rangeMonths(shared.filters)
        Sub("\(rows.count.formatted()) transactions\(shared.search.category.map { " in \($0)" } ?? "") · \(months.first.map { Months.label($0, withYear: true) + " – today" } ?? "") · spending total \(model.money.exact(total))")
        let hidden = l.hiddenTransfers(shared.filters, shared.search)
        if hidden > 0 {
            HStack {
                Sub("\(hidden) matching transfer\(hidden == 1 ? "" : "s") between your accounts (like card payments) \(hidden == 1 ? "is" : "are") hidden.")
                Button("Show them") { shared.search.showTransfers = true }
            }
        }
        if selecting && !selected.isEmpty {
            HStack {
                Text("\(selected.count) selected").bold()
                Spacer()
                Button("Change…") { bulk = true }.buttonStyle(.borderedProminent).tint(Theme.accent)
                Button("Clear") { selected.removeAll() }
            }.padding(12).cardBackground()
        }
        if rows.isEmpty { Text("No matching transactions.").foregroundStyle(Theme.muted).padding(.top, 20).frame(maxWidth: .infinity) }
        LazyVStack(spacing: 0) {
            ForEach(rows.prefix(limit)) { t in
                TxnRow(t: t, account: l.account(t.account), selecting: selecting, selected: selected.contains(t.id)) {
                    if selecting { if t.splitOf == nil { if selected.contains(t.id) { selected.remove(t.id) } else { selected.insert(t.id) } } }
                    else if model.canEdit { editing = t }
                }
                .contextMenu { if model.canEdit { menu(t) } }
                Divider().padding(.leading, 60)
            }
        }.padding(.vertical, 4).cardBackground()
        if rows.count > limit {
            Button("Show more (\(rows.count - limit) left)") { limit += 200 }.frame(maxWidth: .infinity)
        }
    }

    @ViewBuilder private func menu(_ t: Txn) -> some View {
        Button(t.ruleId == nil ? "Rename or recategorize…" : "Edit rename or category…") { editing = t }
        if t.flow == "spend" && !t.pending { Button(t.splitOf == nil ? "Split…" : "Edit split…") { splitting = t } }
    }

    private func amountField(_ title: String, value: Binding<Double?>) -> some View {
        TextField(title, text: Binding(get: { formatPlain(value.wrappedValue) }, set: { value.wrappedValue = amountValue($0).map(abs) }))
            .frame(maxWidth: 120)
            #if os(iOS)
            .keyboardType(.decimalPad)
            #endif
            .textFieldStyle(.roundedBorder)
    }
}

struct TxnRow: View {
    @Environment(AppModel.self) private var model
    let t: Txn
    let account: Account?
    var selecting = false
    var selected = false
    let tap: () -> Void

    var body: some View {
        Button(action: tap) {
            HStack(spacing: 12) {
                if selecting {
                    Image(systemName: selected ? "checkmark.circle.fill" : "circle").foregroundStyle(t.splitOf != nil ? Theme.muted.opacity(0.4) : Theme.accent)
                }
                MerchantBadge(name: t.name)
                VStack(alignment: .leading, spacing: 2) {
                    HStack(spacing: 6) {
                        Text(niceName(t.name)).font(.callout.weight(.semibold)).lineLimit(1)
                        if t.pending { tag("pending") }
                        if let f = Ledger.flowTag[t.flow] { tag(t.flow == "invest" && t.group == "Savings" ? "saved" : f) }
                    }
                    let category = t.parts.isEmpty ? t.group.map { $0 + (t.originalGroup != nil ? " ✎" : "") } : "\(t.parts.count) categories"
                    let parts: [String?] = [dayLabel(t.date), category, account.map { "\($0.name) ··\($0.mask ?? "")" }, t.cardMember]
                    Text(parts.compactMap { $0 }.joined(separator: " · ")).font(.caption).foregroundStyle(Theme.muted).lineLimit(1)
                    if !t.parts.isEmpty {
                        // A split purchase is one row; its parts on a short line under it (and in full on hover, on a Mac).
                        Text(t.parts.map { "\($0.group ?? "") \(model.money.exact(abs($0.amount)))" }.joined(separator: " · "))
                            .font(.caption).foregroundStyle(Theme.accentInk).lineLimit(2)
                            .help(t.parts.map { "\($0.group ?? ""): \(model.money.exact(abs($0.amount)))" + ($0.splitNote.map { " (\($0))" } ?? "") }.joined(separator: "\n"))
                    } else if let si = t.splitIndex, let sn = t.splitCount {
                        Text("split \(si + 1)/\(sn)" + (t.splitNote.map { " · \($0)" } ?? "") + " of \(model.money.exact(abs(t.splitTotal ?? 0)))").font(.caption).foregroundStyle(Theme.accentInk)
                    }
                    if t.splitStale { Text("split needs updating").font(.caption).foregroundStyle(Theme.critical) }
                    if let on = t.originalName { Text("Original: \(on)").font(.caption2).foregroundStyle(Theme.muted).lineLimit(1) }
                }
                Spacer(minLength: 8)
                Text((t.amount > 0 ? "−" : "+") + model.money.exact(abs(t.amount))).font(.callout.weight(.semibold)).monospacedDigit()
                    .foregroundStyle(t.amount > 0 ? Color.primary : Theme.good)
            }
            .padding(.horizontal, 14).padding(.vertical, 10)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityElement(children: .combine)
    }

    private func tag(_ s: String) -> some View {
        Text(s).font(.caption2.weight(.semibold)).padding(.horizontal, 6).padding(.vertical, 2).background(Theme.surface2, in: Capsule()).foregroundStyle(Theme.muted)
    }
}

/// The categories someone can pick (the server's list, as the web page loads from /api/merchant-rules).
@MainActor @Observable final class CategoryChoices {
    var list: [String] = []
    func load(_ model: AppModel) async {
        if let r = try? await model.get("/api/merchant-rules") { list = r["categories"].array.map(\.str) }
    }
}

struct CategoryPicker: View {
    let title: String
    let choices: [String]
    @Binding var value: String       // "" for none, "__new__" for a new one
    @Binding var newName: String
    var noneLabel = "Keep as it is"
    var body: some View {
        Picker(title, selection: $value) {
            Text(noneLabel).tag("")
            ForEach(choices, id: \.self) { Text($0).tag($0) }
            Text("＋ New category…").tag("__new__")
        }
        if value == "__new__" { TextField("New category name", text: $newName) }
    }
}

struct RenameSheet: View {
    @Environment(AppModel.self) private var model
    @Environment(\.dismiss) private var dismiss
    let txn: Txn
    var onSplit: (() -> Void)? = nil
    @State private var name = ""
    @State private var scope = "merchant"
    @State private var category = ""
    @State private var newCategory = ""
    @State private var choices = CategoryChoices()
    @State private var error: String?

    private var orig: String { txn.originalName ?? txn.name }
    private var target: Txn {   // a split part is edited through the whole transaction
        guard let whole = txn.splitOf, let t = model.dashboard?.txns.first(where: { $0.id == whole }) else { return txn }
        return t
    }

    var body: some View {
        let same = model.dashboard?.txns.filter { ($0.originalName ?? $0.name).lowercased() == orig.lowercased() }.count ?? 1
        NavigationStack {
            Form {
                Section {
                    Text(orig).font(.headline)
                    if !txn.raw.isEmpty && txn.raw != orig { Text("Bank description: \(txn.raw)").font(.caption).foregroundStyle(Theme.muted) }
                }
                Section("Name") { TextField("Leave blank to keep “\(orig)”", text: $name) }
                Section("Category") {
                    CategoryPicker(title: "Category", choices: choices.list, value: $category, newName: $newCategory,
                                   noneLabel: "Keep original category (\(txn.originalGroup ?? txn.group ?? ""))")
                }
                Section("Apply to") {
                    Picker("Apply to", selection: $scope) {
                        Text("All \(same) transaction\(same == 1 ? "" : "s") from “\(orig)”").tag("merchant")
                        Text("Only this one (\(txn.date), \(model.money.exact(abs(txn.amount))))").tag("transaction")
                    }.pickerStyle(.inline).labelsHidden()
                }
                if let onSplit, txn.flow == "spend" && !txn.pending {
                    Section {
                        Button(txn.splitOf == nil ? "Split…" : "Edit split…", action: onSplit)
                    } footer: { Text("Divide it across categories, like part gifts and part household.") }
                }
                if txn.ruleId != nil {
                    Section { AsyncButton(role: .destructive) { await remove() } label: { Text("Go back to the bank's name and category") } }
                }
                ErrorLine(text: error)
            }
            .formStyle(.grouped)
            .navigationTitle("Rename or recategorize")
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() } }
                ToolbarItem(placement: .confirmationAction) { AsyncButton { await save() } label: { Text("Save") } }
            }
            .task {
                name = txn.originalName != nil ? txn.name : ""
                scope = txn.ruleScope == "transaction" ? "transaction" : "merchant"
                category = txn.ruleCategory ?? ""
                await choices.load(model)
            }
        }
        #if os(macOS)
        .frame(minWidth: 480, minHeight: 520)
        #endif
    }

    private func save() async {
        error = nil
        let n = name.trimmingCharacters(in: .whitespaces)
        var cat = category
        do {
            if cat == "__new__" {
                cat = newCategory.trimmingCharacters(in: .whitespaces)
                guard !cat.isEmpty else { error = "Type a name for the new category."; return }
                try await model.change("/api/categories/save", ["name": .string(cat)], refresh: false)
            }
            if n.isEmpty && cat.isEmpty {
                if let rid = txn.ruleId { try await model.change("/api/merchant-rules/delete", ["id": .of(rid)]); dismiss(); return }
                error = "Enter a name, pick a category, or both."; return
            }
            // Changing the scope replaces the old rule rather than leaving both.
            if let rid = txn.ruleId, (txn.ruleScope == "transaction" ? "transaction" : "merchant") != scope {
                try await model.change("/api/merchant-rules/delete", ["id": .of(rid)], refresh: false)
            }
            try await model.change("/api/merchant-rules/save", ["match_type": .string(scope), "match": .string(scope == "merchant" ? orig : target.id),
                                                                "custom_name": .string(n), "category": .string(cat)])
            dismiss()
        } catch { self.error = "Couldn't save: " + message(error) }
    }

    private func remove() async {
        guard let rid = txn.ruleId else { return }
        do { try await model.change("/api/merchant-rules/delete", ["id": .of(rid)]); dismiss() }
        catch { self.error = "Couldn't remove: " + message(error) }
    }
}

struct SplitSheet: View {
    struct PartRow: Identifiable { let id = UUID(); var category = ""; var amount = ""; var note = "" }
    @Environment(AppModel.self) private var model
    @Environment(\.dismiss) private var dismiss
    let txn: Txn
    @State private var parts: [PartRow] = []
    @State private var choices = CategoryChoices()
    @State private var error: String?

    private var wholeId: String { txn.splitOf ?? txn.id }
    private var total: Double { txn.splitOf != nil ? (txn.splitTotal ?? txn.amount) : txn.amount }
    private var existing: [Txn] { txn.splitOf == nil ? [] : (model.dashboard?.txns ?? []).filter { $0.splitOf == wholeId }.sorted { ($0.splitIndex ?? 0) < ($1.splitIndex ?? 0) } }
    private var left: Double { ((abs(total) - parts.reduce(0) { $0 + (amountValue($1.amount) ?? 0) }) * 100).rounded() / 100 }

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    Text(niceName(txn.name)).font(.headline)
                    Text("\(dayLabel(txn.date)) · \(model.money.exact(abs(total)))\(total < 0 ? " refund" : "")").foregroundStyle(Theme.muted)
                }
                ForEach($parts) { $p in
                    Section {
                        Picker("Category", selection: $p.category) {
                            Text("Category…").tag("")
                            ForEach(cats, id: \.self) { Text($0).tag($0) }
                        }
                        MoneyField(title: "Amount", value: $p.amount)
                            .onChange(of: p.amount) { _, new in
                                if parts.count == 2, let i = parts.firstIndex(where: { $0.id != p.id }) {   // the other part takes the rest
                                    parts[i].amount = String(format: "%.2f", max(0, abs(total) - (amountValue(new) ?? 0)))
                                }
                            }
                        TextField("Note (optional), e.g. household", text: $p.note)
                        if parts.count > 2 { Button("Remove this part", role: .destructive) { parts.removeAll { $0.id == p.id } } }
                    }
                }
                Section {
                    if parts.count < 10 { Button("Add a part") { parts.append(PartRow()) } }
                    Text(left == 0 ? "Adds up to \(model.money.exact(abs(total)))." : left > 0 ? "\(model.money.exact(left)) still to assign." : "\(model.money.exact(-left)) over the total.")
                        .foregroundStyle(left == 0 ? Theme.good : Theme.critical)
                    if !existing.isEmpty {
                        AsyncButton(role: .destructive) {
                            do { try await model.change("/api/splits/delete", ["transaction_id": .string(wholeId)]); dismiss() }
                            catch { self.error = "Couldn't remove: " + message(error) }
                        } label: { Text("Remove the split") }
                    }
                }
                ErrorLine(text: error)
            }
            .formStyle(.grouped)
            .navigationTitle("Split transaction")
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() } }
                ToolbarItem(placement: .confirmationAction) { AsyncButton { await save() } label: { Text("Save") } }
            }
            .task {
                if existing.isEmpty { parts = [PartRow(category: txn.group ?? "", amount: String(format: "%.2f", abs(txn.amount))), PartRow()] }
                else { parts = existing.map { PartRow(category: $0.group ?? "", amount: String(format: "%.2f", abs($0.amount)), note: $0.splitNote ?? "") } }
                await choices.load(model)
            }
        }
        #if os(macOS)
        .frame(minWidth: 480, minHeight: 560)
        #endif
    }

    private var cats: [String] {
        let base = choices.list.isEmpty ? Array(Set((model.dashboard?.txns ?? []).compactMap(\.group))).sorted() : choices.list
        return base.filter { !["Income", "Transfers in", "Loan disbursements"].contains($0) }
    }

    private func save() async {
        let values = parts.map { (category: $0.category, amount: ((amountValue($0.amount) ?? 0) * 100).rounded() / 100, note: $0.note.trimmingCharacters(in: .whitespaces)) }
        guard values.count >= 2 else { error = "Add at least two parts."; return }
        guard values.allSatisfy({ !$0.category.isEmpty && $0.amount > 0 }) else { error = "Each part needs a category and an amount."; return }
        guard Int((values.reduce(0) { $0 + $1.amount } * 100).rounded()) == Int((abs(total) * 100).rounded()) else {
            error = "The parts must add up to the transaction amount."; return
        }
        let sign: Double = total < 0 ? -1 : 1
        do {
            try await model.change("/api/splits/save", ["transaction_id": .string(wholeId),
                "parts": .array(values.map { ["category": .string($0.category), "amount": .number(sign * $0.amount), "note": .string($0.note)] })])
            dismiss()
        } catch { self.error = "Couldn't save: " + message(error) }
    }
}

struct BulkSheet: View {
    @Environment(AppModel.self) private var model
    @Environment(\.dismiss) private var dismiss
    let ids: [String]
    var done: () -> Void
    @State private var name = ""
    @State private var category = ""
    @State private var newCategory = ""
    @State private var choices = CategoryChoices()
    @State private var error: String?

    var body: some View {
        NavigationStack {
            Form {
                Section { Text("\(ids.count) selected").font(.headline) }
                Section("Category") { CategoryPicker(title: "Category", choices: choices.list, value: $category, newName: $newCategory, noneLabel: "Don't change") }
                Section("Name") { TextField("New name (optional)", text: $name) }
                Section {
                    AsyncButton(role: .destructive) {
                        do { try await model.change("/api/merchant-rules/bulk-delete", ["transaction_ids": .array(ids.map(JSON.string))]); done(); dismiss() }
                        catch { self.error = message(error) }
                    } label: { Text("Go back to the bank's names and categories") }
                }
                ErrorLine(text: error)
            }
            .formStyle(.grouped)
            .navigationTitle("Change selected")
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() } }
                ToolbarItem(placement: .confirmationAction) { AsyncButton { await apply() } label: { Text("Apply") } }
            }
            .task { await choices.load(model) }
        }
        #if os(macOS)
        .frame(minWidth: 440, minHeight: 380)
        #endif
    }

    private func apply() async {
        var cat = category
        let n = name.trimmingCharacters(in: .whitespaces)
        if cat == "__new__" {
            cat = newCategory.trimmingCharacters(in: .whitespaces)
            guard !cat.isEmpty else { error = "Type a name for the new category."; return }
        }
        guard !cat.isEmpty || !n.isEmpty else { error = "Pick a category, enter a name, or both."; return }
        do {
            if category == "__new__" { try await model.change("/api/categories/save", ["name": .string(cat)], refresh: false) }
            try await model.change("/api/merchant-rules/bulk", ["transaction_ids": .array(ids.map(JSON.string)), "category": .string(cat), "custom_name": .string(n)])
            done(); dismiss()
        } catch { self.error = message(error) }
    }
}

struct DuplicatesCard: View {
    @Environment(AppModel.self) private var model
    @State private var found: JSON = .null
    @State private var skipped = Set<Int>()
    @State private var error: String?

    var body: some View {
        let pairs = found["pairs"].array
        Group {
            if model.canEdit && !pairs.isEmpty {
                Card(title: "Possible duplicates") {
                    Sub("The same purchase seen twice: the same amount within two days, with the same word in the name, in accounts that come from different places (an imported file and a bank connection, for instance). Merging keeps the bank connection's copy and stops the other from counting as spending. Undo (My categories and renames) takes it back.")
                    ForEach(Array(pairs.enumerated()), id: \.offset) { i, p in
                        HStack(alignment: .top) {
                            Toggle("", isOn: Binding(get: { !skipped.contains(i) }, set: { if $0 { skipped.remove(i) } else { skipped.insert(i) } }))
                                .labelsHidden().toggleStyle(.checkboxOrSwitch)
                            VStack(alignment: .leading, spacing: 2) {
                                Text("Keep: " + line(p["keep"])).font(.callout)
                                Text("Merge away: " + line(p["drop"])).font(.caption).foregroundStyle(Theme.muted)
                            }
                        }
                    }
                    let chosen = pairs.enumerated().filter { !skipped.contains($0.offset) }.map(\.element)
                    AsyncButton {
                        do {
                            _ = try await model.change("/api/duplicates/merge", ["pairs": .array(chosen.map { ["keep": $0["keep"]["id"], "drop": $0["drop"]["id"]] })])
                            skipped = []; error = nil; await load()
                        } catch { self.error = "Couldn't merge: " + message(error) }
                    } label: { Text("Merge \(chosen.count) selected") }.buttonStyle(.borderedProminent).tint(Theme.accent).disabled(chosen.isEmpty)
                    ErrorLine(text: error)
                }
            }
        }
        .task { await load() }
    }

    private func line(_ t: JSON) -> String {
        "\(t["date"].str) · \(t["name"].str) · \(model.money.exact(abs(t["amount"].num))) · \(t["account"].str)"
    }

    private func load() async { found = (try? await model.get("/api/duplicates")) ?? .null }
}

struct TidyCard: View {
    @Environment(AppModel.self) private var model
    @State private var tidy: JSON = .null
    @State private var picks: [String: String] = [:]   // merchant -> category
    @State private var why: [String: String] = [:]
    @State private var checked = Set<String>()
    @State private var asked = Set<String>()
    @State private var showAll = false
    @State private var status: String?
    @State private var error: String?

    var body: some View {
        Group {
        Card(title: "Fix categories") {
            Sub("Merchants still in “Other”. Pick a category for each and apply; it works like a rename rule, for all their transactions.")
            if tidy.isNull { ProgressView() }
            let list = tidy["merchants"].array
            let cats = tidy["categories"].array.map(\.str)
            if !tidy.isNull && list.isEmpty { Text("Nothing left in “Other”.").foregroundStyle(Theme.muted) }
            ForEach((showAll ? list : Array(list.prefix(40))), id: \.self) { m in
                let name = m["merchant"].str
                HStack(alignment: .top) {
                    Toggle("", isOn: Binding(get: { checked.contains(name) }, set: { if $0 { checked.insert(name) } else { checked.remove(name) } }))
                        .labelsHidden().toggleStyle(.checkboxOrSwitch)
                    VStack(alignment: .leading, spacing: 2) {
                        Text(name).font(.callout.weight(.semibold))
                        Text("\(m["count"].int ?? 0) transaction\(m["count"].int == 1 ? "" : "s") · \(model.money.whole(m["total"].num))" + (m["cards"].array.isEmpty ? "" : " · " + m["cards"].array.map(\.str).joined(separator: ", ")))
                            .font(.caption).foregroundStyle(Theme.muted)
                        if let w = why[name] { Text(w).font(.caption2).foregroundStyle(Theme.muted) }
                    }
                    Spacer()
                    Picker("Category", selection: Binding(get: { picks[name] ?? "" }, set: { v in
                        picks[name] = v.isEmpty ? nil : v; why[name] = v.isEmpty ? nil : "Your choice"
                        if v.isEmpty { checked.remove(name) } else { checked.insert(name) }
                    })) {
                        Text("Choose…").tag("")
                        ForEach(cats, id: \.self) { Text($0).tag($0) }
                    }.labelsHidden().fixedSize()
                }
            }
            if list.count > 40 && !showAll { Button("Show all \(list.count)") { showAll = true } }
            if !list.isEmpty {
                let ready = list.map { $0["merchant"].str }.filter { checked.contains($0) && picks[$0] != nil }
                let missing = list.map { $0["merchant"].str }.filter { picks[$0] == nil && !asked.contains($0) }
                HStack {
                    AsyncButton {
                        do { try await model.change("/api/tidy/apply", ["items": .array(ready.map { ["merchant": .string($0), "category": .string(picks[$0]!)] })]); await load() }
                        catch { self.error = "Couldn't apply: " + message(error) }
                    } label: { Text("Apply \(ready.count) selected") }.buttonStyle(.borderedProminent).tint(Theme.accent).disabled(ready.isEmpty)
                    if tidy["ai"].truthy && !missing.isEmpty {
                        AsyncButton { await ask(missing) } label: { Text("Suggest the other \(missing.count) with \(model.aiName)") }
                    }
                }
            }
            if let status { Sub(status) }
            ErrorLine(text: error)
        }
        let splits = tidy["splits"].array
        if !splits.isEmpty {
            Card(title: "Split broad categories") {
                Sub("Turn a broad category into smaller ones, for every transaction it covers. You can undo it.")
                ForEach(splits, id: \.self) { sp in
                    VStack(alignment: .leading, spacing: 4) {
                        HStack {
                            Text(sp["parent"].str + (sp["enabled"].truthy ? " (split)" : "")).font(.callout.weight(.semibold))
                            Spacer()
                            AsyncButton {
                                do { try await model.change("/api/tidy/split", ["parent": sp["parent"], "enabled": .bool(!sp["enabled"].truthy)]); await load() }
                                catch { self.error = message(error) }
                            } label: { Text(sp["enabled"].truthy ? "Undo split" : "Split") }
                        }
                        Text("→ " + sp["children"].array.map { "\($0["name"].str) \(model.money.whole($0["last12"].num))" }.joined(separator: " · "))
                            .font(.caption).foregroundStyle(Theme.muted)
                    }
                }
            }
        }

        }
        .task { await load() }
    }

    private func load() async {
        do {
            tidy = try await model.get("/api/tidy")
            picks = [:]; why = [:]; checked = []
            for m in tidy["merchants"].array where !m["suggested"].isNull {
                picks[m["merchant"].str] = m["suggested"].str; why[m["merchant"].str] = m["why"].string; checked.insert(m["merchant"].str)
            }
        } catch { self.error = message(error) }
    }

    private func ask(_ missing: [String]) async {
        do {
            let res = try await model.change("/api/tidy/ai", ["merchants": .array(missing.map(JSON.string))], refresh: false)
            var n = 0
            for m in missing {
                asked.insert(m)
                let s = res["suggestions"][m]
                guard !s.isNull else { continue }
                n += 1
                picks[m] = s["category"].str
                why[m] = s["confident"].truthy ? "AI suggestion" : "AI guess (not sure; check it)"
                if s["confident"].truthy { checked.insert(m) }
            }
            let cost = res["cost"].num
            status = "\(model.aiName.prefix(1).uppercased() + model.aiName.dropFirst()) suggested \(n) of \(missing.count)\(cost <= 0 ? "" : cost >= 0.01 ? " (about " + model.money.exact(cost) + ")" : " (under 1¢)"). Unsure guesses are left unticked."
        } catch { self.error = message(error) }
    }
}

struct RulesCard: View {
    @Environment(AppModel.self) private var model
    @State private var data: JSON = .null
    @State private var history: JSON = .null
    @State private var error: String?

    var body: some View {
        Group {
        Card(title: "Undo and redo") {
            Sub("Your last renames, category changes and splits. Undo takes the newest one back; Redo brings back what you just undid.")
            let undo = history["undo"].string, redo = history["redo"].string
            AsyncButton { await step("undo") } label: { Text("Undo" + (undo.map { ": \($0)" } ?? "")) }.disabled(undo == nil)
            AsyncButton { await step("redo") } label: { Text("Redo" + (redo.map { ": \($0)" } ?? "")) }.disabled(redo == nil)
            ForEach(history["entries"].array, id: \.self) { e in
                Text("\(e["undone"].truthy ? "(undone) " : "")\(e["summary"].str)\(e["by"].string.map { " · " + ($0.split(separator: "@").first.map(String.init) ?? $0) } ?? "")")
                    .font(.caption).foregroundStyle(Theme.muted)
            }
            ErrorLine(text: error)
        }
        Card(title: "Renamed and recategorized") {
            if data.isNull { ProgressView() }
            let rules = data["rules"].array
            if !data.isNull && rules.isEmpty { Text("No renamed merchants yet. Use Rename on any transaction.").foregroundStyle(Theme.muted) }
            ForEach(lines(rules), id: \.original) { line in
                let rule = line.rules[0]
                HStack(alignment: .top) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text(rule["custom_name"].string.flatMap { $0.isEmpty ? nil : $0 } ?? "(name unchanged)").font(.callout.weight(.semibold))
                        Text(line.original).font(.caption).foregroundStyle(Theme.muted)
                        Text([rule["category"].string.flatMap { $0.isEmpty ? nil : $0 } ?? "—", rule["created_by"].str.split(separator: "@").first.map(String.init)].compactMap { $0 }.joined(separator: " · "))
                            .font(.caption).foregroundStyle(Theme.muted)
                    }
                    Spacer()
                    AsyncButton(role: .destructive) {
                        do { try await model.change("/api/merchant-rules/bulk-delete", ["rule_ids": .array(line.rules.map { $0["id"] })]); await load() }
                        catch { self.error = message(error) }
                    } label: { Text("Remove") }
                }
            }
            ErrorLine(text: error)
        }
        Card(title: "Your categories") {
            let custom = data["custom_categories"].array
            if custom.isEmpty { Sub("None yet. Choose “＋ New category…” when changing a category.") }
            ForEach(custom, id: \.self) { c in
                HStack {
                    Text(c["name"].str)
                    if let n = c["used_by"].int, n > 0 { Text("· used by \(n) rule\(n == 1 ? "" : "s")").foregroundStyle(Theme.muted) }
                    Spacer()
                    if !(c["used_by"].int.map { $0 > 0 } ?? false) {
                        AsyncButton(role: .destructive) {
                            do { try await model.change("/api/categories/delete", ["name": c["name"]]); await load() }
                            catch { self.error = message(error) }
                        } label: { Text("Remove") }
                    }
                }
            }
        }

        }
        .task { await load() }
    }

    private func load() async {
        do { data = try await model.get("/api/merchant-rules"); history = try await model.get("/api/edit-history") } catch { self.error = message(error) }
    }

    private func step(_ kind: String) async {
        do { try await model.change("/api/edit-history/" + kind, [:]); error = nil; await load() } catch { self.error = message(error) }
    }

    /// Merchant-wide rules one per line; per-transaction rules grouped by merchant and change, as on the web page.
    private func lines(_ rules: [JSON]) -> [(rules: [JSON], original: String)] {
        let byId = Dictionary((model.dashboard?.txns ?? []).map { ($0.id, $0) }, uniquingKeysWith: { a, _ in a })
        var out = rules.filter { $0["match_type"].str == "merchant" }.map { (rules: [$0], original: $0["match"].str) }
        var groups: [(key: String, merchant: String, one: Txn?, rules: [JSON])] = []
        for r in rules where r["match_type"].str == "transaction" {
            let t = byId[r["match"].str]
            let merchant = t.map { $0.originalName ?? $0.name } ?? "(transaction no longer listed)"
            let key = [merchant, r["custom_name"].str, r["category"].str].joined(separator: "\u{0}")
            if let i = groups.firstIndex(where: { $0.key == key }) { groups[i].rules.append(r) } else { groups.append((key, merchant, t, [r])) }
        }
        for g in groups {
            let n = g.rules.count
            out.append((g.rules, n == 1 && g.one != nil ? "\(g.merchant) (only \(g.one!.date), \(model.money.exact(abs(g.one!.amount))))" : "\(g.merchant) (\(n) selected transactions)"))
        }
        return out
    }
}

extension ToggleStyle where Self == DefaultToggleStyle {
    static var checkboxOrSwitch: DefaultToggleStyle { .automatic }
}

// MARK: Cash flow

struct CashFlowView: View {
    @Environment(AppModel.self) private var model
    @Environment(SharedFilters.self) private var shared
    @State private var showAssumptions = false

    var body: some View {
        @Bindable var shared = shared
        Page(title: "Cash flow") {
            NeedsData { d, l in
                forecast(d)
                FilterBar(filters: $shared.filters, showAccountAndMember: false)
                Sub("The date range applies here. The account and person filters don't: money in and out is for your checking account.")
                if let cf = l.cashFlow(shared.filters) { moneyInOut(cf) }
                else { Card(title: "Checking account cash flow") { Sub("No checking account linked.") } }
                whereItWent(l)
            }
        }
    }

    @ViewBuilder private func forecast(_ d: Dashboard) -> some View {
        let fc = model.data["forecast"]
        let m = model.money
        Card(title: "Checking balance forecast: next 5 weeks") {
            if fc.isNull { Sub("No checking account to forecast.") }
            else {
                Sub("\(fc["account"].str): projected from today's \(m.exact(fc["start_balance"].num)) using paychecks, recurring bills, card autopays"
                    + (fc["daily_everyday_spending"].num > 0 ? " and typical everyday spending (about \(m.exact(fc["daily_everyday_spending"].num)) a day)" : "") + ". Estimates only.")
                if fc["below_threshold"].truthy {
                    Label("Projected to dip to \(m.whole(fc["low"]["balance"].num)) around \(dayLabel(fc["low"]["date"].str)), below your \(m.whole(fc["threshold"].num)) buffer. Moving money from savings beforehand would cover it.",
                          systemImage: "exclamationmark.triangle.fill").foregroundStyle(Theme.critical).font(.callout)
                }
                let days = fc["days"].array
                Chart {
                    ForEach(days.indices, id: \.self) { i in
                        LineMark(x: .value("Day", Dates.parse(days[i]["date"].str) ?? .now), y: .value("Balance", days[i]["balance"].num))
                            .interpolationMethod(.stepEnd).foregroundStyle(Theme.accent)
                        AreaMark(x: .value("Day", Dates.parse(days[i]["date"].str) ?? .now), y: .value("Balance", days[i]["balance"].num))
                            .interpolationMethod(.stepEnd).foregroundStyle(Theme.accent.opacity(0.1))
                    }
                    RuleMark(y: .value("Buffer", fc["threshold"].num)).foregroundStyle(Theme.critical.opacity(0.6)).lineStyle(StrokeStyle(lineWidth: 1, dash: [4, 4]))
                        .annotation(position: .top, alignment: .leading) { Text("buffer \(m.whole(fc["threshold"].num))").font(.caption2).foregroundStyle(Theme.muted) }
                }
                .chartYAxis { AxisMarks { v in AxisGridLine(); AxisValueLabel { if let x = v.as(Double.self) { Text(m.compact(x)) } } } }
                .frame(height: 200)
                .accessibilityLabel("Projected checking balance")
                DisclosureGroup("Assumptions", isExpanded: $showAssumptions) {
                    VStack(alignment: .leading, spacing: 4) { ForEach(fc["assumptions"].array, id: \.self) { Text("• " + $0.str).font(.caption) } }
                }.tint(Theme.accentInk)
                let events = fc["events"].array
                if events.isEmpty { Sub("No paychecks or bills detected in the next 5 weeks.") }
                ForEach(events.indices, id: \.self) { i in
                    let e = events[i]
                    HStack {
                        VStack(alignment: .leading, spacing: 1) {
                            Text(niceName(e["name"].str) + (e["estimate"].truthy ? " (estimate)" : "")).font(.callout)
                            Text(dayLabel(e["date"].str)).font(.caption).foregroundStyle(Theme.muted)
                        }
                        Spacer()
                        VStack(alignment: .trailing, spacing: 1) {
                            Text((e["amount"].num > 0 ? "+" : "−") + m.exact(abs(e["amount"].num))).font(.callout.weight(.semibold)).monospacedDigit()
                                .foregroundStyle(e["amount"].num > 0 ? Theme.good : Color.primary)
                            Text(m.exact(e["balance_after"].num)).font(.caption).monospacedDigit()
                                .foregroundStyle(e["balance_after"].num < fc["threshold"].num ? Theme.critical : Theme.muted)
                        }
                    }
                }
            }
        }
    }

    @ViewBuilder private func whereItWent(_ l: Ledger) -> some View {
        let m = model.money
        Card(title: "Where your money went") {
            if let flow = l.moneyFlow(shared.filters) {
                Sub("\(m.whole(flow.income)) came in and \(m.whole(flow.spent)) went out, for the selected date range"
                    + (flow.left >= 0 ? ", leaving \(m.whole(flow.left))." : "; \(m.whole(flow.covered)) more went out than came in.")
                    + " All accounts; moves between your own accounts are not counted.")
                FlowDiagram(flow: flow, format: { m.whole($0) })
            } else { Sub("Needs some income and some spending in the selected date range.") }
        }
    }

    @ViewBuilder private func moneyInOut(_ cf: CashFlow) -> some View {
        let m = model.money
        Card(title: "Checking account cash flow") {
            Sub("\(cf.account.inst) · \(cf.account.name) ··\(cf.account.mask ?? ""), for the selected date range.")
            Chart {
                ForEach(cf.series.indices, id: \.self) { i in
                    LineMark(x: .value("Day", Dates.parse(cf.series[i].date) ?? .now), y: .value("Balance", cf.series[i].balance)).foregroundStyle(Theme.accent)
                    AreaMark(x: .value("Day", Dates.parse(cf.series[i].date) ?? .now), y: .value("Balance", cf.series[i].balance)).foregroundStyle(Theme.accent.opacity(0.1))
                }
            }
            .chartYAxis { AxisMarks { v in AxisGridLine(); AxisValueLabel { if let x = v.as(Double.self) { Text(m.compact(x)) } } } }
            .frame(height: 180)
            .accessibilityLabel("Checking balance over time")
            if let low = cf.low {
                Sub("\(m.whole(cf.totalIn)) in, \(m.whole(cf.totalOut)) out (net \(m.signed(cf.totalIn - cf.totalOut))). Lowest balance \(m.exact(low.balance)) on \(low.date). Paychecks covered \(cf.paychecksCover)% of what left the account.")
            }
        }
        LazyVGrid(columns: [GridItem(.adaptive(minimum: 300), spacing: 18, alignment: .top)], spacing: 18) {
            Card(title: "Money in") { Bars(rows: cf.ins, color: Theme.good, empty: "Nothing came in.") }
            Card(title: "Money out") { Bars(rows: cf.outs, color: Theme.spending, empty: "Nothing went out.") }
        }
    }
}

// MARK: Net worth and debt

struct DebtView: View {
    @Environment(AppModel.self) private var model

    var body: some View {
        Page(title: "Net worth and debt") {
            NeedsData { d, l in
                netWorth()
                debt()
                accounts(d, l)
            }
        }
    }

    @ViewBuilder private func netWorth() -> some View {
        let nw = model.data["net_worth"]
        let m = model.money
        if !nw.isNull {
            Card(title: "Net worth") {
                let tiles: [(String, Double)] = [("Net worth", nw["net"].num), ("Cash", nw["cash"].num), ("Investments", nw["investments"].num)]
                    + (nw["home_included"].truthy ? [("Home (estimate)", nw["home"].num)] : []) + [("Mortgage", nw["mortgage"].num), ("Other debt", nw["cards"].num + nw["loans"].num)]
                LazyVGrid(columns: [GridItem(.adaptive(minimum: 140), alignment: .leading)], alignment: .leading, spacing: 12) {
                    ForEach(tiles, id: \.0) { label, v in
                        VStack(alignment: .leading, spacing: 2) {
                            Text(label).font(.caption).foregroundStyle(Theme.muted)
                            Text((v < 0 ? "−" : "") + m.whole(abs(v))).font(.title3.bold()).monospacedDigit().foregroundStyle(label == "Net worth" && v < 0 ? Theme.critical : .primary)
                        }
                    }
                }
                let h = nw["history"].array
                Sub((nw["home_included"].truthy ? "" : "Your home's value isn't included; it can be added on the Household page. ")
                    + (h.count < 2 ? "History starts with today's snapshot; the chart fills in as daily syncs run." : "Daily snapshots since \(dayLabel(h[0]["date"].str))."))
                if h.count >= 2 {
                    Chart { ForEach(h.indices, id: \.self) { i in LineMark(x: .value("Day", Dates.parse(h[i]["date"].str) ?? .now), y: .value("Net worth", h[i]["net"].num)).foregroundStyle(Theme.accent) } }
                        .chartYAxis { AxisMarks { v in AxisGridLine(); AxisValueLabel { if let x = v.as(Double.self) { Text(m.compact(x)) } } } }
                        .frame(height: 160).accessibilityLabel("Net worth over time")
                }
            }
        }
    }

    @ViewBuilder private func debt() -> some View {
        let loans = model.data["loans"].array
        let m = model.money
        Card(title: "Debt") {
            if loans.isEmpty { Sub("No loans yet. Loans whose balances your bank doesn't send are added on the Household page, under Loans.") }
            ForEach(loans.indices, id: \.self) { i in
                let l = loans[i]
                let missing = Set(l["missing"].array.map(\.str))
                VStack(alignment: .leading, spacing: 3) {
                    HStack {
                        Text(l["name"].str).font(.callout.weight(.semibold))
                        Spacer()
                        Text(missing.contains("balance") ? "not added yet" : m.exact(l["balance"].num)).font(.callout.weight(.semibold)).monospacedDigit()
                    }
                    let rate = missing.contains("apr") ? "rate not added yet" : l["promo_ends"].truthy ? "0% until \(l["promo_ends"].str), then \(formatPlain(l["apr"].num))%" : "\(formatPlain(l["apr"].num))%"
                    let pay = l["payment"].truthy ? "\(m.exact(l["payment"].num))/mo" + (l["escrow"].truthy ? " (incl. \(m.whole(l["escrow"].num)) escrow)" : "") : "—"
                    Text("\(rate) · \(pay)").font(.caption).foregroundStyle(Theme.muted)
                    let payoff = l["paid_off"].truthy ? "paid off" : l["payoff"].truthy ? "paid off \(Months.label(l["payoff"].str, withYear: true))" : missing.isEmpty ? "never at this payment" : ""
                    let interest = [l["interest_per_month"].double.map { "interest \(m.exact($0))/mo" }, l["interest_left"].double.map { "\(m.whole($0)) interest left" }]
                    Text(([payoff] + interest.compactMap { $0 } + [l["balance_source"].str]).filter { !$0.isEmpty }.joined(separator: " · ")).font(.caption).foregroundStyle(Theme.muted)
                }
                Divider()
            }
            if !loans.isEmpty {
                HStack {
                    Text("Total").bold(); Spacer()
                    Text("\(m.whole(loans.reduce(0) { $0 + $1["balance"].num })) · \(m.whole(loans.reduce(0) { $0 + $1["payment"].num }))/mo").bold().monospacedDigit()
                }
            }
        }
    }

    @ViewBuilder private func accounts(_ d: Dashboard, _ l: Ledger) -> some View {
        let m = model.money
        Card(title: "Accounts") {
            ForEach(d.accounts) { a in
                VStack(alignment: .leading, spacing: 4) {
                    HStack {
                        VStack(alignment: .leading, spacing: 1) {
                            HStack(spacing: 6) {
                                Text("\(a.name) ··\(a.mask ?? "")").font(.callout.weight(.semibold))
                                if a.overdue == true { Pill(text: "Overdue", tone: .bad) }
                            }
                            Text([a.inst, kind(a)].filter { !$0.isEmpty }.joined(separator: " · ")).font(.caption).foregroundStyle(Theme.muted)
                        }
                        Spacer()
                        Text(a.balance.map { m.exact($0) } ?? "").font(.callout.weight(.semibold)).monospacedDigit()
                    }
                    if a.type == "credit" {
                        let bits = [a.limit.map { _ in "\(Int(min(1, (a.balance ?? 0) / max(1, a.limit!)) * 100))% of limit used" },
                                    a.stmt.map { "statement \(m.exact($0))" }, a.min.map { "minimum \(m.exact($0))" },
                                    a.due.map { "due \(dayLabel($0))" + ($0 < d.today ? " (past)" : "") }].compactMap { $0 }
                        if !bits.isEmpty { Text(bits.joined(separator: " · ")).font(.caption).foregroundStyle(Theme.muted) }
                        if let lim = a.limit { ProgressView(value: min(1, max(0, (a.balance ?? 0) / max(1, lim)))).tint(Theme.accent) }
                    }
                    UsedByPicker(account: a, people: l.spentBy)
                }
                Divider()
            }
            let cash = d.accounts.filter { !$0.isDebt && $0.type != "investment" }.reduce(0) { $0 + ($1.balance ?? 0) }
            let owed = d.accounts.filter { $0.type == "credit" }.reduce(0) { $0 + ($1.balance ?? 0) }
            let invest = d.accounts.filter { $0.type == "investment" }.reduce(0) { $0 + ($1.balance ?? 0) }
            let loans = d.accounts.filter { $0.type == "loan" }.reduce(0) { $0 + ($1.balance ?? 0) }
            total("Cash", cash); total("Owed on cards", owed)
            if invest != 0 { total("Investments", invest) }
            if loans != 0 { total("Owed on linked loans", loans) }
        }
    }

    private func total(_ label: String, _ v: Double) -> some View {
        HStack { Text(label).bold(); Spacer(); Text(model.money.exact(v)).bold().monospacedDigit() }
    }

    private func kind(_ a: Account) -> String {
        let t = (a.subtype ?? a.type).replacingOccurrences(of: "_", with: " ")
        return t.prefix(1).uppercased() + t.dropFirst()
    }
}

/// Who uses an account (feeds the Spent by filter). Cards that say whose card made each charge need no setting.
struct UsedByPicker: View {
    @Environment(AppModel.self) private var model
    let account: Account
    let people: [String]
    @State private var value = ""
    @State private var error: String?

    var body: some View {
        if account.usedBy == "card" { Text("Used by each card member").font(.caption).foregroundStyle(Theme.muted) }
        else if model.canEdit && people.count > 1 {
            HStack {
                Picker("Used by", selection: $value) { ForEach(people, id: \.self) { Text($0).tag($0) } }
                    .fixedSize()
                    .onChange(of: value) { old, new in
                        guard !old.isEmpty, new != account.usedBy else { return }
                        Task {
                            do { try await model.change("/api/accounts/used-by", ["account_id": .string(account.id), "used_by": .string(new)]) }
                            catch { self.error = message(error); value = account.usedBy ?? "" }
                        }
                    }
                ErrorLine(text: error)
            }
            .task { value = account.usedBy ?? "Shared" }
        } else if let u = account.usedBy { Text("Used by \(u)").font(.caption).foregroundStyle(Theme.muted) }
    }
}
