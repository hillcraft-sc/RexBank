import Charts
import SwiftUI
import RexBankKit

// The Insights group, as the web dashboard's Overview, Advisor, Ask and Taxes tabs.

/// Markdown the way the web page's `mdToHtml` handles it: headings, bullet and numbered lists, tables, paragraphs,
/// and bold, italics and code inside them. Text only: links and images are shown as text.
struct MarkdownView: View {
    let text: String

    enum Block: Hashable { case heading(Int, String), para(String), list(ordered: Bool, [String]), table([[String]]) }

    static func blocks(_ md: String) -> [Block] {
        var out: [Block] = [], para: [String] = [], list: (Bool, [String])? = nil, table: [String] = []
        func flush() {
            if !para.isEmpty { out.append(.para(para.joined(separator: " "))); para = [] }
            if let l = list { out.append(.list(ordered: l.0, l.1)); list = nil }
            if !table.isEmpty {
                let rows = table.filter { $0.trimmingCharacters(in: .whitespaces).range(of: #"^\|?[\s:|-]+\|?$"#, options: .regularExpression) == nil }
                    .map { $0.trimmingCharacters(in: .whitespaces).trimmingCharacters(in: CharacterSet(charactersIn: "|")).split(separator: "|", omittingEmptySubsequences: false).map { $0.trimmingCharacters(in: .whitespaces) } }
                if !rows.isEmpty { out.append(.table(rows)) }
                table = []
            }
        }
        for line in md.components(separatedBy: "\n") {
            let t = line.trimmingCharacters(in: .whitespaces)
            if t.isEmpty { flush(); continue }
            if t.hasPrefix("|") { if !para.isEmpty || list != nil { flush() }; table.append(line); continue }
            if !table.isEmpty { flush() }
            if let m = t.firstMatch(of: /^(#{1,4})\s+(.*)/) { flush(); out.append(.heading(m.1.count, String(m.2))); continue }
            if let m = line.firstMatch(of: /^\s*(?:[-*•]|(\d+)\.)\s+(.*)/) {
                let ordered = m.1 != nil
                if !para.isEmpty { flush() }
                if let l = list, l.0 != ordered { flush() }
                if list == nil { list = (ordered, []) }
                list!.1.append(String(m.2)); continue
            }
            if list != nil, line.hasPrefix("  ") { list!.1[list!.1.count - 1] += " " + t; continue }
            if list != nil { flush() }
            para.append(t)
        }
        flush()
        return out
    }

    static func inline(_ s: String) -> AttributedString {
        (try? AttributedString(markdown: s, options: .init(allowsExtendedAttributes: false, interpretedSyntax: .inlineOnlyPreservingWhitespace, failurePolicy: .returnPartiallyParsedIfPossible)))
            ?? AttributedString(s)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            ForEach(Array(Self.blocks(text).enumerated()), id: \.offset) { _, b in
                switch b {
                case .heading(let level, let s): Text(Self.inline(s)).font(level <= 2 ? .title3.bold() : .headline).padding(.top, 4)
                case .para(let s): Text(Self.inline(s)).fixedSize(horizontal: false, vertical: true)
                case .list(let ordered, let items):
                    VStack(alignment: .leading, spacing: 4) {
                        ForEach(Array(items.enumerated()), id: \.offset) { i, item in
                            HStack(alignment: .firstTextBaseline, spacing: 6) {
                                Text(ordered ? "\(i + 1)." : "•").foregroundStyle(Theme.muted)
                                Text(Self.inline(item)).fixedSize(horizontal: false, vertical: true)
                            }
                        }
                    }
                case .table(let rows):
                    ScrollView(.horizontal) {
                        Grid(alignment: .leading, horizontalSpacing: 14, verticalSpacing: 6) {
                            ForEach(Array(rows.enumerated()), id: \.offset) { i, r in
                                GridRow { ForEach(Array(r.enumerated()), id: \.offset) { _, c in Text(Self.inline(c)).font(i == 0 ? .callout.bold() : .callout) } }
                            }
                        }
                    }
                }
            }
        }
        .textSelection(.enabled)
    }
}

// MARK: Overview

/// What used to be the Overview screen, now two parts of other screens: the money score under Advisor, and the month-by-month
/// figures and chart under Spending (which shows the filter bar above it).
struct OverviewView: View {
    enum Which { case score, month }
    let which: Which
    @Environment(AppModel.self) private var model
    @Environment(SharedFilters.self) private var shared

    var body: some View {
        NeedsData { d, l in
            switch which {
            case .score: score()
            case .month:
                figures(l)
                monthly(l)
            }
        }
    }

    @ViewBuilder private func score() -> some View {
        let S = model.data["score"]
        Card(title: "Money score") {
            if S["score"].isNull { Sub(S["note"].string ?? "It needs a few months of history.") }
            else {
                HStack(spacing: 18) {
                    ScoreRing(score: S["score"].int ?? 0)
                    VStack(alignment: .leading, spacing: 4) {
                        Text(S["verdict"].str).font(.title2.bold())
                        let c = S["change"]
                        Text(c.isNull ? "Out of 100" : "Out of 100 · " + (c.num > 0 ? "up \(c.int!)" : c.num < 0 ? "down \(-c.int!)" : "no change") + " since last month")
                            .foregroundStyle(Theme.muted)
                    }
                }
                ForEach(S["parts"].array, id: \.self) { p in
                    DisclosureGroup {
                        VStack(alignment: .leading, spacing: 4) {
                            Text(p["fact"].str)
                            Text(p["tip"].str + " Counts for \(p["share"].int ?? 0)% of the score.").foregroundStyle(Theme.muted)
                        }.font(.callout).padding(.top, 4)
                    } label: {
                        HStack {
                            Text(p["label"].str).font(.callout.weight(.semibold)).frame(minWidth: 120, alignment: .leading)
                            let pts = p["points"].num
                            PlanBar(fraction: pts / 100, color: pts >= 70 ? Theme.accent : pts >= 40 ? Theme.warning : Theme.critical)
                            Text("\(Int(pts))").bold().monospacedDigit()
                        }
                    }.tint(Theme.accentInk)
                }
                let h = S["history"].array
                Sub(h.count > 1 ? "By month: " + h.map { "\(Months.label($0["month"].str)) \($0["score"].int ?? 0)" }.joined(separator: " · ")
                    : "Each month's score is saved, so a trend will build up here.")
            }
        }
    }

    @ViewBuilder private func figures(_ l: Ledger) -> some View {
        let f = l.figures(shared.filters)
        let m = model.money
        let sub: (Double, (Double) -> String) -> String = { v, fmt in f.range.n > 0 && f.range.n != f.recent.n ? "\(f.range.n)-month avg: \(fmt(v))" : "" }
        Sub("Last 3 full months (\(f.recent.period)), compared with the \(f.range.n)-month average for the selected range (\(f.range.period)).")
        LazyVGrid(columns: [GridItem(.adaptive(minimum: 220), spacing: 18, alignment: .top)], spacing: 18) {
            Card(title: "Everyday spending") { BigNumber(text: m.whole(f.recent.everyday)); Sub(sub(f.range.everyday, m.whole)) }
            Card(title: "Debt payments") { BigNumber(text: m.whole(f.recent.debt)); Sub(sub(f.range.debt, m.whole)) }
            Card(title: "Income") { BigNumber(text: m.whole(f.recent.income)); Sub(sub(f.range.income, m.whole)) }
            Card(title: "Left over") {
                BigNumber(text: m.signed(f.recent.net), tone: f.recent.net >= 0 ? Theme.good : Theme.critical)
                let pct = f.recent.income > 0 ? Int((f.recent.net / f.recent.income * 100).rounded()) : nil
                Sub([pct.map { "\($0 < 0 ? "−\(-$0)" : "\($0)")% of income" }, sub(f.range.net, m.signed),
                     f.drewOnSavings > 0 ? "⚠ drew on savings in \(f.drewOnSavings) of the last \(f.months) months" : nil]
                    .compactMap { $0 }.filter { !$0.isEmpty }.joined(separator: " · "))
            }
        }
    }

    @ViewBuilder private func monthly(_ l: Ledger) -> some View {
        let rows = l.monthly(l.scoped(shared.filters).filter { !$0.pending }, months: l.rangeMonths(shared.filters))
        let m = model.money
        Card(title: "Income and spending by month") {
            Chart {
                ForEach(rows) { r in
                    BarMark(x: .value("Month", Months.label(r.m) + " " + r.m.prefix(4).suffix(2)), y: .value("Amount", r.income))
                        .foregroundStyle(by: .value("Kind", "Income")).position(by: .value("Side", "in"))
                    BarMark(x: .value("Month", Months.label(r.m) + " " + r.m.prefix(4).suffix(2)), y: .value("Amount", max(0, r.everyday)))
                        .foregroundStyle(by: .value("Kind", "Everyday spending")).position(by: .value("Side", "out"))
                    BarMark(x: .value("Month", Months.label(r.m) + " " + r.m.prefix(4).suffix(2)), y: .value("Amount", r.debt))
                        .foregroundStyle(by: .value("Kind", "Debt payments")).position(by: .value("Side", "out"))
                }
            }
            .chartForegroundStyleScale(["Income": Theme.good, "Everyday spending": Theme.spending, "Debt payments": Theme.accent])
            .chartYAxis { AxisMarks { v in AxisGridLine(); AxisValueLabel { if let x = v.as(Double.self) { Text(m.compact(x)) } } } }
            .frame(height: 240)
            .accessibilityLabel("Income and spending by month")
            DisclosureGroup("Show table") {
                Grid(alignment: .trailing, horizontalSpacing: 12, verticalSpacing: 4) {
                    GridRow { ForEach(["Month", "Income", "Everyday", "Debt", "Left over"], id: \.self) { Text($0).font(.caption.bold()).foregroundStyle(Theme.muted) } }
                    ForEach(rows.reversed()) { r in
                        GridRow {
                            Text(Months.label(r.m, withYear: true) + (r.partial ? " (so far)" : "")).gridColumnAlignment(.leading)
                            Text(m.whole(r.income)); Text(m.whole(r.everyday)); Text(m.whole(r.debt))
                            Text(m.signed(r.net)).foregroundStyle(r.net >= 0 ? Theme.good : Theme.critical)
                        }.font(.callout).monospacedDigit()
                    }
                }
            }.tint(Theme.accentInk)
        }
    }
}

// MARK: Advisor

struct AdvisorView: View {
    enum Part: String, CaseIterable { case tips = "Tips", score = "Money score", review = "Monthly review" }
    @Environment(AppModel.self) private var model
    @State private var part: Part = .tips
    @State private var reviewNote: String? = nil
    static let order = ["action": 0, "watch": 1, "info": 2, "good": 3]

    var body: some View {
        Page(title: "Advisor") {
            NeedsData { d, _ in
                PillPicker(options: Part.allCases.map { ($0, $0.rawValue) }, selection: $part)
                switch part {
                case .tips: tips()
                case .score: OverviewView(which: .score)
                case .review: review()
                }
            }
        }
    }

    @ViewBuilder private func tips() -> some View {
        let tips = model.data["insights"].array.sorted { (Self.order[$0["severity"].str] ?? 9) < (Self.order[$1["severity"].str] ?? 9) }
        Card(title: "Tips") {
            if tips.isEmpty { Sub("Nothing to look at right now.") }
            ForEach(tips, id: \.self) { i in
                let sev = i["severity"].str
                HStack(alignment: .top, spacing: 12) {
                    Pill(text: ["action": "Act", "watch": "Watch", "good": "Good"][sev] ?? "Info", tone: sev == "action" ? .bad : sev == "good" ? .good : .info)
                    VStack(alignment: .leading, spacing: 3) {
                        HStack(alignment: .firstTextBaseline) {
                            Text(i["title"].str).font(.callout.weight(.semibold))
                            Spacer()
                            if i["impact"].truthy { Text("≈ \(model.money.whole(i["impact"].num))/yr").font(.caption).foregroundStyle(Theme.muted) }
                        }
                        Text(i["detail"].str).font(.callout).foregroundStyle(Theme.text2).fixedSize(horizontal: false, vertical: true)
                    }
                }
                Divider()
            }
        }
    }

    /// Start a review, then follow /api/status until it says how it ended (as the web page does).
    private func writeReview() async {
        reviewNote = "Writing the review. This takes a minute or two."
        do {
            let r = try await model.change("/api/review/run", [:], refresh: false)
            guard r["started"].truthy || r["running"].str == "review" else {
                reviewNote = "Something else is running, such as a bank update. Try again in a minute."; return
            }
            var idle = 0
            for _ in 0..<300 {
                try await Task.sleep(for: .seconds(2))
                let s = try await model.get("/api/status")
                let result = s["review_result"]
                if !result.isNull {
                    if result["ok"].truthy { await model.refresh(); reviewNote = "The new review is ready." }
                    else { reviewNote = "No new review yet: " + result["why"].str }
                    return
                }
                idle = s["running"].truthy ? 0 : idle + 1
                if idle > 5 { reviewNote = "The review stopped before the end. Try again."; return }
            }
            reviewNote = "It is taking longer than usual. Refresh in a few minutes."
        } catch { reviewNote = "Couldn't write the review: " + message(error) }
    }

    @ViewBuilder private func review() -> some View {
        let review = model.data["review"]
        Card(title: "Monthly review") {
            if model.me?.server?.review == true && model.canEdit {
                AsyncButton { await writeReview() } label: { Text("Write a new review now") }.buttonStyle(.borderedProminent)
                Sub(reviewNote ?? "Takes a minute or two and uses the AI service, like a long question on the Ask tab.")
            }
            if review.isNull {
                Sub(model.me?.server?.review == false
                    ? "The written review is made by AI, which is switched off or not set up (Settings, AI). The Tips are worked out without AI and are always there."
                    : "No written review yet. One is written automatically each month, or you can have one written now.")
            } else {
                Sub("\(review["file"].str.replacingOccurrences(of: ".md", with: "")) · written \(review["written"].str)")
                if let md = review["markdown"].string { MarkdownView(text: md) }
                else { Sub("Update the server to read the review here.") }
            }
        }
    }
}

// MARK: Ask

struct AskView: View {
    struct Message: Identifiable, Equatable {
        let id = UUID()
        var role: String
        var text: String
        var used: String? = nil
        var status: String? = nil
        var error = false
    }
    @Environment(AppModel.self) private var model
    @State private var conversation: String?   // the server's id is text, not a number
    @State private var conversations: [JSON] = []
    @State private var spend: JSON = .null
    @State private var messages: [Message] = []
    @State private var proposals: [JSON] = []
    @State private var input = ""
    @State private var deep = false
    @State private var busy = false

    private var chips: [String] {
        ["How did we do last month?", "Where could we cut \(model.money.whole(500)) a month?", "Should we pay extra on a loan or keep the money in savings?",
         "What changed in our spending this quarter?", "Which subscriptions should we review?"]
            + ((model.dashboard?.people.count ?? 0) > 1 ? ["How is \(model.dashboard!.people[0])'s card spending trending?"] : [])
    }

    var body: some View {
        VStack(spacing: 0) {
            ScrollViewReader { proxy in
                ScrollView {
                    VStack(alignment: .leading, spacing: 14) {
                        HStack {
                            Text("Ask").font(.system(size: 30, weight: .bold, design: .rounded)).lineLimit(1).fixedSize(horizontal: true, vertical: false)
                            Spacer()
                            Picker("Conversation", selection: Binding(get: { conversation ?? "" }, set: { id in Task { await open(id.isEmpty ? nil : id) } })) {
                                Text("New conversation").tag("")
                                if let c = conversation, !conversations.contains(where: { $0["id"].str == c }) { Text("This conversation").tag(c) }
                                ForEach(conversations, id: \.self) { c in Text("\(c["title"].str) · \(c["updated_at"].str.prefix(10))").tag(c["id"].str) }
                            }.frame(maxWidth: 380).disabled(busy)   // switching mid-answer would mix two conversations
                        }
                        StatusBanner()
                        if !spend.isNull, !spendText.isEmpty { Sub(spendText) }
                        if messages.isEmpty {
                            Sub("Ask about your money in plain words. Answers use your accounts, plan and goals; nothing is changed.")
                            FlowLayout(spacing: 8) {
                                ForEach(chips, id: \.self) { q in
                                    Button(q) { Task { await send(q) } }.buttonStyle(.bordered).tint(Theme.accent).disabled(busy)
                                }
                            }
                        }
                        ForEach(messages) { m in bubble(m).id(m.id) }
                        ForEach(proposals, id: \.self) { p in ProposalCard(p: p) }
                        Color.clear.frame(height: 1).id("end")
                    }
                    .padding(20).frame(maxWidth: 820).frame(maxWidth: .infinity)
                }
                .onChange(of: messages) { _, _ in withAnimation { proxy.scrollTo("end", anchor: .bottom) } }
            }
            Divider()
            HStack(alignment: .bottom, spacing: 10) {
                VStack(alignment: .leading, spacing: 4) {
                    TextField("Ask a question", text: $input, axis: .vertical).lineLimit(1...5).textFieldStyle(.roundedBorder)
                        .accessibilityIdentifier("ask-input")
                        .onSubmit { Task { await send(input) } }
                    Toggle("Deep analysis (slower, costs more)", isOn: $deep).font(.caption).toggleStyle(.switch).controlSize(.mini)
                }
                Button { Task { await send(input) } } label: { Image(systemName: "arrow.up.circle.fill").font(.title) }
                    .buttonStyle(.plain).foregroundStyle(Theme.accent).disabled(busy || input.trimmingCharacters(in: .whitespaces).isEmpty)
                    .accessibilityLabel("Send")
            }
            .padding(12).frame(maxWidth: 820).frame(maxWidth: .infinity).background(.bar)
        }
        .pageBackground()
        .navigationTitle("Ask")
        .task { await loadConversations() }
    }

    private var spendText: String {
        let m = model.money
        if spend["free"].truthy { return "" }   // a model on the server's own network costs nothing
        if spend["priced"] == .bool(false) { return "This AI service has no prices set, so its spending isn't counted." }
        return spend["budget"].truthy
            ? "This month: \(m.exact(spend["spent"].num)) of the \(m.whole(spend["budget"].num)) budget" + (spend["exhausted"].truthy ? " (paused until the 1st)" : spend["soft_capped"].truthy ? " (saving mode: the quicker model unless you tick Deep analysis)" : "")
            : "This month: \(m.exact(spend["spent"].num))"
    }

    @ViewBuilder private func bubble(_ m: Message) -> some View {
        let user = m.role == "user"
        HStack {
            if user { Spacer(minLength: 40) }
            VStack(alignment: .leading, spacing: 6) {
                if user { Text(m.text) } else { MarkdownView(text: m.text) }
                if let s = m.status, !s.isEmpty { HStack(spacing: 6) { ProgressView().controlSize(.small); Text(s).font(.caption).foregroundStyle(Theme.muted) } }
                if let u = m.used { Text(u).font(.caption2).foregroundStyle(Theme.muted) }
            }
            .padding(12)
            .background(user ? Theme.accentSoft : m.error ? Theme.criticalSoft : Theme.surface, in: RoundedRectangle(cornerRadius: 16, style: .continuous))
            if !user { Spacer(minLength: 40) }
        }
    }

    private func loadConversations() async {
        guard let r = try? await model.get("/api/chat/conversations") else { return }
        conversations = r["conversations"].array
        spend = r["spend"]
    }

    private func open(_ id: String?) async {
        conversation = id; messages = []; proposals = []
        guard let id else { return }
        do {
            let r = try await model.get("/api/chat/conversations/\(id)")
            messages = r["messages"].array.map { m in
                var used: [String] = []
                if m["role"].str == "assistant" {
                    let tools = Array(Set(m["tools"].array.map(\.str))).sorted()
                    if !tools.isEmpty { used.append("Looked up: " + tools.joined(separator: ", ").replacingOccurrences(of: "_", with: " ")) }
                    if m["model"].truthy && m["cost"].truthy { used.append("\(m["model"].str) · \(costText(m["cost"].num))") }
                }
                return Message(role: m["role"].str, text: m["text"].str, used: used.isEmpty ? nil : used.joined(separator: "\n"))
            }
            proposals = r["proposals"].array
        } catch { messages = [Message(role: "assistant", text: "Couldn't load that conversation.", error: true)] }
    }

    /// Nothing for a free (local) model or an unpriced service, rather than "under 1¢".
    private func costText(_ c: Double) -> String { c <= 0 ? "" : c >= 0.01 ? "about " + model.money.exact(c) : "under 1¢" }

    private func send(_ q: String) async {
        let question = q.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !question.isEmpty, !busy, let client = model.client else { return }
        busy = true; input = ""
        let useDeep = deep; deep = false
        messages.append(Message(role: "user", text: question))
        messages.append(Message(role: "assistant", text: "", status: "Thinking…"))
        let i = messages.count - 1
        var route: JSON = .null, finished: JSON = .null
        do {
            for try await ev in client.chat(question, conversation: conversation, deep: useDeep) {
                switch ev["type"].str {
                case "conversation": conversation = ev["id"].string
                case "route": route = ev; if messages[i].text.isEmpty { messages[i].status = "Thinking… (\(ev["model"].str))" }
                case "done": finished = ev
                case "proposal": proposals.append(ev)
                case "tool": messages[i].status = ev["label"].str + "…"
                case "text": messages[i].text += ev["text"].str; messages[i].status = nil
                case "error": messages[i].error = true; messages[i].text += (messages[i].text.isEmpty ? "" : "\n\n") + ev["message"].str
                default: break
                }
            }
            messages[i].status = nil
            if !route.isNull && !finished.isNull {
                let tiers = ["quick": "quick lookup", "standard": "analysis", "deep": "deep analysis", "fixed": "fixed model"]
                messages[i].used = [route["model"].str, tiers[route["tier"].str] ?? route["tier"].str, costText(finished["cost"].num),
                                    route["note"].truthy ? route["note"].str : ""].filter { !$0.isEmpty }.joined(separator: " · ")
                spend = finished["spend"]
            }
            await loadConversations()
        } catch {
            messages[i].status = nil; messages[i].error = true
            messages[i].text = "Couldn't get an answer: " + message(error)
        }
        busy = false
    }
}

/// The Ask tab can only propose an advice-log line; it's written when someone presses "Log it".
struct ProposalCard: View {
    @Environment(AppModel.self) private var model
    let p: JSON
    @State private var status: String?
    @State private var error: String?

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text("Add this to your advice log?").bold()
            Text("\(p["decision"].str): \(p["recommendation"].str)" + (p["note"].truthy ? " (\(p["note"].str))" : ""))
            let st = status ?? (p["status"].truthy && p["status"].str != "pending" ? p["status"].str : nil)
            if let st { Text(st == "logged" ? "Logged. Future advice will take it into account." : st == "dismissed" ? "Not logged." : st).foregroundStyle(Theme.muted) }
            else if model.canEdit {
                HStack {
                    AsyncButton { await answer(true) } label: { Text("Log it") }.buttonStyle(.borderedProminent).tint(Theme.accent)
                    AsyncButton { await answer(false) } label: { Text("Dismiss") }.buttonStyle(.bordered)
                }
            }
            ErrorLine(text: error)
        }
        .padding(14).frame(maxWidth: .infinity, alignment: .leading)
        .background(Theme.accentSoft.opacity(0.5), in: RoundedRectangle(cornerRadius: 16, style: .continuous))
    }

    private func answer(_ accept: Bool) async {
        do { status = try await model.change("/api/advice-feedback", ["id": p["id"], "accept": .bool(accept)], refresh: false)["status"].str }
        catch { self.error = "Couldn't save: " + message(error) }
    }
}

/// Lays children out in rows, wrapping when a row is full (for the suggested questions).
struct FlowLayout: Layout {
    var spacing: CGFloat = 8
    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        let width = proposal.width ?? 600
        var x: CGFloat = 0, y: CGFloat = 0, row: CGFloat = 0
        for s in subviews {
            let size = s.sizeThatFits(.unspecified)
            if x + size.width > width && x > 0 { x = 0; y += row + spacing; row = 0 }
            x += size.width + spacing; row = max(row, size.height)
        }
        return CGSize(width: width, height: y + row)
    }
    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        var x = bounds.minX, y = bounds.minY, row: CGFloat = 0
        for s in subviews {
            let size = s.sizeThatFits(.unspecified)
            if x + size.width > bounds.maxX && x > bounds.minX { x = bounds.minX; y += row + spacing; row = 0 }
            s.place(at: CGPoint(x: x, y: y), proposal: ProposedViewSize(size))
            x += size.width + spacing; row = max(row, size.height)
        }
    }
}

// MARK: Taxes

struct TaxesView: View {
    @Environment(AppModel.self) private var model
    @State private var year = ""

    var body: some View {
        Page(title: "Taxes") {
            NeedsData { d, _ in
                let T = model.data["taxes"]
                let years = T["years"].array.map(\.str)
                Card(title: "Tax summary") {
                    if years.isEmpty { Sub("No data yet.") }
                    else {
                        Picker("Year", selection: $year) { ForEach(years, id: \.self) { y in Text(y == T["current_year"].str ? "\(y) (so far)" : y).tag(y) } }.fixedSize()
                        let late = T["coverage"].object.filter { $0.value["first"].str > "\(year)-01-15" }.map { "\($0.key) data starts \($0.value["first"].str)" }.sorted()
                        if !late.isEmpty { Sub("Partial year: \(late.joined(separator: "; ")). Earlier \(year) transactions from those accounts are missing.") }
                        let lines = T["by_year"][year].array
                        if lines.isEmpty { Sub("Nothing tax-related found for this year.") }
                        ForEach(Array(lines.enumerated()), id: \.offset) { i, l in
                            if i == 0 || lines[i - 1]["section"] != l["section"] { Text(l["section"].str).font(.headline).padding(.top, 6) }
                            HStack(alignment: .top) {
                                VStack(alignment: .leading, spacing: 2) {
                                    Text(l["line"].str).font(.callout.weight(.semibold))
                                    Text(l["note"].str).font(.caption).foregroundStyle(Theme.muted)
                                }
                                Spacer()
                                VStack(alignment: .trailing, spacing: 2) {
                                    Text(model.money.exact(l["total"].num)).bold().monospacedDigit()
                                    Text("\(l["count"].int ?? 0) transaction\(l["count"].int == 1 ? "" : "s")").font(.caption).foregroundStyle(Theme.muted)
                                }
                            }
                        }
                    }
                }
                .task {
                    guard year.isEmpty else { return }
                    let filing = String((Int(T["current_year"].str) ?? 0) - 1)   // before April, last year is usually the one being filed
                    year = (Int(d.today.dropFirst(5).prefix(2)) ?? 12) <= 4 && years.contains(filing) ? filing : years.first ?? ""
                }
            }
        }
    }
}
