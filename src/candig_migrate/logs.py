"""Per-command logging.

Each run of a command appends to ``<command>_log.txt`` in the working folder and
ends with a ``RESULT: succeeded`` or ``RESULT: failed`` line. ``workdir.py``
reads that line to decide whether the step succeeded. Messages are also shown
on stderr.
"""

from __future__ import annotations

import logging
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from candig_migrate import __version__
from candig_migrate.errors import MigrationError
from candig_migrate.workdir import FAILED, SUCCEEDED, log_path

FILE_FORMAT = "%(asctime)s %(levelname)s %(message)s"
DATE_FORMAT = "%Y-%m-%d %H:%M:%S"


@contextmanager
def command_log(
    workdir: Path, command: str, capture: tuple[str, ...] = ()
) -> Iterator[logging.Logger]:
    """Log one run of ``command`` and record whether it succeeded.

    A MigrationError raised inside is logged as the reason for failure and
    re-raised with ``logged`` set. Any other exception is logged with its
    traceback and re-raised.

    ``capture`` names other loggers (such as the download client's) whose
    messages also go to the log file; their warnings and errors are also shown
    on stderr.
    """
    logger = logging.getLogger(f"candig_migrate.{command}")
    logger.setLevel(logging.INFO)
    logger.propagate = False

    file_handler = logging.FileHandler(log_path(workdir, command), encoding="utf-8")
    file_handler.setFormatter(logging.Formatter(FILE_FORMAT, DATE_FORMAT))
    stream_handler = logging.StreamHandler(sys.stderr)
    stream_handler.setFormatter(logging.Formatter("%(message)s"))
    logger.addHandler(file_handler)
    logger.addHandler(stream_handler)

    warning_handler = logging.StreamHandler(sys.stderr)
    warning_handler.setLevel(logging.WARNING)
    warning_handler.setFormatter(logging.Formatter("%(levelname)s (%(name)s): %(message)s"))
    captured = []
    for name in capture:
        other = logging.getLogger(name)
        captured.append((other, other.level, other.propagate))
        other.setLevel(logging.INFO)
        other.propagate = False
        other.addHandler(file_handler)
        other.addHandler(warning_handler)

    logger.info("START candig-migrate %s (version %s)", command, __version__)
    try:
        yield logger
    except MigrationError as e:
        logger.error("error: %s", e)
        logger.info("RESULT: %s", FAILED)
        e.logged = True
        raise
    except BaseException:
        logger.exception("Unexpected error")
        logger.info("RESULT: %s", FAILED)
        raise
    else:
        logger.info("RESULT: %s", SUCCEEDED)
    finally:
        for other, level, propagate in captured:
            other.removeHandler(file_handler)
            other.removeHandler(warning_handler)
            other.setLevel(level)
            other.propagate = propagate
        for handler in (file_handler, stream_handler):
            logger.removeHandler(handler)
        for handler in (file_handler, stream_handler, warning_handler):
            handler.close()
