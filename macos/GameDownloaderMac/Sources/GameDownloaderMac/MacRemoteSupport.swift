import AppKit
import ApplicationServices
import Combine
import CoreGraphics
import Darwin
import Foundation
import ScreenCaptureKit
import Security

struct MacSupportTarget: Identifiable, Hashable {
    let id: String
    let name: String
    let installFolder: String?

    static let thisMac = MacSupportTarget(id: "mac-general", name: "This Mac (general assistance)", installFolder: nil)
}

enum MacSupportMode: String, CaseIterable, Identifiable {
    case diagnostics
    case assistance
    var id: String { rawValue }
    var label: String { self == .diagnostics ? "Diagnostics only" : "Remote assistance" }
}

struct MacSupportGrants: Equatable {
    var screen = false
    var diagnostics = false
    var shell = false
    var input = false

    var allowsWindowListing: Bool { screen }

    func allows(_ task: [String: Any]) -> Bool {
        switch task["type"] as? String {
        case "windows", "screenshot": return screen
        case "diagnostic":
            guard diagnostics, let operation = task["operation"] as? String else { return false }
            return operation == "visible_windows" ? screen : ["system_summary", "running_processes"].contains(operation)
        case "command": return shell
        case "input", "accessibility": return input
        default: return false
        }
    }

    var relayValue: [String: Bool] {
        ["screen": screen, "commands": diagnostics, "repair": shell, "control": input]
    }

    static let none = MacSupportGrants()
}

struct MacSupportCodeIdentity: Equatable {
    let signingIdentifier: String
    let teamIdentifier: String?
    let codeDirectoryHash: String?

    var summary: String {
        let signer = teamIdentifier.map { "Team ID \($0)" } ?? "no Team ID (ad-hoc or local signature)"
        let hash = codeDirectoryHash.map { "CDHash \($0)" } ?? "CDHash unavailable"
        return "\(signer) · \(hash)"
    }

    static var current: Self {
        let fallback = Self(signingIdentifier: Bundle.main.bundleIdentifier ?? "unknown",
                            teamIdentifier: nil, codeDirectoryHash: nil)
        var staticCode: SecStaticCode?
        guard SecStaticCodeCreateWithPath(Bundle.main.bundleURL as CFURL, SecCSFlags(), &staticCode) == errSecSuccess,
              let staticCode else { return fallback }
        var rawInformation: CFDictionary?
        guard SecCodeCopySigningInformation(staticCode, SecCSFlags(rawValue: kSecCSSigningInformation), &rawInformation) == errSecSuccess,
              let information = rawInformation as? [String: Any] else { return fallback }

        let signingIdentifier = information[kSecCodeInfoIdentifier as String] as? String
            ?? fallback.signingIdentifier
        let teamIdentifier = information[kSecCodeInfoTeamIdentifier as String] as? String
        let hashData = information[kSecCodeInfoUnique as String] as? Data
        let hash = hashData?.map { String(format: "%02x", $0) }.joined()
        return Self(signingIdentifier: signingIdentifier, teamIdentifier: teamIdentifier,
                    codeDirectoryHash: hash)
    }
}

enum MacSupportSystemPermission: String, CaseIterable, Identifiable, Equatable {
    case screenCapture
    case accessibility

    var id: String { rawValue }

    var title: String {
        switch self {
        case .screenCapture: "Screen Recording"
        case .accessibility: "Accessibility"
        }
    }

    var settingsURL: URL {
        let pane = self == .screenCapture ? "Privacy_ScreenCapture" : "Privacy_Accessibility"
        return URL(string: "x-apple.systempreferences:com.apple.preference.security?\(pane)")!
    }

    func requestFromCurrentApp() {
        switch self {
        case .screenCapture:
            _ = CGRequestScreenCaptureAccess()
        case .accessibility:
            // Ask for Accessibility trust directly. App-scoped AX actions do
            // not need global event posting, so don't prompt for extra access.
            let options = [kAXTrustedCheckOptionPrompt.takeUnretainedValue() as String: true] as CFDictionary
            _ = AXIsProcessTrustedWithOptions(options)
        }
    }
}

struct MacSupportSystemPermissions: Equatable {
    var screenCapture: Bool
    var accessibility: Bool

    static func current(checkScreenCapture: Bool) async -> Self {
        let screenCapture = checkScreenCapture ? await canCaptureScreenFrame() : false
        return Self(screenCapture: screenCapture, accessibility: AXIsProcessTrusted())
    }

    static func canCaptureScreenFrame() async -> Bool {
        do {
            let content = try await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: true)
            guard let display = content.displays.first else { return false }
            let filter = SCContentFilter(display: display, excludingWindows: [])
            let configuration = SCStreamConfiguration()
            configuration.width = min(display.width, 64)
            configuration.height = max(1, Int(Double(display.height) * Double(configuration.width) / Double(max(1, display.width))))
            // Validate the same API used for remote screenshots. This single frame stays in memory.
            _ = try await SCScreenshotManager.captureImage(contentFilter: filter, configuration: configuration)
            return true
        } catch {
            return false
        }
    }

    func missing(for mode: MacSupportMode, grants: MacSupportGrants) -> [MacSupportSystemPermission] {
        guard mode == .assistance else { return [] }
        var missing: [MacSupportSystemPermission] = []
        if grants.screen && !screenCapture { missing.append(.screenCapture) }
        if grants.input && !accessibility { missing.append(.accessibility) }
        return missing
    }

    func grantsAvailable(_ grants: MacSupportGrants) -> MacSupportGrants {
        var available = grants
        if !screenCapture { available.screen = false }
        if !accessibility { available.input = false }
        return available
    }
}

struct MacRelayClient {
    let baseURL: URL

    init(_ value: String) throws {
        let trimmed = value.trimmingCharacters(in: .whitespacesAndNewlines).trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        guard let url = URL(string: trimmed), let scheme = url.scheme?.lowercased(),
              let host = url.host, !host.isEmpty,
              scheme == "https" || (scheme == "http" && ["localhost", "127.0.0.1", "::1"].contains(host)) else {
            throw MacRemoteSupportError.invalidRelay
        }
        baseURL = url
    }

    func post(_ path: String, _ payload: [String: Any]) async throws -> [String: Any] {
        var request = URLRequest(url: baseURL.appending(path: path))
        request.httpMethod = "POST"
        request.timeoutInterval = 20
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.setValue("no-store", forHTTPHeaderField: "Cache-Control")
        request.setValue("GameInstaller-MacRemoteSupport/1.0", forHTTPHeaderField: "User-Agent")
        request.httpBody = try JSONSerialization.data(withJSONObject: payload)
        let (data, response) = try await URLSession.shared.data(for: request)
        guard let http = response as? HTTPURLResponse else { throw MacRemoteSupportError.badResponse }
        if http.statusCode == 202 { return [:] }
        guard let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else {
            if (200..<300).contains(http.statusCode) { return [:] }
            throw MacRemoteSupportError.http(http.statusCode, "Relay request failed")
        }
        guard (200..<300).contains(http.statusCode) else {
            throw MacRemoteSupportError.http(http.statusCode, (object["error"] as? String) ?? "Relay request failed")
        }
        return object
    }

    func postRetry(_ path: String, _ payload: [String: Any], attempts: Int = 4) async throws -> [String: Any] {
        var delay: UInt64 = 500_000_000
        for attempt in 0..<max(1, attempts) {
            do { return try await post(path, payload) }
            catch MacRemoteSupportError.http(let status, _) where status < 500 && status != 429 { throw MacRemoteSupportError.http(status, "Relay rejected the request") }
            catch {
                guard attempt + 1 < max(1, attempts) else { throw error }
                try? await Task.sleep(nanoseconds: delay)
                delay = min(delay * 2, 4_000_000_000)
            }
        }
        throw MacRemoteSupportError.badResponse
    }
}

enum MacRemoteSupportError: LocalizedError {
    case invalidRelay
    case badResponse
    case http(Int, String)
    case permission(String)
    case malformed(String)

    var errorDescription: String? {
        switch self {
        case .invalidRelay: "Enter an HTTPS relay address. HTTP is allowed only for localhost testing."
        case .badResponse: "The support relay returned an unreadable response."
        case .http(let status, let message): "Relay returned HTTP \(status): \(message)"
        case .permission(let message): message
        case .malformed(let message): message
        }
    }
}

struct MacSupportActivity: Identifiable {
    let id = UUID()
    let timestamp: Date
    let title: String
    let details: String
}

@MainActor
final class MacRemoteSupportController: ObservableObject {
    @Published var relayURL = UserDefaults.standard.string(forKey: "macRemoteSupportRelayURL") ?? "https://game-installer-support.kevinanil5.workers.dev"
    @Published private(set) var status = "No session started"
    @Published private(set) var pairingCode: String?
    @Published private(set) var supporterName: String?
    @Published private(set) var mode: MacSupportMode = .assistance
    @Published private(set) var grants = MacSupportGrants.none
    @Published private(set) var isPaused = true
    @Published private(set) var isConnected = false
    @Published private(set) var accessWarning: String?
    @Published private(set) var lastAction: String?
    @Published private(set) var activityLog: [MacSupportActivity] = []
    @Published var pendingPairing: [String: Any]?
    @Published var pendingDiagnostics: [String: Any]?
    @Published var pendingCommand: [String: Any]?
    @Published var includeLogsForPendingReport = false

    private var relay: MacRelayClient?
    private var target = MacSupportTarget.thisMac
    private var pairingCodeValue: String?
    private var deviceToken: String?
    private var pairingDecisionID: String?
    private var handledReportID: String?
    private var handledAssistanceID: String?
    private var pollTask: Task<Void, Never>?
    private var stopRequested = false
    private let shellRunner = MacRemoteShellRunner()
    private let relayPollIntervalNanoseconds: UInt64 = 2_000_000_000

    var isRunning: Bool { pollTask != nil }
    var activeMode: MacSupportMode { mode }
    var activeTarget: MacSupportTarget { target }

    func start(mode: MacSupportMode, target: MacSupportTarget, grants requested: MacSupportGrants) {
        guard pollTask == nil else { return }
        do {
            let client = try MacRelayClient(relayURL)
            UserDefaults.standard.set(relayURL, forKey: "macRemoteSupportRelayURL")
            self.relay = client
            self.target = target
            self.mode = mode
            self.grants = mode == .assistance ? requested : .none
            self.isPaused = true
            self.stopRequested = false
            self.accessWarning = nil
            activityLog.removeAll(keepingCapacity: true)
            self.status = "Contacting relay…"
            pollTask = Task { await runSession() }
        } catch {
            status = error.localizedDescription
        }
    }

    func approvePairing(_ grants: MacSupportGrants) {
        guard let request = pendingPairing,
              let requestID = request["request_id"] as? String,
              let relay else { return }
        pendingPairing = nil
        Task {
            var approved = mode == .assistance ? grants : .none
            var warnings: [String] = []
            if approved.input && !AXIsProcessTrusted() {
                approved.input = false
                warnings.append(Self.permissionWarning(.accessibility))
            }
            do {
                let token = try deviceToken ?? Self.randomDeviceToken()
                var credential: [String: Any] = ["request_id": requestID, "allow": true,
                    "device_token": token, "grants": approved.relayValue,
                ]
                if deviceToken == nil, let code = pairingCodeValue { credential["pairing_code"] = code }
                _ = try await relay.postRetry("/v1/device/pairing-decision", credential)
                deviceToken = token
                pairingCodeValue = nil
                pairingCode = nil
                supporterName = request["supporter_name"] as? String ?? "Your supporter"
                self.grants = approved
                isPaused = mode == .diagnostics
                isConnected = true
                accessWarning = warnings.isEmpty ? nil : warnings.joined(separator: " ")
                status = "Connected to \(supporterName ?? "your supporter") · \(mode.label)"
                let enabled = [
                    approved.screen ? "screen capture" : nil,
                    approved.diagnostics ? "diagnostics" : nil,
                    approved.shell ? "shell commands" : nil,
                    approved.input ? "app and input control" : nil,
                ].compactMap { $0 }.joined(separator: ", ")
                let supporter = supporterName ?? "Your supporter"
                let capabilityDetails = enabled.isEmpty ? "Diagnostics-only session." : "Enabled capabilities: \(enabled)."
                recordActivity("Supporter connected", details: "\(supporter) connected. \(capabilityDetails)")
            } catch {
                status = "Could not approve pairing: \(error.localizedDescription)"
            }
        }
    }

    func declinePairing() {
        guard let request = pendingPairing,
              let requestID = request["request_id"] as? String,
              let relay else { pendingPairing = nil; return }
        pendingPairing = nil
        Task {
            do {
                var credential: [String: Any] = ["request_id": requestID, "allow": false]
                if let deviceToken { credential["device_token"] = deviceToken }
                else if let code = pairingCodeValue { credential["pairing_code"] = code }
                _ = try await relay.post("/v1/device/pairing-decision", credential)
                status = "Pairing declined"
                recordActivity("Pairing request declined", details: "The supporter was not connected.")
                await finishLocally()
            } catch { status = "Could not decline pairing: \(error.localizedDescription)" }
        }
    }

    func approveDiagnostics(includeLogs: Bool) {
        guard let request = pendingDiagnostics,
              let requestID = request["request_id"] as? String,
              let deviceToken, let relay else { return }
        pendingDiagnostics = nil
        includeLogsForPendingReport = false
        Task {
            do {
                _ = try await relay.postRetry("/v1/device/diagnostics-decision", [
                    "device_token": deviceToken, "request_id": requestID,
                    "allow": true, "include_logs": includeLogs,
                ])
                let report = MacSupportReportBuilder.make(target: target, includeLogs: includeLogs)
                _ = try await relay.postRetry("/v1/device/report", [
                    "device_token": deviceToken, "request_id": requestID, "report": report,
                ])
                handledReportID = requestID
                status = "Approved report shared with \(supporterName ?? "your supporter")" + (includeLogs ? " (logs included)" : "")
                recordActivity(includeLogs ? "Log access used" : "System diagnostics shared",
                               details: includeLogs ? "Installer logs were included in the approved report for \(target.name)." : "Approved diagnostics report shared for \(target.name); logs were not included.")
            } catch {
                status = "Could not share diagnostics: \(error.localizedDescription)"
                recordActivity("Diagnostics report failed", details: error.localizedDescription)
            }
        }
    }

    func rejectDiagnostics() {
        guard let request = pendingDiagnostics,
              let requestID = request["request_id"] as? String,
              let deviceToken, let relay else { pendingDiagnostics = nil; return }
        pendingDiagnostics = nil
        Task {
            do {
                _ = try await relay.post("/v1/device/diagnostics-decision", [
                    "device_token": deviceToken, "request_id": requestID,
                    "allow": false, "include_logs": false,
                ])
                handledReportID = requestID
                status = "Diagnostics request declined"
                recordActivity("Diagnostics request declined", details: "The requested report for \(target.name) was not shared.")
            } catch { status = "Could not decline report: \(error.localizedDescription)" }
        }
    }

    func approvePendingCommand() {
        guard let event = pendingCommand,
              let requestID = event["request_id"] as? String,
              let task = event["task"] as? [String: Any],
              let deviceToken, let relay else { return }
        pendingCommand = nil
        Task {
            do {
                _ = try await relay.postRetry("/v1/device/assistance-decision", ["device_token": deviceToken, "request_id": requestID, "allow": true])
                await performApprovedAssistance(task, requestID: requestID, relay: relay, deviceToken: deviceToken)
            } catch {
                status = "Could not start the approved command: \(error.localizedDescription)"
                recordActivity("Shell command could not start", details: "The owner-approved command was not started.")
            }
        }
    }

    func declinePendingCommand() {
        guard let event = pendingCommand,
              let requestID = event["request_id"] as? String,
              let task = event["task"] as? [String: Any],
              let deviceToken, let relay else { pendingCommand = nil; return }
        pendingCommand = nil
        Task {
            _ = try? await relay.post("/v1/device/assistance-decision", ["device_token": deviceToken, "request_id": requestID, "allow": false])
            status = "Shell command declined"
            recordActivity("Shell command declined", details: Self.activityDetails(for: task, result: nil, error: "The owner declined this exact command."))
        }
    }

    func togglePause() {
        guard isConnected, let deviceToken, let relay else { return }
        let next = !isPaused
        // Stop local control before doing any network work.
        isPaused = next
        if next, let command = pendingCommand, let requestID = command["request_id"] as? String {
            pendingCommand = nil
            Task { _ = try? await relay.post("/v1/device/assistance-decision", ["device_token": deviceToken, "request_id": requestID, "allow": false]) }
        }
        recordActivity(next ? "Access paused on this Mac" : "Access resumed on this Mac",
                       details: next ? "Remote actions are blocked until access is resumed." : "Remote actions are available again within the granted capabilities.")
        if next {
            declinePendingCommand()
            Task { await shellRunner.cancel() }
            MacRemoteAccessibility.clear()
        }
        status = next ? "Paused on this Mac" : "Remote assistance active"
        Task {
            do {
                _ = try await relay.postRetry("/v1/device/assistance-pause", ["device_token": deviceToken, "paused": next])
            } catch {
                if next { status = "Paused locally; relay sync will retry" }
                else { isPaused = true; status = "Could not resume relay access: \(error.localizedDescription)" }
            }
        }
    }

    func disconnect() {
        guard pollTask != nil || isConnected || pairingCodeValue != nil || deviceToken != nil else { return }
        if isConnected {
            recordActivity("Access disconnected on this Mac", details: "The owner ended the support session.")
        }
        stopRequested = true
        isPaused = true
        MacRemoteAccessibility.clear()
        Task { await shellRunner.cancel() }
        let activeRelay = relay
        let token = deviceToken
        let code = pairingCodeValue
        let wasConnected = isConnected
        if let command = pendingCommand, let requestID = command["request_id"] as? String, let token = deviceToken {
            Task { _ = try? await activeRelay?.post("/v1/device/assistance-decision", ["device_token": token, "request_id": requestID, "allow": false]) }
        }
        pendingCommand = nil
        pollTask?.cancel()
        pollTask = nil
        Task {
            if let activeRelay {
                if let token, wasConnected { _ = try? await activeRelay.post("/v1/device/end", ["device_token": token]) }
                else if let token { _ = try? await activeRelay.post("/v1/device/cancel", ["device_token": token]) }
                else if let code { _ = try? await activeRelay.post("/v1/device/cancel", ["pairing_code": code]) }
            }
            await finishLocally()
        }
    }

    private func runSession() async {
        guard let relay else { return }
        do {
            let waitingRoom = mode == .assistance
            let response = try await relay.post("/v1/device/pairing", [
                "game_id": target.id, "game_name": target.name,
                "device_label": Host.current().localizedName ?? "This Mac", "person_name": "",
                "session_mode": mode.rawValue, "platform": "macOS", "waiting_room": waitingRoom,
                "requested_capabilities": mode == .assistance ? grants.relayValue : [:],
            ])
            let code = response["pairing_code"] as? String
            if waitingRoom {
                guard let token = response["device_token"] as? String else { throw MacRemoteSupportError.malformed("Relay did not return a waiting-room credential") }
                deviceToken = token
                pairingCodeValue = nil
                pairingCode = nil
                status = "Waiting in the authenticated support queue. Starting the session granted remote access."
            } else {
                guard let code else { throw MacRemoteSupportError.malformed("Relay did not return a pairing code") }
                pairingCodeValue = code
                pairingCode = code
                status = "Waiting for your supporter to claim the one-time code…"
            }
            var backoff: UInt64 = 500_000_000
            while !Task.isCancelled && !stopRequested {
                do {
                    var credential: [String: Any] = [:]
                    if let deviceToken { credential["device_token"] = deviceToken }
                    else if let pairingCodeValue { credential["pairing_code"] = pairingCodeValue }
                    else { throw MacRemoteSupportError.malformed("The device session credential is missing") }
                    let result = try await relay.post("/v1/device/poll", credential)
                    backoff = 500_000_000
                    let sessionStatus = result["status"] as? String
                    if sessionStatus == "expired" || sessionStatus == "ended" || sessionStatus == "declined" {
                        status = "Session \(sessionStatus ?? "expired")"
                        if isConnected {
                            recordActivity("Support session ended", details: "Session status: \(sessionStatus ?? "ended").")
                        }
                        await finishLocally()
                        return
                    }
                    if mode == .assistance, result["control_paused"] as? Bool == true, isConnected, !isPaused {
                        isPaused = true
                        status = "Your supporter paused access"
                        recordActivity("Access paused by supporter", details: "Remote actions are blocked until the owner resumes access.")
                        await shellRunner.cancel()
                    }
                    if let event = result["event"] as? [String: Any] {
                        try await handle(event, relay: relay)
                    }
                } catch is CancellationError { return }
                catch MacRemoteSupportError.http(let code, _) where code == 401 || code == 409 {
                    status = "The relay ended or rejected this session"
                    await finishLocally()
                    return
                }
                catch {
                    status = "Connection interrupted; reconnecting…"
                    try? await Task.sleep(nanoseconds: backoff)
                    backoff = min(backoff * 2, 15_000_000_000)
                    continue
                }
                // The relay limits device polling to 40 requests per minute.
                // A two-second interval leaves room for reconnects and actions.
                try? await Task.sleep(nanoseconds: relayPollIntervalNanoseconds)
            }
        } catch is CancellationError {
            return
        } catch {
            status = "Relay connection failed: \(error.localizedDescription)"
            await finishLocally()
        }
    }

    private func handle(_ event: [String: Any], relay: MacRelayClient) async throws {
        guard let type = event["type"] as? String else { return }
        if type == "pairing_request" {
            let requestID = event["request_id"] as? String ?? ""
            guard !requestID.isEmpty, pairingDecisionID != requestID else { return }
            pairingDecisionID = requestID
            pendingPairing = event
            if mode == .assistance {
                status = "Connecting the authenticated supporter…"
                approvePairing(grants)
            } else {
                status = "A supporter is asking to pair. Review their identity below."
            }
            return
        }
        if type == "diagnostics_request" {
            let requestID = event["request_id"] as? String ?? ""
            guard !requestID.isEmpty, handledReportID != requestID,
                  pendingDiagnostics?["request_id"] as? String != requestID else { return }
            pendingDiagnostics = event
            includeLogsForPendingReport = false
            status = "Your supporter is requesting a diagnostics report"
            recordActivity("System diagnostics requested", details: "A report was requested for \(event["game_name"] as? String ?? target.name). No logs are included unless the owner opts in.")
            return
        }
        guard type == "assistance_request",
              let requestID = event["request_id"] as? String,
              let task = event["task"] as? [String: Any] else { return }
        guard !isPaused else {
            _ = try? await relay.post("/v1/device/assistance-decision", ["device_token": deviceToken ?? "", "request_id": requestID, "allow": false])
            recordActivity("Remote action blocked while paused", details: Self.activityDetails(for: task, result: nil, error: "Access was paused."))
            return
        }
        guard handledAssistanceID != requestID else { return }
        handledAssistanceID = requestID
        guard grants.allows(task), let deviceToken else {
            _ = try? await relay.post("/v1/device/assistance-decision", ["device_token": deviceToken ?? "", "request_id": requestID, "allow": false])
            status = "Request declined because its capability was not granted at pairing"
            recordActivity("Action blocked by session permissions", details: Self.activityDetails(for: task, result: nil, error: "This capability was not granted at pairing."))
            return
        }
        guard !stopRequested, !isPaused else {
            _ = try? await relay.post("/v1/device/assistance-decision", ["device_token": deviceToken, "request_id": requestID, "allow": false])
            return
        }
        do {
            _ = try await relay.postRetry("/v1/device/assistance-decision", ["device_token": deviceToken, "request_id": requestID, "allow": true])
        } catch {
            status = "Could not start remote action: \(error.localizedDescription)"
            recordActivity("Remote action could not start", details: Self.activityDetails(for: task, result: nil, error: error.localizedDescription))
            return
        }
        guard !stopRequested, !isPaused, self.deviceToken == deviceToken else {
            recordActivity("Remote action blocked before execution", details: Self.activityDetails(for: task, result: nil, error: "Access was paused or the session ended before this action started."))
            return
        }

        let result: [String: Any]
        do {
            result = try await MacRemoteOperations.perform(task, grants: grants, target: target, shellRunner: shellRunner)
        } catch {
            let pausedOrEnded = stopRequested || isPaused || self.deviceToken != deviceToken
            let title = pausedOrEnded ? "Remote action stopped" : Self.activityTitle(for: task, result: nil, failed: true)
            recordActivity(title, details: Self.activityDetails(for: task, result: nil, error: error.localizedDescription))
            guard !pausedOrEnded else { return }
            let errorResult: [String: Any] = ["error": String(error.localizedDescription.prefix(300))]
            _ = try? await relay.post("/v1/device/assistance-result", ["device_token": deviceToken, "request_id": requestID, "result": errorResult])
            status = "Remote action failed: \(error.localizedDescription)"
            return
        }

        lastAction = Self.actionLabel(task)
        let actionWasInterrupted = stopRequested || isPaused || self.deviceToken != deviceToken
        let title = actionWasInterrupted ? "Remote action stopped" : Self.activityTitle(for: task, result: result)
        var details = Self.activityDetails(for: task, result: result, error: nil)
        if actionWasInterrupted { details += "\nAccess was paused or the session ended before the result could be shared." }
        recordActivity(title, details: details)
        guard !stopRequested, !isPaused, self.deviceToken == deviceToken else { return }
        do {
            _ = try await relay.postRetry("/v1/device/assistance-result", ["device_token": deviceToken, "request_id": requestID, "result": result])
            status = "Completed \(lastAction ?? "remote action") for \(supporterName ?? "your supporter")"
        } catch {
            status = "Action completed on this Mac, but its result could not be delivered: \(error.localizedDescription)"
            recordActivity("Action result delivery failed", details: "The action completed locally, but the relay did not accept its result.")
        }
    }

    private func performApprovedAssistance(_ task: [String: Any], requestID: String,
                                           relay: MacRelayClient, deviceToken: String) async {
        guard !stopRequested, !isPaused, self.deviceToken == deviceToken else {
            recordActivity("Remote action blocked before execution", details: Self.activityDetails(for: task, result: nil, error: "Access was paused or the session ended before this action started."))
            return
        }
        let result: [String: Any]
        do {
            result = try await MacRemoteOperations.perform(task, grants: grants, target: target, shellRunner: shellRunner)
        } catch {
            let pausedOrEnded = stopRequested || isPaused || self.deviceToken != deviceToken
            let title = pausedOrEnded ? "Remote action stopped" : Self.activityTitle(for: task, result: nil, failed: true)
            recordActivity(title, details: Self.activityDetails(for: task, result: nil, error: error.localizedDescription))
            guard !pausedOrEnded else { return }
            let errorResult: [String: Any] = ["error": String(error.localizedDescription.prefix(300))]
            _ = try? await relay.post("/v1/device/assistance-result", ["device_token": deviceToken, "request_id": requestID, "result": errorResult])
            status = "Remote action failed: \(error.localizedDescription)"
            return
        }
        lastAction = Self.actionLabel(task)
        let actionWasInterrupted = stopRequested || isPaused || self.deviceToken != deviceToken
        var details = Self.activityDetails(for: task, result: result, error: nil)
        if actionWasInterrupted { details += "\nAccess was paused or the session ended before the result could be shared." }
        recordActivity(actionWasInterrupted ? "Remote action stopped" : Self.activityTitle(for: task, result: result), details: details)
        guard !stopRequested, !isPaused, self.deviceToken == deviceToken else { return }
        do {
            _ = try await relay.postRetry("/v1/device/assistance-result", ["device_token": deviceToken, "request_id": requestID, "result": result])
            status = "Completed \(lastAction ?? "remote action") for \(supporterName ?? "your supporter")"
        } catch {
            status = "Action completed on this Mac, but its result could not be delivered: \(error.localizedDescription)"
            recordActivity("Action result delivery failed", details: "The action completed locally, but the relay did not accept its result.")
        }
    }

    private func recordActivity(_ title: String, details: String) {
        activityLog.append(MacSupportActivity(timestamp: Date(), title: title, details: details))
        if activityLog.count > 250 { activityLog.removeFirst(activityLog.count - 250) }
    }

    private static func activityTitle(for task: [String: Any], result: [String: Any]?, failed: Bool = false) -> String {
        let type = task["type"] as? String
        if failed {
            switch type {
            case "command": return "Shell command failed"
            case "screenshot": return "Screenshot failed"
            case "windows": return "Window list failed"
            case "diagnostic": return "System diagnostics failed"
            case "input", "accessibility": return "App control failed"
            default: return "Remote action failed"
            }
        }
        switch type {
        case "windows": return "Window list viewed"
        case "screenshot": return "Screenshot captured"
        case "diagnostic": return "System diagnostics completed"
        case "command":
            if result?["timed_out"] as? Bool == true { return "Shell command timed out" }
            if let exitCode = result?["exit_code"] as? Int, exitCode != 0 { return "Shell command exited with an error" }
            return "Shell command completed"
        case "input", "accessibility": return "App control used"
        default: return "Remote action completed"
        }
    }

    private static func activityDetails(for task: [String: Any], result: [String: Any]?, error: String?) -> String {
        let type = task["type"] as? String ?? "unknown action"
        var lines: [String] = []
        switch type {
        case "command":
            lines.append("Command:\n\(task["command"] as? String ?? "(command unavailable)")")
            if let exitCode = result?["exit_code"] { lines.append("Exit code: \(exitCode)") }
            if result?["timed_out"] as? Bool == true { lines.append("The command reached its time limit.") }
        case "diagnostic":
            lines.append("Operation: \(task["operation"] as? String ?? "fixed diagnostic")")
        case "screenshot":
            lines.append("Selected window ID: \(task["window_id"] as? String ?? "primary display")")
        case "windows":
            let windows = result?["windows"] as? [[String: Any]]
            lines.append("Visible windows returned: \(windows?.count ?? 0). Window titles are not stored in this activity log.")
        case "input":
            let action = task["action"] as? String ?? "input"
            if action == "text" {
                lines.append("Text input was sent. Entered text is not stored in this activity log.")
            } else {
                lines.append("Input action: \(action)")
                if let key = task["key"] as? String { lines.append("Key: \(key)") }
                if let x = task["x"] as? Int, let y = task["y"] as? Int { lines.append("Normalized position: \(x), \(y)") }
            }
        case "accessibility":
            lines.append("App control action: \(task["action"] as? String ?? "unknown")")
            if let bundleID = task["bundle_id"] as? String { lines.append("App bundle ID: \(bundleID)") }
            if task["action"] as? String == "set_value" { lines.append("Field value is not stored in this activity log.") }
            if let status = result?["status"] as? String { lines.append("Result: \(status)") }
        default:
            lines.append("Action type: \(type)")
        }
        if let error, !error.isEmpty { lines.append("Result: \(error)") }
        return lines.joined(separator: "\n")
    }

    private func finishLocally() async {
        pairingCode = nil
        pairingCodeValue = nil
        deviceToken = nil
        supporterName = nil
        pendingPairing = nil
        pendingDiagnostics = nil
        pendingCommand = nil
        handledAssistanceID = nil
        grants = .none
        isConnected = false
        isPaused = true
        pollTask = nil
        await shellRunner.cancel()
        MacRemoteAccessibility.clear()
    }

    private static func actionLabel(_ task: [String: Any]) -> String {
        switch task["type"] as? String {
        case "windows": "window list"
        case "screenshot": "screenshot"
        case "diagnostic": "read-only diagnostic"
        case "command": "shell command"
        case "input": "mouse/keyboard input"
        case "accessibility": "app control"
        default: "remote action"
        }
    }

    private static func randomDeviceToken() throws -> String {
        var bytes = [UInt8](repeating: 0, count: 32)
        guard SecRandomCopyBytes(kSecRandomDefault, bytes.count, &bytes) == errSecSuccess else {
            throw MacRemoteSupportError.permission("Could not generate a secure device credential")
        }
        return Data(bytes).base64EncodedString()
            .replacingOccurrences(of: "+", with: "-")
            .replacingOccurrences(of: "/", with: "_")
            .replacingOccurrences(of: "=", with: "")
    }

    nonisolated static func permissionWarning(_ permission: MacSupportSystemPermission) -> String {
        let appName = Bundle.main.object(forInfoDictionaryKey: "CFBundleDisplayName") as? String ?? "Game Installer"
        let location = "System Settings → Privacy & Security → \(permission == .screenCapture ? "Screen & System Audio Recording" : "Accessibility")"
        return "\(permission.title) access is not available to the running \(appName) build. In \(location), enable the current \(appName) entry (not a .previous backup), then quit and reopen this app before starting a new session."
    }
}

enum MacSupportReportBuilder {
    static func make(target: MacSupportTarget, includeLogs: Bool, now: Date = Date()) -> [String: Any] {
        let folder = target.installFolder.map { URL(fileURLWithPath: $0, isDirectory: true) }
        let gameID = target.id
        let name = target.name
        let executable = folder.flatMap { try? FileManager.default.contentsOfDirectory(atPath: $0.path).first(where: { $0.hasSuffix(".app") }) }
        let report: [String: Any] = [
            "schema_version": 1,
            "collected_at_utc": ISO8601DateFormatter().string(from: now),
            "game": [
                "id": gameID, "name": name,
                "install_folder_name": folder?.lastPathComponent ?? "",
                "executable_name": executable ?? "",
                "install_folder_found": folder.map { FileManager.default.fileExists(atPath: $0.path) } ?? false,
            ],
            "system": [
                "os": "macOS \(ProcessInfo.processInfo.operatingSystemVersionString)",
                "architecture": Self.sysctl("hw.machine") ?? "unknown",
                "python": "not required for native assistance",
                "processor": Self.sysctl("machdep.cpu.brand_string") ?? Self.sysctl("hw.model") ?? "Apple processor",
                "memory_gb": max(1, Int((Double(ProcessInfo.processInfo.physicalMemory) / 1_073_741_824).rounded())),
            ],
            "crash_dumps": Self.recentCrashMetadata(for: name),
        ]
        guard includeLogs else { return report }
        var mutable = report
        mutable["app_logs"] = ["installer": Self.recentHighballLogs(), "updater": ""]
        return mutable
    }

    private static func sysctl(_ key: String) -> String? {
        var size = 0
        guard sysctlbyname(key, nil, &size, nil, 0) == 0, size > 1 else { return nil }
        var value = [CChar](repeating: 0, count: size)
        guard sysctlbyname(key, &value, &size, nil, 0) == 0 else { return nil }
        return String(cString: value).trimmingCharacters(in: .whitespacesAndNewlines)
    }

    private static func recentCrashMetadata(for gameName: String) -> [[String: Any]] {
        let logs = FileManager.default.homeDirectoryForCurrentUser.appending(path: "Library/Logs/DiagnosticReports", directoryHint: .isDirectory)
        guard let urls = try? FileManager.default.contentsOfDirectory(at: logs, includingPropertiesForKeys: [.fileSizeKey, .contentModificationDateKey]) else { return [] }
        let needle = gameName.folding(options: [.diacriticInsensitive, .caseInsensitive], locale: .current)
        return urls.filter { ["crash", "ips"].contains($0.pathExtension.lowercased()) && $0.lastPathComponent.folding(options: [.diacriticInsensitive, .caseInsensitive], locale: .current).contains(needle) }
            .sorted { modificationDate($0) > modificationDate($1) }
            .prefix(5).map { url in
                let values = try? url.resourceValues(forKeys: [.fileSizeKey, .contentModificationDateKey])
                return [
                    "file": String(url.lastPathComponent.prefix(180)),
                    "size_mb": Double(values?.fileSize ?? 0) / 1_048_576,
                    "modified_utc": ISO8601DateFormatter().string(from: values?.contentModificationDate ?? .distantPast),
                    "contents_included": false,
                ]
            }
    }

    private static func modificationDate(_ url: URL) -> Date {
        (try? url.resourceValues(forKeys: [.contentModificationDateKey]).contentModificationDate) ?? .distantPast
    }

    private static func recentHighballLogs() -> String {
        let directory = FileManager.default.homeDirectoryForCurrentUser
            .appending(path: "Library/Application Support/Game-Downloader/MacPreview/LaunchLogs", directoryHint: .isDirectory)
        guard let urls = try? FileManager.default.contentsOfDirectory(at: directory, includingPropertiesForKeys: [.contentModificationDateKey]),
              let latest = urls.filter({ $0.pathExtension == "log" }).max(by: { modificationDate($0) < modificationDate($1) }),
              let data = try? Data(contentsOf: latest) else { return "" }
        return String(decoding: data.suffix(48 * 1024), as: UTF8.self)
    }
}

private enum MacRemoteOperations {
    @MainActor
    static func perform(_ task: [String: Any], grants: MacSupportGrants, target: MacSupportTarget, shellRunner: MacRemoteShellRunner) async throws -> [String: Any] {
        guard let type = task["type"] as? String else { throw MacRemoteSupportError.malformed("Remote action is missing its type") }
        switch type {
        case "windows":
            guard grants.allowsWindowListing else { throw MacRemoteSupportError.permission("The owner did not enable window listing and screen capture.") }
            return ["windows": try await visibleWindows()]
        case "screenshot":
            guard grants.allowsWindowListing else { throw MacRemoteSupportError.permission("The owner did not enable window listing and screen capture.") }
            return try await screenshot(windowID: task["window_id"] as? String ?? "")
        case "diagnostic":
            guard grants.diagnostics, let operation = task["operation"] as? String else { throw MacRemoteSupportError.permission("The owner did not enable fixed diagnostics.") }
            switch operation {
            case "system_summary": return systemSummary()
            case "visible_windows":
                guard grants.allowsWindowListing else { throw MacRemoteSupportError.permission("The owner did not enable window listing and screen capture.") }
                return ["windows": try await visibleWindows()]
            case "running_processes": return ["processes": runningProcesses()]
            default: throw MacRemoteSupportError.malformed("Unsupported fixed diagnostic")
            }
        case "command":
            guard grants.shell, let command = task["command"] as? String else { throw MacRemoteSupportError.permission("The owner did not enable shell commands.") }
            return try await shellRunner.run(command)
        case "input":
            guard grants.input else { throw MacRemoteSupportError.permission("The owner did not enable mouse and keyboard control.") }
            try sendInput(task)
            return ["status": "sent"]
        case "accessibility":
            guard grants.input else { throw MacRemoteSupportError.permission("The owner did not enable app control at pairing.") }
            return try MacRemoteAccessibility.perform(task)
        default: throw MacRemoteSupportError.malformed("Unsupported remote action")
        }
    }

    private static func screenPermission() async throws {
        // CGPreflightScreenCaptureAccess can disagree with ScreenCaptureKit on recent macOS
        // versions. Gate screen actions on the capture API that the feature actually uses.
        guard await MacSupportSystemPermissions.canCaptureScreenFrame() else {
            throw MacRemoteSupportError.permission(MacRemoteSupportController.permissionWarning(.screenCapture))
        }
    }

    private static func visibleWindows() async throws -> [[String: Any]] {
        try await screenPermission()
        let content = try await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: true)
        return content.windows.compactMap { window in
            guard let title = window.title?.trimmingCharacters(in: .whitespacesAndNewlines), !title.isEmpty else { return nil }
            return ["window_id": String(window.windowID), "title": String(title.prefix(180)),
                    "application": String((window.owningApplication?.applicationName ?? "Unknown application").prefix(120))]
        }.prefix(200).map { $0 }
    }

    private static func screenshot(windowID: String) async throws -> [String: Any] {
        try await screenPermission()
        let shareable = try await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: true)
        let filter: SCContentFilter
        let width: Int
        let height: Int
        if !windowID.isEmpty {
            guard let id = UInt32(windowID), let window = shareable.windows.first(where: { $0.windowID == id }) else {
                throw MacRemoteSupportError.malformed("That window is no longer visible. List windows again and choose a current window ID.")
            }
            filter = SCContentFilter(desktopIndependentWindow: window)
            width = max(1, Int(window.frame.width))
            height = max(1, Int(window.frame.height))
        } else {
            let screenNumber = NSScreen.main?.deviceDescription[NSDeviceDescriptionKey("NSScreenNumber")] as? CGDirectDisplayID
            guard let display = shareable.displays.first(where: { screenNumber == nil || $0.displayID == screenNumber }) ?? shareable.displays.first else {
                throw MacRemoteSupportError.permission("macOS did not expose a capturable display. Check Screen Recording permission.")
            }
            filter = SCContentFilter(display: display, excludingWindows: [])
            width = Int(display.width)
            height = Int(display.height)
        }
        let scale = min(1, 1600.0 / Double(max(width, height)))
        let configuration = SCStreamConfiguration()
        configuration.width = max(1, Int(Double(width) * scale))
        configuration.height = max(1, Int(Double(height) * scale))
        configuration.showsCursor = true
        let image = try await SCScreenshotManager.captureImage(contentFilter: filter, configuration: configuration)
        let bitmap = NSBitmapImageRep(cgImage: image)
        var jpeg = bitmap.representation(using: .jpeg, properties: [.compressionFactor: 0.65]) ?? Data()
        var quality = 0.55
        while jpeg.count > 300 * 1024 && quality > 0.2 {
            quality -= 0.1
            jpeg = bitmap.representation(using: .jpeg, properties: [.compressionFactor: quality]) ?? Data()
        }
        guard !jpeg.isEmpty, jpeg.count <= 300 * 1024 else { throw MacRemoteSupportError.malformed("Screenshot exceeds the relay size limit") }
        return ["mime_type": "image/jpeg", "data_base64": jpeg.base64EncodedString(), "description": windowID.isEmpty ? "Primary Mac display" : "Mac window \(windowID)"]
    }

    private static func systemSummary() -> [String: Any] {
        ["os": "macOS \(ProcessInfo.processInfo.operatingSystemVersionString)",
         "architecture": MacSupportReportBuilder.make(target: .thisMac, includeLogs: false)["system"].flatMap { ($0 as? [String: Any])?["architecture"] } ?? "unknown",
         "processor_count": ProcessInfo.processInfo.processorCount,
         "memory_gb": max(1, Int((Double(ProcessInfo.processInfo.physicalMemory) / 1_073_741_824).rounded())),
         "host_name": String(ProcessInfo.processInfo.hostName.prefix(120))]
    }

    private static func runningProcesses() -> [[String: Any]] {
        NSWorkspace.shared.runningApplications.prefix(250).map { app in
            ["process_id": Int(app.processIdentifier), "name": String((app.localizedName ?? "Unknown application").prefix(180))]
        }
    }

    private static func sendInput(_ task: [String: Any]) throws {
        guard CGPreflightPostEventAccess() else {
            let appName = Bundle.main.object(forInfoDictionaryKey: "CFBundleDisplayName") as? String ?? "Game Installer"
            throw MacRemoteSupportError.permission("Global mouse and keyboard event posting is not enabled for \(appName). Open System Settings → Privacy & Security → Device Control and Data Access, enable the current app entry, and try again. App-scoped Accessibility actions require the separate Accessibility permission.")
        }
        guard let action = task["action"] as? String else { throw MacRemoteSupportError.malformed("Input action is missing") }
        switch action {
        case "click", "move", "scroll":
            let screen = CGDisplayBounds(CGMainDisplayID())
            if action == "scroll" {
                let point = CGEvent(source: nil)?.location ?? .zero
                let delta = max(-10, min(10, (task["delta"] as? Int ?? 0) / 120))
                guard let event = CGEvent(scrollWheelEvent2Source: nil, units: .line, wheelCount: 1, wheel1: Int32(delta), wheel2: 0, wheel3: 0) else { throw MacRemoteSupportError.permission("macOS could not create the scroll event") }
                event.location = point
                event.post(tap: .cghidEventTap)
            } else {
                guard let x = task["x"] as? Int, let y = task["y"] as? Int else { throw MacRemoteSupportError.malformed("Input coordinates are missing") }
                // MCP coordinates are normalized from the display's top-left,
                // matching CoreGraphics' global display coordinate space.
                let point = CGPoint(x: screen.minX + CGFloat(min(max(x, 0), 10000)) / 10000 * screen.width,
                                    y: screen.minY + CGFloat(min(max(y, 0), 10000)) / 10000 * screen.height)
                if action == "move" {
                guard let event = CGEvent(mouseEventSource: nil, mouseType: .mouseMoved, mouseCursorPosition: point, mouseButton: .left) else { throw MacRemoteSupportError.permission("macOS could not create the mouse event") }
                event.post(tap: .cghidEventTap)
                } else {
                    for mouseType: CGEventType in [.leftMouseDown, .leftMouseUp] {
                        guard let event = CGEvent(mouseEventSource: nil, mouseType: mouseType, mouseCursorPosition: point, mouseButton: .left) else { throw MacRemoteSupportError.permission("macOS could not create the click event") }
                        event.post(tap: .cghidEventTap)
                    }
                }
            }
        case "key":
            guard let keyName = task["key"] as? String, let (keyCode, flags) = keyCode(keyName) else { throw MacRemoteSupportError.malformed("Keyboard key is not supported on Mac") }
            for down in [true, false] {
                guard let event = CGEvent(keyboardEventSource: nil, virtualKey: keyCode, keyDown: down) else { throw MacRemoteSupportError.permission("macOS could not create the keyboard event") }
                event.flags = flags
                event.post(tap: .cghidEventTap)
            }
        case "text":
            guard let text = task["text"] as? String, text.count <= 200 else { throw MacRemoteSupportError.malformed("Text input exceeds 200 characters") }
            let utf16 = Array(text.utf16)
            guard let down = CGEvent(keyboardEventSource: nil, virtualKey: 0, keyDown: true),
                  let up = CGEvent(keyboardEventSource: nil, virtualKey: 0, keyDown: false) else { throw MacRemoteSupportError.permission("macOS could not create the text event") }
            down.keyboardSetUnicodeString(stringLength: utf16.count, unicodeString: utf16)
            up.keyboardSetUnicodeString(stringLength: utf16.count, unicodeString: utf16)
            down.post(tap: .cghidEventTap); up.post(tap: .cghidEventTap)
        default: throw MacRemoteSupportError.malformed("Input action is unsupported")
        }
    }

    private static func keyCode(_ name: String) -> (CGKeyCode, CGEventFlags)? {
        let codes: [String: CGKeyCode] = ["ENTER": 36, "ESC": 53, "TAB": 48, "SPACE": 49,
                                          "BACKSPACE": 51, "DELETE": 117, "UP": 126, "DOWN": 125,
                                          "LEFT": 123, "RIGHT": 124, "HOME": 115, "END": 119,
                                          "CTRL+L": 37, "CTRL+C": 8, "CTRL+V": 9]
        guard let code = codes[name] else { return nil }
        return (code, name.hasPrefix("CTRL+") ? .maskControl : [])
    }
}

private final class MacBoundedCapture: @unchecked Sendable {
    private let lock = NSLock()
    private var data = Data()
    private let limit = 64 * 1024
    private var didTruncate = false

    func append(_ chunk: Data) {
        lock.lock(); defer { lock.unlock() }
        let remaining = max(0, limit - data.count)
        if chunk.count > remaining { didTruncate = true }
        if remaining > 0 { data.append(chunk.prefix(remaining)) }
    }

    func snapshot() -> (String, Bool) {
        lock.lock(); defer { lock.unlock() }
        return (String(decoding: data, as: UTF8.self), didTruncate)
    }
}

actor MacRemoteShellRunner {
    private var active: Process?
    private var activeID: UUID?
    private var continuations: [UUID: CheckedContinuation<[String: Any], Error>] = [:]
    private var timedOut = Set<UUID>()

    func run(_ command: String) async throws -> [String: Any] {
        guard !command.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty, command.count <= 4000,
              !command.contains("\0") else { throw MacRemoteSupportError.malformed("Shell commands must contain 1–4,000 characters") }
        let process = Process()
        process.executableURL = URL(fileURLWithPath: "/bin/zsh")
        process.arguments = ["-f", "-c", command]
        let outputPipe = Pipe(), errorPipe = Pipe()
        process.standardInput = FileHandle.nullDevice
        process.standardOutput = outputPipe
        process.standardError = errorPipe
        let output = MacBoundedCapture(), error = MacBoundedCapture()
        outputPipe.fileHandleForReading.readabilityHandler = { handle in
            let chunk = handle.availableData
            if chunk.isEmpty { handle.readabilityHandler = nil } else { output.append(chunk) }
        }
        errorPipe.fileHandleForReading.readabilityHandler = { handle in
            let chunk = handle.availableData
            if chunk.isEmpty { handle.readabilityHandler = nil } else { error.append(chunk) }
        }
        let id = UUID()
        return try await withCheckedThrowingContinuation { continuation in
            continuations[id] = continuation
            process.terminationHandler = { [weak self] ended in
                Task { await self?.finish(id: id, status: ended.terminationStatus, output: output, error: error) }
            }
            do {
                try process.run()
                active = process; activeID = id
            } catch {
                continuations.removeValue(forKey: id)
                continuation.resume(throwing: MacRemoteSupportError.permission("Could not start the Mac shell command: \(error.localizedDescription)"))
                return
            }
            Task {
                try? await Task.sleep(nanoseconds: 35_000_000_000)
                await self.timeout(id)
            }
        }
    }

    func cancel() {
        guard active?.isRunning == true else { return }
        active?.terminate()
    }

    private func timeout(_ id: UUID) {
        guard activeID == id, active?.isRunning == true else { return }
        timedOut.insert(id)
        active?.terminate()
    }

    private func finish(id: UUID, status: Int32, output: MacBoundedCapture, error: MacBoundedCapture) {
        guard let continuation = continuations.removeValue(forKey: id) else { return }
        let outputSnapshot = output.snapshot(), errorSnapshot = error.snapshot()
        let result: [String: Any] = [
            "exit_code": status, "stdout": outputSnapshot.0, "stderr": errorSnapshot.0,
            "timed_out": timedOut.remove(id) != nil,
            "truncated": outputSnapshot.1 || errorSnapshot.1,
        ]
        if activeID == id { active = nil; activeID = nil }
        continuation.resume(returning: result)
    }
}
