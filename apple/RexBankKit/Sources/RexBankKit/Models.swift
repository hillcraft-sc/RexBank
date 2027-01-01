import Foundation

// What `GET /api/dashboard` returns, reduced to what the apps show (docs/api.md). Unknown fields are ignored,
// so a newer server never breaks an older app; a missing optional field just hides that card.

public struct Dashboard: Decodable, Sendable {
    public var apiVersion: Int?
    public var today: String
    public var generated: String?
    public var synced: String?
    public var people: [String]
    public var accounts: [Account]
    public var txns: [Txn]
    public var insights: [Insight]
    public var recurring: [Recurring]
    public var netWorth: NetWorth?
    public var forecast: Forecast?
    public var score: Score?

    enum CodingKeys: String, CodingKey {
        case apiVersion, today, generated, synced, people, accounts, txns, insights, recurring, netWorth, forecast, score
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        apiVersion = try c.decodeIfPresent(Int.self, forKey: .apiVersion)
        today = try c.decode(String.self, forKey: .today)
        generated = try c.decodeIfPresent(String.self, forKey: .generated)
        synced = try c.decodeIfPresent(String.self, forKey: .synced)
        people = try c.decodeIfPresent([String].self, forKey: .people) ?? []
        accounts = try c.decodeIfPresent([Account].self, forKey: .accounts) ?? []
        txns = try c.decodeIfPresent([Txn].self, forKey: .txns) ?? []
        insights = try c.decodeIfPresent([Insight].self, forKey: .insights) ?? []
        recurring = try c.decodeIfPresent([Recurring].self, forKey: .recurring) ?? []
        netWorth = try? c.decodeIfPresent(NetWorth.self, forKey: .netWorth)
        forecast = try? c.decodeIfPresent(Forecast.self, forKey: .forecast)
        score = try? c.decodeIfPresent(Score.self, forKey: .score)
    }
}

public struct Account: Decodable, Sendable, Identifiable {
    public var id: String
    public var inst: String
    public var name: String
    public var mask: String?
    public var type: String
    public var subtype: String?
    public var balance: Double?
    public var limit: Double?
    public var min: Double?
    public var due: String?
    public var overdue: Bool?
    public var usedBy: String?
    public var stmt: Double?

    /// Cards and loans are debts: the balance is what is owed.
    public var isDebt: Bool { type == "credit" || type == "loan" }
}

public struct Txn: Decodable, Sendable, Identifiable {
    public var id: String
    public var account: String
    public var date: String          // yyyy-MM-dd
    public var name: String
    public var amount: Double        // positive is money out
    public var group: String?
    public var flow: String          // internal, income, inflow, invest, work, spend
    public var pending: Bool
    public var person: String?        // who spent it: a person's name, or "Shared"
    public var raw: String = ""       // the bank's own text
    public var originalName: String?  // when renamed: the bank's name
    public var ruleId: Int?           // the rename/recategorize rule that applies
    public var ruleScope: String?     // "merchant" or "txn"
    public var ruleCategory: String?
    public var originalGroup: String? // when the category was changed by someone
    public var cardMember: String?
    public var fromSavings: Bool = false
    public var splitOf: String?       // a split part: the whole transaction's id
    public var splitIndex: Int?
    public var splitCount: Int?
    public var splitTotal: Double?
    public var splitNote: String?
    public var splitStale: Bool = false
    /// Set by `Ledger.matching` on the one row that stands for a whole split purchase: its parts, in order.
    /// Not sent by the server.
    public var parts: [Txn] = []

    enum CodingKeys: String, CodingKey {
        case id, account = "a", date = "d", name = "n", amount = "amt", group = "g", flow = "f", pending = "p", person = "u"
        case raw, originalName = "on", ruleId = "rid", ruleScope = "rs", ruleCategory = "rc", originalGroup = "og", cardMember = "o"
        case fromSavings = "s", splitOf = "sp", splitIndex = "spi", splitCount = "spn", splitTotal = "spt", splitNote = "sn", splitStale = "ss"
    }

    public init(id: String, account: String, date: String, name: String, amount: Double, group: String?, flow: String,
                pending: Bool = false, person: String? = nil, raw: String = "") {
        self.id = id; self.account = account; self.date = date; self.name = name; self.amount = amount
        self.group = group; self.flow = flow; self.pending = pending; self.person = person; self.raw = raw
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decode(String.self, forKey: .id)
        account = try c.decode(String.self, forKey: .account)
        date = try c.decode(String.self, forKey: .date)
        name = try c.decode(String.self, forKey: .name)
        amount = try c.decode(Double.self, forKey: .amount)
        group = try c.decodeIfPresent(String.self, forKey: .group)
        flow = try c.decode(String.self, forKey: .flow)
        pending = try c.decodeIfPresent(Bool.self, forKey: .pending) ?? false
        person = try c.decodeIfPresent(String.self, forKey: .person)
        raw = (try? c.decodeIfPresent(String.self, forKey: .raw)) ?? ""
        originalName = try? c.decodeIfPresent(String.self, forKey: .originalName)
        ruleId = try? c.decodeIfPresent(Int.self, forKey: .ruleId)
        ruleScope = try? c.decodeIfPresent(String.self, forKey: .ruleScope)
        ruleCategory = try? c.decodeIfPresent(String.self, forKey: .ruleCategory)
        originalGroup = try? c.decodeIfPresent(String.self, forKey: .originalGroup)
        cardMember = try? c.decodeIfPresent(String.self, forKey: .cardMember)
        fromSavings = ((try? c.decodeIfPresent(Int.self, forKey: .fromSavings)) ?? 0) != 0
        splitOf = try? c.decodeIfPresent(String.self, forKey: .splitOf)
        splitIndex = try? c.decodeIfPresent(Int.self, forKey: .splitIndex)
        splitCount = try? c.decodeIfPresent(Int.self, forKey: .splitCount)
        splitTotal = try? c.decodeIfPresent(Double.self, forKey: .splitTotal)
        splitNote = try? c.decodeIfPresent(String.self, forKey: .splitNote)
        splitStale = ((try? c.decodeIfPresent(Int.self, forKey: .splitStale)) ?? 0) != 0
    }
}

public struct Insight: Decodable, Sendable, Identifiable {
    public var id: String
    public var severity: String      // action, watch, info
    public var title: String
    public var detail: String
}

public struct Recurring: Decodable, Sendable, Identifiable {
    public var name: String
    public var freq: String?
    public var typical: Double?
    public var lastDate: String?
    public var id: String { name }
}

public struct NetWorth: Decodable, Sendable {
    public var assets: Double
    public var liabilities: Double
    public var net: Double
}

public struct Forecast: Decodable, Sendable {
    public struct Day: Decodable, Sendable, Identifiable { public var date: String; public var balance: Double; public var id: String { date } }
    public struct Low: Decodable, Sendable { public var date: String; public var balance: Double }
    public struct Event: Decodable, Sendable, Identifiable {
        public var date: String
        public var name: String
        public var amount: Double    // negative is money out
        public var kind: String
        public var balanceAfter: Double?
        public var id: String { "\(date)|\(name)|\(amount)" }
    }
    public var account: String?
    public var startBalance: Double?
    public var threshold: Double?
    public var horizonDays: Int?
    public var days: [Day]
    public var low: Low?
    public var belowThreshold: Bool?
    public var events: [Event]
}

public struct Score: Decodable, Sendable {
    public struct Part: Decodable, Sendable, Identifiable {
        public var key: String
        public var label: String
        public var points: Double
        public var fact: String
        public var tip: String?
        public var id: String { key }
    }
    public var score: Int?
    public var verdict: String?
    public var parts: [Part]
    public var note: String?
    public var change: Double?

    enum CodingKeys: String, CodingKey { case score, verdict, parts, note, change }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        score = try? c.decodeIfPresent(Int.self, forKey: .score)
        verdict = try? c.decodeIfPresent(String.self, forKey: .verdict)
        parts = (try? c.decodeIfPresent([Part].self, forKey: .parts)) ?? []
        note = try? c.decodeIfPresent(String.self, forKey: .note)
        change = try? c.decodeIfPresent(Double.self, forKey: .change)
    }
}

// MARK: sign-in

/// `GET /api/app/config`: how this server wants people to sign in, known before anyone does.
public struct AppConfig: Decodable, Sendable {
    public enum SignIn: String, Decodable, Sendable { case password, sso }
    public var name: String?
    public var apiVersion: Int?
    public var signin: SignIn
    public var pairing: Bool

    enum CodingKeys: String, CodingKey { case name, apiVersion, signin, pairing }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        name = try c.decodeIfPresent(String.self, forKey: .name)
        apiVersion = try c.decodeIfPresent(Int.self, forKey: .apiVersion)
        // A method this app doesn't know (a newer server) is treated as the password form, the common case.
        signin = (try? c.decodeIfPresent(SignIn.self, forKey: .signin)) ?? .password
        pairing = try c.decodeIfPresent(Bool.self, forKey: .pairing) ?? false
    }
}

// MARK: pairing and identity

public struct Pairing: Decodable, Sendable {
    public struct User: Decodable, Sendable { public var name: String?; public var email: String? }
    public struct Server: Decodable, Sendable { public var name: String?; public var apiVersion: Int? }
    public var token: String
    public var scope: String
    public var expiresAt: Int?
    public var user: User?
    public var server: Server?
}

public struct Me: Decodable, Sendable {
    public struct Server: Decodable, Sendable {
        public var name: String?
        public var apiVersion: Int?
        public var currency: String?
        public var locale: String?
        public var chat: Bool?
        public var review: Bool?
        /// What the server's AI service is called ("Claude", "ChatGPT", "your local AI"...); nil on older servers.
        public var aiName: String?
        public var people: Bool?
        public var plaid: Bool?
    }
    /// One of the person's households on this server (a server can hold several).
    public struct Household: Decodable, Sendable, Hashable, Identifiable {
        public var id: Int
        public var name: String
        public var role: String?
        public init(id: Int, name: String, role: String? = nil) { self.id = id; self.name = name; self.role = role }
    }
    public var name: String?
    public var email: String?
    public var role: String?      // in the household being looked at; nil when the person is in none
    public var scope: String?
    public var device: String?
    public var server: Server?
    public var household: Household?      // the one being looked at
    public var households: [Household]?   // every household the person is in
    public var invitations: Int?          // how many wait for them
    public var admin: Bool?
}

public extension JSONDecoder {
    /// The decoder every server response goes through (snake_case keys become camelCase).
    static var rexbank: JSONDecoder {
        let d = JSONDecoder()
        d.keyDecodingStrategy = .convertFromSnakeCase
        return d
    }
}
