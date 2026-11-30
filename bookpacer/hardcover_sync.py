"""Sync the local library with the signed-in Hardcover account.

Hardcover is the source of truth for which books are currently reading or
paused, and for page progress. Library due dates do not exist there, so this
module never invents or clears one that BookPacer already has.

The GraphQL fields below are the ones documented at
https://docs.hardcover.app/api/getting-started/ and the user-books, books,
editions, and reading-progress guides (checked Nov 2026):

- ``me`` returns the signed-in user (a list of ``users`` in the schema).
- ``user_books.status_id`` 2 is Currently Reading and 4 is Paused.
- ``user_book_reads.progress_pages`` is the current page.
- Page totals prefer the edition on that read (``edition.pages``), then the
  library entry's edition, then ``books.pages``.

Read-only. A missing token or a failed request leaves the JSON file alone.
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import sys
import urllib.error
import urllib.request
from typing import Any, Callable, Dict, List, Optional

from .pacing import load_data, parse_date, save_data

HARDCOVER_URL = "https://api.hardcover.app/v1/graphql"
USER_AGENT = "BookPacer (https://github.com/nscocozzo/BookPacer)"

# Documented user_books status ids.
STATUS_READING = 2
STATUS_PAUSED = 4

LIBRARY_QUERY = """
query BookPacerLibrary($limit: Int!, $offset: Int!) {
  me {
    id
    user_books(
      where: { status_id: { _in: [2, 4] } }
      order_by: { id: asc }
      limit: $limit
      offset: $offset
    ) {
      id
      book_id
      status_id
      edition_id
      edition {
        id
        pages
      }
      book {
        id
        title
        pages
        contributions(order_by: { id: asc }, limit: 20) {
          contribution
          author {
            name
          }
        }
      }
      user_book_reads(order_by: { id: desc }, limit: 10) {
        id
        progress_pages
        finished_at
        edition_id
        edition {
          id
          pages
        }
      }
    }
  }
}
"""


class HardcoverSyncError(Exception):
    """The sync could not read Hardcover. Local data must not change."""


class DueDateError(ValueError):
    """A due-date update was missing a target or used a bad date."""


def _as_int(value: Any) -> Optional[int]:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, str) and not value.strip():
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _positive_int(value: Any) -> Optional[int]:
    number = _as_int(value)
    if number is None or number <= 0:
        return None
    return number


def _authors(book: Dict[str, Any]) -> str:
    """Author names from ``contributions``, preferring the Author role."""
    contributions = book.get("contributions") or []
    if not isinstance(contributions, list):
        return ""
    authors: List[str] = []
    fallback: List[str] = []
    for item in contributions:
        if not isinstance(item, dict):
            continue
        author = item.get("author") if isinstance(item.get("author"), dict) else {}
        name = str(author.get("name") or "").strip()
        if not name:
            continue
        role = str(item.get("contribution") or "").strip().lower()
        if role == "author":
            authors.append(name)
        elif not fallback:
            fallback.append(name)
    chosen = authors or fallback
    unique: List[str] = []
    for name in chosen:
        if name not in unique:
            unique.append(name)
    return ", ".join(unique)


def _progress_and_pages(row: Dict[str, Any]) -> tuple[Optional[int], int, Optional[int]]:
    """Return ``(current_page or None, total_pages, edition_id)``.

    The read in progress is the newest ``user_book_reads`` row whose
    ``finished_at`` is null. Page totals use that read's edition first.
    """
    reads = row.get("user_book_reads") or []
    if not isinstance(reads, list):
        reads = []
    read_rows = [read for read in reads if isinstance(read, dict)]
    unfinished = [read for read in read_rows if not read.get("finished_at")]
    pool = unfinished or read_rows
    read = max(pool, key=lambda item: _as_int(item.get("id")) or 0) if pool else None

    current: Optional[int] = None
    edition_pages: Optional[int] = None
    edition_id: Optional[int] = None
    if read is not None:
        if read.get("progress_pages") is not None:
            current = max(0, _as_int(read.get("progress_pages")) or 0)
        read_edition = read.get("edition") if isinstance(read.get("edition"), dict) else {}
        edition_pages = _positive_int(read_edition.get("pages"))
        edition_id = _as_int(read_edition.get("id")) or _as_int(read.get("edition_id"))

    user_edition = row.get("edition") if isinstance(row.get("edition"), dict) else {}
    if edition_pages is None:
        edition_pages = _positive_int(user_edition.get("pages"))
    if edition_id is None:
        edition_id = _as_int(user_edition.get("id")) or _as_int(row.get("edition_id"))

    book = row.get("book") if isinstance(row.get("book"), dict) else {}
    if edition_pages is None:
        edition_pages = _positive_int(book.get("pages"))

    total = edition_pages or 0
    if current is not None and total and current > total:
        current = total
    return current, total, edition_id


def map_user_book(row: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Map one Hardcover ``user_books`` row to a sync entry.

    Returns None for statuses other than Currently Reading and Paused.
    Raises ``HardcoverSyncError`` when a row we would sync has no id or title,
    so a partial payload cannot be applied.
    """
    if not isinstance(row, dict):
        raise HardcoverSyncError("Hardcover returned a malformed user book.")
    status_id = row.get("status_id")
    if status_id not in (STATUS_READING, STATUS_PAUSED):
        return None
    book = row.get("book") if isinstance(row.get("book"), dict) else {}
    title = str(book.get("title") or "").strip()
    user_book_id = _as_int(row.get("id"))
    book_id = _as_int(row.get("book_id"))
    if book_id is None:
        book_id = _as_int(book.get("id"))
    if user_book_id is None or not title:
        raise HardcoverSyncError(
            "Hardcover user book is missing an id or title; sync aborted."
        )
    current, total, edition_id = _progress_and_pages(row)
    return {
        "hardcover_user_book_id": user_book_id,
        "hardcover_book_id": book_id,
        "hardcover_edition_id": edition_id,
        "title": title,
        "author": _authors(book),
        "total_pages": total,
        "current_page": current,
        "status": "reading" if status_id == STATUS_READING else "paused",
    }


def _due_keys(user_book_id: Optional[int], book_id: Optional[int]) -> List[str]:
    keys = []
    if user_book_id is not None:
        keys.append(f"user_book:{user_book_id}")
    if book_id is not None:
        keys.append(f"book:{book_id}")
    return keys


def _record_user_book_id(record: Dict[str, Any]) -> Optional[int]:
    return _as_int(record.get("hardcover_user_book_id"))


def _record_book_id(record: Dict[str, Any]) -> Optional[int]:
    return _as_int(record.get("hardcover_book_id"))


def _paused_user_book_id(item: Dict[str, Any]) -> Optional[int]:
    uid = _record_user_book_id(item)
    nested = item.get("book")
    if uid is None and isinstance(nested, dict):
        uid = _record_user_book_id(nested)
    return uid


def _paused_book_id(item: Dict[str, Any]) -> Optional[int]:
    bid = _record_book_id(item)
    nested = item.get("book")
    if bid is None and isinstance(nested, dict):
        bid = _record_book_id(nested)
    return bid


def _clean_due(value: Any) -> Optional[str]:
    if value is None or not str(value).strip():
        return None
    return parse_date(str(value)).isoformat()


def _remember_due(store: Dict[str, str], record: Dict[str, Any]) -> None:
    try:
        iso = _clean_due(record.get("due_date"))
    except ValueError:
        iso = None
    for key in _due_keys(_record_user_book_id(record), _record_book_id(record)):
        if iso:
            store[key] = iso
        else:
            store.pop(key, None)


def _stored_due(
    store: Dict[str, str], user_book_id: Optional[int], book_id: Optional[int]
) -> Optional[str]:
    for key in _due_keys(user_book_id, book_id):
        raw = store.get(key)
        if not raw:
            continue
        try:
            return _clean_due(raw)
        except ValueError:
            continue
    return None


def _find_by_title(
    records: List[Dict[str, Any]],
    entry: Dict[str, Any],
    skip: set[int],
    title_of: Callable[[Dict[str, Any]], str],
    author_of: Callable[[Dict[str, Any]], str],
    linked_id: Callable[[Dict[str, Any]], Optional[int]],
) -> Optional[int]:
    """Link a pre-Hardcover row once, by title, only when it has no id yet."""
    title = entry["title"].strip().lower()
    author = entry["author"].strip().lower()
    candidates = []
    for index, record in enumerate(records):
        if index in skip:
            continue
        if linked_id(record) is not None:
            continue
        if title_of(record).strip().lower() != title:
            continue
        candidates.append(index)
    if not candidates:
        return None
    if author:
        authored = [
            index
            for index in candidates
            if author_of(records[index]).strip().lower() == author
        ]
        if len(authored) == 1:
            return authored[0]
        if len(authored) > 1:
            return None
    if len(candidates) == 1:
        return candidates[0]
    return None


def _find_book_index(
    books: List[Dict[str, Any]], entry: Dict[str, Any], skip: set[int]
) -> Optional[int]:
    uid = entry["hardcover_user_book_id"]
    bid = entry["hardcover_book_id"]
    for index, book in enumerate(books):
        if index in skip:
            continue
        if _record_user_book_id(book) == uid:
            return index
    if bid is not None:
        for index, book in enumerate(books):
            if index in skip:
                continue
            if _record_book_id(book) == bid:
                return index
    return _find_by_title(
        books,
        entry,
        skip,
        lambda book: str(book.get("title") or ""),
        lambda book: str(book.get("author") or ""),
        _record_user_book_id,
    )


def _find_paused_index(
    paused: List[Dict[str, Any]], entry: Dict[str, Any], skip: set[int]
) -> Optional[int]:
    uid = entry["hardcover_user_book_id"]
    bid = entry["hardcover_book_id"]
    for index, item in enumerate(paused):
        if index in skip:
            continue
        if _paused_user_book_id(item) == uid:
            return index
    if bid is not None:
        for index, item in enumerate(paused):
            if index in skip:
                continue
            if _paused_book_id(item) == bid:
                return index
    return _find_by_title(
        paused,
        entry,
        skip,
        lambda item: str(item.get("title") or ""),
        lambda item: str(item.get("author") or ""),
        _paused_user_book_id,
    )


def _due_from_record(record: Optional[Dict[str, Any]]) -> Optional[str]:
    if not record:
        return None
    try:
        return _clean_due(record.get("due_date"))
    except ValueError:
        return None


def _fill_record(target: Dict[str, Any], entry: Dict[str, Any], due: Optional[str]) -> None:
    current = entry["current_page"]
    if current is None:
        current = int(target.get("current_page") or 0)
    total = int(entry["total_pages"] or 0)
    if total and current > total:
        current = total
    target["title"] = entry["title"]
    target["author"] = entry["author"]
    target["total_pages"] = total
    target["current_page"] = current
    target["due_date"] = due
    target["hardcover_user_book_id"] = entry["hardcover_user_book_id"]
    target["hardcover_book_id"] = entry["hardcover_book_id"]
    if entry.get("hardcover_edition_id") is not None:
        target["hardcover_edition_id"] = entry["hardcover_edition_id"]


def _new_record(entry: Dict[str, Any], due: Optional[str]) -> Dict[str, Any]:
    record: Dict[str, Any] = {
        "title": entry["title"],
        "author": entry["author"],
        "total_pages": int(entry["total_pages"] or 0),
        "current_page": 0,
        "due_date": due,
    }
    _fill_record(record, entry, due)
    if entry["current_page"] is None:
        record["current_page"] = 0
    return record


def _paused_item(record: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "title": record["title"],
        "author": record.get("author", ""),
        "pages_read": record["current_page"],
        "total_pages": record["total_pages"],
        "hardcover_user_book_id": record.get("hardcover_user_book_id"),
        "hardcover_book_id": record.get("hardcover_book_id"),
        "book": dict(record),
    }


def apply_hardcover_entries(data: Dict[str, Any], entries: List[Dict[str, Any]]) -> str:
    """Merge mapped Hardcover rows into ``data``.

    Currently Reading rows become active books. Paused rows move to
    ``to_be_continued``. Due dates already stored on a book, or saved earlier
    by ``set_due_date``, are copied onto the updated row. Books with no
    Hardcover id are left alone. Previously synced books that are no longer
    reading or paused are removed, and their due dates stay in ``due_dates``.
    """
    books = [dict(book) for book in data.get("books") or []]
    paused = [copy.deepcopy(item) for item in data.get("to_be_continued") or []]
    due_dates = {
        str(key): value
        for key, value in (data.get("due_dates") or {}).items()
        if value
    }
    used: set[int] = set()
    used_paused: set[int] = set()
    keep_books: set[int] = set()
    keep_paused: set[int] = set()
    drop_books: set[int] = set()
    drop_paused: set[int] = set()
    seen: set[int] = set()
    reading = 0
    paused_count = 0

    for entry in entries:
        if entry["hardcover_user_book_id"] in seen:
            continue
        seen.add(entry["hardcover_user_book_id"])
        book_index = _find_book_index(books, entry, used)
        paused_index = _find_paused_index(paused, entry, used_paused)
        if book_index is not None:
            used.add(book_index)
        if paused_index is not None:
            used_paused.add(paused_index)

        due = _due_from_record(books[book_index] if book_index is not None else None)
        if due is None and paused_index is not None:
            nested = paused[paused_index].get("book")
            due = _due_from_record(nested if isinstance(nested, dict) else None)
        if due is None:
            due = _stored_due(
                due_dates, entry["hardcover_user_book_id"], entry["hardcover_book_id"]
            )

        if entry["status"] == "reading":
            if book_index is None:
                books.append(_new_record(entry, due))
                book_index = len(books) - 1
                used.add(book_index)
            else:
                _fill_record(books[book_index], entry, due)
            keep_books.add(book_index)
            _remember_due(due_dates, books[book_index])
            if paused_index is not None:
                drop_paused.add(paused_index)
            reading += 1
        else:
            if book_index is not None:
                record = dict(books[book_index])
                _fill_record(record, entry, due)
                drop_books.add(book_index)
            else:
                record = _new_record(entry, due)
            item = _paused_item(record)
            _remember_due(due_dates, record)
            if paused_index is None:
                paused.append(item)
                paused_index = len(paused) - 1
                used_paused.add(paused_index)
            else:
                paused[paused_index] = item
            keep_paused.add(paused_index)
            paused_count += 1

    final_books = []
    removed = 0
    for index, book in enumerate(books):
        if index in drop_books:
            continue
        uid = _record_user_book_id(book)
        if index in keep_books or uid is None:
            final_books.append(book)
            continue
        if uid not in seen:
            _remember_due(due_dates, book)
        removed += 1

    final_paused = []
    for index, item in enumerate(paused):
        if index in drop_paused:
            continue
        uid = _paused_user_book_id(item)
        if index in keep_paused or uid is None:
            final_paused.append(item)
            continue
        if uid not in seen:
            nested = item.get("book")
            if isinstance(nested, dict):
                _remember_due(due_dates, nested)
        removed += 1

    data["books"] = final_books
    data["to_be_continued"] = final_paused
    data["due_dates"] = due_dates
    data.setdefault("settings", {})
    return (
        f"Hardcover sync: {reading} currently reading, "
        f"{paused_count} paused, {removed} removed."
    )


def _graphql(
    token: str,
    query: str,
    variables: Dict[str, Any],
    urlopen: Callable[..., Any],
) -> Dict[str, Any]:
    body = json.dumps({"query": query, "variables": variables}).encode("utf-8")
    request = urllib.request.Request(
        HARDCOVER_URL,
        data=body,
        headers={
            "authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
        },
        method="POST",
    )
    try:
        with urlopen(request, timeout=30) as response:
            raw = response.read()
            status = getattr(response, "status", 200)
    except urllib.error.HTTPError as exc:
        raise HardcoverSyncError(f"Hardcover API returned HTTP {exc.code}") from exc
    except urllib.error.URLError as exc:
        raise HardcoverSyncError(f"Hardcover API unreachable: {exc.reason}") from exc
    except TimeoutError as exc:
        raise HardcoverSyncError("Hardcover API timed out") from exc
    except OSError as exc:
        raise HardcoverSyncError(f"Hardcover API unreachable: {exc}") from exc
    if status not in (200, 201):
        raise HardcoverSyncError(f"Hardcover API returned HTTP {status}")
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HardcoverSyncError("Hardcover API returned invalid JSON") from exc
    if not isinstance(payload, dict):
        raise HardcoverSyncError("Hardcover API returned an unexpected payload")
    errors = payload.get("errors")
    if errors:
        message = "GraphQL error"
        if isinstance(errors, list) and errors and isinstance(errors[0], dict):
            message = str(errors[0].get("message") or message)
        raise HardcoverSyncError(f"Hardcover GraphQL error: {message[:200]}")
    data = payload.get("data")
    if not isinstance(data, dict):
        raise HardcoverSyncError("Hardcover API response did not include data")
    return data


def _current_user(data: Dict[str, Any]) -> Dict[str, Any]:
    # The schema types ``me`` as a list. The getting-started example selects
    # it like an object, so accept both shapes.
    me = data.get("me")
    if isinstance(me, list):
        if not me or not isinstance(me[0], dict):
            raise HardcoverSyncError("Hardcover did not return the current user")
        return me[0]
    if isinstance(me, dict):
        return me
    raise HardcoverSyncError("Hardcover did not return the current user")


def fetch_library(
    token: str,
    *,
    urlopen: Optional[Callable[..., Any]] = None,
    page_size: int = 100,
) -> List[Dict[str, Any]]:
    """Read Currently Reading and Paused books. Does not touch local data."""
    if urlopen is None:
        urlopen = urllib.request.urlopen
    if page_size < 1:
        page_size = 100
    rows: List[Dict[str, Any]] = []
    offset = 0
    while True:
        payload = _graphql(
            token,
            LIBRARY_QUERY,
            {"limit": page_size, "offset": offset},
            urlopen,
        )
        batch = _current_user(payload).get("user_books")
        if not isinstance(batch, list):
            raise HardcoverSyncError("Hardcover response did not include user_books")
        rows.extend(batch)
        if len(batch) < page_size:
            return rows
        offset += page_size
        if offset >= 5000:
            raise HardcoverSyncError(
                "Hardcover library is larger than BookPacer will sync in one run"
            )


def sync_hardcover_into(
    data: Dict[str, Any],
    *,
    token: Optional[str] = None,
    urlopen: Optional[Callable[..., Any]] = None,
    page_size: int = 100,
) -> Optional[str]:
    """Refresh ``data`` from Hardcover.

    Returns a one-line summary, or None when ``HARDCOVER_API_TOKEN`` is unset.
    Raises ``HardcoverSyncError`` before changing ``data`` when the API cannot
    be read.
    """
    if token is None:
        token = os.environ.get("HARDCOVER_API_TOKEN", "")
    token = token.strip()
    if not token:
        return None
    rows = fetch_library(token, urlopen=urlopen, page_size=page_size)
    entries = []
    for row in rows:
        mapped = map_user_book(row)
        if mapped is not None:
            entries.append(mapped)
    return apply_hardcover_entries(data, entries)


def _id_label(user_book_id: Optional[int], book_id: Optional[int]) -> str:
    parts = []
    if user_book_id is not None:
        parts.append(f"user book {user_book_id}")
    if book_id is not None:
        parts.append(f"book {book_id}")
    return " / ".join(parts)


def _write_due_keys(
    data: Dict[str, Any],
    iso: Optional[str],
    user_book_id: Optional[int],
    book_id: Optional[int],
) -> None:
    store = data.get("due_dates")
    if not isinstance(store, dict):
        store = {}
        data["due_dates"] = store
    for key in _due_keys(user_book_id, book_id):
        if iso:
            store[key] = iso
        else:
            store.pop(key, None)


def _due_targets(
    data: Dict[str, Any],
    user_book_id: Optional[int],
    book_id: Optional[int],
    title: str,
) -> List[Dict[str, Any]]:
    def matches(record: Dict[str, Any]) -> bool:
        if user_book_id is not None and _record_user_book_id(record) == user_book_id:
            return True
        if book_id is not None and _record_book_id(record) == book_id:
            return True
        return False

    found: List[Dict[str, Any]] = []
    if user_book_id is not None or book_id is not None:
        for book in data.get("books") or []:
            if matches(book):
                found.append(book)
        for item in data.get("to_be_continued") or []:
            nested = item.get("book") if isinstance(item.get("book"), dict) else None
            probe = nested or item
            if matches(probe) or matches(item):
                if nested is None:
                    nested = {
                        "title": item.get("title", ""),
                        "author": item.get("author", ""),
                        "current_page": item.get("pages_read", 0),
                        "total_pages": item.get("total_pages", 0),
                        "due_date": None,
                        "hardcover_user_book_id": item.get("hardcover_user_book_id"),
                        "hardcover_book_id": item.get("hardcover_book_id"),
                    }
                    item["book"] = nested
                found.append(nested)
        if found:
            return found

    if not title:
        return []
    title_matches: List[Dict[str, Any]] = []
    for book in data.get("books") or []:
        if str(book.get("title") or "").strip().lower() == title.lower():
            title_matches.append(book)
    for item in data.get("to_be_continued") or []:
        if str(item.get("title") or "").strip().lower() != title.lower():
            continue
        nested = item.get("book") if isinstance(item.get("book"), dict) else None
        if nested is None:
            nested = {
                "title": item.get("title", ""),
                "author": item.get("author", ""),
                "current_page": item.get("pages_read", 0),
                "total_pages": item.get("total_pages", 0),
                "due_date": None,
            }
            item["book"] = nested
        title_matches.append(nested)
    return title_matches


def set_due_date(
    data: Dict[str, Any],
    due_date: Optional[str],
    *,
    title: Optional[str] = None,
    user_book_id: Any = None,
    book_id: Any = None,
) -> str:
    """Set or clear a due date without waiting for Hardcover.

    An id that is not in the file yet is stored under ``due_dates`` and
    applied on the next sync. ``due_date`` empty clears the date.
    """
    iso: Optional[str]
    if due_date and str(due_date).strip():
        try:
            iso = parse_date(str(due_date)).isoformat()
        except ValueError as exc:
            raise DueDateError("due_date must be YYYY-MM-DD.") from exc
    else:
        iso = None

    uid = _as_int(user_book_id)
    bid = _as_int(book_id)
    title_norm = (title or "").strip()
    if uid is None and bid is None and not title_norm:
        raise DueDateError("Provide a title, user_book_id, or book_id.")
    if user_book_id not in (None, "") and uid is None:
        raise DueDateError("user_book_id must be a number.")
    if book_id not in (None, "") and bid is None:
        raise DueDateError("book_id must be a number.")

    data.setdefault("books", [])
    data.setdefault("to_be_continued", [])
    targets = _due_targets(data, uid, bid, title_norm)
    if not targets:
        if uid is None and bid is None:
            raise LookupError(f"No book found matching {title_norm!r}.")
        _write_due_keys(data, iso, uid, bid)
        label = _id_label(uid, bid)
        if iso:
            return (
                f"Saved due date {iso} for Hardcover {label}. "
                "It will apply on the next sync."
            )
        return f"Cleared the saved due date for Hardcover {label}."

    if title_norm and uid is None and bid is None and len(targets) > 1:
        raise DueDateError(
            f"Multiple books match {title_norm!r}. Pass user_book_id or book_id."
        )

    names = []
    for target in targets:
        target["due_date"] = iso
        _write_due_keys(
            data,
            iso,
            _record_user_book_id(target) if uid is None else uid,
            _record_book_id(target) if bid is None else bid,
        )
        _write_due_keys(data, iso, _record_user_book_id(target), _record_book_id(target))
        names.append(str(target.get("title") or title_norm or "book"))
    _write_due_keys(data, iso, uid, bid)
    label = ", ".join(names)
    if iso:
        return f"{label}: due {iso}."
    return f"{label}: due date cleared."


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m bookpacer.hardcover_sync",
        description=(
            "Replace BookPacer progress with the signed-in Hardcover library. "
            "Currently Reading becomes the active list. Paused becomes "
            "To Be Continued. Existing due dates are kept."
        ),
    )
    parser.add_argument(
        "--data-path",
        help="Optional path to the BookPacer JSON file.",
    )
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    data = load_data(args.data_path)
    try:
        summary = sync_hardcover_into(data)
    except HardcoverSyncError as exc:
        print(f"Hardcover sync skipped: {exc}", file=sys.stderr)
        return 1
    if summary is None:
        print(
            "Hardcover sync skipped: HARDCOVER_API_TOKEN is not set.",
            file=sys.stderr,
        )
        return 1
    save_data(data, args.data_path)
    print(summary)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
