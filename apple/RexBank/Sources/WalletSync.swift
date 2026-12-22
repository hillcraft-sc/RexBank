import Foundation
import RexBankKit
#if os(iOS) && REXBANK_FINANCEKIT
import FinanceKit
#endif

/// Apple Card, Apple Cash and Savings from Wallet, read on the phone through Apple's FinanceKit and sent to the
/// person's own server (`POST /api/wallet/sync`, see docs/api.md).
///
/// Optional in two ways. It is only compiled in when the build sets `REXBANK_FINANCEKIT = YES` in Local.xcconfig,
/// which also adds Apple's FinanceKit entitlement: without that entitlement the system stops the app the moment it
/// asks for access, so the code stays out of every build until Apple has granted the entitlement. And even then it
/// does nothing until the person switches it on; the monthly CSV import keeps working either way.
@MainActor @Observable
final class WalletSync {
    static let shared = WalletSync()

    #if os(iOS) && REXBANK_FINANCEKIT
    static let compiledIn = true
    #else
    static let compiledIn = false
    #endif

    private(set) var running = false
    private(set) var message: String?
    private(set) var lastSync: Date?
    /// Switched on by the person. Kept on this device only.
    private(set) var enabled: Bool
    var owner: String {
        didSet { UserDefaults.standard.set(owner, forKey: Keys.owner) }
    }

    private enum Keys {
        static let enabled = "wallet.enabled", last = "wallet.lastSync", owner = "wallet.owner", accounts = "wallet.accounts"
    }

    private init() {
        let d = UserDefaults.standard
        enabled = WalletSync.compiledIn && d.bool(forKey: Keys.enabled)
        lastSync = d.object(forKey: Keys.last) as? Date
        owner = d.string(forKey: Keys.owner) ?? ""
    }

    private func setEnabled(_ on: Bool) {
        enabled = on
        UserDefaults.standard.set(on, forKey: Keys.enabled)
    }

    /// Whether Wallet data can be read here at all: false in countries FinanceKit doesn't cover, on a device
    /// with no supported Wallet accounts, or in a build without the code.
    var available: Bool {
        #if os(iOS) && REXBANK_FINANCEKIT
        if #available(iOS 17.4, *) { FinanceStore.isDataAvailable(.financialData) } else { false }
        #else
        false
        #endif
    }

    /// Ask the person for access, then do a first sync. Safe to call again.
    func enable(model: AppModel) async {
        message = nil
        #if os(iOS) && REXBANK_FINANCEKIT
        guard #available(iOS 17.4, *), available else {
            message = "Wallet accounts can't be read on this iPhone. Apple offers this only in some countries, and only for Apple Card, Apple Cash and Savings. Use the statement import instead."
            return
        }
        do {
            let status = try await FinanceStore.shared.requestAuthorization()
            guard status == .authorized else {
                message = "Access to Wallet wasn't allowed, so nothing was read. You can allow it later in the iPhone's Settings, or keep using the statement import."
                return
            }
        } catch {
            message = "Couldn't ask Wallet for access: \(error.localizedDescription)"
            return
        }
        setEnabled(true)
        await sync(model: model, force: true)
        #else
        message = "This version of the app can't read Wallet. Use the statement import."
        #endif
    }

    /// Stop reading Wallet. What is already on the server stays unless `forget` is true, which removes only the accounts this phone sent.
    func disable(model: AppModel, forget: Bool) async {
        setEnabled(false)
        message = nil
        guard forget else { return }
        guard let mine = UserDefaults.standard.array(forKey: Keys.accounts) as? [[String: String]], !mine.isEmpty else {
            message = "Stopped. This phone hasn't sent any accounts, so there's nothing of its to remove."
            return
        }
        do { _ = try await model.change("/api/wallet/remove", ["accounts": .array(mine.map { .object($0.mapValues { .string($0) }) })]) }
        catch { message = "Stopped, but couldn't remove the accounts from the server: \(error.localizedDescription)" }
    }

    /// Called when the app comes to the front: syncs at most once an hour.
    func syncIfDue(model: AppModel) async {
        guard enabled, model.canEdit, !running else { return }
        if let lastSync, Date().timeIntervalSince(lastSync) < 3600 { return }
        await sync(model: model, force: false)
    }

    func sync(model: AppModel, force: Bool) async {
        guard enabled, !running else { return }
        #if os(iOS) && REXBANK_FINANCEKIT
        running = true
        defer { running = false }
        guard #available(iOS 17.4, *) else { return }
        do {
            let (accounts, transactions) = try await WalletReader.read()
            try await WalletReader.send(accounts: accounts, transactions: transactions, owner: owner, model: model)
            lastSync = Date()
            UserDefaults.standard.set(lastSync, forKey: Keys.last)
            // The accounts this phone sent, so "stop and remove" touches only these.
            UserDefaults.standard.set(accounts.map { ["id": $0["id"].str, "institution": $0["institution"].str] }, forKey: Keys.accounts)
            message = nil
        } catch {
            if force || lastSync == nil { message = "Couldn't sync Wallet: \(error.localizedDescription)" }
        }
        #endif
    }
}

#if os(iOS) && REXBANK_FINANCEKIT
/// The FinanceKit side: reads accounts, balances and transactions, and shapes them as the server wants them.
@available(iOS 17.4, *)
enum WalletReader {
    static func read() async throws -> ([JSON], [JSON]) {
        let store = FinanceStore.shared
        let accounts = try await store.accounts(query: AccountQuery(sortDescriptors: [], predicate: nil, limit: nil, offset: nil))
        let balances = try await store.accountBalances(query: AccountBalanceQuery(sortDescriptors: [], predicate: nil, limit: nil, offset: nil))

        var shaped: [JSON] = []
        var ids = Set<UUID>()
        for account in accounts {
            let info = describe(account)
            ids.insert(info.id)
            let balance = balances.first { $0.accountID == info.id }.flatMap { money(of: $0, liability: info.kind == "credit") }
            shaped.append(["id": .string(info.id.uuidString), "name": .string(info.name), "institution": .string(info.institution),
                           "kind": .string(info.kind), "currency": .string(info.currency),
                           "balance": balance.map { .number($0) } ?? .null])
        }

        let txns = try await store.transactions(query: TransactionQuery(
            sortDescriptors: [SortDescriptor(\Transaction.transactionDate, order: .reverse)], predicate: nil, limit: nil, offset: nil))
        var out: [JSON] = []
        for t in txns where ids.contains(t.accountID) {
            switch t.status {
            case .rejected, .memo: continue   // never happened, or only a note
            default: break
            }
            let name = t.merchantName ?? t.transactionDescription
            let amount = NSDecimalNumber(decimal: t.transactionAmount.amount).doubleValue
            var row: [String: JSON] = [
                "id": .string(t.id.uuidString), "account": .string(t.accountID.uuidString), "date": .string(day(t.transactionDate)),
                "name": .string(name), "amount": .number(abs(amount)),
                "direction": .string(t.creditDebitIndicator == .debit ? "out" : "in"),
                "pending": .bool(t.status == .pending || t.status == .authorized)]
            if let m = t.merchantName { row["merchant"] = .string(m) }
            if let mcc = t.merchantCategoryCode { row["mcc"] = .number(Double(mcc.rawValue)) }
            out.append(.object(row))
        }
        return (shaped, out)
    }

    /// In parts, so no request is huge. The first part tells the server to drop pending rows Apple no longer lists.
    static func send(accounts: [JSON], transactions: [JSON], owner: String, model: AppModel) async throws {
        let size = 1000
        var start = 0
        var first = true
        repeat {
            let part = Array(transactions[start..<min(start + size, transactions.count)])
            var body: [String: JSON] = ["accounts": .array(accounts), "transactions": .array(part), "replace_pending": .bool(first)]
            if !owner.isEmpty { body["owner"] = .string(owner) }
            _ = try await model.change("/api/wallet/sync", .object(body), refresh: start + size >= transactions.count)
            first = false
            start += size
        } while start < transactions.count
    }

    private static func describe(_ account: FinanceKit.Account) -> (id: UUID, name: String, institution: String, kind: String, currency: String) {
        switch account {
        case .asset(let a):
            let name = a.displayName
            return (a.id, name, a.institutionName, name.localizedCaseInsensitiveContains("saving") ? "savings" : "checking", a.currencyCode)
        case .liability(let a):
            return (a.id, a.displayName, a.institutionName, "credit", a.currencyCode)
        @unknown default:
            return (UUID(), "Apple account", "Apple Wallet", "checking", "USD")
        }
    }

    /// What the person sees: money held, or for a card the amount owed.
    private static func money(of b: AccountBalance, liability: Bool) -> Double? {
        let balance: Balance
        switch b.currentBalance {
        case .available(let x): balance = x
        case .booked(let x): balance = x
        case .availableAndBooked(let booked, _): balance = booked
        @unknown default: return nil
        }
        let value = NSDecimalNumber(decimal: balance.amount.amount).doubleValue
        // A card's balance is owed when it is a debit; money held is a credit.
        let positive = liability ? balance.creditDebitIndicator == .debit : balance.creditDebitIndicator == .credit
        return positive ? value : -value
    }

    private static func day(_ date: Date) -> String {
        let f = DateFormatter()
        f.locale = Locale(identifier: "en_US_POSIX")
        f.dateFormat = "yyyy-MM-dd"
        return f.string(from: date)
    }
}
#endif
