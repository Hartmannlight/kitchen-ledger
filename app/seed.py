from sqlalchemy import func, select
from sqlalchemy.orm import Session

import secrets

from app.config import get_settings
from app.models import LedgerEntry, Product, Site, User


PRODUCTS = [
    dict(name="Nudeln", barcode="4000000000018", stock_g=1500, cost_cents_per_100g=24, kcal_per_100g=350, protein_per_100g=12, carbs_per_100g=70, fat_per_100g=1.5),
    dict(name="Tomaten", barcode="4000000000025", stock_g=2000, cost_cents_per_100g=35, kcal_per_100g=18, protein_per_100g=0.9, carbs_per_100g=3.9, fat_per_100g=0.2),
    dict(name="Olivenöl", barcode="4000000000032", stock_g=750, cost_cents_per_100g=120, kcal_per_100g=884, protein_per_100g=0, carbs_per_100g=0, fat_per_100g=100),
    dict(name="Paprika", barcode="4000000000049", stock_g=800, cost_cents_per_100g=55, kcal_per_100g=31, protein_per_100g=1, carbs_per_100g=6, fat_per_100g=0.3),
]


def seed(db: Session):
    if db.scalar(select(func.count(Site.id))) == 0:
        settings = get_settings()
        db.add(Site(public_id=secrets.token_urlsafe(16), slug=settings.site_slug, name=settings.site_name))
    if db.scalar(select(func.count(User.id))) == 0:
        users = [
            User(subject="demo-alex", name="Alex", email="alex@example.test", is_admin=True),
            User(subject="demo-sam", name="Sam", email="sam@example.test"),
        ]
        db.add_all(users)
        db.flush()
        db.add_all([LedgerEntry(user_id=u.id, amount_cents=2500, kind="topup", note="Demo-Guthaben") for u in users])
    if db.scalar(select(func.count(Product.id))) == 0:
        db.add_all([Product(**row) for row in PRODUCTS])
    db.commit()
