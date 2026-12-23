"""Mail Wrapped: which period is asked for."""
import pytest
from conftest import load_plugin
from fastapi import HTTPException

wrapped = load_plugin("mail-wrapped")


@pytest.mark.parametrize("period,tz", [("0", 0), ("9999", 0), ("99999", 0), ("²", 0), ("", 0), ("nonsense", 0), ("2026", 10**12), ("12m", -10**12)])
def test_a_period_that_is_none_is_refused(period, tz):
    with pytest.raises(HTTPException) as err:
        wrapped.period_bounds(period, tz)
    assert err.value.status_code == 400


def test_periods():
    start, end, label, _ = wrapped.period_bounds("2026", -120)
    assert label == "2026" and end - start == 365 * 86400
    assert wrapped.period_bounds("12m", 600)[2] == "last 12 months"
