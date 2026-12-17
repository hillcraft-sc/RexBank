import Charts
import SwiftUI
import RexBankKit

struct TodayView: View {
    @Environment(AppModel.self) private var model

    private var greeting: String {
        let h = Calendar.current.component(.hour, from: Date())
        let part = h < 12 ? "Good morning" : h < 18 ? "Good afternoon" : "Good evening"
        if let first = model.me?.name?.split(separator: " ").first { return "\(part), \(first)" }
        return part
    }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 18) {
                VStack(alignment: .leading, spacing: 2) {
                    Text(greeting).font(.system(size: 30, weight: .bold, design: .rounded))
                    Text(Date().formatted(.dateTime.weekday(.wide).month(.wide).day())).foregroundStyle(Theme.muted)
                }
                StatusBanner()
                if let d = model.dashboard {
                    content(d)
                } else if model.isRefreshing {
                    ProgressView().padding(40).frame(maxWidth: .infinity)
                } else if model.notice == nil {
                    ContentUnavailableView("Nothing to show yet", systemImage: "tray", description: Text("Pull down to refresh."))
                }
            }
            .padding(20)
            .frame(maxWidth: 1040)
            .frame(maxWidth: .infinity)
        }
        .pageBackground()
        .navigationTitle("Today")
        #if os(iOS)
        .navigationBarTitleDisplayMode(.inline)
        .toolbar(.hidden, for: .navigationBar)
        #endif
        .refreshable { await model.refresh() }
        .toolbar {
            ToolbarItem(placement: .primaryAction) {
                Button { Task { await model.refresh() } } label: { Label("Refresh", systemImage: "arrow.clockwise") }
                    .disabled(model.isRefreshing)
            }
        }
    }

    @ViewBuilder private func content(_ d: Dashboard) -> some View {
        let t = TodaySummary(d)
        let m = model.money
        let columns = [GridItem(.adaptive(minimum: 300), spacing: 18, alignment: .top)]

        LazyVGrid(columns: columns, spacing: 18) {
            scoreCard(d)
            spendCard(t, m)
            cashCard(d, m)
        }

        LazyVGrid(columns: columns, spacing: 18) {
            Card(title: "Needs your attention") {
                if t.attention.isEmpty {
                    Label("Nothing needs action right now.", systemImage: "checkmark.circle.fill").font(.callout).foregroundStyle(Theme.good)
                } else {
                    ForEach(t.attention) { item in
                        HStack(alignment: .top, spacing: 12) {
                            Badge(symbol: "exclamationmark", tint: Theme.critical, fill: Theme.criticalSoft)
                            VStack(alignment: .leading, spacing: 2) {
                                Text(item.title).font(.callout.weight(.semibold))
                                if let n = item.note { Text(n).font(.caption).foregroundStyle(Theme.muted) }
                            }
                            Spacer(minLength: 0)
                            if let a = item.amount { Text(m.exact(a)).monospacedDigit().font(.callout) }
                        }
                    }
                }
                if t.watchCount > 0 { Text("\(t.watchCount) thing\(t.watchCount == 1 ? "" : "s") to keep an eye on (see the web page).").font(.caption).foregroundStyle(Theme.muted) }
            }

            Card(title: "Coming up this week") {
                if t.comingUp.isEmpty {
                    Text("Nothing expected.").font(.callout).foregroundStyle(Theme.muted)
                } else {
                    ForEach(t.comingUp) { e in
                        HStack(spacing: 12) {
                            Badge(symbol: e.amount > 0 ? "arrow.down.left" : "arrow.up.right",
                                  tint: e.amount > 0 ? Theme.good : Theme.accentInk, fill: e.amount > 0 ? Theme.goodSoft : Theme.accentSoft)
                            VStack(alignment: .leading, spacing: 1) {
                                Text(e.name.capitalized).font(.callout.weight(.semibold)).lineLimit(1)
                                Text("\(Dates.short(e.date)) · \(e.kind == "paycheck" ? "money in" : e.kind)").font(.caption).foregroundStyle(Theme.muted)
                            }
                            Spacer(minLength: 0)
                            Text((e.amount > 0 ? "+" : "−") + m.exact(abs(e.amount))).monospacedDigit().font(.callout.weight(.semibold))
                                .foregroundStyle(e.amount > 0 ? Theme.good : Color.primary)
                        }
                    }
                }
            }

            if let n = d.netWorth {
                Card(title: "Net worth") {
                    BigNumber(text: m.whole(n.net))
                    Text("\(m.whole(n.assets)) owned, \(m.whole(n.liabilities)) owed").font(.callout).foregroundStyle(Theme.muted)
                }
            }
        }

        if let at = d.synced { Text("Bank data synced \(at)").font(.caption).foregroundStyle(Theme.muted) }
    }

    // MARK: the three hero cards

    @ViewBuilder private func scoreCard(_ d: Dashboard) -> some View {
        Card(title: "Money score") {
            if let s = d.score, let n = s.score {
                HStack(spacing: 18) {
                    ScoreRing(score: Int(n))
                    VStack(alignment: .leading, spacing: 4) {
                        Text(s.verdict ?? "").font(.title2.weight(.bold))
                        if let c = s.change, c != 0 {
                            Text(c > 0 ? "Up \(Int(c)) since last month" : "Down \(Int(-c)) since last month").font(.callout).foregroundStyle(Theme.muted)
                        } else {
                            Text("Saving, safety net, debt and cash buffer.").font(.callout).foregroundStyle(Theme.muted)
                        }
                    }
                }
                DisclosureGroup("What makes it up") {
                    VStack(alignment: .leading, spacing: 12) {
                        ForEach(s.parts) { p in
                            VStack(alignment: .leading, spacing: 4) {
                                HStack { Text(p.label).font(.callout.weight(.semibold)); Spacer(); Text("\(Int(p.points))").monospacedDigit().font(.callout.weight(.bold)) }
                                ProgressView(value: min(max(p.points, 0), 100), total: 100).tint(Theme.accent)
                                Text(p.fact).font(.caption).foregroundStyle(Theme.muted)
                            }
                        }
                    }.padding(.top, 8)
                }.tint(Theme.accentInk)
            } else {
                Text("Not yet").font(.title2.weight(.bold)).foregroundStyle(Theme.muted)
                Text(d.score?.note ?? "It needs a few months of history.").font(.callout).foregroundStyle(Theme.muted)
            }
        }
    }

    @ViewBuilder private func spendCard(_ t: TodaySummary, _ m: MoneyFormat) -> some View {
        Card(title: "Spent this month so far") {
            BigNumber(text: m.whole(t.spentThisMonth))
            let diff = t.difference
            if t.spentLastMonthSameDay > 0 {
                Text("\(diff > 0 ? "▲" : "▼") " + (abs(diff) < 1 ? "About the same as by this day last month"
                     : "\(m.whole(abs(diff))) \(diff > 0 ? "more" : "less") than by this day last month"))
                    .font(.callout.weight(.semibold)).foregroundStyle(abs(diff) < 1 ? Theme.muted : diff > 0 ? Theme.critical : Theme.good)
            }
            if t.thisMonthByDay.count > 1 {
                Chart {
                    ForEach(Array(t.lastMonthByDay.enumerated()), id: \.offset) { i, v in
                        LineMark(x: .value("Day", i + 1), y: .value("Total", v), series: .value("Month", "Last month"))
                            .foregroundStyle(Theme.muted.opacity(0.55)).lineStyle(StrokeStyle(lineWidth: 2, dash: [4, 5]))
                    }
                    ForEach(Array(t.thisMonthByDay.enumerated()), id: \.offset) { i, v in
                        AreaMark(x: .value("Day", i + 1), y: .value("Total", v), series: .value("Month", "This month"))
                            .foregroundStyle(LinearGradient(colors: [Theme.spending.opacity(0.28), Theme.spending.opacity(0.02)], startPoint: .top, endPoint: .bottom))
                        LineMark(x: .value("Day", i + 1), y: .value("Total", v), series: .value("Month", "This month"))
                            .foregroundStyle(Theme.spending).lineStyle(StrokeStyle(lineWidth: 3, lineCap: .round, lineJoin: .round))
                    }
                    if let last = t.thisMonthByDay.last {
                        PointMark(x: .value("Day", t.thisMonthByDay.count), y: .value("Total", last))
                            .foregroundStyle(Theme.spending).symbolSize(70)
                    }
                }
                .chartXAxis(.hidden).chartYAxis(.hidden).frame(height: 96)
                .accessibilityLabel("Spending so far this month compared with last month")
                .accessibilityValue("\(m.whole(t.spentThisMonth)) this month; \(m.whole(t.spentLastMonthSameDay)) by this day last month")
                HStack(spacing: 16) {
                    Label("This month", systemImage: "circle.fill").foregroundStyle(Theme.spending)
                    Label("Last month", systemImage: "circle.fill").foregroundStyle(Theme.muted)
                }.font(.caption).labelStyle(DotLabel())
                if t.lastMonthTotal > 0 {
                    Text("That is \(Int((t.spentThisMonth / t.lastMonthTotal * 100).rounded()))% of all of last month (\(m.whole(t.lastMonthTotal))).")
                        .font(.caption).foregroundStyle(Theme.muted)
                }
            }
        }
    }

    @ViewBuilder private func cashCard(_ d: Dashboard, _ m: MoneyFormat) -> some View {
        Card(title: "Checking, next \(d.forecast?.horizonDays ?? 35) days") {
            if let f = d.forecast, let low = f.low {
                BigNumber(text: m.whole(low.balance), tone: f.belowThreshold == true ? Theme.critical : .primary)
                Text(f.belowThreshold == true ? "Dips below \(m.whole(f.threshold ?? 0)) on \(Dates.short(low.date))"
                     : "Lowest point stays above \(m.whole(f.threshold ?? 0)), on \(Dates.short(low.date))")
                    .font(.callout).foregroundStyle(Theme.muted)
                Pill(text: f.belowThreshold == true ? "Watch this" : "Looks safe", tone: f.belowThreshold == true ? .bad : .good)
                if f.days.count > 1 {
                    Chart(f.days) { day in
                        AreaMark(x: .value("Day", day.date), y: .value("Balance", day.balance)).interpolationMethod(.stepEnd)
                            .foregroundStyle(LinearGradient(colors: [Theme.accent.opacity(0.25), Theme.accent.opacity(0.02)], startPoint: .top, endPoint: .bottom))
                        LineMark(x: .value("Day", day.date), y: .value("Balance", day.balance)).interpolationMethod(.stepEnd)
                            .foregroundStyle(Theme.accent).lineStyle(StrokeStyle(lineWidth: 2.5, lineJoin: .round))
                    }
                    .chartXAxis(.hidden).chartYAxis(.hidden).chartYScale(domain: .automatic(includesZero: false)).frame(height: 70)
                    .accessibilityLabel("Forecast balance for checking")
                    .accessibilityValue("Lowest \(m.whole(low.balance)) on \(Dates.short(low.date))")
                }
            } else {
                Text("No forecast").font(.title2.weight(.bold)).foregroundStyle(Theme.muted)
                Text("It needs a checking account with a paycheck on it.").font(.callout).foregroundStyle(Theme.muted)
            }
        }
    }
}

/// A label with only a small coloured dot, for chart keys.
private struct DotLabel: LabelStyle {
    func makeBody(configuration: Configuration) -> some View {
        HStack(spacing: 6) { configuration.icon.font(.system(size: 7)); configuration.title.foregroundStyle(Theme.muted) }
    }
}
