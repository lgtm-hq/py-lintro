@SET NODE_PATH=\p\node_modules\vue-tsc\node_modules;\p\node_modules\.pnpm\node_modules
@IF EXIST "%~dp0\node.exe" (
  "%~dp0\node.exe"  "%~dp0\..\vue-tsc\bin\vue-tsc.js" %*
) ELSE (
  @SETLOCAL
  @SET PATHEXT=%PATHEXT:;.JS;=;%
  node  "%~dp0\..\vue-tsc\bin\vue-tsc.js" %*
)