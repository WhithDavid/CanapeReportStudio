param([Parameter(Mandatory=$true)][string]$Draft)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
if (-not [Environment]::UserInteractive -or [Diagnostics.Process]::GetCurrentProcess().SessionId -eq 0) {
    '{"status":"skipped","reason":"interactive_desktop_required"}'
    exit 0
}
if (Get-Process -Name WINWORD -ErrorAction SilentlyContinue) {
    '{"status":"skipped","reason":"word_already_running"}'
    exit 0
}
if (-not [type]::GetTypeFromProgID('Word.Application')) {
    '{"status":"skipped","reason":"word_not_installed"}'
    exit 0
}
$instance = $null
$opened = $null
$owned = $false
try {
    $instance = New-Object -ComObject Word.Application
    if ($instance.Visible -or $instance.Documents.Count -ne 0) { throw 'Word instance busy' }
    $owned = $true
    $instance.DisplayAlerts = 0
    $previous = $instance.AutomationSecurity
    try {
        $instance.AutomationSecurity = 3
        $opened = $instance.Documents.Open($Draft, $false, $true, $false)
    } finally {
        $instance.AutomationSecurity = $previous
    }
    $opened.Repaginate()
    $figures = @(
        foreach ($picture in $opened.InlineShapes) {
            $range = $picture.Range
            $prior = $range.Paragraphs.First.Previous()
            if ($null -eq $prior) { continue }
            $setup = $range.Sections.Item(1).PageSetup
            [PSCustomObject]@{
                title = $prior.Range.Text.Trim()
                page = $range.Information(3)
                heading_page = $prior.Range.Information(3)
                width = $picture.Width
                area = $setup.PageWidth - $setup.LeftMargin - $setup.RightMargin
            }
        }
    )
    @{status='checked'; figures=$figures} | ConvertTo-Json -Depth 4 -Compress
} finally {
    if ($null -ne $opened) { $opened.Close(0) }
    if ($owned) { $instance.Quit(0) }
}
