"""Predicate typing (data-formats §3.2, "Predicates")."""

from __future__ import annotations

from typing import Any

import pytest

from kubepulse.prechange.predicates import Predicate, PredicateError, render_value


def pred(operator: str, value: Any, **extra: Any) -> Predicate:
    return Predicate.from_params({"operator": operator, "value": value, **extra})


@pytest.mark.parametrize(
    ("value", "text"),
    [("abc", "abc"), (True, "true"), (False, "false"), (1, "1"), (1.5, "1.5"), (0, "0"), ("", "")],
)
def test_render(value: Any, text: str) -> None:
    assert render_value(value) == text


@pytest.mark.parametrize("value", [None, [1], {"a": 1}, ("a",)])
def test_render_non_scalars(value: Any) -> None:
    assert render_value(value) is None


class TestRendering:
    @pytest.mark.parametrize("target", [True, "true"])
    def test_true_matches_boolean_and_string(self, target: Any) -> None:
        assert pred("eq", "true").evaluate(target).matched

    @pytest.mark.parametrize("target", [False, "false"])
    def test_false(self, target: Any) -> None:
        assert pred("eq", "false").evaluate(target).matched
        assert not pred("eq", "true").evaluate(target).matched

    def test_numbers_use_json_form(self) -> None:
        assert pred("eq", "1").evaluate(1).matched
        assert pred("eq", "1.5").evaluate(1.5).matched
        assert not pred("eq", "1").evaluate(True).matched  # True renders as "true", not "1"

    def test_ne(self) -> None:
        assert pred("ne", "a").evaluate("b").matched
        assert not pred("ne", "a").evaluate("a").matched

    def test_in_and_not_in(self) -> None:
        assert pred("in", ["a", "b"]).evaluate("b").matched
        assert not pred("in", ["a", "b"]).evaluate("c").matched
        assert pred("not_in", ["a", "b"]).evaluate("c").matched
        assert not pred("not_in", ["a", "b"]).evaluate("a").matched

    def test_array_items_are_rendered_too(self) -> None:
        assert pred("in", [1, True, "x"]).evaluate("true").matched
        assert pred("in", [1, True, "x"]).evaluate(1).matched

    def test_bare_string_is_a_one_item_list(self) -> None:
        assert pred("in", "a").evaluate("a").matched
        assert pred("not_in", "a").evaluate("b").matched

    def test_regex_is_an_unanchored_search(self) -> None:
        assert pred("regex", "dock").evaluate("docker://20.10").matched
        assert pred("regex", "^docker://").evaluate("docker://20.10").matched
        assert not pred("regex", "^docker://").evaluate("containerd://1.7").matched
        assert not pred("regex", "^dock$").evaluate("docker").matched

    def test_regex_renders_numbers(self) -> None:
        assert pred("regex", r"^1\.5$").evaluate(1.5).matched


class TestSemver:
    @pytest.mark.parametrize(
        ("operator", "target", "want"),
        [
            ("semver_lt", "1.6.9", True),
            ("semver_lt", "1.7.0", False),
            ("semver_lte", "1.7.0", True),
            ("semver_lte", "1.7.1", False),
            ("semver_gt", "1.7.1", True),
            ("semver_gt", "1.7.0", False),
            ("semver_gte", "1.7.0", True),
            ("semver_gte", "1.6.99", False),
            ("semver_lt", "v1.6.9", True),
            ("semver_lt", "1.7.0-rc.1", True),  # pre-release sorts before the release
            ("semver_gte", "1.7.0+k3s1", True),  # build metadata is ignored
            ("semver_lt", "1.10.0", False),  # numeric, not lexical
        ],
    )
    def test_compare(self, operator: str, target: str, want: bool) -> None:
        assert pred(operator, "1.7.0").evaluate(target).matched is want

    def test_v_prefixed_and_suffixed_value(self) -> None:
        assert pred("semver_lt", "v1.7.0-rc.2+b1").evaluate("1.7.0-rc.1").matched

    def test_unparsable_target_is_unparsed_not_false_silently(self) -> None:
        out = pred("semver_lt", "1.7.0").evaluate("not-a-version")
        assert out.status == "unparsed"
        assert not out.matched
        assert "not-a-version" in out.detail

    def test_numeric_target_is_rendered_then_parsed(self) -> None:
        assert pred("semver_lt", "2.0.0").evaluate(1.5).matched


class TestMissingAndNonScalar:
    @pytest.mark.parametrize("operator", ["eq", "ne", "in", "not_in", "regex", "semver_lt"])
    def test_none_never_satisfies(self, operator: str) -> None:
        value = ["a"] if operator in ("in", "not_in") else "1.0.0" if operator == "semver_lt" else "a"
        out = pred(operator, value).evaluate(None)
        assert out.status == "missing"
        assert not out.matched

    def test_ne_does_not_fire_on_missing(self) -> None:
        assert pred("ne", "x").evaluate(None).status == "missing"

    @pytest.mark.parametrize("target", [{"a": 1}, ["a"]])
    def test_non_scalar_is_unparsed(self, target: Any) -> None:
        assert pred("eq", "a").evaluate(target).status == "unparsed"


class TestValidation:
    def test_unknown_operator(self) -> None:
        with pytest.raises(PredicateError, match="unknown operator"):
            pred("gt", "1")

    def test_missing_operator(self) -> None:
        with pytest.raises(PredicateError):
            Predicate.from_params({"value": "x"})

    @pytest.mark.parametrize("operator", ["eq", "ne", "regex", "semver_lt", "semver_gte"])
    def test_array_needs_in_or_not_in(self, operator: str) -> None:
        with pytest.raises(PredicateError, match="one value"):
            pred(operator, ["a"])

    def test_invalid_regex(self) -> None:
        with pytest.raises(PredicateError, match="invalid regex"):
            pred("regex", "(")

    def test_invalid_semver_value(self) -> None:
        with pytest.raises(PredicateError, match="not a version"):
            pred("semver_lt", "latest")

    def test_non_scalar_value(self) -> None:
        with pytest.raises(PredicateError, match="not a scalar"):
            pred("eq", {"a": 1})
        with pytest.raises(PredicateError, match="not a scalar"):
            pred("in", [["a"]])

    def test_runtime_is_kept(self) -> None:
        assert pred("semver_lt", "2.0.0", runtime="containerd").runtime == "containerd"
        assert pred("semver_lt", "2.0.0").runtime is None
