"""Build parallel batches of server pairs with no shared hosts."""

from __future__ import annotations


def all_directed_pairs(names: list[str]) -> list[tuple[str, str]]:
    return [(src, dst) for src in names for dst in names if src != dst]


def build_batches(pairs: list[tuple[str, str]]) -> list[list[tuple[str, str]]]:
    remaining = list(pairs)
    batches: list[list[tuple[str, str]]] = []

    while remaining:
        batch: list[tuple[str, str]] = []
        used: set[str] = set()

        for pair in remaining:
            src, dst = pair
            if src in used or dst in used:
                continue
            batch.append(pair)
            used.update((src, dst))

        if not batch:
            raise RuntimeError(f"Cannot schedule remaining pairs: {remaining}")

        for pair in batch:
            remaining.remove(pair)
        batches.append(batch)

    return batches
