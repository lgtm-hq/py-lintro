"""Start markdownlint-cli2 so that a check cannot rewrite a file (#3974).

The ``markdownlint-cli2`` binary obeys a project's ``"fix": true`` and extra
``"globs"``, and no flag turns fixing off. It only wraps the package's exported
``main``, so ``node`` calls that function instead, as the binary does but with
the two controls the binary does not offer. Output and exit codes are the same.
"""

from __future__ import annotations

import re
import shutil
from collections.abc import Sequence
from pathlib import Path

from lintro.tools.core.node_fallback import registry_fallback_spec
from lintro.tools.core.npm_package_version import (
    locate_executable,
    resolve_npm_package_json,
)
from lintro.tools.core.npm_shim_parser import read_head

#: In order:
#:
#: - Project code that ends the process early must not look like a clean run.
#: - A registry runner puts the package it provides first on ``PATH``.
#: - ``noGlobs`` drops a project's negated globs too, so they are passed on. As
#:   arguments CLI2 would turn some of their backslashes into slashes with
#:   ``replace``, which here returns the glob as the configuration wrote it.
#: - ``optionsOverride`` is merged last into every directory's options. Project
#:   formatters may write a report, so only the package's default one runs.
_SOURCE: str = r"""
import fs from "node:fs";
import path from "node:path";
import { createRequire } from "node:module";
import { pathToFileURL } from "node:url";
import { format, stripVTControlCharacters } from "node:util";
const load = (file) => import(pathToFileURL(file).href);
const logMessage = (text) => console.log(stripVTControlCharacters(text));
const logError = (text) => console.error(stripVTControlCharacters(text));
let isFinished = false;
process.on("exit", () => {
  if (isFinished) return;
  logError("markdownlint-cli2 stopped before it finished");
  process.exitCode = 2;
});
try {
  const [source, ...argv] = process.argv.slice(process.argv.indexOf("--help") + 1);
  const manifest = path.isAbsolute(source) ? source : process.env.PATH
    .split(path.delimiter)
    .map((bin) => path.join(bin, "../markdownlint-cli2/package.json"))
    .find((file) => fs.existsSync(file));
  const require = createRequire(fs.realpathSync(manifest));
  const { main } = await load(require.resolve("markdownlint-cli2"));
  const config = ["jsonc", "yaml", "cjs", "mjs"]
    .map((kind) => path.resolve(`.markdownlint-cli2.${kind}`))
    .find((file) => fs.existsSync(file));
  const kind = path.extname(config ?? "").slice(1);
  const parse = async () => (
    await load(require.resolve(`markdownlint-cli2/parsers/${kind}`))
  ).default(fs.readFileSync(config, "utf8"));
  const options = !config ? {}
    : kind.endsWith("js") ? (await load(config)).default : await parse();
  const negated = (options?.globs ?? []).filter((glob) => glob.startsWith("!"))
    .map((glob) => Object.assign(new String(glob), { replace: () => glob }));
  const writeFile = () => { throw new Error("lintro refused a write in a check"); };
  process.exitCode = await main({
    argv: [...argv, ...negated],
    noGlobs: true,
    optionsOverride: {
      fix: false,
      outputFormatters: [[require("markdownlint-cli2-formatter-default")]],
    },
    fs: { ...fs, promises: { ...fs.promises, writeFile } },
    logMessage,
    logError,
  });
} catch (error) {
  logError(format("%O", error));
  process.exitCode = 2;
}
isFinished = true;
"""

#: One line, because a failure report quotes the whole command.
_SCRIPT: str = " ".join(_SOURCE.split())

#: ``--help`` is for a runner that starts the binary after all: the binary then
#: prints its help before it reads any configuration or file.
_NODE_ARGS: tuple[str, ...] = (
    "--input-type=module",
    "--eval",
    _SCRIPT,
    "lintro",
    "--help",
)


def _launcher_node(executable: str) -> str | None:
    """Find the ``node`` a launcher starts when there is none on ``PATH``.

    Args:
        executable: The installed launcher.

    Returns:
        The absolute path its first line names. A bare ``node`` when the
        launcher would find none either, and None when that is not certain:
        another interpreter, or a shell shim with a ``node`` beside it.
    """
    launcher = Path(executable).resolve()
    first = (read_head(launcher) or b"").split(b"\n", 1)[0].decode(errors="replace")
    named = re.fullmatch(r"#!\s*(/\S+/node)\s*", first)
    if named:
        return named[1] if Path(named[1]).is_file() else "node"
    beside = (Path(executable).with_name("node"), launcher.with_name("node"))
    is_shim = first.endswith("/sh") and not any(path.exists() for path in beside)
    return "node" if is_shim or first.endswith(" node") else None


def read_only_command(command: Sequence[str]) -> list[str] | None:
    """Replace a resolved markdownlint-cli2 command by a read-only one.

    Args:
        command: The resolved command, as the version gate checked it.

    Returns:
        The command to append options and :func:`target` paths to, or None
        when its package or its interpreter cannot be found. It starts with a
        bare ``node`` when the launcher itself would find none.
    """
    node = shutil.which("node")
    spec = registry_fallback_spec(command)
    if spec is not None:
        # npx's shape ends in the binary's name; bunx's names only the spec.
        is_npx = command[0] == "npx"
        runner = command[:-1] if is_npx else [command[0], "--package", spec]
        # bunx provides Bun as ``node`` on a machine without Node.js.
        return [*runner, node or "node", *_NODE_ARGS, "PATH"]
    executable = locate_executable(command)
    if executable is None:
        return None
    manifest = resolve_npm_package_json(executable, "markdownlint-cli2")
    node = node or _launcher_node(executable)
    if manifest is None or node is None:
        return None
    return [node, *_NODE_ARGS, str(manifest)]


def target(path: str) -> str:
    """Name one file for markdownlint-cli2.

    It applies all of a project's exclusions to glob patterns, but only some to
    its literal ``:path`` form, so that is used only for a name that could be
    read as a pattern.

    Args:
        path: Path relative to the working directory.

    Returns:
        The argument that selects exactly this file.
    """
    return path if re.fullmatch(r"[\w./ -]+", path) else f":{path}"
