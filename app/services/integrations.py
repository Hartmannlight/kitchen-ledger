from __future__ import annotations

import base64
import json
import logging
import re
import time
from datetime import date
from typing import Any

import httpx
from openai import OpenAI

from app.schemas import ReceiptExtraction, ReceiptIgnoredLine, RecipeIngredientPlan, RecipePlan, RecipeStepPlan

logger = logging.getLogger(__name__)


DEMO_RECIPE = {
    "id": "demo-tomato-pasta",
    "name": "Tomatenpasta (Demo)",
    "description": "Ein lokales Beispiel, das auch ohne Tandoor funktioniert.",
    "servings": 2,
    "steps": [
        {
            "instruction": "Nudeln in Salzwasser kochen.",
            "ingredients": [{"food": {"name": "Nudeln"}, "amount": 250, "unit": {"name": "g"}}],
        },
        {
            "instruction": "Tomaten und Olivenoel in der Pfanne erhitzen.",
            "ingredients": [
                {"food": {"name": "Tomaten"}, "amount": 400, "unit": {"name": "g"}},
                {"food": {"name": "Olivenoel"}, "amount": 20, "unit": {"name": "g"}},
            ],
        },
        {"instruction": "Nudeln zur Sauce geben und vermengen.", "ingredients": []},
    ],
}

_off_cache: dict[str, tuple[float, dict[str, Any]]] = {}


def openfoodfacts_nutrition(product: dict[str, Any]) -> dict[str, float]:
    legacy = product.get("nutriments") or {}
    current = (((product.get("nutrition") or {}).get("aggregated_set") or {}).get("nutrients") or {})

    def value(current_key: str, legacy_key: str) -> float:
        item = current.get(current_key) or {}
        return float(item.get("value") or legacy.get(legacy_key) or 0)

    return {
        "kcal_per_100g": value("energy-kcal", "energy-kcal_100g"),
        "protein_per_100g": value("proteins", "proteins_100g"),
        "carbs_per_100g": value("carbohydrates", "carbohydrates_100g"),
        "fat_per_100g": value("fat", "fat_100g"),
    }


def _grams_from_text(text: str) -> float | None:
    match = re.search(r"(?<!\d)(\d+(?:[.,]\d+)?)\s*(?:g|gramm)\b", text, re.IGNORECASE)
    return float(match.group(1).replace(",", ".")) if match else None


def _vessel_for_instruction(instruction: str) -> tuple[str, str, str]:
    low = instruction.lower()
    if any(word in low for word in ("pfanne", "anbraten", "braten", "roesten", "rösten")):
        return "pan", "Pfanne", "pan"
    if any(word in low for word in ("backofen", "blech", "auflauf", "backen")):
        return "tray", "Backform", "tray"
    if any(word in low for word in ("schuessel", "schüssel", "verruehren", "verrühren")):
        return "bowl", "Schuessel", "bowl"
    return "pot", "Topf", "pot"


def fallback_plan(recipe: dict[str, Any]) -> RecipePlan:
    vessels: dict[str, dict[str, str]] = {}
    steps: list[RecipeStepPlan] = []
    for raw_step in recipe.get("steps") or []:
        instruction = (raw_step.get("instruction") or "Naechsten Rezeptschritt ausfuehren.").strip()
        key, name, kind = _vessel_for_instruction(instruction)
        vessels.setdefault(key, {"key": key, "name": name, "kind": kind})
        for raw in raw_step.get("ingredients") or []:
            food = raw.get("food") or {}
            food_name = food.get("name") or raw.get("original_text") or "Zutat"
            note = " ".join(str(x or "") for x in (raw.get("original_text"), raw.get("note")))
            amount = raw.get("amount")
            unit = (raw.get("unit") or {}).get("name", "")
            target = float(amount) if amount and unit.lower() in {"g", "gramm", "gram"} else _grams_from_text(note)
            steps.append(
                RecipeStepPlan(
                    title=food_name,
                    instruction=f"{food_name} in {name} wiegen. Die Waage entscheidet die tatsaechliche Menge.",
                    vessel_key=key,
                    action="weigh",
                    ingredient=RecipeIngredientPlan(product_hint=food_name, target_g=target, vessel_key=key),
                )
            )
        steps.append(RecipeStepPlan(title="Zubereiten", instruction=instruction, vessel_key=key, action="cook"))
    if not vessels:
        vessels["pot"] = {"key": "pot", "name": "Topf", "kind": "pot"}
    steps.append(RecipeStepPlan(title="Fertig wiegen", instruction="Alle gefuellten Gefaesse nacheinander wiegen.", action="serve"))
    return RecipePlan(
        title=recipe.get("name") or "Rezept",
        vessels=list(vessels.values()),
        steps=steps,
        warnings=["Automatischer Basisplan: Gefaesse und Schritte bitte vor dem Start pruefen."],
    )


def compile_recipe(settings: Any, recipe: dict[str, Any]) -> tuple[RecipePlan, str]:
    if not settings.openai_api_key:
        return fallback_plan(recipe), "fallback"
    prompt = """Du strukturierst ein Tandoor-Rezept fuer einen 10-Zoll-Kochkiosk mit Waage.
Antworte ausschliesslich im vorgegebenen JSON-Schema. Lege nur wirklich notwendige Gefaesse an.
Jede Zutat bekommt einen eigenen weigh-Schritt und ein plausibles Gefaess. Bewahre Originalmengen
als target_g, aber die spaeter gemessene Menge ist verbindlich. Transfers nennen Quelle und Ziel.
Fehlende/mehrdeutige Angaben kommen in warnings. Erfinde keine Zutaten und keine Naehrwerte."""
    try:
        response = OpenAI(api_key=settings.openai_api_key).responses.parse(
            model=settings.openai_model,
            reasoning={"effort": settings.openai_reasoning_effort},
            instructions=prompt,
            input=json.dumps(recipe, ensure_ascii=False),
            text_format=RecipePlan,
        )
        plan = response.output_parsed
        keys = {v.key for v in plan.vessels}
        if not keys or not plan.steps or any(s.vessel_key and s.vessel_key not in keys for s in plan.steps):
            raise ValueError("Der KI-Plan referenziert ein unbekanntes Gefaess")
        if any(s.action == "weigh" and (not s.ingredient or s.ingredient.vessel_key not in keys) for s in plan.steps):
            raise ValueError("Ein Wiegeschritt hat keine gueltige Zutat oder kein Gefaess")
        if not any(s.action == "serve" for s in plan.steps):
            plan.steps.append(RecipeStepPlan(title="Fertig wiegen", instruction="Alle gefuellten Gefaesse nacheinander wiegen.", action="serve"))
        return plan, "openai"
    except Exception:
        logger.exception("OpenAI recipe compilation failed")
        plan = fallback_plan(recipe)
        plan.warnings.append("KI-Aufbereitung fehlgeschlagen; sicherer Basisplan wird verwendet.")
        return plan, "fallback"


async def list_tandoor_recipes(settings: Any, query: str = "") -> list[dict[str, Any]]:
    if not settings.tandoor_url or not settings.tandoor_token:
        return [DEMO_RECIPE]
    headers = {"Authorization": f"Bearer {settings.tandoor_token}"}
    params: dict[str, Any] = {"page_size": 30}
    if query:
        params["query"] = query
    async with httpx.AsyncClient(timeout=35) as client:
        response = await client.get(f"{settings.tandoor_url.rstrip('/')}/api/recipe/", headers=headers, params=params)
        response.raise_for_status()
    rows = response.json().get("results", response.json())
    return [
        {
            "id": row["id"],
            "name": row.get("name") or "Unbenanntes Rezept",
            "description": row.get("description") or "",
            "image": row.get("image"),
            "servings": row.get("servings"),
        }
        for row in rows
    ]


async def get_tandoor_recipe(settings: Any, recipe_id: str) -> dict[str, Any]:
    if recipe_id == "demo-tomato-pasta" or not settings.tandoor_url or not settings.tandoor_token:
        return DEMO_RECIPE
    headers = {"Authorization": f"Bearer {settings.tandoor_token}"}
    async with httpx.AsyncClient(timeout=35) as client:
        response = await client.get(f"{settings.tandoor_url.rstrip('/')}/api/recipe/{recipe_id}/", headers=headers)
        response.raise_for_status()
        return response.json()


async def lookup_openfoodfacts(settings: Any, barcode: str) -> dict[str, Any]:
    cached = _off_cache.get(barcode)
    if cached and cached[0] > time.monotonic():
        return cached[1]
    fields = "code,product_name,product_name_de,brands,image_front_small_url,quantity,serving_size,nutriments.energy-kcal_100g,nutriments.proteins_100g,nutriments.carbohydrates_100g,nutriments.fat_100g"
    headers = {"User-Agent": settings.openfoodfacts_user_agent}
    url = f"{settings.openfoodfacts_url.rstrip('/')}/api/v3.6/product/{barcode}.json"
    async with httpx.AsyncClient(timeout=20, headers=headers) as client:
        response = await client.get(url, params={"fields": fields})
        response.raise_for_status()
    data = response.json()
    if data.get("status") != "success" and not data.get("product"):
        raise LookupError("Produkt bei Open Food Facts nicht gefunden")
    product = data.get("product") or {}
    result = {
        "barcode": str(product.get("code") or barcode),
        "name": product.get("product_name_de") or product.get("product_name") or "Unbekanntes Produkt",
        "brand": product.get("brands"),
        "image_url": product.get("image_front_small_url"),
        "quantity": product.get("quantity"),
        "nutrition": openfoodfacts_nutrition(product),
    }
    _off_cache[barcode] = (time.monotonic() + 300, result)
    return result


def _receipt_multiplier(value: str) -> int | None:
    match = re.search(r"(?:\b(\d+)\s*[x×*]\b|\bx\s*(\d+)\b)", value, re.IGNORECASE)
    return int(next(group for group in match.groups() if group)) if match else None


def _package_mass_g(value: str) -> tuple[float | None, bool]:
    matches = re.findall(r"(?<![\d.,])(\d+(?:[.,]\d+)?)\s*(kg|g|ml|l)\b", value, re.IGNORECASE)
    if not matches:
        return None, False
    amount_text, unit = matches[-1]
    amount = float(amount_text.replace(",", "."))
    unit = unit.casefold()
    if unit == "kg":
        return amount * 1000, False
    if unit == "g":
        return amount, False
    if unit == "l":
        return amount * 1000, True
    return amount, True


def extract_receipt(settings: Any, content: bytes, mime: str) -> tuple[dict[str, Any], str]:
    if not settings.openai_api_key:
        return ReceiptExtraction(warnings=["OpenAI ist nicht konfiguriert; bitte Positionen manuell erfassen."]).model_dump(), "manual"
    encoded = base64.b64encode(content).decode()
    prompt = """Analysiere das Foto eines deutschen Kassenbons direkt visuell und strukturiere den Einkauf.

Regeln:
- Erfasse nur physische Produkte, die in ein Lebensmittellager gehoeren.
- Pfand/PFAND/Einwegpfand/Mehrwegpfand darf niemals in `lines` stehen. Lege es als `ignored_lines`
  mit reason `deposit` ab. Rabatte kommen mit negativem Centbetrag und reason `discount` dorthin.
- Erkenne Multiplikatoren wie `6 x`, `x6`, `6*` oder sechs identische Zeilen. `quantity` ist die
  Packungsanzahl, `unit_quantity_g` das Gewicht einer Packung und `quantity_g` deren Gesamtgewicht.
- `unit_cost_cents` ist der Preis einer Packung, `total_cost_cents` der Preis aller Packungen dieser Zeile.
- `receipt_name` ist der Text so nah wie moeglich am Bon. `name` ist ein vorsichtig lesbarer Produktname.
- Einen Barcode nur uebernehmen, wenn er auf dem Foto wirklich sichtbar ist; sonst null.
- Keine Gewichte, Barcodes oder Preise erfinden. Unsicherheiten in `warnings` nennen.
- `receipt_total_cents` ist die tatsaechlich bezahlte Endsumme inklusive Pfand und nach Rabatten.
- Kontrolliere vor der Antwort, ob Produktzeilen plus ignorierte Pfand-/Rabattzeilen zur Endsumme passen.
Antworte ausschliesslich im vorgegebenen Schema."""
    try:
        response = OpenAI(api_key=settings.openai_api_key).responses.parse(
            model=settings.openai_model,
            reasoning={"effort": settings.openai_reasoning_effort},
            instructions=prompt,
            input=[{"role": "user", "content": [{"type": "input_text", "text": prompt}, {"type": "input_image", "image_url": f"data:{mime};base64,{encoded}"}]}],
            text_format=ReceiptExtraction,
        )
        extraction = response.output_parsed
        kept = []
        for line in extraction.lines:
            if re.search(r"\b(pfand|einwegpfand|mehrwegpfand|deposit)\b", f"{line.receipt_name or ''} {line.name}", re.IGNORECASE):
                extraction.ignored_lines.append(
                    ReceiptIgnoredLine(name=line.receipt_name or line.name, total_cost_cents=line.total_cost_cents, reason="deposit")
                )
                continue
            line.receipt_name = line.receipt_name or line.name
            multiplier = _receipt_multiplier(line.receipt_name)
            if multiplier:
                line.quantity = multiplier
            package_mass, liquid_approximation = _package_mass_g(line.receipt_name)
            if package_mass is not None:
                line.unit_quantity_g = package_mass
                line.quantity_g = package_mass * line.quantity
                if liquid_approximation:
                    extraction.warnings.append(
                        f"{line.receipt_name}: Volumen wurde für den Lagerbestand mit 1 ml = 1 g angenähert."
                    )
            elif line.unit_quantity_g is not None:
                line.quantity_g = line.unit_quantity_g * line.quantity
            else:
                line.quantity_g = None
            if line.unit_cost_cents is None:
                line.unit_cost_cents = round(line.total_cost_cents / line.quantity)
            kept.append(line)
        grouped = {}
        for line in kept:
            key = (" ".join(line.receipt_name.casefold().split()), line.unit_cost_cents, line.barcode)
            if key not in grouped:
                grouped[key] = line
                continue
            existing = grouped[key]
            existing.quantity += line.quantity
            existing.total_cost_cents += line.total_cost_cents
            if existing.unit_quantity_g is not None:
                existing.quantity_g = existing.unit_quantity_g * existing.quantity
        extraction.lines = list(grouped.values())
        return extraction.model_dump(), "review"
    except Exception:
        logger.exception("OpenAI receipt image extraction failed")
        return ReceiptExtraction(warnings=["Die KI-Erkennung ist fehlgeschlagen; bitte Positionen manuell erfassen."]).model_dump(), "manual"


def _mcp_payload(response: httpx.Response) -> dict[str, Any]:
    content_type = response.headers.get("content-type", "")
    if "text/event-stream" in content_type:
        for line in reversed(response.text.splitlines()):
            if line.startswith("data:"):
                return json.loads(line[5:].strip())
    return response.json()


async def _sparky_request(settings: Any, token: str, method: str, params: dict[str, Any]) -> dict[str, Any]:
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
    payload = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    async with httpx.AsyncClient(timeout=30) as client:
        response = await client.post(f"{settings.sparky_url.rstrip('/')}/mcp", headers=headers, json=payload)
        response.raise_for_status()
        data = _mcp_payload(response)
    if data.get("error"):
        raise RuntimeError(data["error"].get("message", "Sparky MCP Fehler"))
    return data


async def validate_sparky(settings: Any, token: str) -> None:
    if not settings.sparky_url:
        raise RuntimeError("Sparky-URL ist nicht konfiguriert")
    await _sparky_request(
        settings,
        token,
        "initialize",
        {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "Kitchen Ledger", "version": "0.2"}},
    )


async def _sparky_tool(settings: Any, token: str, arguments: dict[str, Any]) -> dict[str, Any]:
    return await _sparky_request(settings, token, "tools/call", {"name": "sparky_manage_food", "arguments": arguments})


async def export_to_sparky(settings: Any, token: str, name: str, items: list[dict[str, Any]]) -> str:
    if not settings.sparky_url or not token:
        return "skipped"
    total = {key: sum(float(item.get(key, 0)) for item in items) for key in ("grams", "kcal", "protein_g", "carbs_g", "fat_g")}
    food_name = f"{name} {date.today().isoformat()}"
    await _sparky_tool(
        settings,
        token,
        {"action": "create_food", "food_name": food_name, "calories": total["kcal"], "protein": total["protein_g"], "carbs": total["carbs_g"], "fat": total["fat_g"], "quantity": total["grams"], "unit": "g"},
    )
    await _sparky_tool(
        settings,
        token,
        {"action": "log_food", "food_name": food_name, "quantity": total["grams"], "unit": "g", "meal_type": "other", "entry_date": date.today().isoformat()},
    )
    return "sent"
