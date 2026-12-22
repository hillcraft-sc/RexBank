import Foundation

/// The last dashboard, kept so the app opens without a connection. It holds balances and transactions, so it
/// is stored with file protection, left out of backups, and deleted when the app signs out.
public struct OfflineCopy: Sendable {
    public struct Saved: Codable, Sendable {
        public var etag: String?
        public var savedAt: Date
        public var json: Data
    }

    let url: URL

    public init(directory: URL) {
        self.url = directory.appendingPathComponent("last-dashboard.json")
    }

    public static func standard() -> OfflineCopy {
        let base = (try? FileManager.default.url(for: .applicationSupportDirectory, in: .userDomainMask, appropriateFor: nil, create: true))
            ?? FileManager.default.temporaryDirectory
        let dir = base.appendingPathComponent("RexBank", isDirectory: true)
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        return OfflineCopy(directory: dir)
    }

    public func save(raw: Data, etag: String?, at date: Date = Date()) {
        guard let data = try? JSONEncoder().encode(Saved(etag: etag, savedAt: date, json: raw)) else { return }
        #if os(iOS)
        let options: Data.WritingOptions = [.atomic, .completeFileProtection]
        #else
        let options: Data.WritingOptions = [.atomic]
        #endif
        try? data.write(to: url, options: options)
        var u = url
        var values = URLResourceValues()
        values.isExcludedFromBackup = true
        try? u.setResourceValues(values)
    }

    public func load() -> (dashboard: Dashboard, etag: String?, savedAt: Date, raw: Data)? {
        guard let data = try? Data(contentsOf: url), let s = try? JSONDecoder().decode(Saved.self, from: data),
              let d = try? JSONDecoder.rexbank.decode(Dashboard.self, from: s.json) else { return nil }
        return (d, s.etag, s.savedAt, s.json)
    }

    public func delete() { try? FileManager.default.removeItem(at: url) }
}
