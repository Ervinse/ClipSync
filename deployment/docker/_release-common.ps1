# build-release.ps1 与 publish-release.ps1 的本机共享常量与辅助函数（不打进服务器部署包）

# 服务器为 x86_64：显式指定平台，避免在 ARM 电脑上构建出服务器无法运行的镜像
$Platform = "linux/amd64"
# 只有这个分支的最新提交会打 latest 标签，正式版本也只从这个分支发布
$MainBranch = "master"
# 部署包内容：deployment/docker 下的文件，加上 deployment/DEPLOYMENT.md 和生成的 VERSION
$DeployFiles = @(
    "docker-compose.yml", "docker-compose.https.yml", "docker-compose.build.yml",
    "nginx-docker.conf", "nginx-https.conf", "nginx-common.conf",
    ".env.example", "backup.sh", "health_check.sh", "cert.sh",
    "clipsync.cron", "clipsync.logrotate"
)
# Windows 10 1803 起自带的 bsdtar，不依赖 Git Bash 等第三方 tar
$Tar = Join-Path $env:SystemRoot "System32\tar.exe"
$Utf8NoBom = New-Object System.Text.UTF8Encoding $false

function Invoke-Native {
    # PowerShell 5.1 不会因原生命令失败而停止，这里检查退出码；
    # 执行期间临时放宽 ErrorActionPreference，避免 docker 写到 stderr 的进度信息被当成错误
    param([string]$File, [string[]]$Arguments)
    $previous = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & $File @Arguments
    } finally {
        $ErrorActionPreference = $previous
    }
    if ($LASTEXITCODE -ne 0) {
        throw "命令失败（退出码 $LASTEXITCODE）：$File $($Arguments -join ' ')"
    }
}

function Get-NativeValue {
    # 取原生命令的单行输出；命令失败时返回 $null（如分支、标签、镜像不存在）
    param([string]$File, [string[]]$Arguments)
    try {
        return ("" + (Invoke-Native $File ($Arguments + @()) 2>$null)).Trim()
    } catch {
        return $null
    }
}

function Write-Step {
    param([string]$Message)
    Write-Host ""
    Write-Host "==> $Message" -ForegroundColor Cyan
}

function Get-ImageFromFile {
    # 从文件里按正则取镜像名（第一个捕获组），找不到时报错
    param([string]$Path, [string]$Pattern, [string]$What)
    $match = Select-String -Path $Path -Pattern $Pattern | Select-Object -First 1
    if (-not $match) {
        throw "没有在 $Path 里找到 $What 镜像"
    }
    return $match.Matches[0].Groups[1].Value
}

function Compress-Gzip {
    # docker save 输出未压缩的 tar；压成 gzip 减小传输体积，docker load 可以直接读取 .tar.gz
    param([string]$Source, [string]$Destination)
    $in = [System.IO.File]::OpenRead($Source)
    try {
        $out = [System.IO.File]::Create($Destination)
        try {
            $gzip = New-Object System.IO.Compression.GZipStream($out, [System.IO.Compression.CompressionMode]::Compress)
            try {
                $in.CopyTo($gzip)
            } finally {
                $gzip.Dispose()
            }
        } finally {
            $out.Dispose()
        }
    } finally {
        $in.Dispose()
    }
}

function Assert-DockerLinux {
    if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
        throw "未找到 docker 命令：请先安装 Docker Desktop"
    }
    try {
        $osType = ("" + (Invoke-Native docker @("info", "--format", "{{.OSType}}") 2>$null)).Trim()
    } catch {
        throw "无法连接 Docker：请先启动 Docker Desktop，等它显示 Engine running 后重试"
    }
    if ($osType -ne "linux") {
        throw "Docker 当前不是 Linux 容器模式（OSType=$osType）：在 Docker Desktop 托盘菜单里选择 Switch to Linux containers"
    }
}

function Save-DockerImages {
    # 启用 containerd 镜像存储时（新版 Docker Desktop 默认），docker save 默认导出镜像的所有平台，
    # 而第三方镜像只下载了 amd64，会因缺少其他平台的数据而失败；CLI 支持时用 --platform 只导出 amd64
    param([string[]]$Images, [string]$Destination)
    $saveArgs = @("save", "-o", $Destination)
    $previous = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    $saveHelp = (& docker save --help 2>&1 | Out-String)
    $ErrorActionPreference = $previous
    if ($saveHelp -match "--platform") {
        $saveArgs += @("--platform", $Platform)
    }
    Invoke-Native docker ($saveArgs + $Images)
}
