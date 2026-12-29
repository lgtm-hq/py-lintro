"""Resolve the newly published action wheel against the release gate's hashes."""

from __future__ import annotations

import json
import os
import re
import subprocess  # nosec B404 - fixed arguments to the checksum-verified uv binary
import sys
import time
from pathlib import Path

_BACKOFF = (5, 10, 20, 30, 30, 30)
_BUDGET = 150
_TARGET = (
    "--only-binary",
    ":all:",
    "--python-version",
    "3.14",
    "--python-platform",
    "x86_64-unknown-linux-gnu",
)


def _approved(version: str, hashes: object) -> tuple[str, set[str]]:
    """Require the universal wheel and allow only this release's source hash too."""
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        raise ValueError("expected an exact stable Lintro version")
    wheel = f"lintro-{version}-py3-none-any.whl"
    source = f"lintro-{version}.tar.gz"
    if (
        not isinstance(hashes, dict)
        or set(hashes) != {wheel, source}
        or not all(
            isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value)
            for value in hashes.values()
        )
    ):
        raise ValueError(f"invalid release manifest hashes for {wheel}")
    return hashes[wheel], set(hashes.values())


def _check_lock(lock: str, pin: str, wheel: str, allowed: set[str]) -> None:
    """Check the exact requirement, including uv's optional source archive hash."""
    entries = [
        line.split()
        for line in lock.replace("\\\n", "").splitlines()
        if line.startswith("lintro==")
    ]
    if len(entries) != 1 or entries[0][0] != pin:
        raise ValueError(f"expected exactly one {pin} in the compiled lock")
    hashes = set(entries[0][1:])
    if f"--hash=sha256:{wheel}" not in hashes or not hashes.issubset(
        {f"--hash=sha256:{digest}" for digest in allowed},
    ):
        raise ValueError(f"{pin} hashes disagree with the release manifest")


def compile_lock(uv: Path, assets: Path, version: str, hashes: object) -> None:
    """Stage a lock only after uv verifies the exact wheel and resolves its deps."""
    wheel, allowed = _approved(version, hashes)
    pin = f"lintro=={version}"
    missing = (
        f"there is no version of {pin} and you require {pin},",
        f"{pin} has no usable wheels and you require {pin},",
    )
    command = [str(uv), "--no-config", "--no-python-downloads", "--no-cache", "pip"]
    # Install into an unused directory to verify actual bytes, not just index
    # metadata. Neither this wheel nor its dependencies are executed.
    verify = [
        "install",
        *_TARGET,
        "--no-deps",
        "--require-hashes",
        "--target",
        str(assets / "wheel-check"),
        "-r",
        "-",
    ]
    compile_args = ["compile", *_TARGET, "--no-header", "--generate-hashes", "-"]
    deadline = time.monotonic() + _BUDGET
    delays = iter(_BACKOFF)

    def resolve(args: list[str], requirement: str) -> str:
        """Run one uv operation within the shared propagation budget."""
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"timed out resolving {pin}")
            try:
                result = subprocess.run(  # nosec B603 - verified uv, no shell
                    [*command, *args],
                    input=requirement + "\n",
                    text=True,
                    capture_output=True,
                    timeout=remaining,
                    check=False,
                )
            except subprocess.TimeoutExpired as exc:
                if exc.stderr:
                    print(exc.stderr.decode(errors="replace"), file=sys.stderr)
                raise TimeoutError(f"timed out resolving {pin}") from exc
            if result.returncode == 0:
                return result.stdout
            print(result.stderr, file=sys.stderr)
            message = " ".join(result.stderr.split())
            if not any(reason in message for reason in missing):
                raise RuntimeError(f"uv failed while resolving {pin}")
            delay = next(delays, None)
            if delay is None or time.monotonic() + delay >= deadline:
                raise TimeoutError(f"{pin} wheel still unavailable on the index")
            print(f"Waiting {delay}s for the {pin} wheel", file=sys.stderr)
            time.sleep(delay)

    resolve(verify, f"{pin} --hash=sha256:{wheel}")
    lock = resolve(compile_args, pin)
    _check_lock(lock, pin, wheel, allowed)
    (assets / "requirements.txt").write_text(lock, encoding="utf-8")


if __name__ == "__main__":
    compile_lock(
        uv=Path(sys.argv[1]),
        assets=Path(os.environ["ACTION_RUNTIME_ASSETS"]),
        version=os.environ["GITHUB_REF_NAME"].removeprefix("v").split("+")[0],
        hashes=json.loads(os.environ["RELEASE_DIST_HASHES"]),
    )
