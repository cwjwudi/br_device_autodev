@echo off
setlocal
set "REPO_ROOT=%~dp0"
if "%REPO_ROOT:~-1%"=="\" set "REPO_ROOT=%REPO_ROOT:~0,-1%"
set "PLC_CLI_TARGET_DIR=%REPO_ROOT%"

powershell.exe -NoProfile -ExecutionPolicy Bypass -Command ^
  "$ErrorActionPreference = 'Stop';" ^
  "$target = $env:PLC_CLI_TARGET_DIR.TrimEnd('\');" ^
  "$normTarget = $target.ToLowerInvariant();" ^
  "$key = [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey('Environment', $true);" ^
  "if (-not $key) { throw 'Failed to open HKCU\Environment' };" ^
  "try {" ^
  "  $raw = $key.GetValue('Path', $null, [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames);" ^
  "  $kind = if ($null -ne $raw) { $key.GetValueKind('Path') } else { [Microsoft.Win32.RegistryValueKind]::ExpandString };" ^
  "  $entries = @();" ^
  "  if ($raw) { $entries = @($raw -split ';' | Where-Object { $_.Trim() -ne '' }) };" ^
  "  $exists = $false;" ^
  "  foreach ($e in $entries) { if ($e.Trim().TrimEnd('\').ToLowerInvariant() -eq $normTarget) { $exists = $true; break } };" ^
  "  if ($exists) { Write-Output ('[plc-cli] Already in user PATH: ' + $target); exit 0 };" ^
  "  $newPath = (@($entries) + $target) -join ';';" ^
  "  $key.SetValue('Path', $newPath, $kind);" ^
  "} finally { $key.Close() };" ^
  "$q = [char]34;" ^
  "$sig = '[DllImport(' + $q + 'user32.dll' + $q + ', SetLastError=true, CharSet=CharSet.Auto)] public static extern IntPtr SendMessageTimeout(IntPtr hWnd, uint Msg, UIntPtr wParam, string lParam, uint fuFlags, uint uTimeout, out UIntPtr lpdwResult);';" ^
  "$win32 = Add-Type -MemberDefinition $sig -Name 'PlcCliEnvNotify' -Namespace 'Win32' -PassThru;" ^
  "$res = [UIntPtr]::Zero;" ^
  "[void]$win32::SendMessageTimeout([IntPtr]0xffff, 0x001a, [UIntPtr]::Zero, 'Environment', 2, 5000, [ref]$res);" ^
  "Write-Output ('[plc-cli] Added to user PATH: ' + $target);" ^
  "Write-Output '[plc-cli] Open a new terminal to run plc-cli from any directory.'"

set "RC=%ERRORLEVEL%"
endlocal & exit /b %RC%
