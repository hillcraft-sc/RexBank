import SwiftUI
import RexBankKit

struct RootView: View {
    @Environment(AppModel.self) private var model
    @Environment(AppLock.self) private var lock
    @Environment(\.scenePhase) private var scenePhase

    var body: some View {
        ZStack {
            switch model.phase {
            case .starting: ProgressView().controlSize(.large)
            case .unpaired: SignInView()
            case .ready: MainView()
            }
            // Hide balances in the app switcher and while locked.
            if lock.enabled && (lock.locked || scenePhase != .active) { LockScreen(lock: lock) }
        }
    }
}

/// The app's places, grouped as the web dashboard's menu: Home, Plan, Track, Understand, then the pages for the
/// household and the server.
enum AppSection: String, CaseIterable, Identifiable, Hashable {
    case today, monthPlan, goals, checkup
    case spending, transactions, cashflow, debt
    case overview, advisor, ask, taxes
    case banks, reminders, household, people, settings, help
    var id: AppSection { self }

    enum Group: String, CaseIterable { case home = "Home", plan = "Plan", track = "Track", understand = "Understand", more = "Household and server" }

    var group: Group {
        switch self {
        case .today: .home
        case .monthPlan, .goals, .checkup: .plan
        case .spending, .transactions, .cashflow, .debt: .track
        case .overview, .advisor, .ask, .taxes: .understand
        case .banks, .reminders, .household, .people, .settings, .help: .more
        }
    }

    var title: String {
        switch self {
        case .today: "Today"
        case .monthPlan: "Month plan"
        case .goals: "Goals"
        case .checkup: "Check-up"
        case .spending: "Spending"
        case .transactions: "Transactions"
        case .cashflow: "Cash flow"
        case .debt: "Debt & accounts"
        case .overview: "Overview"
        case .advisor: "Advisor"
        case .ask: "Ask"
        case .taxes: "Taxes"
        case .banks: "Banks and devices"
        case .reminders: "Reminders and alerts"
        case .household: "Household"
        case .people: "People"
        case .settings: "Settings"
        case .help: "Help"
        }
    }

    var symbol: String {
        switch self {
        case .today: "house"
        case .monthPlan: "calendar"
        case .goals: "flag"
        case .checkup: "checklist"
        case .spending: "chart.bar"
        case .transactions: "list.bullet"
        case .cashflow: "arrow.left.arrow.right"
        case .debt: "creditcard"
        case .overview: "chart.line.uptrend.xyaxis"
        case .advisor: "lightbulb"
        case .ask: "bubble.left.and.bubble.right"
        case .taxes: "doc.text"
        case .banks: "building.columns"
        case .reminders: "bell"
        case .household: "person.2"
        case .people: "person.crop.circle.badge.checkmark"
        case .settings: "gearshape"
        case .help: "questionmark.circle"
        }
    }

    /// Whether this server and this person have it, as the web page hides tabs it doesn't offer.
    @MainActor func available(_ model: AppModel) -> Bool {
        switch self {
        case .ask: model.me?.server?.chat == true
        case .taxes: !model.data["taxes"].isNull
        case .people: model.me?.server?.people == true
        default: true
        }
    }

    @MainActor @ViewBuilder func screen(go: @escaping (AppSection) -> Void) -> some View {
        switch self {
        case .today: TodayView()
        case .monthPlan: MonthPlanView()
        case .goals: GoalsView()
        case .checkup: CheckupView()
        case .spending: SpendingView(openTransactions: { _ in go(.transactions) })
        case .transactions: TransactionsView()
        case .cashflow: CashFlowView()
        case .debt: DebtView()
        case .overview: OverviewView()
        case .advisor: AdvisorView()
        case .ask: AskView()
        case .taxes: TaxesView()
        case .settings: SettingsView()
        case .banks: BanksView()
        case .reminders: RemindersView()
        case .household: HouseholdView()
        case .people: PeopleView()
        case .help: HelpView()
        }
    }
}

struct MainView: View {
    @Environment(AppModel.self) private var model
    @State private var selection: AppSection? = .today
    @State private var filters = SharedFilters()
    #if os(iOS)
    @State private var tab: AppSection.Group = .home
    @State private var groupPick: [AppSection.Group: AppSection] = [:]
    #endif

    private func sections(_ g: AppSection.Group) -> [AppSection] { AppSection.allCases.filter { $0.group == g && $0.available(model) } }

    var body: some View {
        content.environment(filters)
    }

    @ViewBuilder private var content: some View {
        #if os(macOS)
        NavigationSplitView {
            List(selection: $selection) {
                ForEach(AppSection.Group.allCases, id: \.self) { g in
                    Section(g == .home ? "" : g.rawValue) {
                        ForEach(sections(g)) { s in Label(s.title, systemImage: s.symbol).tag(s as AppSection?) }
                    }
                }
            }
            .navigationSplitViewColumnWidth(min: 200, ideal: 220)
            .safeAreaInset(edge: .top, spacing: 0) {
                HStack(spacing: 10) {
                    Image("Logo").resizable().frame(width: 28, height: 28).clipShape(RoundedRectangle(cornerRadius: 8, style: .continuous))
                    Text("RexBank").font(.title3.weight(.bold))
                    Spacer()
                }.padding(.horizontal, 16).padding(.vertical, 10)
            }
            .safeAreaInset(edge: .bottom, spacing: 0) {
                if let name = model.me?.name ?? model.me?.email {
                    HStack(spacing: 10) {
                        Text(String(name.prefix(1)).uppercased()).font(.subheadline.bold()).foregroundStyle(Theme.accentInk)
                            .frame(width: 28, height: 28).background(Theme.accentSoft, in: Circle())
                        Text(name).font(.callout).lineLimit(1)
                        Spacer()
                    }.padding(12)
                }
            }
        } detail: {
            NavigationStack { (selection ?? .today).screen(go: { selection = $0 }) }
                .id(selection)
        }
        #else
        TabView(selection: $tab) {
            ForEach(AppSection.Group.allCases, id: \.self) { g in
                NavigationStack { groupScreen(g) }
                    .tabItem { Label(g == .more ? "More" : g.rawValue, systemImage: g.symbol) }
                    .tag(g)
            }
        }
        .tint(Theme.accent)
        #endif
    }

    #if os(iOS)
    /// Each tab shows one of its group's screens, picked from a row of pills at the top (Home has one screen; More
    /// lists its pages).
    @ViewBuilder private func groupScreen(_ g: AppSection.Group) -> some View {
        let list = sections(g)
        if g == .home { AppSection.today.screen(go: go) }
        else if g == .more {
            List(list) { s in NavigationLink { s.screen(go: go) } label: { Label(s.title, systemImage: s.symbol) } }
                .navigationTitle("More")
        } else {
            let current = groupPick[g].flatMap { list.contains($0) ? $0 : nil } ?? list.first ?? .today
            current.screen(go: go)
                .id(current)
                .toolbar(.hidden, for: .navigationBar)   // the screen's own big title is under the pills
                .safeAreaInset(edge: .top, spacing: 0) {
                    PillPicker(options: list.map { ($0, $0.title) }, selection: Binding(get: { current }, set: { groupPick[g] = $0 }))
                        .padding(.horizontal, 16).padding(.vertical, 8).background(.bar)
                }
        }
    }

    private func go(_ s: AppSection) { tab = s.group; groupPick[s.group] = s }
    #endif
}

extension AppSection.Group {
    var symbol: String {
        switch self { case .home: "house"; case .plan: "calendar"; case .track: "chart.bar"; case .understand: "lightbulb"; case .more: "ellipsis.circle" }
    }
}

/// The one-line banner above a page: a problem, or "this is the saved copy".
struct StatusBanner: View {
    @Environment(AppModel.self) private var model
    var body: some View {
        if let n = model.notice {
            Label(n, systemImage: "exclamationmark.triangle.fill").font(.callout).foregroundStyle(.orange)
                .padding(10).frame(maxWidth: .infinity, alignment: .leading)
                .background(.orange.opacity(0.12), in: RoundedRectangle(cornerRadius: 14, style: .continuous))
        } else if model.showingSavedCopy, let at = model.lastUpdated {
            Label("Offline. This is the copy saved \(at.formatted(.relative(presentation: .named))).", systemImage: "icloud.slash")
                .font(.callout).foregroundStyle(.secondary)
                .padding(10).frame(maxWidth: .infinity, alignment: .leading)
                .background(Theme.surface2, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
        }
    }
}
