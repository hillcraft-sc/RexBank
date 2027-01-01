import Foundation
import Observation
import RexBankKit
#if os(iOS)
import UIKit
#endif

/// Everything the screens share: who this device is paired as, and the latest dashboard (live or the saved copy).
@MainActor @Observable
final class AppModel {
    enum Phase { case starting, unpaired, ready }

    var phase: Phase = .starting
    var dashboard: Dashboard? { didSet { ledger = dashboard.map(Ledger.init) } }
    var data: JSON = .null           // the same dashboard as the web page's DATA, for everything beyond the typed fields
    private(set) var ledger: Ledger?
    var me: Me?
    var money = MoneyFormat()
    var lastUpdated: Date?
    var showingSavedCopy = false
    var notice: String?              // a plain-English problem to show above the content
    var isRefreshing = false
    var pending: (server: String, code: String)?   // from a rexbank://pair link
    var ssoServer: URL?              // the Mac is waiting for a single sign-on it started in the browser (cleared to cancel)
    var ssoCheck: String?            // the code the browser page must show for that sign-in
    private var ssoTask: Task<Void, Never>?
    var needsHousehold = false       // signed in, but in no household on the server yet (Settings > Households)

    private let store: SecretStore
    private let cache: OfflineCopy
    private let defaults: UserDefaults
    private var etag: String?
    private static let tokenKey = "device-token"

    var server: URL? { defaults.string(forKey: "server").flatMap(URL.init(string:)) }
    /// The household this device looks at (sent as X-Household), so a switch on the web doesn't move the app.
    var household: Int? { defaults.object(forKey: "household") as? Int }
    /// Only when the Keychain can't hold the sign-in (it refused to save it, or can't read it back) is it kept in memory for
    /// this run, so someone isn't signed out right after signing in. When the Keychain works, this stays nil and the token
    /// lives only there; it is gone from memory as soon as the app quits.
    private var tokenInMemory: String?
    private var token: String? { tokenInMemory ?? store.read(Self.tokenKey) }

    init(store: SecretStore = KeychainStore(), cache: OfflineCopy = .standard(), defaults: UserDefaults = .standard) {
        self.store = store; self.cache = cache; self.defaults = defaults
    }

    /// The model for this launch. A UI test (debug builds only) gets its own Keychain entry, settings and saved
    /// copy, so it can never touch, or sign out, the copy of the app someone really uses on this Mac; with
    /// REXBANK_UI_TEST_FRESH it starts signed out.
    static func forLaunch() -> AppModel {
        #if DEBUG
        let env = ProcessInfo.processInfo.environment
        if let defaults = uiTestDefaults {
            let store = KeychainStore(service: "app.rexbank.device.uitest")
            let dir = FileManager.default.temporaryDirectory.appendingPathComponent("RexBankUITest", isDirectory: true)
            try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
            let model = AppModel(store: store, cache: OfflineCopy(directory: dir), defaults: defaults)
            if env["REXBANK_UI_TEST_FRESH"] == "1" { model.forget(message: nil); defaults.removeObject(forKey: "appLock") }
            return model
        }
        #endif
        return AppModel()
    }

    /// A UI test's own settings (debug builds only), apart from those of the copy of the app someone uses.
    static var uiTestDefaults: UserDefaults? {
        #if DEBUG
        if ProcessInfo.processInfo.environment["REXBANK_UI_TEST"] == "1" { return UserDefaults(suiteName: "app.rexbank.uitest") }
        #endif
        return nil
    }

    static var deviceName: String {
        #if os(iOS)
        UIDevice.current.name
        #else
        Host.current().localizedName ?? "Mac"
        #endif
    }

    // MARK: lifecycle

    func start() async {
        #if DEBUG
        // Store pictures on a Mac (smoke/mac_store_shots.py): sign in to the demo server without typing.
        if server == nil || token == nil, let spec = ProcessInfo.processInfo.environment["REXBANK_UI_TEST_SIGNIN"] {
            let f = spec.components(separatedBy: "|")
            if f.count == 3, let url = URL(string: f[0]) { try? await signIn(server: url, email: f[1], password: f[2], code: "") }
        }
        #endif
        guard server != nil, token != nil else { phase = .unpaired; return }
        if let saved = cache.load() {
            dashboard = saved.dashboard; data = (try? JSON(saved.raw)) ?? .null
            etag = saved.etag; lastUpdated = saved.savedAt; showingSavedCopy = true
        }
        if let c = defaults.string(forKey: "currency"), let l = defaults.string(forKey: "locale") { money = MoneyFormat(currency: c, locale: l) }
        phase = .ready
        await refresh()
    }

    /// What the server at `address` offers for signing in. Throws a plain-English error if it isn't a RexBank server.
    func lookUp(address: String) async throws -> (url: URL, config: AppConfig) {
        guard let url = ServerAddress.normalize(address) else { throw APIError.badAddress }
        return (url, try await APIClient.config(server: url))
    }

    func signIn(server: URL, email: String, password: String, code: String) async throws {
        let p = try await APIClient.signIn(server: server, email: email, password: password, code: code, device: Self.deviceName)
        try await adopt(p, server: server)
    }

    /// A pairing code (made on the web page, or handed back by single sign-on) for a token.
    func pair(server: URL, code: String) async throws {
        let p = try await APIClient.pair(server: server, code: code, device: Self.deviceName)
        try await adopt(p, server: server)
    }

    private func adopt(_ pairing: Pairing, server url: URL) async throws {
        var keychainProblem: String?
        do {
            try store.write(pairing.token, for: Self.tokenKey)
            // Saved is not the same as readable: check it reads back before trusting the Keychain alone.
            if store.read(Self.tokenKey) == pairing.token { tokenInMemory = nil }
            else { tokenInMemory = pairing.token; keychainProblem = "it saved but couldn't be read back" }
        } catch {
            tokenInMemory = pairing.token
            keychainProblem = (error as? LocalizedError)?.errorDescription ?? error.localizedDescription
        }
        defaults.set(url.absoluteString, forKey: "server")
        pending = nil
        etag = nil; dashboard = nil; notice = nil
        phase = .ready
        await refresh()
        // Signed in for now, but it couldn't be kept for the next launch: say so, rather than failing later.
        if phase == .ready, let keychainProblem {
            notice = "Signed in, but this Mac wouldn't save the sign-in (\(keychainProblem)), so you'll sign in again next time."
        }
    }

    func refresh() async {
        // Signed in, but the sign-in can't be read any more (the Keychain gave nothing back): go to the sign-in screen
        // instead of showing the saved copy with nothing to tap.
        if phase == .ready, server == nil || token == nil {
            forget(message: "This device lost its saved sign-in (the Keychain gave nothing back). Sign in again."); return
        }
        guard server != nil, token != nil, !isRefreshing else { return }
        isRefreshing = true
        defer { isRefreshing = false }
        // A chosen household that's gone (the person was taken out, or it was deleted): forget it and try again once.
        if await load() == .householdGone { await load() }
    }

    private enum Loaded { case done, householdGone }

    @discardableResult
    private func load() async -> Loaded {
        guard let base = server, let token else {
            forget(message: "This device lost its saved sign-in (the Keychain gave nothing back). Sign in again."); return .done
        }
        let client = APIClient(base: base, token: token, household: household)
        do {
            let me = try await client.me()
            self.me = me
            guard let here = me.household else {
                if household != nil { dropHousehold(); return .householdGone }
                dropHousehold()
                needsHousehold = true
                notice = APIError.noHousehold.localizedDescription
                return .done
            }
            needsHousehold = false
            if household == nil { defaults.set(here.id, forKey: "household") }
            if let c = me.server?.currency, let l = me.server?.locale {
                money = MoneyFormat(currency: c, locale: l)
                defaults.set(c, forKey: "currency"); defaults.set(l, forKey: "locale")
            }
            if let fresh = try await client.dashboard(etag: dashboard == nil ? nil : etag) {
                dashboard = fresh.dashboard
                data = (try? JSON(fresh.raw)) ?? .null
                etag = fresh.etag
                cache.save(raw: fresh.raw, etag: fresh.etag)
            }
            lastUpdated = Date(); showingSavedCopy = false; notice = nil
        } catch APIError.noHousehold where household != nil {
            dropHousehold()
            return .householdGone
        } catch APIError.unauthorized {
            forget(message: APIError.unauthorized.localizedDescription + " (The server turned down this device's sign-in.)")
        } catch APIError.offline {
            showingSavedCopy = dashboard != nil
            notice = dashboard == nil ? APIError.offline.localizedDescription : nil
        } catch {
            notice = (error as? LocalizedError)?.errorDescription ?? error.localizedDescription
        }
        return .done
    }

    /// Look at another of the person's households: the saved copy is of the old one, so it goes.
    func switchHousehold(to id: Int) async {
        guard id != household || needsHousehold else { return }
        dropHousehold()
        defaults.set(id, forKey: "household")
        await refresh()
    }

    /// After leaving or deleting the household being looked at: forget it and show the one the server picks next.
    func householdGone() async {
        dropHousehold()
        await refresh()
    }

    private func dropHousehold() {
        defaults.removeObject(forKey: "household")
        cache.delete()
        dashboard = nil; data = .null; etag = nil; lastUpdated = nil; showingSavedCopy = false
    }

    // MARK: talking to the server, as the web pages do

    var client: APIClient? { server.flatMap { s in token.map { APIClient(base: s, token: $0, household: household) } } }
    /// This device may change things (a member's or owner's app); a viewer's app only looks.
    var canEdit: Bool { me?.scope == "write" }
    /// The server's AI service as people know it, for wording ("AI" when the server doesn't say).
    var aiName: String { me?.server?.aiName ?? "AI" }
    var isOwner: Bool { me?.role == "owner" || me?.role == nil && canEdit }

    /// A server read. A signed-out token sends the app back to the sign-in screen.
    func get(_ path: String, query: [String: String] = [:]) async throws -> JSON {
        guard let client else { forget(message: APIError.unauthorized.localizedDescription); throw APIError.unauthorized }
        do { return try await client.get(path, query: query) }
        catch APIError.unauthorized { forget(message: APIError.unauthorized.localizedDescription); throw APIError.unauthorized }
    }

    /// A change, then a fresh dashboard: every change on the server rebuilds it, as after a change on the web page.
    @discardableResult
    func change(_ path: String, _ body: JSON = [:], refresh refreshAfter: Bool = true) async throws -> JSON {
        guard let client else { forget(message: APIError.unauthorized.localizedDescription); throw APIError.unauthorized }
        do {
            let answer = try await client.post(path, body)
            if refreshAfter { await refresh() }
            return answer
        } catch APIError.unauthorized { forget(message: APIError.unauthorized.localizedDescription); throw APIError.unauthorized }
    }

    /// Ask the server to forget this device, then forget the server here. Works even if the server can't be reached.
    func signOut() async {
        if let base = server, let token { try? await APIClient(base: base, token: token).signOut() }
        forget(message: nil)
    }

    private func forget(message: String?) {
        tokenInMemory = nil
        store.delete(Self.tokenKey)
        cache.delete()
        for k in ["server", "currency", "locale", "household"] { defaults.removeObject(forKey: k) }
        needsHousehold = false
        dashboard = nil; data = .null; me = nil; etag = nil; lastUpdated = nil; showingSavedCopy = false
        notice = message
        phase = .unpaired
    }

    /// The Mac's single sign-on: open the server's sign-in in the person's own browser, then ask the server for the one-time
    /// code until the browser has finished (two minutes at most) or the person cancels. Nothing is opened in the app.
    func signInInBrowser(server: URL, open: (URL) -> Void) {
        let secret = APIClient.ssoSecret()
        guard let start = APIClient.ssoBrowserStartURL(server: server, secret: secret) else { return }
        ssoTask?.cancel()
        ssoServer = server
        ssoCheck = APIClient.ssoCheckCode(secret: secret)
        open(start)
        ssoTask = Task { [weak self] in
            let deadline = Date().addingTimeInterval(125)
            while !Task.isCancelled, Date() < deadline {
                try? await Task.sleep(for: .seconds(1.5))
                guard let self, self.ssoServer == server else { return }
                do {
                    if let code = try await APIClient.ssoPoll(server: server, secret: secret) {
                        self.ssoServer = nil
                        do { try await self.pair(server: server, code: code) } catch { self.notice = message(error) }
                        return
                    }
                } catch APIError.offline { continue }
                catch { self.ssoServer = nil; self.notice = message(error); return }
            }
            guard let self, self.ssoServer == server else { return }
            self.ssoServer = nil
            self.notice = "The browser sign-in wasn't finished in time. Try again."
        }
    }

    func cancelBrowserSignIn() { ssoTask?.cancel(); ssoServer = nil; ssoCheck = nil }

    /// `rexbank://pair?server=https://…&code=K7QD-4MX2-9PTW`: fill in the pairing screen, never pair by itself.
    func handle(url: URL) {
        guard url.scheme == "rexbank", url.host == "pair",
              let items = URLComponents(url: url, resolvingAgainstBaseURL: false)?.queryItems else { return }
        let server = items.first { $0.name == "server" }?.value ?? ""
        let code = items.first { $0.name == "code" }?.value ?? ""
        guard !server.isEmpty || !code.isEmpty else { return }
        pending = (server, code)
    }
}
