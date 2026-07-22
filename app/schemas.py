from typing import Literal

from pydantic import BaseModel, Field, field_validator


class ProductCreate(BaseModel):
    name: str
    barcode: str | None = None
    stock_g: float = Field(default=0, ge=0)
    cost_cents_per_100g: float = Field(default=0, ge=0)
    kcal_per_100g: float = Field(default=0, ge=0)
    protein_per_100g: float = Field(default=0, ge=0)
    carbs_per_100g: float = Field(default=0, ge=0)
    fat_per_100g: float = Field(default=0, ge=0)


class VesselInput(BaseModel):
    plan_key: str | None = None
    name: str
    kind: Literal["pot", "pan", "bowl", "tray"] = "pot"
    tare_g: float = Field(ge=0)


class SessionCreate(BaseModel):
    recipe_id: str = "demo-tomato-pasta"
    vessels: list[VesselInput]


class IngredientWeigh(BaseModel):
    product_id: int
    vessel_id: int
    grams: float = Field(gt=0)
    step_index: int | None = None


class TransferInput(BaseModel):
    source_vessel_id: int
    target_vessel_id: int
    grams: float = Field(gt=0)


class FinalizeVesselInput(BaseModel):
    gross_weight_g: float = Field(gt=0)


class StepInput(BaseModel):
    step: int = Field(ge=0)


class ServingItemInput(BaseModel):
    vessel_id: int
    grams: float = Field(gt=0)


class ServingCreate(BaseModel):
    session_id: int
    items: list[ServingItemInput] = Field(min_length=1)


class ScaleInput(BaseModel):
    grams: float
    stable: bool = True


class TopUpInput(BaseModel):
    user_id: int
    amount_cents: int = Field(gt=0)
    note: str = "Guthaben aufgeladen"


class BalanceAdjustmentInput(BaseModel):
    user_id: int
    amount_cents: int
    reason: str = Field(min_length=3, max_length=255)

    @field_validator("amount_cents")
    @classmethod
    def amount_must_not_be_zero(cls, value: int) -> int:
        if value == 0:
            raise ValueError("Betrag darf nicht null sein")
        return value


class LedgerCorrectionInput(BaseModel):
    entry_id: int
    reason: str = Field(min_length=3, max_length=255)


class InventoryAdjustmentInput(BaseModel):
    product_id: int
    actual_stock_g: float = Field(ge=0)
    reason: Literal["inventory", "spoilage", "damage", "return"]
    note: str = Field(min_length=3, max_length=255)


class DepositReturnInput(BaseModel):
    amount_cents: int = Field(gt=0)
    recipient_user_id: int | None = None
    note: str = Field(min_length=3, max_length=255)


class SessionCompleteInput(BaseModel):
    disposition: Literal["store", "discard"] | None = None
    note: str = Field(default="Kochvorgang abgeschlossen", max_length=255)


class SparkyLinkInput(BaseModel):
    api_key: str


class BarcodeLinkInput(BaseModel):
    barcode: str = Field(min_length=6, max_length=64)


class WithdrawalItem(BaseModel):
    product_id: int
    grams: float = Field(gt=0)


class HandoffCreate(BaseModel):
    kind: Literal["receipt", "withdrawal"]
    items: list[WithdrawalItem] = Field(default_factory=list)


class ReceiptLine(BaseModel):
    name: str
    receipt_name: str | None = None
    barcode: str | None = None
    quantity: int = Field(default=1, ge=1)
    unit_quantity_g: float | None = Field(default=None, gt=0)
    quantity_g: float | None = Field(default=None, gt=0)
    unit_cost_cents: int | None = Field(default=None, ge=0)
    total_cost_cents: int = Field(ge=0)
    kcal_per_100g: float = Field(default=0, ge=0)
    matched_from_history: bool = False


class ReceiptIgnoredLine(BaseModel):
    name: str
    total_cost_cents: int
    reason: Literal["deposit", "discount", "other"]


class ReceiptExtraction(BaseModel):
    lines: list[ReceiptLine] = Field(default_factory=list)
    ignored_lines: list[ReceiptIgnoredLine] = Field(default_factory=list)
    receipt_total_cents: int | None = Field(default=None, ge=0)
    warnings: list[str] = Field(default_factory=list)


class ReceiptConfirm(BaseModel):
    lines: list[ReceiptLine]
    ignored_lines: list[ReceiptIgnoredLine] = Field(default_factory=list)
    receipt_total_cents: int | None = Field(default=None, ge=0)


class RecipeIngredientPlan(BaseModel):
    product_hint: str
    target_g: float | None = None
    vessel_key: str


class RecipeVesselPlan(BaseModel):
    key: str
    name: str
    kind: Literal["pot", "pan", "bowl", "tray"]


class RecipeStepPlan(BaseModel):
    title: str
    instruction: str
    vessel_key: str | None = None
    action: Literal["weigh", "cook", "transfer", "wait", "serve"]
    ingredient: RecipeIngredientPlan | None = None
    source_vessel_key: str | None = None


class RecipePlan(BaseModel):
    title: str
    vessels: list[RecipeVesselPlan]
    steps: list[RecipeStepPlan]
    warnings: list[str] = Field(default_factory=list)
