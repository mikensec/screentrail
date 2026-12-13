# screentrail PowerShell hook: logs each command with exit status and duration.
# Commands starting with a space are not logged.
$global:__StrailHome = if ($env:SCREENTRAIL_HOME) { $env:SCREENTRAIL_HOME } else { Join-Path $HOME '.screentrail' }
$global:__StrailLog = Join-Path $global:__StrailHome 'shell.log'
$global:__StrailLastId = (Get-History -Count 1).Id
if (-not $global:__StrailOrigPrompt) { $global:__StrailOrigPrompt = $function:prompt }
function global:prompt {
    $ok = $?
    $h = Get-History -Count 1
    if ($h -and $h.Id -ne $global:__StrailLastId -and -not $h.CommandLine.StartsWith(' ')) {
        $global:__StrailLastId = $h.Id
        $ec = if ($ok) { 0 } elseif ($LASTEXITCODE) { $LASTEXITCODE } else { 1 }
        $dur = ($h.EndExecutionTime - $h.StartExecutionTime).TotalSeconds
        $b64 = { param($s) [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($s)) }
        $line = "{0}`tpwsh`t{1}`t{2:F3}`t{3}`t{4}`t{5}" -f `
            [DateTimeOffset]::Now.ToUnixTimeSeconds(), $ec, $dur, $PID, `
            (& $b64 $PWD.Path), (& $b64 $h.CommandLine)
        Add-Content -Path $global:__StrailLog -Value $line -ErrorAction SilentlyContinue
    }
    & $global:__StrailOrigPrompt
}
