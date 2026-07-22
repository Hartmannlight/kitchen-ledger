from __future__ import annotations

import asyncio
import hashlib
import io
import json
import logging
import secrets
from contextlib import asynccontextmanager
from datetime import timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import httpx
import qrcode
from authlib.integrations.starlette_client import OAuth
from authlib.integrations.base_client.errors import OAuthError
from fastapi import BackgroundTasks, Depends, FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session
from starlette.middleware.sessions import SessionMiddleware

from app.config import get_settings
from app.db import Base, SessionLocal, engine, get_db
from app.models import CookingEvent, CookingSession, ExportJob, Handoff, InventoryEvent, LedgerEntry, Product, ProductIdentity, Receipt, ReceiptProductAlias, ServingClaim, Site, User, Vessel, now_utc
from app.schemas import BalanceAdjustmentInput, BarcodeLinkInput, DepositReturnInput, FinalizeVesselInput, HandoffCreate, IngredientWeigh, InventoryAdjustmentInput, LedgerCorrectionInput, ProductCreate, ReceiptConfirm, ScaleInput, ServingCreate, SessionCompleteInput, SessionCreate, SparkyLinkInput, StepInput, TopUpInput, TransferInput
from app.seed import seed
from app.services.calculations import add_product, finalize_vessel, move_between_vessels, per_100g, take_serving
from app.services.integrations import DEMO_RECIPE, compile_recipe, export_to_sparky, extract_receipt, get_tandoor_recipe, list_tandoor_recipes, lookup_openfoodfacts, validate_sparky
from app.services.scale import EventHub, ScaleGateway
from app.services.security import decrypt_secret, encrypt_secret

settings = get_settings()
logger = logging.getLogger(__name__)
scale = ScaleGateway(settings)
events = EventHub()
oauth = OAuth()
if settings.auth_mode == "authentik" and settings.authentik_issuer:
    oauth.register(
        name="authentik",
        client_id=settings.authentik_client_id,
        client_secret=settings.authentik_client_secret,
        server_metadata_url=f"{settings.authentik_issuer.rstrip('/')}/.well-known/openid-configuration",
        client_kwargs={"scope": "openid profile email"},
    )


def backfill_inventory_audit(db: Session) -> None:
    """Create idempotent deposit audit rows for receipts confirmed before this feature."""

    receipts = db.scalars(
        select(Handoff).where(Handoff.kind == "receipt", Handoff.status == "completed")
    ).all()
    for handoff in receipts:
        reference = f"handoff:{handoff.id}"
        existing = db.scalar(
            select(InventoryEvent).where(
                InventoryEvent.kind == "deposit_purchase",
                InventoryEvent.reference == reference,
            )
        )
        if existing:
            continue
        deposit_cents = sum(
            max(0, int(line.get("total_cost_cents", 0)))
            for line in handoff.payload.get("ignored_lines", [])
            if line.get("reason") == "deposit"
        )
        if deposit_cents:
            db.add(
                InventoryEvent(
                    actor_user_id=handoff.actor_user_id,
                    kind="deposit_purchase",
                    value_delta_cents=deposit_cents,
                    reference=reference,
                    note="Pfand aus frueherem Einkauf",
                )
            )
    db.commit()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    Base.metadata.create_all(engine)
    with SessionLocal() as db:
        seed(db)
        backfill_inventory_audit(db)
    scale.start()
    yield
    scale.stop()


app = FastAPI(title="Kitchen Ledger API", version="0.1.0", lifespan=lifespan)
app.add_middleware(SessionMiddleware, secret_key=settings.session_secret, same_site="lax", https_only=settings.environment == "production")
STATIC = Path(__file__).parent / "static"
UPLOADS = Path("data/uploads")
UPLOADS.mkdir(parents=True, exist_ok=True)
app.mount("/static", StaticFiles(directory=STATIC), name="static")


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def serialize_product(row: Product) -> dict:
    identity = row.identity
    return {
        **{key: getattr(row, key) for key in ("id", "name", "barcode", "stock_g", "cost_cents_per_100g")},
        "brand": identity.brand if identity else None,
        "image_url": identity.image_url if identity else None,
        "identity_source": identity.source if identity else ("legacy" if row.barcode else "manual"),
        "nutrition_available": bool(row.barcode or row.kcal_per_100g),
    }


def serialize_vessel(row: Vessel) -> dict:
    return {**{key: getattr(row, key) for key in ("id", "plan_key", "name", "kind", "tare_g", "ingredient_mass_g", "remaining_mass_g", "kcal", "cost_cents", "protein_g", "carbs_g", "fat_g", "finalized")}, "per_100g": per_100g(row)}


def serialize_session(row: CookingSession) -> dict:
    return {"id": row.id, "recipe_name": row.recipe_name, "status": row.status, "plan": row.plan, "active_step": row.active_step, "vessels": [serialize_vessel(v) for v in row.vessels]}


def balance(db: Session, user_id: int) -> int:
    return int(db.scalar(select(func.coalesce(func.sum(LedgerEntry.amount_cents), 0)).where(LedgerEntry.user_id == user_id)) or 0)


def current_user(request: Request, db: Session) -> User | None:
    # A deliberately activated kitchen terminal must never become a personal device.
    if request.session.get("terminal"):
        return None
    user_id = request.session.get("user_id")
    return db.get(User, user_id) if user_id else None


def require_user(request: Request, db: Session) -> User:
    user = current_user(request, db)
    if not user:
        raise HTTPException(401, "Bitte zuerst anmelden")
    return user


def require_admin(request: Request, db: Session) -> User:
    user = require_user(request, db)
    if not user.is_admin:
        raise HTTPException(403, "Diese Aktion ist nur fuer die Administration erlaubt")
    return user


def deposit_balance(db: Session) -> int:
    return int(
        db.scalar(
            select(func.coalesce(func.sum(InventoryEvent.value_delta_cents), 0)).where(
                InventoryEvent.kind.in_({"deposit_purchase", "deposit_return"})
            )
        )
        or 0
    )


def terminal_allowed(request: Request) -> bool:
    return not settings.kiosk_token or bool(request.session.get("terminal"))


def require_terminal(request: Request) -> None:
    if not terminal_allowed(request):
        raise HTTPException(403, "Dieses Geraet ist nicht als Kuechenterminal aktiviert")


def event(db: Session, session_id: int, event_type: str, payload: dict):
    db.add(CookingEvent(session_id=session_id, event_type=event_type, payload=payload))


@app.get("/health")
def health():
    return {"status": "ok", "scale": scale.snapshot()["connected"]}


@app.get("/api/bootstrap")
def bootstrap(request: Request, db: Session = Depends(get_db)):
    me = current_user(request, db)
    active = db.scalar(
        select(CookingSession)
        .where(CookingSession.status.in_({"preparing", "cooking", "serving"}))
        .order_by(CookingSession.id.desc())
    )
    site = db.scalar(select(Site).limit(1))
    return {
        "app_name": settings.app_name,
        "site": {"id": site.public_id, "name": site.name, "slug": site.slug} if site else None,
        "terminal": terminal_allowed(request),
        "terminal_session": bool(request.session.get("terminal")),
        "auth_mode": settings.auth_mode,
        "me": ({"id": me.id, "name": me.name, "balance_cents": balance(db, me.id), "sparky_linked": bool(me.sparky_token), "is_admin": me.is_admin} if me else None),
        "balance_mode": "clearing",
        "deposit_balance_cents": deposit_balance(db) if me and me.is_admin else None,
        "products": [serialize_product(p) for p in db.scalars(select(Product).where(Product.stock_g > 1e-6).order_by(Product.name)).all()],
        "active_session": serialize_session(active) if active else None,
        "scale": scale.snapshot(),
        "integrations": {"tandoor": bool(settings.tandoor_url), "openai": bool(settings.openai_api_key), "authentik": settings.auth_mode == "authentik", "mqtt": bool(settings.mqtt_url), "sparky": bool(settings.sparky_url)},
    }


@app.get("/terminal/activate")
def activate_terminal(token: str, request: Request):
    if not settings.kiosk_token or not secrets.compare_digest(token, settings.kiosk_token):
        raise HTTPException(403, "Aktivierungscode ist ungueltig")
    request.session["terminal"] = True
    return RedirectResponse("/")


@app.get("/api/auth/demo-users")
def demo_users(db: Session = Depends(get_db)):
    if settings.auth_mode != "demo":
        raise HTTPException(404)
    users = db.scalars(select(User).order_by(User.name)).all()
    return [{"id": u.id, "name": u.name} for u in users]


@app.get("/auth/login")
async def login(request: Request, next: str = "/"):
    if settings.auth_mode != "authentik" or not oauth.authentik:
        return RedirectResponse("/")
    request.session["next"] = next if next.startswith("/") else "/"
    return await oauth.authentik.authorize_redirect(request, f"{settings.public_base_url.rstrip('/')}/auth/callback")


@app.get("/auth/callback")
async def auth_callback(request: Request, db: Session = Depends(get_db)):
    try:
        token = await oauth.authentik.authorize_access_token(request)
    except OAuthError:
        next_path = request.session.get("next", "/")
        return RedirectResponse(f"/auth/login?next={next_path}")
    except Exception:
        logger.exception("Authentik callback failed")
        if request.session.pop("auth_retry", False):
            return RedirectResponse("/?auth_error=1")
        request.session["auth_retry"] = True
        next_path = request.session.get("next", "/")
        return RedirectResponse(f"/auth/login?next={next_path}")
    request.session.pop("auth_retry", None)
    profile = token.get("userinfo") or await oauth.authentik.userinfo(token=token)
    groups = profile.get("groups") or []
    is_admin = bool(settings.authentik_admin_group and settings.authentik_admin_group in groups)
    user = db.scalar(select(User).where(User.subject == profile["sub"]))
    if not user:
        user = User(subject=profile["sub"], name=profile.get("name") or profile.get("preferred_username", "Benutzer"), email=profile.get("email"), is_admin=is_admin)
        db.add(user)
    else:
        user.name = profile.get("name") or profile.get("preferred_username") or user.name
        user.email = profile.get("email") or user.email
        user.is_admin = is_admin
    db.commit()
    db.refresh(user)
    request.session["user_id"] = user.id
    return RedirectResponse(request.session.pop("next", "/"))


@app.post("/auth/demo/{user_id}")
def demo_login(user_id: int, request: Request, db: Session = Depends(get_db)):
    if settings.auth_mode != "demo" or not db.get(User, user_id):
        raise HTTPException(404)
    request.session["user_id"] = user_id
    return {"ok": True}


@app.post("/auth/logout")
def logout(request: Request):
    request.session.clear()
    return {"ok": True}


@app.get("/api/products")
def products(barcode: str | None = None, q: str | None = None, db: Session = Depends(get_db)):
    query = select(Product).where(Product.stock_g > 1e-6)
    if barcode:
        query = query.where(Product.barcode == barcode)
    if q:
        query = query.where(func.lower(Product.name).contains(q.lower()))
    return [serialize_product(row) for row in db.scalars(query.order_by(Product.name)).all()]


@app.post("/api/products")
def create_product(payload: ProductCreate, db: Session = Depends(get_db)):
    row = Product(**payload.model_dump())
    db.add(row)
    db.commit()
    db.refresh(row)
    return serialize_product(row)


@app.get("/api/openfoodfacts/{barcode}")
async def openfoodfacts_product(barcode: str):
    try:
        return await lookup_openfoodfacts(settings, barcode)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(502, "Open Food Facts ist gerade nicht erreichbar") from exc


@app.put("/api/products/{product_id}/barcode")
async def link_product_barcode(product_id: int, payload: BarcodeLinkInput, db: Session = Depends(get_db)):
    product = db.get(Product, product_id)
    if not product:
        raise HTTPException(404)
    duplicate = db.scalar(select(Product).where(Product.barcode == payload.barcode, Product.id != product_id))
    if duplicate:
        raise HTTPException(409, "Dieser Barcode gehoert bereits zu einem anderen Lagerartikel")
    try:
        off = await lookup_openfoodfacts(settings, payload.barcode)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    product.barcode = off["barcode"]
    product.name = off["name"] or product.name
    identity = product.identity or ProductIdentity(product=product)
    identity.brand = off.get("brand")
    identity.image_url = off.get("image_url")
    identity.source = "openfoodfacts"
    identity.source_code = off["barcode"]
    db.add(identity)
    db.execute(
        update(ReceiptProductAlias)
        .where(ReceiptProductAlias.product_id == product.id)
        .values(barcode=product.barcode, updated_at=now_utc())
    )
    db.commit()
    db.refresh(product)
    return {"product": serialize_product(product), "nutrition": off["nutrition"]}


@app.get("/api/recipes")
async def recipes(q: str = ""):
    try:
        return await list_tandoor_recipes(settings, q)
    except httpx.HTTPError as exc:
        return JSONResponse([DEMO_RECIPE], headers={"X-Integration-Warning": str(exc)})


@app.post("/api/recipes/{recipe_id}/compile")
async def recipe_compile(recipe_id: str):
    recipe = await get_tandoor_recipe(settings, recipe_id)
    plan, compiler = compile_recipe(settings, recipe)
    return {"plan": plan.model_dump(), "compiler": compiler}


@app.post("/api/sessions")
async def create_session(payload: SessionCreate, db: Session = Depends(get_db)):
    active = db.scalar(
        select(CookingSession).where(
            CookingSession.status.in_({"preparing", "cooking", "serving"})
        )
    )
    if active:
        raise HTTPException(
            409,
            f'„{active.recipe_name}“ ist noch aktiv. Bitte zuerst fortsetzen oder abbrechen.',
        )
    recipe = await get_tandoor_recipe(settings, payload.recipe_id)
    plan, compiler = compile_recipe(settings, recipe)
    row = CookingSession(recipe_source_id=payload.recipe_id, recipe_name=plan.title, plan=plan.model_dump())
    db.add(row)
    db.flush()
    for index, vessel in enumerate(payload.vessels):
        values = vessel.model_dump()
        values["plan_key"] = values.get("plan_key") or (plan.vessels[index].key if index < len(plan.vessels) else None)
        db.add(Vessel(session_id=row.id, **values))
    event(db, row.id, "session_created", {"compiler": compiler})
    db.commit()
    db.refresh(row)
    return serialize_session(row)


@app.get("/api/sessions/{session_id}")
def get_session(session_id: int, db: Session = Depends(get_db)):
    row = db.get(CookingSession, session_id)
    if not row:
        raise HTTPException(404)
    return serialize_session(row)


@app.post("/api/sessions/{session_id}/complete")
def complete_session(
    session_id: int,
    payload: SessionCompleteInput,
    request: Request,
    db: Session = Depends(get_db),
):
    require_terminal(request)
    row = db.get(CookingSession, session_id)
    if not row:
        raise HTTPException(404)
    remaining = [v for v in row.vessels if v.remaining_mass_g > 1e-6]
    if remaining and not payload.disposition:
        raise HTTPException(409, "Bitte festlegen, was mit dem Restessen geschehen soll")
    actor = current_user(request, db)
    if payload.disposition == "store":
        for vessel in remaining:
            product_name = f"{row.recipe_name} – {vessel.name}"
            product = db.scalar(select(Product).where(Product.name == product_name))
            grams = vessel.remaining_mass_g
            old_grams = product.stock_g if product else 0
            old_value = old_grams * product.cost_cents_per_100g / 100 if product else 0
            total_grams = old_grams + grams
            values = {
                "cost_cents_per_100g": (old_value + vessel.cost_cents) / total_grams * 100,
                "kcal_per_100g": vessel.kcal / grams * 100,
                "protein_per_100g": vessel.protein_g / grams * 100,
                "carbs_per_100g": vessel.carbs_g / grams * 100,
                "fat_per_100g": vessel.fat_g / grams * 100,
            }
            if product:
                product.stock_g = total_grams
                for key, value in values.items():
                    setattr(product, key, value)
            else:
                product = Product(name=product_name, stock_g=grams, **values)
                db.add(product)
                db.flush()
            db.add(
                InventoryEvent(
                    product_id=product.id,
                    actor_user_id=actor.id if actor else None,
                    kind="leftover_store",
                    quantity_delta_g=grams,
                    value_delta_cents=round(vessel.cost_cents),
                    reference=f"session:{row.id}",
                    note=payload.note,
                )
            )
    elif payload.disposition == "discard":
        for vessel in remaining:
            db.add(
                InventoryEvent(
                    actor_user_id=actor.id if actor else None,
                    kind="food_waste",
                    quantity_delta_g=-vessel.remaining_mass_g,
                    value_delta_cents=-round(vessel.cost_cents),
                    reference=f"session:{row.id}",
                    note=payload.note,
                )
            )
    for vessel in remaining:
        vessel.remaining_mass_g = 0
        vessel.kcal = vessel.cost_cents = 0
        vessel.protein_g = vessel.carbs_g = vessel.fat_g = 0
    db.execute(
        update(ServingClaim)
        .where(ServingClaim.session_id == row.id, ServingClaim.status == "pending")
        .values(status="cancelled")
    )
    row.status = "done"
    event(db, row.id, "session_completed", {"disposition": payload.disposition})
    db.commit()
    return {"status": "done", "disposition": payload.disposition}


@app.post("/api/sessions/{session_id}/cancel")
def cancel_session(session_id: int, request: Request, db: Session = Depends(get_db)):
    require_terminal(request)
    row = db.get(CookingSession, session_id)
    if not row:
        raise HTTPException(404)
    if row.status not in {"preparing", "cooking"} or any(v.finalized for v in row.vessels):
        raise HTTPException(409, "Gekochte oder ausgegebene Lebensmittel muessen als Restessen oder Schwund abgeschlossen werden")
    ingredient_events = db.scalars(
        select(CookingEvent).where(
            CookingEvent.session_id == row.id,
            CookingEvent.event_type == "ingredient_weighed",
        )
    ).all()
    restored: dict[int, float] = {}
    for item in ingredient_events:
        product_id = int(item.payload.get("product_id", 0))
        grams = float(item.payload.get("grams", 0))
        if product_id and grams > 0:
            restored[product_id] = restored.get(product_id, 0) + grams
    for product_id, grams in restored.items():
        product = db.get(Product, product_id)
        if product:
            product.stock_g += grams
    row.status = "done"
    event(db, row.id, "session_cancelled", {"restored": restored})
    db.commit()
    return {"status": "cancelled", "restored_grams": sum(restored.values())}


@app.post("/api/sessions/{session_id}/step")
def set_step(session_id: int, payload: StepInput, db: Session = Depends(get_db)):
    row = db.get(CookingSession, session_id)
    if not row or payload.step >= len(row.plan.get("steps", [])):
        raise HTTPException(400, "Ungültiger Schritt")
    row.active_step = payload.step
    row.status = "cooking"
    event(db, row.id, "step_changed", {"step": payload.step})
    db.commit()
    return serialize_session(row)


@app.post("/api/sessions/{session_id}/ingredients")
async def weigh_ingredient(session_id: int, payload: IngredientWeigh, db: Session = Depends(get_db)):
    session = db.get(CookingSession, session_id)
    product = db.get(Product, payload.product_id)
    vessel = db.get(Vessel, payload.vessel_id)
    if not session or not product or not vessel or vessel.session_id != session_id:
        raise HTTPException(404)
    if product.stock_g + 1e-6 < payload.grams:
        raise HTTPException(409, f"Nur {product.stock_g:.0f} g {product.name} auf Lager")
    if vessel.finalized:
        raise HTTPException(409, "Finalisiertes Gefäß kann nicht verändert werden")
    product.stock_g = max(0.0, product.stock_g - payload.grams)
    nutrition = {
        "kcal_per_100g": product.kcal_per_100g,
        "protein_per_100g": product.protein_per_100g,
        "carbs_per_100g": product.carbs_per_100g,
        "fat_per_100g": product.fat_per_100g,
    }
    nutrition_source = "legacy"
    if product.barcode:
        try:
            nutrition = (await lookup_openfoodfacts(settings, product.barcode))["nutrition"]
            nutrition_source = "openfoodfacts"
        except (LookupError, httpx.HTTPError):
            nutrition_source = "legacy-fallback"
    snapshot = SimpleNamespace(cost_cents_per_100g=product.cost_cents_per_100g, **nutrition)
    portion = add_product(vessel, snapshot, payload.grams)
    event(db, session_id, "ingredient_weighed", {"product_id": product.id, "product": product.name, "vessel_id": vessel.id, "nutrition_source": nutrition_source, "nutrition_snapshot": nutrition, **portion.__dict__})
    if payload.step_index is not None:
        session.active_step = min(payload.step_index + 1, len(session.plan.get("steps", [])) - 1)
    session.status = "cooking"
    db.commit()
    return serialize_session(session)


@app.post("/api/sessions/{session_id}/transfer")
def transfer(session_id: int, payload: TransferInput, db: Session = Depends(get_db)):
    session = db.get(CookingSession, session_id)
    source = db.get(Vessel, payload.source_vessel_id)
    target = db.get(Vessel, payload.target_vessel_id)
    if not session or not source or not target or source.session_id != session_id or target.session_id != session_id or source.id == target.id:
        raise HTTPException(400, "Ungültige Gefäßauswahl")
    try:
        portion = move_between_vessels(source, target, payload.grams)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    event(db, session_id, "transfer", {"source": source.id, "target": target.id, **portion.__dict__})
    db.commit()
    return serialize_session(session)


@app.post("/api/vessels/{vessel_id}/finalize")
def finish_vessel(vessel_id: int, payload: FinalizeVesselInput, db: Session = Depends(get_db)):
    vessel = db.get(Vessel, vessel_id)
    if not vessel:
        raise HTTPException(404)
    before = vessel.ingredient_mass_g
    try:
        net = finalize_vessel(vessel, payload.gross_weight_g)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    event(db, vessel.session_id, "vessel_finalized", {"vessel_id": vessel.id, "net_g": net, "mass_change_g": net - before})
    session = db.get(CookingSession, vessel.session_id)
    if all(v.finalized for v in session.vessels):
        session.status = "serving"
    db.commit()
    return serialize_session(session)


@app.post("/api/servings")
def create_serving(payload: ServingCreate, request: Request, db: Session = Depends(get_db)):
    session = db.get(CookingSession, payload.session_id)
    if not session:
        raise HTTPException(404)
    portions = []
    for item in payload.items:
        vessel = db.get(Vessel, item.vessel_id)
        if not vessel or vessel.session_id != session.id:
            raise HTTPException(400, "Gefäß gehört nicht zum Kochvorgang")
        if not vessel.finalized or item.grams > vessel.remaining_mass_g + 1e-6:
            raise HTTPException(409, f"Nicht genug Essen in {vessel.name}")
        ratio = item.grams / vessel.remaining_mass_g
        portions.append({
            "vessel_id": vessel.id,
            "vessel_name": vessel.name,
            "grams": item.grams,
            "kcal": vessel.kcal * ratio,
            "cost_cents": vessel.cost_cents * ratio,
            "protein_g": vessel.protein_g * ratio,
            "carbs_g": vessel.carbs_g * ratio,
            "fat_g": vessel.fat_g * ratio,
        })
    token = secrets.token_urlsafe(24)
    claim = ServingClaim(
        token_hash=token_hash(token), session_id=session.id,
        total_grams=sum(i["grams"] for i in portions), total_kcal=sum(i["kcal"] for i in portions),
        total_cost_cents=sum(i["cost_cents"] for i in portions), items=portions,
        expires_at=now_utc() + timedelta(minutes=settings.claim_ttl_minutes),
    )
    db.add(claim)
    event(db, session.id, "serving_reserved", {"grams": claim.total_grams, "kcal": claim.total_kcal, "cost_cents": claim.total_cost_cents})
    db.commit()
    claim_url = f"{settings.public_base_url.rstrip('/')}/claim/{token}"
    return {"token": token, "claim_url": claim_url, "qr_url": f"/api/claims/{token}/qr.png", "grams": claim.total_grams, "kcal": claim.total_kcal, "cost_cents": claim.total_cost_cents, "expires_at": claim.expires_at.isoformat()}


def get_claim_or_404(db: Session, token: str) -> ServingClaim:
    row = db.scalar(select(ServingClaim).where(ServingClaim.token_hash == token_hash(token)))
    if not row:
        raise HTTPException(404, "Portion nicht gefunden")
    return row


@app.get("/api/claims/{token}")
def claim_details(token: str, db: Session = Depends(get_db)):
    row = get_claim_or_404(db, token)
    status = "expired" if row.status == "pending" and (row.expires_at if row.expires_at.tzinfo else row.expires_at.replace(tzinfo=timezone.utc)) < now_utc() else row.status
    return {"status": status, "grams": row.total_grams, "kcal": row.total_kcal, "cost_cents": row.total_cost_cents, "items": row.items, "expires_at": row.expires_at.isoformat()}


@app.post("/api/claims/{token}/cancel")
def cancel_claim(token: str, request: Request, db: Session = Depends(get_db)):
    require_terminal(request)
    row = get_claim_or_404(db, token)
    if row.status != "pending":
        raise HTTPException(409, "Diese Portion kann nicht mehr abgebrochen werden")
    row.status = "cancelled"
    event(db, row.session_id, "serving_cancelled", {"claim_id": row.id})
    db.commit()
    return {"status": "cancelled"}


@app.get("/api/claims/{token}/qr.png")
def claim_qr(token: str, db: Session = Depends(get_db)):
    get_claim_or_404(db, token)
    image = qrcode.make(f"{settings.public_base_url.rstrip('/')}/claim/{token}")
    output = io.BytesIO()
    image.save(output, format="PNG")
    return Response(output.getvalue(), media_type="image/png", headers={"Cache-Control": "no-store"})


async def run_sparky_export(job_id: int, user_token: str | None, name: str, items: list[dict]):
    with SessionLocal() as db:
        job = db.get(ExportJob, job_id)
        try:
            job.detail = await export_to_sparky(settings, decrypt_secret(user_token), name, items)
            job.status = "sent" if job.detail == "sent" else "skipped"
        except Exception as exc:
            job.status = "failed"
            job.detail = str(exc)[:1000]
        db.commit()


@app.post("/api/claims/{token}/claim")
def claim_serving(token: str, request: Request, background: BackgroundTasks, db: Session = Depends(get_db)):
    user = require_user(request, db)
    row = get_claim_or_404(db, token)
    expires = row.expires_at if row.expires_at.tzinfo else row.expires_at.replace(tzinfo=timezone.utc)
    if row.status != "pending" or expires < now_utc():
        raise HTTPException(409, "QR-Code wurde bereits verwendet oder ist abgelaufen")
    result = db.execute(update(ServingClaim).where(ServingClaim.id == row.id, ServingClaim.status == "pending").values(status="claimed", claimed_by_id=user.id, claimed_at=now_utc()))
    if result.rowcount != 1:
        db.rollback()
        raise HTTPException(409, "QR-Code wurde gerade anderweitig verwendet")
    actual_items = []
    try:
        for item in row.items:
            vessel = db.get(Vessel, item["vessel_id"])
            if not vessel:
                raise ValueError("Gefäß nicht mehr verfügbar")
            portion = take_serving(vessel, item["grams"])
            actual_items.append({"vessel_id": vessel.id, "vessel_name": vessel.name, **portion.__dict__})
    except ValueError as exc:
        db.rollback()
        raise HTTPException(409, "Die Portion ist inzwischen nicht mehr vollständig verfügbar") from exc
    row.items = actual_items
    row.total_grams = sum(item["grams"] for item in actual_items)
    row.total_kcal = sum(item["kcal"] for item in actual_items)
    row.total_cost_cents = sum(item["cost_cents"] for item in actual_items)
    charge = -round(row.total_cost_cents)
    db.add(LedgerEntry(user_id=user.id, amount_cents=charge, kind="meal", reference=f"claim:{row.id}", note="Gekochte Portion"))
    job = ExportJob(claim_id=row.id, user_id=user.id)
    db.add(job)
    db.flush()
    db.commit()
    background.add_task(run_sparky_export, job.id, user.sparky_token, "Kitchen Ledger Portion", row.items)
    result = {"status": "claimed", "user": user.name, "balance_cents": balance(db, user.id), "charged_cents": -charge}
    events.publish({"type": "claim", "claim_id": row.id, **result})
    return result


@app.post("/api/wallet/topup")
def topup(payload: TopUpInput, request: Request, db: Session = Depends(get_db)):
    require_admin(request, db)
    if not db.get(User, payload.user_id):
        raise HTTPException(404)
    db.add(LedgerEntry(user_id=payload.user_id, amount_cents=payload.amount_cents, kind="topup", note=payload.note))
    db.commit()
    return {"balance_cents": balance(db, payload.user_id)}


@app.post("/api/admin/balance-adjustments")
def adjust_balance(
    payload: BalanceAdjustmentInput,
    request: Request,
    db: Session = Depends(get_db),
):
    admin = require_admin(request, db)
    user = db.get(User, payload.user_id)
    if not user:
        raise HTTPException(404, "Person nicht gefunden")
    entry = LedgerEntry(
        user_id=user.id,
        amount_cents=payload.amount_cents,
        kind="adjustment",
        reference=f"admin:{admin.id}",
        note=payload.reason,
    )
    db.add(entry)
    db.commit()
    return {"entry_id": entry.id, "balance_cents": balance(db, user.id)}


@app.post("/api/admin/ledger-corrections")
def correct_ledger_entry(
    payload: LedgerCorrectionInput,
    request: Request,
    db: Session = Depends(get_db),
):
    admin = require_admin(request, db)
    original = db.get(LedgerEntry, payload.entry_id)
    if not original:
        raise HTTPException(404, "Buchung nicht gefunden")
    if original.kind == "correction":
        raise HTTPException(409, "Eine Gegenbuchung kann nicht erneut storniert werden")
    existing = db.scalar(
        select(LedgerEntry).where(LedgerEntry.reference == f"correction:{original.id}")
    )
    if existing:
        raise HTTPException(409, "Diese Buchung wurde bereits korrigiert")
    correction = LedgerEntry(
        user_id=original.user_id,
        amount_cents=-original.amount_cents,
        kind="correction",
        reference=f"correction:{original.id}",
        note=f"Korrektur durch {admin.name}: {payload.reason}",
    )
    db.add(correction)
    db.commit()
    return {
        "entry_id": correction.id,
        "corrected_entry_id": original.id,
        "balance_cents": balance(db, original.user_id),
    }


@app.post("/api/admin/inventory-adjustments")
def adjust_inventory(
    payload: InventoryAdjustmentInput,
    request: Request,
    db: Session = Depends(get_db),
):
    admin = require_admin(request, db)
    product = db.get(Product, payload.product_id)
    if not product:
        raise HTTPException(404, "Lagerartikel nicht gefunden")
    delta = payload.actual_stock_g - product.stock_g
    value_delta = round(delta * product.cost_cents_per_100g / 100)
    product.stock_g = payload.actual_stock_g
    audit = InventoryEvent(
        product_id=product.id,
        actor_user_id=admin.id,
        kind=payload.reason,
        quantity_delta_g=delta,
        value_delta_cents=value_delta,
        reference=f"product:{product.id}",
        note=payload.note,
    )
    db.add(audit)
    db.commit()
    return {
        "event_id": audit.id,
        "product": serialize_product(product),
        "quantity_delta_g": delta,
        "value_delta_cents": value_delta,
    }


@app.post("/api/admin/deposits/return")
def return_deposit(
    payload: DepositReturnInput,
    request: Request,
    db: Session = Depends(get_db),
):
    admin = require_admin(request, db)
    available = deposit_balance(db)
    if payload.amount_cents > available:
        raise HTTPException(409, f"Es sind nur {available / 100:.2f} Euro Pfand erfasst")
    recipient = db.get(User, payload.recipient_user_id) if payload.recipient_user_id else None
    if payload.recipient_user_id and not recipient:
        raise HTTPException(404, "Empfaenger nicht gefunden")
    audit = InventoryEvent(
        actor_user_id=admin.id,
        kind="deposit_return",
        value_delta_cents=-payload.amount_cents,
        reference="deposit",
        note=payload.note,
    )
    db.add(audit)
    db.flush()
    if recipient:
        db.add(
            LedgerEntry(
                user_id=recipient.id,
                amount_cents=-payload.amount_cents,
                kind="deposit_return",
                reference=f"inventory-event:{audit.id}",
                note=f"Pfandgeld bar erhalten: {payload.note}",
            )
        )
    db.commit()
    return {
        "event_id": audit.id,
        "deposit_balance_cents": deposit_balance(db),
        "recipient_balance_cents": balance(db, recipient.id) if recipient else None,
    }


@app.get("/api/admin/users")
def admin_users(request: Request, db: Session = Depends(get_db)):
    user = require_user(request, db)
    if not user.is_admin:
        raise HTTPException(403)
    rows = db.scalars(select(User).order_by(User.name)).all()
    return [{"id": row.id, "name": row.name, "balance_cents": balance(db, row.id)} for row in rows]


@app.get("/api/admin/ledger-entries")
def admin_ledger_entries(request: Request, db: Session = Depends(get_db)):
    require_admin(request, db)
    rows = db.scalars(select(LedgerEntry).order_by(LedgerEntry.id.desc()).limit(100)).all()
    corrected = {
        int(row.reference.split(":", 1)[1])
        for row in rows
        if row.kind == "correction"
        and row.reference
        and row.reference.startswith("correction:")
    }
    return [
        {
            "id": row.id,
            "user": row.user.name,
            "amount_cents": row.amount_cents,
            "kind": row.kind,
            "note": row.note,
            "created_at": row.created_at.isoformat(),
            "corrected": row.id in corrected,
        }
        for row in rows
    ]


@app.put("/api/users/{user_id}/sparky")
async def link_sparky(user_id: int, payload: SparkyLinkInput, request: Request, db: Session = Depends(get_db)):
    current = require_user(request, db)
    if current.id != user_id and not current.is_admin:
        raise HTTPException(403)
    user = db.get(User, user_id)
    if not user:
        raise HTTPException(404)
    key = payload.api_key.strip()
    if key:
        try:
            await validate_sparky(settings, key)
        except Exception as exc:
            raise HTTPException(400, "Der Sparky-Schluessel konnte nicht validiert werden") from exc
    user.sparky_token = encrypt_secret(key) if key else None
    db.commit()
    return {"linked": bool(user.sparky_token)}


@app.get("/api/scale")
def scale_state():
    return scale.snapshot()


@app.post("/api/scale/simulate")
def simulate_scale(payload: ScaleInput):
    if settings.environment == "production" and settings.mqtt_url:
        raise HTTPException(403, "Simulator ist bei aktiver Produktionswaage deaktiviert")
    scale.update(payload.grams, payload.stable)
    events.publish({"type": "scale", **scale.snapshot()})
    return scale.snapshot()


@app.get("/api/events")
async def event_stream(request: Request):
    async def stream():
        async for queue in events.subscribe():
            while not await request.is_disconnected():
                try:
                    item = await asyncio.wait_for(queue.get(), timeout=15)
                    yield f"data: {json.dumps(item)}\n\n"
                except TimeoutError:
                    yield ": keepalive\n\n"
    return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


def normalize_receipt_name(value: str) -> str:
    return " ".join(value.casefold().split())[:255]


def receipt_unit_cost(line) -> int:
    explicit = getattr(line, "unit_cost_cents", None) if not isinstance(line, dict) else line.get("unit_cost_cents")
    if explicit is not None:
        return round(explicit)
    total = getattr(line, "total_cost_cents", 0) if not isinstance(line, dict) else line.get("total_cost_cents", 0)
    quantity = getattr(line, "quantity", 1) if not isinstance(line, dict) else line.get("quantity", 1)
    return round(total / max(1, quantity or 1))


def receipt_price_check(lines, ignored_lines, receipt_total_cents: int | None) -> dict:
    item_total = sum(int(getattr(line, "total_cost_cents", 0)) for line in lines)
    ignored_total = sum(int(getattr(line, "total_cost_cents", 0)) for line in ignored_lines)
    calculated = item_total + ignored_total
    difference = None if receipt_total_cents is None else int(receipt_total_cents) - calculated
    return {
        "item_total_cents": item_total,
        "ignored_total_cents": ignored_total,
        "calculated_total_cents": calculated,
        "receipt_total_cents": receipt_total_cents,
        "difference_cents": difference,
        "ok": difference is None or abs(difference) <= 1,
    }


def validate_receipt_lines(lines) -> None:
    if not lines:
        raise HTTPException(400, "Mindestens eine Produktposition ist erforderlich")
    missing = [line.name for line in lines if line.quantity_g is None or line.quantity_g <= 0]
    if missing:
        raise HTTPException(400, f"Gesamtgewicht fehlt: {', '.join(missing)}")


def apply_receipt_aliases(db: Session, extraction: dict) -> dict:
    for line in extraction.get("lines", []):
        receipt_name = line.get("receipt_name") or line.get("name") or ""
        line["receipt_name"] = receipt_name
        if line.get("barcode") or not receipt_name:
            continue
        alias = db.scalar(
            select(ReceiptProductAlias).where(
                ReceiptProductAlias.normalized_name == normalize_receipt_name(receipt_name),
                ReceiptProductAlias.unit_cost_cents == receipt_unit_cost(line),
            )
        )
        if not alias:
            continue
        product = db.get(Product, alias.product_id) if alias.product_id else None
        remembered_barcode = alias.barcode or (product.barcode if product else None)
        if not remembered_barcode:
            continue
        line["barcode"] = remembered_barcode
        line["matched_from_history"] = True
        if product:
            line["name"] = product.name
    return extraction


def receipt_result(extraction: dict, status: str) -> dict:
    from app.schemas import ReceiptExtraction

    parsed = ReceiptExtraction.model_validate(extraction)
    check = receipt_price_check(parsed.lines, parsed.ignored_lines, parsed.receipt_total_cents)
    warnings = list(parsed.warnings)
    if not check["ok"]:
        warnings.append(f"Preisprüfung: Die Bon-Summe weicht um {check['difference_cents']} Cent ab.")
    return {
        "status": status,
        "engine": "openai-vision" if status == "review" else "manual",
        "lines": [line.model_dump(exclude={"kcal_per_100g"}) for line in parsed.lines],
        "ignored_lines": [line.model_dump() for line in parsed.ignored_lines],
        "receipt_total_cents": parsed.receipt_total_cents,
        "warnings": warnings,
        "price_check": check,
    }


@app.post("/api/receipts")
async def upload_receipt(file: UploadFile = File(...), db: Session = Depends(get_db)):
    content = await file.read()
    if len(content) > 10 * 1024 * 1024:
        raise HTTPException(413, "Bild ist größer als 10 MB")
    suffix = Path(file.filename or "receipt.jpg").suffix.lower() or ".jpg"
    target = UPLOADS / f"{secrets.token_hex(12)}{suffix}"
    target.write_bytes(content)
    extraction, status = extract_receipt(settings, content, file.content_type or "image/jpeg")
    extraction = apply_receipt_aliases(db, extraction)
    row = Receipt(filename=file.filename or target.name, image_path=str(target), status=status, extracted=extraction)
    db.add(row)
    db.commit()
    db.refresh(row)
    return {"id": row.id, **receipt_result(row.extracted, row.status)}


@app.post("/api/receipts/{receipt_id}/confirm")
def confirm_receipt(receipt_id: int, payload: ReceiptConfirm, db: Session = Depends(get_db)):
    receipt = db.get(Receipt, receipt_id)
    if not receipt:
        raise HTTPException(404)
    validate_receipt_lines(payload.lines)
    check = receipt_price_check(payload.lines, payload.ignored_lines, payload.receipt_total_cents)
    if not check["ok"]:
        raise HTTPException(409, f"Preisprüfung fehlgeschlagen: Differenz {check['difference_cents']} Cent")
    import_receipt_lines(db, allocate_receipt_discounts(payload.lines, payload.ignored_lines))
    remember_receipt_aliases(db, payload.lines)
    receipt.status = "confirmed"
    receipt.extracted = {
        "lines": [line.model_dump(exclude={"kcal_per_100g"}) for line in payload.lines],
        "ignored_lines": [line.model_dump() for line in payload.ignored_lines],
        "receipt_total_cents": payload.receipt_total_cents,
        "warnings": [],
    }
    db.commit()
    return {"ok": True, "price_check": check}


def get_handoff_or_404(db: Session, token: str) -> Handoff:
    row = db.scalar(select(Handoff).where(Handoff.token_hash == token_hash(token)))
    if not row:
        raise HTTPException(404, "Uebergabe nicht gefunden")
    return row


def handoff_is_expired(row: Handoff) -> bool:
    expires = row.expires_at if row.expires_at.tzinfo else row.expires_at.replace(tzinfo=timezone.utc)
    return expires < now_utc()


@app.post("/api/handoffs")
def create_handoff(payload: HandoffCreate, request: Request, db: Session = Depends(get_db)):
    require_terminal(request)
    contents: dict = {}
    if payload.kind == "withdrawal":
        if not payload.items:
            raise HTTPException(400, "Der Warenkorb ist leer")
        items = []
        for requested in payload.items:
            product = db.get(Product, requested.product_id)
            if not product:
                raise HTTPException(404, "Lagerartikel nicht gefunden")
            if requested.grams > product.stock_g + 1e-6:
                raise HTTPException(409, f"Nur {product.stock_g:.0f} g {product.name} auf Lager")
            items.append(
                {
                    "product_id": product.id,
                    "name": product.name,
                    "grams": requested.grams,
                    "cost_cents": round(product.cost_cents_per_100g * requested.grams / 100, 2),
                }
            )
        contents = {"items": items, "total_cost_cents": round(sum(item["cost_cents"] for item in items), 2)}
    token = secrets.token_urlsafe(24)
    row = Handoff(
        token_hash=token_hash(token),
        kind=payload.kind,
        payload=contents,
        expires_at=now_utc() + timedelta(minutes=max(settings.claim_ttl_minutes, 15)),
    )
    db.add(row)
    db.commit()
    return {
        "token": token,
        "kind": row.kind,
        "url": f"{settings.public_base_url.rstrip('/')}/handoff/{token}",
        "qr_url": f"/api/handoffs/{token}/qr.png",
        "payload": row.payload,
        "expires_at": row.expires_at.isoformat(),
    }


@app.get("/api/handoffs/{token}")
def handoff_details(token: str, request: Request, db: Session = Depends(get_db)):
    row = get_handoff_or_404(db, token)
    me = current_user(request, db)
    site = db.scalar(select(Site).limit(1))
    return {
        "kind": row.kind,
        "status": "expired" if row.status == "pending" and handoff_is_expired(row) else row.status,
        "payload": row.payload,
        "site": {"id": site.public_id, "name": site.name} if site else None,
        "me": {"id": me.id, "name": me.name, "balance_cents": balance(db, me.id), "sparky_linked": bool(me.sparky_token)} if me else None,
        "expires_at": row.expires_at.isoformat(),
    }


@app.post("/api/handoffs/{token}/cancel")
def cancel_handoff(token: str, request: Request, db: Session = Depends(get_db)):
    require_terminal(request)
    row = get_handoff_or_404(db, token)
    if row.status != "pending":
        raise HTTPException(409, "Diese Uebergabe kann nicht mehr abgebrochen werden")
    row.status = "cancelled"
    receipt_id = row.payload.get("receipt_id")
    receipt = db.get(Receipt, receipt_id) if receipt_id else None
    if receipt and receipt.status != "confirmed":
        receipt.status = "cancelled"
    db.commit()
    return {"status": "cancelled"}


@app.get("/api/handoffs/{token}/qr.png")
def handoff_qr(token: str, db: Session = Depends(get_db)):
    get_handoff_or_404(db, token)
    image = qrcode.make(f"{settings.public_base_url.rstrip('/')}/handoff/{token}")
    output = io.BytesIO()
    image.save(output, format="PNG")
    return Response(output.getvalue(), media_type="image/png", headers={"Cache-Control": "no-store"})


@app.post("/api/handoffs/{token}/receipt")
async def handoff_receipt_upload(token: str, request: Request, file: UploadFile = File(...), db: Session = Depends(get_db)):
    user = require_user(request, db)
    handoff = get_handoff_or_404(db, token)
    if handoff.kind != "receipt" or handoff.status != "pending" or handoff_is_expired(handoff):
        raise HTTPException(409, "Diese Bon-Uebergabe ist nicht mehr gueltig")
    content = await file.read()
    if len(content) > 10 * 1024 * 1024:
        raise HTTPException(413, "Bild ist groesser als 10 MB")
    suffix = Path(file.filename or "receipt.jpg").suffix.lower() or ".jpg"
    target = UPLOADS / f"{secrets.token_hex(12)}{suffix}"
    target.write_bytes(content)
    extraction, status = extract_receipt(settings, content, file.content_type or "image/jpeg")
    extraction = apply_receipt_aliases(db, extraction)
    receipt = Receipt(filename=file.filename or target.name, image_path=str(target), status=status, extracted=extraction)
    db.add(receipt)
    db.flush()
    handoff.payload = {"receipt_id": receipt.id, "extraction": extraction}
    handoff.actor_user_id = user.id
    db.commit()
    return {"receipt_id": receipt.id, **receipt_result(extraction, status)}


def import_receipt_lines(db: Session, lines) -> int:
    total = 0
    for line in lines:
        product = db.scalar(select(Product).where(Product.barcode == line.barcode)) if line.barcode else None
        if not product:
            product = db.scalar(select(Product).where(func.lower(Product.name) == line.name.lower()))
        cost_per_100g = line.total_cost_cents / line.quantity_g * 100
        if product:
            old_value = product.stock_g * product.cost_cents_per_100g / 100
            product.stock_g += line.quantity_g
            product.cost_cents_per_100g = (old_value + line.total_cost_cents) / product.stock_g * 100
        else:
            product = Product(name=line.name, barcode=line.barcode, stock_g=line.quantity_g, cost_cents_per_100g=cost_per_100g)
            db.add(product)
        total += line.total_cost_cents
    return total


def allocate_receipt_discounts(lines, ignored_lines):
    """Allocate receipt-level discounts proportionally to the stocked goods.

    The receipt check still uses the original lines. Only inventory valuation uses
    the discounted values so later consumers never pay more than the goods cost.
    """

    discount_cents = -sum(
        min(0, int(line.total_cost_cents))
        for line in ignored_lines
        if line.reason == "discount"
    )
    goods_total = sum(int(line.total_cost_cents) for line in lines)
    if not discount_cents:
        return list(lines)
    if discount_cents > goods_total:
        raise HTTPException(409, "Rabatte sind hoeher als der Warenwert")
    raw_shares = [discount_cents * line.total_cost_cents / goods_total for line in lines]
    shares = [int(share) for share in raw_shares]
    cents_left = discount_cents - sum(shares)
    order = sorted(
        range(len(lines)),
        key=lambda index: raw_shares[index] - shares[index],
        reverse=True,
    )
    for index in order[:cents_left]:
        shares[index] += 1
    return [
        line.model_copy(update={"total_cost_cents": line.total_cost_cents - shares[index]})
        for index, line in enumerate(lines)
    ]


def remember_receipt_aliases(db: Session, lines) -> None:
    db.flush()
    for line in lines:
        receipt_name = (line.receipt_name or line.name).strip()
        if not receipt_name:
            continue
        product = db.scalar(select(Product).where(Product.barcode == line.barcode)) if line.barcode else None
        if not product:
            product = db.scalar(select(Product).where(func.lower(Product.name) == line.name.lower()))
        alias = db.scalar(
            select(ReceiptProductAlias).where(
                ReceiptProductAlias.normalized_name == normalize_receipt_name(receipt_name),
                ReceiptProductAlias.unit_cost_cents == receipt_unit_cost(line),
            )
        )
        if not alias:
            alias = ReceiptProductAlias(
                normalized_name=normalize_receipt_name(receipt_name),
                receipt_name=receipt_name,
                unit_cost_cents=receipt_unit_cost(line),
                barcode=line.barcode or (product.barcode if product else None) or "",
                product_id=product.id if product else None,
            )
            db.add(alias)
        else:
            alias.receipt_name = receipt_name
            alias.barcode = line.barcode or (product.barcode if product else alias.barcode)
            alias.product_id = product.id if product else alias.product_id
            alias.updated_at = now_utc()


@app.post("/api/handoffs/{token}/receipt/confirm")
def handoff_receipt_confirm(token: str, payload: ReceiptConfirm, request: Request, db: Session = Depends(get_db)):
    user = require_user(request, db)
    handoff = get_handoff_or_404(db, token)
    if handoff.kind != "receipt" or handoff.status != "pending" or handoff_is_expired(handoff):
        raise HTTPException(409, "Diese Bon-Uebergabe ist nicht mehr gueltig")
    validate_receipt_lines(payload.lines)
    check = receipt_price_check(payload.lines, payload.ignored_lines, payload.receipt_total_cents)
    if not check["ok"]:
        raise HTTPException(409, f"Preisprüfung fehlgeschlagen: Differenz {check['difference_cents']} Cent")
    valued_lines = allocate_receipt_discounts(payload.lines, payload.ignored_lines)
    inventory_total = import_receipt_lines(db, valued_lines)
    remember_receipt_aliases(db, payload.lines)
    credited_total = payload.receipt_total_cents if payload.receipt_total_cents is not None else inventory_total
    receipt_id = handoff.payload.get("receipt_id")
    receipt = db.get(Receipt, receipt_id) if receipt_id else None
    confirmed_extraction = {
        "lines": [line.model_dump(exclude={"kcal_per_100g"}) for line in payload.lines],
        "ignored_lines": [line.model_dump() for line in payload.ignored_lines],
        "receipt_total_cents": payload.receipt_total_cents,
        "warnings": [],
    }
    if receipt:
        receipt.status = "confirmed"
        receipt.extracted = confirmed_extraction
    handoff.status = "completed"
    handoff.actor_user_id = user.id
    handoff.completed_at = now_utc()
    handoff.payload = {
        **handoff.payload,
        **confirmed_extraction,
        "price_check": check,
        "credited_cents": credited_total,
        "inventory_cents": inventory_total,
    }
    db.add(LedgerEntry(user_id=user.id, amount_cents=credited_total, kind="purchase", reference=f"handoff:{handoff.id}", note="Einkauf fuer den Standort"))
    deposit_cents = sum(
        max(0, int(line.total_cost_cents))
        for line in payload.ignored_lines
        if line.reason == "deposit"
    )
    if deposit_cents:
        db.add(
            InventoryEvent(
                actor_user_id=user.id,
                kind="deposit_purchase",
                value_delta_cents=deposit_cents,
                reference=f"handoff:{handoff.id}",
                note="Pfand aus Einkauf",
            )
        )
    db.commit()
    result = {
        "status": "completed",
        "credited_cents": credited_total,
        "inventory_cents": inventory_total,
        "price_check": check,
        "balance_cents": balance(db, user.id),
        "user": user.name,
    }
    events.publish({"type": "handoff", "handoff_id": handoff.id, **result})
    return result


@app.post("/api/handoffs/{token}/withdrawal/confirm")
def handoff_withdrawal_confirm(token: str, request: Request, db: Session = Depends(get_db)):
    user = require_user(request, db)
    handoff = get_handoff_or_404(db, token)
    if handoff.kind != "withdrawal" or handoff.status != "pending" or handoff_is_expired(handoff):
        raise HTTPException(409, "Dieser Warenkorb ist nicht mehr gueltig")
    for item in handoff.payload.get("items", []):
        product = db.get(Product, item["product_id"])
        if not product or product.stock_g + 1e-6 < item["grams"]:
            db.rollback()
            raise HTTPException(409, f"Bestand von {item['name']} hat sich inzwischen geaendert")
        product.stock_g = max(0.0, product.stock_g - item["grams"])
    charge = round(float(handoff.payload.get("total_cost_cents", 0)))
    handoff.status = "completed"
    handoff.actor_user_id = user.id
    handoff.completed_at = now_utc()
    db.add(LedgerEntry(user_id=user.id, amount_cents=-charge, kind="withdrawal", reference=f"handoff:{handoff.id}", note="Private Lagerentnahme"))
    db.commit()
    result = {"status": "completed", "charged_cents": charge, "balance_cents": balance(db, user.id), "user": user.name}
    events.publish({"type": "handoff", "handoff_id": handoff.id, **result})
    return result


@app.get("/api/me")
def my_account(request: Request, db: Session = Depends(get_db)):
    user = require_user(request, db)
    entries = db.scalars(select(LedgerEntry).where(LedgerEntry.user_id == user.id).order_by(LedgerEntry.id.desc()).limit(30)).all()
    handoffs = db.scalars(
        select(Handoff)
        .where(Handoff.actor_user_id == user.id, Handoff.status == "completed")
        .order_by(Handoff.completed_at.desc())
        .limit(50)
    ).all()
    entry_by_reference = {entry.reference: entry for entry in entries if entry.reference}
    corrected_entry_ids = {
        int(entry.reference.split(":", 1)[1])
        for entry in entries
        if entry.kind == "correction"
        and entry.reference
        and entry.reference.startswith("correction:")
    }
    claims = db.scalars(
        select(ServingClaim)
        .where(ServingClaim.claimed_by_id == user.id, ServingClaim.status == "claimed")
        .order_by(ServingClaim.claimed_at.desc())
        .limit(50)
    ).all()
    activities = []
    for row in handoffs:
        if row.kind == "receipt":
            items = [
                {
                    "name": line.get("name", "Produkt"),
                    "grams": line.get("quantity_g", 0),
                    "cost_cents": line.get("total_cost_cents", 0),
                }
                for line in row.payload.get("lines", [])
            ]
            activities.append(
                {
                    "type": "purchase",
                    "title": "Einkauf eingelagert",
                    "created_at": (row.completed_at or row.created_at).isoformat(),
                    "amount_cents": row.payload.get("credited_cents", 0),
                    "grams": sum(item["grams"] for item in items),
                    "kcal": None,
                    "items": items,
                    "ledger_entry_id": (
                        entry_by_reference.get(f"handoff:{row.id}").id
                        if entry_by_reference.get(f"handoff:{row.id}")
                        else None
                    ),
                }
            )
        elif row.kind == "withdrawal":
            items = row.payload.get("items", [])
            activities.append(
                {
                    "type": "withdrawal",
                    "title": "Aus dem Lager entnommen",
                    "created_at": (row.completed_at or row.created_at).isoformat(),
                    "amount_cents": -round(row.payload.get("total_cost_cents", 0)),
                    "grams": sum(item.get("grams", 0) for item in items),
                    "kcal": None,
                    "items": items,
                    "ledger_entry_id": (
                        entry_by_reference.get(f"handoff:{row.id}").id
                        if entry_by_reference.get(f"handoff:{row.id}")
                        else None
                    ),
                }
            )
    for row in claims:
        session = db.get(CookingSession, row.session_id)
        activities.append(
            {
                "type": "meal",
                "title": session.recipe_name if session else "Gegessene Portion",
                "created_at": (row.claimed_at or row.created_at).isoformat(),
                "amount_cents": -round(row.total_cost_cents),
                "grams": row.total_grams,
                "kcal": row.total_kcal,
                "items": [
                    {
                        "name": item.get("vessel_name", "Portion"),
                        "grams": item.get("grams", 0),
                        "cost_cents": item.get("cost_cents", 0),
                        "kcal": item.get("kcal", 0),
                    }
                    for item in row.items
                ],
                "ledger_entry_id": (
                    entry_by_reference.get(f"claim:{row.id}").id
                    if entry_by_reference.get(f"claim:{row.id}")
                    else None
                ),
            }
        )
    for entry in entries:
        if entry.kind not in {"purchase", "withdrawal", "meal"}:
            activities.append(
                {
                    "type": "balance",
                    "title": entry.note or "Kontobuchung",
                    "created_at": entry.created_at.isoformat(),
                    "amount_cents": entry.amount_cents,
                    "grams": None,
                    "kcal": None,
                    "items": [],
                    "ledger_entry_id": entry.id,
                }
            )
    for item in activities:
        item["corrected"] = item.get("ledger_entry_id") in corrected_entry_ids
    activities.sort(key=lambda item: item["created_at"], reverse=True)
    return {
        "id": user.id,
        "name": user.name,
        "balance_cents": balance(db, user.id),
        "sparky_linked": bool(user.sparky_token),
        "is_admin": user.is_admin,
        "entries": [{"id": e.id, "amount_cents": e.amount_cents, "kind": e.kind, "note": e.note, "reference": e.reference, "created_at": e.created_at.isoformat()} for e in entries],
        "activity": activities[:100],
    }


@app.get("/{path:path}")
def spa(path: str):
    candidate = STATIC / path
    if path and candidate.is_file() and candidate.resolve().is_relative_to(STATIC.resolve()):
        return FileResponse(candidate)
    return FileResponse(STATIC / "index.html")
