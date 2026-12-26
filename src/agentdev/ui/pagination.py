"""Pure Python pagination helpers for the Control Plane UI (zero Streamlit imports)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import TypeVar

PAGE_SIZE_OPTIONS: tuple[int, ...] = (10, 25, 50, 100)
T = TypeVar("T")


@dataclass(frozen=True)
class PageMeta:
    """Computed pagination window and totals for any table or list view."""

    page: int
    page_size: int
    total_items: int
    total_pages: int
    offset: int
    start_item: int
    end_item: int


def compute_page_meta(
    total_items: int,
    *,
    page: int = 1,
    page_size: int = 25,
) -> PageMeta:
    """Compute clamped pagination metadata for `total_items`."""
    safe_total = max(0, total_items)
    safe_size = max(1, page_size)
    total_pages = max(1, (safe_total + safe_size - 1) // safe_size)
    clamped_page = max(1, min(page, total_pages))
    offset = (clamped_page - 1) * safe_size
    start_item = offset + 1 if safe_total > 0 else 0
    end_item = min(offset + safe_size, safe_total)
    return PageMeta(
        page=clamped_page,
        page_size=safe_size,
        total_items=safe_total,
        total_pages=total_pages,
        offset=offset,
        start_item=start_item,
        end_item=end_item,
    )


def paginate_sequence(
    items: Sequence[T],
    *,
    page: int = 1,
    page_size: int = 25,
) -> tuple[list[T], PageMeta]:
    """Slice an in-memory sequence returning `(page_items, meta)`."""
    meta = compute_page_meta(len(items), page=page, page_size=page_size)
    return list(items[meta.offset : meta.offset + meta.page_size]), meta
