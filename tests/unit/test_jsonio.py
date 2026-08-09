from __future__ import annotations

import json
from decimal import Decimal

import pytest

from covenant_agent.common.exceptions import SerializationError
from covenant_agent.common.jsonio import dumps_decimal_json


def test_decimal_is_rendered_as_a_json_number_without_float_conversion():
    rendered = dumps_decimal_json(
        {"actual": Decimal("9007199254740993.27"), "ratio": Decimal("0.0800")}
    )

    assert '"actual": 9007199254740993.27' in rendered
    assert '"ratio": 0.0800' in rendered
    parsed = json.loads(rendered, parse_float=Decimal)
    assert parsed["actual"] == Decimal("9007199254740993.27")
    assert parsed["ratio"] == Decimal("0.0800")


def test_exact_renderer_rejects_binary_float_values():
    with pytest.raises(SerializationError, match="binary floats"):
        dumps_decimal_json({"actual": 0.1})


@pytest.mark.parametrize("value", [Decimal("NaN"), Decimal("Infinity")])
def test_exact_renderer_rejects_non_finite_decimal(value):
    with pytest.raises(SerializationError, match="non-finite"):
        dumps_decimal_json({"actual": value})


def test_exact_renderer_supports_the_complete_submission_shape():
    rendered = dumps_decimal_json(
        {
            "team": "команда",
            "contact_email": "team@example.com",
            "model": None,
            "answers": {
                "X1": {
                    "6.1": {
                        "status": "COMPLIANT",
                        "actual": Decimal("42.00"),
                        "evidence_txn_id": None,
                    }
                }
            },
        }
    )

    assert json.loads(rendered)["answers"]["X1"]["6.1"]["actual"] == 42.0
