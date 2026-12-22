"""Entry point for the Lintro CLI."""

import sys

from lintro.utils.fd_exec import LAUNCH_ARG, record_compiled_entry
from lintro.utils.fd_exec import main as fd_exec

if __name__ == "__main__":
    # Nuitka defines __compiled__ in this compiled entry module only; the
    # rest of lintro ships as bytecode. It names the payload binary the
    # Trivy launcher (#423) re-enters.
    record_compiled_entry(globals().get("__compiled__"))
    # A binary started as the Trivy launcher runs nothing else, so it is
    # checked before the CLI is imported.
    if len(sys.argv) > 1 and sys.argv[1] == LAUNCH_ARG:
        fd_exec(sys.argv[1:])

    from lintro.cli import main

    main()
