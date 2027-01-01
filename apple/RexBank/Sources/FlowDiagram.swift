import SwiftUI
import RexBankKit

/// Income on the left, where it went on the right (the web's "Where your money went"): the biggest spending categories and
/// what was left, or, when more went out than came in, the savings and other money that covered the gap.
struct FlowDiagram: View {
    let flow: MoneyFlow
    let format: (Double) -> String

    private struct Source { var name: String; var value: Double; var color: Color; var y = 0.0; var used = 0.0 }

    private var rowCount: Int { max(flow.targets.count, flow.covered > 0 ? 2 : 1) }
    private var height: CGFloat { max(240, CGFloat(flow.targets.count) * 34) }

    var body: some View {
        Canvas { context, size in draw(&context, size) }
            .frame(height: height)
            .accessibilityElement()
            .accessibilityLabel("Income of \(format(flow.income)) and where it went")
            .accessibilityValue(flow.targets.map { "\($0.name) \(format($0.value))" }.joined(separator: ", "))
    }

    private func draw(_ context: inout GraphicsContext, _ size: CGSize) {
        let nodeW: CGFloat = 12, gap: CGFloat = 8
        let labelW = min(210, size.width * 0.45)
        let xr = size.width - labelW - nodeW
        let total = max(flow.income, flow.spent)
        let k = (size.height - gap * CGFloat(rowCount)) / total

        var sources = [Source(name: "Income", value: flow.income, color: Theme.accent)]
        if flow.covered > 0 { sources.append(Source(name: "Savings and other money", value: flow.covered, color: Theme.accent)) }
        var y = 0.0
        for i in sources.indices { sources[i].y = y; y += sources[i].value * k + gap }

        var ty = 0.0
        var tops: [Double] = []
        var heights: [Double] = []
        for t in flow.targets { let h = max(2, t.value * k); tops.append(ty); heights.append(h); ty += h + gap }

        var si = 0
        for (i, t) in flow.targets.enumerated() {
            var need = t.value, y1 = tops[i]
            let color = t.kind == .left ? Theme.ringGood : Theme.spending
            while need > 0.005 && si < sources.count {
                let take = min(need, sources[si].value - sources[si].used)
                if take <= 0.005 { si += 1; continue }
                let h = take * k, y0 = sources[si].y + sources[si].used * k, mid = (nodeW + xr) / 2
                var p = Path()
                p.move(to: CGPoint(x: nodeW, y: y0))
                p.addCurve(to: CGPoint(x: xr, y: y1), control1: CGPoint(x: mid, y: y0), control2: CGPoint(x: mid, y: y1))
                p.addLine(to: CGPoint(x: xr, y: y1 + h))
                p.addCurve(to: CGPoint(x: nodeW, y: y0 + h), control1: CGPoint(x: mid, y: y1 + h), control2: CGPoint(x: mid, y: y0 + h))
                p.closeSubpath()
                context.fill(p, with: .color(color.opacity(0.28)))
                sources[si].used += take; need -= take; y1 += h
            }
        }
        for s in sources {
            context.fill(Path(roundedRect: CGRect(x: 0, y: s.y, width: nodeW, height: s.value * k), cornerRadius: 2), with: .color(s.color))
            context.draw(context.resolve(Text("\(s.name) \(format(s.value))").font(.caption.weight(.semibold)).foregroundColor(Theme.text2)),
                         at: CGPoint(x: nodeW + 6, y: s.y + min(s.value * k, 28) / 2), anchor: .leading)
        }
        for (i, t) in flow.targets.enumerated() {
            let color = t.kind == .left ? Theme.ringGood : Theme.spending
            context.fill(Path(roundedRect: CGRect(x: xr, y: tops[i], width: nodeW, height: heights[i]), cornerRadius: 2), with: .color(color))
            let pct = Int((t.value / flow.income * 100).rounded())
            context.draw(context.resolve(Text("\(t.name) · \(format(t.value)) (\(pct)%)").font(.caption).foregroundColor(Theme.text2)),
                         at: CGPoint(x: xr + nodeW + 8, y: tops[i] + heights[i] / 2), anchor: .leading)
        }
    }
}
