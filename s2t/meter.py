"""Text level meters."""

METER_FLOOR_DB = -60.0


def meter(db: float, width: int = 20) -> str:
    filled = round((1 - max(db, METER_FLOOR_DB) / METER_FLOOR_DB) * width)
    return "█" * filled + "░" * (width - filled)
