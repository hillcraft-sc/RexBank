import Foundation

/// The numbers on the Today page, worked out from the dashboard the same way the web page does it
/// (dashboard.html, the Today tab), so the two never disagree.
public struct TodaySummary: Sendable {
    public struct Item: Sendable, Identifiable {
        public var title: String
        public var note: String?
        public var amount: Double?
        public var id: String { title }
    }

    public let spentThisMonth: Double
    public let spentLastMonthSameDay: Double
    public var difference: Double { spentThisMonth - spentLastMonthSameDay }
    /// Running total of everyday spending, day by day: this month up to today, and last month in full.
    public let thisMonthByDay: [Double]
    public let lastMonthByDay: [Double]
    public var lastMonthTotal: Double { lastMonthByDay.last ?? 0 }
    public let attention: [Item]
    public let watchCount: Int
    public let comingUp: [Forecast.Event]

    public init(_ d: Dashboard) {
        let month = String(d.today.prefix(7))
        let dom = Int(d.today.dropFirst(8).prefix(2)) ?? 31
        let previous = Dates.addMonths(month, -1)
        func spent(_ m: String) -> Double {
            d.txns.filter { !$0.pending && $0.flow == "spend" && $0.date.hasPrefix(m) && (Int($0.date.dropFirst(8).prefix(2)) ?? 99) <= dom }
                .reduce(0) { $0 + $1.amount }
        }
        spentThisMonth = spent(month)
        spentLastMonthSameDay = spent(previous)
        func running(_ m: String, days: Int) -> [Double] {
            var perDay = [Double](repeating: 0, count: max(days, 0))
            for t in d.txns where !t.pending && t.flow == "spend" && t.date.hasPrefix(m) {
                if let day = Int(t.date.dropFirst(8).prefix(2)), day >= 1, day <= days { perDay[day - 1] += t.amount }
            }
            var sum = 0.0
            return perDay.map { sum += $0; return sum }
        }
        thisMonthByDay = running(month, days: dom)
        lastMonthByDay = running(previous, days: Dates.daysInMonth(previous))

        var items: [Item] = d.insights.filter { $0.severity == "action" }.map { Item(title: $0.title, note: $0.detail, amount: nil) }
        for a in d.accounts where a.overdue == true {
            items.append(Item(title: "\(a.inst) \(a.name) is overdue", note: "Pay at least the minimum as soon as you can.", amount: a.min))
        }
        let weekAhead = Dates.addDays(d.today, 7)
        for a in d.accounts.filter({ $0.overdue != true && ($0.due ?? "") >= d.today && ($0.due ?? "~") <= weekAhead })
            .sorted(by: { ($0.due ?? "") < ($1.due ?? "") }) {
            // Lead with the statement balance: a shown minimum anchors payments low (Stewart 2009; Keys & Wang 2019).
            if let stmt = a.stmt, stmt > 0 {
                items.append(Item(title: "\(a.inst) \(a.name) payment due \(Dates.short(a.due ?? ""))",
                                  note: a.min.map { _ in "Statement balance. Paying it all avoids interest." } ?? "Statement balance", amount: stmt))
            } else {
                items.append(Item(title: "\(a.inst) \(a.name) payment due \(Dates.short(a.due ?? ""))", note: a.min.map { _ in "Minimum payment" }, amount: a.min))
            }
        }
        attention = items
        watchCount = d.insights.filter { $0.severity == "watch" }.count
        comingUp = (d.forecast?.events ?? []).filter { $0.date >= d.today && $0.date <= weekAhead }
    }
}

public enum Dates {
    static let calendar: Calendar = { var c = Calendar(identifier: .gregorian); c.timeZone = TimeZone(identifier: "UTC")!; return c }()
    static let iso: DateFormatter = {
        let f = DateFormatter(); f.calendar = calendar; f.timeZone = calendar.timeZone
        f.locale = Locale(identifier: "en_US_POSIX"); f.dateFormat = "yyyy-MM-dd"; return f
    }()

    public static func addDays(_ day: String, _ n: Int) -> String {
        guard let d = iso.date(from: day), let r = calendar.date(byAdding: .day, value: n, to: d) else { return day }
        return iso.string(from: r)
    }

    public static func daysInMonth(_ month: String) -> Int {
        guard let d = iso.date(from: month + "-01"), let r = calendar.range(of: .day, in: .month, for: d) else { return 30 }
        return r.count
    }

    public static func addMonths(_ month: String, _ n: Int) -> String {
        guard let d = iso.date(from: month + "-01"), let r = calendar.date(byAdding: .month, value: n, to: d) else { return month }
        return String(iso.string(from: r).prefix(7))
    }

    public static func parse(_ day: String) -> Date? { iso.date(from: String(day.prefix(10))) }

    /// "Dec 3, 2026" in the reader's language.
    public static func long(_ day: String) -> String {
        guard let d = parse(day) else { return day }
        let f = DateFormatter(); f.timeZone = calendar.timeZone; f.setLocalizedDateFormatFromTemplate("MMMdyyyy")
        return f.string(from: d)
    }

    /// "Dec 12" in the reader's language.
    public static func short(_ day: String) -> String {
        guard let d = iso.date(from: day) else { return day }
        let f = DateFormatter(); f.timeZone = calendar.timeZone; f.setLocalizedDateFormatFromTemplate("MMMd")
        return f.string(from: d)
    }
}

/// Money the way the server's web pages show it (its currency and locale, from `/api/me`).
public struct MoneyFormat: Sendable {
    public let currency: String
    public let locale: Locale
    public init(currency: String = "USD", locale: String = "en-US") {
        self.currency = currency
        self.locale = Locale(identifier: locale.replacingOccurrences(of: "-", with: "_"))
    }
    public func whole(_ v: Double) -> String { v.formatted(.currency(code: currency).precision(.fractionLength(0)).locale(locale)) }
    public func exact(_ v: Double) -> String { v.formatted(.currency(code: currency).locale(locale)) }
    /// "+$1,200" / "−$300", as the web page's `signed`.
    public func signed(_ v: Double) -> String { (v >= 0 ? "+" : "−") + whole(abs(v)) }
    /// "$1.2K" for axis labels.
    public func compact(_ v: Double) -> String {
        guard abs(v) >= 1000 else { return whole(v) }
        // Currency formatting gains compact notation only in macOS 15 / iOS 18: build "$1.2K" from the parts.
        let short = (abs(v) / (abs(v) >= 1_000_000 ? 1_000_000 : 1000)).formatted(.number.precision(.fractionLength(0...1)).locale(locale))
        let symbol = whole(0).replacingOccurrences(of: "0", with: "").trimmingCharacters(in: .whitespaces)
        return (v < 0 ? "-" : "") + symbol + short + (abs(v) >= 1_000_000 ? "M" : "K")
    }
}
