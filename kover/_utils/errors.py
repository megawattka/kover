from asyncio import CancelledError


def raise_exceptions(errors: list[BaseException]) -> None:
    for error in errors:
        if isinstance(error, CancelledError):
            for failure in errors:
                if failure is not error:
                    error.add_note(f"Session cleanup also failed: {failure!r}")
            raise error

    if len(errors) == 1:
        raise errors[0]

    if errors:
        msg = "Failed to end sessions"
        raise BaseExceptionGroup(msg, errors)
