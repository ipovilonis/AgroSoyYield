from datetime import datetime, timedelta, timezone


def argentina_today():
    """Keep campaign dates consistent on local computers and UTC-hosted containers."""
    return datetime.now(timezone(timedelta(hours=-3))).date()
