import SwiftUI
import Charts
import UniformTypeIdentifiers
import RexBankKit

/// The report's table as a CSV file the person saves or shares. Names that start like a spreadsheet formula are defused,
/// as the server's download does.
struct ReportCSV: FileDocument {
    static var readableContentTypes: [UTType] { [.commaSeparatedText] }
    var text: String
    init(text: String) { self.text = text }
    init(configuration: ReadConfiguration) throws { text = String(decoding: configuration.file.regularFileContents ?? Data(), as: UTF8.self) }
    func fileWrapper(configuration: WriteConfiguration) throws -> FileWrapper { FileWrapper(regularFileWithContents: Data(("\u{FEFF}" + text).utf8)) }

    static func make(_ result: JSON, groupLabel: String) -> ReportCSV {
        func cell(_ s: String) -> String {
            let safe = ["=", "+", "-", "@", "\t", "\r"].contains(String(s.prefix(1))) ? "'" + s : s
            return safe.contains(where: { ",\"\n\r".contains($0) }) ? "\"" + safe.replacingOccurrences(of: "\"", with: "\"\"") + "\"" : safe
        }
        var lines = [[groupLabel, result["measure"].str == "income" ? "Income" : "Spending", "Share (%)", "Transactions"].map(cell).joined(separator: ",")]
        for r in result["rows"].array {
            lines.append([cell(r["label"].str), String(format: "%.2f", r["total"].num), String(format: "%.1f", r["share"].num), String(r["count"].int ?? 0)].joined(separator: ","))
        }
        lines.append(["Total", String(format: "%.2f", result["total"].num), result["total"].num == 0 ? "0.0" : "100.0", String(result["count"].int ?? 0)].joined(separator: ","))
        return ReportCSV(text: lines.joined(separator: "\r\n") + "\r\n")
    }
}

/// The custom report: pick what to total, how to group it and the dates; the server does the sums (`/api/report`), the same
/// ones the web page and the Ask tab use.
struct ReportCard: View {
    @Environment(AppModel.self) private var model
    let dashboard: Dashboard

    @State private var measure = "spending"
    @State private var groupBy = "category"
    @State private var period = "last6"
    @State private var from = Calendar.current.date(byAdding: .month, value: -5, to: Calendar.current.date(from: Calendar.current.dateComponents([.year, .month], from: .now))!)!
    @State private var to = Date.now
    @State private var saved: [JSON] = []
    @State private var saveName = ""
    @State private var naming = false
    @State private var exporting = false
    @State private var category = ""
    @State private var person = ""
    @State private var result: JSON = .null
    @State private var error: String?

    private static let periods = [("last3", "Last 3 months"), ("last6", "Last 6 months"), ("last12", "Last 12 months"), ("ytd", "This year so far"), ("custom", "Custom dates")]
    private static let groups = [("category", "By category"), ("merchant", "By merchant"), ("month", "By month"), ("person", "By person"), ("account", "By account")]

    var body: some View {
        let m = model.money
        Card(title: "Custom report") {
            Sub("Ask your own question of your data. Spending is net of refunds and leaves out moves between your own accounts. It covers all history, not just the range at the top.")
            Picker("Total", selection: $measure) { Text("Spending").tag("spending"); Text("Income").tag("income") }.pickerStyle(.segmented)
            Picker("Group", selection: $groupBy) { ForEach(Self.groups, id: \.0) { Text($0.1).tag($0.0) } }
            Picker("Period", selection: $period) { ForEach(Self.periods, id: \.0) { Text($0.1).tag($0.0) } }
            if period == "custom" {
                DatePicker("From", selection: $from, displayedComponents: .date)
                DatePicker("To", selection: $to, displayedComponents: .date)
            }
            Picker("Category", selection: $category) {
                Text("All categories").tag("")
                ForEach(Set(dashboard.txns.compactMap(\.group)).sorted { $0.localizedCaseInsensitiveCompare($1) == .orderedAscending }, id: \.self) { Text($0).tag($0) }
            }
            Picker("Person", selection: $person) {
                Text("Everyone").tag("")
                ForEach(dashboard.people + ["Shared"], id: \.self) { Text($0).tag($0) }
            }
            HStack {
                Menu("Saved reports") {
                    if saved.isEmpty { Text("None yet") }
                    ForEach(saved, id: \.self) { r in Button(r["name"].str) { apply(r) } }
                }
                Button("Save this report…") { saveName = ""; naming = true }
                if model.canEdit, !saved.isEmpty {
                    Menu("Delete") { ForEach(saved, id: \.self) { r in Button(r["name"].str, role: .destructive) { Task { await remove(r) } } } }
                }
                Spacer()
                Button("Export CSV") { exporting = true }.disabled(result.isNull || result["rows"].array.isEmpty)
            }
            .buttonStyle(.bordered)
            ErrorLine(text: error)
            if !result.isNull {
                let rows = result["rows"].array
                let noun = measure == "income" ? "income" : "spending"
                Text(rows.isEmpty ? "Nothing matches that."
                     : "\(m.whole(result["total"].num)) of \(noun) in \(result["count"].int ?? 0) transactions, \(result["start"].str) to \(result["end"].str)"
                     + (result["average"].double.map { "; about \(m.whole($0)) a month." } ?? "."))
                    .font(.callout).foregroundStyle(Theme.muted)
                if groupBy == "month" && rows.count > 1 {
                    Chart(rows, id: \.self) { r in
                        BarMark(x: .value("Month", r["label"].str), y: .value("Total", r["total"].num)).foregroundStyle(measure == "income" ? Theme.accent : Theme.spending)
                    }
                    .chartYAxis { AxisMarks { v in AxisGridLine(); AxisValueLabel { if let x = v.as(Double.self) { Text(m.compact(x)) } } } }
                    .frame(height: 180)
                    .accessibilityLabel("Monthly \(noun)")
                }
                ForEach(rows, id: \.self) { r in
                    HStack {
                        Text(r["label"].str).lineLimit(1)
                        Spacer()
                        Text("\(m.exact(r["total"].num)) · \(String(format: "%.1f", r["share"].num))%").monospacedDigit().foregroundStyle(Theme.muted)
                    }.font(.callout)
                }
            }
        }
        .task(id: [measure, groupBy, category, person, period, from.description, to.description]) { await run() }
        .task { await loadSaved() }
        .alert("Name this report", isPresented: $naming) {
            TextField("Name", text: $saveName)
            Button("Save") { Task { await save() } }
            Button("Cancel", role: .cancel) {}
        }
        .fileExporter(isPresented: $exporting, document: ReportCSV.make(result, groupLabel: Self.groups.first { $0.0 == groupBy }?.1.replacingOccurrences(of: "By ", with: "").capitalized ?? "Group"),
                      contentType: .commaSeparatedText, defaultFilename: "report-\(measure)-by-\(groupBy)") { r in
            if case .failure(let e) = r { error = message(e) }
        }
    }

    private func current() -> [String: JSON] {
        let f = DateFormatter(); f.locale = Locale(identifier: "en_US_POSIX"); f.dateFormat = "yyyy-MM-dd"
        var p: [String: JSON] = ["measure": .string(measure), "group_by": .string(groupBy), "period": .string(period)]
        if period == "custom" { p["start"] = .string(f.string(from: from)); p["end"] = .string(f.string(from: to)) }
        if !category.isEmpty { p["categories"] = .string(category) }
        if !person.isEmpty { p["person"] = .string(person) }
        return p
    }

    private func apply(_ r: JSON) {
        let p = r["params"]
        measure = p["measure"].string ?? "spending"; groupBy = p["group_by"].string ?? "category"; period = p["period"].string ?? "last6"
        category = p["categories"].string ?? ""; person = p["person"].string ?? ""
        let f = DateFormatter(); f.locale = Locale(identifier: "en_US_POSIX"); f.dateFormat = "yyyy-MM-dd"
        if let s = p["start"].string, let d = f.date(from: s) { from = d }
        if let e = p["end"].string, let d = f.date(from: e) { to = d }
    }

    private func loadSaved() async {
        if let r = try? await model.get("/api/reports") { saved = r["reports"].array }
    }

    private func save() async {
        do { _ = try await model.change("/api/reports/save", ["name": .string(saveName), "params": .object(current())], refresh: false); error = nil; await loadSaved() }
        catch { self.error = "Couldn't save: " + message(error) }
    }

    private func remove(_ r: JSON) async {
        do { _ = try await model.change("/api/reports/delete", ["id": r["id"]], refresh: false); await loadSaved() }
        catch { self.error = "Couldn't delete: " + message(error) }
    }

    private func run() async {
        let f = DateFormatter(); f.locale = Locale(identifier: "en_US_POSIX"); f.dateFormat = "yyyy-MM-dd"
        var c = URLComponents()
        c.queryItems = [.init(name: "measure", value: measure), .init(name: "group_by", value: groupBy), .init(name: "period", value: period)]
            + (period == "custom" ? [.init(name: "start", value: f.string(from: from)), .init(name: "end", value: f.string(from: to))] : [])
            + (category.isEmpty ? [] : [.init(name: "categories", value: category)]) + (person.isEmpty ? [] : [.init(name: "person", value: person)])
        do { result = try await model.get("/api/report?" + (c.percentEncodedQuery ?? "")); error = nil }
        catch { self.error = message(error) }
    }
}
