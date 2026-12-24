$ErrorActionPreference='Stop'
$cliMode=$args.Count -gt 0 -and $args[0] -eq '-StudioCLI'
if(-not $cliMode){Add-Type -AssemblyName System.Windows.Forms}
$configPath=Join-Path $env:LOCALAPPDATA 'CanapeReportStudio\environment.json'
try {
    $config=@{}
    if(Test-Path -LiteralPath $configPath){
        $parsed=Get-Content -LiteralPath $configPath -Raw -Encoding UTF8 | ConvertFrom-Json
        foreach($p in $parsed.PSObject.Properties){$config[$p.Name]=$p.Value}
    }
    $python=$config['python']
    if(-not $python){$python=Join-Path $PSScriptRoot '.venv\Scripts\python.exe'}
    if($cliMode){
        if(-not(Test-Path -LiteralPath $python)){throw 'Python not configured. Run Setup.cmd or ConfigurePython.cmd.'}
        $cliArgs=@($args | Select-Object -Skip 1)
        & $python -B -X utf8 (Join-Path $PSScriptRoot 'studio.py') @cliArgs
        exit $LASTEXITCODE
    }
    if($args -contains '-SmokeTest' -and -not(Test-Path -LiteralPath $python)){throw 'No Python runtime'}
    if($args -contains '-ConfigurePython' -or -not(Test-Path -LiteralPath $python)){
        $dialog=New-Object System.Windows.Forms.OpenFileDialog
        $dialog.Title='选择 Python 3.12 x64 的 python.exe（或先运行 Setup.cmd）'
        $dialog.Filter='Python executable|python.exe'
        if($dialog.ShowDialog() -ne 'OK'){exit}
        $python=$dialog.FileName;$config['python']=$python
        New-Item -ItemType Directory -Force -Path (Split-Path $configPath) | Out-Null
        $config | ConvertTo-Json | Set-Content -LiteralPath $configPath -Encoding UTF8
    }
    if($args -contains '-SmokeTest'){
        & $python -B -X utf8 (Join-Path $PSScriptRoot 'ReportStudio\app.py') --smoke-test
        exit $LASTEXITCODE
    }
    & $python -X utf8 (Join-Path $PSScriptRoot 'ReportStudio\launch.py')
} catch {
    if($cliMode){
        @{ok=$false;error=$_.Exception.Message} | ConvertTo-Json -Compress
        exit 2
    }
    if($args -contains '-SmokeTest'){throw}
    [System.Windows.Forms.MessageBox]::Show($_.Exception.Message,'启动失败') | Out-Null
}
