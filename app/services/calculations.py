from dataclasses import dataclass

from app.models import Product, Vessel


@dataclass(frozen=True)
class Portion:
    grams: float
    kcal: float
    cost_cents: float
    protein_g: float
    carbs_g: float
    fat_g: float


def add_product(vessel: Vessel, product: Product, grams: float) -> Portion:
    factor = grams / 100
    portion = Portion(
        grams=grams,
        kcal=product.kcal_per_100g * factor,
        cost_cents=product.cost_cents_per_100g * factor,
        protein_g=product.protein_per_100g * factor,
        carbs_g=product.carbs_per_100g * factor,
        fat_g=product.fat_per_100g * factor,
    )
    vessel.ingredient_mass_g += grams
    vessel.remaining_mass_g += grams
    vessel.kcal += portion.kcal
    vessel.cost_cents += portion.cost_cents
    vessel.protein_g += portion.protein_g
    vessel.carbs_g += portion.carbs_g
    vessel.fat_g += portion.fat_g
    return portion


def move_between_vessels(source: Vessel, target: Vessel, grams: float) -> Portion:
    if source.remaining_mass_g <= 0 or grams > source.remaining_mass_g + 1e-6:
        raise ValueError("Nicht genug Inhalt im Quellgefäß")
    ratio = grams / source.remaining_mass_g
    portion = Portion(
        grams=grams,
        kcal=source.kcal * ratio,
        cost_cents=source.cost_cents * ratio,
        protein_g=source.protein_g * ratio,
        carbs_g=source.carbs_g * ratio,
        fat_g=source.fat_g * ratio,
    )
    source.remaining_mass_g -= grams
    source.ingredient_mass_g = max(0, source.ingredient_mass_g - grams)
    source.kcal -= portion.kcal
    source.cost_cents -= portion.cost_cents
    source.protein_g -= portion.protein_g
    source.carbs_g -= portion.carbs_g
    source.fat_g -= portion.fat_g
    target.remaining_mass_g += grams
    target.ingredient_mass_g += grams
    target.kcal += portion.kcal
    target.cost_cents += portion.cost_cents
    target.protein_g += portion.protein_g
    target.carbs_g += portion.carbs_g
    target.fat_g += portion.fat_g
    return portion


def finalize_vessel(vessel: Vessel, gross_weight_g: float) -> float:
    net = gross_weight_g - vessel.tare_g
    if net < 0:
        raise ValueError("Bruttogewicht liegt unter dem Leergewicht")
    vessel.remaining_mass_g = net
    vessel.finalized = True
    return net


def take_serving(vessel: Vessel, grams: float) -> Portion:
    if not vessel.finalized:
        raise ValueError("Gefäß wurde noch nicht final gewogen")
    if vessel.remaining_mass_g <= 0 or grams > vessel.remaining_mass_g + 1e-6:
        raise ValueError("Nicht genug Essen im Gefäß")
    ratio = grams / vessel.remaining_mass_g
    portion = Portion(
        grams=grams,
        kcal=vessel.kcal * ratio,
        cost_cents=vessel.cost_cents * ratio,
        protein_g=vessel.protein_g * ratio,
        carbs_g=vessel.carbs_g * ratio,
        fat_g=vessel.fat_g * ratio,
    )
    vessel.remaining_mass_g -= grams
    vessel.kcal -= portion.kcal
    vessel.cost_cents -= portion.cost_cents
    vessel.protein_g -= portion.protein_g
    vessel.carbs_g -= portion.carbs_g
    vessel.fat_g -= portion.fat_g
    return portion


def per_100g(vessel: Vessel) -> dict[str, float]:
    if vessel.remaining_mass_g <= 0:
        return {"kcal": 0, "cost_cents": 0, "protein_g": 0, "carbs_g": 0, "fat_g": 0}
    factor = 100 / vessel.remaining_mass_g
    return {
        "kcal": vessel.kcal * factor,
        "cost_cents": vessel.cost_cents * factor,
        "protein_g": vessel.protein_g * factor,
        "carbs_g": vessel.carbs_g * factor,
        "fat_g": vessel.fat_g * factor,
    }
