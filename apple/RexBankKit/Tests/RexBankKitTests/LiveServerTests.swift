import Foundation
import Testing
@testable import RexBankKit

/// Runs only when smoke/apple_client.py starts a real server and passes REXBANK_URL, REXBANK_EMAIL, REXBANK_PASSWORD,
/// REXBANK_TOTP_SECRET and REXBANK_CODE (a pairing code).
@Suite("Against a real server", .serialized,
       .enabled(if: ProcessInfo.processInfo.environment["REXBANK_URL"] != nil, "needs smoke/apple_client.py"))
struct LiveServerTests {
    let env = ProcessInfo.processInfo.environment

    func server() throws -> URL { try #require(ServerAddress.normalize(env["REXBANK_URL"] ?? "")) }

    /// Everything an app does once it holds a token: read, be refused what it may not reach, sign out.
    func useAndSignOut(_ pairing: Pairing, device: String) async throws {
        #expect(pairing.token.hasPrefix("rbk_") && pairing.scope == "write")
        let client = APIClient(base: try server(), token: pairing.token)
        let me = try await client.me()
        #expect(me.device == device && me.scope == "write")
        #expect(me.server?.currency?.count == 3 && me.server?.locale?.contains("-") == true)

        let first = try #require(try await client.dashboard())
        #expect(first.dashboard.accounts.count > 0 && first.dashboard.txns.count > 0 && first.dashboard.score?.score != nil)
        #expect(TodaySummary(first.dashboard).spentThisMonth >= 0)
        if let etag = first.etag { #expect(try await client.dashboard(etag: etag) == nil) }

        // A follow-up question stays in the same conversation (the stand-in AI answers with how many it was sent).
        var conversation: String?
        for n in 1...2 {
            var text = ""
            for try await ev in client.chat("Question \(n)?", conversation: conversation, deep: false) {
                if ev["type"].str == "conversation" { conversation = ev["id"].string }
                if ev["type"].str == "text" { text += ev["text"].str }
            }
            #expect(text == "Let me check.\n\nQuestion \(n) of this chat.")
        }
        let saved = try await client.get("/api/chat/conversations/\(try #require(conversation))")
        #expect(saved["messages"].array.count == 4)
        #expect(saved["messages"][3]["text"].str == "Let me check.\n\nQuestion 2 of this chat.")

        // What an app token must never reach (making pairing codes for more devices) is refused, even though the token
        // is valid. Everything else under /api is open to apps since they reached parity with the web.
        await #expect(throws: APIError.forbidden("Not available to apps.")) {
            _ = try await client.send("/api/devices/pair", method: "POST", body: Data("{}".utf8))
        }

        try await client.signOut()
        await #expect(throws: APIError.unauthorized) { _ = try await client.me() }
    }

    @Test func theServerSaysHowToSignIn() async throws {
        let c = try await APIClient.config(server: try server())
        #expect(c.signin == .password && c.pairing == true && c.name?.isEmpty == false)
    }

    @Test func signInWithEmailPasswordAndAuthenticatorCode() async throws {
        let email = try #require(env["REXBANK_EMAIL"]), password = try #require(env["REXBANK_PASSWORD"])
        let secret = try #require(env["REXBANK_TOTP_SECRET"])
        // Wrong details come back as the server's own words, and are not "signed out".
        await #expect(throws: APIError.self) {
            try await APIClient.signIn(server: try server(), email: email, password: "not the password", code: "000000", device: "x")
        }
        let p = try await APIClient.signIn(server: try server(), email: email, password: password,
                                           code: TOTP.code(secret: secret), device: "Swift test phone")
        #expect(p.user?.email == email)
        try await useAndSignOut(p, device: "Swift test phone")
    }

    @Test func pairWithACodeThatWorksOnce() async throws {
        let code = try #require(env["REXBANK_CODE"])
        let p = try await APIClient.pair(server: try server(), code: code, device: "Swift test device")
        await #expect(throws: APIError.self) { try await APIClient.pair(server: try server(), code: code, device: "again") }
        try await useAndSignOut(p, device: "Swift test device")
    }
}
