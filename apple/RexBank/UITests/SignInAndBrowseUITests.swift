import CryptoKit
import XCTest
#if os(iOS)
import UIKit
#endif

/// Signs in to a real server with email, password and authenticator code (smoke/apple_app.py starts one and passes
/// REXBANK_URL, REXBANK_EMAIL, REXBANK_PASSWORD and REXBANK_TOTP_SECRET through TEST_RUNNER_ variables), then looks at every screen and signs out. Screenshots go to REXBANK_SHOTS if set.
final class SignInAndBrowseUITests: XCTestCase {
    override func setUp() { continueAfterFailure = false }

    private func shot(_ name: String) {
        let image = XCUIScreen.main.screenshot()
        let a = XCTAttachment(screenshot: image); a.name = name; a.lifetime = .keepAlways; add(a)
        if let dir = ProcessInfo.processInfo.environment["REXBANK_SHOTS"] {
            try? image.pngRepresentation.write(to: URL(fileURLWithPath: dir).appendingPathComponent("\(name).png"))
        }
    }

    // iPhone and Mac differ in how a control is pressed, how a screen is named and how you move between screens.
    private func press(_ e: XCUIElement) {
        #if os(macOS)
        e.click()
        #else
        e.tap()
        #endif
    }
    /// Replace what a field holds (a Mac field keeps its text when clicked; a secure field on iPhone empties itself).
    private func fill(_ field: XCUIElement, _ text: String) {
        press(field)
        #if os(macOS)
        field.typeKey("a", modifierFlags: .command); field.typeKey(.delete, modifierFlags: [])
        #endif
        field.typeText(text)
    }
    /// Opens a screen by its menu name. On a Mac it is a sidebar row; on iPhone, a tab (Track, Plan, ...), then the
    /// screen's pill, or for Household and server pages a row in More.
    private func open(_ app: XCUIApplication, _ section: String, tab: String? = nil) {
        #if os(macOS)
        press(app.outlines.firstMatch.staticTexts[section])
        #else
        if UIDevice.current.userInterfaceIdiom == .pad {   // a full-size iPad has the Mac's sidebar, not tabs
            press(app.collectionViews.firstMatch.staticTexts[section]); return
        }
        guard let tab else { press(app.tabBars.buttons[section]); return }
        press(app.tabBars.buttons[tab])
        if tab == "More" {
            // The tab remembers the page it was left on: tapping it again goes back to its list.
            if !app.buttons[section].firstMatch.waitForExistence(timeout: 2) { press(app.tabBars.buttons[tab]) }
            press(app.buttons[section].firstMatch)
        }
        else if app.buttons[section].firstMatch.waitForExistence(timeout: 5) { press(app.buttons[section].firstMatch) }
        #endif
    }
    /// Pick `option` in the picker labelled `label` (a pop-up button on a Mac, a menu button on iPhone).
    private func choose(_ app: XCUIApplication, _ label: String, _ option: String) {
        #if os(macOS)
        press(app.popUpButtons[label].firstMatch)
        press(app.menuItems[option].firstMatch)
        #else
        press(picker(app, label))
        press(app.buttons[option].firstMatch)
        #endif
    }
    private func picker(_ app: XCUIApplication, _ label: String) -> XCUIElement {
        #if os(macOS)
        app.popUpButtons[label].firstMatch
        #else
        app.buttons.matching(NSPredicate(format: "label BEGINSWITH %@", label)).firstMatch   // "Looking at, Ann's household"
        #endif
    }
    /// Something on screen whose text starts with `text`. On a Mac a card is read as one element ("Money score,
    /// 100 out of 100, ...") and plain text carries its words as the value, not the label.
    private func shown(_ app: XCUIApplication, _ text: String) -> XCUIElement {
        app.descendants(matching: .any).matching(NSPredicate(format: "label BEGINSWITH %@ OR value BEGINSWITH %@", text, text)).firstMatch
    }
    /// Wait for `e`; if it never comes, save a screenshot and print what is on screen, then fail.
    private func expect(_ app: XCUIApplication, _ e: XCUIElement, _ what: String, timeout: TimeInterval = 10) {
        if !e.waitForExistence(timeout: timeout) { shot("missing-" + what.replacingOccurrences(of: " ", with: "-")); print(app.debugDescription) }
        XCTAssertTrue(e.exists, what)
    }
    private func launch(fresh: Bool) -> XCUIApplication {
        let app = XCUIApplication()
        // Debug builds give a UI test its own Keychain entry and saved copy (AppModel.forLaunch), so a Mac's real
        // copy of the app is never signed out by a test run.
        app.launchEnvironment["REXBANK_UI_TEST"] = "1"
        if fresh { app.launchEnvironment["REXBANK_UI_TEST_FRESH"] = "1" }
        app.launch()
        return app
    }

    func testSignInBrowseAndSignOut() throws {
        let env = ProcessInfo.processInfo.environment
        let url = try XCTUnwrap(env["REXBANK_URL"], "needs REXBANK_URL")
        let email = try XCTUnwrap(env["REXBANK_EMAIL"]), password = try XCTUnwrap(env["REXBANK_PASSWORD"])
        let secret = try XCTUnwrap(env["REXBANK_TOTP_SECRET"])

        var app = launch(fresh: true)

        // 1. Which server.
        let address = app.textFields["address"]
        if !address.waitForExistence(timeout: 15) { print(app.debugDescription) }  // what is on screen, to see why
        XCTAssertTrue(address.exists, "the first screen asks for the server")
        shot("0-start")
        fill(address, url)
        shot("0-address-typed")
        press(app.buttons["Continue"])

        // 2. The server wants a password: a wrong one is explained first.
        XCTAssertTrue(app.textFields["email"].waitForExistence(timeout: 15), "the server's sign-in form appears")
        fill(app.textFields["email"], email)
        fill(app.secureTextFields["password"], "not the password")
        fill(app.textFields["code"], "000000")
        press(app.buttons["Sign in"])
        XCTAssertTrue(app.staticTexts.matching(NSPredicate(format: "label CONTAINS[c] 'match' OR value CONTAINS[c] 'match'")).firstMatch.waitForExistence(timeout: 15),
                      "wrong details should show the server's message")
        shot("1-wrong-password")

        // 3. The right details.
        fill(app.secureTextFields["password"], password)
        fill(app.textFields["code"], Self.totp(secret))
        press(app.buttons["Sign in"])

        // 4. Today.
        let score = shown(app, "Money score")
        if !score.waitForExistence(timeout: 30) { shot("2-today-missing"); print(app.debugDescription) }
        XCTAssertTrue(score.exists)
        XCTAssertTrue(shown(app, "Spent this month so far").exists)
        XCTAssertFalse(app.descendants(matching: .any).matching(NSPredicate(format:
            "label CONTAINS 'NaN' OR label CONTAINS 'nil' OR label CONTAINS '[object' OR value CONTAINS 'NaN' OR value CONTAINS '[object'")).firstMatch.exists)
        shot("2-today")

        // 5. Quit and open again: the sign-in was kept in the Keychain, so it goes straight to Today.
        app.terminate()
        app = launch(fresh: false)
        XCTAssertTrue(shown(app, "Money score").waitForExistence(timeout: 30), "still signed in after the app is reopened")
        XCTAssertFalse(app.textFields["address"].exists)
        shot("3-reopened")

        // 6. The other screens.
        open(app, "Net worth and debt", tab: "Track")
        expect(app, shown(app, "Demo Checking"), "accounts listed")
        shot("4-accounts")
        open(app, "Transactions", tab: "Track")
        expect(app, shown(app, "Fix categories"), "transactions shown")
        shot("5-transactions")
        open(app, "Month plan", tab: "Plan")
        expect(app, shown(app, "Month plan"), "month plan shown")
        // A follow-up question stays in the same conversation (the stand-in AI answers with how many it was sent).
        open(app, "Ask", tab: "Insights")
        let ask = app.descendants(matching: .any).matching(identifier: "ask-input").firstMatch
        expect(app, ask, "the question field")
        for n in 1...2 {
            fill(ask, "What about \(n)")
            press(app.buttons["Send"].firstMatch)
            expect(app, shown(app, "Question \(n) of this chat"), "answer \(n) in the same conversation", timeout: 30)
        }
        shot("5-ask")
        open(app, "Banks", tab: "More")
        expect(app, shown(app, "Linked banks"), "banks listed")
        shot("6-banks")
        open(app, "Help", tab: "More")
        expect(app, shown(app, "The basics"), "help loaded from the server", timeout: 15)
        open(app, "Settings", tab: "More")
        // Ann is in two households: switch to the empty one (no data yet), then back.
        expect(app, picker(app, "Looking at"), "household picker", timeout: 15)
        shot("7-households")
        choose(app, "Looking at", "Beach house")
        open(app, "Today", tab: "Home")
        expect(app, shown(app, "This household has no data yet"), "the empty household has no data", timeout: 15)
        XCTAssertFalse(shown(app, "Money score").exists, "nothing of the other household shows")
        open(app, "Settings", tab: "More")
        choose(app, "Looking at", "Ann's household")
        open(app, "Today", tab: "Home")
        expect(app, shown(app, "Money score"), "back in the first household", timeout: 30)
        open(app, "Settings", tab: "More")
        let signOut = app.buttons["Sign out and remove this device"]
        #if os(iOS)
        for _ in 0..<6 where !signOut.exists { app.swipeUp() }   // the settings list makes rows as they scroll into view
        #endif
        expect(app, signOut, "sign-out button")
        shot("7-settings")
        XCTAssertFalse(app.staticTexts["Look only"].exists, "an owner's app is not limited")

        // 7. Sign out removes the device and returns to the first screen.
        press(signOut)
        #if os(iOS)
        // On an iPad the question is a popover, and the sidebar has a "Sign out" button of its own.
        press(UIDevice.current.userInterfaceIdiom == .pad ? app.popovers.buttons["Sign out"].firstMatch : app.buttons["Sign out"].firstMatch)
        #else
        press(app.buttons["Sign out"].firstMatch)
        #endif
        XCTAssertTrue(app.textFields["address"].waitForExistence(timeout: 15))
        shot("7-signed-out")
    }

    /// App Store screenshots (smoke/apple_app.py with STORE_SHOTS=1): sign in, then a picture of each main screen.
    /// A Mac picture is of the app's window only (the script puts it on a canvas of the size the store wants).
    func testStoreScreenshots() throws {
        let env = ProcessInfo.processInfo.environment
        let url = try XCTUnwrap(env["REXBANK_URL"], "needs REXBANK_URL")
        let email = try XCTUnwrap(env["REXBANK_EMAIL"]), password = try XCTUnwrap(env["REXBANK_PASSWORD"])
        let secret = try XCTUnwrap(env["REXBANK_TOTP_SECRET"])
        let app = launch(fresh: true)
        if !app.textFields["address"].waitForExistence(timeout: 15) { print(app.debugDescription) }
        XCTAssertTrue(app.textFields["address"].exists)
        fill(app.textFields["address"], url)
        press(app.buttons["Continue"])
        XCTAssertTrue(app.textFields["email"].waitForExistence(timeout: 15))
        fill(app.textFields["email"], email)
        fill(app.secureTextFields["password"], password)
        fill(app.textFields["code"], Self.totp(secret))
        press(app.buttons["Sign in"])
        XCTAssertTrue(shown(app, "Money score").waitForExistence(timeout: 30))

        func store(_ n: Int, _ name: String) {
            Thread.sleep(forTimeInterval: 2)   // let charts finish drawing
            #if os(macOS)
            let image = app.windows.firstMatch.screenshot()
            #else
            let image = XCUIScreen.main.screenshot()
            #endif
            let a = XCTAttachment(screenshot: image); a.name = "store-\(n)-\(name)"; a.lifetime = .keepAlways; add(a)
        }
        store(1, "today")
        open(app, "Month plan", tab: "Plan"); expect(app, shown(app, "Month plan"), "month plan"); store(2, "month-plan")
        open(app, "Goals", tab: "Plan"); store(3, "goals")
        open(app, "Spending", tab: "Track"); store(4, "spending")
        open(app, "Transactions", tab: "Track"); expect(app, shown(app, "Fix categories"), "transactions"); store(5, "transactions")
        open(app, "Cash flow", tab: "Track"); store(6, "cash-flow")
        open(app, "Advisor", tab: "Insights"); store(7, "advisor")
    }

    /// The 6-digit code an authenticator app would show now (RFC 6238, SHA-1, 30 s).
    static func totp(_ secret: String) -> String {
        let alphabet = Array("ABCDEFGHIJKLMNOPQRSTUVWXYZ234567")
        var bits = 0, value = 0, key = Data()
        for ch in secret.uppercased() { guard let i = alphabet.firstIndex(of: ch) else { continue }
            value = (value << 5) | i; bits += 5
            if bits >= 8 { key.append(UInt8((value >> (bits - 8)) & 0xFF)); bits -= 8 } }
        var step = UInt64(Date().timeIntervalSince1970 / 30).bigEndian
        let mac = Array(HMAC<Insecure.SHA1>.authenticationCode(for: Data(bytes: &step, count: 8), using: SymmetricKey(data: key)))
        let o = Int(mac[19] & 0x0F)
        let n = (UInt32(mac[o] & 0x7F) << 24) | (UInt32(mac[o + 1]) << 16) | (UInt32(mac[o + 2]) << 8) | UInt32(mac[o + 3])
        return String(format: "%06d", n % 1_000_000)
    }
}
