"""Errors that stop a command with a message for the site administrator."""


class MigrationError(Exception):
    """A failure to report to the user, without a traceback.

    ``logged`` is set once the message has been written to the command's log
    (and so already shown on stderr), so the CLI does not print it twice.
    """

    logged = False


class SettingsError(MigrationError):
    """A required setting (URL, token, working folder) is missing or invalid."""


class OrderError(MigrationError):
    """A command was run before the step it depends on succeeded."""
