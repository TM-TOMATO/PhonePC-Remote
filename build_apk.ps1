# Build Standalone APK for PhonePC Remote
#
# The version comes only from android\app\src\main\AndroidManifest.xml.
# Optional environment variables:
#   ANDROID_SDK_ROOT, JAVA_HOME                 toolchain locations
#   PHONEPC_KEYSTORE, PHONEPC_KEYSTORE_PASS     private release key (default: debug.keystore)
#   PHONEPC_KEY_ALIAS                           needed when that keystore holds more than one key
$ErrorActionPreference = "Stop"

$SDK_ROOT = if ($env:ANDROID_SDK_ROOT) { $env:ANDROID_SDK_ROOT } else { "C:\Users\user\android-sdk" }
$JDK_HOME = if ($env:JAVA_HOME) { $env:JAVA_HOME } else { "C:\Program Files\Java\jdk-17" }
$BUILD_TOOLS = "$SDK_ROOT\build-tools\34.0.0"
$PLATFORM_JAR = "$SDK_ROOT\platforms\android-34\android.jar"
$JAVAC = "$JDK_HOME\bin\javac.exe"

$AAPT2 = "$BUILD_TOOLS\aapt2.exe"
$D8 = "$BUILD_TOOLS\d8.bat"
$ZIPALIGN = "$BUILD_TOOLS\zipalign.exe"
$APKSIGNER = "$BUILD_TOOLS\apksigner.bat"

$pythonCommand = Get-Command python -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
$PYTHON = if ($pythonCommand) { $pythonCommand.Source } else { "C:\Python314\python.exe" }

foreach ($tool in $AAPT2, $D8, $ZIPALIGN, $APKSIGNER, $PLATFORM_JAR, $JAVAC, $PYTHON) {
    if (-not (Test-Path -LiteralPath $tool)) { throw "Build tool not found: $tool" }
}

# $ErrorActionPreference does not react to the exit codes of native programs
function Assert-LastExitCode([string]$Step) {
    if ($LASTEXITCODE -ne 0) { throw "$Step failed (exit code $LASTEXITCODE). The existing APK was not changed." }
}

# Resolved before Push-Location, so a relative path means the caller's folder
if ($env:PHONEPC_KEYSTORE) {
    if (-not (Test-Path -LiteralPath $env:PHONEPC_KEYSTORE)) { throw "PHONEPC_KEYSTORE not found: $env:PHONEPC_KEYSTORE" }
    if (-not $env:PHONEPC_KEYSTORE_PASS) { throw "PHONEPC_KEYSTORE is set but PHONEPC_KEYSTORE_PASS is empty." }
    $KEYSTORE = (Resolve-Path -LiteralPath $env:PHONEPC_KEYSTORE).ProviderPath
    $SIGN_ARGS = @("--ks", $KEYSTORE, "--ks-pass", "env:PHONEPC_KEYSTORE_PASS")
    if ($env:PHONEPC_KEY_ALIAS) { $SIGN_ARGS += @("--ks-key-alias", $env:PHONEPC_KEY_ALIAS) }
} else {
    # Never create a key here: an APK with a new key cannot be installed over the released app
    $KEYSTORE = "$PSScriptRoot\debug.keystore"
    if (-not (Test-Path -LiteralPath $KEYSTORE)) { throw "No signing key: set PHONEPC_KEYSTORE or restore debug.keystore." }
    Write-Warning "Signing with debug.keystore. This key is public in the Git repository, so anyone can sign an update for this app."
    $SIGN_ARGS = @("--ks", $KEYSTORE, "--ks-pass", "pass:android", "--ks-key-alias", "debug", "--key-pass", "pass:android")
}

$callerJavaHome = $env:JAVA_HOME
Push-Location -LiteralPath $PSScriptRoot
try {
    $env:JAVA_HOME = $JDK_HOME  # d8.bat and apksigner.bat read this

    $MANIFEST = "android\app\src\main\AndroidManifest.xml"
    $ANDROID_NS = "http://schemas.android.com/apk/res/android"
    $manifestRoot = ([xml](Get-Content -LiteralPath $MANIFEST -Raw -Encoding UTF8)).DocumentElement
    $VERSION = $manifestRoot.GetAttribute("versionName", $ANDROID_NS)
    $VERSION_CODE = $manifestRoot.GetAttribute("versionCode", $ANDROID_NS)
    if ($VERSION -notmatch '^\d+(\.\d+)+$' -or $VERSION_CODE -notmatch '^\d+$') {
        throw "versionName or versionCode is missing in $MANIFEST"
    }
    $APK_NAME = "PhonePC_Remote_v$VERSION.apk"
    Write-Host "==> PhonePC Remote $VERSION (versionCode $VERSION_CODE)"

    Write-Host "==> [1/8] Cleaning and preparing build directories..."
    $BUILD_DIR = "build_apk"
    if (Test-Path $BUILD_DIR) { Remove-Item -Recurse -Force $BUILD_DIR }
    New-Item -ItemType Directory -Force -Path "$BUILD_DIR\gen" | Out-Null
    New-Item -ItemType Directory -Force -Path "$BUILD_DIR\classes" | Out-Null
    New-Item -ItemType Directory -Force -Path "$BUILD_DIR\dex" | Out-Null

    Write-Host "==> [2/8] Copying web client into the Android assets..."
    $webRoot = (Resolve-Path "web").ProviderPath
    $assetRoot = (New-Item -ItemType Directory -Force -Path "android\app\src\main\assets\web").FullName
    $webFiles = @(Get-ChildItem -LiteralPath $webRoot -Recurse -File |
        Where-Object { $_.Extension -notin ".apk", ".exe", ".idsig" } |
        ForEach-Object { $_.FullName.Substring($webRoot.Length + 1) })
    if ($webFiles -notcontains "index.html") { throw "web\index.html is missing." }
    foreach ($file in $webFiles) {
        New-Item -ItemType Directory -Force -Path (Split-Path "$assetRoot\$file") | Out-Null
        Copy-Item -LiteralPath "$webRoot\$file" -Destination "$assetRoot\$file" -Force
    }
    Get-ChildItem -LiteralPath $assetRoot -Recurse -File |
        Where-Object { $webFiles -notcontains $_.FullName.Substring($assetRoot.Length + 1) } |
        Remove-Item -Force

    Write-Host "==> [3/8] Compiling Android resources with AAPT2..."
    & $AAPT2 compile --dir "android\app\src\main\res" -o "$BUILD_DIR\compiled_res.zip"
    Assert-LastExitCode "aapt2 compile"

    Write-Host "==> [4/8] Linking resources and generating R.java..."
    & $AAPT2 link `
        -o "$BUILD_DIR\unaligned.apk" `
        -I $PLATFORM_JAR `
        --manifest $MANIFEST `
        --java "$BUILD_DIR\gen" `
        -A "android\app\src\main\assets" `
        --auto-add-overlay `
        "$BUILD_DIR\compiled_res.zip"
    Assert-LastExitCode "aapt2 link"

    Write-Host "==> [5/8] Compiling Java source files with javac..."
    $javaFiles = @(Get-ChildItem -Recurse "$BUILD_DIR\gen", "android\app\src\main\java" -Filter "*.java" | ForEach-Object { $_.FullName })
    & $JAVAC -encoding UTF-8 -source 1.8 -target 1.8 -cp $PLATFORM_JAR -d "$BUILD_DIR\classes" $javaFiles
    Assert-LastExitCode "javac"

    Write-Host "==> [6/8] Converting Java bytecode to Dalvik Executable (classes.dex) with D8..."
    $classFiles = @(Get-ChildItem -Recurse "$BUILD_DIR\classes" -Filter "*.class" | ForEach-Object { $_.FullName })
    & $D8 --min-api 24 --output "$BUILD_DIR\dex" --lib $PLATFORM_JAR $classFiles
    Assert-LastExitCode "d8"

    Write-Host "==> [7/8] Adding classes.dex to APK and Zipaligning..."
    # Use Python to append classes.dex into unaligned.apk
    & $PYTHON -c "
import zipfile
with zipfile.ZipFile('$BUILD_DIR/unaligned.apk', 'a', zipfile.ZIP_DEFLATED) as zf:
    zf.write('$BUILD_DIR/dex/classes.dex', 'classes.dex')
print('classes.dex added successfully!')
"
    Assert-LastExitCode "Adding classes.dex"

    $BUILT_APK = "$BUILD_DIR\$APK_NAME"
    & $ZIPALIGN -p -f -v 4 "$BUILD_DIR\unaligned.apk" $BUILT_APK
    Assert-LastExitCode "zipalign"

    Write-Host "==> [8/8] Signing APK and verifying signature..."
    & $APKSIGNER sign @SIGN_ARGS $BUILT_APK
    Assert-LastExitCode "apksigner sign"
    & $APKSIGNER verify $BUILT_APK
    Assert-LastExitCode "apksigner verify"

    # Only a verified APK replaces the old one: root for the release upload, web\ for the PC host to serve
    foreach ($folder in ".", "web") {
        Copy-Item -LiteralPath $BUILT_APK -Destination "$folder\$APK_NAME" -Force
        Get-ChildItem -Path $folder -File -Filter "PhonePC_Remote_v*.apk" |
            Where-Object { $_.Extension -eq ".apk" -and $_.Name -ne $APK_NAME } |
            Remove-Item -Force
    }

    Write-Host "`n[SUCCESS] Android APK created successfully:"
    Get-Item $APK_NAME, "web\$APK_NAME" | Select-Object FullName, Length, LastWriteTime | Format-Table -AutoSize
} finally {
    $env:JAVA_HOME = $callerJavaHome
    Pop-Location
}
