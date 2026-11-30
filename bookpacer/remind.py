"""Send the daily BookPacer Discord reminder.

Run from a scheduler (cron, systemd, GitHub Actions, ...) once a day::

    python -m bookpacer.remind

The command syncs from Hardcover first when ``HARDCOVER_API_TOKEN`` is set,
then sends the reminder. If Hardcover is down or the token is missing, the
JSON file is left as it is and the reminder still goes out from that data.

The webhook URL is read from the saved settings, or from the
``DISCORD_WEBHOOK_URL`` environment variable.
"""

from __future__ import annotations

import argparse
import os
import sys
from typing import List, Optional

from .hardcover_sync import HardcoverSyncError, sync_hardcover_into
from .pacing import load_data, save_data, send_discord_reminder


def _sync_and_save(data: dict) -> None:
    try:
        summary = sync_hardcover_into(data)
    except HardcoverSyncError as exc:
        print(f"Hardcover sync skipped: {exc}", file=sys.stderr)
        return
    if summary is None:
        print(
            "Hardcover sync skipped: HARDCOVER_API_TOKEN is not set.",
            file=sys.stderr,
        )
        return
    save_data(data)
    print(summary)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m bookpacer.remind",
        description="Sync from Hardcover, then send the Discord reading reminder.",
    )
    parser.add_argument(
        "--no-sync",
        action="store_true",
        help="Send the reminder from the data file without calling Hardcover.",
    )
    args = parser.parse_args(argv)

    data = load_data()
    if not args.no_sync:
        _sync_and_save(data)

    webhook_url = os.environ.get("DISCORD_WEBHOOK_URL") or data["settings"].get(
        "webhook_url", ""
    )
    if not webhook_url:
        print(
            "No Discord webhook configured. Set it in the web UI or via the "
            "DISCORD_WEBHOOK_URL environment variable.",
            file=sys.stderr,
        )
        return 1
    try:
        send_discord_reminder(webhook_url, data["books"])
    except (ValueError, RuntimeError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(f"Reminder sent for {len(data['books'])} book(s).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
