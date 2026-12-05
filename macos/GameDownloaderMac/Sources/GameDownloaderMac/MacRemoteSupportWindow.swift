import AppKit
import SwiftUI

struct MacRemoteSupportWindow: View {
    @ObservedObject var model: AppModel
    @ObservedObject private var controller: MacRemoteSupportController
    @State private var selectedMode: MacSupportMode = .assistance
    @State private var selectedTargetID = MacSupportTarget.thisMac.id
    @State private var allowScreen = false
    @State private var allowDiagnostics = false
    @State private var allowShell = false
    @State private var allowInput = false
    @State private var showPairingConsent = false
    @State private var showReportConsent = false

    init(model: AppModel) {
        self.model = model
        self._controller = ObservedObject(wrappedValue: model.remoteSupport)
    }

    private var targets: [MacSupportTarget] {
        [.thisMac] + model.ownedInstallations.map {
            MacSupportTarget(id: $0.game.id, name: $0.game.name, installFolder: $0.folderURL.path)
        }
    }

    private var selectedTarget: MacSupportTarget {
        targets.first(where: { $0.id == selectedTargetID }) ?? .thisMac
    }

    private var selectedGrants: MacSupportGrants {
        MacSupportGrants(screen: allowScreen, diagnostics: allowDiagnostics, shell: allowShell, input: allowInput)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 18) {
            HStack(spacing: 12) {
                Image(systemName: "lock.shield.fill").font(.title2).foregroundStyle(.teal)
                VStack(alignment: .leading, spacing: 2) {
                    Text("Mac Remote Assistance").font(.title2.bold())
                    Text("Owner-controlled support session").font(.callout).foregroundStyle(.secondary)
                }
                Spacer()
                if controller.isConnected {
                    Label(controller.isPaused ? "Paused" : "Connected", systemImage: controller.isPaused ? "pause.circle.fill" : "checkmark.circle.fill")
                        .font(.callout.weight(.semibold))
                        .foregroundStyle(controller.isPaused ? .orange : .green)
                }
            }
            Divider()

            if !controller.isRunning {
                startPanel
            } else {
                activePanel
            }

            if let warning = controller.accessWarning {
                Label(warning, systemImage: "exclamationmark.triangle.fill")
                    .font(.callout).foregroundStyle(.orange).textSelection(.enabled)
            }
            Text(controller.status)
                .font(.callout).foregroundStyle(.secondary).textSelection(.enabled)
                .frame(maxWidth: .infinity, alignment: .leading)
            Spacer(minLength: 0)
        }
        .padding(24)
        .frame(minWidth: 560, minHeight: 560)
        .sheet(isPresented: $showPairingConsent) {
            MacPairingConsentSheet(
                supporter: controller.pendingPairing?["supporter_name"] as? String ?? "Your supporter",
                target: controller.pendingPairing?["game_name"] as? String ?? selectedTarget.name,
                mode: controller.activeMode,
                requested: selectedGrants,
                approve: { grants in controller.approvePairing(grants); showPairingConsent = false },
                decline: { controller.declinePairing(); showPairingConsent = false }
            )
            .frame(minWidth: 480, minHeight: 520)
        }
        .sheet(isPresented: $showReportConsent) {
            MacDiagnosticsConsentSheet(
                target: selectedTarget.name,
                includeLogs: controller.includeLogsForPendingReport,
                approve: { includeLogs in controller.approveDiagnostics(includeLogs: includeLogs); showReportConsent = false },
                decline: { controller.rejectDiagnostics(); showReportConsent = false }
            )
            .frame(minWidth: 460, minHeight: 420)
        }
        .onChange(of: controller.pendingPairing != nil) { _, waiting in
            if waiting {
                allowScreen = selectedGrants.screen
                allowDiagnostics = selectedGrants.diagnostics
                allowShell = selectedGrants.shell
                allowInput = selectedGrants.input
                showPairingConsent = true
            }
        }
        .onChange(of: controller.pendingDiagnostics != nil) { _, waiting in
            if waiting { showReportConsent = true }
        }
        .onDisappear {
            if controller.isRunning { controller.disconnect() }
        }
    }

    private var startPanel: some View {
        VStack(alignment: .leading, spacing: 16) {
            Text("Choose the connection type and permissions before sharing a one-time code.")
                .font(.callout).foregroundStyle(.secondary)
            Picker("Session type", selection: $selectedMode) {
                ForEach(MacSupportMode.allCases) { mode in Text(mode.label).tag(mode) }
            }
            .pickerStyle(.segmented)

            Picker("Computer or game", selection: $selectedTargetID) {
                ForEach(targets) { target in Text(target.name).tag(target.id) }
            }
            .disabled(controller.isRunning)

            TextField("Relay URL", text: $controller.relayURL)
                .textFieldStyle(.roundedBorder)
                .disabled(controller.isRunning)

            if selectedMode == .diagnostics {
                GroupBox("Diagnostics-only access") {
                    VStack(alignment: .leading, spacing: 8) {
                        Label("The supporter can request a report for the selected game.", systemImage: "doc.text.magnifyingglass")
                        Text("You approve every report. Logs are a separate opt-in for each report. No screen, command, mouse, or keyboard access is included.")
                            .font(.caption).foregroundStyle(.secondary)
                    }.frame(maxWidth: .infinity, alignment: .leading)
                }
            } else {
                GroupBox("Permissions to request") {
                    VStack(alignment: .leading, spacing: 8) {
                        Toggle("Window list and screen capture", isOn: $allowScreen)
                        Toggle("Fixed read-only diagnostics", isOn: $allowDiagnostics)
                        Toggle("Run shell commands as my Mac user", isOn: $allowShell)
                        Toggle("Mouse and keyboard control", isOn: $allowInput)
                        Text("Each capability is separately granted at pairing. Commands run without administrator elevation. macOS Screen Recording and Accessibility permissions may also be required.")
                            .font(.caption).foregroundStyle(.secondary)
                    }.frame(maxWidth: .infinity, alignment: .leading)
                }
            }

            Text("Keep this window open during the session. Pause blocks remote actions; Disconnect revokes the device credential. Never approve passwords or protected macOS security prompts for the supporter.")
                .font(.caption).foregroundStyle(.secondary)

            Button {
                controller.start(mode: selectedMode, target: selectedTarget, grants: selectedGrants)
            } label: {
                Label("Start session", systemImage: "point.3.connected.trianglepath.dotted")
                    .frame(maxWidth: .infinity)
            }
            .buttonStyle(.borderedProminent)
        }
    }

    private var activePanel: some View {
        VStack(alignment: .leading, spacing: 14) {
            if let code = controller.pairingCode {
                GroupBox("One-time pairing code") {
                    VStack(alignment: .leading, spacing: 8) {
                        Text(code).font(.system(.title3, design: .monospaced).weight(.bold)).textSelection(.enabled)
                        Text("Expires in five minutes. Share this code only with the person you intend to support.")
                            .font(.caption).foregroundStyle(.secondary)
                    }.frame(maxWidth: .infinity, alignment: .leading)
                }
            }

            if let supporter = controller.supporterName {
                GroupBox("Connected supporter") {
                    VStack(alignment: .leading, spacing: 8) {
                        Label(supporter, systemImage: "person.crop.circle.badge.checkmark").font(.headline)
                        Text(controller.activeMode == .diagnostics ? "Diagnostics-only session · every report requires your approval" : "Remote assistance · granted capabilities are active until paused or disconnected")
                            .font(.caption).foregroundStyle(.secondary)
                        if controller.activeMode == .assistance {
                            VStack(alignment: .leading, spacing: 4) {
                                permissionRow("Window list and screen capture", enabled: controller.grants.screen)
                                permissionRow("Fixed read-only diagnostics", enabled: controller.grants.diagnostics)
                                permissionRow("Shell commands as this Mac user", enabled: controller.grants.shell)
                                permissionRow("Mouse and keyboard", enabled: controller.grants.input)
                            }
                            if !controller.isPaused && controller.grants.input {
                                Label("Interactive control is active", systemImage: "cursorarrow.motionlines")
                                    .font(.caption.weight(.semibold)).foregroundStyle(.orange)
                            }
                        }
                        if let action = controller.lastAction {
                            Text("Last action: \(action)").font(.caption).foregroundStyle(.secondary)
                        }
                    }.frame(maxWidth: .infinity, alignment: .leading)
                }
            }

            if let pairing = controller.pendingPairing {
                GroupBox("Pairing request") {
                    VStack(alignment: .leading, spacing: 8) {
                        Text("\(pairing["supporter_name"] as? String ?? "A supporter") is requesting \(pairing["session_mode"] as? String == "assistance" ? "remote assistance" : "diagnostics access") for \(pairing["game_name"] as? String ?? selectedTarget.name).")
                        Button("Review identity and permissions…") { showPairingConsent = true }
                            .buttonStyle(.borderedProminent)
                    }.frame(maxWidth: .infinity, alignment: .leading)
                }
            }

            if let report = controller.pendingDiagnostics {
                GroupBox("Report request") {
                    VStack(alignment: .leading, spacing: 8) {
                        Text("\(controller.supporterName ?? "Your supporter") requests a report for \(report["game_name"] as? String ?? selectedTarget.name). No report is sent until you approve it.")
                        Button("Review report and log options…") { showReportConsent = true }
                            .buttonStyle(.borderedProminent)
                    }.frame(maxWidth: .infinity, alignment: .leading)
                }
            }

            if let pending = controller.pendingAction, let task = pending["task"] as? [String: Any] {
                GroupBox("Approve one remote action") {
                    VStack(alignment: .leading, spacing: 8) {
                        Text(actionSummary(task)).font(.headline)
                        if let command = task["command"] as? String {
                            Text(command).font(.system(.caption, design: .monospaced))
                                .textSelection(.enabled).padding(8)
                                .frame(maxWidth: .infinity, alignment: .leading)
                                .background(.black.opacity(0.22), in: RoundedRectangle(cornerRadius: 6))
                            Text("This exact command runs as your macOS user and can change files that account can access. It has no administrator elevation.")
                                .font(.caption).foregroundStyle(.orange)
                        }
                        HStack {
                            Button("Decline action", role: .cancel) { controller.rejectPendingAction() }
                            Spacer()
                            Button("Approve this action") { controller.approvePendingAction() }
                                .buttonStyle(.borderedProminent)
                        }
                    }.frame(maxWidth: .infinity, alignment: .leading)
                }
            }

            HStack {
                if controller.isConnected && controller.activeMode == .assistance {
                    if controller.isPaused {
                        Button("Resume access") { controller.togglePause() }
                            .buttonStyle(.bordered).tint(.teal)
                    } else {
                        Button("Pause access") { controller.togglePause() }
                            .buttonStyle(.borderedProminent).tint(.orange)
                    }
                }
                Spacer()
                Button(controller.isConnected ? "Disconnect" : "Cancel session", role: .destructive) {
                    controller.disconnect()
                }
                .buttonStyle(.bordered)
            }
        }
    }

    private func permissionRow(_ label: String, enabled: Bool) -> some View {
        Label(label, systemImage: enabled ? "checkmark.circle.fill" : "minus.circle")
            .font(.caption).foregroundStyle(enabled ? .primary : .secondary)
    }

    private func actionSummary(_ task: [String: Any]) -> String {
        switch task["type"] as? String {
        case "windows": "List visible windows"
        case "screenshot": "Capture a screenshot"
        case "diagnostic": "Run fixed diagnostic: \(task["operation"] as? String ?? "unknown")"
        case "command": "Run a shell command"
        case "input": "Send mouse or keyboard input (\(task["action"] as? String ?? "unknown"))"
        default: "Run requested remote action"
        }
    }
}

private struct MacPairingConsentSheet: View {
    let supporter: String
    let target: String
    let mode: MacSupportMode
    let requested: MacSupportGrants
    let approve: (MacSupportGrants) -> Void
    let decline: () -> Void
    @Environment(\.dismiss) private var dismiss
    @State private var screen: Bool
    @State private var diagnostics: Bool
    @State private var shell: Bool
    @State private var input: Bool

    init(supporter: String, target: String, mode: MacSupportMode, requested: MacSupportGrants,
         approve: @escaping (MacSupportGrants) -> Void, decline: @escaping () -> Void) {
        self.supporter = supporter; self.target = target; self.mode = mode; self.requested = requested
        self.approve = approve; self.decline = decline
        _screen = State(initialValue: requested.screen)
        _diagnostics = State(initialValue: requested.diagnostics)
        _shell = State(initialValue: requested.shell)
        _input = State(initialValue: requested.input)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            Label("Review pairing request", systemImage: "person.crop.circle.badge.questionmark").font(.title2.bold())
            Text("\(supporter) is requesting \(mode == .assistance ? "remote assistance" : "diagnostics-only access") for \(target).")
            if mode == .assistance {
                Text("Select exactly which capabilities to grant. They remain available until you pause or disconnect.")
                    .font(.callout).foregroundStyle(.secondary)
                Toggle("Window list and screen capture", isOn: $screen)
                Toggle("Fixed read-only diagnostics", isOn: $diagnostics)
                Toggle("Shell commands as my Mac user", isOn: $shell)
                Toggle("Mouse and keyboard control", isOn: $input)
                Text("Shell commands can read or change files your account can access. They do not receive administrator elevation. Never approve password or secure macOS prompts remotely.")
                    .font(.caption).foregroundStyle(.orange)
                if screen { Text("Screen Recording permission is required and can be revoked in System Settings at any time.").font(.caption).foregroundStyle(.secondary) }
                if input { Text("Accessibility permission is required for mouse and keyboard input.").font(.caption).foregroundStyle(.secondary) }
            } else {
                Text("The supporter can request diagnostics reports. You will approve every report separately, with logs unchecked unless you opt in.")
                    .font(.callout).foregroundStyle(.secondary)
            }
            Spacer(minLength: 0)
            HStack {
                Button("Decline", role: .cancel) { decline(); dismiss() }
                Spacer()
                Button(mode == .assistance ? "Allow selected access" : "Allow diagnostics pairing") {
                    approve(MacSupportGrants(screen: screen, diagnostics: diagnostics, shell: shell, input: input))
                    dismiss()
                }.buttonStyle(.borderedProminent)
            }
        }
        .padding(24)
    }
}

private struct MacDiagnosticsConsentSheet: View {
    let target: String
    let includeLogs: Bool
    let approve: (Bool) -> Void
    let decline: () -> Void
    @Environment(\.dismiss) private var dismiss
    @State private var logs = false

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            Label("Review diagnostics report", systemImage: "doc.text.magnifyingglass").font(.title2.bold())
            Text("The report contains macOS version, processor architecture, memory, selected game folder status, and matching crash-report file names and metadata. Crash contents are not sent.")
                .font(.callout).foregroundStyle(.secondary)
            Toggle("Include the latest Game Installer / Highball launch log", isOn: $logs)
            Text("Logs are optional and may include details about the last game launch. They are limited to the most recent 48 KiB and are shared only if you approve this report.")
                .font(.caption).foregroundStyle(.secondary)
            Spacer(minLength: 0)
            HStack {
                Button("Decline report", role: .cancel) { decline(); dismiss() }
                Spacer()
                Button("Approve and share") { approve(logs); dismiss() }.buttonStyle(.borderedProminent)
            }
        }
        .padding(24)
        .onAppear { logs = false }
    }
}
