from __future__ import annotations


def _run() -> None:
    from lemma import cli  # arrives in a later task

    cli.main()


if __name__ == "__main__":
    _run()
