import CryptoKit
import Foundation

public enum APIError: Error, Equatable, LocalizedError {
    case badAddress
    case unauthorized      // the token ended or was removed: sign in again
    case forbidden(String) // not available to apps, or the scope is too low
    case noHousehold       // not in that household (or in none yet): pick another, or take an invitation
    case noData            // the server has no data yet
    case rateLimited
    case rejected(String)  // the server's own plain-English message (a wrong pairing code, for example)
    case offline
    case badResponse

    public var errorDescription: String? {
        switch self {
        case .badAddress: "That doesn't look like a server address. Use the address you open RexBank at, for example https://money.example.com."
        case .unauthorized: "This device was signed out. Sign in again."
        case .forbidden(let m): m
        case .noHousehold: "You're not in a household on this server yet. Accept an invitation, or start one, in Settings."
        case .noData: "This household has no data yet. Set it up on the web page, or add an account under Banks."
        case .rateLimited: "Too many tries. Wait a few minutes and try again."
        case .rejected(let m): m
        case .offline: "Can't reach the server. Check your connection."
        case .badResponse: "The server sent something this app doesn't understand. Update the app or the server."
        }
    }
}

/// Where the server is. HTTPS is required, except for this computer and the local network while trying it out.
public enum ServerAddress {
    public static func normalize(_ text: String) -> URL? {
        var s = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !s.isEmpty, !s.contains(" ") else { return nil }
        if !s.contains("://") { s = (looksLocal(s) ? "http://" : "https://") + s }
        guard var parts = URLComponents(string: s), let host = parts.host, !host.isEmpty,
              parts.scheme == "https" || (parts.scheme == "http" && looksLocal(host)) else { return nil }
        parts.path = ""; parts.query = nil; parts.fragment = nil; parts.user = nil; parts.password = nil
        return parts.url
    }

    static func looksLocal(_ host: String) -> Bool {
        let h = host.lowercased().split(separator: ":").first.map(String.init) ?? host.lowercased()
        if h == "localhost" || h == "127.0.0.1" || h == "::1" || h.hasSuffix(".local") { return true }
        let p = h.split(separator: ".").compactMap { Int($0) }
        guard p.count == 4 else { return false }
        return p[0] == 10 || (p[0] == 192 && p[1] == 168) || (p[0] == 172 && (16...31).contains(p[1]))
    }
}

public struct APIClient: Sendable {
    public let base: URL
    public let token: String?
    /// The household requests are about (`X-Household`); nil: the one the person last looked at.
    public let household: Int?
    let session: URLSession

    /// No system cache: it could keep balances on disk, and it would answer our own `If-None-Match` itself.
    /// The app keeps its one offline copy (`OfflineCopy`) with file protection instead.
    public static let defaultSession: URLSession = {
        let c = URLSessionConfiguration.ephemeral
        c.urlCache = nil
        c.requestCachePolicy = .reloadIgnoringLocalCacheData
        c.httpCookieStorage = nil
        c.httpShouldSetCookies = false
        return URLSession(configuration: c)
    }()

    public init(base: URL, token: String? = nil, household: Int? = nil, session: URLSession = APIClient.defaultSession) {
        self.base = base; self.token = token; self.household = household; self.session = session
    }

    // MARK: calls

    /// How the server wants people to sign in (public: needs no sign-in).
    public static func config(server: URL, session: URLSession = APIClient.defaultSession) async throws -> AppConfig {
        let (data, _) = try await APIClient(base: server, token: nil, session: session).send("/api/app/config")
        guard let c = try? JSONDecoder.rexbank.decode(AppConfig.self, from: data) else { throw APIError.badResponse }
        return c
    }

    /// Sign in with email, password and the authenticator code. A wrong try comes back as the server's own message
    /// ("didn't match"); the server locks an account after a few wrong tries, exactly as on the web page.
    public static func signIn(server: URL, email: String, password: String, code: String, device: String,
                              session: URLSession = APIClient.defaultSession) async throws -> Pairing {
        let body = try JSONSerialization.data(withJSONObject: [
            "email": email.trimmingCharacters(in: .whitespaces), "password": password,
            "code": code.filter { !$0.isWhitespace }, "device": device])
        let (data, _) = try await APIClient(base: server, token: nil, session: session)
            .send("/api/app/signin", method: "POST", body: body, unauthorizedIsMessage: true)
        guard let p = try? JSONDecoder.rexbank.decode(Pairing.self, from: data), p.token.hasPrefix("rbk_") else { throw APIError.badResponse }
        return p
    }

    /// Where the secure sign-in sheet starts for single sign-on, and the code in the `rexbank://signed-in?code=…`
    /// address it ends on.
    public static func ssoStartURL(server: URL) -> URL? { URL(string: "/auth/app", relativeTo: server)?.absoluteURL }

    /// The same, for the Mac, which signs in in the person's own browser. The address carries only the hash of a secret
    /// the app keeps (`ssoSecret`); the app then asks the server for its code with the secret itself (`ssoPoll`), so
    /// nothing has to be opened in the app and any browser works.
    public static func ssoBrowserStartURL(server: URL, secret: String) -> URL? {
        URL(string: "/auth/app?via=browser&challenge=\(sha256Hex(secret))", relativeTo: server)?.absoluteURL
    }

    /// The short code the browser page shows for this sign-in and the app shows too, so the person can tell it is theirs
    /// (a link someone else made would show a code that matches nothing in the app).
    public static func ssoCheckCode(secret: String) -> String {
        let hex = sha256Hex(secret).uppercased()
        return String(hex.prefix(4)) + "-" + String(hex.dropFirst(4).prefix(4))
    }

    /// A fresh secret for one browser sign-in.
    public static func ssoSecret() -> String {
        var bytes = [UInt8](repeating: 0, count: 32)
        for i in bytes.indices { bytes[i] = UInt8.random(in: 0...255) }
        return Data(bytes).base64EncodedString().replacingOccurrences(of: "+", with: "-").replacingOccurrences(of: "/", with: "_")
            .replacingOccurrences(of: "=", with: "")
    }

    static func sha256Hex(_ text: String) -> String {
        SHA256.hash(data: Data(text.utf8)).map { String(format: "%02x", $0) }.joined()
    }

    /// The one-time code once the browser sign-in has finished, or nil while it hasn't.
    public static func ssoPoll(server: URL, secret: String, session: URLSession = APIClient.defaultSession) async throws -> String? {
        let client = APIClient(base: server, token: nil, session: session)
        let body = try JSONSerialization.data(withJSONObject: ["secret": secret])
        let (data, _) = try await client.send("/api/app/sso-poll", method: "POST", body: body)
        guard let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { throw APIError.badResponse }
        return obj["code"] as? String
    }

    public static func ssoCode(from callback: URL) -> String? {
        guard callback.scheme == "rexbank", callback.host == "signed-in",
              let code = URLComponents(url: callback, resolvingAgainstBaseURL: false)?.queryItems?.first(where: { $0.name == "code" })?.value,
              !code.isEmpty else { return nil }
        return code
    }

    /// Trade a pairing code for a device token. The code works once and lasts ten minutes.
    public static func pair(server: URL, code: String, device: String, session: URLSession = APIClient.defaultSession) async throws -> Pairing {
        let client = APIClient(base: server, token: nil, session: session)
        let body = try JSONSerialization.data(withJSONObject: ["code": cleanCode(code), "device": device])
        let (data, _) = try await client.send("/api/pair", method: "POST", body: body)
        guard let p = try? JSONDecoder.rexbank.decode(Pairing.self, from: data), p.token.hasPrefix("rbk_") else { throw APIError.badResponse }
        return p
    }

    /// What the person typed, as the server wants it: letters and digits, upper case. Phone keyboards turn "-" into
    /// a long dash and add spaces, so every other character is dropped rather than sent. Re-grouped as XXXX-XXXX-XXXX.
    public static func cleanCode(_ typed: String) -> String {
        let chars = typed.uppercased().filter { $0.isASCII && ($0.isLetter || $0.isNumber) }
        guard chars.count == 12 else { return String(chars) }
        let c = Array(chars)
        return "\(String(c[0..<4]))-\(String(c[4..<8]))-\(String(c[8..<12]))"
    }

    public func me() async throws -> Me {
        let (data, _) = try await send("/api/me")
        guard let m = try? JSONDecoder.rexbank.decode(Me.self, from: data) else { throw APIError.badResponse }
        return m
    }

    /// The dashboard, or nil when `etag` is still current.
    public func dashboard(etag: String? = nil) async throws -> (dashboard: Dashboard, etag: String?, raw: Data)? {
        let (data, response) = try await send("/api/dashboard", etag: etag, allowNotModified: true)
        if response.statusCode == 304 { return nil }
        guard let d = try? JSONDecoder.rexbank.decode(Dashboard.self, from: data) else { throw APIError.badResponse }
        return (d, response.value(forHTTPHeaderField: "ETag"), data)
    }

    /// Any server read, as the web page makes it: `GET /api/...` with optional query items.
    public func get(_ path: String, query: [String: String] = [:]) async throws -> JSON {
        var full = path
        if !query.isEmpty {
            var c = URLComponents(); c.queryItems = query.sorted { $0.key < $1.key }.map { URLQueryItem(name: $0.key, value: $0.value) }
            full += "?" + (c.percentEncodedQuery ?? "")
        }
        let (data, _) = try await send(full)
        return (try? JSON(data)) ?? .null
    }

    /// Any server change, with the same JSON body the web page sends. Answers the server's JSON.
    @discardableResult
    public func post(_ path: String, _ body: JSON = [:]) async throws -> JSON {
        let (data, _) = try await send(path, method: "POST", body: body.data)
        return (try? JSON(data)) ?? .null
    }

    /// Ask a question: the server's stream of events (`conversation`, `route`, `tool`, `text`, `proposal`, `done`,
    /// `error`), one JSON object each, exactly as the web page reads them.
    public func chat(_ message: String, conversation: String?, deep: Bool) -> AsyncThrowingStream<JSON, Error> {
        AsyncThrowingStream { continuation in
            let task = Task {
                do {
                    guard let url = URL(string: "/api/chat", relativeTo: base)?.absoluteURL else { throw APIError.badAddress }
                    var req = URLRequest(url: url, timeoutInterval: 300)
                    req.httpMethod = "POST"
                    req.setValue("application/json", forHTTPHeaderField: "Content-Type")
                    req.setValue("text/event-stream", forHTTPHeaderField: "Accept")
                    if let token { req.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization") }
                    if let household { req.setValue(String(household), forHTTPHeaderField: "X-Household") }
                    req.httpBody = JSON(any: ["message": message, "conversation_id": conversation as Any?, "deep": deep]).data
                    let (bytes, response) = try await session.bytes(for: req)
                    guard let http = response as? HTTPURLResponse else { throw APIError.badResponse }
                    guard (200..<300).contains(http.statusCode) else {
                        var body = Data(); for try await b in bytes { body.append(b) }
                        throw Self.error(status: http.statusCode, data: body)
                    }
                    for try await line in bytes.lines {
                        guard line.hasPrefix("data: "), let ev = try? JSON(Data(line.dropFirst(6).utf8)) else { continue }
                        continuation.yield(ev)
                    }
                    continuation.finish()
                } catch let e as URLError where [.notConnectedToInternet, .networkConnectionLost, .timedOut, .cannotFindHost, .cannotConnectToHost].contains(e.code) {
                    continuation.finish(throwing: APIError.offline)
                } catch {
                    continuation.finish(throwing: error)
                }
            }
            continuation.onTermination = { _ in task.cancel() }
        }
    }

    /// The app signs itself out: the server forgets this token.
    public func signOut() async throws {
        _ = try await send("/api/tokens/revoke-self", method: "POST", body: Data("{}".utf8))
    }

    // MARK: plumbing

    func send(_ path: String, method: String = "GET", body: Data? = nil, etag: String? = nil,
              allowNotModified: Bool = false, unauthorizedIsMessage: Bool = false) async throws -> (Data, HTTPURLResponse) {
        guard let url = URL(string: path, relativeTo: base)?.absoluteURL else { throw APIError.badAddress }
        var req = URLRequest(url: url, timeoutInterval: 20)
        req.httpMethod = method
        req.cachePolicy = .reloadIgnoringLocalCacheData
        req.setValue("application/json", forHTTPHeaderField: "Accept")
        if let token { req.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization") }
        if let household { req.setValue(String(household), forHTTPHeaderField: "X-Household") }
        if let etag { req.setValue(etag, forHTTPHeaderField: "If-None-Match") }
        if let body { req.httpBody = body; req.setValue("application/json", forHTTPHeaderField: "Content-Type") }
        let data: Data, response: URLResponse
        do { (data, response) = try await session.data(for: req) }
        catch let e as URLError where [.notConnectedToInternet, .networkConnectionLost, .timedOut, .cannotFindHost, .cannotConnectToHost, .dataNotAllowed].contains(e.code) { throw APIError.offline }
        guard let http = response as? HTTPURLResponse else { throw APIError.badResponse }
        switch http.statusCode {
        case 200..<300: return (data, http)
        case 304 where allowNotModified: return (data, http)
        case 401 where unauthorizedIsMessage: throw APIError.rejected(Self.message(data) ?? "Email, password or code didn't match.")
        case 404 where path.hasPrefix("/api/dashboard"): throw APIError.noData
        default: throw Self.error(status: http.statusCode, data: data)
        }
    }

    /// A failed answer as a plain-English error: the server's own message where it gave one.
    static func error(status: Int, data: Data) -> APIError {
        switch status {
        case 401: .unauthorized
        case 403 where (try? JSONSerialization.jsonObject(with: data) as? [String: Any])?["no_household"] as? Bool == true: .noHousehold
        case 403: .forbidden(message(data) ?? "Not available to this app.")
        case 429: .rateLimited
        default: .rejected(message(data) ?? (status == 404 ? "Not found on the server. Update the server." : "The server said no (\(status))."))
        }
    }

    static func message(_ data: Data) -> String? {
        (try? JSONSerialization.jsonObject(with: data) as? [String: Any])?["error"] as? String
    }
}
