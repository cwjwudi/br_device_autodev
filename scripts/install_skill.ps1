param(
    [Parameter(Mandatory = $true)]
    [string]$ProjectDir,

    [string[]]$Targets = @("all"),

    [switch]$Force,

    [switch]$DryRun,

    [switch]$Json
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
$CliCmd = Join-Path $RepoRoot "plc-cli.cmd"

if (-not (Test-Path -LiteralPath $CliCmd)) {
    throw "plc-cli.cmd not found at $CliCmd"
}

$ArgsList = @("install-skill", "--project-dir", $ProjectDir, "--targets")
$ArgsList += $Targets
if ($Force) { $ArgsList += "--force" }
if ($DryRun) { $ArgsList += "--dry-run" }
if ($Json) { $ArgsList += "--json" }

& $CliCmd @ArgsList
exit $LASTEXITCODE
