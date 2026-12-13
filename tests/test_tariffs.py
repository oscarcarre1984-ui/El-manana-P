"""Liquidación automática de tarifas."""
import pytest

from app.services.tariffs import liquidate, select_tariff
from app.utils import BusinessError
from tests.conftest import local


def amount(entry, exit_, kind="visitor", vt="car"):
    return liquidate(entry, exit_, kind, vt).amount


def test_grace_period_is_free(app):
    assert amount(local(2026, 3, 2, 10, 0), local(2026, 3, 2, 10, 10)) == 0


def test_one_minute_over_grace_charges_first_fraction(app):
    # 11 min -> 1 fracción de 15 min = 900
    assert amount(local(2026, 3, 2, 10, 0), local(2026, 3, 2, 10, 11)) == 900


def test_hour_plus_fraction(app):
    # 1 h 20 min = 3000 + 2 fracciones (1800) -> la fracción nunca supera la hora; 2*900=1800 <3000
    assert amount(local(2026, 3, 2, 10, 0), local(2026, 3, 2, 11, 20)) == 3000 + 1800


def test_fraction_never_exceeds_hour(app):
    # 59 min = 4 fracciones = 3600 -> tope a 3000
    assert amount(local(2026, 3, 2, 10, 0), local(2026, 3, 2, 10, 59)) == 3000


def test_daily_cap_for_remainder(app):
    # 9 h diurnas = 27000 > 20000 (tarifa día)
    assert amount(local(2026, 3, 2, 8, 0), local(2026, 3, 2, 17, 0)) == 20000


def test_full_day_then_max_charge(app):
    # 3 días = 60000 -> tope máximo 30000
    liq = liquidate(local(2026, 3, 2, 8, 0), local(2026, 3, 5, 8, 0), "visitor", "car")
    assert liq.amount == 30000
    assert "Tope máximo de cobro aplicado" in liq.detail["caps"]


def test_night_rate_applies(app):
    # 22:00 -> 23:00 (nocturno): 2000
    assert amount(local(2026, 3, 2, 22, 0), local(2026, 3, 2, 23, 0)) == 2000


def test_mixed_day_and_night(app):
    # 21:00 -> 23:00: 1 h diurna (3000) + 1 h nocturna (2000)
    assert amount(local(2026, 3, 2, 21, 0), local(2026, 3, 2, 23, 0)) == 5000


def test_motorcycle_tariff_and_no_fraction(app):
    # 1 h 30 sin fracción -> 2 horas * 1500
    assert amount(local(2026, 3, 2, 10, 0), local(2026, 3, 2, 11, 30), vt="motorcycle") == 3000


def test_resident_long_grace(app):
    assert amount(local(2026, 3, 2, 8, 0), local(2026, 3, 2, 19, 0), kind="resident") == 0
    assert amount(local(2026, 3, 2, 8, 0), local(2026, 3, 3, 8, 0), kind="resident") == 9000


def test_special_event_tariff_has_priority_in_its_dates(app):
    from datetime import date
    assert select_tariff("visitor", "car", date(2030, 1, 1)).name == "Evento"
    assert select_tariff("visitor", "car", date(2030, 1, 3)).name == "Visitante auto"


def test_exit_before_entry_rejected(app):
    with pytest.raises(BusinessError):
        liquidate(local(2026, 3, 2, 10, 0), local(2026, 3, 2, 9, 0), "visitor", "car")


def test_no_tariff_configured(app):
    with pytest.raises(BusinessError):
        liquidate(local(2026, 3, 2, 10, 0), local(2026, 3, 2, 12, 0), "visitor", "bicycle")
