import pytest

from app.models import Product, Vessel
from app.services.calculations import add_product, finalize_vessel, move_between_vessels, per_100g, take_serving


def test_mass_energy_cost_transfer_evaporation_and_serving():
    product = Product(name="Paprika", stock_g=1000, cost_cents_per_100g=50, kcal_per_100g=30, protein_per_100g=1, carbs_per_100g=6, fat_per_100g=0.3)
    source = Vessel(session_id=1, name="Pfanne", kind="pan", tare_g=500, ingredient_mass_g=0, remaining_mass_g=0, kcal=0, cost_cents=0, protein_g=0, carbs_g=0, fat_g=0, finalized=False)
    target = Vessel(session_id=1, name="Topf", kind="pot", tare_g=800, ingredient_mass_g=0, remaining_mass_g=0, kcal=0, cost_cents=0, protein_g=0, carbs_g=0, fat_g=0, finalized=False)
    added = add_product(source, product, 400)
    assert added.kcal == pytest.approx(120)
    assert source.cost_cents == pytest.approx(200)

    moved = move_between_vessels(source, target, 100)
    assert moved.kcal == pytest.approx(30)
    assert target.cost_cents == pytest.approx(50)

    finalize_vessel(target, 880)  # 80 g netto nach Verdunstung
    assert per_100g(target)["kcal"] == pytest.approx(37.5)
    portion = take_serving(target, 40)
    assert portion.kcal == pytest.approx(15)
    assert target.remaining_mass_g == pytest.approx(40)


def test_rejects_overdrawn_vessel():
    vessel = Vessel(session_id=1, name="Topf", kind="pot", remaining_mass_g=10, kcal=0, cost_cents=0, protein_g=0, carbs_g=0, fat_g=0, finalized=True)
    with pytest.raises(ValueError):
        take_serving(vessel, 11)


def test_calculation_guards_and_empty_density():
    empty = Vessel(
        session_id=1,
        name="Leer",
        kind="pot",
        tare_g=100,
        ingredient_mass_g=0,
        remaining_mass_g=0,
        kcal=0,
        cost_cents=0,
        protein_g=0,
        carbs_g=0,
        fat_g=0,
        finalized=False,
    )

    with pytest.raises(ValueError, match="Quell"):
        move_between_vessels(empty, empty, 1)
    with pytest.raises(ValueError, match="Leergewicht"):
        finalize_vessel(empty, 99)
    with pytest.raises(ValueError, match="final"):
        take_serving(empty, 1)

    assert per_100g(empty) == {
        "kcal": 0,
        "cost_cents": 0,
        "protein_g": 0,
        "carbs_g": 0,
        "fat_g": 0,
    }
