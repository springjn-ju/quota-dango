param([Parameter(Mandatory)][string]$ToolRoot, [string]$Manifest)

$ErrorActionPreference = 'Stop'
$javac = Get-ChildItem (Join-Path $ToolRoot 'jdk') -Filter javac.exe -Recurse | Select-Object -First 1
$platform = Get-ChildItem (Join-Path $ToolRoot 'sdk') -Filter android.jar -Recurse | Select-Object -First 1
$aapt = Get-ChildItem (Join-Path $ToolRoot 'build-tools') -Filter aapt2.exe -Recurse | Select-Object -First 1
if (!$javac -or !$platform -or !$aapt) { throw 'Android SDK platform, Build-Tools and JDK are required.' }
if (!$Manifest) { $Manifest = Join-Path $PSScriptRoot 'AndroidManifest.xml' }
$env:JAVA_HOME = $javac.Directory.Parent.FullName
$jdkBin = $javac.Directory.FullName
$sdkBin = $aapt.Directory.FullName
$build = Join-Path $PSScriptRoot 'build'
New-Item -ItemType Directory -Force -Path $build | Out-Null
$classes = Join-Path $build ([guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $classes | Out-Null

function Invoke-Tool($Executable, [string[]]$Arguments) {
    & $Executable @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$Executable failed with exit code $LASTEXITCODE" }
}

try {
    $sources = @(Get-ChildItem (Join-Path $PSScriptRoot 'src') -Filter *.java | ForEach-Object FullName)
    $jar = Join-Path $build 'classes.jar'
    $resources = Join-Path $build 'resources.zip'
    $unsigned = Join-Path $build 'unsigned.apk'
    $aligned = Join-Path $build 'aligned.apk'
    $apk = Join-Path $build 'quota-indicator.apk'
    $key = Join-Path $build 'local-signing.keystore'
    Invoke-Tool $javac.FullName (@('--release','8','-encoding','UTF-8','-classpath',$platform.FullName,'-d',$classes) + $sources)
    Invoke-Tool "$jdkBin\jar.exe" @('cf',$jar,'-C',$classes,'.')
    Invoke-Tool "$sdkBin\d8.bat" @('--min-api','26','--lib',$platform.FullName,'--output',$build,$jar)
    Invoke-Tool $aapt.FullName @('compile','--dir',(Join-Path $PSScriptRoot 'res'),'-o',$resources)
    Invoke-Tool $aapt.FullName @('link','-I',$platform.FullName,'--manifest',$Manifest,'-o',$unsigned,$resources)
    Invoke-Tool "$jdkBin\jar.exe" @('uf',$unsigned,'-C',$build,'classes.dex')
    Invoke-Tool "$sdkBin\zipalign.exe" @('-f','4',$unsigned,$aligned)
    if (!(Test-Path -LiteralPath $key)) {
        Invoke-Tool "$jdkBin\keytool.exe" @('-genkeypair','-keystore',$key,'-storepass','android',
            '-keypass','android','-alias','quota-indicator','-keyalg','RSA','-keysize','2048',
            '-validity','10000','-dname','CN=Quota Indicator Local Build')
    }
    Invoke-Tool "$sdkBin\apksigner.bat" @('sign','--ks',$key,'--ks-pass','pass:android','--out',$apk,$aligned)
    Invoke-Tool "$sdkBin\apksigner.bat" @('verify',$apk)
    Write-Output $apk
} finally {
    $classPath = (Resolve-Path -LiteralPath $classes).Path
    if ((Split-Path -Parent $classPath) -eq $build) {
        [System.IO.Directory]::Delete($classPath, $true)
    }
}
