"""`candig-migrate status`: print which steps are done and their result.

Reads the working folder only. Writes nothing, not even a log.
"""

from __future__ import annotations

from candig_migrate import workdir as wd
from candig_migrate.errors import SettingsError
from candig_migrate.settings import Settings


def _describe(result: wd.StepResult) -> str:
    if result.outcome is None:
        return "not run"
    text = f"{result.outcome} ({result.finished_at})"
    if result.missing_outputs:
        text += f", but outputs are missing: {', '.join(result.missing_outputs)}"
    return text


def render(settings: Settings) -> str:
    folder = settings.workdir
    if not folder.is_dir():
        raise SettingsError(f"Working folder {folder} does not exist.")

    lines = [f"Working folder: {folder}"]
    for step in wd.STEPS:
        result = wd.last_result(folder, step)
        if step == "signoff":
            # The report holds the current sign-off: re-running transform clears it,
            # so the sign-off log alone could be out of date.
            signoff = wd.read_signoff(folder)
            if signoff:
                state = f"signed off by {signoff.get('by', '?')} on {signoff.get('date', '?')}"
            elif result.outcome == wd.FAILED:
                state = f"not signed off (last attempt failed, {result.finished_at})"
            else:
                state = "not signed off"
        else:
            state = _describe(result)
        lines.append(f"  {step:<10} {state}")
    return "\n".join(lines)


def run(settings: Settings) -> None:
    print(render(settings))
