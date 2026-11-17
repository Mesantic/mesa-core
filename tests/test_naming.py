# ------------------------------------------------------------------------
# mesa-core (c) 2026 Mesantic LLC. MIT License (see LICENSE).
# ------------------------------------------------------------------------
"""SPEC_117 S1A — naming resolution.

The point of these tests is the two naming styles. Every one of them would
have failed before S1A, because the codebase asked ``endswith("Raw")`` and the
zoos name their raws ``raw_order``.
"""
from __future__ import annotations

import pytest

from mesa_core.naming import (
    entity_of_combiner_model,
    entity_of_raw_model,
    entity_of_wide_model,
    is_combiner_model,
    is_raw_model,
    is_view_model,
    is_wide_model,
    norm,
    snake,
)


class TestNorm:
    def test_case_and_underscores_are_ignored(self):
        assert norm("OrderItem") == norm("order_item") == norm("ORDERITEM")

    def test_different_entities_stay_different(self):
        assert norm("Order") != norm("OrderItem")

    def test_empty_is_empty(self):
        assert norm("") == ""


class TestRawModels:
    @pytest.mark.parametrize("model,expected", [
        ("OrderRaw", "order"),        # suffix style — mesa-core quickstart
        ("raw_order", "order"),       # prefix style — all four zoos
        ("order_raw", "order"),       # suffix with separator
        ("LineItemRaw", "lineitem"),
        ("raw_lineitem", "lineitem"),
        ("CustomerRaw", "customer"),
        ("raw_customer", "customer"),
    ])
    def test_both_naming_styles_resolve(self, model, expected):
        assert entity_of_raw_model(model) == expected

    @pytest.mark.parametrize("model", [
        "OrderWide", "wide_order", "customer_metrics", "v_order_fulfillment",
        "orders", "raw", "",
    ])
    def test_non_raws_return_none(self, model):
        assert entity_of_raw_model(model) is None

    def test_is_raw_model_agrees(self):
        assert is_raw_model("raw_order") and is_raw_model("OrderRaw")
        assert not is_raw_model("OrderWide")


class TestWideModels:
    @pytest.mark.parametrize("model,expected", [
        ("CustomerWide", "customer"),
        ("CustomerWideTable", "customer"),
        ("wide_customer", "customer"),
        ("customer_wide", "customer"),
    ])
    def test_all_wide_styles_resolve(self, model, expected):
        assert entity_of_wide_model(model) == expected

    @pytest.mark.parametrize("model", ["raw_order", "OrderRaw", "customer_metrics", ""])
    def test_non_wides_return_none(self, model):
        assert entity_of_wide_model(model) is None

    def test_is_wide_model_agrees(self):
        assert is_wide_model("wide_order") and is_wide_model("OrderWide")
        assert not is_wide_model("raw_order")


class TestCombinerModels:
    def test_combiner_resolves(self):
        assert entity_of_combiner_model("customer_metrics") == "customer"
        assert entity_of_combiner_model("lineitem_metrics") == "lineitem"

    def test_metrics_suffix_alone_is_not_a_combiner(self):
        # "_metrics" with nothing before it is not an entity name.
        assert entity_of_combiner_model("_metrics") is None

    def test_is_combiner_model_agrees(self):
        assert is_combiner_model("customer_metrics")
        assert not is_combiner_model("customer_total_order_count")


class TestViewModel:
    def test_v_prefix(self):
        assert is_view_model("v_order_fulfillment")
        assert not is_view_model("wide_order")


class TestSnake:
    def test_pascal_to_snake(self):
        assert snake("OrderItem") == "order_item"
        assert snake("Customer") == "customer"

    def test_already_snake_is_unchanged(self):
        assert snake("order_item") == "order_item"


class TestNameCollision:
    """The same column name on two entities must not be treated as one thing.

    These helpers resolve *model names*, never columns. This test pins that:
    two entities whose names differ resolve to different entities even when a
    column name is shared.
    """

    def test_two_entities_with_a_shared_column_name_stay_distinct(self):
        assert entity_of_raw_model("raw_order") != entity_of_raw_model("raw_customer")
        # Both raws carry a `CustomerKey`; that fact lives in the SQL, not here.
        assert entity_of_raw_model("raw_order") == "order"


class TestBareSuffixDoesNotEatOrdinaryWords:
    """A bare `Raw`/`Wide` suffix must sit on a CamelCase boundary.

    Without this guard, `Withdraw` resolves to an entity called `Withd` and
    `Worldwide` to one called `World`. That is the name-suffix matching the
    spec bans, and it would make a check fire on a model that has nothing to do
    with the raw layer.
    """

    @pytest.mark.parametrize("word", [
        "draw", "Draw", "Withdraw", "Overdraw", "Throw", "raw", "Raw",
    ])
    def test_words_ending_in_raw_are_not_raws(self, word):
        assert entity_of_raw_model(word) is None

    @pytest.mark.parametrize("word", [
        "statewide", "Statewide", "Worldwide", "wide", "Wide",
    ])
    def test_words_ending_in_wide_are_not_wides(self, word):
        assert entity_of_wide_model(word) is None

    def test_real_camel_suffixes_still_resolve(self):
        """The guard must not break the case it exists to support."""
        assert entity_of_raw_model("OrderRaw") == "order"
        assert entity_of_raw_model("LineItemRaw") == "lineitem"
        assert entity_of_wide_model("CustomerWide") == "customer"
        assert entity_of_wide_model("CustomerWideTable") == "customer"

    def test_digit_before_suffix_is_a_boundary(self):
        """`Region2Raw` is a legitimate model name."""
        assert entity_of_raw_model("Region2Raw") == "region2"
