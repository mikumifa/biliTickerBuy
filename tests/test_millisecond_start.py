from datetime import date, datetime
import pytest
from interface.config import normalize_time_start


@pytest.mark.parametrize(
    "text",
    [
        "19:00:00.2",
        "2027-01-01 19:00:00.200",
        "2027-01-01T19:00:00.200",
        datetime(2027, 1, 1, 19, 0, 0, 200000),
    ],
)
def test_preserve_subsecond_start(text):
    assert (
        normalize_time_start(text, reference_date=date(2027, 1, 1))
        == "2027-01-01T19:00:00.200"
    )


def test_legacy_times_and_invalid_input():
    assert normalize_time_start("2027-02-01 16:23") == "2027-02-01T16:23"
    assert normalize_time_start("2027-02-01T16:23:00") == "2027-02-01T16:23:00"
    with pytest.raises(ValueError):
        normalize_time_start("19:00:00.1234567")
