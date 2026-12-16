@echo off
cd /d "%~dp0"
where node >nul 2>&1 || (echo Install Node.js 24 LTS or 22.19+ first. & pause & exit /b 1)
node build.mjs && call npm ci && call npm test && call npm run setup
pause
