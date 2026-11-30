"""Set a library due date on a BookPacer book.

Hardcover does not store due dates. A loan assistant (or you) can record one
here; the next Hardcover sync keeps it.

Examples::

    python -m bookpacer.due --user-book-id 12345 --due-date 2026-12-15
    python -m bookpacer.due --book-id 678 --due-date 2026-12-15
    python -m bookpacer.due --title "The Midnight Library" --due-date 2026-12-15
    python -m bookpacer.due --user-book-id 12345 --clear
"""

from __future__ import annotations

import argparse
import sys
from typing import List, Optional

from .hardcover_sync import DueDateError, set_due_date
from .pacing import load_data, save_data


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m bookpacer.due",
        description="Set or clear a BookPacer due date. Hardcover ids are preferred.",
    )
    parser.add_argument("--title", help="Book title, case-insensitive.")
    parser.add_argument(
        "--user-book-id",
        help="Hardcover user_books.id for this library entry.",
    )
    parser.add_argument("--book-id", help="Hardcover books.id (the catalog id).")
    when = parser.add_mutually_exclusive_group(required=True)
    when.add_argument("--due-date", help="Due date, YYYY-MM-DD.")
    when.add_argument(
        "--clear",
        action="store_true",
        help="Remove the due date. The book stays, with progress only.",
    )
    parser.add_argument("--data-path", help="Optional path to the BookPacer JSON file.")
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    data = load_data(args.data_path)
    try:
        message = set_due_date(
            data,
            None if args.clear else args.due_date,
            title=args.title,
            user_book_id=args.user_book_id,
            book_id=args.book_id,
        )
    except DueDateError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except LookupError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    save_data(data, args.data_path)
    print(message)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
