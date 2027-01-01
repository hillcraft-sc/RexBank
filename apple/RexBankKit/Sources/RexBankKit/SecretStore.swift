import Foundation
import Security

/// Where the device token lives. The real one is the Keychain; tests use memory.
public protocol SecretStore: Sendable {
    func read(_ key: String) -> String?
    func write(_ value: String, for key: String) throws
    func delete(_ key: String)
}

public struct KeychainError: Error, LocalizedError {
    public let status: OSStatus
    public var errorDescription: String? { "The Keychain refused to save the sign-in (error \(status))." }
}

/// Keychain storage that stays on this device: not synced to iCloud and not restored onto another phone,
/// readable after the first unlock so a background refresh can work.
///
/// It uses the data-protection keychain on every platform. On iOS that is the only kind; on macOS it has to be
/// asked for, or items land in the older login keychain, whose access list names the exact build that saved
/// them, so every new build (an Xcode run, a TestFlight update) asks for the Mac's password. The data-protection
/// keychain ties access to the app's identity instead. It needs a build signed with a developer team; an
/// unsigned build ("Sign to Run Locally") gets errSecMissingEntitlement and falls back to the login keychain.
/// A token saved by an older version in the login keychain is moved over the first time it's read.
public struct KeychainStore: SecretStore {
    let service: String
    public init(service: String = "app.rexbank.device") { self.service = service }

    private func query(_ key: String, modern: Bool) -> [String: Any] {
        var q: [String: Any] = [kSecClass as String: kSecClassGenericPassword, kSecAttrService as String: service,
                                kSecAttrAccount as String: key]
        // Always say which keychain. Left unset, a signed, sandboxed Mac app's queries reach the data-protection keychain
        // too, so deleting "the old login-keychain copy" after saving deleted the token that had just been saved.
        q[kSecUseDataProtectionKeychain as String] = modern
        return q
    }

    private func copy(_ key: String, modern: Bool) -> String? {
        var q = query(key, modern: modern)
        q[kSecReturnData as String] = true
        q[kSecMatchLimit as String] = kSecMatchLimitOne
        var out: CFTypeRef?
        guard SecItemCopyMatching(q as CFDictionary, &out) == errSecSuccess, let data = out as? Data else { return nil }
        return String(data: data, encoding: .utf8)
    }

    private func add(_ value: String, for key: String, modern: Bool) -> OSStatus {
        SecItemDelete(query(key, modern: modern) as CFDictionary)
        var q = query(key, modern: modern)
        q[kSecValueData as String] = Data(value.utf8)
        q[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly
        q[kSecAttrSynchronizable as String] = false
        return SecItemAdd(q as CFDictionary, nil)
    }

    public func read(_ key: String) -> String? {
        if let value = copy(key, modern: true) { return value }
        #if os(macOS)
        // Saved by an older version in the login keychain: move it, so this is the last time macOS asks.
        guard let old = copy(key, modern: false) else { return nil }
        if add(old, for: key, modern: true) == errSecSuccess { SecItemDelete(query(key, modern: false) as CFDictionary) }
        return old
        #else
        return nil
        #endif
    }

    public func write(_ value: String, for key: String) throws {
        var status = add(value, for: key, modern: true)
        #if os(macOS)
        if status == errSecMissingEntitlement { status = add(value, for: key, modern: false) }   // unsigned build
        else if status == errSecSuccess { SecItemDelete(query(key, modern: false) as CFDictionary) }  // no stale copy
        #endif
        guard status == errSecSuccess else { throw KeychainError(status: status) }
    }

    public func delete(_ key: String) {
        SecItemDelete(query(key, modern: true) as CFDictionary)
        #if os(macOS)
        SecItemDelete(query(key, modern: false) as CFDictionary)
        #endif
    }
}

public final class MemoryStore: SecretStore, @unchecked Sendable {
    private let lock = NSLock()
    private var items: [String: String] = [:]
    public init() {}
    public func read(_ key: String) -> String? { lock.withLock { items[key] } }
    public func write(_ value: String, for key: String) throws { lock.withLock { items[key] = value } }
    public func delete(_ key: String) { lock.withLock { _ = items.removeValue(forKey: key) } }
}
