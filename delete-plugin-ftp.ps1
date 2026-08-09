# Recursively delete the disabled plugin folder from the WordPress server via FTP
param(
    [string]$RemoteFolder = "events-cms-directory-DISABLED"
)

# Load .env file
Get-Content .env | ForEach-Object {
    if ($_ -match '^\s*([^#][^=]*)\s*=\s*(.*)$') {
        $name = $matches[1].Trim()
        $value = $matches[2].Trim()
        Set-Item -Path "env:$name" -Value $value
    }
}

$ftpHost = $env:FTP_HOST
$ftpUser = $env:FTP_USER
$ftpPassword = $env:FTP_PASSWORD
$cred = New-Object System.Net.NetworkCredential($ftpUser, $ftpPassword)

function Get-FtpListing($path) {
    $req = [System.Net.FtpWebRequest]::Create("ftp://$ftpHost$path")
    $req.Credentials = $cred
    $req.Method = [System.Net.WebRequestMethods+Ftp]::ListDirectoryDetails
    $req.UsePassive = $true
    $resp = $req.GetResponse()
    $reader = New-Object System.IO.StreamReader($resp.GetResponseStream())
    $lines = @()
    while (-not $reader.EndOfStream) { $lines += $reader.ReadLine() }
    $reader.Close()
    $resp.Close()
    return $lines
}

function Remove-FtpFile($path) {
    $req = [System.Net.FtpWebRequest]::Create("ftp://$ftpHost$path")
    $req.Credentials = $cred
    $req.Method = [System.Net.WebRequestMethods+Ftp]::DeleteFile
    $resp = $req.GetResponse()
    $resp.Close()
}

function Remove-FtpDirectory($path) {
    $req = [System.Net.FtpWebRequest]::Create("ftp://$ftpHost$path")
    $req.Credentials = $cred
    $req.Method = [System.Net.WebRequestMethods+Ftp]::RemoveDirectory
    $resp = $req.GetResponse()
    $resp.Close()
}

function Remove-FtpTree($path) {
    Write-Host "Scanning: $path" -ForegroundColor Gray
    $entries = Get-FtpListing $path
    foreach ($line in $entries) {
        if ($line -match '^\s*$') { continue }
        $isDir = $line.TrimStart().StartsWith('d')
        $name = ($line -split '\s+')[-1]
        if ($name -eq '.' -or $name -eq '..' -or [string]::IsNullOrWhiteSpace($name)) { continue }
        $childPath = "$path/$name"
        if ($isDir) {
            Remove-FtpTree $childPath
            Write-Host "  Removing dir:  $childPath" -ForegroundColor Yellow
            Remove-FtpDirectory $childPath
        } else {
            Write-Host "  Removing file: $childPath" -ForegroundColor DarkGray
            Remove-FtpFile $childPath
        }
    }
}

$targetPath = "/wp-content/plugins/$RemoteFolder"

Write-Host "`nDeleting plugin folder from server: $targetPath`n" -ForegroundColor Red

try {
    Remove-FtpTree $targetPath
    Remove-FtpDirectory $targetPath
    Write-Host "`nPlugin folder fully deleted from server." -ForegroundColor Green
} catch {
    Write-Host "`nERROR: $_" -ForegroundColor Red
    exit 1
}
