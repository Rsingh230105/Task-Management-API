from datetime import datetime, timezone


def utc_now() -> datetime:
    # SQLite stores this naive datetime as UTC.
    return datetime.now(timezone.utc).replace(tzinfo=None)
