"""Synthetic controls for the signed Water measurement review candidate."""
import pytest

from app.monthly_report_water_signed_measurement import signed_water_measurement


@pytest.mark.parametrize('result', [
    'pH: 7.4', 'pH=14.000', 'pH 0', 'pH:\n7.4',
    'Conductivity: 1200 uS/cm', 'Specific conductivity: 1.25 mS/cm',
    'Conductivity:\n19 µS/cm', 'Conductivity: 20 μS/cm',
    'Colony count: 0 CFU', 'HPC: 2 CFU/mL', 'Total bacteria: 83 CFU/100 mL',
    'Chlorides: 175 mg/L', 'Chloride:\n1,200 ppm', 'Free chlorine: 0.8 mg/L',
    'Total chlorine: < 3 ppm', 'ORP: 310 mV', 'Oxidation reduction potential: -5 mV',
    'Dip slide: < 1,000 CFU/mL', 'Legionella result: Not detected',
])
def test_exact_signed_result_is_a_candidate(result):
    assert signed_water_measurement('Synthetic lab sheet\n' + result + '\nSigned by: Reviewer')


@pytest.mark.parametrize('result', [
    'PH: 1 800 555 0100', 'PH: 1-800-555-0100', 'PH:\n1 800 555 0100',
    'pH: 14.001', 'pH: 12/01/2026', 'pH: 7.4 Target',
    'Conductivity: 1200', 'Conductivity: 1200 psi', 'Conductivity: 1200 uS/cm planned',
    'Conductivity:\n\n20 uS/cm', 'Colony count: no result', 'HPC: pending',
    'Date: 2026-11-12', 'Pump P-14 inspected',
    'Chloride: 1 200 mg/L', 'Chloride: 175 psi', 'Free chlorine: 0.8',
    'ORP: 300 mV planned', 'ORP: 300', 'Dip slide: 4',
    'Legionella result: not detected pending review', 'Legionella: Pending',
])
def test_signed_non_result_does_not_get_a_candidate(result):
    assert not signed_water_measurement(result + '\nSigned by: Reviewer')


def test_must_have_a_distinct_sign_off():
    assert not signed_water_measurement('Conductivity: 1200 uS/cm\nChecks were signed by reviewer.')
    assert not signed_water_measurement('pH: 7.4')
