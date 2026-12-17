import SwiftUI

/// The same palette as the web pages (dashboard.html and static/ui.css): soft light surfaces, one indigo accent,
/// and a dark set that follows the device.
enum Theme {
    static let page = Color(light: 0xF4F5FA, dark: 0x0D0F17)
    static let surface = Color(light: 0xFFFFFF, dark: 0x161924)
    static let surface2 = Color(light: 0xF7F8FC, dark: 0x1C202D)
    static let text2 = Color(light: 0x4A5064, dark: 0xC0C5D6)
    static let muted = Color(light: 0x61677B, dark: 0x8F96AB)
    static let grid = Color(light: 0xE6E8F0, dark: 0x262B3A)
    static let accent = Color(light: 0x4F46E5, dark: 0x8F89FF)
    static let accentInk = Color(light: 0x4338CA, dark: 0xAAA5FF)
    static let accentSoft = Color(light: 0xEEEDFD, dark: 0x2A2850)
    static let onAccent = Color(light: 0xFFFFFF, dark: 0x0D0F17)
    static let good = Color(light: 0x0A7D50, dark: 0x35C98F)
    static let goodSoft = Color(light: 0xE3F6EE, dark: 0x16322B)
    static let critical = Color(light: 0xD92D3A, dark: 0xFF6B77)
    static let criticalSoft = Color(light: 0xFDE9EB, dark: 0x3A2027)
    static let warning = Color(light: 0xF5A524, dark: 0xF5A524)
    static let spending = Color(light: 0xF2673A, dark: 0xFF8157)
    static let ringGood = Color(light: 0x12A36B, dark: 0x2CC88C)
}

extension Color {
    init(light: UInt32, dark: UInt32) {
        func rgb(_ v: UInt32) -> (Double, Double, Double) { (Double((v >> 16) & 0xFF) / 255, Double((v >> 8) & 0xFF) / 255, Double(v & 0xFF) / 255) }
        #if os(iOS)
        self.init(uiColor: UIColor { traits in
            let (r, g, b) = rgb(traits.userInterfaceStyle == .dark ? dark : light)
            return UIColor(red: r, green: g, blue: b, alpha: 1)
        })
        #else
        self.init(nsColor: NSColor(name: nil) { appearance in
            let isDark = appearance.bestMatch(from: [.darkAqua, .aqua]) == .darkAqua
            let (r, g, b) = rgb(isDark ? dark : light)
            return NSColor(srgbRed: r, green: g, blue: b, alpha: 1)
        })
        #endif
    }
}

/// A soft rounded card with a one-line title. Assistive technology reads it as a group whose parts stay separate:
/// merging them (.combine) turned a card holding a picker or buttons into one control (on a Mac, the whole
/// Accounts card became a single pop-up menu).
struct Card<Content: View>: View {
    let title: String
    @ViewBuilder var content: Content
    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            if !title.isEmpty { Text(title).font(.subheadline.weight(.semibold)).foregroundStyle(Theme.text2) }
            content
        }
        .padding(20)
        .frame(maxWidth: .infinity, alignment: .leading)
        .cardBackground()
        .accessibilityElement(children: .contain)
    }
}

extension View {
    func cardBackground() -> some View {
        background(Theme.surface, in: RoundedRectangle(cornerRadius: 22, style: .continuous))
            .overlay(RoundedRectangle(cornerRadius: 22, style: .continuous).strokeBorder(Color.primary.opacity(0.06), lineWidth: 0.5))
            .shadow(color: .black.opacity(0.06), radius: 14, y: 6)
    }

    /// The page behind the cards.
    func pageBackground() -> some View { background(Theme.page.ignoresSafeArea()) }
}

/// A big money figure.
struct BigNumber: View {
    let text: String
    var tone: Color = .primary
    var body: some View {
        Text(text).font(.system(size: 38, weight: .bold, design: .rounded)).monospacedDigit().foregroundStyle(tone)
            .minimumScaleFactor(0.6).lineLimit(1)
    }
}

/// A small coloured label such as "Looks safe".
struct Pill: View {
    enum Tone { case good, bad, info }
    let text: String
    var tone: Tone = .info
    var body: some View {
        let (fg, bg): (Color, Color) = switch tone {
        case .good: (Theme.good, Theme.goodSoft)
        case .bad: (Theme.critical, Theme.criticalSoft)
        case .info: (Theme.accentInk, Theme.accentSoft)
        }
        Text(text).font(.caption.weight(.semibold)).padding(.horizontal, 10).padding(.vertical, 4)
            .foregroundStyle(fg).background(bg, in: Capsule())
    }
}

/// The money score as a ring.
struct ScoreRing: View {
    let score: Int
    var size: CGFloat = 124
    private var tone: Color { score >= 70 ? Theme.ringGood : score >= 40 ? Theme.warning : Theme.critical }
    var body: some View {
        ZStack {
            Circle().stroke(Theme.grid, lineWidth: size * 0.095)
            Circle().trim(from: 0, to: CGFloat(min(max(score, 0), 100)) / 100)
                .stroke(tone, style: StrokeStyle(lineWidth: size * 0.095, lineCap: .round))
                .rotationEffect(.degrees(-90))
            VStack(spacing: 0) {
                Text("\(score)").font(.system(size: size * 0.32, weight: .bold, design: .rounded)).monospacedDigit()
                Text("of 100").font(.system(size: size * 0.09, weight: .semibold)).foregroundStyle(Theme.muted)
            }
        }
        .frame(width: size, height: size)
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("Money score \(score) out of 100")
    }
}

/// A round badge with an SF Symbol or an initial, used in lists.
struct Badge: View {
    var symbol: String? = nil
    var letter: String? = nil
    var tint: Color = Theme.accentInk
    var fill: Color = Theme.accentSoft
    var body: some View {
        ZStack {
            Circle().fill(fill)
            if let symbol { Image(systemName: symbol).font(.system(size: 16, weight: .semibold)).foregroundStyle(tint) }
            else { Text(letter ?? "").font(.system(size: 15, weight: .bold, design: .rounded)).foregroundStyle(tint) }
        }.frame(width: 40, height: 40).accessibilityHidden(true)
    }
}

/// A full-width accent button for the main action on a screen.
struct PrimaryButtonStyle: ButtonStyle {
    @Environment(\.isEnabled) private var enabled
    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(.body.weight(.semibold))
            .foregroundStyle(Theme.onAccent)
            .padding(.vertical, 13).frame(maxWidth: .infinity)
            .background(Theme.accent.opacity(enabled ? (configuration.isPressed ? 0.8 : 1) : 0.4), in: Capsule())
            .contentShape(Capsule())
    }
}
