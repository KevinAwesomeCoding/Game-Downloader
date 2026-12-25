import Foundation
import XCTest
@testable import GameDownloaderMac

final class AmongUsVersionTests: XCTestCase {
    func testBundledVersionsHaveLatest() throws {
        let catalog = try XCTUnwrap(AmongUsVersions.bundled())
        XCTAssertTrue(catalog.versions.contains { $0.version == catalog.lastKnownLatest })
        XCTAssertGreaterThan(catalog.versions.count, 1)
    }

    func testNormalVersionHasIndependentIdentityAndNoModdedRepairs() throws {
        let data = #"{"id":"among-us","name":"Among Us","zipUrl":"https://example.com/mod.zip","fixZipUrl":"https://example.com/fix.zip","updateZipUrl":"https://example.com/update.zip","version":"TOU"}"#.data(using: .utf8)!
        let game = try JSONDecoder().decode(Game.self, from: data)
        let version = AmongUsVersion(version: "19.1s", url: "https://example.com/app.zip", size: 1)
        let normal = try XCTUnwrap(game.amongUsNormalGame(version))
        XCTAssertEqual(normal.id, "among-us--normal--19.1s")
        XCTAssertEqual(normal.name, "Among Us")
        XCTAssertEqual(normal.zipURL, version.url)
        XCTAssertFalse(normal.hasFix)
        XCTAssertNil(normal.updateSource)
        XCTAssertEqual(game.id, "among-us")
    }

    func testCatalogEntrySplitsNormalAndModded() throws {
        let data = #"{"id":"among-us","name":"Among Us","zipUrl":"https://example.com/mod.zip","version":"TOU"}"#.data(using: .utf8)!
        let game = try JSONDecoder().decode(Game.self, from: data)
        let entries = game.separateAmongUsEntries()
        XCTAssertEqual(entries.map(\.id), ["among-us-normal", "among-us"])
        XCTAssertEqual(entries.map(\.name), ["Among Us", "Modded Among Us"])
        XCTAssertEqual(entries[1].zipURL, "https://example.com/mod.zip")
    }
}
