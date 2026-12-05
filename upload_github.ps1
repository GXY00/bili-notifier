$ErrorActionPreference = 'Stop'
$exitCode = 0
$messageFile = $null
$locationPushed = $false

function Get-GitValue {
    param([string[]]$Arguments)
    # Windows PowerShell 5.1 treats redirected native stderr as PowerShell errors.
    $ErrorActionPreference = 'SilentlyContinue'
    $value = & $git @Arguments 2>$null
    if ($LASTEXITCODE -eq 0) {
        return $value
    }
}

try {
    $utf8 = New-Object System.Text.UTF8Encoding($false)
    [Console]::InputEncoding = $utf8
    [Console]::OutputEncoding = $utf8
    $OutputEncoding = $utf8

    $gitCommand = Get-Command git -CommandType Application -ErrorAction SilentlyContinue |
        Select-Object -First 1
    if ($null -eq $gitCommand) {
        throw '未找到 Git，请先安装 Git for Windows。'
    }
    $git = $gitCommand.Source

    Push-Location -LiteralPath $PSScriptRoot
    $locationPushed = $true
    $repositoryRoot = Get-GitValue -Arguments @('rev-parse', '--show-toplevel')
    if ([string]::IsNullOrWhiteSpace($repositoryRoot)) {
        throw '脚本所在目录不是有效的 Git 仓库。'
    }
    Set-Location -LiteralPath $repositoryRoot

    $branch = Get-GitValue -Arguments @('symbolic-ref', '--quiet', '--short', 'HEAD')
    if ([string]::IsNullOrWhiteSpace($branch)) {
        throw '当前处于分离 HEAD 状态，请先切换到需要上传的分支。'
    }

    $remoteUrl = Get-GitValue -Arguments @('remote', 'get-url', '--push', 'origin')
    if ([string]::IsNullOrWhiteSpace($remoteUrl)) {
        throw '未配置 origin，请先使用 git remote add origin <仓库地址> 配置上传目标。'
    }

    $userName = Get-GitValue -Arguments @('config', '--get', 'user.name')
    if ([string]::IsNullOrWhiteSpace($userName)) {
        throw '缺少提交姓名，请先运行 git config user.name "你的名字"。'
    }
    $userEmail = Get-GitValue -Arguments @('config', '--get', 'user.email')
    if ([string]::IsNullOrWhiteSpace($userEmail)) {
        throw '缺少提交邮箱，请先运行 git config user.email "你的邮箱"。'
    }

    Write-Host "上传地址：$remoteUrl"
    Write-Host "当前分支：$branch"
    Write-Host '待提交文件：'
    & $git -c core.quotepath=false status --short
    if ($LASTEXITCODE -ne 0) {
        throw '读取文件状态失败，请检查上方 Git 提示。'
    }

    $message = Read-Host '提交说明（直接回车使用当前时间）'
    if ([string]::IsNullOrWhiteSpace($message)) {
        $message = '更新项目 ' + (Get-Date -Format 'yyyy-MM-dd HH:mm:ss')
    }

    & $git add -A
    if ($LASTEXITCODE -ne 0) {
        throw '暂存文件失败，请检查上方 Git 提示。'
    }

    & $git diff --cached --quiet --exit-code
    $diffExitCode = $LASTEXITCODE
    if ($diffExitCode -eq 1) {
        # Pass the message as UTF-8 data so shell metacharacters stay literal.
        $messageFile = [System.IO.Path]::GetTempFileName()
        [System.IO.File]::WriteAllText($messageFile, $message + [Environment]::NewLine, $utf8)
        & $git -c i18n.commitEncoding=UTF-8 commit --cleanup=verbatim --file $messageFile
        if ($LASTEXITCODE -ne 0) {
            throw '创建提交失败，文件仍保留在本地，请检查上方 Git 提示。'
        }
    } elseif ($diffExitCode -eq 0) {
        Write-Host '没有文件变化，继续推送已有本地提交。'
    } else {
        throw '检查暂存内容失败，请检查上方 Git 提示。'
    }

    & $git push --set-upstream origin $branch
    if ($LASTEXITCODE -ne 0) {
        throw '推送失败，本地提交已保留。请检查网络、登录凭据和仓库写入权限；如提示远程有新提交，请运行 git fetch origin，检查并合并对应分支后重试。'
    }
    Write-Host '上传完成。'
} catch {
    Write-Host ('[错误] ' + $_.Exception.Message)
    $exitCode = 1
} finally {
    if ($null -ne $messageFile) {
        Remove-Item -LiteralPath $messageFile -ErrorAction SilentlyContinue
    }
    if ($locationPushed) {
        Pop-Location
    }
}

exit $exitCode
