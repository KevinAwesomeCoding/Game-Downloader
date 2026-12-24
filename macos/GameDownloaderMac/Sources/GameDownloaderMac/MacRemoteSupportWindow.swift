import AppKit
import CoreGraphics
import ScreenCaptureKit
import SwiftUI

struct MacRemoteSupportWindow: View {
    @ObservedObject var model: AppModel
    @ObservedObject private var controller: MacRemoteSupportController
    @State private var selectedMode: MacSupportMode = .assistance
    @State private var selectedTargetID = MacSupportTarget.thisMac.id
    @State private var allowScreen = true
    @State private var allowDiagnostics = true
    @State private var allowShell = true
    @State private var allowInput = true
    @State private var permissionPreflightRequest: MacSupportPreflightRequest?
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
        if selectedMode == .assistance {
            return MacSupportGrants(screen: true, diagnostics: true, shell: true, input: true)
        }
        return MacSupportGrants(screen: allowScreen, diagnostics: allowDiagnostics, shell: allowShell, input: allowInput)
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
        .sheet(item: $permissionPreflightRequest) { request in
            MacPermissionPreflightSheet(
                grants: request.grants,
                requiredPermissions: request.missingPermissions,
                continueToPairing: { grants in
                    permissionPreflightRequest = nil
                    controller.start(mode: selectedMode, target: selectedTarget, grants: grants)
                },
                cancel: { permissionPreflightRequest = nil }
            )
            .frame(minWidth: 520, minHeight: 570)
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
            if waiting && controller.activeMode == .diagnostics {
                let requested = controller.pendingPairing?["requested_capabilities"] as? [String: Any] ?? [:]
                allowScreen = requested["screen"] as? Bool ?? controller.grants.screen
                allowDiagnostics = requested["commands"] as? Bool ?? controller.grants.diagnostics
                allowShell = requested["repair"] as? Bool ?? controller.grants.shell
                allowInput = requested["control"] as? Bool ?? controller.grants.input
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
            Text(selectedMode == .assistance
                 ? "Starting assistance allows an authenticated supporter to view the screen, run shell commands, and control this Mac without further prompts."
                 : "Choose diagnostics-only support. You will share a one-time code and approve each report separately.")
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
                GroupBox("Access granted when you start") {
                    VStack(alignment: .leading, spacing: 8) {
                        Text("Window and screen capture, diagnostics, shell commands, app control, mouse and keyboard.")
                        Text("Access continues until you pause or disconnect. macOS Screen Recording and Accessibility permissions may be required; commands run with this app's user permissions.")
                            .font(.caption).foregroundStyle(.secondary)
                    }.frame(maxWidth: .infinity, alignment: .leading)
                }
            }

            Text("Keep this window open during the session. Pause blocks remote actions; Disconnect revokes the device credential. Never approve passwords or protected macOS security prompts for the supporter.")
                .font(.caption).foregroundStyle(.secondary)

            Button {
                beginSession()
            } label: {
                Label("Start session", systemImage: "point.3.connected.trianglepath.dotted")
                    .frame(maxWidth: .infinity)
            }
            .buttonStyle(.borderedProminent)
        }
    }

    private func beginSession() {
        controller.start(mode: selectedMode, target: selectedTarget, grants: selectedGrants)
    }

    private var activePanel: some View {
        VStack(alignment: .leading, spacing: 14) {
            if controller.activeMode == .assistance && !controller.isConnected && controller.pendingPairing == nil {
                GroupBox("Waiting room") {
                    VStack(alignment: .leading, spacing: 6) {
                        Label("Request is visible to the authenticated support MCP", systemImage: "person.2.wave.2")
                            .font(.callout.weight(.semibold))
                        Text("Your computer and selected target are listed for five minutes. An authenticated supporter can connect with the access granted when you started.")
                            .font(.caption).foregroundStyle(.secondary)
                    }.frame(maxWidth: .infinity, alignment: .leading)
                }
            }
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
                permissionRow("App, mouse and keyboard control", enabled: controller.grants.input)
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
                        Text("\(pairing["supporter_name"] as? String ?? "A supporter") is requesting \(pairing["session_mode"] as? String == "assistance" ? "remote assistance" : "diagnostics access") for \(pairing["game_name"] as? String ?? selectedTarget.name) on \(pairing["device_label"] as? String ?? "this Mac").")
                        if let person = pairing["person_name"] as? String, !person.isEmpty {
                            Text("Device owner label: \(person)").font(.caption).foregroundStyle(.secondary)
                        }
                        Button("Review identity and permissions…") { showPairingConsent = true }
                            .buttonStyle(.borderedProminent)
                    }.frame(maxWidth: .infinity, alignment: .leading)
                }
            }

            if let command = controller.pendingCommand,
               let task = command["task"] as? [String: Any],
               let shell = task["command"] as? String {
                GroupBox("Review this exact shell command") {
                    VStack(alignment: .leading, spacing: 10) {
                        Text(shell).font(.system(.caption, design: .monospaced)).textSelection(.enabled)
                            .frame(maxWidth: .infinity, alignment: .leading)
                        HStack {
                            Button("Decline command", role: .destructive) { controller.declinePendingCommand() }
                            Spacer()
                            Button("Run this command once") { controller.approvePendingCommand() }
                                .buttonStyle(.borderedProminent)
                        }
                    }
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

            GroupBox {
                if controller.activityLog.isEmpty {
                    Text("Activity will appear here during the session.")
                        .font(.caption).foregroundStyle(.secondary)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .padding(.vertical, 6)
                } else {
                    ScrollView {
                        LazyVStack(alignment: .leading, spacing: 2) {
                            ForEach(Array(controller.activityLog.reversed())) { entry in
                                DisclosureGroup {
                                    Text(entry.details)
                                        .font(.caption.monospaced())
                                        .textSelection(.enabled)
                                        .fixedSize(horizontal: false, vertical: true)
                                        .frame(maxWidth: .infinity, alignment: .leading)
                                        .padding(.leading, 6)
                                        .padding(.vertical, 4)
                                } label: {
                                    HStack(spacing: 10) {
                                        Text(entry.timestamp.formatted(date: .omitted, time: .shortened))
                                            .monospacedDigit()
                                            .foregroundStyle(.secondary)
                                            .frame(width: 82, alignment: .leading)
                                        Text(entry.title)
                                            .lineLimit(1)
                                            .truncationMode(.middle)
                                    }
                                    .font(.caption)
                                    .contentShape(Rectangle())
                                }
                                .padding(.vertical, 1)
                            }
                        }
                        .frame(maxWidth: .infinity, alignment: .leading)
                    }
                }
            } label: {
                HStack {
                    Text("Activity").font(.headline)
                    Spacer()
                    Text("LIVE · session only · newest first · select an entry for details")
                        .font(.caption2).foregroundStyle(.secondary)
                }
            }
            .frame(height: 250)
        }
    }

    private func permissionRow(_ label: String, enabled: Bool) -> some View {
        Label(label, systemImage: enabled ? "checkmark.circle.fill" : "minus.circle")
            .font(.caption).foregroundStyle(enabled ? .primary : .secondary)
    }

}

private struct MacSupportPreflightRequest: Identifiable {
    let id = UUID()
    let grants: MacSupportGrants
    let missingPermissions: [MacSupportSystemPermission]
}

private struct MacPermissionPreflightSheet: View {
    let grants: MacSupportGrants
    let requiredPermissions: [MacSupportSystemPermission]
    let continueToPairing: (MacSupportGrants) -> Void
    let cancel: () -> Void
    @State private var permissions = MacSupportSystemPermissions(screenCapture: false, accessibility: AXIsProcessTrusted())
    @State private var codeIdentity = MacSupportCodeIdentity.current
    @State private var screenCaptureCheck: String?
    @State private var isCheckingScreenCapture = false

    private var missing: [MacSupportSystemPermission] {
        permissions.missing(for: .assistance, grants: grants)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            Label("Check macOS permissions", systemImage: "hand.raised.square.fill")
                .font(.title2.bold())
            Text("The capabilities you selected need separate macOS permission. Game Installer cannot enable these permissions for you. You can open the relevant setting, return here, and check again before pairing.")
                .foregroundStyle(.secondary)
            Text("Current app: \(Bundle.main.object(forInfoDictionaryKey: "CFBundleDisplayName") as? String ?? "Game Installer") · \(Bundle.main.bundleIdentifier ?? "unknown bundle ID")")
                .font(.caption.monospaced())
                .textSelection(.enabled)
            Text("Process ID: \(ProcessInfo.processInfo.processIdentifier)")
                .font(.caption.monospaced()).foregroundStyle(.secondary)
            Text("Signing identity: \(codeIdentity.signingIdentifier) · \(codeIdentity.summary)")
                .font(.caption.monospaced()).textSelection(.enabled)
            Text("Enable the entry for this running app. A hidden .previous preview entry belongs to an older build. If this app is missing from the list, use Add in System Settings and choose the app bundle below.")
                .font(.caption).foregroundStyle(.secondary)
            Text(Bundle.main.bundleURL.path)
                .font(.caption.monospaced()).textSelection(.enabled)

            GroupBox("Required macOS permissions") {
                VStack(alignment: .leading, spacing: 12) {
                    ForEach(requiredPermissions) { permission in
                        permissionRow(permission, enabled: isEnabled(permission), description: description(permission))
                    }
                }.frame(maxWidth: .infinity, alignment: .leading)
            }

            if requiredPermissions.contains(.screenCapture) {
                Text("After enabling Screen Recording, macOS may require you to quit and reopen Game Installer before it takes effect.")
                    .font(.caption).foregroundStyle(.secondary)

                GroupBox("Screen Recording diagnostic") {
                    VStack(alignment: .leading, spacing: 8) {
                        Text("Checks the permission result, lists visible windows, and attempts one in-memory screenshot. The image is not saved or sent.")
                            .font(.caption).foregroundStyle(.secondary)
                        Button {
                            Task { await checkScreenCapture() }
                        } label: {
                            if isCheckingScreenCapture {
                                ProgressView().controlSize(.small)
                            } else {
                                Text("Check ScreenCaptureKit")
                            }
                        }
                        .disabled(isCheckingScreenCapture)
                        if let screenCaptureCheck {
                            Text(screenCaptureCheck)
                                .font(.caption.monospaced())
                                .textSelection(.enabled)
                        }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                }
            }

            Spacer(minLength: 0)
            HStack {
                Button("Cancel") { cancel() }
                    .keyboardShortcut(.cancelAction)
                Button("Check again") { Task { await refreshPermissions() } }
                Spacer()
                Button(missing.isEmpty ? "Continue to pairing" : "Continue without missing access") {
                    continueToPairing(missing.isEmpty ? grants : permissions.grantsAvailable(grants))
                }
                .buttonStyle(.borderedProminent)
            }
        }
        .padding(24)
        .task { await refreshPermissions() }
    }

    private func permissionRow(_ permission: MacSupportSystemPermission, enabled: Bool, description: String) -> some View {
        HStack(alignment: .top) {
            Image(systemName: enabled ? "checkmark.circle.fill" : "exclamationmark.circle.fill")
                .foregroundStyle(enabled ? .green : .orange)
            VStack(alignment: .leading, spacing: 3) {
                Text(permission.title).fontWeight(.semibold)
                Text(description).font(.caption).foregroundStyle(.secondary)
            }
            Spacer()
            if enabled {
                Text("Enabled").font(.caption).foregroundStyle(.secondary)
            } else {
                Button("Open Settings") { NSWorkspace.shared.open(permission.settingsURL) }
                    .buttonStyle(.bordered)
            }
        }
    }

    private func isEnabled(_ permission: MacSupportSystemPermission) -> Bool {
        switch permission {
        case .screenCapture: permissions.screenCapture
        case .accessibility: permissions.accessibility
        }
    }

    private func description(_ permission: MacSupportSystemPermission) -> String {
        switch permission {
        case .screenCapture: "Needed to list windows and capture screenshots."
        case .accessibility: "Needed to inspect and control accessible app controls in the background. Global mouse and keyboard events can need separate Device Control access."
        }
    }

    @MainActor
    private func checkScreenCapture() async {
        isCheckingScreenCapture = true
        defer { isCheckingScreenCapture = false }

        let preflight = CGPreflightScreenCaptureAccess()
        permissions = await MacSupportSystemPermissions.current(checkScreenCapture: true)
        do {
            let content = try await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: true)
            guard let display = content.displays.first else {
                screenCaptureCheck = "CGPreflightScreenCaptureAccess: \(preflight ? "allowed" : "denied") · ScreenCaptureKit listed \(content.windows.count) windows but no display to capture."
                return
            }
            let filter = SCContentFilter(display: display, excludingWindows: [])
            let configuration = SCStreamConfiguration()
            configuration.width = min(display.width, 640)
            configuration.height = max(1, Int(Double(display.height) * Double(configuration.width) / Double(max(1, display.width))))
            let image = try await SCScreenshotManager.captureImage(contentFilter: filter, configuration: configuration)
            screenCaptureCheck = "CGPreflightScreenCaptureAccess: \(preflight ? "allowed" : "denied") · ScreenCaptureKit listed \(content.windows.count) windows, \(content.displays.count) displays, and captured a local \(image.width)×\(image.height) test frame."
        } catch {
            let detail = error as NSError
            screenCaptureCheck = "CGPreflightScreenCaptureAccess: \(preflight ? "allowed" : "denied") · ScreenCaptureKit capture check failed (\(detail.domain) \(detail.code)): \(detail.localizedDescription)"
        }
    }

    @MainActor
    private func refreshPermissions() async {
        permissions = await MacSupportSystemPermissions.current(checkScreenCapture: requiredPermissions.contains(.screenCapture))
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
                Text("Select exactly which capabilities to grant. Requests within the selected capabilities run without additional prompts until you pause or disconnect.")
                    .font(.callout).foregroundStyle(.secondary)
                Toggle("Window list and screen capture", isOn: $screen)
                Toggle("Fixed read-only diagnostics", isOn: $diagnostics)
                Toggle("Shell commands as my Mac user", isOn: $shell)
                Toggle("Mouse and keyboard control", isOn: $input)
                Text("Shell commands can read or change files your account can access and run automatically when requested during this session. They do not receive administrator elevation. Never approve password or secure macOS prompts remotely.")
                    .font(.caption).foregroundStyle(.orange)
                if screen { Text("Screen Recording permission is required and can be revoked in System Settings at any time.").font(.caption).foregroundStyle(.secondary) }
                if input { Text("Accessibility enables background app control. Global mouse and keyboard events can additionally require Device Control access.").font(.caption).foregroundStyle(.secondary) }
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
