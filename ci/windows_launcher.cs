using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using System.Windows.Forms;

internal static class Launcher
{
    private static volatile Process startingProcess;
    private static volatile bool stopSplash;

    private static void ShowSplash()
    {
        var watch = Stopwatch.StartNew();
        using (var form = new Form())
        using (var timer = new System.Windows.Forms.Timer()) {
            form.Text = "Game Installer";
            form.StartPosition = FormStartPosition.CenterScreen;
            form.FormBorderStyle = FormBorderStyle.FixedDialog;
            form.MaximizeBox = false;
            form.MinimizeBox = false;
            form.ControlBox = false;
            form.ClientSize = new System.Drawing.Size(400, 125);
            form.BackColor = System.Drawing.Color.FromArgb(18, 25, 39);
            var label = new Label { Dock = DockStyle.Fill, TextAlign = System.Drawing.ContentAlignment.MiddleCenter,
                ForeColor = System.Drawing.Color.White, Font = new System.Drawing.Font("Segoe UI", 11),
                Text = "Opening Game Installer...\nPlease wait." };
            form.Controls.Add(label);
            timer.Interval = 250;
            timer.Tick += delegate {
                label.Text = "Opening Game Installer...\n" + (int)watch.Elapsed.TotalSeconds + " seconds elapsed\nPlease wait; you don't need to open it again.";
                Process child = startingProcess;
                if (stopSplash) { form.Close(); return; }
                if (child != null) {
                    try { child.Refresh(); if (child.HasExited || child.MainWindowHandle != IntPtr.Zero) form.Close(); }
                    catch (InvalidOperationException) { form.Close(); }
                }
            };
            timer.Start();
            Application.Run(form);
        }
    }

    private static bool IsCacheDirectory(string name)
    {
        if (name.Length != 16) return false;
        foreach (char character in name) {
            if (!((character >= '0' && character <= '9') ||
                  (character >= 'a' && character <= 'f'))) return false;
        }
        return true;
    }

    private static HashSet<string> ActiveCacheDirectories(string root, out bool complete)
    {
        var active = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        complete = true;
        string prefix = Path.GetFullPath(root).TrimEnd(Path.DirectorySeparatorChar,
            Path.AltDirectorySeparatorChar) + Path.DirectorySeparatorChar;
        foreach (Process process in Process.GetProcesses()) {
            try {
                if (!String.Equals(process.ProcessName, "GameInstaller",
                        StringComparison.OrdinalIgnoreCase)) continue;
                string executable = process.MainModule.FileName;
                if (String.IsNullOrEmpty(executable)) continue;
                executable = Path.GetFullPath(executable);
                if (!executable.StartsWith(prefix, StringComparison.OrdinalIgnoreCase)) continue;
                string directory = Path.GetDirectoryName(executable);
                if (directory != null && String.Equals(Path.GetDirectoryName(directory),
                        prefix.TrimEnd(Path.DirectorySeparatorChar), StringComparison.OrdinalIgnoreCase))
                    active.Add(directory);
            } catch (Exception) {
                // If a running installer cannot be inspected, skip pruning so
                // its loaded cache files are never partially removed.
                complete = false;
            } finally {
                process.Dispose();
            }
        }
        return active;
    }

    private static bool RepairPinnedTaskbarLinks(string root, string launcher)
    {
        string root64 = Convert.ToBase64String(Encoding.UTF8.GetBytes(Path.GetFullPath(root)));
        string launcher64 = Convert.ToBase64String(Encoding.UTF8.GetBytes(Path.GetFullPath(launcher)));
        string script = @"
$ErrorActionPreference = 'Stop'
$root = [IO.Path]::GetFullPath([Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('ROOT64'))).TrimEnd('\', '/') + '\'
$launcher = [IO.Path]::GetFullPath([Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('LAUNCHER64')))
$pinned = [Environment]::GetFolderPath([Environment+SpecialFolder]::ApplicationData) + '\Microsoft\Internet Explorer\Quick Launch\User Pinned\TaskBar'
if (Test-Path -LiteralPath $pinned) {
    $shell = New-Object -ComObject WScript.Shell
    foreach ($file in Get-ChildItem -LiteralPath $pinned -Filter '*.lnk' -File) {
        $shortcut = $shell.CreateShortcut($file.FullName)
        if (-not $shortcut.TargetPath) { continue }
        $target = [IO.Path]::GetFullPath($shortcut.TargetPath)
        if ($target.StartsWith($root, [StringComparison]::OrdinalIgnoreCase) -and
            [IO.Path]::GetFileName($target) -ieq 'GameInstaller.exe') {
            $shortcut.TargetPath = $launcher
            $shortcut.WorkingDirectory = [IO.Path]::GetDirectoryName($launcher)
            $shortcut.IconLocation = $launcher + ',0'
            $shortcut.Save()
        }
    }
}
".Replace("ROOT64", root64).Replace("LAUNCHER64", launcher64);
        string encoded = Convert.ToBase64String(Encoding.Unicode.GetBytes(script));
        var start = new ProcessStartInfo("powershell.exe", "-NoLogo -NoProfile -NonInteractive -WindowStyle Hidden -EncodedCommand " + encoded)
        {
            UseShellExecute = false,
            CreateNoWindow = true
        };
        try {
            using (Process process = Process.Start(start)) {
                if (process == null) return false;
                if (!process.WaitForExit(15000)) {
                    process.Kill();
                    return false;
                }
                return process.ExitCode == 0;
            }
        } catch (Exception) {
            return false;
        }
    }

    private static void PruneCache(string root, string currentTarget, string launcher)
    {
        // User-pinned shortcuts may point at the versioned extracted exe. Move
        // those links to the stable launcher before pruning that cache folder.
        if (!RepairPinnedTaskbarLinks(root, launcher)) return;
        bool processListComplete;
        HashSet<string> active = ActiveCacheDirectories(root, out processListComplete);
        if (!processListComplete) return;
        string current = Path.GetFullPath(currentTarget);
        string[] directories;
        try { directories = Directory.GetDirectories(root); }
        catch (IOException) { return; }
        catch (UnauthorizedAccessException) { return; }
        foreach (string directory in directories) {
            try {
                string name = Path.GetFileName(directory);
                if ((File.GetAttributes(directory) & FileAttributes.ReparsePoint) != 0 ||
                    !IsCacheDirectory(name) ||
                    String.Equals(Path.GetFullPath(directory), current, StringComparison.OrdinalIgnoreCase) ||
                    active.Contains(Path.GetFullPath(directory))) continue;
                Directory.Delete(directory, true);
            } catch (IOException) {
                // A locked or partially inaccessible entry is retried next launch.
            } catch (UnauthorizedAccessException) {
                // Do not prevent the current build from starting.
            }
        }
    }

    [STAThread]
    private static int Main(string[] args)
    {
        bool diagnostic = args.Length == 1 && args[0] == "--check-download-browser";
        if (!diagnostic) {
            var splashThread = new Thread(ShowSplash);
            splashThread.IsBackground = false;
            splashThread.SetApartmentState(ApartmentState.STA);
            splashThread.Start();
        }
        try {
            string launcher = Assembly.GetExecutingAssembly().Location;
            string root = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "GI");
            Directory.CreateDirectory(root);
            string key;
            using (var input = Assembly.GetExecutingAssembly().GetManifestResourceStream("app.zip"))
            using (var sha = SHA256.Create())
                key = BitConverter.ToString(sha.ComputeHash(input)).Replace("-", "").ToLowerInvariant();
            string target = Path.Combine(root, key.Substring(0, 16));
            string exe = Path.Combine(target, "GameInstaller.exe");
            // A shared mutex serializes extraction and pruning across different
            // packaged builds, whose cache keys are intentionally different.
            using (var mutex = new Mutex(false, "Local\\GameInstallerCache")) {
                bool locked = false;
                try {
                    try { locked = mutex.WaitOne(TimeSpan.FromMinutes(5)); }
                    catch (AbandonedMutexException) { locked = true; }
                    if (!locked) throw new IOException("Timed out preparing the application cache.");
                    if (!File.Exists(Path.Combine(target, ".complete")) || !File.Exists(exe)) {
                        string temp = Path.Combine(root, Guid.NewGuid().ToString("N").Substring(0, 16));
                        Directory.CreateDirectory(temp);
                        try {
                            using (var stream = Assembly.GetExecutingAssembly().GetManifestResourceStream("app.zip"))
                            using (var zip = new ZipArchive(stream, ZipArchiveMode.Read))
                                zip.ExtractToDirectory(temp);
                            if (!File.Exists(Path.Combine(temp, "GameInstaller.exe"))) throw new IOException("Application is missing from the package.");
                            File.WriteAllText(Path.Combine(temp, ".complete"), key);
                            if (Directory.Exists(target)) Directory.Delete(target, true);
                            Directory.Move(temp, target);
                        } finally { if (Directory.Exists(temp)) Directory.Delete(temp, true); }
                    }
                    // Each launcher package has a new hash directory. Keep the
                    // one we are about to run and any older build still in use;
                    // stale and abandoned package copies are removed here.
                    if (!diagnostic) {
                        try { PruneCache(root, target, launcher); }
                        catch (Exception) { /* Cache cleanup must never block startup. */ }
                    }
                } finally { if (locked) mutex.ReleaseMutex(); }
            }
            var info = new ProcessStartInfo(exe);
            info.UseShellExecute = false;
            info.WorkingDirectory = Path.GetDirectoryName(launcher);
            info.EnvironmentVariables["GAMEINSTALLER_LAUNCHER"] = launcher;
            // Only this internal diagnostic has arguments; normal launch has none.
            if (args.Length == 1 && args[0] == "--check-download-browser") info.Arguments = args[0];
            var child = Process.Start(info);
            startingProcess = child;
            if (args.Length == 1 && args[0] == "--check-download-browser") { child.WaitForExit(); return child.ExitCode; }
            return 0;
        } catch (Exception error) {
            stopSplash = true;
            MessageBox.Show("Game Installer could not start: " + error.Message, "Game Installer", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
    }
}
