import Foundation
import Testing
@testable import RexBankKit

/// A stand-in network: each test sets `handler`, which sees the request and answers.
final class StubProtocol: URLProtocol, @unchecked Sendable {
    nonisolated(unsafe) static var handler: (@Sendable (URLRequest) -> (Int, [String: String], Data))?
    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func startLoading() {
        guard let h = Self.handler else { client?.urlProtocol(self, didFailWithError: URLError(.badServerResponse)); return }
        let (status, headers, body) = h(request)
        let r = HTTPURLResponse(url: request.url!, statusCode: status, httpVersion: nil, headerFields: headers)!
        client?.urlProtocol(self, didReceive: r, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: body)
        client?.urlProtocolDidFinishLoading(self)
    }
    override func stopLoading() {}
}

func stubSession() -> URLSession {
    let c = URLSessionConfiguration.ephemeral
    c.protocolClasses = [StubProtocol.self]
    return URLSession(configuration: c)
}

@Suite("API client", .serialized) struct APIClientTests {
    let base = URL(string: "https://money.example.com")!

    @Test func pairingSendsTheCodeAndReturnsTheToken() async throws {
        StubProtocol.handler = { req in
            #expect(req.url?.path == "/api/pair" && req.httpMethod == "POST")
            #expect(req.value(forHTTPHeaderField: "Authorization") == nil)
            let body = req.httpBodyStream.flatMap { s -> Data? in
                s.open(); defer { s.close() }
                var d = Data(); var buf = [UInt8](repeating: 0, count: 1024)
                while s.hasBytesAvailable { let n = s.read(&buf, maxLength: 1024); if n <= 0 { break }; d.append(buf, count: n) }
                return d
            } ?? req.httpBody ?? Data()
            let sent = (try? JSONSerialization.jsonObject(with: body) as? [String: String]) ?? [:]
            #expect(sent["code"] == "K7QD-4MX2-9PTW" && sent["device"] == "Pat's iPhone")
            return (200, [:], Data(#"{"token":"rbk_secret","scope":"read","expires_at":1798000000,"user":{"name":"Pat"},"server":{"name":"RexBank","api_version":1}}"#.utf8))
        }
        let p = try await APIClient.pair(server: base, code: " K7QD-4MX2-9PTW ", device: "Pat's iPhone", session: stubSession())
        #expect(p.token == "rbk_secret" && p.scope == "read" && p.user?.name == "Pat" && p.server?.apiVersion == 1)
    }

    @Test func aChosenHouseholdIsSentWithEveryRequest() async throws {
        StubProtocol.handler = { req in
            #expect(req.value(forHTTPHeaderField: "X-Household") == "7")
            return (200, [:], Data(#"{"name":"Pat","role":"member","household":{"id":7,"name":"Beach house"},"households":[{"id":3,"name":"Home","role":"owner"},{"id":7,"name":"Beach house","role":"member"}],"invitations":1,"admin":false}"#.utf8))
        }
        let me = try await APIClient(base: base, token: "rbk_x", household: 7, session: stubSession()).me()
        #expect(me.household?.id == 7 && me.households?.map(\.name) == ["Home", "Beach house"] && me.invitations == 1 && me.admin == false)
    }

    @Test func noHouseholdIsItsOwnError() async {
        StubProtocol.handler = { req in
            #expect(req.value(forHTTPHeaderField: "X-Household") == nil)
            return (403, [:], Data(#"{"error":"You're not in a household on this server yet.","no_household":true}"#.utf8))
        }
        await #expect(throws: APIError.noHousehold) {
            try await APIClient(base: base, token: "rbk_x", session: stubSession()).dashboard()
        }
        StubProtocol.handler = { _ in (403, [:], Data(#"{"error":"This device is paired read-only."}"#.utf8)) }
        await #expect(throws: APIError.forbidden("This device is paired read-only.")) {
            try await APIClient(base: base, token: "rbk_x", session: stubSession()).post("/api/goals/save")
        }
    }

    @Test func pairingCodesSurviveKeyboardPunctuation() {
        #expect(APIClient.cleanCode("k7qd-4mx2-9ptw") == "K7QD-4MX2-9PTW")
        #expect(APIClient.cleanCode(" K7QD\u{2013}4MX2\u{2014}9PTW ") == "K7QD-4MX2-9PTW")   // en and em dashes
        #expect(APIClient.cleanCode("K7QD 4MX2 9PTW") == "K7QD-4MX2-9PTW")
        #expect(APIClient.cleanCode("K7QD4MX29PTW") == "K7QD-4MX2-9PTW")
        #expect(APIClient.cleanCode("short") == "SHORT")
    }

    @Test func aWrongCodeShowsTheServersMessage() async {
        StubProtocol.handler = { _ in (400, [:], Data(#"{"error":"That code is wrong, used or expired."}"#.utf8)) }
        await #expect(throws: APIError.rejected("That code is wrong, used or expired.")) {
            try await APIClient.pair(server: base, code: "X", device: "d", session: stubSession())
        }
    }

    @Test func aTokenThatIsNotRbkIsRefused() async {
        StubProtocol.handler = { _ in (200, [:], Data(#"{"token":"hello","scope":"read"}"#.utf8)) }
        await #expect(throws: APIError.badResponse) { try await APIClient.pair(server: base, code: "X", device: "d", session: stubSession()) }
    }

    @Test func everyRequestCarriesExactlyOneBearerHeader() async throws {
        StubProtocol.handler = { req in
            #expect(req.value(forHTTPHeaderField: "Authorization") == "Bearer rbk_t")
            return (200, [:], Data(#"{"name":"Pat","scope":"read","device":"Pat's iPhone","server":{"currency":"EUR","locale":"de-DE","api_version":1}}"#.utf8))
        }
        let me = try await APIClient(base: base, token: "rbk_t", session: stubSession()).me()
        #expect(me.server?.currency == "EUR" && me.server?.locale == "de-DE" && me.device == "Pat's iPhone")
    }

    @Test func dashboardUsesETagAnd304MeansNothingNew() async throws {
        let raw = try fixtureData()
        StubProtocol.handler = { req in
            if req.value(forHTTPHeaderField: "If-None-Match") == "W/\"abc\"" { return (304, [:], Data()) }
            return (200, ["ETag": "W/\"abc\""], raw)
        }
        let client = APIClient(base: base, token: "rbk_t", session: stubSession())
        let first = try #require(try await client.dashboard())
        #expect(first.etag == "W/\"abc\"" && first.dashboard.txns.count == 339 && first.raw == raw)
        #expect(try await client.dashboard(etag: "W/\"abc\"") == nil)
    }

    @Test(arguments: [(401, APIError.unauthorized), (429, .rateLimited), (409, .rejected("The server said no (409)."))])
    func statusCodesBecomeClearErrors(status: Int, expected: APIError) async {
        StubProtocol.handler = { _ in (status, [:], Data("{}".utf8)) }
        await #expect(throws: expected) { try await APIClient(base: base, token: "rbk_t", session: stubSession()).me() }
    }

    @Test func noDashboardYetIsItsOwnError() async {
        StubProtocol.handler = { _ in (404, [:], Data("{}".utf8)) }
        await #expect(throws: APIError.noData) { try await APIClient(base: base, token: "rbk_t", session: stubSession()).dashboard() }
    }

    @Test func getAndPostSendWhatTheWebSends() async throws {
        nonisolated(unsafe) var seen: [(String, String, String)] = []
        StubProtocol.handler = { req in
            let body = req.httpBodyStream.map { s -> String in
                s.open(); defer { s.close() }
                var d = Data(); var buf = [UInt8](repeating: 0, count: 4096)
                while s.hasBytesAvailable { let n = s.read(&buf, maxLength: buf.count); if n <= 0 { break }; d.append(buf, count: n) }
                return String(decoding: d, as: UTF8.self)
            } ?? ""
            seen.append((req.httpMethod ?? "", req.url?.absoluteString ?? "", body))
            if req.httpMethod == "POST" && req.url?.path == "/api/goals/save" { return (400, [:], Data(#"{"error":"Give the goal a name."}"#.utf8)) }
            return (200, [:], Data(#"{"month":"2026-12","plan":{"income":4200}}"#.utf8))
        }
        let client = APIClient(base: base, token: "rbk_t", session: stubSession())
        let k = try await client.get("/api/kakeibo", query: ["month": "2026-12"])
        #expect(k["plan"]["income"].num == 4200)
        try await client.post("/api/kakeibo/plan", ["month": "2026-12", "income": 4200])
        await #expect(throws: APIError.rejected("Give the goal a name.")) { try await client.post("/api/goals/save", ["name": ""]) }
        #expect(seen[0].0 == "GET" && seen[0].1.hasSuffix("/api/kakeibo?month=2026-12"))
        #expect(seen[1].0 == "POST" && (try? JSON(Data(seen[1].2.utf8)))?["income"].num == 4200)
    }

    @Test func notAvailableToAppsKeepsTheMessage() async {
        StubProtocol.handler = { _ in (403, [:], Data(#"{"error":"Not available to apps."}"#.utf8)) }
        await #expect(throws: APIError.forbidden("Not available to apps.")) {
            try await APIClient(base: base, token: "rbk_t", session: stubSession()).me()
        }
    }

    @Test func configTellsTheAppHowToSignIn() async throws {
        StubProtocol.handler = { req in
            #expect(req.url?.path == "/api/app/config" && req.value(forHTTPHeaderField: "Authorization") == nil)
            return (200, [:], Data(#"{"name":"RexBank","api_version":1,"signin":"password","pairing":true}"#.utf8))
        }
        let c = try await APIClient.config(server: base, session: stubSession())
        #expect(c.signin == .password && c.pairing && c.name == "RexBank")
        StubProtocol.handler = { _ in (200, [:], Data(#"{"signin":"sso"}"#.utf8)) }
        let s = try await APIClient.config(server: base, session: stubSession())
        #expect(s.signin == .sso && s.pairing == false)
        StubProtocol.handler = { _ in (200, [:], Data(#"{"signin":"quantum"}"#.utf8)) }
        #expect(try await APIClient.config(server: base, session: stubSession()).signin == .password)
    }

    @Test func signInSendsTheDetailsAndReturnsTheToken() async throws {
        StubProtocol.handler = { req in
            #expect(req.url?.path == "/api/app/signin" && req.httpMethod == "POST" && req.value(forHTTPHeaderField: "Authorization") == nil)
            let body = req.httpBodyStream.flatMap { s -> Data? in
                s.open(); defer { s.close() }
                var d = Data(); var buf = [UInt8](repeating: 0, count: 1024)
                while s.hasBytesAvailable { let n = s.read(&buf, maxLength: 1024); if n <= 0 { break }; d.append(buf, count: n) }
                return d
            } ?? req.httpBody ?? Data()
            let sent = (try? JSONSerialization.jsonObject(with: body) as? [String: String]) ?? [:]
            #expect(sent["email"] == "ann@example.com" && sent["password"] == "pw words" && sent["code"] == "123456" && sent["device"] == "Ann's iPhone")
            return (200, [:], Data(#"{"token":"rbk_x","scope":"write","user":{"name":"Ann"}}"#.utf8))
        }
        let p = try await APIClient.signIn(server: base, email: " ann@example.com ", password: "pw words", code: "123 456", device: "Ann's iPhone", session: stubSession())
        #expect(p.token == "rbk_x" && p.scope == "write")
    }

    @Test func aWrongPasswordShowsTheServersMessageNotSignedOut() async {
        StubProtocol.handler = { _ in (401, [:], Data(#"{"error":"Email, password or code didn't match."}"#.utf8)) }
        await #expect(throws: APIError.rejected("Email, password or code didn't match.")) {
            try await APIClient.signIn(server: base, email: "a@b.c", password: "x", code: "1", device: "d", session: stubSession())
        }
        StubProtocol.handler = { _ in (429, [:], Data(#"{"error":"Too many tries."}"#.utf8)) }
        await #expect(throws: APIError.rateLimited) {
            try await APIClient.signIn(server: base, email: "a@b.c", password: "x", code: "1", device: "d", session: stubSession())
        }
    }

    @Test func singleSignOnAddresses() {
        #expect(APIClient.ssoStartURL(server: base)?.absoluteString == "https://money.example.com/auth/app")
        #expect(APIClient.ssoCode(from: URL(string: "rexbank://signed-in?code=ABCD-EFGH-JKMN")!) == "ABCD-EFGH-JKMN")
        #expect(APIClient.ssoCode(from: URL(string: "rexbank://signed-in")!) == nil)
        #expect(APIClient.ssoCode(from: URL(string: "https://evil.example/signed-in?code=X")!) == nil)
        #expect(APIClient.ssoCode(from: URL(string: "rexbank://pair?code=X")!) == nil)
    }

    @Test func theClientKeepsNothingInTheSystemCache() {
        let c = APIClient.defaultSession.configuration
        #expect(c.urlCache == nil && c.requestCachePolicy == .reloadIgnoringLocalCacheData && c.httpCookieStorage == nil)
    }

    @Test func signOutPostsToRevokeSelf() async throws {
        StubProtocol.handler = { req in
            #expect(req.url?.path == "/api/tokens/revoke-self" && req.httpMethod == "POST")
            return (200, [:], Data(#"{"revoked":true}"#.utf8))
        }
        try await APIClient(base: base, token: "rbk_t", session: stubSession()).signOut()
    }

    @Test func browserSignInSendsOnlyTheHashOfItsSecret() {
        // SHA-256("abc"): the server hashes the secret the same way before it looks the code up.
        let url = APIClient.ssoBrowserStartURL(server: URL(string: "https://money.example.com")!, secret: "abc")
        #expect(url?.absoluteString == "https://money.example.com/auth/app?via=browser&challenge=ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad")
        #expect(APIClient.ssoCheckCode(secret: "abc") == "BA78-16BF")   // the first 8 characters, as the server's page shows
        let a = APIClient.ssoSecret(), b = APIClient.ssoSecret()
        #expect(a != b && a.count >= 40 && !a.contains("="))
    }
}
