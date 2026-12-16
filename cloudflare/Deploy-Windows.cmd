@echo off
cd /d "%~dp0"
where node >nul 2>&1 || (echo Install Node.js 22 or 24 LTS first. & pause & exit /b 1)
node build.mjs && call npm ci && call npm test && call npm run setup
pause
