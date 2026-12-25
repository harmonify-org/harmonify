# harmonify installer for Windows: installs, repairs and updates harmonify in its own program folder,
# %LOCALAPPDATA%\Programs\harmonify (its uv, its Python, its tool environment and the command), and puts the command
# on the user's Path. Every file it downloads is checked against the main host's manifest before use; run from an
# unpacked release zip, it copies every file from its own folder instead and checks it against the zip's manifest.
#
#   irm https://get.harmonify.example/install.ps1 | iex           install, or repair (keeps settings and migrations)
#   powershell -NoProfile -ExecutionPolicy Bypass -File .\install.ps1
#                                                                 the same, run in the folder unpacked from the zip
#   install.ps1 -WaitPid <pid,pid> -Program <folder> [-Proxy host:port]
#                                                                 harmonify update's helper: waits for harmonify to
#                                                                 exit, then repairs; the result goes to helper.json
#   install.ps1 -Uninstall -WaitPid <pid,pid> -Program <folder>   harmonify uninstall's helper: removes the program
#                                                                 folder, the Path entry and the toast identity
#
# A proxy login comes in HARMONIFY_PROXY_USER / HARMONIFY_PROXY_PASSWORD, never on the command line.
param([string]$WaitPid = '', [string]$Program = '', [string]$Proxy = '', [switch]$Uninstall)

$ErrorActionPreference = 'Stop'
$MainHost = 'https://harmonify-org.github.io/harmonify/nightly'   # the manifest always comes from here, also for the China copy
$FilesHost = 'https://harmonify-org.github.io/harmonify/nightly'  # this copy's files (release.py writes the China copy's own host)
$MinBuild = 19045                             # doctor.MIN_WINDOWS_BUILD
$NeedMB = 500
$Platform = 'win_amd64'
$SacKey = 'HKLM:\SYSTEM\CurrentControlSet\Control\CI\Policy'
$SacValue = 'VerifiedAndReputablePolicyState'
$SacVerdict = @{ 1 = 'ask'; 2 = 'info' }      # doctor's verdict; 0 or missing: nothing to say
$Aumid = 'HKCU:\Software\Classes\AppUserModelId\Harmonify.Harmonify'  # the toast identity
$MarkerText = 'Made by harmonify. harmonify uninstall deletes this folder.'  # files.MARKER_TEXT
$WaitSeconds = 600
$Pids = @($WaitPid -split ',' | Where-Object { $_ -match '^[0-9]+$' } | ForEach-Object { [int]$_ })
# an unpacked release zip: the script's own folder holds the manifest (never the current folder). irm | iex has no
# script file, or, called from a script, that script's, which isn't install.ps1; the helpers never install from one
$Bundle = ''
if ($PSCommandPath -and [IO.Path]::GetFileName($PSCommandPath) -eq 'install.ps1' -and $Pids.Count -eq 0 -and -not $Uninstall -and
        (Test-Path -LiteralPath "$PSScriptRoot\manifest.json" -PathType Leaf)) {
    $Bundle = $PSScriptRoot
}

function U([string]$s) { [regex]::Unescape($s) }

# The texts: harmonify's messages (en.py/zh.py), kept equal by tests/test_installers.py; ASCII only, since
# Windows PowerShell reads a script without a byte order mark in the computer's code page.
$Texts = @{
    'en' = @{
        'os.cpu' = '{cpu} computers aren''t supported'
        'os.cpu.fix' = 'harmonify needs an x64 (Intel or AMD) computer.'
        'os.old' = '{what} {version} is too old: harmonify needs {need} or newer'
        'install.title' = 'harmonify installer'
        'install.checking' = (U 'Checking this computer\u2026')
        'install.downloading' = (U 'Downloading harmonify {version} ({size})\u2026')
        'install.copying' = (U 'Installing harmonify {version} from this folder ({size})\u2026')
        'install.checked' = 'done, checked'
        'install.installing' = (U 'Installing\u2026')
        'install.done' = (U 'harmonify is installed. Starting setup\u2026')
        'install.window.windows' = 'Use harmonify in Windows Terminal or PowerShell (not Git Bash). New windows know the harmonify command.'
        'install.elevated' = 'Run the line in a normal PowerShell window, not as administrator.'
        'install.busy' = 'A migration is running: harmonify can''t be replaced now. Run the line again after it ends.'
        'install.busy_unknown' = 'harmonify couldn''t check whether a migration is running; installing anyway.'
        'install.sac.on' = 'Smart App Control is on on this computer. It may block harmonify, its tools or the programs it builds, because they are new and not yet known to Windows.'
        'install.sac.evaluation' = 'Note: Smart App Control is in evaluation mode on this computer. If Windows turns it on later, harmonify checks it again.'
        'install.sac.ask' = 'Install harmonify anyway?'
        'install.sac.stopped' = (U 'Nothing was installed. Smart App Control can be turned off in Windows Security \u203a App & browser control; on an up-to-date Windows it can usually be turned back on there later.')
        'install.sac.failed' = (U '{program} couldn''t run. Smart App Control is on and may have blocked it. Turn Smart App Control off in Windows Security \u203a App & browser control, then run the line again.')
        'install.space' = 'harmonify needs {need} MB on {disk}; {free} MB is free.'
        'install.damaged' = 'The download is damaged or was changed on the way. Nothing was installed. Try again later.'
        'install.failed' = 'Installing harmonify failed: {reason}.'
        'install.restored' = 'harmonify {version} still works.'
        'install.not_ours' = '{path} already exists and isn''t harmonify''s. Rename or remove it, then run the line again.'
        'install.repair_bundle' = 'download the latest harmonify zip from the Releases page and run its installer'
        'install.unpack' = 'Unpack the whole harmonify zip, then run the installer from the unpacked folder.'
        'update.again' = 'harmonify was started again during the update. Run harmonify update again.'
        'term.yes' = 'Yes'
        'term.no' = 'No'
    }
    'zh' = @{
        'os.cpu' = (U '\u4e0d\u652f\u6301 {cpu} \u67b6\u6784\u7684\u7535\u8111')
        'os.cpu.fix' = (U 'harmonify \u9700\u8981 x64\uff08Intel \u6216 AMD\uff09\u7535\u8111\u3002')
        'os.old' = (U '{what} {version} \u7248\u672c\u8fc7\u65e7\uff1aharmonify \u9700\u8981 {need} \u6216\u66f4\u9ad8\u7248\u672c')
        'install.title' = (U 'harmonify \u5b89\u88c5\u7a0b\u5e8f')
        'install.checking' = (U '\u6b63\u5728\u68c0\u67e5\u6b64\u7535\u8111\u2026')
        'install.downloading' = (U '\u6b63\u5728\u4e0b\u8f7d harmonify {version}\uff08{size}\uff09\u2026')
        'install.copying' = (U '\u6b63\u5728\u4ece\u6b64\u6587\u4ef6\u5939\u5b89\u88c5 harmonify {version}\uff08{size}\uff09\u2026')
        'install.checked' = (U '\u5b8c\u6210\uff0c\u5df2\u6821\u9a8c')
        'install.installing' = (U '\u6b63\u5728\u5b89\u88c5\u2026')
        'install.done' = (U 'harmonify \u5df2\u5b89\u88c5\u3002\u6b63\u5728\u542f\u52a8\u8bbe\u7f6e\u2026')
        'install.window.windows' = (U '\u8bf7\u5728 Windows Terminal \u6216 PowerShell \u4e2d\u4f7f\u7528 harmonify\uff08\u4e0d\u8981\u4f7f\u7528 Git Bash\uff09\u3002\u65b0\u6253\u5f00\u7684\u7a97\u53e3\u53ef\u4ee5\u8bc6\u522b harmonify \u547d\u4ee4\u3002')
        'install.elevated' = (U '\u8bf7\u5728\u666e\u901a\u7684 PowerShell \u7a97\u53e3\u4e2d\u8fd0\u884c\u8be5\u547d\u4ee4\uff0c\u4e0d\u8981\u4ee5\u7ba1\u7406\u5458\u8eab\u4efd\u8fd0\u884c\u3002')
        'install.busy' = (U '\u6709\u8fc1\u79fb\u6b63\u5728\u8fd0\u884c\uff1a\u73b0\u5728\u65e0\u6cd5\u66ff\u6362 harmonify\u3002\u8bf7\u5728\u5b83\u7ed3\u675f\u540e\u518d\u6b21\u8fd0\u884c\u8be5\u547d\u4ee4\u3002')
        'install.busy_unknown' = (U 'harmonify \u65e0\u6cd5\u68c0\u67e5\u662f\u5426\u6709\u8fc1\u79fb\u6b63\u5728\u8fd0\u884c\uff1b\u4ecd\u5c06\u7ee7\u7eed\u5b89\u88c5\u3002')
        'install.sac.on' = (U '\u6b64\u7535\u8111\u5df2\u5f00\u542f\u667a\u80fd\u5e94\u7528\u63a7\u5236\u3002harmonify\u3001\u5176\u5de5\u5177\u6216\u5176\u6784\u5efa\u7684\u7a0b\u5e8f\u662f\u65b0\u7684\uff0cWindows \u5c1a\u672a\u8bc6\u522b\uff0c\u56e0\u6b64\u53ef\u80fd\u88ab\u963b\u6b62\u3002')
        'install.sac.evaluation' = (U '\u6ce8\u610f\uff1a\u6b64\u7535\u8111\u4e0a\u7684\u667a\u80fd\u5e94\u7528\u63a7\u5236\u5904\u4e8e\u8bc4\u4f30\u6a21\u5f0f\u3002\u5982\u679c Windows \u4e4b\u540e\u5f00\u542f\u5b83\uff0charmonify \u4f1a\u518d\u6b21\u68c0\u67e5\u3002')
        'install.sac.ask' = (U '\u4ecd\u8981\u5b89\u88c5 harmonify\uff1f')
        'install.sac.stopped' = (U '\u672a\u5b89\u88c5\u4efb\u4f55\u5185\u5bb9\u3002\u53ef\u4ee5\u5728"Windows \u5b89\u5168\u4e2d\u5fc3 \u203a \u5e94\u7528\u548c\u6d4f\u89c8\u5668\u63a7\u5236"\u4e2d\u5173\u95ed\u667a\u80fd\u5e94\u7528\u63a7\u5236\uff1b\u5728\u5df2\u66f4\u65b0\u7684 Windows \u4e0a\uff0c\u901a\u5e38\u4e4b\u540e\u4e5f\u53ef\u4ee5\u5728\u90a3\u91cc\u91cd\u65b0\u5f00\u542f\u3002')
        'install.sac.failed' = (U '{program} \u65e0\u6cd5\u8fd0\u884c\u3002\u667a\u80fd\u5e94\u7528\u63a7\u5236\u5df2\u5f00\u542f\uff0c\u53ef\u80fd\u963b\u6b62\u4e86\u5b83\u3002\u8bf7\u5728"Windows \u5b89\u5168\u4e2d\u5fc3 \u203a \u5e94\u7528\u548c\u6d4f\u89c8\u5668\u63a7\u5236"\u4e2d\u5173\u95ed\u667a\u80fd\u5e94\u7528\u63a7\u5236\uff0c\u7136\u540e\u518d\u6b21\u8fd0\u884c\u8be5\u547d\u4ee4\u3002')
        'install.space' = (U 'harmonify \u9700\u8981 {disk} \u4e0a\u6709 {need} MB \u7a7a\u95f4\uff1b\u5f53\u524d\u53ef\u7528 {free} MB\u3002')
        'install.damaged' = (U '\u4e0b\u8f7d\u7684\u6587\u4ef6\u5df2\u635f\u574f\u6216\u5728\u4f20\u8f93\u4e2d\u88ab\u66f4\u6539\u3002\u672a\u5b89\u88c5\u4efb\u4f55\u5185\u5bb9\u3002\u8bf7\u7a0d\u540e\u91cd\u8bd5\u3002')
        'install.failed' = (U '\u5b89\u88c5 harmonify \u5931\u8d25\uff1a{reason}\u3002')
        'install.restored' = (U 'harmonify {version} \u4ecd\u53ef\u4f7f\u7528\u3002')
        'install.not_ours' = (U '{path} \u5df2\u5b58\u5728\u4e14\u4e0d\u5c5e\u4e8e harmonify\u3002\u8bf7\u91cd\u547d\u540d\u6216\u5220\u9664\u5b83\uff0c\u7136\u540e\u518d\u6b21\u8fd0\u884c\u8be5\u547d\u4ee4\u3002')
        'install.repair_bundle' = (U '\u4ece Releases \u9875\u9762\u4e0b\u8f7d\u6700\u65b0\u7684 harmonify \u538b\u7f29\u5305\uff0c\u7136\u540e\u8fd0\u884c\u5176\u4e2d\u7684\u5b89\u88c5\u7a0b\u5e8f')
        'install.unpack' = (U '\u8bf7\u5148\u5b8c\u6574\u89e3\u538b harmonify \u538b\u7f29\u5305\uff0c\u7136\u540e\u4ece\u89e3\u538b\u540e\u7684\u6587\u4ef6\u5939\u8fd0\u884c\u5b89\u88c5\u7a0b\u5e8f\u3002')
        'update.again' = (U '\u66f4\u65b0\u671f\u95f4 harmonify \u88ab\u518d\u6b21\u542f\u52a8\u3002\u8bf7\u518d\u6b21\u8fd0\u884c harmonify update\u3002')
        'term.yes' = (U '\u662f')
        'term.no' = (U '\u5426')
    }
}

$Lang = 'en'
$Culture = (Get-UICulture).Name
if ($Culture -like 'zh*' -and $Culture -notmatch '-(TW|HK|MO|Hant)') { $Lang = 'zh' }

function T([string]$Key, [hashtable]$Values = @{}) {
    $text = $Texts[$Lang][$Key]
    foreach ($name in $Values.Keys) { $text = $text.Replace('{' + $name + '}', [string]$Values[$name]) }
    $text
}

class Stop : Exception {  # a refusal or failure with its text; nothing more is done
    [string]$Program
    Stop([string]$text, [string]$program) : base($text) { $this.Program = $program }
}
function Stop-With([string]$text, [string]$program = '') { throw [Stop]::new($text, $program) }

function Quote([string]$a) {  # one argument as Windows' command-line parser reads it back
    '"' + ($a -replace '(\\*)"', '$1$1\"' -replace '(\\+)$', '$1$1') + '"'
}

function Test-Ours([string]$folder) {  # harmonify's marker of kind program, in a real folder (never a link)
    $item = Get-Item -LiteralPath $folder -Force -ErrorAction SilentlyContinue
    if ($null -eq $item -or -not $item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        return $false
    }
    $marker = Join-Path $folder '.harmonify-folder'
    $m = Get-Item -LiteralPath $marker -Force -ErrorAction SilentlyContinue
    if ($null -eq $m -or $m.PSIsContainer -or ($m.Attributes -band [IO.FileAttributes]::ReparsePoint)) { return $false }
    return @(Get-Content -LiteralPath $marker -Encoding UTF8) -contains 'kind=program'
}

function Test-Empty([string]$folder) {  # a real, empty folder: nothing in it to lose
    $item = Get-Item -LiteralPath $folder -Force -ErrorAction SilentlyContinue
    if ($null -eq $item -or -not $item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        return $false
    }
    return @(Get-ChildItem -LiteralPath $folder -Force).Count -eq 0
}

function Write-Utf8([string]$path, [string]$text) {
    [IO.File]::WriteAllText($path, $text, (New-Object Text.UTF8Encoding $false))
}

function Wait-Harmonify {
    foreach ($id in $Pids) {
        Wait-Process -Id $id -Timeout $WaitSeconds -ErrorAction SilentlyContinue
    }
}

function Get-Sac {
    $v = (Get-ItemProperty -LiteralPath $SacKey -Name $SacValue -ErrorAction SilentlyContinue).$SacValue
    if ($null -eq $v) { return 0 }
    return [int]$v
}

function Update-UserPath([string]$add, [string]$remove) {
    # read unexpanded and written back as REG_EXPAND_SZ, so %USERPROFILE% entries keep working
    $key = [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey('Environment', $true)
    try {
        $old = [string]$key.GetValue('Path', '', [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames)
        $parts = @($old -split ';' | Where-Object { $_ -ne '' -and $_ -ne $remove -and $_ -ne $add })
        if ($add) { $parts += $add }
        $key.SetValue('Path', ($parts -join ';'), [Microsoft.Win32.RegistryValueKind]::ExpandString)
    } finally {
        $key.Close()
    }
    # a variable set and cleared through .NET broadcasts WM_SETTINGCHANGE: new windows see the new Path
    [Environment]::SetEnvironmentVariable('HARMONIFY_PATH_CHANGED', '1', 'User')
    [Environment]::SetEnvironmentVariable('HARMONIFY_PATH_CHANGED', $null, 'User')
}

function Get-File([string]$url, [string]$out) {  # follows at most 5 redirects, each only to an https address
    for ($hop = 0; $hop -le 5; $hop++) {
        if (-not $url.StartsWith('https://')) { Stop-With (T 'install.failed' @{ reason = "not an https address: $url" }) }
        $r = [Net.HttpWebRequest]::Create($url)
        $r.AllowAutoRedirect = $false
        if ($Proxy) {
            $r.Proxy = New-Object Net.WebProxy ("http://$Proxy")
            if ($env:HARMONIFY_PROXY_USER) {
                $r.Proxy.Credentials = New-Object Net.NetworkCredential ($env:HARMONIFY_PROXY_USER, $env:HARMONIFY_PROXY_PASSWORD)
            }
        }
        $next = $null
        try {
            $response = $r.GetResponse()
            try {
                if ([int]$response.StatusCode -ge 300) {
                    $next = $response.Headers['Location']
                } else {
                    $file = [IO.File]::Create($out)
                    try { $response.GetResponseStream().CopyTo($file) } finally { $file.Dispose() }
                    return
                }
            } finally {
                $response.Dispose()
            }
        } catch {
            Stop-With (T 'install.failed' @{ reason = "$($_.Exception.Message) ($url)" })
        }
        if (-not $next) { Stop-With (T 'install.failed' @{ reason = "a redirect without an address ($url)" }) }
        $url = ([Uri]::new([Uri]$url, $next)).AbsoluteUri
    }
    Stop-With (T 'install.failed' @{ reason = "too many redirects ($url)" })
}

function Get-Into([string]$from, [string]$out, [long]$size = -1) {  # a copy from the unpacked zip, or a download
    if (-not $Bundle) { Get-File $from $out; return }
    if (Test-Path -LiteralPath $from) {  # a missing file: Copy-Item names it below
        # regular files only, of the listed size: a link or device could point anywhere or never end
        $item = Get-Item -LiteralPath $from -Force
        if (-not (Test-Path -LiteralPath $from -PathType Leaf) -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
                ($size -ge 0 -and $item.Length -ne $size)) {
            Write-Host ''
            Stop-Damaged
        }
    }
    try {
        Copy-Item -LiteralPath $from -Destination $out
        Unblock-File -LiteralPath $out  # as a download: no "from the internet" mark, so uv.exe never starts from one
    } catch {
        Stop-With (T 'install.failed' @{ reason = "$($_.Exception.Message) ($from)" })
    }
}

function Get-RepairLine {  # how to run the installer again: this copy's line, or a new zip for an install from one
    if ($Bundle) { T 'install.repair_bundle' } else { "irm $FilesHost/install.ps1 | iex" }
}

function Stop-Damaged {
    $text = T 'install.damaged'
    if ($Bundle) { $text += "`n  " + (Get-RepairLine) }
    Stop-With $text
}

function Get-ExitCode([string]$exe, [string[]]$arguments) {  # a failing or broken python gives an exit code, never a stop
    $ErrorActionPreference = 'Continue'
    try { & $exe @arguments *> $null; return $LASTEXITCODE } catch { return -1 }
}

function Invoke-Clean([string]$exe, [string[]]$arguments, [hashtable]$set, [string]$log) {
    # a child without the user's UV_*, virtual environment or Python variables: they can't redirect the install
    $psi = New-Object Diagnostics.ProcessStartInfo $exe
    $psi.UseShellExecute = $false
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true
    $psi.Arguments = ($arguments | ForEach-Object { Quote $_ }) -join ' '
    foreach ($name in @($psi.EnvironmentVariables.Keys)) {
        if ($name -match '^(UV_|VIRTUAL_ENV|CONDA|PYTHON)') { $psi.EnvironmentVariables.Remove($name) }
    }
    foreach ($name in $set.Keys) { $psi.EnvironmentVariables[$name] = [string]$set[$name] }
    $p = [Diagnostics.Process]::Start($psi)
    $out = $p.StandardOutput.ReadToEndAsync()
    $err = $p.StandardError.ReadToEndAsync()
    $p.WaitForExit()
    Write-Utf8 $log ($out.Result + $err.Result)
    return $p.ExitCode
}

function Remove-Folder([string]$path) {  # cmd's rmdir never follows a junction inside
    if (-not (Test-Path -LiteralPath $path)) { return }
    $psi = New-Object Diagnostics.ProcessStartInfo (Join-Path ([Environment]::SystemDirectory) 'cmd.exe'), '/d /c rmdir /s /q "%HM_DEL%"'
    $psi.UseShellExecute = $false
    $psi.EnvironmentVariables['HM_DEL'] = $path  # cmd expands it once: a % in the path stays a %
    [Diagnostics.Process]::Start($psi).WaitForExit()
}

# harmonify's commands in bin\ (pyproject's [project.scripts]: harmonify, and the agent's tools a round runs by name)
$Commands = @('harmonify.exe', 'hmfy.exe', 'harmonify-build.exe')

function Move-Back([string]$p) {  # the .previous copies back in place of a half-made new one
    $pairs = @(, @("$p\tools\harmonify", 'harmonify.previous')) + @($Commands | ForEach-Object { , @("$p\bin\$_", "$_.previous") })
    foreach ($pair in $pairs) {
        $previous = Join-Path (Split-Path $pair[0] -Parent) $pair[1]
        if (Test-Path -LiteralPath $previous) {
            if (Test-Path -LiteralPath $pair[0] -PathType Container) { Remove-Folder $pair[0] }
            Remove-Item -LiteralPath $pair[0] -Force -ErrorAction SilentlyContinue
            Rename-Retry $previous (Split-Path $pair[0] -Leaf)  # a short scan hold never leaves .previous behind
        }
    }
}

function Rename-Retry([string]$path, [string]$name) {  # a virus scan or the indexer may hold a file for a moment
    for ($try = 1; ; $try++) {
        try { Rename-Item -LiteralPath $path -NewName $name; return }
        catch { if ($try -ge 5) { throw }; Start-Sleep -Seconds 1 }
    }
}

function Get-Version([string]$p) {  # the installed harmonify's version, '' when unknown
    $meta = @(Get-ChildItem -LiteralPath "$p\tools\harmonify\Lib\site-packages" -Filter 'harmonify-*.dist-info' -ErrorAction SilentlyContinue)[0]
    if (-not $meta) { return '' }
    return ((Get-Content -LiteralPath "$($meta.FullName)\METADATA" -Encoding UTF8) -match '^Version: ' | Select-Object -First 1) -replace '^Version: ', ''
}

function Test-Running([string]$p) {  # a program from the folder runs: harmonify was started again
    foreach ($proc in @(Get-Process -ErrorAction SilentlyContinue)) {
        try { if ($proc.Path -and $proc.Path.StartsWith("$p\", [StringComparison]::OrdinalIgnoreCase)) { return $true } } catch { }
    }
    return $false
}

function Install-Harmonify {
    # without its zip, a copy still naming the placeholder host can never install (this line must not start with the name)
    if (-not $Bundle -and $MainHost -eq 'https://get.harmonify.example') { Stop-With (T 'install.unpack') }
    $helper = $Pids.Count -gt 0
    Write-Host (T 'install.title')
    Write-Host -NoNewline ((T 'install.checking') + ' ')

    # --- this computer
    $cpu = (Get-ItemProperty 'HKLM:\SYSTEM\CurrentControlSet\Control\Session Manager\Environment').PROCESSOR_ARCHITECTURE
    if ($cpu -ne 'AMD64') {  # the native processor: an x64 PowerShell emulated on ARM still reads ARM64
        Write-Host ''
        Stop-With ((T 'os.cpu' @{ cpu = $cpu.ToLower() }) + "`n" + (T 'os.cpu.fix'))
    }
    $build = [int](Get-ItemProperty 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion').CurrentBuildNumber
    if ($build -lt $MinBuild) {
        Write-Host ''
        Stop-With (T 'os.old' @{ what = 'Windows build'; version = $build; need = "Windows build $MinBuild" })
    }
    $principal = New-Object Security.Principal.WindowsPrincipal ([Security.Principal.WindowsIdentity]::GetCurrent())
    if ($principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {  # true only when elevated
        Write-Host ''
        Stop-With (T 'install.elevated')
    }
    $windows = if ($build -ge 22000) { 'Windows 11' } else { 'Windows 10' }
    Write-Host "$windows (64-bit) $([char]0x2713)"
    $script:SacOn = $false
    switch ($SacVerdict[(Get-Sac)]) {
        'info' { Write-Host (T 'install.sac.evaluation') }
        'ask' {
            $script:SacOn = $true
            if (-not $helper) {
                Write-Host (T 'install.sac.on')
                $answer = Read-Host ((T 'install.sac.ask') + ' [y/N]')
                if ($answer -notmatch '^(y|yes|' + [regex]::Escape((T 'term.yes')) + ')$') { Stop-With (T 'install.sac.stopped') }
            }
        }
    }

    # --- the program folder
    $p = if ($Program) { $Program } else { Join-Path $env:LOCALAPPDATA 'Programs\harmonify' }
    if ($Program -and -not (Test-Ours $p)) { Stop-With (T 'install.not_ours' @{ path = $p }) }  # the helper's folder
    # an empty folder is taken as harmonify's: an uninstall whose last delete failed leaves one without its marker
    if ((Test-Path -LiteralPath $p) -and -not (Test-Ours $p) -and -not (Test-Empty $p)) {
        Stop-With (T 'install.not_ours' @{ path = $p })
    }
    if ($helper) {
        Write-Utf8 "$p\helper.json" ((@{ what = 'update'; state = 'running' } | ConvertTo-Json -Compress) + "`n")
        Wait-Harmonify
    }

    # --- a migration running? (the helper asks after harmonify exited and let the lock go)
    $oldPython = "$p\tools\harmonify\Scripts\python.exe"
    if (Test-Path -LiteralPath $oldPython) {
        $busy = Get-ExitCode $oldPython @('-I', '-m', 'harmonify.system.busy')
        if ($busy -eq 3) { Stop-With (T 'install.busy') }
        if ($busy -ne 0) { Write-Host (T 'install.busy_unknown') }
    }

    # --- free space
    $top = $p
    while (-not (Test-Path -LiteralPath $top)) { $top = Split-Path $top -Parent }
    $freeMB = [math]::Floor((New-Object IO.DriveInfo ([IO.Path]::GetPathRoot($top))).AvailableFreeSpace / 1MB)
    if ($freeMB -lt $NeedMB) { Stop-With (T 'install.space' @{ need = $NeedMB; disk = [IO.Path]::GetPathRoot($top); free = $freeMB }) }

    # --- downloads
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    $tmp = Join-Path ([IO.Path]::GetTempPath()) ('harmonify-install-' + [guid]::NewGuid().ToString('N'))
    New-Item -ItemType Directory -Path "$tmp\files", "$tmp\wheels" | Out-Null
    $made, $swapped, $installed = $false, $false, $false
    try {
        Get-Into $(if ($Bundle) { "$Bundle\manifest.json" } else { "$MainHost/manifest.json" }) "$tmp\manifest.json"
        $manifest = Get-Content -LiteralPath "$tmp\manifest.json" -Raw -Encoding UTF8 | ConvertFrom-Json
        $version, $python = [string]$manifest.version, [string]$manifest.python
        if ($version -notmatch '^[0-9][0-9A-Za-z.+-]{0,40}$' -or $python -notmatch '^[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}$') {
            Stop-Damaged
        }
        $havePython = Test-Path -LiteralPath "$p\python\cpython-$python-windows-x86_64-none\python.exe"
        $wanted = @($manifest.files | Where-Object {
            $e = $_  # inside switch, $_ is the role
            $e.platform -eq $Platform -and [string]$e.name -match '^[A-Za-z0-9][A-Za-z0-9._+-]*$' -and
            ($e.role -ne 'python' -or [string]$e.dir -match '^[A-Za-z0-9][A-Za-z0-9._+-]*$') -and
            [string]$e.sha256 -match '^[0-9a-f]{64}$' -and $(switch ($e.role) {
                'installer' { $e.files -eq $FilesHost }
                'python' { -not $havePython }
                'uv' { $true }
                'wheel' { $true }
                default { $false }
            })
        })
        foreach ($role in @('uv', 'installer', 'wheel')) {
            if (-not ($wanted | Where-Object { $_.role -eq $role })) { Stop-Damaged }
        }
        if (-not $havePython -and -not ($wanted | Where-Object { $_.role -eq 'python' })) { Stop-Damaged }
        $total = ($wanted | Measure-Object -Property size -Sum).Sum
        Write-Host -NoNewline ((T $(if ($Bundle) { 'install.copying' } else { 'install.downloading' }) @{ version = $version; size = "$([math]::Ceiling($total / 1e6)) MB" }) + ' ')
        foreach ($f in $wanted) {
            $file = "$tmp\files\$($f.name)"
            Get-Into $(if ($Bundle) { "$Bundle\files\$($f.name)" } else { "$FilesHost/files/$($f.name)" }) $file ([long]$f.size)
            if ((Get-Item -LiteralPath $file).Length -ne [long]$f.size -or
                    (Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash.ToLower() -ne $f.sha256) {
                Write-Host ''
                Stop-Damaged
            }
            switch ($f.role) {
                'uv' { $uvZip = $file }
                'installer' { $scriptCopy = $file }
                'wheel' { Move-Item -LiteralPath $file -Destination "$tmp\wheels" }
                'python' { $pyArchive = $file }
            }
        }
        Write-Host (T 'install.checked')

        # --- install
        Write-Host (T 'install.installing')
        if (-not (Test-Path -LiteralPath $p)) { New-Item -ItemType Directory -Path $p | Out-Null }
        if (-not (Test-Ours $p)) {  # new, or empty at the check above
            if (-not (Test-Empty $p)) { Stop-With (T 'install.not_ours' @{ path = $p }) }  # filled since
            Write-Utf8 "$p\.harmonify-folder" "$MarkerText`nkind=program`n"
            $made = $true
        }
        # a swap killed between its renames left .previous: put it back when the current one is missing or broken
        if (Test-Path -LiteralPath "$p\tools\harmonify.previous") {
            $ok = $false
            if (Test-Path -LiteralPath "$p\tools\harmonify\Scripts\python.exe") {
                $ok = (Get-ExitCode "$p\tools\harmonify\Scripts\python.exe" @('-I', '-c', 'import harmonify.cli')) -eq 0
            }
            if (-not $ok) { Move-Back $p }
            Remove-Folder "$p\tools\harmonify.previous"
        }
        foreach ($c in $Commands) {  # also when only a command's copy outlived a finished install's cleanup
            $old = "$p\bin\$c.previous"
            if (-not (Test-Path -LiteralPath $old)) { continue }
            if (Test-Path -LiteralPath "$p\bin\$c") { Remove-Item -LiteralPath $old -Force -ErrorAction SilentlyContinue }
            else { Rename-Item -LiteralPath $old -NewName $c -ErrorAction SilentlyContinue }  # the command's only copy
        }
        # a leftover Windows won't let go of: the swap's rename would fail on it, and its Move-Back would then put
        # this stale copy in place of the working one. Stop with the installed version untouched
        $left = @(@("$p\tools\harmonify.previous") + @($Commands | ForEach-Object { "$p\bin\$_.previous" }) |
            Where-Object { Test-Path -LiteralPath $_ })
        if ($left.Count -gt 0) {
            $text = T 'install.failed' @{ reason = "$($left[0]), left by an earlier install, can't be deleted: a program may still be using it" }
            $v = Get-Version $p
            if ($v -and (Test-Path -LiteralPath "$p\bin\harmonify.exe")) { $text += "`n" + (T 'install.restored' @{ version = $v }) }
            Stop-With $text
        }
        Expand-Archive -LiteralPath $uvZip -DestinationPath "$tmp\uv"
        # never `| Select-Object -First`: Windows PowerShell then leaves the listing's folder open until the next
        # garbage collection, and a folder held open can't be renamed or deleted
        $uvNew = @(Get-ChildItem -LiteralPath "$tmp\uv" -Recurse -Filter uv.exe)[0]
        if ($null -eq $uvNew) { Stop-With (T 'install.failed' @{ reason = "uv's archive holds no uv.exe" }) }
        Remove-Folder "$p\uv.new"
        Remove-Folder "$p\uv.old"
        New-Item -ItemType Directory -Path "$p\uv.new" | Out-Null
        Copy-Item -LiteralPath $uvNew.FullName -Destination "$p\uv.new\uv.exe"
        if (Test-Path -LiteralPath "$p\uv") { Rename-Item -LiteralPath "$p\uv" -NewName 'uv.old' }
        Rename-Item -LiteralPath "$p\uv.new" -NewName 'uv'
        Remove-Folder "$p\uv.old"
        $pyDir = "$p\python\cpython-$python-windows-x86_64-none"
        if (-not $havePython) {  # unpacked here, not by uv: uv's install links cpython-3.x to it, and Windows refuses a
            # standard user's new junction as an untrusted mount point. tar.exe ships with Windows 10 1803 and later
            # staged beside its final place, so the last step is one rename; tar gets only short ASCII names (run in
            # the stage folder), as it may read its arguments in the ANSI code page
            $stage = "$pyDir.unpack"
            Remove-Folder $stage
            New-Item -ItemType Directory -Force -Path $stage | Out-Null
            Move-Item -LiteralPath $pyArchive -Destination "$stage\python.tar.gz"
            Push-Location -LiteralPath $stage
            try { $code = Get-ExitCode (Join-Path ([Environment]::SystemDirectory) 'tar.exe') @('-xzf', 'python.tar.gz', '--strip-components', '1') }
            finally { Pop-Location }
            Remove-Item -LiteralPath "$stage\python.tar.gz" -Force -ErrorAction SilentlyContinue
            if ($code -ne 0 -or -not (Test-Path -LiteralPath "$stage\python.exe" -PathType Leaf)) {
                Remove-Folder $stage
                Stop-With (T 'install.failed' @{ reason = "Python's archive couldn't be unpacked" })
            }
            Remove-Folder $pyDir  # a half-made one: python.exe was missing
            try { Rename-Retry $stage (Split-Path $pyDir -Leaf) } catch { }
            if (-not (Test-Path -LiteralPath "$pyDir\python.exe" -PathType Leaf)) {
                Remove-Folder $stage
                Stop-With (T 'install.failed' @{ reason = "$pyDir can't be replaced: a program may still be using it" })
            }
        }

        $oldVersion = ''
        if (Test-Path -LiteralPath "$p\tools\harmonify") {
            $oldVersion = Get-Version $p
            $swapped = $true  # from here a stop of any kind puts the .previous copies back (the finally below)
            try {
                Rename-Retry "$p\tools\harmonify" 'harmonify.previous'
                foreach ($c in $Commands) {  # uv refuses to install over a command no installed tool owns
                    if (Test-Path -LiteralPath "$p\bin\$c") { Rename-Retry "$p\bin\$c" "$c.previous" }
                }
            } catch {  # "started again" only when a program from the folder runs; anything else says its own reason
                $why = $_.Exception.Message
                Move-Back $p
                if (Test-Running $p) { Stop-With (T 'update.again') }
                $text = T 'install.failed' @{ reason = $why.TrimEnd('.') }
                if ($oldVersion) { $text += "`n" + (T 'install.restored' @{ version = $oldVersion }) }
                Stop-With $text
            }
        }
        $uvEnv = @{
            UV_NO_CONFIG = '1'; UV_NO_PROGRESS = '1'; UV_LINK_MODE = 'copy'; UV_PYTHON_PREFERENCE = 'only-managed'
            UV_PYTHON_DOWNLOADS = 'never'; UV_PYTHON_INSTALL_DIR = "$p\python"; UV_TOOL_DIR = "$p\tools"
            UV_TOOL_BIN_DIR = "$p\bin"; UV_CACHE_DIR = "$tmp\cache"; TEMP = $tmp; TMP = $tmp
        }
        $reason = ''
        try {
            $code = Invoke-Clean "$p\uv\uv.exe" @('tool', 'install', '--python', "$pyDir\python.exe", '--no-index', '--find-links', "$tmp\wheels", "harmonify==$version") $uvEnv "$tmp\uv.log"
        } catch {  # uv.exe couldn't start (blocked or damaged)
            $code, $reason = -1, $_.Exception.Message
        }
        if ($code -ne 0) {
            if (-not $reason) { $reason = ([string](@(Get-Content -LiteralPath "$tmp\uv.log" -Encoding UTF8 | Where-Object { $_.Trim() }) | Select-Object -Last 1)).Trim().TrimEnd('.') }
            $text = T 'install.failed' @{ reason = $reason }
            if ($oldVersion) { $text += "`n" + (T 'install.restored' @{ version = $oldVersion }) }
            Stop-With $text 'uv.exe'
        }
        $installed = $true
        Remove-Folder "$p\tools\harmonify.previous"
        foreach ($c in $Commands) { Remove-Item -LiteralPath "$p\bin\$c.previous" -Force -ErrorAction SilentlyContinue }
        Copy-Item -LiteralPath $scriptCopy -Destination "$p\install.ps1" -Force
        Write-Utf8 "$p\source.json" ((@{ files = $FilesHost; version = $version; bundle = [bool]$Bundle } | ConvertTo-Json -Compress) + "`n")

        # --- the command on the Path, and the toast identity
        Update-UserPath "$p\bin" ''
        if (($env:Path -split ';') -notcontains "$p\bin") { $env:Path = "$env:Path;$p\bin" }
        New-Item -Path $Aumid -Force | Out-Null
        Set-ItemProperty -LiteralPath $Aumid -Name 'DisplayName' -Value 'harmonify'
        return $version
    } finally {  # also on Ctrl+C, which stops the script wherever it is
        $notBack = ''
        if ($swapped -and -not $installed) {  # a failed or stopped repair leaves the previous version
            try { Move-Back $p } catch { $notBack = $_.Exception.Message }
        }
        Remove-Folder $tmp
        if ($made -and -not $installed) { Remove-Folder $p }  # a failed first install leaves nothing
        # in place of "still works": the .previous copy stays, and the next run of the line puts it back
        if ($notBack) {
            Stop-With ((T 'install.failed' @{ reason = "the previous version couldn't be put back ($($notBack.TrimEnd('.')))" }) + "`n  " + (Get-RepairLine))
        }
    }
}

function Remove-Harmonify {
    if (-not $Program -or -not (Test-Ours $Program)) { return 1 }  # only the folder harmonify named, by its marker
    Wait-Harmonify
    try {  # the marker last, as uninstall.delete: a delete a busy file stops leaves a folder still known as harmonify's
        foreach ($item in @(Get-ChildItem -LiteralPath $Program -Force | Where-Object { $_.Name -ne '.harmonify-folder' })) {
            if ($item.PSIsContainer) { Remove-Folder $item.FullName } else { Remove-Item -LiteralPath $item.FullName -Force }
        }
        $left = @(Get-ChildItem -LiteralPath $Program -Force | Where-Object { $_.Name -ne '.harmonify-folder' })
        if ($left.Count -gt 0) { throw "$($left[0].FullName) can't be deleted" }  # rmdir says nothing
        Remove-Item -LiteralPath "$Program\.harmonify-folder" -Force
        [IO.Directory]::Delete($Program, $false)  # never asks (a child that appeared since makes it throw, not prompt)
    } catch {  # the marker stays: the install line repairs it, its first start says uninstall didn't finish, and the
        # Path entry stays so harmonify uninstall then runs again
        if (Test-Ours $Program) {
            Write-Utf8 "$Program\helper.json" ((@{ what = 'uninstall'; state = 'failed'; text = "$($_.Exception.Message)" } | ConvertTo-Json -Compress) + "`n")
        }
        return 1
    }
    Update-UserPath '' "$Program\bin"
    Remove-Item -LiteralPath $Aumid -Recurse -Force -ErrorAction SilentlyContinue
    if ($PSCommandPath) { Remove-Item -LiteralPath $PSCommandPath -Force -ErrorAction SilentlyContinue }  # our copy in %TEMP%
    return 0
}

function Main {
    if ($Uninstall) { return (Remove-Harmonify) }
    $helper = $Pids.Count -gt 0
    $script:SacOn = $false
    $result = @{ what = 'update'; state = 'failed'; text = ''; sac = $false }
    try {
        $version = Install-Harmonify
        $result.state, $result.version = 'done', $version
    } catch [Stop] {
        $text = $_.Exception.Message
        if ($script:SacOn -and $_.Exception.Program) { $text = T 'install.sac.failed' @{ program = $_.Exception.Program } }
        $result.text, $result.sac = $text, ($script:SacOn -and $_.Exception.Program)
        if (-not $helper) {
            if (-not $script:SacOn -and $_.Exception.Program) { $text += "`n  " + (Get-RepairLine) }
            Write-Host $text
            return 1
        }
    } catch {
        $text = if ($script:SacOn) { T 'install.sac.failed' @{ program = 'harmonify' } } else { T 'install.failed' @{ reason = $_.Exception.Message } }
        $result.text, $result.sac = $text, $script:SacOn
        if (-not $helper) { Write-Host $text; return 1 }
    }
    if ($helper) {
        if (Test-Ours $Program) { Write-Utf8 "$Program\helper.json" (($result | ConvertTo-Json -Compress) + "`n") }
        if ($result.state -eq 'done') { return 0 } else { return 1 }
    }
    Write-Host (T 'install.done')
    if ($script:SacOn) { return 'setup-sac' } else { return 'setup' }
}

$code = Main
if ($code -is [string]) {  # start setup: outside Main, whose output is captured, so setup gets the console
    $sac, $code = ($code -eq 'setup-sac'), 0
    try {
        & (Join-Path $env:LOCALAPPDATA 'Programs\harmonify\bin\harmonify.exe') setup
        Write-Host (T 'install.window.windows')
    } catch {  # harmonify.exe blocked or missing
        if ($sac) { Write-Host (T 'install.sac.failed' @{ program = 'harmonify.exe' }) }
        else { Write-Host (T 'install.failed' @{ reason = $_.Exception.Message }) }
        $code = 1
    }
}
if ($PSCommandPath) { exit $code }  # run as a file (the helpers, a zip's -File run); never exit the window `irm | iex` runs in
