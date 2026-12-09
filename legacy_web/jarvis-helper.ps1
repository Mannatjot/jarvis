# Jarvis PC helper
# Serves jarvis.html on http://localhost:8765 and lets it control this PC:
# open installed apps, close apps, open websites, media keys, volume, Spotify search.
# Only the Jarvis page it serves can use it (secret token + origin check).
# Close this window to disconnect Jarvis from your PC.

param([int]$Port = 8765, [switch]$NoBrowser, [switch]$Background)   # -Background: started hidden by the Jarvis app

$ErrorActionPreference = 'Stop'
$root     = Split-Path -Parent $MyInvocation.MyCommand.Path
$htmlPath = Join-Path $root 'jarvis.html'
$origin   = "http://localhost:$Port"
# The secret token is kept in a file only this Windows user can read, so it stays the same when the helper
# restarts and an open Jarvis window keeps working.
$tokenDir  = $root
$tokenFile = Join-Path $tokenDir "token-$Port.txt"
$token = $null
try { if (Test-Path $tokenFile) { $token = ([IO.File]::ReadAllText($tokenFile)).Trim() } } catch {}
if ($token -notmatch '^[0-9a-f]{32}$') {
    $token = [guid]::NewGuid().ToString('N')
    try { New-Item -ItemType Directory -Force $tokenDir | Out-Null; [IO.File]::WriteAllText($tokenFile, $token) } catch {}
}

Add-Type -Namespace Jarvis -Name Keys -MemberDefinition @'
[DllImport("user32.dll")]
public static extern void keybd_event(byte bVk, byte bScan, uint dwFlags, UIntPtr dwExtraInfo);
[DllImport("user32.dll")]
public static extern IntPtr GetForegroundWindow();
// Levenshtein distance: how many letters must change to turn one word into the other
public static int Distance(string a, string b) {
    int[] prev = new int[b.Length + 1], cur = new int[b.Length + 1];
    for (int j = 0; j <= b.Length; j++) prev[j] = j;
    for (int i = 1; i <= a.Length; i++) {
        cur[0] = i;
        for (int j = 1; j <= b.Length; j++)
            cur[j] = Math.Min(Math.Min(cur[j - 1] + 1, prev[j] + 1), prev[j - 1] + (a[i - 1] == b[j - 1] ? 0 : 1));
        int[] t = prev; prev = cur; cur = t;
    }
    return prev[b.Length];
}
'@

function Send-Key([byte]$vk, [int]$times = 1) {
    for ($i = 0; $i -lt $times; $i++) {
        [Jarvis.Keys]::keybd_event($vk, 0, 1, [UIntPtr]::Zero)   # key down (extended)
        [Jarvis.Keys]::keybd_event($vk, 0, 3, [UIntPtr]::Zero)   # key up
        Start-Sleep -Milliseconds 15
    }
}

$mediaKeys = @{
    playpause = 0xB3; next = 0xB0; prev = 0xB1; stop = 0xB2
    mute = 0xAD; voldown = 0xAE; volup = 0xAF
}

# ---------- Spotify auto-play (presses the top result's Play button via UI Automation) ----------
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
$script:buttonCond = New-Object Windows.Automation.PropertyCondition(
    [Windows.Automation.AutomationElement]::ControlTypeProperty, [Windows.Automation.ControlType]::Button)

function Get-SpotifyResults {
    # Every search result, in page order. Results come as "Play X" followed by "More options for X";
    # library and queue items don't. (The big "Top result" card's button is just "Play", so it isn't here.)
    $proc = Get-Process Spotify -ErrorAction SilentlyContinue | Where-Object { $_.MainWindowHandle -ne 0 } | Select-Object -First 1
    if (-not $proc) { return @() }
    $win = [Windows.Automation.AutomationElement]::FromHandle($proc.MainWindowHandle)
    $b = @($win.FindAll([Windows.Automation.TreeScope]::Descendants, $script:buttonCond))
    $out = New-Object System.Collections.ArrayList
    for ($i = 0; $i -lt $b.Count - 1; $i++) {
        $n = $b[$i].Current.Name
        if ($n.StartsWith('Play ') -and $b[$i + 1].Current.Name -eq ('More options for ' + $n.Substring(5))) {
            [void]$out.Add(@{ Button = $b[$i]; Title = $n.Substring(5).Trim() })
        }
    }
    return $out.ToArray()
}

$script:songStop = @('by', 'the', 'a', 'an', 'of', 'from', 'on', 'song', 'spotify', 'please', 'ft', 'feat')
function Get-SongWords([string]$s) {
    return @($s.ToLower() -split '[^\p{L}\p{N}]+' | Where-Object { $_ -and $script:songStop -notcontains $_ })
}
function Test-WordMatch([string]$a, [string]$b) {
    if ($a -eq $b) { return $true }
    # Forgive small spelling differences from speech ("bhai" / "bai", "gulab" / "gulaab").
    if ($a.Length -lt 3 -or $b.Length -lt 3 -or $a[0] -ne $b[0]) { return $false }
    $d = [Jarvis.Keys]::Distance($a, $b)
    return ($d -le 1 -or ($d -le 2 -and [Math]::Min($a.Length, $b.Length) -ge 6))
}
function Get-SongScore([string[]]$q, [string]$title) {
    # How much of what was said is in the title (counts double), plus how much of the title was said.
    $t = @(Get-SongWords $title)
    if (-not $q.Count -or -not $t.Count) { return 0 }
    $qHit = @($q | Where-Object { $w = $_; @($t | Where-Object { Test-WordMatch $w $_ }).Count }).Count
    $tHit = @($t | Where-Object { $w = $_; @($q | Where-Object { Test-WordMatch $w $_ }).Count }).Count
    return (2 * $qHit / $q.Count) + ($tHit / $t.Count)
}

function Find-SpotifyBest([string]$query) {
    $q = @(Get-SongWords $query)
    $best = $null; $bestScore = 0
    foreach ($r in @(Get-SpotifyResults)) {
        $sc = Get-SongScore $q $r.Title
        if ($sc -gt $bestScore + 0.001) { $best = $r; $bestScore = $sc }   # ties keep Spotify's order
    }
    if ($best) { $best.Score = $bestScore }
    return $best
}

$script:comboCond = New-Object Windows.Automation.PropertyCondition(
    [Windows.Automation.AutomationElement]::ControlTypeProperty, [Windows.Automation.ControlType]::ComboBox)
function Get-SpotifyPage {
    # Spotify's page, plus what is typed in its search box (the page's own name turns into the
    # current song while music plays, so the search box is how we know which search is showing).
    $proc = Get-Process Spotify -ErrorAction SilentlyContinue | Where-Object { $_.MainWindowHandle -ne 0 } | Select-Object -First 1
    if (-not $proc) { return $null }
    $win = [Windows.Automation.AutomationElement]::FromHandle($proc.MainWindowHandle)
    $doc = $win.FindFirst([Windows.Automation.TreeScope]::Descendants, $script:docCond)
    if (-not $doc) { return $null }
    $text = ''
    foreach ($c in $doc.FindAll([Windows.Automation.TreeScope]::Descendants, $script:comboCond)) {
        if ($c.Current.Name -eq 'What do you want to play?') {
            try { $text = $c.GetCurrentPattern([Windows.Automation.ValuePattern]::Pattern).Current.Value } catch { }
            break
        }
    }
    return @{ Doc = $doc; Search = [string]$text }
}

function Get-SpotifyTopCard($page) {
    # The big "Top result" box: a button called just "Play" (or "Pause" while it plays),
    # inside a group named after the result. The player bar's own Play button is skipped.
    $walker = [Windows.Automation.TreeWalker]::RawViewWalker
    foreach ($btn in $page.FindAll([Windows.Automation.TreeScope]::Descendants, $script:buttonCond)) {
        $n = $btn.Current.Name
        if ($n -ne 'Play' -and $n -ne 'Pause') { continue }
        $p = $btn
        for ($d = 0; $d -lt 4; $d++) {
            $p = $walker.GetParent($p); if (-not $p) { break }
            $pn = $p.Current.Name
            if ($pn -in 'Player controls', 'Now playing bar') { break }
            if ($pn -and $pn -notin 'Play', 'Pause' -and $p.Current.LocalizedControlType -eq 'group') {
                return @{ Button = $btn; Title = $pn.Trim(); Playing = ($n -eq 'Pause') }
            }
        }
    }
    return $null
}

function Get-Squash([string]$s) { return ($s.ToLower() -replace '[^\p{L}\p{N}]', '') }

function Play-Spotify([string]$query) {
    $old = $null
    try { $p0 = Get-SpotifyPage; if ($p0) { $c0 = Get-SpotifyTopCard $p0.Doc; if ($c0) { $old = $c0.Title } } } catch { }
    try { Start-Process ("spotify:search:" + [uri]::EscapeDataString($query)) }
    catch { return @{ ok = $false; error = "spotify-missing" } }
    $start = Get-Date; $last = $null; $lastCard = $null
    $want = Get-Squash $query
    while (((Get-Date) - $start).TotalSeconds -lt 15) {
        Start-Sleep -Milliseconds 500
        $secs = ((Get-Date) - $start).TotalSeconds
        $page = Get-SpotifyPage
        # Wait for the page of THIS search, so we never press a result left over from an old one.
        $fresh = $page -and ((Get-Squash $page.Search) -eq $want)
        if (-not $fresh -and $secs -lt 6) { continue }

        # First choice: Spotify's big "Top result" box, once it has settled.
        if ($page) {
            $card = Get-SpotifyTopCard $page.Doc
            if ($card) {
                $seen = $lastCard; $lastCard = $card.Title
                if ($seen -ne $card.Title) { continue }
                # Same box as before the search? Give the new results a moment to replace it.
                if ($card.Title -eq $old -and $secs -lt 3) { continue }
                if ($card.Playing) { return @{ ok = $true; title = $card.Title } }   # already playing it
                try { $card.Button.GetCurrentPattern([Windows.Automation.InvokePattern]::Pattern).Invoke(); return @{ ok = $true; title = $card.Title } }
                catch { }   # fall through to the list below
            } elseif ($secs -lt 4) { continue }
        }

        # No top box: pick the listed result whose title best matches what was said.
        $pick = Find-SpotifyBest $query
        if ($pick) {
            # The page fills in over a moment; only press once the best match is the same on two looks.
            $seen = $last; $last = $pick.Title
            if ($seen -ne $pick.Title) { continue }
        } else {
            # Nothing matches what was said. Give the page a few seconds, then fall back to Spotify's first result.
            if (((Get-Date) - $start).TotalSeconds -lt 5) { continue }
            $pick = @(Get-SpotifyResults) | Select-Object -First 1
            if (-not $pick) { continue }
        }
        try { $pick.Button.GetCurrentPattern([Windows.Automation.InvokePattern]::Pattern).Invoke() }
        catch { return @{ ok = $false; error = "couldn't press play"; title = $pick.Title } }
        return @{ ok = $true; title = $pick.Title }
    }
    return @{ ok = $false; error = "no-results" }
}

# ---------- web search results (reads the results page the browser just opened) ----------
$A = [Windows.Automation.AutomationElement]
$script:docCond  = New-Object Windows.Automation.PropertyCondition($A::ControlTypeProperty, [Windows.Automation.ControlType]::Document)
$script:linkCond = New-Object Windows.Automation.PropertyCondition($A::ControlTypeProperty, [Windows.Automation.ControlType]::Hyperlink)
$script:headCond = New-Object Windows.Automation.PropertyCondition($A::LocalizedControlTypeProperty, 'heading')

function Test-Heading($el) {
    if (-not $el) { return $false }
    return ($el.Current.LocalizedControlType -eq 'heading')
}

function Get-PageResults([IntPtr]$hwnd, [int]$max = 8) {
    $results = New-Object System.Collections.ArrayList
    try {
        $win = $A::FromHandle($hwnd)
        $doc = $win.FindFirst([Windows.Automation.TreeScope]::Descendants, $script:docCond)
        if (-not $doc) { return ,$results }
        $walker = [Windows.Automation.TreeWalker]::ControlViewWalker
        $seen = @{}
        foreach ($l in $doc.FindAll([Windows.Automation.TreeScope]::Descendants, $script:linkCond)) {
            $url = ''
            try { $url = $l.GetCurrentPattern([Windows.Automation.ValuePattern]::Pattern).Current.Value } catch {}
            if ($url -notmatch '^https?://' -or $seen.ContainsKey($url)) { continue }
            # A result is a link that holds a heading (Google) or sits inside one (YouTube, DuckDuckGo).
            $title = $null
            $h = $l.FindFirst([Windows.Automation.TreeScope]::Descendants, $script:headCond)
            if ($h) { $title = $h.Current.Name }
            else {
                $p = $walker.GetParent($l)
                if ((Test-Heading $p) -or (Test-Heading ($walker.GetParent($p)))) { $title = $l.Current.Name }
            }
            if (-not $title) { continue }
            $seen[$url] = $true
            [void]$results.Add([pscustomobject]@{ title = $title.Trim(); url = $url })
            if ($results.Count -ge $max) { break }
        }
    } catch {}
    return ,$results
}

function Get-ForegroundTitle {
    try { return $A::FromHandle([Jarvis.Keys]::GetForegroundWindow()).Current.Name } catch { return '' }
}

function Search-Web([string]$url) {
    $before = Get-ForegroundTitle
    Start-Process $url
    $start = Get-Date
    $best = New-Object System.Collections.ArrayList
    while (((Get-Date) - $start).TotalSeconds -lt 10) {
        Start-Sleep -Milliseconds 800
        # Don't read the page that was in front before the new search tab appeared.
        if ((Get-ForegroundTitle) -eq $before -and ((Get-Date) - $start).TotalSeconds -lt 4) { continue }
        $r = Get-PageResults ([Jarvis.Keys]::GetForegroundWindow())
        if ($r.Count -gt $best.Count) { $best = $r }
        elseif ($best.Count -ge 3) { break }   # results stopped growing: page is loaded
    }
    return @{ ok = $true; results = @($best) }
}

# ---------- installed apps (Start menu) ----------
$script:apps = $null
function Get-Apps([switch]$Refresh) {
    if ($Refresh -or -not $script:apps) { $script:apps = @(Get-StartApps) }
    return $script:apps
}

# Nicknames people say out loud -> what the app is actually called. Keys and values are "squashed"
# (lower case, letters and digits only), so "chat gpt", "ChatGPT" and "g.p.t." all become the same key.
$script:aliases = @{
    # On this PC "ChatGPT" in the Start menu is really OpenAI's Codex app; the chat app is "ChatGPT Classic"
    'gpt' = @('chatgptclassic', 'chatgpt'); 'chatgpt' = @('chatgptclassic', 'chatgpt'); 'openai' = @('chatgptclassic', 'chatgpt')
    'codex' = @('codex', 'chatgpt')
    'vscode' = @('visualstudiocode'); 'vs' = @('visualstudiocode'); 'code' = @('visualstudiocode')
    'chrome' = @('googlechrome'); 'edge' = @('microsoftedge'); 'firefox' = @('mozillafirefox', 'firefox')
    'word' = @('word', 'microsoftword'); 'excel' = @('excel', 'microsoftexcel')
    'powerpoint' = @('powerpoint', 'microsoftpowerpoint'); 'ppt' = @('powerpoint', 'microsoftpowerpoint')
    'outlook' = @('outlook', 'outlooknew', 'microsoftoutlook'); 'mail' = @('outlook', 'mail')
    'teams' = @('microsoftteams', 'teams'); 'store' = @('microsoftstore'); 'appstore' = @('microsoftstore')
    'files' = @('fileexplorer'); 'explorer' = @('fileexplorer'); 'myfiles' = @('fileexplorer'); 'mycomputer' = @('fileexplorer'); 'thispc' = @('fileexplorer')
    'cmd' = @('commandprompt'); 'terminal' = @('terminal', 'windowsterminal'); 'shell' = @('windowspowershell', 'powershell')
    'calc' = @('calculator'); 'settings' = @('settings'); 'controlpanel' = @('controlpanel')
    'taskmanager' = @('taskmanager'); 'snippingtool' = @('snippingtool'); 'screenshot' = @('snippingtool')
    'whatsapp' = @('whatsapp'); 'insta' = @('instagram'); 'telegram' = @('telegram', 'telegramdesktop')
    'vlc' = @('vlcmediaplayer'); 'obs' = @('obsstudio'); 'photoshop' = @('adobephotoshop')
    'acrobat' = @('adobeacrobat'); 'pdf' = @('adobeacrobat', 'adobeacrobatreader')
}
$script:junk = 'uninstall|readme|read me|help|manual|documentation|release notes|license|website|on the web|support|repair|setup'

function Get-Squashed([string]$s) { return ($s.ToLower() -replace '[^a-z0-9]', '') }

function Get-Similarity([string]$a, [string]$b) {
    $max = [Math]::Max($a.Length, $b.Length)
    if ($max -eq 0) { return 0 }
    return 1 - [Jarvis.Keys]::Distance($a, $b) / $max
}

# Scores how well one spoken query matches one app name. 100 = exact, 0 = no match.
function Get-MatchScore([string]$q, [string]$appName) {
    $full = Get-Squashed $appName
    if (-not $full -or -not $q) { return 0 }
    $words = @($appName.ToLower() -split '[^a-z0-9]+' | Where-Object { $_ })
    $initials = -join ($words | ForEach-Object { $_[0] })
    $score = 0
    if ($full -eq $q) { $score = 100 }
    elseif ($full.StartsWith($q)) { $score = 90 }
    elseif ($words -contains $q) { $score = 85 }
    elseif ($q.Length -ge 3 -and ($words | Where-Object { $_.StartsWith($q) })) { $score = 78 }
    elseif ($q.Length -ge 3 -and $full.Contains($q)) { $score = 72 }
    elseif ($q.Length -ge 2 -and $initials -eq $q) { $score = 68 }
    elseif ($q.Length -ge 4) {
        # misheard names: "spotifi", "watsapp", "discorde"
        $best = Get-Similarity $q $full
        foreach ($w in $words) { if ($w.Length -ge 4) { $best = [Math]::Max($best, (Get-Similarity $q $w)) } }
        if ($best -ge 0.75) { $score = [int](40 + $best * 25) }
        elseif ($best -ge 0.6) { $score = [int]($best * 50) }   # weak: only offered as "did you mean"
    }
    if ($score -gt 0 -and $appName.ToLower() -match $script:junk) { $score -= 40 }
    return $score
}

# Returns what to look for, best guess first: nicknames, then the words as said,
# then the words without a trailing "app" ("chat gpt app" -> "chatgpt", but "whats app" stays "whatsapp").
function Get-Queries([string]$name) {
    $said = $name.Trim().ToLower()
    $qs = @()
    foreach ($q in @((Get-Squashed $said), (Get-Squashed ($said -replace '\s+(app|application|program|software)$', '')))) {
        if (-not $q) { continue }
        if ($script:aliases.ContainsKey($q)) { $qs += @($script:aliases[$q]) }
        $qs += $q
    }
    return @($qs | Select-Object -Unique)
}

# Returns @{ app = best match or $null; suggest = close-but-unsure names }
function Search-App([string]$name) {
    $queries = @(Get-Queries $name)   # @() so one query stays a list, not a string we'd index letter by letter
    if (-not $queries.Count) { return @{ app = $null; suggest = @() } }
    foreach ($pass in 1..2) {
        $list = if ($pass -eq 1) { Get-Apps } else { Get-Apps -Refresh }
        $ranked = foreach ($app in $list) {
            # earlier queries are better guesses: a match on one outranks an equal match on a later one
            $s = 0
            for ($k = 0; $k -lt $queries.Count; $k++) {
                $m = Get-MatchScore $queries[$k] $app.Name
                if ($m -gt 0) { $s = [Math]::Max($s, $m + ($queries.Count - $k)) }
            }
            if ($s -gt 0) { [pscustomobject]@{ App = $app; Score = $s; Len = $app.Name.Length } }
        }
        $ranked = @($ranked | Sort-Object @{ e = 'Score'; Descending = $true }, @{ e = 'Len'; Descending = $false })
        if ($ranked.Count -and $ranked[0].Score -ge 55) { return @{ app = $ranked[0].App; suggest = @() } }
        if ($pass -eq 2) {
            $sug = @($ranked | Where-Object { $_.Score -ge 30 } | Select-Object -First 3 | ForEach-Object { $_.App.Name })
            return @{ app = $null; suggest = $sug }
        }
    }
}
function Find-App([string]$name) { return (Search-App $name).app }

function Close-App([string]$name) {
    $queries = @(Get-Queries $name)
    $app = Find-App $name
    if ($app) { $queries += (Get-Squashed $app.Name) }
    # never Jarvis's own window ("close chrome" mustn't switch Jarvis off)
    $wins = @(Get-Process | Where-Object { $_.Id -ne $PID -and $_.MainWindowHandle -ne 0 -and -not (Test-JarvisWindow $_.MainWindowHandle) })
    $hit = { param($text) $t = Get-Squashed $text; foreach ($q in $queries) { if ($q.Length -ge 2 -and ($t -eq $q -or $t.StartsWith($q) -or ($q.Length -ge 3 -and $t.Contains($q)) -or ($t.Length -ge 5 -and $q.StartsWith($t)))) { return $true } }; return $false }
    # match on the program's own name first; only fall back to window titles if nothing matched,
    # so "close chat" doesn't close a browser just because a tab is called "chat"
    $procs = @($wins | Where-Object { & $hit $_.ProcessName })
    if (-not $procs.Count) { $procs = @($wins | Where-Object { & $hit $_.MainWindowTitle }) }
    $closed = @()
    foreach ($p in $procs) { if ($p.CloseMainWindow()) { $closed += $p.ProcessName } }
    return ($closed | Select-Object -Unique)
}

# ---------- games (Steam and Epic libraries) ----------
$script:games = $null
function Get-Games([switch]$Refresh) {
    if ($script:games -and -not $Refresh) { return $script:games }
    $list = New-Object System.Collections.ArrayList
    try {
        $steam = (Get-ItemProperty 'HKCU:\Software\Valve\Steam' -ErrorAction Stop).SteamPath
        $libs = @($steam)
        $vdf = Join-Path $steam 'steamapps\libraryfolders.vdf'
        if (Test-Path $vdf) {
            $libs += @([regex]::Matches([IO.File]::ReadAllText($vdf), '"path"\s+"([^"]+)"') | ForEach-Object { $_.Groups[1].Value -replace '\\\\', '\' })
        }
        $seen = @{}
        foreach ($l in @($libs | ForEach-Object { $_.ToLower().Replace('/', '\') } | Select-Object -Unique)) {
            foreach ($f in @(Get-ChildItem (Join-Path $l 'steamapps\appmanifest_*.acf') -ErrorAction SilentlyContinue)) {
                $t = [IO.File]::ReadAllText($f.FullName)
                $id = [regex]::Match($t, '"appid"\s+"(\d+)"').Groups[1].Value
                $n = [regex]::Match($t, '"name"\s+"([^"]+)"').Groups[1].Value
                if (-not $id -or $seen[$id] -or $n -match 'Redistributable|Steamworks|Proton|Steam Linux Runtime|SteamVR') { continue }
                $seen[$id] = $true
                [void]$list.Add([pscustomobject]@{ Name = $n; Launch = "steam://rungameid/$id"; Store = 'Steam' })
            }
        }
    } catch {}
    foreach ($f in @(Get-ChildItem "$env:ProgramData\Epic\EpicGamesLauncher\Data\Manifests\*.item" -ErrorAction SilentlyContinue)) {
        try {
            $j = [IO.File]::ReadAllText($f.FullName) | ConvertFrom-Json
            if ($j.DisplayName -and $j.AppName) {
                [void]$list.Add([pscustomobject]@{ Name = $j.DisplayName; Launch = "com.epicgames.launcher://apps/$($j.AppName)?action=launch&silent=true"; Store = 'Epic' })
            }
        } catch {}
    }
    $script:games = $list.ToArray()
    return $script:games
}

# "GTA 5", "gta five", "Grand Theft Auto V" all become the same words: numbers and roman numerals -> digits.
$script:numWords = @{ one = '1'; two = '2'; three = '3'; four = '4'; five = '5'; six = '6'; seven = '7'; eight = '8'; nine = '9'; ten = '10'
                      ii = '2'; iii = '3'; iv = '4'; v = '5'; vi = '6'; vii = '7'; viii = '8'; ix = '9'; x = '10' }
function Get-GameWords([string]$s) {
    $s = ($s.ToLower() -replace '([a-z])(\d)', '$1 $2' -replace '(\d)([a-z])', '$1 $2')
    return @($s -split '[^a-z0-9]+' | Where-Object { $_ -and $_ -notin 'the', 'game', 'a' } | ForEach-Object { if ($script:numWords.ContainsKey($_)) { $script:numWords[$_] } else { $_ } })
}
function Get-GameScore([string[]]$qw, [string]$qRaw, [string]$name) {
    $gw = @(Get-GameWords $name)
    if (-not $gw.Count -or -not $qw.Count) { return 0 }
    $qs = -join $qw; $full = -join $gw
    $ini = -join ($gw | ForEach-Object { if ($_ -match '^\d+$') { $_ } else { $_[0] } })   # "gta5e"
    $iniRaw = -join (@($name.ToLower() -split '[^a-z0-9]+' | Where-Object { $_ }) | ForEach-Object { $_[0] })   # "gtave"
    if ($full -eq $qs) { return 100 }
    if ($qs.Length -ge 4 -and $full.StartsWith($qs)) { return 90 }
    if ($qs.Length -ge 3 -and $ini.StartsWith($qs)) { return 85 }                       # gta, gta5, rdr2, cs2
    if ($qRaw.Length -ge 3 -and $iniRaw.StartsWith($qRaw)) { return 85 }                # "gtav", spelled "g t a v"
    $all = $true
    foreach ($w in $qw) { if (-not @($gw | Where-Object { $_ -eq $w -or ($w.Length -ge 3 -and $_.StartsWith($w)) }).Count) { $all = $false; break } }
    if ($all) { return 80 }                                                              # "theft auto", "red dead"
    if ($qs.Length -ge 6 -and (Get-Similarity $qs $full) -ge 0.8) { return 70 }          # misheard
    return 0
}
function Find-Game([string]$name) {
    $name = $name.ToLower().Trim()
    if ($name -match '^([a-z0-9]\.?\s+)+[a-z0-9]\.?$') { $name = $name -replace '[\s.]+', '' }   # spelled out: "g t a v"
    $qw = @(Get-GameWords $name)
    if (-not $qw.Count) { return $null }
    $qRaw = $name -replace '[^a-z0-9]', ''
    $best = $null; $bestScore = 0
    foreach ($g in @(Get-Games)) {
        $s = Get-GameScore $qw $qRaw $g.Name
        if ($s -gt $bestScore) { $best = $g; $bestScore = $s }
    }
    if ($bestScore -ge 70) { return $best }
    return $null
}
function Start-Game($g) { Start-Process $g.Launch; return @{ ok = $true; kind = 'game'; name = $g.Name; title = $g.Name; store = $g.Store } }

# ---------- music: what's playing, play/pause that knows the current state ----------
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$script:asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
function Wait-Op($op, [Type]$type) {
    $task = $script:asTask.MakeGenericMethod($type).Invoke($null, @($op))
    if (-not $task.Wait(5000)) { return $null }
    return $task.Result
}
$script:media = $null
function Get-MediaManager {
    if (-not $script:media) {
        try {
            $null = [Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager, Windows.Media.Control, ContentType = WindowsRuntime]
            $script:media = Wait-Op ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager]::RequestAsync()) ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager])
        } catch { $script:media = $null }
    }
    return $script:media
}
function Get-SessionInfo($s) {
    $p = $null
    try { $p = Wait-Op ($s.TryGetMediaPropertiesAsync()) ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionMediaProperties]) } catch {}
    $app = $s.SourceAppUserModelId
    $app = if ($app -match 'spotify') { 'Spotify' } elseif ($app -match 'chrome') { 'Chrome' } elseif ($app -match 'brave') { 'Brave' } elseif ($app -match 'edge') { 'Edge' } else { ($app -split '[!\\._]')[0] }
    return @{ title = [string]$p.Title; artist = [string]$p.Artist; app = $app; playing = ($s.GetPlaybackInfo().PlaybackStatus -eq 'Playing') }
}
function Invoke-Media([string]$cmd) {
    $m = Get-MediaManager
    if (-not $m) {
        # Windows media controls unavailable: plain media keys
        $vk = @{ play = 0xB3; pause = 0xB3; toggle = 0xB3; next = 0xB0; prev = 0xB1 }[$cmd]
        if (-not $vk) { return @{ ok = $false; error = 'unknown' } }
        Send-Key ([byte]$vk); return @{ ok = $true; state = 'sent' }
    }
    $sessions = @($m.GetSessions())
    $playing = @($sessions | Where-Object { $_.GetPlaybackInfo().PlaybackStatus -eq 'Playing' })
    if ($cmd -eq 'toggle') { $cmd = if ($playing.Count) { 'pause' } else { 'play' } }
    switch ($cmd) {
        'pause' {
            if (-not $playing.Count) { return @{ ok = $true; state = 'already-paused' } }
            foreach ($s in $playing) { [void](Wait-Op ($s.TryPauseAsync()) ([bool])) }
            return @{ ok = $true; state = 'paused' }
        }
        'play' {
            if ($playing.Count) { $i = Get-SessionInfo $playing[0]; return @{ ok = $true; state = 'already-playing'; title = $i.title; artist = $i.artist } }
            $cur = $m.GetCurrentSession()
            if ($cur -and (Wait-Op ($cur.TryPlayAsync()) ([bool]))) { return @{ ok = $true; state = 'playing' } }
            # Nothing to resume: open Spotify and start whatever it had last.
            try { Start-Process 'spotify:' } catch { return @{ ok = $false; error = 'spotify-missing' } }
            $t0 = Get-Date
            while (((Get-Date) - $t0).TotalSeconds -lt 12) {
                Start-Sleep -Milliseconds 700
                $sp = @($m.GetSessions() | Where-Object { $_.SourceAppUserModelId -match 'spotify' }) | Select-Object -First 1
                if ($sp) { Start-Sleep -Milliseconds 800; if (Wait-Op ($sp.TryPlayAsync()) ([bool])) { return @{ ok = $true; state = 'playing'; app = 'Spotify' } } }
            }
            Send-Key 0xB3
            return @{ ok = $true; state = 'sent' }
        }
        { $_ -in 'next', 'prev' } {
            $s = if ($playing.Count) { $playing[0] } else { $m.GetCurrentSession() }
            if (-not $s) { Send-Key ([byte]$(if ($cmd -eq 'next') { 0xB0 } else { 0xB1 })); return @{ ok = $true; state = 'sent' } }
            $op = if ($cmd -eq 'next') { $s.TrySkipNextAsync() } else { $s.TrySkipPreviousAsync() }
            [void](Wait-Op $op ([bool]))
            return @{ ok = $true; state = $cmd }
        }
        default { return @{ ok = $false; error = 'unknown' } }
    }
}
function Get-NowPlaying {
    $m = Get-MediaManager
    if (-not $m) { return @{ ok = $false; error = 'unavailable' } }
    $sessions = @($m.GetSessions())
    $s = @($sessions | Where-Object { $_.GetPlaybackInfo().PlaybackStatus -eq 'Playing' }) | Select-Object -First 1
    if (-not $s) { $s = $m.GetCurrentSession() }
    if (-not $s) { return @{ ok = $true; none = $true } }
    $i = Get-SessionInfo $s
    $i.ok = $true
    return $i
}

# ---------- volume (Windows Core Audio) ----------
Add-Type -TypeDefinition @'
using System; using System.Runtime.InteropServices;
namespace Jarvis {
  [Guid("5CDF2C82-841E-4546-9722-0CF74078229A"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
  interface IAudioEndpointVolume {
    int f(); int g(); int h(); int i();
    int SetMasterVolumeLevelScalar(float fLevel, Guid pguidEventContext);
    int j();
    int GetMasterVolumeLevelScalar(out float pfLevel);
    int k(); int l(); int m(); int n();
    int SetMute([MarshalAs(UnmanagedType.Bool)] bool bMute, Guid pguidEventContext);
    int GetMute(out bool pbMute);
  }
  [Guid("D666063F-1587-4E43-81F1-B948E807363F"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
  interface IMMDevice { int Activate(ref Guid id, int clsCtx, int activationParams, out IAudioEndpointVolume aev); }
  [Guid("A95664D2-9614-4F35-A746-DE8DB63617E6"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
  interface IMMDeviceEnumerator { int f(); int GetDefaultAudioEndpoint(int dataFlow, int role, out IMMDevice endpoint); }
  [ComImport, Guid("BCDE0395-E52F-467C-8E3D-C4579291692E")] class MMDeviceEnumeratorComObject { }
  public static class Audio {
    static IAudioEndpointVolume Vol() {
      var en = new MMDeviceEnumeratorComObject() as IMMDeviceEnumerator;
      IMMDevice dev; Marshal.ThrowExceptionForHR(en.GetDefaultAudioEndpoint(0, 1, out dev));
      IAudioEndpointVolume epv; var id = typeof(IAudioEndpointVolume).GUID;
      Marshal.ThrowExceptionForHR(dev.Activate(ref id, 23, 0, out epv));
      return epv;
    }
    public static float Volume {
      get { float v; Marshal.ThrowExceptionForHR(Vol().GetMasterVolumeLevelScalar(out v)); return v; }
      set { Marshal.ThrowExceptionForHR(Vol().SetMasterVolumeLevelScalar(value, Guid.Empty)); }
    }
    public static bool Mute {
      get { bool m; Marshal.ThrowExceptionForHR(Vol().GetMute(out m)); return m; }
      set { Marshal.ThrowExceptionForHR(Vol().SetMute(value, Guid.Empty)); }
    }
  }
  public static class Win {
    [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr h, int cmd);
    [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
    [DllImport("user32.dll")] public static extern bool IsIconic(IntPtr h);
    [DllImport("user32.dll")] public static extern bool PostMessage(IntPtr h, uint msg, IntPtr w, IntPtr l);
    [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);
    [DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
    [DllImport("user32.dll")] public static extern bool AttachThreadInput(uint a, uint b, bool attach);
    [DllImport("user32.dll")] public static extern bool BringWindowToTop(IntPtr h);
    [DllImport("kernel32.dll")] public static extern uint GetCurrentThreadId();
  }
}
'@
[void][Jarvis.Win]::SetProcessDPIAware()   # so screenshots cover the whole screen at any display scaling

# ---------- windows, folders, screenshots, typing ----------
Add-Type -AssemblyName System.Windows.Forms, System.Drawing
function Test-JarvisWindow([IntPtr]$h) {
    # The Jarvis window itself: never close it by voice
    try { return ($A::FromHandle($h).Current.Name -match '^JARVIS( - |$)') } catch { return $false }
}
function Invoke-Window([string]$cmd) {
    $h = [Jarvis.Keys]::GetForegroundWindow()
    if ($h -eq [IntPtr]::Zero) { return @{ ok = $false; error = 'no-window' } }
    $title = Get-ForegroundTitle
    switch ($cmd) {
        'minimize' { [void][Jarvis.Win]::ShowWindow($h, 6) }
        'maximize' { [void][Jarvis.Win]::ShowWindow($h, 3) }
        'restore'  { [void][Jarvis.Win]::ShowWindow($h, 9) }
        'close'    {
            if (Test-JarvisWindow $h) { return @{ ok = $false; error = 'is-jarvis' } }
            [void][Jarvis.Win]::PostMessage($h, 0x10, [IntPtr]::Zero, [IntPtr]::Zero)   # WM_CLOSE, as if you clicked X
        }
        default { return @{ ok = $false; error = 'unknown' } }
    }
    return @{ ok = $true; title = $title }
}
function Show-AppWindow([string]$name) {
    $queries = @(Get-Queries $name)
    $app = Find-App $name
    if ($app) { $queries += (Get-Squashed $app.Name) }
    $wins = @(Get-Process | Where-Object { $_.Id -ne $PID -and $_.MainWindowHandle -ne 0 })
    $hit = { param($text) $t = Get-Squashed $text; foreach ($q in $queries) { if ($q.Length -ge 2 -and ($t -eq $q -or $t.StartsWith($q) -or ($q.Length -ge 3 -and $t.Contains($q)))) { return $true } }; return $false }
    $p = @($wins | Where-Object { & $hit $_.ProcessName }) + @($wins | Where-Object { & $hit $_.MainWindowTitle }) | Select-Object -First 1
    if (-not $p) { return $null }
    $h = $p.MainWindowHandle
    if (-not (Set-Front $h)) { return $null }
    return $p.ProcessName
}
function Set-Front([IntPtr]$h) {
    if ([Jarvis.Win]::IsIconic($h)) { [void][Jarvis.Win]::ShowWindow($h, 9) }
    # Windows only lets the app that has the keyboard change the foreground window, so borrow the
    # front window's input queue for a moment. (Tapping Alt also works, but it switches on the
    # target app's menu shortcuts, and then whatever Jarvis types goes into the menus.)
    $fg = [Jarvis.Keys]::GetForegroundWindow()
    if ($fg -eq $h) { return $true }
    $junk = [uint32]0
    $fgThread = [Jarvis.Win]::GetWindowThreadProcessId($fg, [ref]$junk)
    $me = [Jarvis.Win]::GetCurrentThreadId()
    $attached = $fgThread -and $fgThread -ne $me -and [Jarvis.Win]::AttachThreadInput($me, $fgThread, $true)
    try { [void][Jarvis.Win]::BringWindowToTop($h); [void][Jarvis.Win]::SetForegroundWindow($h) }
    finally { if ($attached) { [void][Jarvis.Win]::AttachThreadInput($me, $fgThread, $false) } }
    Start-Sleep -Milliseconds 150
    if ([Jarvis.Keys]::GetForegroundWindow() -eq $h) { return $true }
    # Last resort: minimise and restore, which Windows always brings to the front.
    [void][Jarvis.Win]::ShowWindow($h, 6); [void][Jarvis.Win]::ShowWindow($h, 9)
    Start-Sleep -Milliseconds 250
    return ([Jarvis.Keys]::GetForegroundWindow() -eq $h)
}
$script:folders = @{
    desktop = 'shell:Desktop'; documents = 'shell:Personal'; document = 'shell:Personal'; downloads = 'shell:Downloads'; download = 'shell:Downloads'
    pictures = 'shell:My Pictures'; photos = 'shell:My Pictures'; music = 'shell:My Music'; videos = 'shell:My Video'; video = 'shell:My Video'
    home = $env:USERPROFILE; user = $env:USERPROFILE; screenshots = 'shell:Screenshots'; recyclebin = 'shell:RecycleBinFolder'; trash = 'shell:RecycleBinFolder'
    thispc = 'shell:MyComputerFolder'; mycomputer = 'shell:MyComputerFolder'; computer = 'shell:MyComputerFolder'
}
function Open-Folder([string]$name) {
    $k = Get-Squashed ($name -replace '\b(my|the|folder|directory)\b', '')
    if ($k -match '^([a-z])drive$|^drive([a-z])$') { $d = ($Matches[1] + $Matches[2]).ToUpper() + ':\'; if (Test-Path $d) { Start-Process explorer.exe $d; return "$($d.Substring(0,1)) drive" }; return $null }
    if ($script:folders.ContainsKey($k)) { Start-Process explorer.exe $script:folders[$k]; return $name }
    return $null
}
function Save-Screenshot {
    $b = [System.Windows.Forms.SystemInformation]::VirtualScreen
    $bmp = New-Object System.Drawing.Bitmap $b.Width, $b.Height
    $g = [System.Drawing.Graphics]::FromImage($bmp)
    try { $g.CopyFromScreen($b.Left, $b.Top, 0, 0, $bmp.Size) } finally { $g.Dispose() }
    $dir = Join-Path ([Environment]::GetFolderPath('MyPictures')) 'Screenshots'
    New-Item -ItemType Directory -Force $dir | Out-Null
    $path = Join-Path $dir ('Jarvis ' + (Get-Date -Format 'yyyy-MM-dd HH.mm.ss') + '.png')
    $bmp.Save($path, [System.Drawing.Imaging.ImageFormat]::Png); $bmp.Dispose()
    return $path
}
function Send-Text([string]$text) {
    # SendKeys treats + ^ % ~ ( ) { } [ ] as commands; wrap them so they're typed as-is.
    $safe = [regex]::Replace($text, '[+^%~(){}\[\]]', { param($m) '{' + $m.Value + '}' })
    [System.Windows.Forms.SendKeys]::SendWait($safe)
}
$script:keyNames = @{
    enter = '{ENTER}'; return = '{ENTER}'; tab = '{TAB}'; escape = '{ESC}'; esc = '{ESC}'; space = ' '; spacebar = ' '; backspace = '{BACKSPACE}'
    delete = '{DELETE}'; del = '{DELETE}'; up = '{UP}'; down = '{DOWN}'; left = '{LEFT}'; right = '{RIGHT}'; home = '{HOME}'; end = '{END}'
    pageup = '{PGUP}'; pagedown = '{PGDN}'; insert = '{INSERT}'
}
function Send-KeyCombo([string]$combo) {
    $words = @($combo.ToLower() -replace '\b(page) (up|down)\b', '$1$2' -replace '\bspace bar\b', 'spacebar' -split '[\s+\-]+' | Where-Object { $_ -and $_ -notin 'key', 'the', 'button', 'and', 'plus' })
    $mods = ''
    $key = $null
    foreach ($w in $words) {
        switch -regex ($w) {
            '^(ctrl|control)$' { $mods += '^'; continue }
            '^shift$'          { $mods += '+'; continue }
            '^alt$'            { $mods += '%'; continue }
            '^f([1-9]|1[0-2])$' { $key = "{F$($Matches[1])}"; continue }
            default {
                if ($script:keyNames.ContainsKey($w)) { $key = $script:keyNames[$w] }
                elseif ($w -match '^[a-z0-9]$') { $key = $w }
                else { return $false }
            }
        }
    }
    if (-not $key) { return $false }
    [System.Windows.Forms.SendKeys]::SendWait($mods + $key)
    return $true
}

# ---------- speaking through Windows (works even before you've clicked on the Jarvis window) ----------
Add-Type -AssemblyName System.Speech
$script:tts = New-Object System.Speech.Synthesis.SpeechSynthesizer
try { $script:tts.SelectVoice(($script:tts.GetInstalledVoices() | Where-Object { $_.VoiceInfo.Gender -eq 'Male' } | Select-Object -First 1).VoiceInfo.Name) } catch {}

# ---------- http ----------
function Send-Response($ctx, [int]$code, [string]$body, [string]$type = 'application/json') {
    $bytes = [Text.Encoding]::UTF8.GetBytes($body)
    $res = $ctx.Response
    $res.StatusCode = $code
    $res.ContentType = "$type; charset=utf-8"
    $res.Headers['Cache-Control'] = 'no-store'
    $res.ContentLength64 = $bytes.Length
    $res.OutputStream.Write($bytes, 0, $bytes.Length)
    $res.OutputStream.Close()
}
function Send-Json($ctx, [int]$code, $obj) { Send-Response $ctx $code ($obj | ConvertTo-Json -Compress -Depth 4) }

function Invoke-Action([string]$action, $body) {
    switch ($action) {
        'ping'     { return @{ ok = $true } }
        'find-app' {
            $found = Search-App $body.name
            if ($found.app) { return @{ ok = $true; name = $found.app.Name } }
            return @{ ok = $false; error = "not-found"; suggest = @($found.suggest) }
        }
        'open-app' {
            $g = Find-Game $body.name   # "open gta 5" -> the game itself
            if ($g) { return (Start-Game $g) }
            $found = Search-App $body.name
            $app = $found.app
            if (-not $app) { return @{ ok = $false; error = "not-found"; suggest = @($found.suggest) } }
            # Some Start menu entries are links (Steam games are steam://rungameid/...)
            if ($app.AppID -match '^[a-z][a-z0-9+.-]*://') { Start-Process $app.AppID } else { Start-Process "shell:AppsFolder\$($app.AppID)" }
            return @{ ok = $true; name = $app.Name }
        }
        'find-game' {
            $g = Find-Game ([string]$body.name)
            if ($g) { return @{ ok = $true; name = $g.Name; store = $g.Store } }
            return @{ ok = $false; error = 'not-found'; installed = @(Get-Games | ForEach-Object { $_.Name }) }
        }
        'play' {
            # "play gta v" starts the game if one is installed with that name; anything else plays on Spotify.
            $q = [string]$body.query; $force = [string]$body.force
            if ($force -ne 'spotify') {
                $g = Find-Game $q
                if ($g) { return (Start-Game $g) }
                if ($force -eq 'game') { return @{ ok = $false; error = 'no-game' } }
            }
            $r = Play-Spotify $q
            $r.kind = 'song'
            return $r
        }
        'media-ctl'   { return (Invoke-Media ([string]$body.cmd)) }
        'now-playing' { return (Get-NowPlaying) }
        'volume' {
            $cmd = [string]$body.cmd
            $now = [Jarvis.Audio]::Volume
            switch ($cmd) {
                'get'    { }
                'set'    { [Jarvis.Audio]::Volume = [Math]::Max(0, [Math]::Min(100, [double]$body.level)) / 100; [Jarvis.Audio]::Mute = $false }
                'up'     { [Jarvis.Audio]::Volume = [Math]::Min(1, $now + [double]$(if ($body.step) { $body.step } else { 10 }) / 100); [Jarvis.Audio]::Mute = $false }
                'down'   { [Jarvis.Audio]::Volume = [Math]::Max(0, $now - [double]$(if ($body.step) { $body.step } else { 10 }) / 100) }
                'mute'   { [Jarvis.Audio]::Mute = $true }
                'unmute' { [Jarvis.Audio]::Mute = $false }
                default  { return @{ ok = $false; error = 'unknown' } }
            }
            return @{ ok = $true; level = [int][Math]::Round([Jarvis.Audio]::Volume * 100); muted = [Jarvis.Audio]::Mute }
        }
        'open-folder' {
            $n = Open-Folder ([string]$body.name)
            if ($n) { return @{ ok = $true; name = $n } }
            return @{ ok = $false; error = 'not-found' }
        }
        'window' { return (Invoke-Window ([string]$body.cmd)) }
        'switch-to' {
            $p = Show-AppWindow ([string]$body.name)
            if ($p) { return @{ ok = $true; name = $p } }
            return @{ ok = $false; error = 'not-running' }
        }
        'desktop' {
            $sh = New-Object -ComObject Shell.Application
            if ($body.cmd -eq 'restore') { $sh.UndoMinimizeALL() } else { $sh.MinimizeAll() }
            return @{ ok = $true }
        }
        'screenshot' { return @{ ok = $true; path = (Save-Screenshot) } }
        'type' {
            $t = [string]$body.text
            if (-not $t -or $t.Length -gt 1000) { return @{ ok = $false; error = 'too-long' } }
            Send-Text $t
            return @{ ok = $true }
        }
        'press' {
            if (Send-KeyCombo ([string]$body.keys)) { return @{ ok = $true } }
            return @{ ok = $false; error = 'unknown-key' }
        }
        'power' {
            $cmd = [string]$body.cmd
            # Anything that ends your session needs the "yes" Jarvis asks for first.
            if ($cmd -in 'shutdown', 'restart', 'signout', 'sleep' -and $body.confirmed -ne $true) { return @{ ok = $false; error = 'needs-confirmation' } }
            switch ($cmd) {
                'lock'     { Start-Process rundll32.exe 'user32.dll,LockWorkStation' }
                'sleep'    { [void][System.Windows.Forms.Application]::SetSuspendState([System.Windows.Forms.PowerState]::Suspend, $false, $false) }
                'shutdown' { Start-Process shutdown.exe '/s /t 30 /c "Jarvis: shutting down in 30 seconds. Say: Jarvis, cancel shutdown."' -WindowStyle Hidden }
                'restart'  { Start-Process shutdown.exe '/r /t 30 /c "Jarvis: restarting in 30 seconds. Say: Jarvis, cancel shutdown."' -WindowStyle Hidden }
                'signout'  { Start-Process shutdown.exe '/l' -WindowStyle Hidden }
                'cancel'   { Start-Process shutdown.exe '/a' -WindowStyle Hidden }
                default    { return @{ ok = $false; error = 'unknown' } }
            }
            return @{ ok = $true }
        }
        'speak' {
            $script:tts.SpeakAsyncCancelAll()
            $t = [string]$body.text
            if ($t) { [void]$script:tts.SpeakAsync($t) }
            return @{ ok = $true }
        }
        'speak-stop'   { $script:tts.SpeakAsyncCancelAll(); return @{ ok = $true } }
        'speak-status' { return @{ ok = $true; speaking = ($script:tts.State -eq [System.Speech.Synthesis.SynthesizerState]::Speaking) } }
        'close-app' {
            $closed = @(Close-App $body.name)
            if ($closed.Count -eq 0) { return @{ ok = $false; error = "not-running" } }
            return @{ ok = $true; closed = $closed }
        }
        'open-url' {
            $u = [string]$body.url
            if ($u -notmatch '^(https?|spotify):') { return @{ ok = $false; error = "only web and spotify links are allowed" } }
            Start-Process $u
            return @{ ok = $true }
        }
        'spotify-search' {
            $q = [string]$body.query
            try { Start-Process ("spotify:search:" + [uri]::EscapeDataString($q)) }
            catch { return @{ ok = $false; error = "spotify-missing" } }
            return @{ ok = $true }
        }
        'spotify-play' { return (Play-Spotify ([string]$body.query)) }
        'web-search' {
            $u = [string]$body.url
            if ($u -notmatch '^https?://') { return @{ ok = $false; error = "only web links are allowed" } }
            return (Search-Web $u)
        }
        'media' {
            $key = [string]$body.key
            if (-not $mediaKeys.ContainsKey($key)) { return @{ ok = $false; error = "unknown key" } }
            $times = [Math]::Max(1, [Math]::Min(25, [int]($body.times)))
            Send-Key ([byte]$mediaKeys[$key]) $times
            return @{ ok = $true }
        }
        default { return @{ ok = $false; error = "unknown action" } }
    }
}

$listener = New-Object System.Net.HttpListener
$listener.Prefixes.Add("$origin/")
try { $listener.Start() }
catch {
    Write-Host "Couldn't start on port $Port. Is Jarvis already running in another window?" -ForegroundColor Red
    if (-not $Background) { Read-Host "Press Enter to close" }
    exit 1
}

Write-Host ""
Write-Host "  JARVIS is connected to this PC." -ForegroundColor Cyan
Write-Host "  Open $origin in Chrome or Edge. Close this window to disconnect."
Write-Host ""

if (-not $NoBrowser) {
    $chrome = @("$env:ProgramFiles\Google\Chrome\Application\chrome.exe",
                "${env:ProgramFiles(x86)}\Google\Chrome\Application\chrome.exe",
                "$env:LOCALAPPDATA\Google\Chrome\Application\chrome.exe",
                "${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe",
                "$env:ProgramFiles\Microsoft\Edge\Application\msedge.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
    if ($chrome) { Start-Process $chrome "$origin/" } else { Start-Process "$origin/" }
}

try {
    while ($listener.IsListening) {
        $ctx = $listener.GetContext()
        $req = $ctx.Request
        try {
            # Only this PC may talk to Jarvis: refuse anything from the network, even with a forged Host header.
            if (-not $req.IsLocal -or -not [Net.IPAddress]::IsLoopback($req.RemoteEndPoint.Address)) { Send-Json $ctx 403 @{ ok = $false; error = "forbidden" }; continue }
            # Reject requests addressed to any other host name (DNS rebinding).
            if ($req.Headers['Host'] -ne "localhost:$Port") { Send-Json $ctx 403 @{ ok = $false; error = "forbidden" }; continue }

            $path = $req.Url.AbsolutePath
            if ($req.HttpMethod -eq 'GET' -and ($path -eq '/' -or $path -eq '/index.html')) {
                $html = [IO.File]::ReadAllText($htmlPath, [Text.Encoding]::UTF8)
                $inject = "<script>window.JARVIS_HELPER={token:'$token'};</script>`n</head>"
                Send-Response $ctx 200 ($html.Replace('</head>', $inject)) 'text/html'
                continue
            }
            if ($req.HttpMethod -eq 'POST' -and $path.StartsWith('/api/')) {
                $o = $req.Headers['Origin']
                if (($o -and $o -ne $origin) -or $req.Headers['X-Jarvis-Token'] -ne $token) {
                    Send-Json $ctx 403 @{ ok = $false; error = "forbidden" }; continue
                }
                $reader = New-Object IO.StreamReader($req.InputStream, [Text.Encoding]::UTF8)
                $raw = $reader.ReadToEnd()
                $body = if ($raw) { $raw | ConvertFrom-Json } else { New-Object psobject }
                $action = $path.Substring(5)
                $result = Invoke-Action $action $body
                Write-Host ("  {0}  {1} {2} -> {3}" -f (Get-Date -Format 'HH:mm:ss'), $action, $raw, ($(if ($result.ok) { 'ok' } else { $result.error })))
                Send-Json $ctx 200 $result
                continue
            }
            Send-Json $ctx 404 @{ ok = $false; error = "not found" }
        }
        catch {
            Write-Host "  error: $($_.Exception.Message)" -ForegroundColor Yellow
            try { Send-Json $ctx 500 @{ ok = $false; error = $_.Exception.Message } } catch {}
        }
    }
}
finally { $listener.Stop() }
