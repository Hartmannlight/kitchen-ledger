from types import SimpleNamespace

from app.schemas import ReceiptExtraction, ReceiptLine, RecipeIngredientPlan, RecipePlan, RecipeStepPlan, RecipeVesselPlan
from app.services.integrations import compile_recipe, extract_receipt, fallback_plan, openfoodfacts_nutrition


def test_tandoor_original_text_quantity_becomes_weigh_step():
    recipe = {
        "name": "Kuchen",
        "steps": [
            {
                "instruction": "Alles in einer Schüssel verrühren.",
                "ingredients": [
                    {
                        "food": {"name": "Zucker"},
                        "amount": 0,
                        "unit": None,
                        "no_amount": True,
                        "original_text": "160 g Zucker",
                    }
                ],
            }
        ],
    }
    plan = fallback_plan(recipe)
    weigh = next(step for step in plan.steps if step.action == "weigh")
    assert weigh.ingredient.target_g == 160
    assert weigh.vessel_key == "bowl"


def test_openfoodfacts_v3_nutrition_shape_is_mapped():
    product = {
        "nutrition": {
            "aggregated_set": {
                "nutrients": {
                    "energy-kcal": {"value": 539},
                    "proteins": {"value": 6.3},
                    "carbohydrates": {"value": 57.5},
                    "fat": {"value": 30.9},
                }
            }
        }
    }
    assert openfoodfacts_nutrition(product) == {
        "kcal_per_100g": 539,
        "protein_per_100g": 6.3,
        "carbs_per_100g": 57.5,
        "fat_per_100g": 30.9,
    }


def test_openai_recipe_plan_uses_strict_vessels_and_adds_final_weighing(monkeypatch):
    parsed = RecipePlan(
        title="Suppe",
        vessels=[RecipeVesselPlan(key="pot", name="Topf", kind="pot")],
        steps=[
            RecipeStepPlan(
                title="Wasser",
                instruction="Wasser wiegen",
                vessel_key="pot",
                action="weigh",
                ingredient=RecipeIngredientPlan(product_hint="Wasser", target_g=500, vessel_key="pot"),
            )
        ],
    )
    fake_responses = SimpleNamespace(parse=lambda **_kwargs: SimpleNamespace(output_parsed=parsed))
    monkeypatch.setattr(
        "app.services.integrations.OpenAI",
        lambda **_kwargs: SimpleNamespace(responses=fake_responses),
    )
    settings = SimpleNamespace(
        openai_api_key="test",
        openai_model="gpt-5.6-luna",
        openai_reasoning_effort="medium",
    )

    plan, compiler = compile_recipe(settings, {"name": "Suppe"})

    assert compiler == "openai"
    assert plan.vessels[0].key == "pot"
    assert plan.steps[-1].action == "serve"


def test_openai_receipt_image_keeps_multiplier_and_excludes_deposit(monkeypatch):
    parsed = ReceiptExtraction(
        lines=[
            ReceiptLine(
                name="Haferdrink",
                receipt_name="HAFER DRINK 6X",
                quantity=6,
                unit_quantity_g=1000,
                quantity_g=1000,
                unit_cost_cents=199,
                total_cost_cents=1194,
            ),
            ReceiptLine(
                name="PFAND",
                receipt_name="MEHRWEGPFAND",
                quantity=1,
                unit_quantity_g=1,
                quantity_g=1,
                unit_cost_cents=150,
                total_cost_cents=150,
            ),
        ],
        ignored_lines=[],
        receipt_total_cents=1344,
    )
    fake_responses = SimpleNamespace(parse=lambda **_kwargs: SimpleNamespace(output_parsed=parsed))
    monkeypatch.setattr(
        "app.services.integrations.OpenAI",
        lambda **_kwargs: SimpleNamespace(responses=fake_responses),
    )
    settings = SimpleNamespace(
        openai_api_key="test",
        openai_model="gpt-5.6-luna",
        openai_reasoning_effort="medium",
    )

    result, status = extract_receipt(settings, b"image", "image/jpeg")

    assert status == "review"
    assert result["lines"][0]["quantity"] == 6
    assert result["lines"][0]["quantity_g"] == 6000
    assert all("pfand" not in line["name"].lower() for line in result["lines"])
    assert result["ignored_lines"] == [
        {"name": "MEHRWEGPFAND", "total_cost_cents": 150, "reason": "deposit"}
    ]
