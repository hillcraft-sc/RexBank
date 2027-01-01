import Foundation
import Testing
@testable import RexBankKit

func fixtureData() throws -> Data {
    guard let url = Bundle.module.url(forResource: "dashboard", withExtension: "json", subdirectory: "Fixtures") else {
        throw APIError.badResponse
    }
    return try Data(contentsOf: url)
}

@Suite("Dashboard decoding") struct DecodingTests {
    @Test func realServerOutputDecodes() throws {
        let d = try JSONDecoder.rexbank.decode(Dashboard.self, from: fixtureData())
        #expect(d.today == "2026-12-11")
        #expect(d.accounts.count == 3 && d.txns.count == 339)
        #expect(d.accounts.first?.usedBy == "Shared")
        #expect(d.score?.score == 100 && d.score?.verdict == "Strong")
        #expect((d.score?.parts.count ?? 0) >= 4)
        #expect(d.forecast?.events.first?.name == "FIBERNET INTERNET")
        #expect(d.forecast?.low?.date == "2027-01-01")
        #expect(abs((d.netWorth?.net ?? 0) - 27972.32) < 0.01)
        #expect(d.txns.first?.flow == "income" && d.txns.first?.amount == -2150)
    }

    @Test func unknownFieldsAndMissingCardsAreFine() throws {
        let json = #"{"today":"2026-12-11","brand_new_field":{"x":1},"accounts":[],"txns":[]}"#
        let d = try JSONDecoder.rexbank.decode(Dashboard.self, from: Data(json.utf8))
        #expect(d.forecast == nil && d.score == nil && d.insights.isEmpty)
    }

    @Test func aBrokenOptionalCardDoesNotBreakThePage() throws {
        let json = #"{"today":"2026-12-11","score":{"score":"high"},"forecast":"oops","accounts":[],"txns":[]}"#
        let d = try JSONDecoder.rexbank.decode(Dashboard.self, from: Data(json.utf8))
        #expect(d.forecast == nil)
        #expect(d.score?.score == nil)
    }
}

@Suite("Today page numbers") struct TodayTests {
    // The web Today tab for this same data said: "$2,264 spent this month so far, $133 more than by this day last month".
    @Test func matchesTheWebPage() throws {
        let d = try JSONDecoder.rexbank.decode(Dashboard.self, from: fixtureData())
        let t = TodaySummary(d)
        #expect(Int(t.spentThisMonth.rounded()) == 2264)
        #expect(Int(t.difference.rounded()) == 133)
        #expect(t.attention.isEmpty)
        #expect(t.watchCount == 2)
        #expect(t.comingUp.map(\.name) == ["FIBERNET INTERNET", "ACME CORP PAYROLL"])
    }

    @Test func dailyTotalsAddUpToTheMonthSoFar() throws {
        let d = try JSONDecoder.rexbank.decode(Dashboard.self, from: try fixtureData())
        let t = TodaySummary(d)
        let dom = Int(d.today.dropFirst(8).prefix(2))!
        #expect(t.thisMonthByDay.count == dom)
        #expect(abs((t.thisMonthByDay.last ?? 0) - t.spentThisMonth) < 0.005)
        #expect(t.lastMonthByDay.count == Dates.daysInMonth(Dates.addMonths(String(d.today.prefix(7)), -1)))
        #expect(zip(t.thisMonthByDay, t.thisMonthByDay.dropFirst()).allSatisfy { $0 <= $1 })
        #expect(abs(t.lastMonthByDay[min(dom, t.lastMonthByDay.count) - 1] - t.spentLastMonthSameDay) < 0.005)
        #expect(Dates.daysInMonth("2028-02") == 29 && Dates.daysInMonth("2026-12") == 31 && Dates.daysInMonth("2026-04") == 30)
    }

    @Test func pendingAndNonSpendAreLeftOut() throws {
        let json = #"""
        {"today":"2026-12-11","accounts":[],"txns":[
         {"id":"1","a":"x","d":"2026-12-02","n":"A","amt":10,"f":"spend","p":false},
         {"id":"2","a":"x","d":"2026-12-03","n":"B","amt":99,"f":"spend","p":true},
         {"id":"3","a":"x","d":"2026-12-04","n":"C","amt":50,"f":"internal","p":false},
         {"id":"4","a":"x","d":"2026-12-20","n":"D","amt":7,"f":"spend","p":false},
         {"id":"5","a":"x","d":"2026-11-05","n":"E","amt":4,"f":"spend","p":false},
         {"id":"6","a":"x","d":"2026-11-25","n":"F","amt":40,"f":"spend","p":false}]}
        """#
        let t = TodaySummary(try JSONDecoder.rexbank.decode(Dashboard.self, from: Data(json.utf8)))
        #expect(t.spentThisMonth == 10)          // not the pending one, the transfer, or the future date
        #expect(t.spentLastMonthSameDay == 4)    // only up to the 11th of November
    }

    @Test func overdueAndDueSoonNeedAttention() throws {
        let json = #"""
        {"today":"2026-12-11","txns":[],"accounts":[
         {"id":"a","inst":"B","name":"Card","type":"credit","balance":500,"overdue":true,"min":35},
         {"id":"b","inst":"B","name":"Loan","type":"loan","balance":900,"due":"2026-12-14","min":120},
         {"id":"c","inst":"B","name":"Far","type":"credit","balance":1,"due":"2027-01-30"}]}
        """#
        let t = TodaySummary(try JSONDecoder.rexbank.decode(Dashboard.self, from: Data(json.utf8)))
        #expect(t.attention.count == 2)
        #expect(t.attention[0].title == "B Card is overdue" && t.attention[0].amount == 35)
        #expect(t.attention[1].title.hasPrefix("B Loan payment due"))
    }

    @Test func aCardDueSoonLeadsWithTheStatementBalance() throws {
        let json = #"""
        {"today":"2026-12-11","txns":[],"accounts":[
         {"id":"a","inst":"B","name":"Card","type":"credit","balance":800,"due":"2026-12-15","min":35,"stmt":640}]}
        """#
        let t = TodaySummary(try JSONDecoder.rexbank.decode(Dashboard.self, from: Data(json.utf8)))
        #expect(t.attention.count == 1 && t.attention[0].amount == 640 && t.attention[0].note?.contains("avoids interest") == true)
    }

    @Test func dateHelpers() {
        #expect(Dates.addMonths("2026-01", -1) == "2025-12")
        #expect(Dates.addDays("2026-12-28", 7) == "2027-01-04")
    }

    @Test func moneyUsesTheServersCurrency() {
        #expect(MoneyFormat(currency: "USD", locale: "en-US").whole(2264.4) == "$2,264")
        #expect(MoneyFormat(currency: "EUR", locale: "de-DE").exact(1234.5).contains("1.234,50"))
    }
}

@Suite("Server address") struct AddressTests {
    @Test func httpsIsRequiredExceptLocally() {
        #expect(ServerAddress.normalize("money.example.com")?.absoluteString == "https://money.example.com")
        #expect(ServerAddress.normalize(" https://money.example.com/some/page?x=1 ")?.absoluteString == "https://money.example.com")
        #expect(ServerAddress.normalize("http://money.example.com") == nil)
        #expect(ServerAddress.normalize("http://127.0.0.1:8098")?.absoluteString == "http://127.0.0.1:8098")
        #expect(ServerAddress.normalize("10.1.2.3:8098")?.absoluteString == "http://10.1.2.3:8098")
        #expect(ServerAddress.normalize("172.20.0.5")?.absoluteString == "http://172.20.0.5")
        #expect(ServerAddress.normalize("8.8.8.8") != nil && ServerAddress.normalize("http://8.8.8.8") == nil)
        #expect(ServerAddress.normalize("http://mac.local:8098") != nil)
        #expect(ServerAddress.normalize("") == nil && ServerAddress.normalize("two words") == nil)
        #expect(ServerAddress.normalize("ftp://x.example.com") == nil)
        #expect(ServerAddress.normalize("https://user:pw@money.example.com")?.absoluteString == "https://money.example.com")
    }
}

@Suite("Storage") struct StorageTests {
    @Test func memoryStoreRoundTrip() throws {
        let s = MemoryStore()
        try s.write("rbk_abc", for: "token")
        #expect(s.read("token") == "rbk_abc")
        s.delete("token")
        #expect(s.read("token") == nil)
    }

    @Test func offlineCopySavesLoadsAndDeletes() throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("rbk-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: dir) }
        let copy = OfflineCopy(directory: dir)
        #expect(copy.load() == nil)
        let raw = try fixtureData()
        copy.save(raw: raw, etag: "W/\"1\"", at: Date(timeIntervalSince1970: 1000))
        let loaded = try #require(copy.load())
        #expect(loaded.dashboard.accounts.count == 3 && loaded.etag == "W/\"1\"" && loaded.savedAt == Date(timeIntervalSince1970: 1000))
        copy.delete()
        #expect(copy.load() == nil)
    }
}
