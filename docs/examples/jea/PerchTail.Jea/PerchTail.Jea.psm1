# PerchTail read-only JEA role: the only commands a PerchTail WinRM
# source can run on this host when it connects to the PerchTail JEA endpoint.
#
# Every function:
# - accepts only paths under the roots listed in
#   %ProgramData%\PerchTail\jea-roots.txt (one folder per line);
# - refuses a path that goes through a junction or symbolic link below a
#   root, without following it;
# - checks, on the handle of each file it opens to read, that the file is
#   the path asked for (GetFinalPathNameByHandle), so a junction or link put
#   in place after that check is refused too;
# - only reads, opening files with FileShare.ReadWrite|Delete so a log a
#   service is still writing can be read;
# - returns text (base64 where it carries bytes), never live objects.
#
# The session runs in NoLanguage mode: the caller can run these functions
# with parameters and nothing else. They run as the connecting account, so
# its file permissions still apply.

Set-StrictMode -Version 3.0

$script:RootsFile = Join-Path $env:ProgramData 'PerchTail\jea-roots.txt'
$script:MaxBlock = 4MB
$script:MaxRange = 1MB
$script:MaxHead = 4KB

# Where a file opened really is, asked of its handle: Is(handle, root, path)
# is true only when the handle's final path is `path` below the final path
# of `root`, compared ignoring case. The module's code runs in FullLanguage
# even though the session is NoLanguage, so it may define this type; the
# caller can't. PerchTail's WinRS connector uses the same type.
if (-not ('PerchTail.FinalPath' -as [type])) {
    Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
using System.Text;
using Microsoft.Win32.SafeHandles;
namespace PerchTail {
public static class FinalPath {
[DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
static extern uint GetFinalPathNameByHandleW(
SafeFileHandle file, StringBuilder path, uint size, uint flags);
[DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
static extern SafeFileHandle CreateFileW(
string name, uint access, uint share, IntPtr security, uint disposition, uint flags,
IntPtr template);
static string Of(SafeFileHandle file) {
StringBuilder path = new StringBuilder(32768);
uint n = GetFinalPathNameByHandleW(file, path, 32768, 0);
if (n == 0 || n >= 32768) return null;
string p = path.ToString();
if (p.StartsWith(@"\\?\UNC\", StringComparison.Ordinal)) return @"\\" + p.Substring(8);
if (p.StartsWith(@"\\?\", StringComparison.Ordinal)) return p.Substring(4);
return p;
}
public static bool Is(SafeFileHandle file, string root, string path) {
string top = root.TrimEnd('\\');
if (!path.StartsWith(top + "\\", StringComparison.OrdinalIgnoreCase)) return false;
using (SafeFileHandle folder = CreateFileW(
root, 0x80, 7, IntPtr.Zero, 3, 0x02000000, IntPtr.Zero)) {
if (folder.IsInvalid) return false;
string real = Of(file);
string realTop = Of(folder);
if (real == null || realTop == null) return false;
return string.Equals(
real, realTop.TrimEnd('\\') + path.Substring(top.Length),
StringComparison.OrdinalIgnoreCase);
}
}
}
}
'@
}

function Get-PerchTailAllowedRoots {
    if (-not (Test-Path -LiteralPath $script:RootsFile)) { return @() }
    Get-Content -LiteralPath $script:RootsFile |
        ForEach-Object { $_.Trim() } |
        Where-Object { $_ -and -not $_.StartsWith('#') } |
        ForEach-Object { [IO.Path]::GetFullPath($_).TrimEnd('\') }
}

# The full path, if it's under an allowed root and nothing between the root
# and it is a junction or symbolic link; otherwise a terminating error that
# PerchTail reads as "outside the base path".
function Resolve-PerchTailPath([string] $Path) {
    # Every refusal here must stop the call, whatever -ErrorAction the caller
    # passed to the public function (a common parameter JEA doesn't filter).
    $ErrorActionPreference = 'Stop'
    if ([string]::IsNullOrWhiteSpace($Path)) { throw 'PERCHTAIL_OUTSIDE_BASE' }
    # A colon past the drive letter would be an alternate data stream.
    if (($Path.Length -gt 2 -and $Path.IndexOf(':', 2) -ge 0) -or $Path.StartsWith('\\?\')) {
        throw 'PERCHTAIL_OUTSIDE_BASE'
    }
    try { $full = [IO.Path]::GetFullPath($Path).TrimEnd('\') } catch { throw 'PERCHTAIL_OUTSIDE_BASE' }
    if ($full.Length -eq 2 -and $full[1] -eq ':') { $full += '\' }

    foreach ($root in Get-PerchTailAllowedRoots) {
        $rootKey = if ($root.Length -eq 2) { "$root\" } else { $root }
        $inside = [string]::Equals($full, $rootKey, [StringComparison]::OrdinalIgnoreCase) -or
            $full.StartsWith($root + '\', [StringComparison]::OrdinalIgnoreCase)
        if (-not $inside) { continue }
        # Each component below the root: its own attributes, not its target's
        # (GetAttributes doesn't follow links, so a broken one is caught too).
        # Only the last component may not exist -- that's "not found" later.
        $parts = $full.Substring($root.Length).Split('\', [StringSplitOptions]::RemoveEmptyEntries)
        $current = $root
        for ($i = 0; $i -lt $parts.Length; $i++) {
            $current = "$current\$($parts[$i])"
            try {
                $attributes = [IO.File]::GetAttributes($current)
            }
            catch [IO.FileNotFoundException], [IO.DirectoryNotFoundException] {
                if ($i -lt $parts.Length - 1) { throw 'PERCHTAIL_OUTSIDE_BASE' }
                break
            }
            catch {
                throw 'PERCHTAIL_OUTSIDE_BASE'
            }
            if ($attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'PERCHTAIL_OUTSIDE_BASE' }
        }
        return $full
    }
    throw 'PERCHTAIL_OUTSIDE_BASE'
}

# The file, opened to read, once its handle says it is the path that
# Resolve-PerchTailPath checked under one of the roots. [IO.File]::Open
# follows junctions and links, so one put in place after that check would
# otherwise be read; PerchTail reads PERCHTAIL_LINK_TARGET as a link to
# something it may not show.
function Open-PerchTailFile([string] $Full) {
    if ([IO.Directory]::Exists($Full)) { throw 'PERCHTAIL_IS_A_DIRECTORY' }
    if (-not [IO.File]::Exists($Full)) { throw 'PERCHTAIL_NOT_FOUND' }
    $share = [IO.FileShare]::ReadWrite -bor [IO.FileShare]::Delete
    # A file gone since the check above is "not found", not an error.
    try { $stream = [IO.File]::Open($Full, [IO.FileMode]::Open, [IO.FileAccess]::Read, $share) }
    catch [IO.FileNotFoundException], [IO.DirectoryNotFoundException] { throw 'PERCHTAIL_NOT_FOUND' }
    foreach ($root in Get-PerchTailAllowedRoots) {
        $rootKey = if ($root.Length -eq 2) { "$root\" } else { $root }
        if ([PerchTail.FinalPath]::Is($stream.SafeFileHandle, $rootKey, $Full)) { return $stream }
    }
    $stream.Dispose()
    throw 'PERCHTAIL_LINK_TARGET'
}

function Read-PerchTailBytes($Stream, [long] $Offset, [int] $Count) {
    $buffer = New-Object byte[] $Count
    $total = 0
    if ($Offset -lt $Stream.Length -and $Count -gt 0) {
        $null = $Stream.Seek($Offset, [IO.SeekOrigin]::Begin)
        while ($total -lt $Count) {
            $read = $Stream.Read($buffer, $total, $Count - $total)
            if ($read -le 0) { break }
            $total += $read
        }
    }
    [Convert]::ToBase64String($buffer, 0, $total)
}

<#
.SYNOPSIS
The folders PerchTail may read, as base64 UTF-8 JSON.
#>
function Get-PerchTailRoots {
    $ErrorActionPreference = 'Stop'
    $json = ConvertTo-Json -Compress -InputObject @(Get-PerchTailAllowedRoots)
    [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($json))
}

<#
.SYNOPSIS
A folder's entries (Name, PSIsContainer, Length, MTime in Unix ms), leaving
out junctions and links, as base64 UTF-8 JSON.
#>
function Get-PerchTailListing {
    param([Parameter(Mandatory)] [string] $Path)
    $ErrorActionPreference = 'Stop'
    $full = Resolve-PerchTailPath $Path
    if (-not $full) { throw 'PERCHTAIL_OUTSIDE_BASE' }
    if (-not [IO.Directory]::Exists($full)) { throw 'PERCHTAIL_NOT_A_DIRECTORY' }
    $entries = foreach ($item in [IO.DirectoryInfo]::new($full).EnumerateFileSystemInfos()) {
        if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { continue }
        $isDir = [bool]($item.Attributes -band [IO.FileAttributes]::Directory)
        [ordered]@{
            Name          = $item.Name
            PSIsContainer = $isDir
            Length        = if ($isDir) { 0 } else { $item.Length }
            MTime         = [DateTimeOffset]::new($item.LastWriteTimeUtc).ToUnixTimeMilliseconds()
        }
    }
    $json = ConvertTo-Json -Compress -Depth 2 -InputObject @($entries)
    [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($json))
}

<#
.SYNOPSIS
A file's size in bytes.
#>
function Get-PerchTailSize {
    param([Parameter(Mandatory)] [string] $Path)
    $ErrorActionPreference = 'Stop'
    $full = Resolve-PerchTailPath $Path
    if (-not $full) { throw 'PERCHTAIL_OUTSIDE_BASE' }
    if ([IO.Directory]::Exists($full)) { throw 'PERCHTAIL_IS_A_DIRECTORY' }
    if (-not [IO.File]::Exists($full)) { throw 'PERCHTAIL_NOT_FOUND' }
    try { [string] [IO.FileInfo]::new($full).Length }
    catch [IO.FileNotFoundException], [IO.DirectoryNotFoundException] { throw 'PERCHTAIL_NOT_FOUND' }
}

<#
.SYNOPSIS
Up to Length bytes (4 MiB at most) from Offset, as base64.
#>
function Read-PerchTailBlock {
    param(
        [Parameter(Mandatory)] [string] $Path,
        [Parameter(Mandatory)] [ValidateRange(0, [long]::MaxValue)] [long] $Offset,
        [Parameter(Mandatory)] [ValidateRange(0, [int]::MaxValue)] [int] $Length
    )
    $ErrorActionPreference = 'Stop'
    $full = Resolve-PerchTailPath $Path
    if (-not $full) { throw 'PERCHTAIL_OUTSIDE_BASE' }
    $stream = Open-PerchTailFile $full
    try { Read-PerchTailBytes $stream $Offset ([Math]::Min($Length, $script:MaxBlock)) }
    finally { $stream.Dispose() }
}

<#
.SYNOPSIS
For PerchTail's incremental follow: "size|head|data", with the file's first
HeadLength bytes (4 KiB at most) and up to Length bytes (1 MiB at most) from
Offset, both base64.
#>
function Read-PerchTailRange {
    param(
        [Parameter(Mandatory)] [string] $Path,
        [Parameter(Mandatory)] [ValidateRange(0, [long]::MaxValue)] [long] $Offset,
        [Parameter(Mandatory)] [ValidateRange(0, [int]::MaxValue)] [int] $Length,
        [ValidateRange(0, [int]::MaxValue)] [int] $HeadLength = 0
    )
    $ErrorActionPreference = 'Stop'
    $full = Resolve-PerchTailPath $Path
    if (-not $full) { throw 'PERCHTAIL_OUTSIDE_BASE' }
    $stream = Open-PerchTailFile $full
    try {
        $size = $stream.Length
        $head = Read-PerchTailBytes $stream 0 ([Math]::Min($HeadLength, $script:MaxHead))
        $data = Read-PerchTailBytes $stream $Offset ([Math]::Min($Length, $script:MaxRange))
        "$size|$head|$data"
    }
    finally { $stream.Dispose() }
}

Export-ModuleMember -Function Get-PerchTailRoots, Get-PerchTailListing, Get-PerchTailSize,
    Read-PerchTailBlock, Read-PerchTailRange
