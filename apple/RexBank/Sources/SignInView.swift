import AuthenticationServices
import SwiftUI
#if os(macOS)
import AppKit
#endif
import RexBankKit

/// The first screen: which server, then however that server wants people to sign in.
struct SignInView: View {
    @Environment(AppModel.self) private var model
    @Environment(\.webAuthenticationSession) private var webAuth

    enum Method { case password, sso, code }

    @State private var address = ""
    @State private var found: (url: URL, config: AppConfig)?
    @State private var method: Method = .password
    @State private var email = ""
    @State private var password = ""
    @State private var totp = ""
    @State private var pairingCode = ""
    @State private var working = false
    @State private var error: String?
    @State private var scanning = false

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    HStack(spacing: 12) {
                        Image("Logo").resizable().frame(width: 44, height: 44).clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
                            .shadow(color: .black.opacity(0.12), radius: 8, y: 3).accessibilityHidden(true)
                        Text("RexBank").font(.system(size: 24, weight: .bold, design: .rounded))
                    }.frame(maxWidth: .infinity).padding(.vertical, 2)
                }.listRowBackground(Color.clear)
                if let message = error ?? model.notice {
                    Section { Label(message, systemImage: "exclamationmark.triangle.fill").foregroundStyle(.orange) }
                }
                if let found { signInSections(found) } else { serverSection }
            }
            .formStyle(.grouped)
            .scrollContentBackground(.hidden)
            .tint(Theme.accent)
            .navigationTitle(found == nil ? "Connect to RexBank" : "Sign in")
            #if os(iOS)
            .navigationBarTitleDisplayMode(.inline)
            #endif
            // A readable column in the middle; the page colour fills the whole window around it, title bar
            // included, so no box of a different shade shows on a wide Mac window.
            .frame(maxWidth: 560)
            .frame(maxWidth: .infinity)
            .pageBackground()
        }
        .onAppear { address = address.isEmpty ? (model.pending?.server ?? "") : address; takePending() }
        .onChange(of: model.pending?.code) { _, _ in takePending() }
        #if os(iOS)
        .sheet(isPresented: $scanning) { ScannerSheet { scanned in handleScanned(scanned) } }
        #endif
    }

    // MARK: step 1, which server

    private var serverSection: some View {
        Section {
            // The example is a placeholder that goes as soon as you type, and what you type starts at the left.
            // (Given only a title, a Mac form shows it as a label on the left and puts the text on the right.)
            TextField("Server address", text: $address, prompt: Text("money.example.com"))
                .labelsHidden().multilineTextAlignment(.leading)
                .autocorrectionDisabled().accessibilityIdentifier("address")
                #if os(iOS)
                .textInputAutocapitalization(.never).keyboardType(.URL).textContentType(.URL)
                #endif
                .onSubmit { Task { await lookUp() } }
            Button { Task { await lookUp() } } label: {
                HStack { if working { ProgressView().controlSize(.small) }; Text("Continue") }.frame(maxWidth: .infinity)
            }
            .buttonStyle(PrimaryButtonStyle())
            .disabled(working || address.trimmingCharacters(in: .whitespaces).isEmpty)
        } header: {
            Text("Your server")
        } footer: {
            Text("The address you open RexBank at in a browser. If you don't know it, ask the person who set it up.")
        }
    }

    // MARK: step 2, sign in

    @ViewBuilder private func signInSections(_ f: (url: URL, config: AppConfig)) -> some View {
        Section {
            LabeledContent("Server", value: f.url.host() ?? f.url.absoluteString)
            Button("Use a different server") { reset() }
        }
        switch method {
        case .password: passwordSections
        case .sso: ssoSection(f.config)
        case .code: codeSections
        }
        if f.config.pairing || method == .code {
            Section {
                if method == .code {
                    Button("Sign in with my password instead") { method = f.config.signin == .sso ? .sso : .password; error = nil }
                } else {
                    Button("Use a pairing code instead") { method = .code; error = nil }
                }
            }
        }
    }

    private var passwordSections: some View {
        Section {
            LabeledContent("Email") { TextField("Email", text: $email, prompt: Text("you@example.com")).labelsHidden().multilineTextAlignment(.trailing)
                .autocorrectionDisabled()
                #if os(iOS)
                .textInputAutocapitalization(.never).keyboardType(.emailAddress)
                #endif
                .textContentType(.username).accessibilityIdentifier("email") }
            LabeledContent("Password") { SecureField("Password", text: $password, prompt: Text("Password")).labelsHidden().multilineTextAlignment(.trailing).textContentType(.password).accessibilityIdentifier("password") }
            LabeledContent("Code") { TextField("Code", text: $totp, prompt: Text("6 digits")).labelsHidden().multilineTextAlignment(.trailing).accessibilityIdentifier("code")
                #if os(iOS)
                .keyboardType(.numberPad).textContentType(.oneTimeCode)
                #endif
                .font(.body.monospacedDigit()) }
            Button { Task { await signInWithPassword() } } label: {
                HStack { if working { ProgressView().controlSize(.small) }; Text("Sign in") }.frame(maxWidth: .infinity)
            }
            .buttonStyle(PrimaryButtonStyle())
            .disabled(working || email.isEmpty || password.isEmpty || totp.filter { !$0.isWhitespace }.count < 6)
        } footer: {
            Text("The same email and password as on the web page. The code is the 6 digits your authenticator app shows right now (or one of your recovery codes).")
        }
    }

    private func ssoSection(_ config: AppConfig) -> some View {
        Section {
            if model.ssoServer != nil {
                HStack { ProgressView().controlSize(.small); Text("Finish signing in in your browser…") }
                if let check = model.ssoCheck {
                    VStack(alignment: .leading, spacing: 2) {
                        Text("The browser page will ask you to confirm. It must show this code:").font(.callout)
                        Text(check).font(.system(.title2, design: .monospaced).weight(.bold)).textSelection(.enabled)
                    }
                }
                Button("Cancel") { model.cancelBrowserSignIn() }
            } else {
                Button { Task { await signInWithSSO() } } label: {
                    HStack { if working { ProgressView().controlSize(.small) }; Text("Sign in with single sign-on") }.frame(maxWidth: .infinity)
                }
                .buttonStyle(PrimaryButtonStyle())
                .disabled(working)
            }
        } footer: {
            #if os(macOS)
            Text("Opens your organization's sign-in page in your browser. The page shows a code: confirm only if it matches the one here. Then come back here: this window finishes by itself. Your password never goes into this app.")
            #else
            Text("Opens your organization's sign-in page in a secure window. Your password never goes into this app.")
            #endif
        }
    }

    private var codeSections: some View {
        Section {
            #if os(iOS)
            if QRScanner.isAvailable { Button { scanning = true } label: { Label("Scan the QR code", systemImage: "qrcode.viewfinder") } }
            #endif
            TextField("Pairing code", text: $pairingCode, prompt: Text("K7QD-4MX2-9PTW"))
                .labelsHidden().multilineTextAlignment(.leading)
                .autocorrectionDisabled()
                #if os(iOS)
                .textInputAutocapitalization(.characters)
                #endif
                .font(.body.monospaced())
            Button { Task { await pairWithCode() } } label: {
                HStack { if working { ProgressView().controlSize(.small) }; Text("Connect this \(deviceKind)") }.frame(maxWidth: .infinity)
            }
            .buttonStyle(PrimaryButtonStyle())
            .disabled(working || APIClient.cleanCode(pairingCode).count < 12)
        } header: {
            Text("Pairing code")
        } footer: {
            Text("On the web page, open Settings > Devices and security and choose Add an app with a code. A code works once and lasts 10 minutes.")
        }
    }

    // MARK: actions

    private var deviceKind: String {
        #if os(iOS)
        "iPhone"
        #else
        "Mac"
        #endif
    }

    private func reset() { model.cancelBrowserSignIn(); found = nil; error = nil; method = .password; password = ""; totp = "" }

    private func run(_ work: () async throws -> Void) async {
        working = true; error = nil
        defer { working = false }
        do { try await work() }
        catch is CancellationError { }
        catch let e as ASWebAuthenticationSessionError where e.code == .canceledLogin { }
        catch { self.error = (error as? LocalizedError)?.errorDescription ?? error.localizedDescription }
    }

    private func lookUp() async {
        await run {
            let r = try await model.lookUp(address: address)
            found = r
            method = r.config.signin == .sso ? .sso : .password
            if model.pending?.code.isEmpty == false { method = .code }
        }
    }

    private func signInWithPassword() async {
        guard let f = found else { return }
        await run { try await model.signIn(server: f.url, email: email, password: password, code: totp) }
        if error != nil { password = ""; totp = "" }  // a code works once, so start those two boxes fresh
    }

    private func signInWithSSO() async {
        guard let f = found, let start = APIClient.ssoStartURL(server: f.url) else { return }
        #if os(macOS)
        // The system's sign-in sheet opens a blank window in some browsers (Brave, Chrome), so the Mac signs in
        // through the default browser itself, and the app collects its code from the server (no link into the app).
        error = nil
        model.signInInBrowser(server: f.url) { NSWorkspace.shared.open($0) }
        return
        #else
        await run {
            let callback: URL
            if #available(iOS 17.4, macOS 14.4, *) {
                callback = try await webAuth.authenticate(using: start, callbackURLScheme: "rexbank", preferredBrowserSession: .ephemeral)
            } else {
                callback = try await webAuth.authenticate(using: start, callbackURLScheme: "rexbank")
            }
            guard let code = APIClient.ssoCode(from: callback) else { throw APIError.badResponse }
            try await model.pair(server: f.url, code: code)
        }
        #endif
    }

    private func pairWithCode() async {
        guard let f = found else { return }
        await run { try await model.pair(server: f.url, code: pairingCode) }
    }

    /// A `rexbank://pair?…` link (opened from the web page, or scanned): fill in the server and code, then wait for a tap.
    private func takePending() {
        guard let p = model.pending else { return }
        if !p.server.isEmpty { address = p.server }
        if !p.code.isEmpty { pairingCode = p.code }
        guard !p.server.isEmpty, found == nil else { if !p.code.isEmpty { method = .code }; return }
        Task { await lookUp() }
    }

    private func handleScanned(_ text: String) {
        scanning = false
        guard let url = URL(string: text), url.scheme == "rexbank" else {
            error = "That isn't a RexBank QR code."
            return
        }
        model.handle(url: url)
        takePending()
    }
}
