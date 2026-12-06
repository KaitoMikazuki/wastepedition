"""
models.py: database tables for The Wastepedition.

Imports only flow one way (app.py -> models.py), so there are no circular imports.
"""
from datetime import datetime, time

from flask_sqlalchemy import SQLAlchemy

db = SQLAlchemy()


class User(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    email = db.Column(db.String(120), unique=True, nullable=False)
    member_code = db.Column(db.String(10), unique=True)   # what the member QR encodes, e.g. "WP-4K7Q"
    created_at = db.Column(db.DateTime, default=datetime.now)

    transactions = db.relationship("Transaction", backref="user", lazy=True)
    redemptions = db.relationship("Redemption", backref="user", lazy=True)


class Location(db.Model):
    """Any place on the map: return kiosks, partner junkshops, refill stations, partner shops."""
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False)
    kind = db.Column(db.String(20), nullable=False)  # "kiosk" | "junkshop" | "refill" | "shop"
    setting = db.Column(db.String(30))               # kiosks: "University" | "Mall" | "Condominium"
    address = db.Column(db.String(200))
    lat = db.Column(db.Float)
    lng = db.Column(db.Float)
    opens_at = db.Column(db.String(5))    # "08:00"
    closes_at = db.Column(db.String(5))   # "17:00"
    accepts = db.Column(db.String(120))   # e.g. "PET bottles, caps"
    description = db.Column(db.String(200))
    capacity_kg = db.Column(db.Float, default=40)     # kiosks: how much the bin holds
    junkshop_id = db.Column(db.Integer, db.ForeignKey("location.id"))  # kiosks: where bottles get hauled

    transactions = db.relationship("Transaction", backref="location", lazy=True,
                                   foreign_keys="Transaction.location_id")
    rewards = db.relationship("Reward", backref="partner", lazy=True,
                              foreign_keys="Reward.partner_id")
    junkshop = db.relationship("Location", remote_side=[id], foreign_keys=[junkshop_id])

    @property
    def hours(self):
        if not (self.opens_at and self.closes_at):
            return ""
        if self.opens_at == "00:00" and self.closes_at == "23:59":
            return "24 hours"
        fmt = lambda s: datetime.strptime(s, "%H:%M").strftime("%I:%M %p").lstrip("0")
        return f"{fmt(self.opens_at)} – {fmt(self.closes_at)}"

    def is_open(self, now=None):
        if not (self.opens_at and self.closes_at):
            return False
        now = (now or datetime.now()).time()
        if self.opens_at == "00:00" and self.closes_at == "23:59":
            return True
        return time.fromisoformat(self.opens_at) <= now < time.fromisoformat(self.closes_at)

    @property
    def bin_kg(self):
        """Kilos sitting in this kiosk's bin: deposits that haven't been collected yet."""
        return float(db.session.query(db.func.coalesce(db.func.sum(Transaction.weight_kg), 0.0)).filter(
            Transaction.location_id == self.id, Transaction.status == "verified",
            Transaction.collected_at.is_(None)).scalar() or 0)

    @property
    def fill_pct(self):
        if self.kind != "kiosk" or not self.capacity_kg:
            return 0
        return min(round(self.bin_kg / self.capacity_kg * 100), 100)

    @property
    def is_full(self):
        return self.kind == "kiosk" and self.fill_pct >= 100

    def to_dict(self):
        return {
            "id": self.id, "name": self.name, "kind": self.kind, "setting": self.setting or "",
            "address": self.address, "lat": self.lat, "lng": self.lng, "hours": self.hours,
            "open_now": self.is_open(), "accepts": self.accepts or "",
            "description": self.description or "",
            "fill_pct": self.fill_pct, "full": self.is_full,
        }


class Transaction(db.Model):
    """One deposit of bottles at a kiosk. Points are only set when the kiosk weighs the bottles."""
    id = db.Column(db.Integer, primary_key=True)
    code = db.Column(db.String(10), unique=True, nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    location_id = db.Column(db.Integer, db.ForeignKey("location.id"), nullable=False)

    method = db.Column(db.String(10), default="code")         # "code" (typed at kiosk) | "qr" (scanned)
    status = db.Column(db.String(12), default="pending")      # pending | verified | rejected
    bottle_count = db.Column(db.Integer)                      # user's estimate (or counted by kiosk)
    notes = db.Column(db.String(300))

    # Filled in by the kiosk
    weight_kg = db.Column(db.Float)
    clean = db.Column(db.Boolean, default=False)
    counted_kg = db.Column(db.Float, default=0)    # part of the weight inside the weekly quota
    points = db.Column(db.Integer, default=0)      # weight points + clean bonus
    bonus_points = db.Column(db.Integer, default=0)  # weekly streak bonus
    verified_by = db.Column(db.String(100))
    reject_reason = db.Column(db.String(200))

    # Chain of custody: kiosk -> hauler -> junkshop -> sorted -> baled -> recycler
    created_at = db.Column(db.DateTime, default=datetime.now)
    verified_at = db.Column(db.DateTime)      # weighed at the kiosk
    collected_at = db.Column(db.DateTime)     # bin emptied by the hauler
    delivered_at = db.Column(db.DateTime)     # received and weighed at the junkshop
    sorted_at = db.Column(db.DateTime)
    baled_at = db.Column(db.DateTime)
    recycled_at = db.Column(db.DateTime)

    @property
    def total_points(self):
        return (self.points or 0) + (self.bonus_points or 0)

    @property
    def over_quota_kg(self):
        if self.weight_kg is None:
            return 0
        return max(round(self.weight_kg - (self.counted_kg or 0), 2), 0)


class Reward(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False)
    description = db.Column(db.String(300))
    category = db.Column(db.String(20))   # "refill" | "tumbler" | "byo" | "giveback"
    cost = db.Column(db.Integer, nullable=False)
    partner_id = db.Column(db.Integer, db.ForeignKey("location.id"))
    monthly_limit = db.Column(db.Integer)  # None = no limit
    active = db.Column(db.Boolean, default=True)

    redemptions = db.relationship("Redemption", backref="reward", lazy=True)


class Redemption(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    code = db.Column(db.String(10), unique=True, nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    reward_id = db.Column(db.Integer, db.ForeignKey("reward.id"), nullable=False)
    cost = db.Column(db.Integer, nullable=False)   # points spent (copied in case prices change)
    status = db.Column(db.String(10), default="active")   # "active" | "used"
    created_at = db.Column(db.DateTime, default=datetime.now)
    expires_at = db.Column(db.DateTime, nullable=False)
    used_at = db.Column(db.DateTime)

    @property
    def effective_status(self):
        """Unused codes past their expiry count as expired (and their points come back)."""
        if self.status == "active" and self.expires_at < datetime.now():
            return "expired"
        return self.status
