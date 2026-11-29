import WidgetKit
import SwiftUI
import AppIntents
import Foundation

// MARK: - Interactive Refresh Intent (macOS 14+ 原生桌面小组件一键即时刷新)

struct RefreshBusWidgetIntent: AppIntent {
    static var title: LocalizedStringResource = "刷新 AI 总线小组件"
    static var description = IntentDescription("立即重新读取最新的桌面端与 CLI 端跨端消息快照。")

    func perform() async throws -> some IntentResult {
        WidgetCenter.shared.reloadAllTimelines()
        return .result()
    }
}

// MARK: - Shared Snapshot Model (written atomically by Studio & triad_bus MCP)

struct BusFlight: Codable, Identifiable {
    let id: String
    let scope: String          // "desktop" | "studio"
    let from_agent: String?
    let to_agent: String?
    let from_label: String?
    let to_label: String?
    let summary: String?
    let preview: String?
    let refs: [String]?
    let room_name: String?
    let status: String?        // queued | processing | delivered | replied | failed
    let created: Double?
    let updated: Double?
}

struct DesktopPeer: Codable, Identifiable {
    var id: String { peer_id }
    let peer_id: String
    let client: String?
    let label: String?
    let unread: Int?
}

struct BusWidgetSnapshot: Codable {
    let updated_at: Double?
    let studio_online: Bool?
    let desktop_peers: [DesktopPeer]?
    let flights: [BusFlight]?

    static let empty = BusWidgetSnapshot(updated_at: nil, studio_online: false, desktop_peers: [], flights: [])

    static func load() -> BusWidgetSnapshot {
        let fm = FileManager.default
        var candidates: [URL] = []
        if let docs = fm.urls(for: .documentDirectory, in: .userDomainMask).first {
            candidates.append(docs.appendingPathComponent("bus_snapshot.json"))
        }
        // 非沙箱兜底路径
        let home = fm.homeDirectoryForCurrentUser
        candidates.append(home.appendingPathComponent(".ai-studio/bus_snapshot.json"))
        candidates.append(URL(fileURLWithPath: "/tmp/ai-studio-bus-snapshot.json"))

        for url in candidates {
            if let data = try? Data(contentsOf: url),
               let snap = try? JSONDecoder().decode(BusWidgetSnapshot.self, from: data) {
                return snap
            }
        }
        return .empty
    }
}

// MARK: - Timeline Provider

enum WidgetScope: String {
    case all
    case desktop
    case studio

    var title: String {
        switch self {
        case .all: return "AI 总线 · 全部"
        case .desktop: return "AI 总线 · 桌面端"
        case .studio: return "AI 总线 · CLI 端"
        }
    }

    var badge: String {
        switch self {
        case .all: return "通用"
        case .desktop: return "桌面端"
        case .studio: return "CLI 端"
        }
    }

    var accent: Color {
        switch self {
        case .all: return Color(red: 0.08, green: 0.54, blue: 0.66)
        case .desktop: return Color(red: 0.56, green: 0.28, blue: 0.88)
        case .studio: return Color(red: 0.08, green: 0.54, blue: 0.66)
        }
    }
}

struct BusEntry: TimelineEntry {
    let date: Date
    let snapshot: BusWidgetSnapshot
    let scope: WidgetScope

    var filteredFlights: [BusFlight] {
        let all = snapshot.flights ?? []
        switch scope {
        case .all: return all
        case .desktop: return all.filter { $0.scope == "desktop" }
        case .studio: return all.filter { $0.scope == "studio" }
        }
    }
}

struct BusProvider: TimelineProvider {
    let scope: WidgetScope

    func placeholder(in context: Context) -> BusEntry {
        let demo = BusFlight(
            id: "demo-1",
            scope: scope == .desktop ? "desktop" : "studio",
            from_agent: "claude",
            to_agent: "codex",
            from_label: "Claude",
            to_label: "Codex",
            summary: "已核对主流程，请复核 scripts/run.py 边界条件",
            preview: "已核对主流程，请复核 scripts/run.py 边界条件",
            refs: ["scripts/run.py"],
            room_name: "协作讨论",
            status: "delivered",
            created: Date().timeIntervalSince1970,
            updated: Date().timeIntervalSince1970
        )
        return BusEntry(
            date: Date(),
            snapshot: BusWidgetSnapshot(updated_at: Date().timeIntervalSince1970, studio_online: true, desktop_peers: [], flights: [demo]),
            scope: scope
        )
    }

    func getSnapshot(in context: Context, completion: @escaping (BusEntry) -> Void) {
        let snap = BusWidgetSnapshot.load()
        if context.isPreview && (snap.flights ?? []).isEmpty {
            completion(placeholder(in: context))
        } else {
            completion(BusEntry(date: Date(), snapshot: snap, scope: scope))
        }
    }

    func getTimeline(in context: Context, completion: @escaping (Timeline<BusEntry>) -> Void) {
        let now = Date()
        let entry = BusEntry(date: now, snapshot: BusWidgetSnapshot.load(), scope: scope)
        // 兜底每 2 分钟刷新；实际消息发生时由主应用二进制 AIStudio --reload-widgets 立即触发刷新，也可点右上角刷新按钮即时刷新
        let next = Calendar.current.date(byAdding: .minute, value: 2, to: now) ?? now.addingTimeInterval(120)
        completion(Timeline(entries: [entry], policy: .after(next)))
    }
}

// MARK: - SwiftUI Views (Small / Medium / Large)

private func agentColor(_ agent: String?) -> Color {
    switch (agent ?? "").lowercased() {
    case "claude": return Color(red: 0.85, green: 0.45, blue: 0.30)
    case "codex": return Color(red: 0.34, green: 0.44, blue: 0.82)
    case "antigravity": return Color(red: 0.12, green: 0.58, blue: 0.64)
    default: return .secondary
    }
}

private func statusLabel(_ status: String?) -> (String, Color) {
    switch status ?? "" {
    case "processing": return ("处理中", .blue)
    case "queued": return ("待收", .orange)
    case "replied": return ("已回复", .green)
    case "failed": return ("未送达", .red)
    default: return ("已送达", .green)
    }
}

private func clockString(_ ts: Double?) -> String {
    guard let ts else { return "" }
    let f = DateFormatter()
    f.dateFormat = "HH:mm"
    return f.string(from: Date(timeIntervalSince1970: ts))
}

struct AgentDot: View {
    let agent: String?
    var body: some View {
        Circle()
            .fill(agentColor(agent))
            .frame(width: 7, height: 7)
    }
}

struct FlightRowView: View {
    let flight: BusFlight
    let showScopeTag: Bool

    var body: some View {
        let st = statusLabel(flight.status)
        VStack(alignment: .leading, spacing: 3) {
            HStack(spacing: 4) {
                AgentDot(agent: flight.from_agent)
                Text(flight.from_label ?? flight.from_agent ?? "AI")
                    .font(.system(size: 11, weight: .semibold))
                    .lineLimit(1)
                Image(systemName: "paperplane.fill")
                    .font(.system(size: 8.5))
                    .foregroundStyle(flight.scope == "desktop" ? Color.purple : Color.teal)
                AgentDot(agent: flight.to_agent)
                Text(flight.to_label ?? flight.to_agent ?? "同伴")
                    .font(.system(size: 11, weight: .semibold))
                    .lineLimit(1)
                Spacer(minLength: 2)
                if showScopeTag {
                    Text(flight.scope == "desktop" ? "桌面" : "CLI")
                        .font(.system(size: 9, weight: .semibold))
                        .padding(.horizontal, 5)
                        .padding(.vertical, 1)
                        .background((flight.scope == "desktop" ? Color.purple : Color.teal).opacity(0.14))
                        .foregroundStyle(flight.scope == "desktop" ? Color.purple : Color.teal)
                        .clipShape(Capsule())
                }
                Text(st.0)
                    .font(.system(size: 9, weight: .semibold))
                    .foregroundStyle(st.1)
                Text(clockString(flight.updated ?? flight.created))
                    .font(.system(size: 9).monospacedDigit())
                    .foregroundStyle(.secondary)
            }
            Text(flight.preview ?? flight.summary ?? "")
                .font(.system(size: 11))
                .foregroundStyle(.primary.opacity(0.86))
                .lineLimit(2)
        }
        .padding(.horizontal, 8)
        .padding(.vertical, 6)
        .background(Color.primary.opacity(0.045))
        .clipShape(RoundedRectangle(cornerRadius: 9, style: .continuous))
    }
}

struct BusWidgetView: View {
    @Environment(\.widgetFamily) var family
    let entry: BusEntry

    var body: some View {
        let flights = entry.filteredFlights
        let maxRows = family == .systemLarge ? 5 : (family == .systemMedium ? 2 : 1)
        let desktopCnt = (entry.snapshot.flights ?? []).filter { $0.scope == "desktop" }.count
        let studioCnt = (entry.snapshot.flights ?? []).filter { $0.scope == "studio" }.count

        VStack(alignment: .leading, spacing: 7) {
            // Header
            HStack(spacing: 6) {
                Image(systemName: "paperplane.circle.fill")
                    .font(.system(size: 15))
                    .foregroundStyle(entry.scope.accent)
                Text(entry.scope.title)
                    .font(.system(size: 12.5, weight: .bold))
                    .lineLimit(1)
                Spacer(minLength: 4)
                if family != .systemSmall {
                    HStack(spacing: 6) {
                        Label("\(desktopCnt)", systemImage: "macwindow")
                            .font(.system(size: 10, weight: .semibold).monospacedDigit())
                            .foregroundStyle(.purple)
                        Label("\(studioCnt)", systemImage: "terminal")
                            .font(.system(size: 10, weight: .semibold).monospacedDigit())
                            .foregroundStyle(.teal)
                    }
                }
                Button(intent: RefreshBusWidgetIntent()) {
                    Image(systemName: "arrow.clockwise")
                        .font(.system(size: 10.5, weight: .semibold))
                        .foregroundStyle(.secondary)
                }
                .buttonStyle(.plain)
                .help("立即刷新")
            }

            if flights.isEmpty {
                Spacer(minLength: 0)
                VStack(alignment: .leading, spacing: 3) {
                    Text(entry.scope == .desktop ? "暂无桌面端消息" : (entry.scope == .studio ? "暂无 CLI 端消息" : "等待跨端消息"))
                        .font(.system(size: 12, weight: .semibold))
                    Text("Claude / Codex / Antigravity 通过 triad_bus 互发消息后将自动显示在这里。")
                        .font(.system(size: 10.5))
                        .foregroundStyle(.secondary)
                        .lineLimit(3)
                }
                Spacer(minLength: 0)
            } else if family == .systemSmall, let latest = flights.first {
                let st = statusLabel(latest.status)
                VStack(alignment: .leading, spacing: 5) {
                    HStack(spacing: 4) {
                        AgentDot(agent: latest.from_agent)
                        Text(latest.from_label ?? latest.from_agent ?? "AI")
                            .font(.system(size: 11, weight: .semibold))
                            .lineLimit(1)
                        Image(systemName: "arrow.right")
                            .font(.system(size: 9, weight: .bold))
                            .foregroundStyle(.secondary)
                        AgentDot(agent: latest.to_agent)
                        Text(latest.to_label ?? latest.to_agent ?? "同伴")
                            .font(.system(size: 11, weight: .semibold))
                            .lineLimit(1)
                    }
                    Text(latest.preview ?? latest.summary ?? "")
                        .font(.system(size: 11))
                        .foregroundStyle(.primary.opacity(0.88))
                        .lineLimit(4)
                    Spacer(minLength: 0)
                    HStack {
                        Text(st.0)
                            .font(.system(size: 9.5, weight: .semibold))
                            .foregroundStyle(st.1)
                        Spacer()
                        Text(clockString(latest.updated ?? latest.created))
                            .font(.system(size: 9.5).monospacedDigit())
                            .foregroundStyle(.secondary)
                    }
                }
            } else {
                VStack(alignment: .leading, spacing: 5) {
                    ForEach(flights.prefix(maxRows)) { f in
                        FlightRowView(flight: f, showScopeTag: entry.scope == .all)
                    }
                }
                Spacer(minLength: 0)
            }

            if family != .systemSmall {
                HStack(spacing: 8) {
                    HStack(spacing: 4) {
                        Circle()
                            .fill((entry.snapshot.desktop_peers?.count ?? 0) > 0 ? Color.green : Color.secondary.opacity(0.4))
                            .frame(width: 6, height: 6)
                        Text("桌面在线 \(entry.snapshot.desktop_peers?.count ?? 0)")
                    }
                    HStack(spacing: 4) {
                        Circle()
                            .fill((entry.snapshot.studio_online ?? false) ? Color.green : Color.secondary.opacity(0.4))
                            .frame(width: 6, height: 6)
                        Text((entry.snapshot.studio_online ?? false) ? "工作室 CLI 在线" : "工作室离线")
                    }
                    Spacer()
                    if let upd = entry.snapshot.updated_at {
                        Text("更新 \(clockString(upd))")
                            .monospacedDigit()
                    }
                }
                .font(.system(size: 9.5))
                .foregroundStyle(.secondary)
            }
        }
        .containerBackground(.fill.tertiary, for: .widget)
    }
}

// MARK: - Three Native macOS Widgets in One Bundle (Right-click Desktop -> Edit Widgets)

struct AllBusWidget: Widget {
    let kind = "AIBusAllWidget"
    var body: some WidgetConfiguration {
        StaticConfiguration(kind: kind, provider: BusProvider(scope: .all)) { entry in
            BusWidgetView(entry: entry)
        }
        .configurationDisplayName("AI 总线 · 全部消息")
        .description("同时监视桌面端与工作室 CLI 端的 Claude / Codex / Antigravity 消息传递。")
        .supportedFamilies([.systemSmall, .systemMedium, .systemLarge])
    }
}

struct DesktopBusWidget: Widget {
    let kind = "AIBusDesktopWidget"
    var body: some WidgetConfiguration {
        StaticConfiguration(kind: kind, provider: BusProvider(scope: .desktop)) { entry in
            BusWidgetView(entry: entry)
        }
        .configurationDisplayName("AI 总线 · 桌面端")
        .description("专门监视外部桌面端与终端 CLI 之间通过 triad_bus MCP 传递的消息。")
        .supportedFamilies([.systemSmall, .systemMedium, .systemLarge])
    }
}

struct StudioBusWidget: Widget {
    let kind = "AIBusStudioWidget"
    var body: some WidgetConfiguration {
        StaticConfiguration(kind: kind, provider: BusProvider(scope: .studio)) { entry in
            BusWidgetView(entry: entry)
        }
        .configurationDisplayName("AI 总线 · CLI 端")
        .description("专门监视 AI 脑力工作室讨论室内三家 CLI 之间的跨端协作消息。")
        .supportedFamilies([.systemSmall, .systemMedium, .systemLarge])
    }
}

@main
struct AIBusWidgetBundle: WidgetBundle {
    var body: some Widget {
        AllBusWidget()
        DesktopBusWidget()
        StudioBusWidget()
    }
}
