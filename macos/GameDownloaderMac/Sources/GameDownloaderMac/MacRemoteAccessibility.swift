import AppKit
import ApplicationServices
import Foundation

/// App-scoped macOS UI automation using public Accessibility APIs. Element IDs
/// are short-lived and exist only in memory for the active support session.
@MainActor
enum MacRemoteAccessibility {
    private struct Snapshot {
        let bundleID: String
        let processID: pid_t
        let elements: [String: AXUIElement]
        let createdAt: Date
    }

    private static var snapshots: [String: Snapshot] = [:]
    private static let maxNodes = 150
    private static let maxDepth = 10

    static func clear() {
        snapshots.removeAll()
    }

    static func perform(_ task: [String: Any]) throws -> [String: Any] {
        guard AXIsProcessTrusted() else {
            throw MacRemoteSupportError.permission("macOS Accessibility permission is required to inspect or control app controls. Enable Game Installer Preview in System Settings → Privacy & Security → Accessibility, then quit and reopen it.")
        }
        guard let action = task["action"] as? String else {
            throw MacRemoteSupportError.malformed("Accessibility action is missing")
        }
        if action == "list_apps" { return ["apps": runningApps()] }

        guard let bundleID = task["bundle_id"] as? String,
              bundleID.count <= 255,
              bundleID.contains("."),
              !isProtected(bundleID) else {
            throw MacRemoteSupportError.malformed("Choose an eligible app using its bundle ID from list_remote_apps")
        }
        let processID = try resolveProcessID(bundleID, requested: task["process_id"] as? Int)

        switch action {
        case "observe": return try observe(bundleID: bundleID, processID: processID)
        case "press", "set_value":
            guard let snapshotID = task["snapshot_id"] as? String,
                  let elementID = task["element_id"] as? String,
                  let snapshot = snapshots[snapshotID],
                  Date().timeIntervalSince(snapshot.createdAt) < 300,
                  snapshot.bundleID == bundleID,
                  snapshot.processID == processID,
                  let element = snapshot.elements[elementID] else {
                throw MacRemoteSupportError.malformed("Element ID expired or belongs to a different app. Inspect the app again before acting.")
            }
            return try act(action, on: element, value: task["value"] as? String)
        default:
            throw MacRemoteSupportError.malformed("Unsupported Accessibility action")
        }
    }

    private static func runningApps() -> [[String: Any]] {
        NSWorkspace.shared.runningApplications.compactMap { app in
            guard app.activationPolicy == .regular,
                  let bundleID = app.bundleIdentifier,
                  app.processIdentifier != ProcessInfo.processInfo.processIdentifier,
                  !isProtected(bundleID) else { return nil }
            return ["bundle_id": bundleID,
                    "process_id": Int(app.processIdentifier),
                    "name": String((app.localizedName ?? bundleID).prefix(120)),
                    "frontmost": app.isActive]
        }.sorted { ($0["name"] as? String ?? "") < ($1["name"] as? String ?? "") }.prefix(100).map { $0 }
    }

    private static func isProtected(_ bundleID: String) -> Bool {
        let blocked = ["com.apple.loginwindow", "com.apple.SecurityAgent", "com.apple.authorizationhost",
                       "com.apple.systempreferences", "com.apple.SystemSettings"]
        return bundleID == Bundle.main.bundleIdentifier || blocked.contains(bundleID)
    }

    private static func resolveProcessID(_ bundleID: String, requested: Int?) throws -> pid_t {
        let matches = NSWorkspace.shared.runningApplications.filter {
            $0.bundleIdentifier == bundleID && $0.processIdentifier != ProcessInfo.processInfo.processIdentifier
        }
        if let requested {
            guard requested > 0, let app = matches.first(where: { Int($0.processIdentifier) == requested }) else {
                throw MacRemoteSupportError.malformed("That app process is not running. List apps again and choose a current process ID.")
            }
            return app.processIdentifier
        }
        guard let app = matches.first else {
            throw MacRemoteSupportError.malformed("That app is not running. Open it locally, then list apps again.")
        }
        return app.processIdentifier
    }

    private static func observe(bundleID: String, processID: pid_t) throws -> [String: Any] {
        let appElement = AXUIElementCreateApplication(processID)
        var rawWindows: CFTypeRef?
        guard AXUIElementCopyAttributeValue(appElement, kAXWindowsAttribute as CFString, &rawWindows) == .success,
              let windows = rawWindows as? [AXUIElement] else {
            throw MacRemoteSupportError.permission("The selected app did not expose its Accessibility window tree.")
        }

        let snapshotID = UUID().uuidString
        var elements: [String: AXUIElement] = [:]
        var nodes: [[String: Any]] = []
        for (windowIndex, window) in windows.prefix(12).enumerated() {
            let id = "w\(windowIndex)"
            walk(window, id: id, parent: NSNull(), depth: 0, into: &nodes, elements: &elements)
            if nodes.count >= maxNodes { break }
        }
        snapshots = snapshots.filter { Date().timeIntervalSince($0.value.createdAt) < 300 }
        if snapshots.count >= 16, let oldest = snapshots.min(by: { $0.value.createdAt < $1.value.createdAt })?.key {
            snapshots.removeValue(forKey: oldest)
        }
        snapshots[snapshotID] = Snapshot(bundleID: bundleID, processID: processID, elements: elements, createdAt: Date())
        return ["bundle_id": bundleID, "process_id": Int(processID), "snapshot_id": snapshotID,
                "nodes": nodes, "truncated": nodes.count >= maxNodes]
    }

    private static func walk(_ element: AXUIElement, id: String, parent: Any, depth: Int,
                             into nodes: inout [[String: Any]], elements: inout [String: AXUIElement]) {
        guard nodes.count < maxNodes else { return }
        let role = stringAttribute(element, kAXRoleAttribute as CFString) ?? "unknown"
        let secure = role == (kAXTextFieldRole as String) && stringAttribute(element, kAXSubroleAttribute as CFString) == (kAXSecureTextFieldSubrole as String)
        let label = [kAXTitleAttribute, kAXDescriptionAttribute, kAXHelpAttribute]
            .compactMap { stringAttribute(element, $0 as CFString) }.first.map { String($0.prefix(200)) }
        let value: String? = secure ? nil : readableValue(element, role: role)
        var settable = DarwinBoolean(false)
        let canSetValue = !secure && AXUIElementIsAttributeSettable(element, kAXValueAttribute as CFString, &settable) == .success && settable.boolValue
        var actions: CFArray?
        let supportedActions = AXUIElementCopyActionNames(element, &actions) == .success
            ? (actions as? [String] ?? []).filter { $0 == (kAXPressAction as String) }
            : []
        var node: [String: Any] = ["id": id, "parent": parent, "role": role,
                                   "enabled": boolAttribute(element, kAXEnabledAttribute as CFString),
                                   "settable": canSetValue, "actions": supportedActions]
        if let label, !label.isEmpty { node["label"] = label }
        if let value, !value.isEmpty { node["value"] = String(value.prefix(500)) }
        if secure { node["secure"] = true }
        nodes.append(node)
        elements[id] = element
        guard depth < maxDepth, nodes.count < maxNodes,
              let children = children(of: element) else { return }
        for (index, child) in children.prefix(80).enumerated() {
            walk(child, id: "\(id).\(index)", parent: id, depth: depth + 1, into: &nodes, elements: &elements)
            if nodes.count >= maxNodes { break }
        }
    }

    private static func act(_ action: String, on element: AXUIElement, value: String?) throws -> [String: Any] {
        let role = stringAttribute(element, kAXRoleAttribute as CFString) ?? "unknown"
        let secure = role == (kAXTextFieldRole as String) && stringAttribute(element, kAXSubroleAttribute as CFString) == (kAXSecureTextFieldSubrole as String)
        switch action {
        case "press":
            var actions: CFArray?
            guard AXUIElementCopyActionNames(element, &actions) == .success,
                  (actions as? [String] ?? []).contains(kAXPressAction as String) else {
                throw MacRemoteSupportError.malformed("This element does not support a press action")
            }
            let error = AXUIElementPerformAction(element, kAXPressAction as CFString)
            guard error == .success else { throw MacRemoteSupportError.permission("macOS could not perform this app control action (Accessibility error \(error.rawValue)).") }
            return ["status": "pressed", "role": role]
        case "set_value":
            guard !secure, let value, value.count <= 1000 else {
                throw MacRemoteSupportError.malformed("Text is too long or the target is a secure field")
            }
            var settable = DarwinBoolean(false)
            guard AXUIElementIsAttributeSettable(element, kAXValueAttribute as CFString, &settable) == .success, settable.boolValue else {
                throw MacRemoteSupportError.malformed("This element does not expose a writable value")
            }
            let error = AXUIElementSetAttributeValue(element, kAXValueAttribute as CFString, value as CFString)
            guard error == .success else { throw MacRemoteSupportError.permission("macOS could not set this app control value (Accessibility error \(error.rawValue)).") }
            return ["status": "value_set", "role": role]
        default: throw MacRemoteSupportError.malformed("Unsupported Accessibility action")
        }
    }

    private static func readableValue(_ element: AXUIElement, role: String) -> String? {
        guard [kAXStaticTextRole as String, kAXTextFieldRole as String, kAXTextAreaRole as String,
               kAXButtonRole as String, kAXCheckBoxRole as String, kAXRadioButtonRole as String,
               kAXPopUpButtonRole as String, kAXComboBoxRole as String].contains(role) else { return nil }
        return stringAttribute(element, kAXValueAttribute as CFString)
    }

    private static func children(of element: AXUIElement) -> [AXUIElement]? {
        var value: CFTypeRef?
        guard AXUIElementCopyAttributeValue(element, kAXChildrenAttribute as CFString, &value) == .success else { return nil }
        return value as? [AXUIElement]
    }

    private static func stringAttribute(_ element: AXUIElement, _ name: CFString) -> String? {
        var value: CFTypeRef?
        guard AXUIElementCopyAttributeValue(element, name, &value) == .success else { return nil }
        return value as? String
    }

    private static func boolAttribute(_ element: AXUIElement, _ name: CFString) -> Bool {
        var value: CFTypeRef?
        guard AXUIElementCopyAttributeValue(element, name, &value) == .success else { return false }
        return (value as? NSNumber)?.boolValue ?? false
    }
}
