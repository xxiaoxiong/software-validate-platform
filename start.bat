@echo off
setlocal EnableExtensions
chcp 65001 >nul

set "ROOT=%~dp0"
set "PS_SCRIPT=%ROOT%deploy\start.ps1"

rem 检测 --no-pause / -NoPause（供自动化调用时避免等待按键）
set "NO_PAUSE="
for %%A in (%*) do (
  if /I "%%~A"=="--no-pause" set "NO_PAUSE=1"
  if /I "%%~A"=="-NoPause" set "NO_PAUSE=1"
)

if not exist "%PS_SCRIPT%" (
  echo [ERROR] 未找到启动脚本: "%PS_SCRIPT%"
  set "EXITCODE=1"
  goto :fail
)

powershell -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%PS_SCRIPT%" %*
set "EXITCODE=%ERRORLEVEL%"
if not "%EXITCODE%"=="0" goto :fail

if "%~1"=="" if not defined NO_PAUSE (
  echo.
  echo 服务已启动。按任意键关闭此窗口（服务会继续在后台运行）...
  pause >nul
)
exit /b 0

:fail
echo.
echo [ERROR] 启动失败（退出码 %EXITCODE%）。请查看日志目录: "%ROOT%log"
if not defined NO_PAUSE pause
exit /b %EXITCODE%
