import Foundation

/// The numbers the web dashboard works out in the browser from the raw transactions (dashboard.html: `scoped`,
/// `monthly`, `averages`, `sumBy`, `renderHeatmap`, `renderCashflow`, `matchingTxns`), so the apps show the same
/// figures. Keep the two in step: a change to one of those functions belongs here too.

public enum Months {
    public static func key(_ date: String) -> String { String(date.prefix(7)) }

    public static func add(_ key: String, _ n: Int) -> String {
        let y = Int(key.prefix(4)) ?? 2000, m = Int(key.suffix(2)) ?? 1
        let t = y * 12 + (m - 1) + n
        return String(format: "%04d-%02d", t / 12, t % 12 + 1)
    }

    public static let names = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]

    public static func label(_ key: String, withYear: Bool = false) -> String {
        let m = (Int(key.dropFirst(5).prefix(2)) ?? 1) - 1
        return names[max(0, min(11, m))] + (withYear ? " " + key.prefix(4) : "")
    }

    /// The months from `start` to `end`, both included.
    public static func span(_ start: String, _ end: String) -> [String] {
        var out: [String] = [], k = start
        while k <= end && out.count < 1200 { out.append(k); k = add(k, 1) }
        return out
    }
}

/// Bank names often arrive in capitals; show them as words ("CITY ELECTRIC" becomes "City Electric").
public func niceName(_ n: String) -> String {
    let letters = n.filter(\.isLetter)
    guard n == n.uppercased(), letters.count >= 3, n.range(of: "[A-Z]{3}", options: .regularExpression) != nil else { return n }
    var out = "", upNext = true
    for ch in n.lowercased() {
        out.append(upNext ? Character(String(ch).uppercased()) : ch)
        upNext = " /&-".contains(ch)
    }
    return out
}

/// A stable colour index (0 to 5) for a name, as the web page's `hueOf`.
public func hueOf(_ text: String) -> Int {
    var h: UInt32 = 0
    for u in text.utf16 { h = h &* 31 &+ UInt32(u) }
    return Int(h % 6)
}

public struct Filters: Equatable, Sendable {
    public enum Range: String, CaseIterable, Sendable, Identifiable {
        case m3 = "3M", m6 = "6M", m12 = "12M", all = "All"
        public var id: String { rawValue }
        public var months: Int? { switch self { case .m3: 3; case .m6: 6; case .m12: 12; case .all: nil } }
        public var label: String { self == .all ? "All" : "Last \(months!) mo" }
    }
    public var range: Range = .m12
    public var account: String? = nil   // nil: all accounts
    public var member: String? = nil    // nil: everyone; a person's name or "Shared"
    public init(range: Range = .m12, account: String? = nil, member: String? = nil) {
        self.range = range; self.account = account; self.member = member
    }
}

public struct MonthRow: Sendable, Identifiable, Equatable {
    public var m: String
    public var income = 0.0, everyday = 0.0, debt = 0.0, fromSavings = 0.0
    public var partial: Bool
    public var spend: Double { everyday + debt }
    public var net: Double { income - everyday - debt }
    public var id: String { m }
}

public struct Averages: Sendable, Equatable {
    public var n: Int
    public var first: String?, last: String?
    public var everyday: Double, debt: Double, income: Double, net: Double
    public var period: String { n > 0 ? "\(Months.label(first!, withYear: true)) – \(Months.label(last!, withYear: true))" : "no full months" }
}

public struct Total: Sendable, Identifiable, Equatable {
    public var key: String
    public var label: String
    public var value: Double
    public var n: Int
    public var id: String { key }
}

public struct HeatRow: Sendable, Identifiable {
    public var group: String
    public var byMonth: [String: Double]
    public var total: Double
    public var averagePerFullMonth: Double
    public var trend: Trend
    public var id: String { group }
    public enum Trend: Equatable, Sendable { case none, new, steady, change(Int) }
}

public struct MoneyFlow: Sendable, Equatable {
    public struct Target: Sendable, Equatable, Identifiable {
        public enum Kind: Sendable { case spend, left }
        public var name: String
        public var value: Double
        public var kind: Kind
        public var id: String { name }
    }
    public var income: Double
    public var spent: Double
    public var targets: [Target]
    public var left: Double { income - spent }
    /// What savings and other money covered when more went out than came in; 0 otherwise.
    public var covered: Double { max(0, spent - income) }
}

public struct CashFlow: Sendable {
    public var account: Account
    public var series: [(date: String, balance: Double)]
    public var ins: [Total]
    public var outs: [Total]
    public var totalIn: Double { ins.reduce(0) { $0 + $1.value } }
    public var totalOut: Double { outs.reduce(0) { $0 + $1.value } }
    public var low: (date: String, balance: Double)? { series.min { $0.balance < $1.balance } }
    public var paychecksCover: Int {
        totalOut > 0 ? Int(((ins.first { $0.key == "Paychecks & interest" }?.value ?? 0) / totalOut * 100).rounded()) : 0
    }
}

public struct Ledger: Sendable {
    public static let debtGroups: Set<String> = ["Mortgage", "Loans & BNPL"]
    static let heatSkip: Set<String> = debtGroups.union(["Reimbursements"])

    public let today: String
    public let nowMonth: String
    public let firstMonth: String
    public let txns: [Txn]
    public let accounts: [Account]
    public let people: [String]

    public init(_ d: Dashboard) {
        today = d.today
        nowMonth = Months.key(d.today)
        txns = d.txns
        accounts = d.accounts
        people = d.people
        firstMonth = Months.key(d.txns.reduce(d.today) { $1.date < $0 ? $1.date : $0 })
    }

    public var spentBy: [String] { people + ["Shared"] }

    public func account(_ id: String) -> Account? { accounts.first { $0.id == id } }

    // MARK: scope

    public func rangeMonths(_ f: Filters) -> [String] {
        let start: String
        if let n = f.range.months { let s = Months.add(nowMonth, -n); start = s > firstMonth ? s : firstMonth } else { start = firstMonth }
        return Months.span(start, nowMonth)
    }

    public func inScope(_ t: Txn, _ f: Filters) -> Bool {
        (f.account == nil || t.account == f.account) && (f.member == nil || t.person == f.member)
    }

    /// Transactions in the range and the account and member filters (pending ones included, as on the web).
    public func scoped(_ f: Filters) -> [Txn] {
        let start = rangeMonths(f).first ?? nowMonth
        return txns.filter { Months.key($0.date) >= start && inScope($0, f) }
    }

    // MARK: monthly

    public func monthly(_ txns: [Txn], months: [String]) -> [MonthRow] {
        var by = Dictionary(uniqueKeysWithValues: months.map { ($0, MonthRow(m: $0, partial: $0 == nowMonth)) })
        for t in txns {
            let k = Months.key(t.date)
            guard var b = by[k] else { continue }
            if t.fromSavings { b.fromSavings += -t.amount }
            if t.flow == "income" { b.income += -t.amount }
            else if t.flow == "spend" { if Self.debtGroups.contains(t.group ?? "") { b.debt += t.amount } else { b.everyday += t.amount } }
            by[k] = b
        }
        return months.compactMap { by[$0] }
    }

    public static func averages(_ rows: [MonthRow]) -> Averages {
        let full = rows.filter { !$0.partial }, n = Double(max(full.count, 1))
        func avg(_ k: KeyPath<MonthRow, Double>) -> Double { full.reduce(0) { $0 + $1[keyPath: k] } / n }
        return Averages(n: full.count, first: full.first?.m, last: full.last?.m,
                        everyday: avg(\.everyday), debt: avg(\.debt), income: avg(\.income), net: avg(\.net))
    }

    /// The headline figures: the last 3 full months (whatever the range), and the range's own average.
    public func figures(_ f: Filters) -> (recent: Averages, range: Averages, drewOnSavings: Int, months: Int) {
        let recentMonths = [3, 2, 1].map { Months.add(nowMonth, -$0) }.filter { $0 >= firstMonth }
        let posted = txns.filter { !$0.pending && inScope($0, f) }
        let recentRows = monthly(posted, months: recentMonths)
        let rangeRows = monthly(scoped(f).filter { !$0.pending }, months: rangeMonths(f))
        return (Self.averages(recentRows), Self.averages(rangeRows), recentRows.filter { $0.fromSavings > 0.5 }.count, recentMonths.count)
    }

    // MARK: totals

    public static func sumBy(_ txns: [Txn], _ key: (Txn) -> String) -> [Total] {
        var m: [String: Total] = [:]
        for t in txns where t.flow == "spend" {
            let k = key(t)
            m[k, default: Total(key: k, label: k, value: 0, n: 0)].value += t.amount
            m[k]!.n += 1
        }
        return m.values.filter { $0.value > 0.5 }.sorted { $0.value != $1.value ? $0.value > $1.value : $0.key < $1.key }
    }

    public func categories(_ f: Filters) -> [Total] { Self.sumBy(scoped(f).filter { !$0.pending }) { $0.group ?? "Other" } }

    public func merchants(_ f: Filters) -> [Total] {
        Self.sumBy(scoped(f).filter { !$0.pending }) { $0.name }.prefix(12).map { var r = $0; r.label = niceName(r.label); return r }
    }

    /// Paybacks from friends netted out of the category totals.
    public func reimbursed(_ f: Filters) -> Double {
        -scoped(f).filter { !$0.pending && $0.group == "Reimbursements" }.reduce(0) { $0 + $1.amount }
    }

    // MARK: category trends (the heatmap)

    public func heatmap(_ f: Filters) -> (months: [String], rows: [HeatRow], max: Double) {
        let months = rangeMonths(f)
        var cells: [String: [String: Double]] = [:]
        for t in scoped(f) where !t.pending && t.flow == "spend" && !Self.heatSkip.contains(t.group ?? "") {
            cells[t.group ?? "Other", default: [:]][Months.key(t.date), default: 0] += t.amount
        }
        let last3 = (1...3).map { Months.add(nowMonth, -$0) }, prev3 = (4...6).map { Months.add(nowMonth, -$0) }
        var trend: [String: (a: Double, b: Double)] = [:]
        for t in txns where !t.pending && t.flow == "spend" && !Self.heatSkip.contains(t.group ?? "") && inScope(t, f) {
            let m = Months.key(t.date), g = t.group ?? "Other"
            if last3.contains(m) { trend[g, default: (0, 0)].a += t.amount } else if prev3.contains(m) { trend[g, default: (0, 0)].b += t.amount }
        }
        let fullMonths = months.filter { $0 != nowMonth }, fullCount = Double(max(fullMonths.count, 1))
        var rows: [HeatRow] = []
        for (g, byM) in cells {
            var total = 0.0, fullTotal = 0.0
            for m in months { total += byM[m] ?? 0 }
            for m in fullMonths { fullTotal += byM[m] ?? 0 }
            guard total > 1 else { continue }
            let tr = trend[g] ?? (0, 0)
            rows.append(HeatRow(group: g, byMonth: byM, total: total, averagePerFullMonth: fullTotal / fullCount,
                                trend: Self.trend(recent: tr.a / 3, before: tr.b / 3)))
        }
        rows.sort { $0.total != $1.total ? $0.total > $1.total : $0.group < $1.group }
        var mx = 0.0
        for r in rows { for m in months { mx = Swift.max(mx, r.byMonth[m] ?? 0) } }
        return (months, rows, Swift.max(1, mx))
    }

    static func trend(recent a: Double, before b: Double) -> HeatRow.Trend {
        if b < 20 && a < 20 { return .none }
        if b < 20 { return .new }
        let pct = Int(((a - b) / b * 100).rounded())
        return abs(pct) < 10 ? .steady : .change(pct)
    }

    // MARK: cash flow

    /// Main checking: the busiest checking account that isn't Venmo or PayPal (they report as checking too).
    public var checking: Account? {
        var counts: [String: Int] = [:]
        for t in txns { counts[t.account, default: 0] += 1 }
        return accounts.filter { $0.subtype == "checking" && $0.inst.range(of: "venmo|paypal", options: [.regularExpression, .caseInsensitive]) == nil }
            .max { (counts[$0.id] ?? 0) < (counts[$1.id] ?? 0) }
    }

    public static func checkingLabel(_ t: Txn) -> String {
        if t.amount < 0 {
            if t.flow == "income" { return "Paychecks & interest" }
            if t.flow == "internal" { return "From your savings" }
            if t.flow == "work" { return "Work reimbursements" }
            if t.group == "Reimbursements" { return "Friends paying back" }
            return "Other deposits"
        }
        if t.flow == "internal" { return t.raw.uppercased().contains("AMEX") ? "Amex payment" : "To your savings" }
        if t.flow == "work" { return "Work Amex" }
        if t.flow == "invest" { return t.group == "Savings" ? "To your savings" : "To investments" }
        return t.group ?? "Other"
    }

    public func cashFlow(_ f: Filters) -> CashFlow? {
        guard let acct = checking else { return nil }
        let start = (rangeMonths(f).first ?? nowMonth) + "-01"
        let ts = txns.filter { $0.account == acct.id && !$0.pending }
        var after: [String: Double] = [:]
        for t in ts { after[t.date, default: 0] += t.amount }
        let days = Self.days(from: start, to: today)
        var bal = acct.balance ?? 0
        var series = Array(repeating: (date: "", balance: 0.0), count: days.count)
        for i in stride(from: days.count - 1, through: 0, by: -1) {
            series[i] = (days[i], bal)
            bal += after[days[i]] ?? 0    // undo this day's activity to get the prior close
        }
        let inRange = ts.filter { $0.date >= start }
        func sums(_ incoming: Bool) -> [Total] {
            var m: [String: Total] = [:]
            for t in inRange where (t.amount < 0) == incoming {
                let k = Self.checkingLabel(t)
                m[k, default: Total(key: k, label: k, value: 0, n: 0)].value += abs(t.amount)
                m[k]!.n += 1
            }
            return m.values.sorted { $0.value != $1.value ? $0.value > $1.value : $0.key < $1.key }
        }
        return CashFlow(account: acct, series: series, ins: sums(true), outs: sums(false))
    }

    /// Where the money went, for the flow diagram (the web's "Where your money went"): all accounts, posted rows in the date
    /// range, income against the biggest spending categories (`top` of them, the rest together) and what was left. When more
    /// went out than came in, `covered` is the gap that savings and other money covered. nil without income and spending.
    public func moneyFlow(_ f: Filters, top: Int = 8) -> MoneyFlow? {
        let start = (rangeMonths(f).first ?? nowMonth) + "-01"
        let rows = txns.filter { !$0.pending && $0.date >= start }
        let income = -rows.filter { $0.flow == "income" }.reduce(0) { $0 + $1.amount }
        var byGroup: [String: Double] = [:]
        for t in rows where t.flow == "spend" { byGroup[t.group ?? "Other", default: 0] += t.amount }
        let groups = byGroup.filter { $0.value > 0 }.sorted { $0.value != $1.value ? $0.value > $1.value : $0.key < $1.key }
        let spent = groups.reduce(0) { $0 + $1.value }
        guard income > 0, spent > 0 else { return nil }
        var targets = groups.prefix(top).map { MoneyFlow.Target(name: $0.key, value: $0.value, kind: .spend) }
        let rest = groups.dropFirst(top).reduce(0) { $0 + $1.value }
        if rest > 0 { targets.append(.init(name: "\(groups.count - top) other categories", value: rest, kind: .spend)) }
        if income > spent { targets.append(.init(name: "Left over", value: income - spent, kind: .left)) }
        return MoneyFlow(income: income, spent: spent, targets: targets)
    }

    static func days(from start: String, to end: String) -> [String] {
        let f = DateFormatter(); f.calendar = Calendar(identifier: .gregorian); f.timeZone = TimeZone(identifier: "UTC"); f.dateFormat = "yyyy-MM-dd"
        f.locale = Locale(identifier: "en_US_POSIX")
        guard var d = f.date(from: start), let e = f.date(from: end) else { return [] }
        var out: [String] = []
        while d <= e && out.count < 20000 { out.append(f.string(from: d)); d = d.addingTimeInterval(86400) }
        return out
    }

    // MARK: transactions

    public struct Search: Equatable, Sendable {
        public var query = ""
        public var category: String? = nil
        public var showTransfers = false
        public var min: Double? = nil
        public var max: Double? = nil
        public init() {}
    }

    /// Like the web page: without a category filter, a split purchase is one row (`parts` holds the pieces) and the
    /// amount filter looks at its whole amount; filtering by a category shows just the part in it.
    public func matching(_ f: Filters, _ s: Search) -> [Txn] {
        let whole = s.category == nil
        let q = s.query.lowercased()
        func keep(_ t: Txn) -> Bool {
            if !s.showTransfers && t.flow == "internal" { return false }
            if let c = s.category, t.group != c || t.flow != "spend" { return false }
            if !q.isEmpty {
                let hit = t.name.lowercased().contains(q) || t.raw.lowercased().contains(q) || (t.originalName ?? "").lowercased().contains(q)
                if !hit { return false }
            }
            let a = abs(whole && t.splitOf != nil ? (t.splitTotal ?? t.amount) : t.amount)
            if let lo = s.min, a < lo { return false }
            if let hi = s.max, a > hi { return false }
            return true
        }
        let rows = scoped(f).filter(keep)
        return (whole ? Self.joinSplits(rows) : rows).sorted { $0.date > $1.date }
    }

    /// The parts of each split become one row with the whole transaction's id and amount; the split fields stay,
    /// so "Edit split" and renaming work on it as on a part.
    static func joinSplits(_ rows: [Txn]) -> [Txn] {
        var out: [Txn] = [], at: [String: Int] = [:]
        for t in rows {
            guard let whole = t.splitOf else { out.append(t); continue }
            if let i = at[whole] { out[i].parts.append(t); continue }
            var w = t
            w.id = whole; w.amount = t.splitTotal ?? t.amount; w.parts = [t]
            at[whole] = out.count; out.append(w)
        }
        for i in at.values { out[i].parts.sort { ($0.splitIndex ?? 0) < ($1.splitIndex ?? 0) } }
        return out
    }

    /// Transfers between own accounts that match a search but are hidden, so a search doesn't look empty.
    public func hiddenTransfers(_ f: Filters, _ s: Search) -> Int {
        guard !s.showTransfers, !s.query.isEmpty || s.min != nil || s.max != nil else { return 0 }
        var all = s; all.showTransfers = true
        return matching(f, all).filter { $0.flow == "internal" }.count
    }

    /// Every spending category in the data, for the category picker.
    public var spendCategories: [String] { Array(Set(txns.filter { $0.flow == "spend" }.compactMap(\.group))).sorted() }

    public static let flowTag = ["internal": "transfer", "income": "income", "inflow": "money in", "work": "work, reimbursed", "invest": "invested"]
}
