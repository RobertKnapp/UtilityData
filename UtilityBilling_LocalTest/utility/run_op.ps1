param(
    [Parameter(Mandatory = $true, Position = 0)]
    [string]$Executable,
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$Arguments
)

$ErrorActionPreference = 'Stop'

$projectRoot = Split-Path -Parent $PSScriptRoot
$envOp = Join-Path $projectRoot '.env.op'
$tokenFile = Join-Path $env:LOCALAPPDATA 'UtilityBilling_LocalTest\op_sa_token.dpapi'

$opCmd = Get-Command op -ErrorAction SilentlyContinue
if ($opCmd) {
    $opExe = $opCmd.Source
} else {
    $opExe = 'C:\Users\Robert\AppData\Local\Microsoft\WinGet\Packages\AgileBits.1Password.CLI_Microsoft.Winget.Source_8wekyb3d8bbwe\op.exe'
}

$loadedToken = $false
$prevToken = $env:OP_SERVICE_ACCOUNT_TOKEN

try {
    if (-not $env:OP_SERVICE_ACCOUNT_TOKEN -and (Test-Path $tokenFile)) {
        $encrypted = (Get-Content -Path $tokenFile -Raw).Trim()
        if ($encrypted) {
            $secure = ConvertTo-SecureString -String $encrypted
            $bstr = [System.Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
            try {
                $env:OP_SERVICE_ACCOUNT_TOKEN = [System.Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr)
                $loadedToken = $true
            } finally {
                [System.Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
            }
        }
    }

    & $opExe run --env-file=$envOp -- $Executable @Arguments
    exit $LASTEXITCODE
} finally {
    if ($loadedToken) {
        if ($null -eq $prevToken) {
            Remove-Item Env:OP_SERVICE_ACCOUNT_TOKEN -ErrorAction SilentlyContinue
        } else {
            $env:OP_SERVICE_ACCOUNT_TOKEN = $prevToken
        }
    }
}
