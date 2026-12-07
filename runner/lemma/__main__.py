from __future__ import annotations

import sys


def _run() -> None:
    from lemma import cli

    sys.exit(cli.main())


if __name__ == "__main__":
    _run()
