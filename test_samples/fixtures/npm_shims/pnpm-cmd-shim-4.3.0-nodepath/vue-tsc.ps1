#!/usr/bin/env pwsh
$basedir=Split-Path $MyInvocation.MyCommand.Definition -Parent

$exe=""
$env_node_path=$env:NODE_PATH
$env:NODE_PATH="\p\node_modules\vue-tsc\node_modules;\p\node_modules\.pnpm\node_modules"
if ($PSVersionTable.PSVersion -lt "6.0" -or $IsWindows) {
  # Fix case when both the Windows and Linux builds of Node
  # are installed in the same directory
  $exe=".exe"
} else {
  $env:NODE_PATH="/p/node_modules/vue-tsc/node_modules:/p/node_modules/.pnpm/node_modules"
}
$ret=0
if (Test-Path "$basedir/node$exe") {
  # Support pipeline input
  if ($MyInvocation.ExpectingInput) {
    $input | & "$basedir/node$exe"  "$basedir/../vue-tsc/bin/vue-tsc.js" $args
  } else {
    & "$basedir/node$exe"  "$basedir/../vue-tsc/bin/vue-tsc.js" $args
  }
  $ret=$LASTEXITCODE
} else {
  # Support pipeline input
  if ($MyInvocation.ExpectingInput) {
    $input | & "node$exe"  "$basedir/../vue-tsc/bin/vue-tsc.js" $args
  } else {
    & "node$exe"  "$basedir/../vue-tsc/bin/vue-tsc.js" $args
  }
  $ret=$LASTEXITCODE
}
$env:NODE_PATH=$env_node_path
exit $ret
