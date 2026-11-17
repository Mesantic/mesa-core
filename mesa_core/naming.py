# ------------------------------------------------------------------------
# mesa-core (c) 2026 Mesantic LLC. MIT License (see LICENSE).
# MESA(tm) and Mesantic(tm) are trademarks of Mesantic LLC.
# ------------------------------------------------------------------------
"""naming.py — one place that knows what a model name means.

SPEC_117 S1A. Before this module, the codebase asked ``name.endswith("Raw")``
in a dozen places. That is wrong twice over: the zoos name their raws
``raw_order`` (prefix, not suffix), and a column called ``OrderRaw`` on some
other entity would match a suffix test that never looked at lineage.

Everything here is pure and case-insensitive through :func:`norm`, so
``OrderItem`` and ``order_item`` are the same entity.

The rule the rest of the codebase follows: **key on lineage, never on a name
suffix.** These helpers resolve a *model name* to an *entity name*; they never
decide whether two columns are related. That question is answered by following
``ref()`` and ``source()`` edges.
"""
from __future__ import annotations

__all__ = [
    "norm",
    "entity_of_raw_model",
    "entity_of_wide_model",
    "entity_of_combiner_model",
    "is_raw_model",
    "is_wide_model",
    "is_combiner_model",
    "is_view_model",
    "snake",
]


def norm(name: str) -> str:
    """Lowercase and strip underscores, so ``OrderItem`` == ``order_item``.

    This is the comparison key for every entity-name match in mesa-core. It is
    deliberately lossy: two entities whose names differ only by case or
    underscores are the same entity, and treating them as different is how a
    check ends up silently matching nothing.
    """
    return (name or "").lower().replace("_", "")


def snake(name: str) -> str:
    """``OrderItem`` -> ``order_item``. Used for generated file names.

    A run of capitals is one word, so ``LineItem`` -> ``line_item`` but
    ``Lineitem`` -> ``lineitem``. That distinction matters: the zoos name the
    entity ``LineItem`` in the metric folder and ``raw_lineitem`` in the raw
    file, and both have to resolve to the same thing. Callers that need to
    match a ref() should compare through :func:`norm`, which ignores the
    underscore entirely — this function is for producing a name, not matching
    one.
    """
    out: list[str] = []
    for i, ch in enumerate(name or ""):
        if ch.isupper() and i and not name[i - 1].isupper():
            out.append("_")
        out.append(ch.lower())
    return "".join(out)


def _camel_suffix(name: str, suffix: str) -> str | None:
    """Strip ``suffix`` from ``name`` only when it sits on a CamelCase boundary.

    This is the guard that stops a bare suffix test from eating ordinary words.
    ``OrderRaw`` ends with ``Raw`` and the character before it is a lowercase
    letter, so the boundary is real and the entity is ``Order``. ``Withdraw``
    also ends with ``raw``, but the ``r`` is lowercase — there is no boundary,
    and treating it as an entity called ``Withd`` is nonsense.

    The rule: the suffix must start with an uppercase letter and be preceded by
    a lowercase letter or a digit. That is the CamelCase convention every model
    in the product follows.
    """
    if not name.endswith(suffix) or len(name) <= len(suffix):
        return None
    before = name[-len(suffix) - 1]
    if not (before.islower() or before.isdigit()):
        return None
    return name[: -len(suffix)]


def entity_of_raw_model(name: str) -> str | None:
    """Resolve a raw model name to its entity, or None if it isn't a raw.

    Handles both naming styles the product actually contains:

        OrderRaw   -> order      (suffix style, mesa-core quickstart)
        raw_order  -> order      (prefix style, all four zoos)
        order_raw  -> order      (suffix with separator)

    The bare ``Raw`` suffix only matches on a CamelCase boundary, so
    ``Withdraw`` is not an entity called ``Withd``. See :func:`_camel_suffix`.

    Returns the *normalised* entity name. Callers that need to display it
    should keep the original model name; this is for matching.
    """
    if not name:
        return None
    low = name.lower()
    if low.startswith("raw_"):
        return norm(name[4:])
    if low.endswith("_raw"):
        return norm(name[:-4])
    stripped = _camel_suffix(name, "Raw")
    if stripped:
        return norm(stripped)
    return None


def entity_of_wide_model(name: str) -> str | None:
    """Resolve a wide model name to its entity, or None.

        CustomerWide       -> customer
        CustomerWideTable  -> customer
        wide_customer      -> customer
        customer_wide      -> customer

    The bare ``Wide`` suffix only matches on a CamelCase boundary, so
    ``Worldwide`` is not an entity called ``World``.
    """
    if not name:
        return None
    low = name.lower()
    if low.startswith("wide_"):
        return norm(name[5:])
    if low.endswith("_wide"):
        return norm(name[:-5])
    stripped = _camel_suffix(name, "WideTable")
    if stripped:
        return norm(stripped)
    stripped = _camel_suffix(name, "Wide")
    if stripped:
        return norm(stripped)
    return None


def entity_of_combiner_model(name: str) -> str | None:
    """Resolve a combiner model name to its entity, or None.

    The combiner is ``<entity_snake>_metrics`` — ``customer_metrics``,
    ``lineitem_metrics``. It is generated, never hand-written.
    """
    if not name:
        return None
    low = name.lower()
    if low.endswith("_metrics") and len(name) > len("_metrics"):
        return norm(name[: -len("_metrics")])
    return None


def is_raw_model(name: str) -> bool:
    """True when ``name`` names a raw model in either naming style."""
    return entity_of_raw_model(name) is not None


def is_wide_model(name: str) -> bool:
    """True when ``name`` names a wide model in either naming style."""
    return entity_of_wide_model(name) is not None


def is_combiner_model(name: str) -> bool:
    """True when ``name`` names a generated combiner model."""
    return entity_of_combiner_model(name) is not None


def is_view_model(name: str) -> bool:
    """True when ``name`` looks like a view-layer model.

    Views are ``v_<something>`` by convention in every project we have. This is
    a naming convention, not a lineage fact — a caller that needs certainty
    should read the layer from the file path instead.
    """
    return bool(name) and name.lower().startswith("v_")
