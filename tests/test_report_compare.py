import base64
import gzip

import pytest

from asogenic.errors import ASOgenicError
from asogenic.logging_config import redact_kwargs
from asogenic.tools.report_compare import compare_reports


def compressed(data):
    return base64.b64encode(gzip.compress(data.encode())).decode()


def compare(before, after, **changes):
    args = {"before_data_base64": compressed(before), "after_data_base64": compressed(after),
            "metric": "Units", "group_by": ["SKU", "Currency"], "filters": {},
            "before_label": "November", "after_label": "December", "source_label": "Sales and Trends"}
    return compare_reports(**{**args, **changes})


def test_compares_exact_groups_and_preserves_currency_and_missing_flags():
    before = "SKU\tCurrency\tUnits\na\tUSD\t1.25\na\tUSD\t2.50\na\tEUR\t2\nb\tUSD\t1\n"
    after = "SKU\tCurrency\tUnits\na\tUSD\t4.50\na\tEUR\t1\nc\tUSD\t3\n"
    result = compare(before, after)
    assert result["provenance"] == "client_supplied_unverified"
    assert result["matched_rows"] == {"before": 4, "after": 3}
    rows = {tuple(row["dimensions"].values()): row for row in result["groups"]}
    assert rows[("a", "USD")]["change"] == "0.75"
    assert rows[("a", "EUR")]["change"] == "-1"
    assert rows[("b", "USD")]["present_after"] is False
    assert rows[("c", "USD")]["present_before"] is False


def test_exact_filters_and_high_precision_decimal():
    data = "SKU\tCurrency\tUnits\na\tUSD\t123456789012345678901234567890.123\na\tEUR\t9\n"
    result = compare(data, data, filters={"Currency": "USD"}, group_by=["SKU"])
    assert result["matched_rows"] == {"before": 1, "after": 1}
    assert result["groups"][0]["before"] == "123456789012345678901234567890.123"
    assert result["groups"][0]["change"] == "0.000"


def test_rejects_unseparated_currency_invalid_numbers_and_columns():
    good = "SKU\tCurrency\tUnits\na\tUSD\t1\n"
    with pytest.raises(ASOgenicError, match="currency column"):
        compare(good, good, group_by=["SKU"])
    with pytest.raises(ASOgenicError, match="non-finite"):
        compare(good, good.replace("\t1\n", "\tNaN\n"))
    with pytest.raises(ASOgenicError, match="missing a selected column"):
        compare(good, good.replace("Units", "Other"))
    with pytest.raises(ASOgenicError, match="duplicate column"):
        compare(good, "SKU\tCurrency\tUnits\tUnits\na\tUSD\t1\t2\n")


def test_rejects_invalid_and_overexpanded_compressed_data(monkeypatch):
    good = "SKU\tCurrency\tUnits\na\tUSD\t1\n"
    with pytest.raises(ASOgenicError, match="base64-encoded"):
        compare(good, good, after_data_base64="not base64!")
    monkeypatch.setattr("asogenic.tools.report_compare._EXPANDED_LIMIT", 10)
    with pytest.raises(ASOgenicError, match="decompressed"):
        compare(good, good)


def test_report_contents_are_redacted_from_tool_logs():
    assert redact_kwargs({"before_data_base64": "private", "after_data_base64": "private"}) == {
        "before_data_base64": "***redacted***", "after_data_base64": "***redacted***"}
    assert redact_kwargs({"images": [{"image_base64": "image-private", "name": "cover"}]}) == {
        "images": [{"image_base64": "***redacted***", "name": "cover"}]}
