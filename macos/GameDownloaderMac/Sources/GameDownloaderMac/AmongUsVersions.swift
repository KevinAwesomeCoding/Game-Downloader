import Foundation

struct AmongUsVersion: Codable, Hashable, Identifiable {
    let version: String
    let url: String
    let size: Int64?
    var id: String { url }
}

struct AmongUsVersions: Decodable {
    let latestVersionURL: String
    let repositories: [String]
    let lastKnownLatest: String
    let versions: [AmongUsVersion]

    enum CodingKeys: String, CodingKey {
        case latestVersionURL = "latest_version_url"
        case repositories, versions
        case lastKnownLatest = "last_known_latest"
    }

    static func bundled() -> AmongUsVersions? {
        guard let url = AppResources.bundle.url(forResource: "among_us_versions", withExtension: "json", subdirectory: "Resources"),
              let data = try? Data(contentsOf: url) else { return nil }
        return try? JSONDecoder().decode(Self.self, from: data)
    }

    private struct Release: Decodable {
        struct Asset: Decodable { let name: String; let browser_download_url: String; let size: Int64? }
        let tag_name: String
        let draft: Bool
        let prerelease: Bool
        let assets: [Asset]
    }

    struct Result {
        let versions: [AmongUsVersion]
        let latest: String
        let verified: Bool
        let partial: Bool
    }

    func refresh() async -> Result {
        var found: [AmongUsVersion] = []
        var partial = false
        for repo in repositories {
            do {
                let data = try await Self.get("https://api.github.com/repos/\(repo)/releases?per_page=100")
                let releases = try JSONDecoder().decode([Release].self, from: data)
                for release in releases where !release.draft && !release.prerelease {
                    let tag = release.tag_name
                    guard !tag.isEmpty, tag.range(of: #"^[A-Za-z0-9._-]+$"#, options: .regularExpression) != nil else { continue }
                    let expected = "https://github.com/\(repo)/releases/download/\(tag)/app.zip"
                    for asset in release.assets where asset.name == "app.zip" && asset.browser_download_url == expected {
                        found.append(AmongUsVersion(version: tag, url: expected, size: asset.size))
                    }
                }
            } catch {
                partial = true
                found += versions.filter { $0.url.hasPrefix("https://github.com/\(repo)/") }
            }
        }
        if let data = try? await Self.get(latestVersionURL),
           let latest = String(data: data, encoding: .utf8)?.trimmingCharacters(in: .whitespacesAndNewlines), !latest.isEmpty {
            return Result(versions: found, latest: latest, verified: true, partial: partial)
        }
        return Result(versions: found, latest: lastKnownLatest, verified: false, partial: partial)
    }

    private static func get(_ value: String) async throws -> Data {
        guard let url = URL(string: value), url.scheme == "https" else { throw URLError(.badURL) }
        var request = URLRequest(url: url)
        request.timeoutInterval = 10
        request.setValue("GameInstaller", forHTTPHeaderField: "User-Agent")
        let (data, response) = try await URLSession.shared.data(for: request)
        guard let response = response as? HTTPURLResponse, (200..<300).contains(response.statusCode) else { throw URLError(.badServerResponse) }
        return data
    }
}
