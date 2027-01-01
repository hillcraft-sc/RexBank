import Foundation
import Testing
@testable import RexBankKit

/// The real Keychain, under a throwaway service name that is removed afterwards. `swift test` runs unsigned, so on
/// macOS this covers the fallback to the login keychain; a signed app build uses the data-protection keychain.
@Suite("Keychain store") struct KeychainTests {
    @Test func saveReadReplaceDelete() throws {
        let store = KeychainStore(service: "app.rexbank.test.\(UUID().uuidString)")
        defer { store.delete("token") }
        #expect(store.read("token") == nil)
        try store.write("first", for: "token")
        #expect(store.read("token") == "first")
        try store.write("second", for: "token")
        #expect(store.read("token") == "second")
        store.delete("token")
        #expect(store.read("token") == nil)
    }
}
