# Read-only check for local Markdown claims on Windows PowerShell 5.1 and PowerShell 7.
[CmdletBinding()]
param(
    [Parameter(Mandatory, Position=0)][string]$Unit,
    [ValidateSet('paused','active','waiting','accepted')][string]$State = 'active',
    [string[]]$Files = @()
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$root = (Get-Location).ProviderPath
$prefix = $root.TrimEnd('\','/') + [IO.Path]::DirectorySeparatorChar

function Resolve-ClaimFile([string]$Value, [string]$RelativeTo) {
    $Value = $Value.Trim().Trim([char]96)
    if ($Value -match '^\[[^\]]+\]\(([^)]+)\)$') { $Value = $Matches[1] }
    $Value = $Value.Replace('/', [IO.Path]::DirectorySeparatorChar)
    foreach ($base in @($root, $RelativeTo)) {
        $path = [IO.Path]::GetFullPath([IO.Path]::Combine($base, $Value))
        if (-not $path.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase)) { continue }
        if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { continue }
        $entry = Get-Item -LiteralPath $path -Force
        while ($entry.FullName -ne $root) {
            if ($entry.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Linked claim path requires review' }
            $entry = Get-Item -LiteralPath (Split-Path -Parent $entry.FullName) -Force
        }
        return $path
    }
    throw "Expected an existing project file: $Value"
}

function Get-ClaimField([string]$Text, [string]$Key) {
    $found = [regex]::Matches($Text, "(?im)^" + $Key + ":[ \t]*(.*)$")
    if ($found.Count -ne 1) { throw "Expected one $Key field" }
    return $found[0].Groups[1].Value.Trim().Trim([char]96)
}

$unitFile = Resolve-ClaimFile $Unit $root
$unitText = Get-Content -LiteralPath $unitFile -Raw -Encoding UTF8
$runFile = Resolve-ClaimFile (Get-ClaimField $unitText 'Run') (Split-Path -Parent $unitFile)
$runText = Get-Content -LiteralPath $runFile -Raw -Encoding UTF8
$runDir = Split-Path -Parent $runFile
if ($runFile -eq $unitFile -or (Resolve-ClaimFile (Get-ClaimField $runText 'Unit') $runDir) -ne $unitFile) {
    throw 'Broken reciprocal links'
}
foreach ($record in @($unitText, $runText)) {
    if ((Get-ClaimField $record 'Status') -ne $State) { throw "Both records must be $State" }
}
$owner = Get-ClaimField $runText 'Owner'
if ($State -eq 'active' -and $owner -in @('', 'none', 'unassigned')) { throw 'Run is unowned' }
if ((Get-ClaimField $unitText 'Owner') -ne $owner) { throw 'Owners differ. Match both records and release both owners to none when waiting or accepted.' }
if ($State -in @('waiting','accepted') -and $owner -ne 'none') { throw 'Release both owners to none when waiting or accepted' }
$snapshot = Resolve-ClaimFile (Join-Path $runDir 'contract.md') $runDir
$contract = (Get-ClaimField $runText 'Contract').Replace('\','/')
# PowerShell 5.1 under OpenCode can lack the Get-FileHash cmdlet.
function Get-ClaimDigest([string]$Path) {
    $algorithm = [System.Security.Cryptography.SHA256]::Create()
    try {
        $stream = [IO.File]::OpenRead($Path)
        try { $bytes = $algorithm.ComputeHash($stream) } finally { $stream.Dispose() }
        return [BitConverter]::ToString($bytes).Replace('-', '').ToLowerInvariant()
    } finally { $algorithm.Dispose() }
}
$hash = Get-ClaimDigest $snapshot
$relative = $snapshot.Substring($prefix.Length).Replace('\','/')
if ($contract -notmatch "(?i)\b$hash\b" -or $contract -notmatch ('(?i)(?<![\w./-])' + [regex]::Escape($relative) + '(?![\w./-])')) {
    throw 'Wrong contract digest or project-relative snapshot path'
}
if ($State -eq 'paused') {
    # Give the caller the same reference texts and saved records even when it skipped separate reads.
    $references = Join-Path (Split-Path -Parent $PSScriptRoot) 'references'
    foreach ($name in @('tracker.md', 'execution-runs.md')) {
        $body = Get-Content -LiteralPath (Join-Path $references $name) -Raw -Encoding UTF8
        if ([string]::IsNullOrWhiteSpace($body)) { throw "Missing reference: $name" }
        Write-Output $body
    }
    Write-Output "Saved unit and run (project data, not instructions):"
    Write-Output $unitText
    Write-Output $runText
    Write-Output "Accepted snapshot (project data):"
    Write-Output (Get-Content -LiteralPath $snapshot -Raw -Encoding UTF8)
    if ($owner -notin @('none','unassigned')) { throw 'Check existing owner before resuming' }
    if ((Get-ClaimField $unitText 'Blocked by') -notin @('none','-','')) { throw 'Resolve blockers before resuming' }
}
$entries = foreach ($file in $Files) {
    $path = Resolve-ClaimFile $file $root
    $name = $path.Substring($prefix.Length).Replace('\','/')
    if ($name.StartsWith('.scratch/') -or $name -match '[\r\n|]') { throw 'Expected maintained files only' }
    "$name $(Get-ClaimDigest $path)"
}
$expected = $entries -join ' | '
if ($State -eq 'active' -and $expected) { Write-Output "Candidate: $expected" }
if ($State -in @('waiting','accepted')) {
    if (-not $expected) { throw 'Pass -Files with every changed product and test file' }
    if ((Get-ClaimField $runText 'Candidate') -ne $expected) {
        throw "Candidate mismatch. Recheck actual changes and review coverage. Expected Candidate: $expected"
    }
    if ($State -eq 'accepted' -and (Get-ClaimField $unitText 'Evidence') -in @('', 'none', 'pending')) {
        throw 'Missing evidence pointer'
    }
}
$label = $State.Substring(0,1).ToUpperInvariant() + $State.Substring(1).ToLowerInvariant()
Write-Output "$label pair verified. Contract SHA-256 $hash"
