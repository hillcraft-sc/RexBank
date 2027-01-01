import SwiftUI
import RexBankKit

/// A screen in the app's own style: a big title, the status banner, cards in a scrolling page.
struct Page<Content: View>: View {
    @Environment(AppModel.self) private var model
    let title: String
    var subtitle: String? = nil
    var maxWidth: CGFloat = 1040
    @ViewBuilder var content: Content

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 18) {
                VStack(alignment: .leading, spacing: 2) {
                    Text(title).font(.system(size: 30, weight: .bold, design: .rounded))
                    if let subtitle { Text(subtitle).foregroundStyle(Theme.muted) }
                }
                StatusBanner()
                content
            }
            .padding(20)
            .frame(maxWidth: maxWidth)
            .frame(maxWidth: .infinity)
        }
        .pageBackground()
        .navigationTitle(title)
        #if os(iOS)
        .navigationBarTitleDisplayMode(.inline)
        #endif
        .refreshable { await model.refresh() }
    }
}

/// What a screen built from the dashboard shows before there is one.
struct NeedsData<Content: View>: View {
    @Environment(AppModel.self) private var model
    @ViewBuilder var content: (Dashboard, Ledger) -> Content
    var body: some View {
        if let d = model.dashboard, let l = model.ledger { content(d, l) }
        else if model.isRefreshing { ProgressView().padding(40).frame(maxWidth: .infinity) }
        else if model.notice == nil {
            ContentUnavailableView("Nothing to show yet", systemImage: "tray", description: Text("Pull down to refresh."))
        }
    }
}

/// A card's quiet explanation line.
struct Sub: View {
    let text: String
    init(_ text: String) { self.text = text }
    var body: some View {
        if !text.isEmpty { Text(text).font(.callout).foregroundStyle(Theme.muted).fixedSize(horizontal: false, vertical: true) }
    }
}

/// A plain-English problem under a form.
struct ErrorLine: View {
    let text: String?
    var body: some View {
        if let text, !text.isEmpty { Text(text).font(.callout).foregroundStyle(Theme.critical).fixedSize(horizontal: false, vertical: true) }
    }
}

/// Horizontal bars with the value at the end, as the web page's category and merchant bars.
struct Bars: View {
    @Environment(AppModel.self) private var model
    let rows: [Total]
    var color: Color = Theme.accent
    var active: String? = nil
    var empty = "No spending in this range."
    var onTap: ((String) -> Void)? = nil

    var body: some View {
        if rows.isEmpty { Text(empty).font(.callout).foregroundStyle(Theme.muted) }
        let mx = max(1, rows.map(\.value).max() ?? 1)
        VStack(spacing: 10) {
            ForEach(rows) { r in
                let row = VStack(alignment: .leading, spacing: 4) {
                    HStack {
                        Text(r.label).font(.callout.weight(active == r.key ? .bold : .regular)).lineLimit(1)
                        Spacer()
                        Text(model.money.whole(r.value)).font(.callout.weight(.semibold)).monospacedDigit()
                    }
                    GeometryReader { g in
                        Capsule().fill(color.opacity(active == nil || active == r.key ? 1 : 0.35))
                            .frame(width: max(4, g.size.width * max(0, r.value) / mx))
                    }.frame(height: 8)
                }
                .contentShape(Rectangle())
                .accessibilityElement(children: .ignore)
                .accessibilityLabel("\(r.label): \(model.money.whole(r.value)), \(r.n) transactions")
                if let onTap { Button { onTap(r.key) } label: { row }.buttonStyle(.plain) } else { row }
            }
        }
    }
}

/// A row of pill buttons to pick one of a few choices (date ranges, views).
struct PillPicker<T: Hashable>: View {
    let options: [(T, String)]
    @Binding var selection: T
    var body: some View {
        ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: 6) {
                ForEach(options, id: \.0) { value, label in
                    Button { selection = value } label: {
                        Text(label).font(.callout.weight(selection == value ? .semibold : .regular))
                            .padding(.horizontal, 12).padding(.vertical, 7)
                            .foregroundStyle(selection == value ? Theme.accentInk : Theme.text2)
                            .background(selection == value ? Theme.accentSoft : Theme.surface, in: Capsule())
                            .overlay(Capsule().strokeBorder(Color.primary.opacity(selection == value ? 0 : 0.08)))
                    }
                    .buttonStyle(.plain)
                    .accessibilityAddTraits(selection == value ? .isSelected : [])
                }
            }
        }
    }
}

/// The filters the web page puts above Spending, Transactions, Cash flow and Overview: date range, account, who.
struct FilterBar: View {
    @Environment(AppModel.self) private var model
    @Environment(SharedFilters.self) private var shared
    @Binding var filters: Filters
    var showAccountAndMember = true

    private func label(_ a: RexBankKit.Account) -> String { "\(a.inst) · \(a.name) ··\(a.mask ?? "")" }

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            PillPicker(options: Filters.Range.allCases.map { ($0, $0.label) }, selection: $filters.range)
            if showAccountAndMember, let l = model.ledger {
                HStack {
                    Picker("Account", selection: $filters.account) {
                        Text("All accounts").tag(String?.none)
                        ForEach(l.accounts.sorted { label($0).localizedStandardCompare(label($1)) == .orderedAscending }) { a in
                            Text(label(a)).tag(Optional(a.id))
                        }
                    }.labelsHidden().fixedSize()
                    if !l.people.isEmpty {
                        Picker("Spent by", selection: $filters.member) {
                            Text("Everyone").tag(String?.none)
                            ForEach(l.spentBy, id: \.self) { m in Text(m == "Shared" ? "Shared" : "Spent by \(m)").tag(Optional(m)) }
                        }.labelsHidden().fixedSize()
                    }
                    Spacer()
                }
                // Everything but the date range back to its default (search, category, amounts, transfers too).
                if filters.account != nil || filters.member != nil || shared.search != Ledger.Search() {
                    Button("Clear filters") {
                        filters.account = nil; filters.member = nil
                        shared.search = Ledger.Search()
                    }.font(.callout)
                }
            }
        }
    }
}

/// One shared set of filters for the screens that use them, kept while the app is open (as the web page keeps
/// them across its tabs).
@MainActor @Observable final class SharedFilters {
    var filters = Filters()
    var search = Ledger.Search()
}

/// A small coloured letter for a merchant, as the web page's badges.
struct MerchantBadge: View {
    let name: String
    static let hues: [Color] = [Theme.accent, Color(light: 0x0E9384, dark: 0x2ED3B7), Theme.spending,
                                Color(light: 0xC11574, dark: 0xF670C7), Color(light: 0x1570EF, dark: 0x53B1FD), Color(light: 0x7A5AF8, dark: 0xA48AFB)]
    var body: some View {
        let c = Self.hues[hueOf(name)]
        Text(String(name.trimmingCharacters(in: .whitespaces).prefix(1)).uppercased())
            .font(.system(size: 14, weight: .bold, design: .rounded)).foregroundStyle(c)
            .frame(width: 34, height: 34).background(c.opacity(0.14), in: Circle()).accessibilityHidden(true)
    }
}

/// A button that runs an async change and shows a spinner meanwhile.
struct AsyncButton<Label: View>: View {
    var role: ButtonRole? = nil
    let action: () async -> Void
    @ViewBuilder var label: Label
    @State private var running = false
    var body: some View {
        Button(role: role) {
            guard !running else { return }
            running = true
            Task { await action(); running = false }
        } label: {
            HStack(spacing: 6) { if running { ProgressView().controlSize(.small) }; label }
        }
        .disabled(running)
    }
}

/// A money amount typed by someone: plain digits, an optional decimal point.
struct MoneyField: View {
    let title: String
    @Binding var value: String
    var body: some View {
        TextField(title, text: $value)
            #if os(iOS)
            .keyboardType(.decimalPad)
            #endif
            .monospacedDigit()
    }
}

func amountValue(_ s: String) -> Double? {
    let t = s.replacingOccurrences(of: ",", with: "").trimmingCharacters(in: .whitespaces)
    return t.isEmpty ? nil : Double(t)
}

func formatPlain(_ v: Double?) -> String {
    guard let v else { return "" }
    return v == v.rounded() ? String(Int(v)) : String(format: "%.2f", v)
}

/// A day as the web page shows it ("Dec 3, 2026").
func dayLabel(_ d: String) -> String { Dates.long(d) }

/// The error a failed change shows: the server's own words.
func message(_ error: Error) -> String { (error as? LocalizedError)?.errorDescription ?? error.localizedDescription }

/// Read-only devices see the numbers but no editing controls.
struct LookOnlyNote: View {
    @Environment(AppModel.self) private var model
    var body: some View {
        if !model.canEdit {
            Label("This device can look but not change anything.", systemImage: "eye").font(.caption).foregroundStyle(Theme.muted)
        }
    }
}
