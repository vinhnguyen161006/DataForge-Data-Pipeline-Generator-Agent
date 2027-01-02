from sqlalchemy.exc import IntegrityError

UNIQUE_VIOLATION = "23505"


def violates_unique(exc: IntegrityError, constraint: str) -> bool:
    """Tell whether an asyncpg error is a unique violation of this named constraint."""
    driver_error = getattr(exc.orig, "__cause__", None)
    return (
        getattr(driver_error, "sqlstate", None) == UNIQUE_VIOLATION
        and getattr(driver_error, "constraint_name", None) == constraint
    )
