@echo off
setlocal DisableDelayedExpansion
chcp 65001 >nul
title Scholium
pushd "%~dp0" || goto err_dir
if not exist "python\python.exe" goto err_python
if not exist "dist\index.html" goto err_dist
echo 正在启动星注，请稍候...
"python\python.exe" -I -B -X utf8 "launch.py" --gemini
set "EXITCODE=%ERRORLEVEL%"
if not "%EXITCODE%"=="0" goto err_runtime
popd
exit /b 0
:err_dir
echo [错误] 无法进入程序目录：%~dp0
echo 请将整个文件夹完整解压到本机短路径后重试，勿在压缩包内直接运行。
pause
exit /b 1
:err_python
echo [错误] 未找到 python\python.exe（当前目录：%~dp0）
echo 请确认已完整解压（勿在压缩包内双击运行）且未被杀毒软件/Windows Defender 隔离。
popd
pause
exit /b 1
:err_dist
echo [错误] 未找到 dist\index.html（当前目录：%~dp0）
echo 请确认已完整解压后再运行。
popd
pause
exit /b 1
:err_runtime
echo [错误] 星注进程异常退出（退出码 %EXITCODE%）。
popd
pause
exit /b %EXITCODE%
