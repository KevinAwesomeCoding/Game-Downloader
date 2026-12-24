#!/bin/bash
set -euo pipefail

readonly ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
readonly PROJECT="$ROOT/macos/GameDownloaderMac"
readonly RESOURCES="$PROJECT/Sources/GameDownloaderMac/Resources"
readonly PRODUCT="GameDownloaderMac"
readonly APP_DISPLAY_NAME="${APP_DISPLAY_NAME:-Game Installer Preview}"
# Give the remote-support preview a distinct bundle identifier. Dozens of
# preserved ad-hoc preview backups use the former identifier, so the matching
# display name alone cannot identify the current build in macOS privacy settings.
# Ad-hoc signing still binds TCC to this build's CDHash; rebuilds need a new grant.
readonly APP_BUNDLE_IDENTIFIER="${APP_BUNDLE_IDENTIFIER:-com.kevinawesomecoding.GameInstallerPreview.RemoteAssistance}"
if [[ -n "${APP_SIGNING_IDENTITY:-}" ]]; then
  signing_identity="$APP_SIGNING_IDENTITY"
else
  available_identities="$(security find-identity -v -p codesigning 2>/dev/null || true)"
  signing_identity="$(printf '%s\n' "$available_identities" | sed -nE '/Apple Development:/ { s/^[[:space:]]*[0-9]+\) ([[:xdigit:]]{40}).*/\1/p; q; }')"
  if [[ -z "$signing_identity" ]]; then
    signing_identity="$(printf '%s\n' "$available_identities" | sed -nE '/Developer ID Application:/ { s/^[[:space:]]*[0-9]+\) ([[:xdigit:]]{40}).*/\1/p; q; }')"
  fi
  if [[ -z "$signing_identity" ]]; then
    signing_identity="-"
  else
    printf '%s\n' 'Automatically selected a stable Apple code-signing identity from the login keychain.'
  fi
fi
readonly APP_SIGNING_IDENTITY="$signing_identity"
readonly DESTINATION="${APP_DESTINATION:-$HOME/Applications/$APP_DISPLAY_NAME.app}"

# Moving a running app bundle out of the way changes the path macOS associates
# with TCC prompts. Previous ad-hoc builds also share the bundle ID but have a
# different CDHash, so keeping them as .app bundles in Applications can make
# System Settings offer a grant for the wrong build. Preserve backups outside
# Applications without an .app suffix. Refuse before doing any build work if a
# current or preserved preview is still running.
app_executable="$DESTINATION/Contents/MacOS/$PRODUCT"
previous_preview_prefix="$HOME/Applications/.previous-game-installer-preview-"
previous_preview_suffix=".app/Contents/MacOS/$PRODUCT"
backup_preview_prefix="$HOME/Library/Application Support/Game Installer Preview/Previous Builds/Game Installer Preview-"
backup_preview_suffix=".app-backup/Contents/MacOS/$PRODUCT"
running_pids=""
while IFS= read -r process_line; do
  read -r process_pid process_command <<< "$process_line"
  case "$process_command" in
    "$app_executable"|"$app_executable "*|"$previous_preview_prefix"*"$previous_preview_suffix"|"$previous_preview_prefix"*"$previous_preview_suffix "*|"$backup_preview_prefix"*"$backup_preview_suffix"|"$backup_preview_prefix"*"$backup_preview_suffix "*)
      running_pids+=" ${process_pid}"
      ;;
  esac
done < <(ps -axo pid=,command=)
if [[ -n "$running_pids" ]]; then
  printf 'Cannot rebuild while a Game Installer Preview process is running (PID%s). Quit every preview window first so macOS permissions stay attached to the installed app path.\n' \
    "$running_pids" >&2
  exit 1
fi

printf 'Preview bundle identifier: %s\n' "$APP_BUNDLE_IDENTIFIER"
printf 'Preview code signing identity: %s\n' "$APP_SIGNING_IDENTITY"
if [[ "$APP_SIGNING_IDENTITY" == "-" ]]; then
  printf '%s\n' 'Warning: ad-hoc signing binds the designated requirement to this exact build. macOS privacy grants may not carry over after rebuilding; grant the current app entry, not a preserved .previous build.' >&2
fi

mkdir -p "$RESOURCES"
if [[ ! -x "$RESOURCES/HighballHelper/highball" ]] ||
   ! cmp -s "$ROOT/macos/highball-steam-0.10.26.patch" "$RESOURCES/HighballHelper/highball-steam-0.10.26.patch"; then
  bash "$ROOT/macos/package_highball_helper.sh"
fi
cp "$ROOT/games.json" "$RESOURCES/games.json"
cp "$ROOT/among_us_versions.json" "$RESOURCES/among_us_versions.json"
cp "$ROOT/spikes/highball/readiness.py" "$RESOURCES/readiness.py"
cp "$ROOT/spikes/highball/probe.py" "$RESOURCES/probe.py"
mkdir -p "$RESOURCES/Backend"
cp "$ROOT/macos/backend/"*.py "$RESOURCES/Backend/"
cp "$ROOT/download_support.py" "$ROOT/host_resolver_client.py" "$RESOURCES/Backend/"
python3 "$ROOT/tools/build_host_helper.py"
mkdir -p "$RESOURCES/Backend/HostResolver"
cp -R "$ROOT/build/host-resolver/HostResolver/." "$RESOURCES/Backend/HostResolver/"
cp "$ROOT/macos/backend/recipes.json" "$RESOURCES/Backend/recipes.json"
mkdir -p "$RESOURCES/Backend/HighballRecipes"
cp "$ROOT/macos/backend/HighballRecipes/"*.json "$RESOURCES/Backend/HighballRecipes/"

# The Needle save fix is build-specific. Keep its binary payload out of the
# source tree and stage it only when a local diagnostic backup is available.
# Public release builds omit this optional game patch when the payloads are
# unavailable; other games and the rest of the Needle recipe still ship.
python3 - "$ROOT" "$RESOURCES/Backend" <<'PY'
import hashlib
import json
import os
import shutil
import sys
from pathlib import Path

root, backend = map(Path, sys.argv[1:])
recipe_path = backend / "recipes.json"
catalog = json.loads(recipe_path.read_text(encoding="utf-8"))
delta = catalog.get("deltas", {}).get("needle-in-a-haystack")
if not isinstance(delta, dict):
    raise SystemExit("Needle recipe delta is missing or invalid.")
specs = list(delta.get("setupFiles", [])) + list(delta.get("managedPatches", []))
source_dir = Path(os.environ.get(
    "NEEDLE_PATCH_SOURCE_DIR",
    Path.home() / "Library/Application Support/Game-Downloader/Diagnostics/Needle-20261026-194923",
))
source_by_name = {
    "NeedleHighballIO.dll": "NeedleHighballIO.dll",
    "Assembly-CSharp.fixed.dll": "Assembly-CSharp.fixed.dll",
}
sources = []
for spec in specs:
    asset = Path(spec["assetPath"])
    filename = source_by_name.get(asset.name)
    if not filename or asset.parts[:2] != ("Patches", "needle"):
        raise SystemExit(f"Unexpected Needle patch asset path: {asset}")
    source = source_dir / filename
    if not source.is_file():
        delta.pop("setupFiles", None)
        delta.pop("managedPatches", None)
        recipe_path.write_text(json.dumps(catalog, indent=2) + "\n", encoding="utf-8")
        print("Needle local patch payloads are unavailable; excluded them from this app bundle.")
        break
    expected = spec["sha256"] if "sha256" in spec else spec["patchedSha256"]
    actual = hashlib.sha256(source.read_bytes()).hexdigest()
    if actual != expected.lower():
        raise SystemExit(f"Needle patch asset hash mismatch for {source.name}: {actual}")
    sources.append((source, backend / asset, actual, asset))
else:
    for source, target, actual, asset in sources:
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
        print(f"Staged verified Needle patch asset: {asset} ({actual})")
PY

# Build the free, official RARLAB UnRAR extractor. Unlike unar, it follows
# encrypted RAR5 volume sets as a single archive when started from volume 1.
readonly UNRAR_VERSION="7.3.1"
readonly UNRAR_SOURCE_SHA256="634900842a3737d9cc15bbcc71d4c74cc713437e0bca296a573424fe5f2660ab"
unrar_build="$(mktemp -d "${TMPDIR:-/tmp}/game-installer-unrar.XXXXXX")"
curl -fL --retry 2 -o "$unrar_build/unrar-source.tar.gz" \
  "https://www.rarlab.com/rar/unrarsrc-${UNRAR_VERSION}.tar.gz"
printf '%s  %s\n' "$UNRAR_SOURCE_SHA256" "$unrar_build/unrar-source.tar.gz" | shasum -a 256 -c -
tar -xzf "$unrar_build/unrar-source.tar.gz" -C "$unrar_build"
make -C "$unrar_build/unrar" -j"$(sysctl -n hw.ncpu)"
mkdir -p "$RESOURCES/Backend/Tools"
install -m 755 "$unrar_build/unrar/unrar" "$RESOURCES/Backend/Tools/unrar"
install -m 644 "$unrar_build/unrar/license.txt" "$RESOURCES/Backend/Tools/unrar-license.txt"
install -m 644 "$unrar_build/unrar/acknow.txt" "$RESOURCES/Backend/Tools/unrar-acknowledgements.txt"
rm -rf "$unrar_build"

# Bundle the official universal 7-Zip console tool for RAR and 7z archives.
# The upstream macOS archive contains one arm64+x86_64 universal executable.
readonly SEVENZIP_VERSION="26.05"
readonly SEVENZIP_SHA256="12ef6830317743cfd3f0ab1724bde43fcc270d8b6d8564f8c12c2a2b7f993570"
sevenzip_build="$(mktemp -d "${TMPDIR:-/tmp}/game-installer-7zip.XXXXXX")"
curl -fL --retry 2 -o "$sevenzip_build/7zip-mac.tar.xz" \
  "https://downloads.sourceforge.net/project/sevenzip/7-Zip/${SEVENZIP_VERSION}/7z${SEVENZIP_VERSION//./}-mac.tar.xz"
printf '%s  %s\n' "$SEVENZIP_SHA256" "$sevenzip_build/7zip-mac.tar.xz" | shasum -a 256 -c -
tar -xJf "$sevenzip_build/7zip-mac.tar.xz" -C "$sevenzip_build" 7zz License.txt
for arch in arm64 x86_64; do
  lipo "$sevenzip_build/7zz" -verify_arch "$arch"
done
install -m 755 "$sevenzip_build/7zz" "$RESOURCES/Backend/Tools/7zz"
install -m 644 "$sevenzip_build/License.txt" "$RESOURCES/Backend/Tools/7zip-license.txt"
rm -rf "$sevenzip_build"

swift build --package-path "$PROJECT" -c release --product "$PRODUCT"

binary="$PROJECT/.build/release/$PRODUCT"
resource_bundle="$PROJECT/.build/release/${PRODUCT}_${PRODUCT}.bundle"
if [[ ! -x "$binary" || ! -d "$resource_bundle" ]]; then
  echo "The Swift build did not produce the app executable and resource bundle." >&2
  exit 2
fi
# SwiftPM's resource bundle layout varies by toolchain. Older releases put
# resources directly under Resources/; the current Xcode toolchain emits a
# CFBundle-style Contents/Resources/Resources tree. Use the actual resource
# root so bundled helper validation and signing work with either layout.
if [[ -d "$resource_bundle/Resources" ]]; then
  resource_root="$resource_bundle/Resources"
elif [[ -d "$resource_bundle/Contents/Resources/Resources" ]]; then
  resource_root="$resource_bundle/Contents/Resources/Resources"
else
  echo "The SwiftPM resource bundle has an unsupported layout: $resource_bundle" >&2
  exit 2
fi

helper_resource="$resource_root/HighballHelper"
if [[ -d "$helper_resource" ]]; then
  helper_binary="$helper_resource/highball"
  if [[ ! -x "$helper_binary" ]]; then
    echo "The bundled Highball helper is not executable." >&2
    exit 2
  fi
  "$helper_binary" steam launch --help >/dev/null
  "$helper_binary" steam game --help >/dev/null
  # This bundled helper isn't the TCC-facing app identity. Keep its valid
  # upstream/ad-hoc signature; use an ad-hoc signature only if it is unsigned
  # or invalid. The outer Game Installer bundle is signed with the selected
  # Apple Development identity below.
  if ! codesign --verify --strict "$helper_binary" >/dev/null 2>&1; then
    codesign --force --sign - "$helper_binary"
  fi
  codesign --verify --strict "$helper_binary"
  python3 - "$helper_binary" "$helper_resource/build-manifest.json" "$APP_SIGNING_IDENTITY" <<'PY'
import hashlib
import json
import sys
from pathlib import Path

binary = Path(sys.argv[1])
manifest = {
    "schema_version": 1,
    "highball_version": "0.10.26",
    "source_commit": "dbc36ebc67f75944fce0dd7994b060dcd68a67d1",
    "steam_integration": "steam-path-v1",
    "source_patch_sha256": hashlib.sha256((binary.parent / "highball-steam-0.10.26.patch").read_bytes()).hexdigest(),
    "binary_sha256": hashlib.sha256(binary.read_bytes()).hexdigest(),
    "build": "SwiftPM release build from pinned upstream source plus highball-steam-0.10.26.patch",
    "signature": "ad-hoc; no Developer ID" if sys.argv[3] == "-" else f"codesign identity: {sys.argv[3]}",
}
Path(sys.argv[2]).write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
PY
fi

unrar_resource="$resource_root/Backend/Tools/unrar"
if [[ ! -x "$unrar_resource" ]]; then
  echo "The bundled UnRAR extraction helper is missing." >&2
  exit 2
fi
if ! codesign --verify --strict "$unrar_resource" >/dev/null 2>&1; then
  codesign --force --sign - "$unrar_resource"
fi
codesign --verify --strict "$unrar_resource"
sevenzip_resource="$resource_root/Backend/Tools/7zz"
if [[ ! -x "$sevenzip_resource" ]]; then
  echo "The bundled 7-Zip extraction helper is missing." >&2
  exit 2
fi
if ! codesign --verify --strict "$sevenzip_resource" >/dev/null 2>&1; then
  codesign --force --sign - "$sevenzip_resource"
fi
codesign --verify --strict "$sevenzip_resource"

# Sign nested helper binaries before the outer app; Chromium's headless shell
# and the frozen Python helper each include their own native libraries.
python3 - "$resource_root/Backend/HostResolver" "$APP_SIGNING_IDENTITY" "$RESOURCES/Backend/HostResolver" <<'PY'
from pathlib import Path
import shutil, subprocess, sys
root = Path(sys.argv[1])
source_root = Path(sys.argv[3])
for path in sorted(root.rglob("*"), key=lambda p: len(p.parts), reverse=True):
    if path.is_file() and not path.is_symlink():
        with path.open("rb") as stream:
            magic = stream.read(4)
        if magic in (b"\xcf\xfa\xed\xfe", b"\xce\xfa\xed\xfe", b"\xca\xfe\xba\xbe", b"\xbe\xba\xfe\xca"):
            if subprocess.run(["codesign", "--verify", "--strict", str(path)],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0:
                continue
            source = source_root / path.relative_to(root)
            if source.is_file() and not source.is_symlink():
                shutil.copy2(source, path)
                if subprocess.run(["codesign", "--verify", "--strict", str(path)],
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0:
                    continue
            # The containing app is signed with the developer identity below.
            # Nested support binaries only need a valid signature for deep
            # bundle verification, so don't consume private-key approvals.
            command = ["codesign", "--force", "--sign", "-", str(path)]
            result = subprocess.run(command, check=False, capture_output=True, text=True)
            if result.returncode:
                # Some linker-signed Mach-O dylibs use a minimal signature that
                # codesign cannot replace in place. Remove only that signature,
                # then apply the preview identity like the other nested binaries.
                subprocess.run(["codesign", "--remove-signature", str(path)], check=False,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                subprocess.run(command, check=True)
PY

mkdir -p "$HOME/Applications" "$(dirname "$DESTINATION")"
stage="$(mktemp -d "$HOME/Applications/.game-installer-preview.XXXXXX")"
cleanup() {
python3 - "$stage" <<'PY'
from pathlib import Path
import shutil, sys
p=Path(sys.argv[1]).resolve()
apps=(Path.home()/"Applications").resolve()
if p.parent==apps and p.name.startswith(".game-installer-preview.") and p.exists():
    shutil.rmtree(p)
PY
}
trap cleanup EXIT
mkdir -p "$stage/Contents/MacOS" "$stage/Contents/Resources"
cp "$ROOT/assets/icons/game-installer.icns" "$stage/Contents/Resources/GameInstaller.icns"
install -m 755 "$binary" "$stage/Contents/MacOS/$PRODUCT"
ditto "$resource_bundle" "$stage/Contents/Resources/${PRODUCT}_${PRODUCT}.bundle"

python3 - "$stage/Contents/Info.plist" <<'PY'
import plistlib,sys
import os
info={
    "CFBundleName":os.environ.get("APP_DISPLAY_NAME", "Game Installer Preview"),
    "CFBundleDisplayName":os.environ.get("APP_DISPLAY_NAME", "Game Installer Preview"),
    "CFBundleIdentifier":os.environ.get("APP_BUNDLE_IDENTIFIER", "com.kevinawesomecoding.GameInstallerPreview.RemoteAssistance"),
    "CFBundleExecutable":"GameDownloaderMac",
    "CFBundleIconFile":"GameInstaller.icns",
    "CFBundlePackageType":"APPL",
    "CFBundleShortVersionString":os.environ.get("RELEASE_VERSION", "0.1.0"),
    "CFBundleVersion":"1",
    "LSMinimumSystemVersion":"14.0",
    "NSHighResolutionCapable":True,
    "NSScreenCaptureUsageDescription":"Game Installer captures a selected window or display only during a remote assistance session that you start and approve.",
}
with open(sys.argv[1],"wb") as f: plistlib.dump(info,f)
PY

codesign --force --sign "$APP_SIGNING_IDENTITY" "$stage"
codesign --verify --deep --strict "$stage"
codesign --display --requirements - "$stage" 2>&1

backup=""
if [[ -e "$DESTINATION" ]]; then
  backup_dir="$HOME/Library/Application Support/Game Installer Preview/Previous Builds"
  mkdir -p "$backup_dir"
  backup="$backup_dir/Game Installer Preview-$(date -u +%Y%m%dT%H%M%SZ).app-backup"
  mv "$DESTINATION" "$backup"
  printf 'Previous preview preserved at %s\n' "$backup"
fi
if ! mv "$stage" "$DESTINATION"; then
  if [[ -n "$backup" ]]; then mv "$backup" "$DESTINATION"; fi
  echo "Could not install preview into $DESTINATION." >&2
  exit 1
fi
stage=""
printf 'Built Mac app at %s\n' "$DESTINATION"
