@SETLOCAL
@IF NOT DEFINED NODE_PATH (
  @SET "NODE_PATH=\p\node_modules\vue-tsc\node_modules;\p\node_modules\.pnpm\node_modules"
) ELSE (
  @SET "NODE_PATH=\p\node_modules\vue-tsc\node_modules;\p\node_modules\.pnpm\node_modules;%NODE_PATH%"
)
@IF EXIST "%~dp0\node.exe" (
  "%~dp0\node.exe"  "%~dp0\..\vue-tsc\bin\vue-tsc.js" %*
) ELSE (
  @SET PATHEXT=%PATHEXT:;.JS;=;%
  node  "%~dp0\..\vue-tsc\bin\vue-tsc.js" %*
)
