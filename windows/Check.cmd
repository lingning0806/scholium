@echo off
setlocal DisableDelayedExpansion
chcp 65001 >nul
pushd "%~dp0" || exit /b 1
"python\python.exe" -I -B -X utf8 "check.py"
set "RESULT=%errorlevel%"
if not "%RESULT%"=="0" echo 自测失败，请保留错误类型和步骤。不要发送用户名、文件路径或密钥。
if /i not "%~1"=="--batch" pause
popd
exit /b %RESULT%
