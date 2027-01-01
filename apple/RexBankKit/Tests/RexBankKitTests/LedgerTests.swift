import Foundation
import Testing
@testable import RexBankKit

/// The apps must show the web page's numbers: `scripts/web-expected.js` runs the page's own functions on the same
/// fixture and saves what they give (`Fixtures/web-expected.json`); these tests compare. Rerun the script after
/// changing those functions in dashboard.html.
struct LedgerTests {
    static let fixtures = Bundle.module.url(forResource: "Fixtures", withExtension: nil)!
    static let dashboard = try! JSONDecoder.rexbank.decode(Dashboard.self, from: Data(contentsOf: fixtures.appendingPathComponent("dashboard.json")))
    static let web = try! JSON(Data(contentsOf: fixtures.appendingPathComponent("web-expected.json")))
    let ledger = Ledger(dashboard)

    static func close(_ a: Double, _ b: Double) -> Bool { abs(a - b) < 0.005 }

    static let cases: [(String, Filters)] = {
        let first = dashboard.accounts[0].id
        return [("12M|all|all", Filters(range: .m12)), ("3M|all|all", Filters(range: .m3)),
                ("All|Alex|all", Filters(range: .all, member: "Alex")), ("6M|Shared|first", Filters(range: .m6, account: first, member: "Shared"))]
    }()

    @Test(arguments: cases)
    func monthsAndMonthlyTotalsMatchTheWeb(key: String, filters: Filters) {
        let w = Self.web[key]
        #expect(ledger.rangeMonths(filters) == w["months"].array.map(\.str))
        let rows = ledger.monthly(ledger.scoped(filters).filter { !$0.pending }, months: ledger.rangeMonths(filters))
        let expected = w["monthly"].array
        #expect(rows.count == expected.count)
        for (r, e) in zip(rows, expected) {
            #expect(r.m == e["m"].str && r.partial == e["partial"].bool)
            #expect(Self.close(r.income, e["income"].num) && Self.close(r.everyday, e["everyday"].num) && Self.close(r.debt, e["debt"].num), "\(r.m)")
            #expect(Self.close(r.fromSavings, e["fromSavings"].num) && Self.close(r.net, e["net"].num), "\(r.m)")
        }
    }

    @Test(arguments: cases)
    func categoriesAndMerchantsMatchTheWeb(key: String, filters: Filters) {
        let w = Self.web[key]
        for (mine, theirs) in [(ledger.categories(filters), w["categories"].array), (ledger.merchants(filters), w["merchants"].array)] {
            #expect(mine.count == theirs.count, "\(key)")
            // Equal totals may sort either way; compare as sets of (label, total, count).
            let a = Set(mine.map { "\($0.label)|\(Int(($0.value * 100).rounded()))|\($0.n)" })
            let b = Set(theirs.map { "\($0["label"].str)|\(Int(($0["value"].num * 100).rounded()))|\($0["n"].int ?? 0)" })
            #expect(a == b, "\(key)")
        }
    }

    @Test func searchMatchesTheWeb() {
        var s = Ledger.Search(); s.query = "a"; s.min = 20; s.max = 500
        #expect(Set(ledger.matching(Filters(), s).map(\.id)) == Set(Self.web["search"].array.map(\.str)))
        var c = Ledger.Search(); c.showTransfers = true; c.category = "Food & drink"
        let ids = ledger.matching(Filters(), c).map(\.id)
        #expect(!ids.isEmpty && Set(ids) == Set(Self.web["searchCategory"].array.map(\.str)))
    }

    @Test func splitPurchasesAreOneRowLikeTheWeb() {
        func brief(_ rows: [Txn]) -> [String] { rows.map { "\($0.id)|\(Int(($0.amount * 100).rounded()))|\($0.parts.map(\.id).joined(separator: ","))" } }
        func web(_ key: String) -> [String] {
            Self.web[key].array.map { "\($0["id"].str)|\(Int(($0["amt"].num * 100).rounded()))|\($0["parts"].array.map(\.str).joined(separator: ","))" }
        }
        var s = Ledger.Search(); s.query = "greenfield"; s.min = 100
        let whole = ledger.matching(Filters(), s)
        #expect(whole.contains { $0.parts.count == 2 }, "the fixture's split purchase is one row")
        #expect(Set(brief(whole)) == Set(web("splitWhole")))
        var c = Ledger.Search(); c.query = "greenfield"; c.category = "Shopping"
        #expect(brief(ledger.matching(Filters(), c)) == web("splitPart"))
    }

    @Test func checkingLabelsAndNamesMatchTheWeb() {
        #expect(Self.dashboard.txns.map(Ledger.checkingLabel) == Self.web["labels"].array.map(\.str))
        #expect(["CITY ELECTRIC", "Trader Joe's", "AT&T WIRELESS", "AB", "BLUE-SKY/AIR CO"].map(niceName) == Self.web["niceNames"].array.map(\.str))
    }

    @Test func cashFlowRebuildsTheBalanceBackwardsToToday() throws {
        let cf = try #require(ledger.cashFlow(Filters(range: .m3)))
        #expect(cf.account.subtype == "checking")
        #expect(cf.series.last?.date == Self.dashboard.today && cf.series.last?.balance == cf.account.balance)
        // The balance on the first day plus everything after it is today's balance.
        let start = cf.series.first!.date
        let moved = Self.dashboard.txns.filter { $0.account == cf.account.id && !$0.pending && $0.date > start }.reduce(0) { $0 + $1.amount }
        #expect(Self.close(cf.series.first!.balance - moved, cf.account.balance ?? 0))
        let inRange = Self.dashboard.txns.filter { $0.account == cf.account.id && !$0.pending && $0.date >= start }
        #expect(Self.close(cf.totalIn, -inRange.filter { $0.amount < 0 }.reduce(0) { $0 + $1.amount }))
    }

    @Test(arguments: [Filters(range: .m3), Filters(range: .m12), Filters(range: .all)])
    func moneyFlowAddsUpToIncomeAndSpending(filters: Filters) throws {
        let start = (ledger.rangeMonths(filters).first ?? "") + "-01"
        let rows = Self.dashboard.txns.filter { !$0.pending && $0.date >= start }
        let income = -rows.filter { $0.flow == "income" }.reduce(0) { $0 + $1.amount }
        let spent = rows.filter { $0.flow == "spend" }.reduce(0) { $0 + $1.amount }
        guard let flow = ledger.moneyFlow(filters) else { #expect(income <= 0 || spent <= 0); return }
        #expect(Self.close(flow.income, income) && Self.close(flow.spent, spent))
        // The right-hand side is the spending categories plus what was left: together they equal income, or spending if that is more.
        let spendParts = flow.targets.filter { $0.kind == .spend }.reduce(0) { $0 + $1.value }
        #expect(Self.close(spendParts, spent))
        #expect(Self.close(flow.targets.reduce(0) { $0 + $1.value }, max(income, spent)))
        #expect(flow.targets.filter { $0.kind == .spend }.count <= 9)
        #expect(Self.close(flow.covered, max(0, spent - income)))
        let sorted = flow.targets.filter { $0.kind == .spend }.dropLast().map(\.value)
        #expect(sorted == sorted.sorted(by: >))
    }

    @Test func monthArithmetic() {
        #expect(Months.add("2026-01", -1) == "2025-12" && Months.add("2026-12", 1) == "2027-01" && Months.add("2026-05", -17) == "2024-12")
        #expect(Months.label("2026-03", withYear: true) == "Mar 2026")
        #expect(Months.span("2025-11", "2026-02") == ["2025-11", "2025-12", "2026-01", "2026-02"])
    }

    @Test func jsonReadsAndWritesWhatTheServerSends() throws {
        let j = try JSON(Data(#"{"a":[1,2.5,"x",true,null],"b":{"c":"d"}}"#.utf8))
        #expect(j["a"][1].num == 2.5 && j["a"][2].str == "x" && j["a"][3].bool == true && j["a"][4].isNull && j["b"]["c"].str == "d")
        #expect(j["missing"]["deeper"].isNull && j["a"][9].isNull)
        let body: JSON = ["month": "2026-12", "income": 4200, "save": nil, "on": true]
        let back = try JSON(body.data)
        #expect(back == body && String(decoding: JSON.number(5).data, as: UTF8.self) == "5")
    }
}
