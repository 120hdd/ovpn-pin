#!/usr/bin/env python3
"""Place the real hold on a machine set aside for it, see who gets out, lift it.

    set RELAY_SPARE_MACHINE=1
    python app/hold-exercise.py --on-a-spare-machine        (elevated)

THIS CUTS THE MACHINE'S INTERNET while it runs - that is what is being
checked - three times, for some seconds each. Run it on a virtual machine or
a CI runner, never on a machine somebody is working on or reaching over the
network. It refuses unless it is told twice that the machine is spare (the
flag and the variable), unless it is elevated, and if a hold of Relay's is
already in place.

hold-test.py checks everything that can be checked without Windows itself:
the plan, the order of placing and lifting, the layout. What it cannot check
is whether Windows takes the filters and what they then do to real
connections. This does, with the very script the app runs elevated
(tun.KILL_PS), and nothing made up for the occasion:

  rehearsal    every filter is handed to Windows in a transaction that is
               then taken back
  the lock     Block-RelayOutbound -Lock -Deep: a program with an allow rule
               of its own in Windows Firewall is held; the program the hold
               lets out gets out, but not to port 53; loopback works; then
               Unblock-RelayOutbound, and everything is as it was
  kill switch  the same with the kill switch's plan
  by hand      placed again, then lifted with the README's own lines

What it still does not cover: the hold surviving a restart, and traffic
through Relay's adapter (there is no adapter here).

Whatever happens in between, the last thing it does is lift: through
Unblock-RelayOutbound, then by deleting the filters key by key, then
through Unblock-RelayOutbound once more for the firewall's part. It is
given no time limit of its own, since one that killed it would stop it short
of that; if the machine is switched off under it, lift by hand with the
README's lines.
"""
import os
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hold                                                  # noqa: E402
import tun                                                   # noqa: E402

FLAG = '--on-a-spare-machine'
VARIABLE = 'RELAY_SPARE_MACHINE'

# Put after tun.KILL_PS. Not a str.format template: the three @WORDS@ are
# replaced by script().
BODY = r'''
$ErrorActionPreference = 'Continue'
$curl = @CURL@
$lockPlan = @LOCKPLAN@
$killPlan = @KILLPLAN@
$bad = 0

function Note([string] $what, [bool] $ok, [string] $about) {
    if ($ok) { $line = 'ok   ' + $what } else { $line = 'FAIL ' + $what; $script:bad++ }
    if ($about) { $line += '  (' + $about + ')' }
    Write-Host $line
}

function Reach([string] $ip, [int] $port) {
    # From this PowerShell: a program the hold does not let out.
    $c = New-Object System.Net.Sockets.TcpClient
    try {
        $t = $c.ConnectAsync($ip, $port)
        if (-not $t.Wait(4000)) { return $false }
        return [bool]$c.Connected
    } catch { return $false } finally { $c.Close() }
}

function Fetch([string] $url) {
    # From curl.exe: the program the hold lets out. 0 is an answer; 7 is
    # "could not connect".
    & $curl -k -s -o NUL --ssl-no-revoke --connect-timeout 5 -m 8 $url 2>$null | Out-Null
    return [int]$LASTEXITCODE
}

function Loopback {
    $l = New-Object System.Net.Sockets.TcpListener ([System.Net.IPAddress]::Loopback, 0)
    try {
        $l.Start()
        return (Reach '127.0.0.1' ([int]$l.LocalEndpoint.Port))
    } catch { return $false } finally { $l.Stop() }
}

function Profiles {
    return ((Get-NetFirewallProfile -PolicyStore PersistentStore | Sort-Object Name | ForEach-Object { [string]$_.Name + '=' + [string]$_.DefaultOutboundAction }) -join ' ')
}

function Held([string] $label, [string] $probe) {
    Note ($label + ': Windows has the filters') ((Test-RelayDeepHold) -eq $true) ''
    Note ($label + ': a program with a firewall rule of its own is held') (-not (Reach $probe 443)) ''
    Note ($label + ': and so is its lookup') (-not (Reach $probe 53)) ''
    $got = Fetch ('https://' + $probe + '/')
    Note ($label + ': the program the hold lets out gets out') ($got -eq 0) ('curl exit ' + $got)
    $got = Fetch ('http://' + $probe + ':53/')
    Note ($label + ': but not to port 53') ($got -eq 7) ('curl exit ' + $got)
    Note ($label + ': this PC still talks to itself') (Loopback) ''
}

function Round([string] $label, [bool] $asLock, [string] $plan, [string] $probe, [string] $before) {
    if ($asLock) { $said = Block-RelayOutbound -Programs @($curl) -Lock -Deep $plan }
    else { $said = Block-RelayOutbound -Programs @($curl) -Deep $plan }
    Note ($label + ': placed, with nothing to say') (-not $said) ([string]$said)
    $k = Get-ItemProperty -LiteralPath $RelayKillKey -ErrorAction SilentlyContinue
    Note ($label + ': its keys say what it is') (((Get-RelayHoldMark) -eq '1') -and (([string]$k.Lock -eq '1') -eq $asLock)) (Get-RelayHoldMark)
    Held $label $probe
    $left = Unblock-RelayOutbound
    Note ($label + ': lifted') (-not $left) ([string]$left)
    Note ($label + ': the keys are gone') ((-not (Test-Path -LiteralPath $RelayKillKey)) -and -not (Get-RelayHoldMark)) ''
    Note ($label + ': Windows has no filter of ours') ((Test-RelayDeepHold) -eq $false) ''
    Note ($label + ': the internet is back') (Reach $probe 443) ''
    $now = Profiles
    Note ($label + ': the firewall is as it was') ($now -eq $before) ($now + ' / was ' + $before)
}

$manual = {
@MANUAL@
}

if ((Test-Path -LiteralPath $RelayKillKey) -or (Get-RelayHoldMark)) {
    Write-Host 'A hold of Relay is already in place here. This is not a spare machine; nothing was done.'
    exit 3
}
if (-not (Test-Path -LiteralPath $curl)) {
    Write-Host ('No ' + $curl + ' to play the program that is let out; nothing was done.')
    exit 3
}
$probe = $null
foreach ($ip in '1.1.1.1', '8.8.8.8', '9.9.9.9') {
    if ((Reach $ip 443) -and (Reach $ip 53)) { $probe = $ip; break }
}
if (-not $probe) {
    Write-Host 'This machine reaches nothing to begin with, so nothing could be told from holding it; nothing was done.'
    exit 3
}
Write-Host ('Probing ' + $probe + '. Firewall before: ' + (Profiles))
$before = Profiles

try {
    # This PowerShell gets an allow rule of its own: the kind of program
    # Windows Firewall's default cannot stop, and the reason for the filters.
    New-NetFirewallRule -DisplayName 'Relay exercise' -Group 'Relay exercise' -Direction Outbound -Action Allow -Program ((Get-Process -Id $PID).Path) -ErrorAction SilentlyContinue | Out-Null

    try {
        Use-RelayHold
        $n = [RelayHold.Hold]::Rehearse($lockPlan, $RelayHoldKeyPattern, $RelayHoldKeyCount, $RelayHoldName)
        Note 'rehearsal: Windows takes every filter' ($n -gt 0) ([string]$n + ' filters')
    } catch {
        Note 'rehearsal: Windows takes every filter' $false (Get-RelayHoldWhy $_)
    }
    Note 'rehearsal: and nothing is left of it' (((Test-RelayDeepHold) -eq $false) -and (Reach $probe 443)) ''

    Round 'the lock' $true $lockPlan $probe $before
    Round 'kill switch' $false $killPlan $probe $before

    # Lifted by the README's lines, as on a machine Relay is gone from.
    $said = Block-RelayOutbound -Programs @($curl) -Deep $killPlan
    Note 'by hand: placed' (-not $said) ([string]$said)
    Note 'by hand: held before' (-not (Reach $probe 443)) ''
    try { $told = [string](& $manual) } catch { $told = [string]$_ }
    Note 'by hand: the README''s lines remove the filters' ($told -match '^Removed [1-9]') $told
    Note 'by hand: Windows has no filter of ours, and no word of them is left' (((Test-RelayDeepHold) -eq $false) -and -not (Get-RelayHoldMark)) ''
    # Windows Firewall's own hold is still there, and this PowerShell has a
    # rule of its own: it is out again, which is the whole difference.
    Note 'by hand: the program with a rule of its own is out again' (Reach $probe 443) ''
    $left = Unblock-RelayOutbound
    Note 'by hand: and the rest lifts as usual' ((-not $left) -and -not (Test-Path -LiteralPath $RelayKillKey)) ([string]$left)
} finally {
    # Whatever went wrong above, this machine is let go of.
    $left = Unblock-RelayOutbound
    try { $told = [string](& $manual) } catch { $told = [string]$_ }
    # If the filters would not go the first time, the lifting stopped before
    # it put the firewall back. With them removed by hand it does that now,
    # from what the key saved. The key is never deleted here: if even this
    # leaves something held, what it saved is the only record of how the
    # firewall was, and the line below says so as a failure.
    $again = Unblock-RelayOutbound
    Remove-NetFirewallRule -Group 'Relay exercise' -ErrorAction SilentlyContinue
    Note 'at the end: nothing of ours is left' (((Test-RelayDeepHold) -eq $false) -and (-not (Test-Path -LiteralPath $RelayKillKey)) -and -not (Get-RelayHoldMark)) ([string]$left + ' ' + $told + ' ' + [string]$again)
    Note 'at the end: the internet works' (Reach $probe 443) ''
    Note 'at the end: the firewall is as it was' ((Profiles) -eq $before) (Profiles)
}
if ($bad) { Write-Host ([string]$bad + ' failed.'); exit 1 }
Write-Host 'All of it held and all of it lifted.'
exit 0
'''


def script(curl):
    """The whole elevated script: tun.KILL_PS, then BODY filled in."""
    return tun.KILL_PS + BODY \
        .replace('@CURL@', tun._ps_string(curl)) \
        .replace('@LOCKPLAN@', tun._ps_string(tun.deep_plan([curl], lock=True))) \
        .replace('@KILLPLAN@', tun._ps_string(tun.deep_plan([curl]))) \
        .replace('@MANUAL@', hold.MANUAL_LIFT)


def main(argv):
    if FLAG not in argv or os.environ.get(VARIABLE) != '1':
        print(__doc__)
        print(f'Not run: it takes both {FLAG} and {VARIABLE}=1.')
        return 2
    if not tun.is_admin():
        print('Not run: it needs an elevated prompt (Run as administrator).')
        return 2
    curl = os.path.join(os.environ.get('SystemRoot', r'C:\Windows'),
                        'System32', 'curl.exe')
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, 'hold-exercise.ps1')
        with open(path, 'wb') as f:
            f.write(script(curl).encode('utf-8-sig'))
        done = subprocess.run(
            ['powershell', '-NoProfile', '-NonInteractive',
             '-ExecutionPolicy', 'Bypass', '-File', path])
    return done.returncode


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
