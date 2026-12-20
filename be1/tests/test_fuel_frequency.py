"""Regression: generator fuel follows the expense frequency in the source labels."""
from datetime import date, timedelta

import pytest

from be1_agent.aidc_model import ModelInputs, compute, params as P
from be1_agent.aidc_model.center_costs import cost_assumptions


@pytest.mark.parametrize("center_id,gpu", [(None, 1), (None, 5)])
def test_generator_cost_frequency(center_id, gpu):
    result = compute(ModelInputs(date(2027, 10, 1), 60, gpu, 10, 1, 1,
                                 center_id=center_id))
    commissioning = date.fromisoformat(result.timeline["completion"]) + timedelta(days=1)
    scale = result.intermediate["utility_mw"] / 50 * result.intermediate["share_a"]
    for year_offset, baseline in enumerate([
        sum(P.FUEL_COMMISSIONING) + P.FUEL_NOLOAD,
        P.FUEL_NOLOAD, P.FUEL_NOLOAD, P.FUEL_NOLOAD + P.FUEL_SAFETY,
        P.FUEL_NOLOAD, P.FUEL_NOLOAD, P.FUEL_NOLOAD + P.FUEL_SAFETY
    ]):
        anniversary = commissioning.replace(year=commissioning.year + year_offset)
        i = result.month_index(anniversary)
        expected = baseline * (1 + P.FUEL_ESC) ** (anniversary.year - P.FUEL_BASE_YEAR) * scale
        assert result.monthly[3][i] == pytest.approx(expected)
        assert result.monthly[3][i + 1] == 0


def test_presets_expose_correct_fuel_frequency():
    for dlc in (False, True):
        fuel = cost_assumptions(dlc)[2]
        assert fuel["parameters"]["threeYearSafetyKrw"] == P.FUEL_SAFETY
        assert fuel["parameters"]["annualNoLoadKrw"] == P.FUEL_NOLOAD
        assert "3년 1회" in fuel["summary"] and "연 1회" in fuel["summary"]
