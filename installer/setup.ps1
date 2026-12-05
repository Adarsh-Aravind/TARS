# TARS setup: downloads and installs everything TARS needs to run.
#
# Run by the installer right after it copies TARS's files, and again by
# TARS.exe on launch if a previous run didn't finish. Every step skips work
# that's already done, so re-running it after a dropped connection resumes
# rather than starting over.
#
# Everything goes inside -Root (the "data" folder next to TARS.exe):
#   Backend\, scripts\      TARS's own code, copied from the app's resources
#   .venv\, tools\python\   a private Python (via uv), not the system one
#   ollama\                 Ollama and its models (qwen3:8b, qwen3-vl:4b-instruct)
#   models\                 speech recognition, voice ID, wake word, browser
#   voices.bin, Backend\kokoro-v0_19.onnx   TARS's voice
# Nothing is installed system-wide and nothing goes in the user's profile.

param(
    [Parameter(Mandatory = $true)][string]$Root,
    [string]$Source = "",
    [string]$Version = "dev",
    # Report progress as "##TARS {json}" lines for TARS.exe's setup window,
    # instead of drawing progress in a console.
    [switch]$Progress
)

$ErrorActionPreference = "Stop"
# Windows' own tools, by full path: a tar or curl from Git or MSYS earlier on
# PATH can't handle Windows paths.
$Tar = Join-Path $env:SystemRoot "System32\tar.exe"
$Curl = Join-Path $env:SystemRoot "System32\curl.exe"
$ProgressPreference = "SilentlyContinue"
[Console]::OutputEncoding = [Text.Encoding]::UTF8
if (-not $Progress) { $Host.UI.RawUI.WindowTitle = "TARS setup" }

$PythonVersion = "3.14"
$ChatModel = "qwen3:8b"
$VisionModel = "qwen3-vl:4b-instruct"
$SetupPort = 11439   # a private port, so an Ollama the user already runs isn't used

$Urls = @{
    uv      = "https://github.com/astral-sh/uv/releases/latest/download/uv-x86_64-pc-windows-msvc.zip"
    ollama  = "https://github.com/ollama/ollama/releases/latest/download/ollama-windows-amd64.zip"
    kokoro  = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files/kokoro-v0_19.onnx"
    voices  = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files/voices.bin"
    speaker = "https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/wespeaker_en_voxceleb_resnet34_LM.onnx"
    kws     = "https://github.com/k2-fsa/sherpa-onnx/releases/download/kws-models/sherpa-onnx-kws-zipformer-gigaspeech-3.3M-2024-01-01.tar.bz2"
}

$Root = [IO.Path]::GetFullPath($Root)
$Tools = Join-Path $Root "tools"
$Downloads = Join-Path $Tools "downloads"
$Venv = Join-Path $Root ".venv"
$Py = Join-Path $Venv "Scripts\python.exe"
$Models = Join-Path $Root "models"
$OllamaDir = Join-Path $Root "ollama"
$Steps = 9
$script:StepNo = 0

New-Item -ItemType Directory -Force -Path $Root, $Tools, $Downloads, $Models | Out-Null
Start-Transcript -Path (Join-Path $Root "setup.log") -Append | Out-Null

# One progress event for the setup window (only with -Progress).
function Emit([hashtable]$Event) {
    if (-not $Progress) { return }
    [Console]::Out.WriteLine("##TARS " + ($Event | ConvertTo-Json -Compress))
    [Console]::Out.Flush()
}

function Step([string]$Text) {
    $script:StepNo++
    Emit @{ type = "step"; n = $script:StepNo; total = $Steps; label = $Text }
    Write-Host ""
    Write-Host ("[{0}/{1}] {2}" -f $script:StepNo, $Steps, $Text) -ForegroundColor Cyan
}

function Say([string]$Text) {
    Emit @{ type = "note"; text = $Text }
    Write-Host "      $Text"
}

# pct: 0-100, or -1 while there's no way to measure (package installs).
function Report([double]$Pct, [string]$Detail = "") {
    Emit @{ type = "progress"; pct = [math]::Round($Pct, 1); detail = $Detail }
}

function Fail([string]$Text) {
    Emit @{ type = "error"; message = $Text }
    Write-Host ""
    Write-Host "  Setup stopped: $Text" -ForegroundColor Red
    Write-Host "  Nothing is lost. Start TARS again and setup carries on from here."
    Write-Host "  Details are in $Root\setup.log"
    Stop-Transcript | Out-Null
    if (-not $Progress -and $Host.Name -eq "ConsoleHost") { Read-Host "  Press Enter to close" | Out-Null }
    exit 1
}

function Format-Size([double]$Bytes) {
    if ($Bytes -ge 1GB) { return "{0:N1} GB" -f ($Bytes / 1GB) }
    return "{0:N0} MB" -f ($Bytes / 1MB)
}

# Download with resume and retries. curl.exe ships with Windows 10 and 11.
function Get-File([string]$Url, [string]$Dest, [string]$Label) {
    if (Test-Path $Dest) { Say "$Label already downloaded."; return }
    New-Item -ItemType Directory -Force -Path (Split-Path $Dest) | Out-Null
    $part = "$Dest.part"
    Say "Downloading $Label..."
    if (-not $Progress) {
        & $Curl -L --fail --retry 5 --retry-delay 3 --retry-all-errors -C - -# -o $part $Url
        $code = $LASTEXITCODE
    } else {
        # Size from the final response's headers, then watch the file grow.
        $size = 0
        foreach ($h in (& $Curl -sIL $Url)) { if ($h -match '^content-length:\s*(\d+)') { $size = [int64]$Matches[1] } }
        $proc = Start-Process -FilePath $Curl -NoNewWindow -PassThru -ArgumentList @(
            "-L", "--fail", "--retry", "5", "--retry-delay", "3", "--retry-all-errors", "-C", "-", "-s",
            "-o", "`"$part`"", "`"$Url`"")
        $null = $proc.Handle   # keeps the exit code readable after it ends
        while (-not $proc.HasExited) {
            Start-Sleep -Milliseconds 500
            $have = if (Test-Path $part) { (Get-Item $part).Length } else { 0 }
            if ($size -gt 0) { Report (100 * $have / $size) "$Label - $(Format-Size $have) of $(Format-Size $size)" }
            else { Report -1 "$Label - $(Format-Size $have)" }
        }
        $proc.WaitForExit()
        $code = $proc.ExitCode
    }
    if ($code -ne 0) { Fail "couldn't download $Label (curl exit $code). Check the internet connection." }
    Move-Item -Force $part $Dest
}

# Ollama's pull API reports bytes per layer; sum them for one percentage.
function Pull-Model([string]$Name, [double]$From, [double]$Span) {
    $req = [Net.HttpWebRequest]::Create("http://127.0.0.1:$SetupPort/api/pull")
    $req.Method = "POST"
    $req.ContentType = "application/json"
    $req.Timeout = [Threading.Timeout]::Infinite
    $req.ReadWriteTimeout = 10 * 60 * 1000
    $body = [Text.Encoding]::UTF8.GetBytes((@{ model = $Name; stream = $true } | ConvertTo-Json -Compress))
    $stream = $req.GetRequestStream(); $stream.Write($body, 0, $body.Length); $stream.Close()
    $reader = New-Object IO.StreamReader($req.GetResponse().GetResponseStream())
    $totals = @{}; $dones = @{}; $last = [DateTime]::MinValue
    try {
        while ($null -ne ($line = $reader.ReadLine())) {
            if (-not $line.Trim()) { continue }
            $j = $line | ConvertFrom-Json
            if ($j.error) { Fail "couldn't download ${Name}: $($j.error)" }
            if ($j.status -eq "success") { break }
            if ($j.digest -and $j.total) {
                $totals[$j.digest] = [int64]$j.total
                $dones[$j.digest] = [int64]$j.completed
            }
            if (([DateTime]::Now - $last).TotalMilliseconds -ge 400 -and $totals.Count) {
                $last = [DateTime]::Now
                $t = ($totals.Values | Measure-Object -Sum).Sum
                $d = ($dones.Values | Measure-Object -Sum).Sum
                Report ($From + $Span * $d / $t) "$Name - $(Format-Size $d) of $(Format-Size $t)"
            }
        }
    } finally {
        $reader.Close()
    }
}

function Expand-Into([string]$Archive, [string]$Dest) {
    New-Item -ItemType Directory -Force -Path $Dest | Out-Null
    & $Tar -xf $Archive -C $Dest   # built into Windows; handles .zip and .tar.bz2
    if ($LASTEXITCODE -ne 0) { Fail "couldn't unpack $(Split-Path -Leaf $Archive)." }
}

function Write-Utf8([string]$Path, [string]$Text) {
    [IO.File]::WriteAllText($Path, $Text, (New-Object Text.UTF8Encoding($false)))
}

Write-Host ""
Write-Host "  ====================================================" -ForegroundColor DarkCyan
Write-Host "   TARS setup  -  version $Version"
Write-Host "   Downloads about 11 GB: TARS's AI models, voice and"
Write-Host "   speech recognition. Keep this window open."
Write-Host "  ====================================================" -ForegroundColor DarkCyan

$drive = Get-PSDrive -Name ($Root.Substring(0, 1))
$freeGb = [math]::Round($drive.Free / 1GB, 1)
if (-not (Test-Path (Join-Path $Root ".setup-done")) -and $freeGb -lt 16) {
    Fail "only $freeGb GB free on $($Root.Substring(0, 2)). TARS needs about 16 GB. Free some space or install TARS on another drive."
}

# ---------------------------------------------------------------------------
Step "Copying TARS"
# ---------------------------------------------------------------------------
if ($Source -and (Test-Path $Source)) {
    foreach ($dir in "Backend", "scripts") {
        # /E without /MIR: code is updated, the user's data beside it is kept.
        # Personal files are never copied, even if present in the source.
        & robocopy.exe (Join-Path $Source $dir) (Join-Path $Root $dir) /E /XD __pycache__ `
            /XF .env *.db memory.json reminders.json personality.json spotify_token.json voiceprint.json `
            kokoro-v0_19.onnx /NFL /NDL /NJH /NJS /NP | Out-Null
        if ($LASTEXITCODE -ge 8) { Fail "couldn't copy TARS's files (robocopy $LASTEXITCODE)." }
    }
}
$envFile = Join-Path $Root "Backend\.env"
if (-not (Test-Path $envFile)) {
    $text = Get-Content -Raw -Encoding UTF8 (Join-Path $Root "Backend\.env.example")
    $set = @{
        LLM_PROVIDER       = "ollama"
        LLM_MODEL          = $ChatModel
        OLLAMA_BASE_URL    = "http://127.0.0.1:11434"
        BROWSER_EXECUTABLE = ""
        GROQ_API_KEY       = ""
        OPENAI_API_KEY     = ""
        GEMINI_API_KEY     = ""
    }
    foreach ($key in $set.Keys) {
        $text = [regex]::Replace($text, "(?m)^$key=.*$", "$key=$($set[$key])")
    }
    Write-Utf8 $envFile $text
    Say "Settings created (Backend\.env)."
}

# ---------------------------------------------------------------------------
Step "Python"
# ---------------------------------------------------------------------------
$uv = Join-Path $Tools "uv\uv.exe"
if (-not (Test-Path $uv)) {
    $zip = Join-Path $Downloads "uv.zip"
    Get-File $Urls.uv $zip "uv (Python installer, 16 MB)"
    Expand-Into $zip (Join-Path $Tools "uv")
    Remove-Item -Force $zip
}
$env:UV_PYTHON_INSTALL_DIR = Join-Path $Tools "python"
$env:UV_CACHE_DIR = Join-Path $Tools "uv-cache"
$env:UV_PYTHON_PREFERENCE = "only-managed"   # never the system Python
# A Python environment breaks if its folder is moved; rebuild it if it won't run.
$pyWorks = $false
if (Test-Path $Py) {
    try { & $Py -c "import sys" 2>$null; $pyWorks = ($LASTEXITCODE -eq 0) } catch { $pyWorks = $false }
}
if (-not $pyWorks) {
    Say "Installing a private Python $PythonVersion..."
    Report -1 "Installing Python $PythonVersion"
    & $uv venv $Venv --python $PythonVersion --clear --quiet
    if ($LASTEXITCODE -ne 0) { Fail "couldn't set up Python." }
    Remove-Item -Force (Join-Path $Venv ".tars-deps-installed") -ErrorAction SilentlyContinue
}

# ---------------------------------------------------------------------------
Step "Python packages (about 1 GB)"
# ---------------------------------------------------------------------------
$stamp = Join-Path $Venv ".tars-deps-installed"
$reqs = Join-Path $Root "Backend\requirements.txt"
$reqHash = (Get-FileHash $reqs).Hash
if (-not (Test-Path $stamp) -or (Get-Content -Raw $stamp).Trim() -ne $reqHash) {
    Report -1 "Downloading and installing packages"
    & $uv pip install --python $Py -r $reqs
    if ($LASTEXITCODE -ne 0) { Fail "couldn't install Python packages." }
    Write-Utf8 $stamp $reqHash
    Remove-Item -Recurse -Force $env:UV_CACHE_DIR -ErrorAction SilentlyContinue
} else {
    Say "Already installed."
}

# ---------------------------------------------------------------------------
Step "Browser for web automation (optional, 150 MB)"
# ---------------------------------------------------------------------------
$env:PLAYWRIGHT_BROWSERS_PATH = Join-Path $Models "ms-playwright"
if (-not (Get-ChildItem $env:PLAYWRIGHT_BROWSERS_PATH -Filter "chromium-*" -ErrorAction SilentlyContinue)) {
    Report -1 "Downloading Chromium"
    & $Py -m playwright install chromium
    if ($LASTEXITCODE -ne 0) { Say "Skipped: the browser tools won't work, everything else will." }
} else {
    Say "Already installed."
}

# ---------------------------------------------------------------------------
Step "Ollama (runs the AI models, 1.7 GB)"
# ---------------------------------------------------------------------------
$ollama = Join-Path $OllamaDir "ollama.exe"
if (-not (Test-Path $ollama)) {
    $zip = Join-Path $Downloads "ollama-windows-amd64.zip"
    Get-File $Urls.ollama $zip "Ollama"
    Say "Unpacking..."
    Report -1 "Unpacking Ollama"
    Expand-Into $zip $OllamaDir
    Remove-Item -Force $zip
} else {
    Say "Already installed."
}

# ---------------------------------------------------------------------------
Step "AI models: $ChatModel (5.2 GB) and $VisionModel (3.3 GB)"
# ---------------------------------------------------------------------------
$env:OLLAMA_MODELS = Join-Path $OllamaDir "models"
$env:OLLAMA_HOST = "127.0.0.1:$SetupPort"
New-Item -ItemType Directory -Force -Path $env:OLLAMA_MODELS | Out-Null
$server = Start-Process -FilePath $ollama -ArgumentList "serve" -NoNewWindow -PassThru `
    -RedirectStandardError (Join-Path $Tools "ollama-setup.log") `
    -RedirectStandardOutput (Join-Path $Tools "ollama-setup.out.log")
try {
    $up = $false
    for ($i = 0; $i -lt 60 -and -not $up; $i++) {
        Start-Sleep -Milliseconds 500
        try { Invoke-WebRequest -UseBasicParsing "http://127.0.0.1:$SetupPort/api/version" -TimeoutSec 2 | Out-Null; $up = $true } catch { }
    }
    if (-not $up) { Fail "Ollama didn't start. See $Tools\ollama-setup.log" }
    if ($Progress) {
        # Shares of the step's bar, by size: 5.2 GB then 3.3 GB.
        Pull-Model $ChatModel 0 61
        Pull-Model $VisionModel 61 39
    } else {
        foreach ($model in $ChatModel, $VisionModel) {
            Say "Getting $model..."
            & $ollama pull $model
            if ($LASTEXITCODE -ne 0) { Fail "couldn't download $model." }
        }
    }
} finally {
    if ($server -and -not $server.HasExited) { Stop-Process -Id $server.Id -Force -ErrorAction SilentlyContinue }
    Remove-Item Env:OLLAMA_HOST -ErrorAction SilentlyContinue
}

# ---------------------------------------------------------------------------
Step "TARS's voice (330 MB)"
# ---------------------------------------------------------------------------
Get-File $Urls.kokoro (Join-Path $Root "Backend\kokoro-v0_19.onnx") "voice model"
Get-File $Urls.voices (Join-Path $Root "voices.bin") "voice pack"

# ---------------------------------------------------------------------------
Step "Voice recognition and the 'Hey TARS' wake word (45 MB)"
# ---------------------------------------------------------------------------
Get-File $Urls.speaker (Join-Path $Models "speaker\wespeaker_en_voxceleb_resnet34_LM.onnx") "voice recognition model"
$kwsDir = Join-Path $Models "kws\sherpa-onnx-kws-zipformer-gigaspeech-3.3M-2024-01-01"
if (-not (Test-Path $kwsDir)) {
    $arc = Join-Path $Downloads "kws.tar.bz2"
    Get-File $Urls.kws $arc "wake word model"
    Expand-Into $arc (Join-Path $Models "kws")
    Remove-Item -Force $arc
} else {
    Say "Wake word model already installed."
}

# ---------------------------------------------------------------------------
Step "Speech recognition (Whisper, 480 MB)"
# ---------------------------------------------------------------------------
$whisper = "small.en"
$line = Select-String -Path $envFile -Pattern "^WHISPER_MODEL=([^\s#]+)" | Select-Object -First 1
if ($line) { $whisper = $line.Matches[0].Groups[1].Value }
$env:HF_HOME = Join-Path $Models "hf"
$whisperDir = Join-Path $Models "whisper"
Report -1 "Downloading the $whisper model"
& $Py -c "import sys; from faster_whisper.utils import download_model; download_model(sys.argv[1], cache_dir=sys.argv[2])" $whisper $whisperDir
if ($LASTEXITCODE -ne 0) { Fail "couldn't download the speech recognition model." }

Remove-Item -Recurse -Force $Downloads -ErrorAction SilentlyContinue
Write-Utf8 (Join-Path $Root ".setup-done") $Version
Emit @{ type = "done" }

Write-Host ""
Write-Host "  TARS is ready. Say 'Hey TARS', or press Alt+Space." -ForegroundColor Green
Stop-Transcript | Out-Null
exit 0
