import datetime as dt

def fresh_deadline(pub, now):
    """Use publication time, never discovery time, to qualify a new opening."""
    try:
        posted=dt.datetime.fromisoformat(pub).timestamp()
    except (ValueError,TypeError,OverflowError):
        return 0
    return posted+900 if -60 <= now-posted < 900 else 0


def is_new(v, now):
    return bool(v and v.get("_fast_until",0)>now and fresh_deadline(v.get("pub"),now)>now)


def publication_timestamp(raw):
    """Precision telemetry only; never change the minute-level repost key."""
    try:
        stamp=dt.datetime.fromisoformat(raw)
        return stamp.timestamp() if stamp.tzinfo is not None else None
    except (ValueError,TypeError,OverflowError,OSError):
        return None
