# Jarvis background app.
# Keeps the PC helper running (hidden), keeps Jarvis's own window open in Chrome so it can listen,
# and puts an icon in the taskbar tray: click it to show Jarvis, right-click for options.
# Started by Jarvis.vbs (no console window). -Minimized: start with the window minimised (at sign-in).

param([switch]$Minimized)

$ErrorActionPreference = 'Stop'
$dir  = Split-Path -Parent $MyInvocation.MyCommand.Path
$port = 8765
$url  = "http://localhost:$port/?app"
$log  = Join-Path $dir 'jarvis.log'

# If anything goes wrong while starting, write it to the log and say so on screen instead of failing silently.
trap {
    $why = "$($_.Exception.Message) (line $($_.InvocationInfo.ScriptLineNumber))"
    try { Add-Content $log ("{0}  startup error: {1}" -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $why) } catch {}
    try { Add-Type -AssemblyName System.Windows.Forms; [void][System.Windows.Forms.MessageBox]::Show("Jarvis couldn't start:`n`n$why", 'Jarvis', 'OK', 'Error') } catch {}
    exit 1
}

Add-Type -AssemblyName System.Windows.Forms, System.Drawing
Add-Type -Namespace JarvisApp -Name Win -MemberDefinition @'
public delegate bool EnumProc(System.IntPtr h, System.IntPtr l);
[System.Runtime.InteropServices.DllImport("user32.dll")] public static extern bool EnumWindows(EnumProc f, System.IntPtr l);
[System.Runtime.InteropServices.DllImport("user32.dll", CharSet = System.Runtime.InteropServices.CharSet.Unicode)]
public static extern int GetWindowText(System.IntPtr h, System.Text.StringBuilder s, int n);
[System.Runtime.InteropServices.DllImport("user32.dll", CharSet = System.Runtime.InteropServices.CharSet.Unicode)]
public static extern int GetClassName(System.IntPtr h, System.Text.StringBuilder s, int n);
[System.Runtime.InteropServices.DllImport("user32.dll")] public static extern bool ShowWindow(System.IntPtr h, int c);
[System.Runtime.InteropServices.DllImport("user32.dll")] public static extern bool IsIconic(System.IntPtr h);
[System.Runtime.InteropServices.DllImport("user32.dll")] public static extern bool IsWindowVisible(System.IntPtr h);
[System.Runtime.InteropServices.DllImport("user32.dll")] public static extern bool SetForegroundWindow(System.IntPtr h);
[System.Runtime.InteropServices.DllImport("user32.dll")] public static extern bool PostMessage(System.IntPtr h, uint m, System.IntPtr w, System.IntPtr l);
// Jarvis's window: a Chrome app window whose title is exactly "JARVIS" (a normal tab says "JARVIS - Google Chrome").
public static System.IntPtr FindJarvis() {
    System.IntPtr found = System.IntPtr.Zero;
    EnumWindows((h, l) => {
        var t = new System.Text.StringBuilder(64); GetWindowText(h, t, 64);
        if (t.ToString() != "JARVIS") return true;
        var c = new System.Text.StringBuilder(64); GetClassName(h, c, 64);
        if (!c.ToString().StartsWith("Chrome_WidgetWin")) return true;
        found = h; return false;
    }, System.IntPtr.Zero);
    return found;
}
'@

function Write-Log([string]$m) { try { Add-Content $log ("{0}  {1}" -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $m) } catch {} }

# ---------- one copy only: a second start just brings the window up ----------
$mutex = New-Object Threading.Mutex($false, 'Local\JarvisBackgroundApp')
if (-not $mutex.WaitOne(0)) {
    $h = [JarvisApp.Win]::FindJarvis()
    if ($h -ne [IntPtr]::Zero) { [void][JarvisApp.Win]::ShowWindow($h, 9); [void][JarvisApp.Win]::SetForegroundWindow($h) }
    exit 0
}

# ---------- the icon: a small arc reactor ----------
function New-JarvisBitmap([int]$size) {
    $bmp = New-Object System.Drawing.Bitmap $size, $size
    $g = [System.Drawing.Graphics]::FromImage($bmp)
    $g.SmoothingMode = 'AntiAlias'
    $g.Clear([System.Drawing.Color]::Transparent)
    $s = [single]$size
    $g.FillEllipse((New-Object System.Drawing.SolidBrush ([System.Drawing.Color]::FromArgb(255, 6, 18, 28))), 0, 0, $s - 1, $s - 1)
    $cyan = [System.Drawing.Color]::FromArgb(255, 127, 227, 255)
    $g.DrawEllipse((New-Object System.Drawing.Pen ($cyan, ($s * 0.08))), $s * 0.12, $s * 0.12, $s * 0.76, $s * 0.76)
    $g.DrawEllipse((New-Object System.Drawing.Pen ([System.Drawing.Color]::FromArgb(160, 127, 227, 255), ($s * 0.05))), $s * 0.28, $s * 0.28, $s * 0.44, $s * 0.44)
    $g.FillEllipse((New-Object System.Drawing.SolidBrush $cyan), $s * 0.4, $s * 0.4, $s * 0.2, $s * 0.2)
    $g.Dispose()
    return $bmp
}
$icon = [System.Drawing.Icon]::FromHandle((New-JarvisBitmap 32).GetHicon())

# ---------- the PC helper ----------
$script:helper = $null
$script:restarts = @()
function Test-Helper { try { return (Invoke-WebRequest "http://localhost:$port/" -UseBasicParsing -TimeoutSec 3).StatusCode -eq 200 } catch { return $false } }
function Start-Helper {
    if (Test-Helper) { Write-Log 'helper already running'; return }
    $script:helper = Start-Process powershell.exe -WindowStyle Hidden -PassThru -ArgumentList @(
        '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', "`"$(Join-Path $dir 'jarvis-helper.ps1')`"", '-NoBrowser', '-Background')
    Write-Log "helper started (pid $($script:helper.Id))"
    for ($i = 0; $i -lt 30 -and -not (Test-Helper); $i++) { Start-Sleep -Milliseconds 300 }
}
function Stop-Helper {
    if ($script:helper -and -not $script:helper.HasExited) { Stop-Process -Id $script:helper.Id -Force -ErrorAction SilentlyContinue }
    $script:helper = $null
}

# ---------- Jarvis's window ----------
function Get-Chrome {
    @("$env:ProgramFiles\Google\Chrome\Application\chrome.exe", "${env:ProgramFiles(x86)}\Google\Chrome\Application\chrome.exe",
      "$env:LOCALAPPDATA\Google\Chrome\Application\chrome.exe", "${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe",
      "$env:ProgramFiles\Microsoft\Edge\Application\msedge.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
}
function Open-Window([switch]$Minimize) {
    $h = [JarvisApp.Win]::FindJarvis()
    if ($h -eq [IntPtr]::Zero) {
        $chrome = Get-Chrome
        if (-not $chrome) { $tray.ShowBalloonTip(5000, 'Jarvis', 'Jarvis needs Google Chrome or Microsoft Edge to listen.', 'Warning'); return }
        Start-Process $chrome -ArgumentList @("--app=$url", '--window-size=520,820')
        for ($i = 0; $i -lt 50 -and $h -eq [IntPtr]::Zero; $i++) { Start-Sleep -Milliseconds 200; $h = [JarvisApp.Win]::FindJarvis() }
        if ($h -eq [IntPtr]::Zero) { Write-Log 'window did not appear'; return }
        Write-Log 'window opened'
    }
    if ($Minimize) { [void][JarvisApp.Win]::ShowWindow($h, 6) }   # minimised still listens
    else { [void][JarvisApp.Win]::ShowWindow($h, 9); [void][JarvisApp.Win]::SetForegroundWindow($h) }
    $script:warnedClosed = $false
}
function Switch-Window {
    $h = [JarvisApp.Win]::FindJarvis()
    if ($h -ne [IntPtr]::Zero -and -not [JarvisApp.Win]::IsIconic($h) -and [JarvisApp.Win]::IsWindowVisible($h)) { [void][JarvisApp.Win]::ShowWindow($h, 6) }
    else { Open-Window }
}

# ---------- start with Windows ----------
$startupLink = Join-Path ([Environment]::GetFolderPath('Startup')) 'Jarvis.lnk'
function Set-StartWithWindows([bool]$on) {
    if ($on) {
        $sh = New-Object -ComObject WScript.Shell
        $l = $sh.CreateShortcut($startupLink)
        $l.TargetPath = "$env:WINDIR\System32\wscript.exe"
        $l.Arguments = "`"$(Join-Path $dir 'Jarvis.vbs')`" -Minimized"
        $l.WorkingDirectory = $dir
        $ico = Join-Path $dir 'jarvis.ico'; if (Test-Path $ico) { $l.IconLocation = "$ico,0" }
        $l.Description = 'Start Jarvis in the background'
        $l.Save()
    } elseif (Test-Path $startupLink) { Remove-Item $startupLink -Force }
}

# ---------- tray ----------
$tray = New-Object System.Windows.Forms.NotifyIcon
$tray.Icon = $icon
$tray.Text = 'Jarvis: listening in the background'
$menu = New-Object System.Windows.Forms.ContextMenuStrip
$miShow = $menu.Items.Add('Show Jarvis')
$miShow.Font = New-Object System.Drawing.Font($miShow.Font, [System.Drawing.FontStyle]::Bold)
$miStartup = New-Object System.Windows.Forms.ToolStripMenuItem 'Start with Windows'
$miStartup.Checked = Test-Path $startupLink
[void]$menu.Items.Add($miStartup)
$miRestart = $menu.Items.Add('Restart Jarvis')
[void]$menu.Items.Add((New-Object System.Windows.Forms.ToolStripSeparator))
$miQuit = $menu.Items.Add('Quit Jarvis')
$tray.ContextMenuStrip = $menu

$miShow.Add_Click({ Open-Window })
$miStartup.Add_Click({
    try { Set-StartWithWindows (-not $miStartup.Checked); $miStartup.Checked = Test-Path $startupLink }
    catch { $tray.ShowBalloonTip(5000, 'Jarvis', "Couldn't change the startup setting: $($_.Exception.Message)", 'Error') }
})
$miRestart.Add_Click({
    Stop-Helper
    $h = [JarvisApp.Win]::FindJarvis(); if ($h -ne [IntPtr]::Zero) { [void][JarvisApp.Win]::PostMessage($h, 0x10, [IntPtr]::Zero, [IntPtr]::Zero) }
    Start-Sleep -Milliseconds 800
    Start-Helper; Open-Window
})
$miQuit.Add_Click({
    $script:quitting = $true
    $h = [JarvisApp.Win]::FindJarvis(); if ($h -ne [IntPtr]::Zero) { [void][JarvisApp.Win]::PostMessage($h, 0x10, [IntPtr]::Zero, [IntPtr]::Zero) }
    Stop-Helper
    $tray.Visible = $false
    [System.Windows.Forms.Application]::Exit()
})
$tray.Add_MouseClick({ param($s, $e) if ($e.Button -eq 'Left') { Switch-Window } })
$tray.Add_BalloonTipClicked({ Open-Window })

# ---------- keep it all running ----------
$script:warnedClosed = $false
$watch = New-Object System.Windows.Forms.Timer
$watch.Interval = 5000
$watch.Add_Tick({
    if ($script:quitting) { return }
    # helper died: start it again (but not in a crash loop)
    if ($script:helper -and $script:helper.HasExited -and -not (Test-Helper)) {
        $script:restarts = @($script:restarts | Where-Object { $_ -gt (Get-Date).AddMinutes(-2) }) + (Get-Date)
        if ($script:restarts.Count -le 4) { Write-Log 'helper stopped; restarting'; Start-Helper }
        elseif (-not $script:helperGaveUp) { $script:helperGaveUp = $true; $tray.ShowBalloonTip(8000, 'Jarvis', "Jarvis's PC connection keeps stopping. See jarvis.log in $dir.", 'Error') }
    }
    # window closed: Jarvis can't hear you without it
    if ([JarvisApp.Win]::FindJarvis() -eq [IntPtr]::Zero -and -not $script:warnedClosed) {
        $script:warnedClosed = $true
        $tray.Text = "Jarvis: not listening (window closed)"
        $tray.ShowBalloonTip(6000, 'Jarvis', "Jarvis's window was closed, so it can't hear you. Click here or the tray icon to bring it back.", 'Info')
    } elseif ([JarvisApp.Win]::FindJarvis() -ne [IntPtr]::Zero) { $tray.Text = 'Jarvis: listening in the background'; $script:warnedClosed = $false }
})

try {
    Write-Log 'app starting'
    $tray.Visible = $true
    Start-Helper
    Open-Window -Minimize:$Minimized
    if ($Minimized) { $tray.ShowBalloonTip(4000, 'Jarvis', 'Jarvis is listening in the background. Say "Jarvis" and your request.', 'Info') }
    $watch.Start()
    [System.Windows.Forms.Application]::Run()
} catch {
    Write-Log "error: $($_.Exception.Message)"
    [System.Windows.Forms.MessageBox]::Show("Jarvis couldn't start: $($_.Exception.Message)", 'Jarvis') | Out-Null
} finally {
    $watch.Stop(); $tray.Visible = $false; $tray.Dispose()
    if (-not $script:quitting) { Stop-Helper }
    $mutex.ReleaseMutex()
}
