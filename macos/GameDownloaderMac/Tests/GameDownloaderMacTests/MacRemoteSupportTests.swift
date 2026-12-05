import XCTest
@testable import GameDownloaderMac

final class MacRemoteSupportTests: XCTestCase {
    func testAssistancePermissionsMapToIndependentRelayGrants() {
        let grants = MacSupportGrants(screen: true, diagnostics: false, shell: true, input: false)
        XCTAssertEqual(grants.relayValue, [
            "screen": true, "commands": false, "repair": true, "control": false,
        ])
    }

    func testDiagnosticsReportUsesRelaySchemaAndOmitsLogsByDefault() throws {
        let target = MacSupportTarget(id: "fixture-game", name: "Fixture Game", installFolder: nil)
        let report = MacSupportReportBuilder.make(target: target, includeLogs: false,
                                                  now: Date(timeIntervalSince1970: 1_700_000_000))
        XCTAssertEqual(report["schema_version"] as? Int, 1)
        XCTAssertNil(report["app_logs"])
        let game = try XCTUnwrap(report["game"] as? [String: Any])
        XCTAssertEqual(game["id"] as? String, "fixture-game")
        XCTAssertEqual(game["name"] as? String, "Fixture Game")
        XCTAssertEqual(game["install_folder_found"] as? Bool, false)
        let system = try XCTUnwrap(report["system"] as? [String: Any])
        XCTAssertTrue((system["os"] as? String)?.contains("macOS") == true)
        XCTAssertNotNil(system["architecture"])
        let crashFiles = try XCTUnwrap(report["crash_dumps"] as? [[String: Any]])
        XCTAssertLessThanOrEqual(crashFiles.count, 5)
        XCTAssertTrue(crashFiles.allSatisfy { $0["contents_included"] as? Bool == false })
    }

    func testExplicitLogOptInAddsOnlyBoundedManagedLogs() throws {
        let target = MacSupportTarget.thisMac
        let report = MacSupportReportBuilder.make(target: target, includeLogs: true)
        let logs = try XCTUnwrap(report["app_logs"] as? [String: String])
        XCTAssertEqual(Set(logs.keys), ["installer", "updater"])
        XCTAssertLessThanOrEqual(logs["installer"]?.utf8.count ?? 0, 48 * 1024)
        XCTAssertEqual(logs["updater"], "")
    }

    func testRelayClientRejectsNonLocalHttp() {
        XCTAssertThrowsError(try MacRelayClient("http://example.com"))
        XCTAssertNoThrow(try MacRelayClient("http://127.0.0.1:8765"))
        XCTAssertNoThrow(try MacRelayClient("https://relay.example.test"))
    }
}
