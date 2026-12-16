@SETLOCAL
@IF EXIST "%~dp0\node.exe" (
  "%~dp0\node.exe"  "%~dp0\..\.pnpm\vue-tsc@3.3.14_typescript@6.0.3\node_modules\vue-tsc\bin\vue-tsc.js" %*
) ELSE (
  @SET PATHEXT=%PATHEXT:;.JS;=;%
  node  "%~dp0\..\.pnpm\vue-tsc@3.3.14_typescript@6.0.3\node_modules\vue-tsc\bin\vue-tsc.js" %*
)
