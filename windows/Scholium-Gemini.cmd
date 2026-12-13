@echo off
setlocal DisableDelayedExpansion
chcp 65001 >nul
title Scholium
pushd "%~dp0" || goto fail
if not exist "python\python.exe" goto fail
if not exist "dist\index.html" goto fail
echo 正在启动星注，请稍候...
"python\python.exe" -I -B -X utf8 "launch.py" --gemini
if errorlevel 1 goto fail
popd
exit /b 0
:fail
echo 启动失败。请把整个文件夹解压到本机短路径，勿在压缩包内直接运行。
pause
exit /b 1
