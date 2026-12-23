#Requires -Version 7.4
<#
Decision engine for the offline Windows Server provisioning lab.

The Python adapter (lab.py) starts this script with a fixed argument list, sends one request and the current
lab state as plain "key value" lines on standard input, and reads one result in the same form from standard
output. The engine owns every decision: preflight, the setting diff, phase transitions, validation and
rollback. It reads no file, registry, service, network or environment value, imports no module and runs no
command. Any protocol error ends the script with a nonzero exit, which the adapter treats as a worker failure.

Settings are invented: "feature" models a lab role, "cache" uses invented units and "startup" models a service
policy. "restart" is a simulated boot marker only.
#>
Set-StrictMode -Version 3.0
$ErrorActionPreference = 'Stop'

$SettingKeys = [string[]]@('feature', 'cache', 'startup')
$Initial = @{ feature = 'off'; cache = '1'; startup = 'manual' }
$Targets = @{
    edge = @{ feature = 'on'; cache = '2'; startup = 'manual' }
    hub  = @{ feature = 'on'; cache = '4'; startup = 'auto' }
}
$Capacities = @{ ready = '8'; blocked = '1' }
$MinimumRevision = @{ BASE = 0; PENDING = 1; BOOTED = 2; ACTIVE = 3 }
$RevisionLimit = 999
$MaxInput = 1024

function Stop-Protocol {
    # A malformed request is a worker failure, never a decision.
    exit 4
}

function Read-Line {
    if ($script:Position -ge $script:Lines.Count) { Stop-Protocol }
    $line = $script:Lines[$script:Position]
    $script:Position++
    return $line
}

function Read-Field([string]$Name) {
    $parts = (Read-Line).Split([char[]]@([char]' '), 2)
    if ($parts.Count -ne 2 -or $parts[0] -cne $Name -or $parts[1].Length -eq 0) { Stop-Protocol }
    return $parts[1]
}

function Test-Member([string]$Value, [string[]]$Allowed) {
    foreach ($item in $Allowed) { if ($Value -ceq $item) { return $true } }
    return $false
}

function Test-Revision([string]$Text) {
    return $Text -cmatch '^(0|[1-9][0-9]{0,2})$'
}

function Test-SameSettings($Left, $Right) {
    foreach ($key in $SettingKeys) { if ($Left[$key] -cne $Right[$key]) { return $false } }
    return $true
}

function Get-Changes($From, $To) {
    # Keys whose value differs, always in the order feature, cache, startup.
    $changes = [System.Collections.Generic.List[string]]::new()
    foreach ($key in $SettingKeys) { if ($From[$key] -cne $To[$key]) { $changes.Add($key) } }
    return , $changes.ToArray()
}

function Copy-Settings($Source) {
    return @{ feature = [string]$Source['feature']; cache = [string]$Source['cache']; startup = [string]$Source['startup'] }
}

function Read-Settings([string]$Prefix) {
    $settings = @{
        feature = Read-Field ($Prefix + 'feature')
        cache   = Read-Field ($Prefix + 'cache')
        startup = Read-Field ($Prefix + 'startup')
    }
    return $settings
}

function Test-State($State) {
    # Defense in depth: the adapter validates the stored state first. Anything unreachable is CORRUPT here too.
    if (-not (Test-Revision $State.revision)) { return $false }
    if (-not (Test-Member $State.phase @('BASE', 'PENDING', 'BOOTED', 'ACTIVE'))) { return $false }
    if (-not (Test-Member $State.capacity @('1', '8'))) { return $false }
    # One extra mutation cannot complete an apply and rollback cycle.
    $extra = [int]$State.revision - $MinimumRevision[$State.phase]
    if ($extra -lt 0 -or $extra -eq 1) { return $false }
    if ($State.phase -ceq 'BASE') {
        if ($State.profile -cne 'none' -or $null -ne $State.before) { return $false }
        if ($State.capacity -ceq '1' -and $State.revision -cne '0') { return $false }
        return (Test-SameSettings $State.settings $Initial)
    }
    if (-not (Test-Member $State.profile @('edge', 'hub'))) { return $false }
    if ($null -eq $State.before) { return $false }
    if (-not (Test-SameSettings $State.before $Initial)) { return $false }
    if (-not (Test-SameSettings $State.settings $Targets[$State.profile])) { return $false }
    if ([int]$State.capacity -lt [int]$Targets[$State.profile].cache) { return $false }
    return $true
}

function Send-Lines([string[]]$Lines) {
    $text = [string]::Join("`n", $Lines) + "`n"
    [Console]::Out.Write($text)
    [Console]::Out.Flush()
    exit 0
}

function Send-Failure([string]$Status) {
    Send-Lines @('lab-result 1', ('status ' + $Status), 'end')
}

function Format-Changes([string[]]$Changes) {
    if ($Changes.Count -eq 0) { return '-' }
    return [string]::Join(',', $Changes)
}

function Send-View([string]$Status, [string[]]$Changes, $State) {
    # A read-only answer, or a matching request that needs no change.
    Send-Lines @('lab-result 1', ('status ' + $Status), ('changes ' + (Format-Changes $Changes)),
        ('phase ' + $State.phase), ('profile ' + $State.profile), ('revision ' + $State.revision), 'write no', 'end')
}

function Send-Commit([string]$Status, [string[]]$Changes, $NewState) {
    # A mutation: the adapter writes the new state, then reports it.
    $lines = [System.Collections.Generic.List[string]]::new()
    foreach ($line in @('lab-result 1', ('status ' + $Status), ('changes ' + (Format-Changes $Changes)),
            ('phase ' + $NewState.phase), ('profile ' + $NewState.profile), ('revision ' + $NewState.revision),
            'write yes', ('capacity ' + $NewState.capacity), ('feature ' + $NewState.settings.feature),
            ('cache ' + $NewState.settings.cache), ('startup ' + $NewState.settings.startup))) {
        $lines.Add($line)
    }
    if ($null -eq $NewState.before) {
        $lines.Add('before absent')
    }
    else {
        $lines.Add('before present')
        $lines.Add('before_feature ' + $NewState.before.feature)
        $lines.Add('before_cache ' + $NewState.before.cache)
        $lines.Add('before_startup ' + $NewState.before.startup)
    }
    $lines.Add('end')
    Send-Lines $lines.ToArray()
}

function New-Revision($State) {
    # Every mutation after init moves the revision by exactly one; 999 is the last value.
    $current = [int]$State.revision
    if ($current -ge $RevisionLimit) { Send-Failure 'LIMIT' }
    return [string]($current + 1)
}

# ---- Read the request ----
$raw = [Console]::In.ReadToEnd()
if ($raw.Length -eq 0 -or $raw.Length -gt $MaxInput -or $raw[$raw.Length - 1] -cne [char]10) { Stop-Protocol }
$script:Lines = $raw.Substring(0, $raw.Length - 1).Split([char[]]@([char]10))
$script:Position = 0
if ((Read-Line) -cne 'lab-worker 1') { Stop-Protocol }
$verb = Read-Field 'verb'
$argument = Read-Field 'arg'
$revisionText = Read-Field 'revision'
$stateFlag = Read-Field 'state'
if (-not (Test-Member $verb @('init', 'plan', 'apply', 'restart', 'resume', 'validate', 'rollback'))) { Stop-Protocol }

$state = $null
if ($stateFlag -ceq 'present') {
    $state = @{
        revision = Read-Field 'state_revision'
        phase    = Read-Field 'phase'
        profile  = Read-Field 'profile'
        capacity = Read-Field 'capacity'
        settings = $null
        before   = $null
    }
    $state.settings = Read-Settings ''
    $beforeFlag = Read-Field 'before'
    if ($beforeFlag -ceq 'present') { $state.before = Read-Settings 'before_' }
    elseif ($beforeFlag -cne 'absent') { Stop-Protocol }
}
elseif ($stateFlag -cne 'absent') { Stop-Protocol }
if ((Read-Line) -cne 'end' -or $script:Position -ne $script:Lines.Count) { Stop-Protocol }

# ---- Decide ----
if ($verb -ceq 'init') {
    if (-not (Test-Member $argument @('ready', 'blocked')) -or $revisionText -cne '-') { Stop-Protocol }
    if ($null -ne $state) {
        if (-not (Test-State $state)) { Send-Failure 'CORRUPT' }
        Send-Failure 'CONFLICT'
    }
    $new = @{ revision = '0'; phase = 'BASE'; profile = 'none'; capacity = $Capacities[$argument];
        settings = (Copy-Settings $Initial); before = $null }
    Send-Commit 'INITIALIZED' ([string[]]@()) $new
}

if (-not (Test-Revision $revisionText)) { Stop-Protocol }
if ($null -eq $state) { Send-Failure 'MISSING' }
if (-not (Test-State $state)) { Send-Failure 'CORRUPT' }
if ($revisionText -cne $state.revision) { Send-Failure 'CONFLICT' }

if ($verb -ceq 'plan' -or $verb -ceq 'apply') {
    if (-not (Test-Member $argument @('edge', 'hub'))) { Stop-Protocol }
    if ($state.phase -cne 'BASE') {
        if ($state.profile -cne $argument) { Send-Failure 'CONFLICT' }
        if ($state.phase -ceq 'PENDING') { Send-View 'PENDING' ([string[]]@()) $state }
        if ($state.phase -ceq 'BOOTED') { Send-View 'BOOTED' ([string[]]@()) $state }
        Send-View 'UNCHANGED' ([string[]]@()) $state
    }
    $target = $Targets[$argument]
    if ([int]$state.capacity -lt [int]$target.cache) { Send-Failure 'BLOCKED' }
    $changes = Get-Changes $state.settings $target
    if ($verb -ceq 'plan') { Send-View 'PLANNED' $changes $state }
    $new = @{ revision = (New-Revision $state); phase = 'PENDING'; profile = $argument; capacity = $state.capacity;
        settings = (Copy-Settings $target); before = (Copy-Settings $state.settings) }
    Send-Commit 'PENDING' $changes $new
}

if ($argument -cne '-') { Stop-Protocol }

if ($verb -ceq 'restart') {
    if ($state.phase -cne 'PENDING') { Send-Failure 'BLOCKED' }
    $new = @{ revision = (New-Revision $state); phase = 'BOOTED'; profile = $state.profile; capacity = $state.capacity;
        settings = (Copy-Settings $state.settings); before = (Copy-Settings $state.before) }
    Send-Commit 'BOOTED' ([string[]]@()) $new
}

if ($verb -ceq 'resume') {
    if ($state.phase -cne 'BOOTED') { Send-Failure 'BLOCKED' }
    if (-not (Test-SameSettings $state.settings $Targets[$state.profile])) { Send-Failure 'CORRUPT' }
    $new = @{ revision = (New-Revision $state); phase = 'ACTIVE'; profile = $state.profile; capacity = $state.capacity;
        settings = (Copy-Settings $state.settings); before = (Copy-Settings $state.before) }
    Send-Commit 'APPLIED' ([string[]]@()) $new
}

if ($verb -ceq 'validate') {
    if ($state.phase -cne 'ACTIVE') { Send-Failure 'BLOCKED' }
    if (-not (Test-SameSettings $state.settings $Targets[$state.profile])) { Send-Failure 'CORRUPT' }
    Send-View 'VERIFIED' ([string[]]@()) $state
}

if ($verb -ceq 'rollback') {
    if ($state.phase -ceq 'BASE') { Send-Failure 'BLOCKED' }
    $changes = Get-Changes $state.settings $state.before
    $new = @{ revision = (New-Revision $state); phase = 'BASE'; profile = 'none'; capacity = $state.capacity;
        settings = (Copy-Settings $state.before); before = $null }
    Send-Commit 'ROLLED_BACK' $changes $new
}

Stop-Protocol
