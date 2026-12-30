# Generated npm and pnpm shims

Verbatim output of the shim generators and of real pnpm installs (#3758). Each file is
the source of one whole-file template in `lintro/tools/npm_shim_templates.json`, which
`lintro/tools/core/npm_shim_parser.py` matches; anything else reads no version.
`tests/unit/tools/core/test_generated_npm_shims.py` resolves every file here and checks
that the templates list exactly these files. Do not edit them; regenerate them instead.
`.gitattributes` keeps the `.cmd` files' CRLF line endings.

| Directory                      | Source                                | Shim location        | Target script                                                       |
| ------------------------------ | ------------------------------------- | -------------------- | ------------------------------------------------------------------- |
| `npm-cmd-shim-2.1.0-local`     | `cmd-shim` 2.1.0                      | `node_modules/.bin`  | `../vue-tsc/bin/vue-tsc.js`                                         |
| `npm-cmd-shim-3.0.3-local`     | `cmd-shim` 3.0.3 (npm 6)              | `node_modules/.bin`  | `../vue-tsc/bin/vue-tsc.js`                                         |
| `npm-cmd-shim-4.1.0-local`     | `cmd-shim` 4.1.0 (npm 7)              | `node_modules/.bin`  | `../vue-tsc/bin/vue-tsc.js`                                         |
| `npm-cmd-shim-6.0.3-local`     | `cmd-shim` 6.0.3                      | `node_modules/.bin`  | `../vue-tsc/bin/vue-tsc.js`                                         |
| `npm-cmd-shim-9.0.2-local`     | `cmd-shim` 9.0.2                      | `node_modules/.bin`  | `../vue-tsc/bin/vue-tsc.js`                                         |
| `npm-cmd-shim-9.0.2-global`    | `cmd-shim` 9.0.2                      | npm prefix (Windows) | `node_modules/vue-tsc/bin/vue-tsc.js`                               |
| `pnpm-cmd-shim-4.3.0-local`    | `@zkochan/cmd-shim` 4.3.0             | `node_modules/.bin`  | `../vue-tsc/bin/vue-tsc.js`                                         |
| `pnpm-cmd-shim-5.4.1-local`    | `@zkochan/cmd-shim` 5.4.1             | `node_modules/.bin`  | `../vue-tsc/bin/vue-tsc.js`                                         |
| `pnpm-cmd-shim-6.0.0-store`    | `@zkochan/cmd-shim` 6.0.0             | `node_modules/.bin`  | `../.pnpm/vue-tsc@3.3.14_typescript@6.0.3/node_modules/vue-tsc/...` |
| `pnpm-cmd-shim-7.0.0-local`    | `@zkochan/cmd-shim` 7.0.0             | `node_modules/.bin`  | `../vue-tsc/bin/vue-tsc.js`                                         |
| `pnpm-cmd-shim-9.0.8-store`    | `@zkochan/cmd-shim` 9.0.8             | `node_modules/.bin`  | same store path                                                     |
| `pnpm-cmd-shim-*-nodepath`     | `@zkochan/cmd-shim` 4.3.0 to 9.0.8    | `node_modules/.bin`  | `../vue-tsc/bin/vue-tsc.js`, with a `nodePath` option               |
| `pnpm-8.15.9-install`          | `pnpm add -D vue-tsc@3.3.14` (pnpm 8) | `node_modules/.bin`  | `../vue-tsc/bin/vue-tsc.js`                                         |
| `pnpm-9.15.9-install`          | `pnpm add -D vue-tsc@3.3.14` (pnpm 9) | `node_modules/.bin`  | `../vue-tsc/bin/vue-tsc.js`                                         |
| `pnpm-10.34.10-install`        | `pnpm add -D vue-tsc@3.3.14` (pnpm 10)| `node_modules/.bin`  | store path                                                          |

Generator sets hold the POSIX shell script (`vue-tsc`), Windows batch file (`vue-tsc.cmd`)
and PowerShell script (`vue-tsc.ps1`); a macOS pnpm install writes only the shell script.
They were produced with Node: `require("cmd-shim")(target, shim)` for npm and
`require("@zkochan/cmd-shim").cmdShim(target, shim, { createCmdFile: true, createPwshFile: true })`
for pnpm (plus `nodePath: [...]` for the `-nodepath` sets).

Each template is its source file with CRLF turned into LF and three kinds of text replaced
by placeholders: the script path after the shim's directory token (`{{SCRIPT}}`, which must
repeat identically), `NODE_PATH` path lists (`{{NODE_PATH}}`, and `{{BATCH_PATH}}` for
cmd-shim 4.3.0's unquoted batch assignment, which admits path text only), and the path in
pnpm 9.0.8's `# cmd-shim-target=` note (`{{TARGET}}`). Environment references and
separators around a path list (`$NODE_PATH:`, `%NODE_PATH%;`) stay literal. Identical results are kept once, listing every
source in `generated_by`. Every version writes the script operand quoted whole
(`"$basedir/../x.js"`); none writes `"$basedir"/../x.js`.

The pnpm 11.29.1 and 12.31.0 shell scripts are not stored here. Their test rebuilds each
from its template (`pnpm_release`) and compares the SHA-256 of the real file.
