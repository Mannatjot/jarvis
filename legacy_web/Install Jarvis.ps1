# Installs Jarvis as a background app for this Windows user (no admin rights needed):
# copies it to C:\Users\<you>\Jarvis, adds Desktop and Start menu shortcuts, and starts it.
# Run it again after changing Jarvis to update the installed copy.
# (Not in AppData: apps like the Claude desktop app keep a private copy of AppData for programs they start,
#  so files put there from inside them are invisible to the rest of Windows.)

$ErrorActionPreference = 'Stop'
$src = Split-Path -Parent $MyInvocation.MyCommand.Path
$dst = Join-Path $env:USERPROFILE 'Jarvis'

# Stop a running Jarvis first (the background app, its helper, or the "Start Jarvis" console version).
Get-CimInstance Win32_Process -Filter "Name='powershell.exe'" |
    Where-Object { $_.ProcessId -ne $PID -and $_.CommandLine -match 'jarvis-(app|helper)\.ps1' -and $_.CommandLine -notmatch '-Port\s+(?!8765)\d+' } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
# Close the old Jarvis window too, so the new version opens in a fresh one.
Add-Type @'
using System; using System.Runtime.InteropServices; using System.Text;
public class JarvisInstallWin {
    delegate bool EnumProc(IntPtr h, IntPtr l);
    [DllImport("user32.dll")] static extern bool EnumWindows(EnumProc p, IntPtr l);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern int GetWindowText(IntPtr h, StringBuilder s, int n);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern int GetClassName(IntPtr h, StringBuilder s, int n);
    [DllImport("user32.dll")] static extern bool PostMessage(IntPtr h, uint m, IntPtr w, IntPtr l);
    public static int CloseJarvis() {
        int n = 0;
        EnumWindows((h, l) => {
            var t = new StringBuilder(256); var c = new StringBuilder(256);
            GetWindowText(h, t, 256); GetClassName(h, c, 256);
            if (t.ToString() == "JARVIS" && c.ToString().StartsWith("Chrome_WidgetWin")) { PostMessage(h, 0x0010, IntPtr.Zero, IntPtr.Zero); n++; }
            return true;
        }, IntPtr.Zero);
        return n;
    }
}
'@
[void][JarvisInstallWin]::CloseJarvis()
Start-Sleep -Milliseconds 800

New-Item -ItemType Directory -Force $dst | Out-Null
foreach ($f in 'jarvis.html', 'jarvis-helper.ps1', 'jarvis-app.ps1', 'Jarvis.vbs') { Copy-Item (Join-Path $src $f) $dst -Force }

# Icon: a small arc reactor, as an .ico file holding 16, 32, 48 and 256 px images.
Add-Type -AssemblyName System.Drawing
function Get-IconImage([int]$size) {
    $bmp = New-Object System.Drawing.Bitmap $size, $size
    $g = [System.Drawing.Graphics]::FromImage($bmp); $g.SmoothingMode = 'AntiAlias'; $g.Clear([System.Drawing.Color]::Transparent)
    $s = [single]$size; $cyan = [System.Drawing.Color]::FromArgb(255, 127, 227, 255)
    $g.FillEllipse((New-Object System.Drawing.SolidBrush ([System.Drawing.Color]::FromArgb(255, 6, 18, 28))), 0, 0, $s - 1, $s - 1)
    $g.DrawEllipse((New-Object System.Drawing.Pen ($cyan, [Math]::Max(1.5, $s * 0.08))), $s * 0.12, $s * 0.12, $s * 0.76, $s * 0.76)
    $g.DrawEllipse((New-Object System.Drawing.Pen ([System.Drawing.Color]::FromArgb(160, 127, 227, 255), [Math]::Max(1, $s * 0.05))), $s * 0.28, $s * 0.28, $s * 0.44, $s * 0.44)
    $g.FillEllipse((New-Object System.Drawing.SolidBrush $cyan), $s * 0.4, $s * 0.4, $s * 0.2, $s * 0.2)
    $g.Dispose()
    $ms = New-Object IO.MemoryStream
    if ($size -ge 256) { $bmp.Save($ms, [System.Drawing.Imaging.ImageFormat]::Png) }   # big size: PNG
    else {                                                                           # small sizes: classic 32-bit bitmap, which every part of Windows reads
        $bw = New-Object IO.BinaryWriter($ms)
        $bw.Write([uint32]40); $bw.Write([int32]$size); $bw.Write([int32]($size * 2)); $bw.Write([uint16]1); $bw.Write([uint16]32)
        $bw.Write([uint32]0); $bw.Write([uint32]($size * $size * 4)); $bw.Write([int32]0); $bw.Write([int32]0); $bw.Write([uint32]0); $bw.Write([uint32]0)
        for ($y = $size - 1; $y -ge 0; $y--) { for ($x = 0; $x -lt $size; $x++) { $c = $bmp.GetPixel($x, $y); $bw.Write([byte]$c.B); $bw.Write([byte]$c.G); $bw.Write([byte]$c.R); $bw.Write([byte]$c.A) } }
        $maskRow = [int]([Math]::Ceiling($size / 32.0) * 4)
        $bw.Write((New-Object byte[] ($maskRow * $size)))                            # AND mask: all zero, alpha does the work
        $bw.Flush()
    }
    $bmp.Dispose()
    return , $ms.ToArray()
}
$sizes = 16, 32, 48, 256
$pngs = @($sizes | ForEach-Object { , (Get-IconImage $_) })
$ico = Join-Path $dst 'jarvis.ico'
$fs = [IO.File]::Create($ico); $w = New-Object IO.BinaryWriter($fs)
$w.Write([uint16]0); $w.Write([uint16]1); $w.Write([uint16]$sizes.Count)            # icon file header
$offset = 6 + 16 * $sizes.Count
for ($i = 0; $i -lt $sizes.Count; $i++) {                                            # one directory entry per size
    $px = if ($sizes[$i] -ge 256) { 0 } else { $sizes[$i] }
    $w.Write([byte]$px); $w.Write([byte]$px); $w.Write([byte]0); $w.Write([byte]0)
    $w.Write([uint16]1); $w.Write([uint16]32); $w.Write([uint32]$pngs[$i].Length); $w.Write([uint32]$offset)
    $offset += $pngs[$i].Length
}
foreach ($p in $pngs) { $w.Write([byte[]]$p) }
$w.Close()

# Shortcuts: Desktop and Start menu (so "Jarvis" also shows up in Windows search).
$sh = New-Object -ComObject WScript.Shell
function New-Link([string]$path, [string]$args_) {
    $l = $sh.CreateShortcut($path)
    $l.TargetPath = "$env:WINDIR\System32\wscript.exe"
    $l.Arguments = "`"$(Join-Path $dst 'Jarvis.vbs')`"$args_"
    $l.WorkingDirectory = $dst
    $l.IconLocation = "$ico,0"
    $l.Description = 'Jarvis, your voice assistant'
    $l.Save()
}
New-Link (Join-Path ([Environment]::GetFolderPath('Desktop')) 'Jarvis.lnk') ''
New-Link (Join-Path ([Environment]::GetFolderPath('Programs')) 'Jarvis.lnk') ''
# If "Start with Windows" was on, keep it pointing at this copy.
$startup = Join-Path ([Environment]::GetFolderPath('Startup')) 'Jarvis.lnk'
if (Test-Path $startup) { New-Link $startup ' -Minimized' }

try { Start-Process "$env:WINDIR\System32\ie4uinit.exe" -ArgumentList '-show' -WindowStyle Hidden } catch {}   # refresh icons
# Start it through Explorer, the way a double-click would, so Jarvis doesn't belong to (and close with) this installer window.
Start-Process "$env:WINDIR\explorer.exe" -ArgumentList "`"$(Join-Path ([Environment]::GetFolderPath('Programs')) 'Jarvis.lnk')`""
Write-Host "Jarvis is installed in $dst and starting. Look for its icon in the taskbar tray."
