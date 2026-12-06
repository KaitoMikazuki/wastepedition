"""
app.py: routes for The Wastepedition prototype.

    pip install flask flask-sqlalchemy
    flask --app app run --debug

The database creates itself with demo data on first run. There's no login: you're always
viewing as the demo user (Kaito). The kiosk and partner side is at /partner, where you can
switch between kiosks, junkshops, the refill station and partner shops.

To reset the demo data:  flask --app app init-db
"""
import os
import random
from datetime import datetime, timedelta

from flask import (Flask, render_template, request, redirect, url_for, jsonify,
                   flash, abort, session, g)
from sqlalchemy import func

from models import db, User, Location, Transaction, Reward, Redemption
import points as P

app = Flask(__name__)
app.config["SQLALCHEMY_DATABASE_URI"] = os.environ.get("DATABASE_URL", "sqlite:///wastepedition.db")
app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY", "dev-only-change-me")
db.init_app(app)

COMMUNITY_GOAL_KG = 300   # Katipunan-wide monthly goal shown on the dashboard

REWARD_CATEGORIES = [
    ("refill", "Refills", "Use these at partner refill stations instead of buying a bottle."),
    ("byo", "Bring your own cup", "Perks for bringing your own tumbler to partner cafés."),
    ("tumbler", "Tumblers and gear", "Get set up so you don't need bottled drinks."),
    ("giveback", "Give back", "Put your points toward the community."),
]


DEMO_EMAIL = "kaito@example.com"


# =====================================================================
# Demo session: no login, always the demo user
# =====================================================================
@app.before_request
def load_demo_user():
    g.user = User.query.filter_by(email=DEMO_EMAIL).first()
    g.partner = db.session.get(Location, session["partner_id"]) if "partner_id" in session else None
    if g.partner is None:
        g.partner = Location.query.filter_by(kind="kiosk").order_by(Location.id).first()


@app.context_processor
def inject_globals():
    return {"current_user": g.get("user"), "current_partner": g.get("partner")}


# =====================================================================
# User pages
# =====================================================================
@app.route("/")
def home():
    user = g.user
    bal = P.points_balance(user)
    verified = [t for t in user.transactions if t.status == "verified"]
    total_kg = sum(t.weight_kg or 0 for t in verified)

    recent = (Transaction.query.filter_by(user_id=user.id)
              .order_by(Transaction.created_at.desc()).limit(4).all())

    rewards = Reward.query.filter_by(active=True).order_by(Reward.cost).all()
    affordable = [r for r in rewards if r.cost <= bal["balance"]]
    next_reward = next((r for r in rewards if r.cost > bal["balance"]), None)

    month_start = datetime.now().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    month_q = Transaction.query.filter(Transaction.status == "verified",
                                       Transaction.verified_at >= month_start)
    month_kg = db.session.query(func.coalesce(func.sum(Transaction.weight_kg), 0.0)) \
        .filter(Transaction.status == "verified", Transaction.verified_at >= month_start).scalar()
    active_users = month_q.with_entities(Transaction.user_id).distinct().count()

    return render_template(
        "index.html",
        active="home",
        quota=P.quota_status(user),
        balance=bal["balance"],
        streak=P.streak_weeks(user),
        total_kg=total_kg,
        total_bottles=P.kg_to_bottles(total_kg),
        recent=recent,
        affordable_count=len(affordable),
        next_reward=next_reward,
        community={"month_kg": float(month_kg), "goal_kg": COMMUNITY_GOAL_KG,
                   "month_bottles": P.kg_to_bottles(month_kg), "active_users": active_users},
        rules={"points_per_kg": P.POINTS_PER_KG, "clean_pct": int(P.CLEAN_BONUS * 100),
               "streak_bonus": P.STREAK_BONUS},
    )


@app.route("/map")
def map_view():
    return render_template("map.html", active="map")


@app.route("/api/locations")
def api_locations():
    return jsonify([loc.to_dict() for loc in Location.query.order_by(Location.name).all()])


@app.route("/return", methods=["GET", "POST"])
def return_bottles():
    kiosks = Location.query.filter_by(kind="kiosk").order_by(Location.name).all()
    quota = P.quota_status(g.user)
    open_returns = Transaction.query.filter(
        Transaction.user_id == g.user.id, Transaction.status == "pending").count()

    ctx = dict(active="return", kiosks=kiosks, quota=quota, open_returns=open_returns,
               max_open=P.MAX_OPEN_RETURNS, selected_id=request.args.get("kiosk", type=int),
               form={}, errors={}, member_code=g.user.member_code)

    if request.method == "POST":
        form = request.form.to_dict()
        errors = {}

        kiosk = next((k for k in kiosks if str(k.id) == form.get("kiosk_id")), None)
        if not kiosk:
            errors["kiosk_id"] = "Choose a kiosk."
        elif kiosk.is_full:
            errors["kiosk_id"] = "That kiosk's bin is full right now. Choose another one."
        count = form.get("bottle_count", "").strip()
        if not count.isdigit() or not 1 <= int(count) <= 1000:
            errors["bottle_count"] = "Enter how many bottles, as a whole number."
        if open_returns >= P.MAX_OPEN_RETURNS:
            errors["form"] = (f"You have {open_returns} codes waiting to be used at a kiosk. "
                              "Use those first, then get a new one.")

        if errors:
            ctx.update(form=form, errors=errors)
            return render_template("return.html", **ctx), 400

        txn = Transaction(code=P.new_code("WX", Transaction), user_id=g.user.id, location_id=kiosk.id,
                          method="code", bottle_count=int(count))
        db.session.add(txn)
        db.session.commit()
        flash("Code ready. Type it in at the kiosk, then put your bottles in.", "success")
        return redirect(url_for("receipt", txn_id=txn.id))

    return render_template("return.html", **ctx)


@app.route("/history")
def history():
    txns = (Transaction.query.filter_by(user_id=g.user.id)
            .order_by(Transaction.created_at.desc()).all())
    verified = [t for t in txns if t.status == "verified"]
    summary = {
        "count": len(txns),
        "kg": sum(t.weight_kg or 0 for t in verified),
        "points": sum(t.total_points for t in verified),
    }
    return render_template("history.html", active="history", txns=txns, summary=summary)


@app.route("/history/<int:txn_id>")
def receipt(txn_id):
    txn = db.get_or_404(Transaction, txn_id)
    if txn.user_id != g.user.id:
        abort(404)

    junkshop = txn.location.junkshop.name if txn.location.junkshop else "a partner junkshop"
    details = {
        "verified_at": f"Weighed by the scale at {txn.location.name}",
        "collected_at": "Bin emptied by our hauler",
        "delivered_at": f"Received at {junkshop}",
        "sorted_at": "Separated by color, caps and labels removed",
        "baled_at": "Pressed into bales with other batches",
        "recycled_at": "Handed to a partner recycler",
    }
    journey = [{"label": label, "detail": details[field], "date": getattr(txn, field)}
               for field, label in P.STAGES]
    breakdown = P.points_breakdown(txn) if txn.status == "verified" else None
    return render_template("receipt.html", active="history", txn=txn, journey=journey,
                           breakdown=breakdown, quota_kg=P.WEEKLY_QUOTA_KG)


@app.route("/rewards")
def rewards():
    bal = P.points_balance(g.user)
    items = Reward.query.filter_by(active=True).order_by(Reward.cost).all()
    catalog = []
    for key, title, blurb in REWARD_CATEGORIES:
        group = []
        for r in items:
            if r.category == key:
                ok, reason = P.redeem_check(g.user, r, balance=bal["balance"])
                group.append({"reward": r, "ok": ok, "reason": reason})
        if group:
            catalog.append({"key": key, "title": title, "blurb": blurb, "items": group})

    codes = (Redemption.query.filter_by(user_id=g.user.id)
             .order_by(Redemption.created_at.desc()).all())
    active_codes = [c for c in codes if c.effective_status == "active"]
    past_codes = [c for c in codes if c.effective_status != "active"]

    return render_template("rewards.html", active="rewards", bal=bal, catalog=catalog,
                           active_codes=active_codes, past_codes=past_codes,
                           quota=P.quota_status(g.user), expiry_days=P.CODE_EXPIRY_DAYS,
                           new_code=request.args.get("new"))


@app.route("/rewards/<int:reward_id>/redeem", methods=["POST"])
def redeem_reward(reward_id):
    reward = db.get_or_404(Reward, reward_id)
    ok, reason = P.redeem_check(g.user, reward)
    if not ok:
        flash(reason, "error")
        return redirect(url_for("rewards"))

    r = P.redeem(g.user, reward)
    if reward.category == "giveback":
        r.status, r.used_at = "used", datetime.now()   # donations don't need a partner to scan
        flash(f"Donated {reward.cost} points. Thank you.", "success")
    else:
        flash(f"Redeemed: {reward.name}. Show code {r.code} at {reward.partner.name}.", "success")
    db.session.commit()
    return redirect(url_for("rewards", new=r.code) + "#codes")


# =====================================================================
# Kiosk and partner view (kiosks, junkshops, refill stations, partner shops)
# =====================================================================
BATCH_STEPS = [  # (from field, to field, button label), in the order a batch moves at the junkshop
    ("collected_at", "delivered_at", "Mark delivered and weighed"),
    ("delivered_at", "sorted_at", "Mark sorted"),
    ("sorted_at", "baled_at", "Mark baled"),
    ("baled_at", "recycled_at", "Mark sent to recycler"),
]
STEP_NAMES = {"collected_at": "On the way from kiosks", "delivered_at": "Waiting to be sorted",
              "sorted_at": "Sorted, waiting to be baled", "baled_at": "Baled, waiting for the recycler"}


def junkshop_batches(junkshop):
    """Deposits from this junkshop's kiosks, grouped by where they are in the chain."""
    out = []
    for prev, nxt, label in BATCH_STEPS:
        rows = (Transaction.query.join(Location, Transaction.location_id == Location.id)
                .filter(Location.junkshop_id == junkshop.id, Transaction.status == "verified",
                        getattr(Transaction, prev).isnot(None), getattr(Transaction, nxt).is_(None))
                .all())
        out.append({"field": nxt, "title": STEP_NAMES[prev], "button": label, "count": len(rows),
                    "kg": round(sum(t.weight_kg or 0 for t in rows), 2),
                    "kiosks": sorted({t.location.name for t in rows})})
    return out


@app.route("/partner/switch")
def partner_switch():
    """Prototype only: pick which location you're viewing the partner side as."""
    loc = db.session.get(Location, request.args.get("location_id", type=int) or 0)
    if loc:
        session["partner_id"] = loc.id
    return redirect(url_for("partner"))


@app.route("/partner")
def partner():
    loc = g.partner
    found_txn = found_member = found_code = None
    lookup_error = reward_error = None
    batches = pending = recent = []

    code = request.args.get("code", "").strip().upper()
    if loc.kind == "kiosk":
        if code.startswith("WP-"):
            found_member = User.query.filter_by(member_code=code).first()
            if not found_member:
                lookup_error = f"No member with code {code}."
        elif code:
            found_txn = Transaction.query.filter_by(code=code, location_id=loc.id).first()
            if not found_txn:
                lookup_error = f"No return code {code} for this kiosk."
            elif found_txn.status != "pending":
                lookup_error = f"Return {code} was already {found_txn.status}."
                found_txn = None
        if (found_txn or found_member) and loc.is_full:
            lookup_error = "This kiosk's bin is full. Empty it before accepting more bottles."
            found_txn = found_member = None

        pending = (Transaction.query.filter_by(location_id=loc.id, status="pending")
                   .order_by(Transaction.created_at).all())
        recent = (Transaction.query.filter_by(location_id=loc.id, status="verified")
                  .order_by(Transaction.verified_at.desc()).limit(6).all())
    elif loc.kind == "junkshop":
        batches = junkshop_batches(loc)

    reward_code = request.args.get("reward_code", "").strip().upper()
    if reward_code and loc.rewards:
        found_code = (Redemption.query.join(Reward)
                      .filter(Redemption.code == reward_code, Reward.partner_id == loc.id).first())
        if not found_code:
            reward_error = f"No reward code {reward_code} for this location."

    switchable = Location.query.order_by(Location.kind == "kiosk", Location.name).all()
    switchable.sort(key=lambda x: (["kiosk", "junkshop", "refill", "shop"].index(x.kind), x.name))
    demo_member = g.user
    return render_template("partner.html", loc=loc, switchable=switchable, batches=batches,
                           found_txn=found_txn, found_member=found_member, lookup_error=lookup_error,
                           member_quota=P.quota_status(found_member) if found_member else None,
                           code=code, found_code=found_code, reward_error=reward_error,
                           reward_code=reward_code, pending=pending, recent=recent,
                           demo_member=demo_member, has_rewards=bool(loc.rewards))


def parse_weight():
    try:
        weight = float(request.form.get("weight_kg", ""))
        if not 0 < weight <= 50:
            raise ValueError
        return weight
    except ValueError:
        return None


@app.route("/partner/kiosk/scan", methods=["POST"])
def kiosk_scan():
    """A member's QR was scanned: create the deposit and weigh it in one step."""
    kiosk = g.partner
    member = db.session.get(User, request.form.get("user_id", type=int) or 0)
    if kiosk.kind != "kiosk" or not member or kiosk.is_full:
        abort(404)
    weight = parse_weight()
    if weight is None:
        flash("Enter the weight in kilos, like 0.85.", "error")
        return redirect(url_for("partner", code=member.member_code))

    txn = Transaction(code=P.new_code("WX", Transaction), user_id=member.id, location_id=kiosk.id,
                      method="qr", bottle_count=P.kg_to_bottles(weight))
    db.session.add(txn)
    db.session.flush()
    P.verify_transaction(txn, weight, request.form.get("clean") == "on", f"{kiosk.name} (scale)")
    db.session.commit()
    msg = f"{member.name}: {txn.weight_kg} kg weighed, {txn.total_points} points."
    if txn.over_quota_kg:
        msg += f" {txn.over_quota_kg} kg was over the weekly quota (recycled, no points)."
    flash(msg, "success")
    return redirect(url_for("partner"))


@app.route("/partner/returns/<int:txn_id>/verify", methods=["POST"])
def partner_verify(txn_id):
    """A return code was typed in at the kiosk: weigh it."""
    txn = db.get_or_404(Transaction, txn_id)
    if txn.location_id != g.partner.id or txn.status != "pending" or g.partner.is_full:
        abort(404)
    weight = parse_weight()
    if weight is None:
        flash("Enter the weight in kilos, like 0.85.", "error")
        return redirect(url_for("partner", code=txn.code))

    P.verify_transaction(txn, weight, request.form.get("clean") == "on", f"{g.partner.name} (scale)")
    db.session.commit()
    msg = f"Weighed {txn.code}: {txn.weight_kg} kg, {txn.total_points} points."
    if txn.over_quota_kg:
        msg += f" {txn.over_quota_kg} kg was over the weekly quota (recycled, no points)."
    flash(msg, "success")
    return redirect(url_for("partner"))


@app.route("/partner/returns/<int:txn_id>/reject", methods=["POST"])
def partner_reject(txn_id):
    txn = db.get_or_404(Transaction, txn_id)
    if txn.location_id != g.partner.id or txn.status != "pending":
        abort(404)
    txn.status = "rejected"
    txn.reject_reason = request.form.get("reason", "").strip() or "The kiosk couldn't accept these bottles."
    db.session.commit()
    flash(f"Marked {txn.code} as not accepted.", "info")
    return redirect(url_for("partner"))


@app.route("/partner/kiosk/collect", methods=["POST"])
def kiosk_collect():
    """The hauler empties the bin: everything in it is now on its way to the junkshop."""
    kiosk = g.partner
    if kiosk.kind != "kiosk":
        abort(404)
    now = datetime.now()
    rows = Transaction.query.filter(Transaction.location_id == kiosk.id, Transaction.status == "verified",
                                    Transaction.collected_at.is_(None)).all()
    for t in rows:
        t.collected_at = now
    db.session.commit()
    where = kiosk.junkshop.name if kiosk.junkshop else "the junkshop"
    flash(f"Bin emptied: {len(rows)} deposits on their way to {where}.", "success")
    return redirect(url_for("partner"))


@app.route("/partner/batch/<field>", methods=["POST"])
def junkshop_advance(field):
    """Junkshop moves every deposit at one stage on to the next stage."""
    step = next((s for s in BATCH_STEPS if s[1] == field), None)
    if g.partner.kind != "junkshop" or not step:
        abort(404)
    prev = step[0]
    now = datetime.now()
    rows = (Transaction.query.join(Location, Transaction.location_id == Location.id)
            .filter(Location.junkshop_id == g.partner.id, Transaction.status == "verified",
                    getattr(Transaction, prev).isnot(None), getattr(Transaction, field).is_(None)).all())
    for t in rows:
        setattr(t, field, now)
    db.session.commit()
    flash(f"{len(rows)} deposits updated.", "success")
    return redirect(url_for("partner"))


@app.route("/partner/rewards/<int:redemption_id>/use", methods=["POST"])
def partner_use_reward(redemption_id):
    r = db.get_or_404(Redemption, redemption_id)
    if r.reward.partner_id != g.partner.id:
        abort(404)
    if r.effective_status != "active":
        flash(f"Code {r.code} can't be used: it's {r.effective_status}.", "error")
    else:
        r.status, r.used_at = "used", datetime.now()
        db.session.commit()
        flash(f"Code {r.code} used: {r.reward.name}.", "success")
    return redirect(url_for("partner"))


@app.errorhandler(404)
def not_found(e):
    return render_template("404.html"), 404


# =====================================================================
# Demo data
# =====================================================================
def seed_demo():
    """Fill an empty database with demo data."""
    now = datetime.now()

    def loc(**kw):
        l = Location(**kw)
        db.session.add(l)
        return l

    # Placeholder places around Katipunan: replace with your real sites and partners.
    a = loc(name="Sample Junkshop A", kind="junkshop", address="Katipunan Ave, Loyola Heights",
            lat=14.6402, lng=121.0758, opens_at="08:00", closes_at="17:00", accepts="PET bottles, caps",
            description="Receives bottles from nearby kiosks. Not open for walk-in returns.")
    b = loc(name="Sample Junkshop B", kind="junkshop", address="Esteban Abada St, Loyola Heights",
            lat=14.6368, lng=121.0712, opens_at="07:00", closes_at="18:00", accepts="PET bottles",
            description="Receives bottles from nearby kiosks. Not open for walk-in returns.")
    c = loc(name="Sample Junkshop C", kind="junkshop", address="F. Dela Rosa St, Loyola Heights",
            lat=14.6345, lng=121.0745, opens_at="09:00", closes_at="16:00", accepts="PET bottles",
            description="Receives bottles from nearby kiosks. Not open for walk-in returns.")
    db.session.flush()

    k1 = loc(name="Sample University Kiosk", kind="kiosk", setting="University",
             address="Library lobby, next to the security desk", lat=14.6393, lng=121.0779,
             opens_at="07:00", closes_at="21:00", accepts="PET bottles", junkshop_id=a.id,
             description="Well-lit lobby with a guard on duty and CCTV.")
    k2 = loc(name="Sample Mall Kiosk", kind="kiosk", setting="Mall",
             address="Ground-floor atrium, beside the information desk", lat=14.6425, lng=121.0748,
             opens_at="10:00", closes_at="21:00", accepts="PET bottles", junkshop_id=b.id,
             description="Busy atrium with mall security and CCTV.")
    k3 = loc(name="Sample Condo Kiosk", kind="kiosk", setting="Condominium", capacity_kg=15,
             address="Ground-floor lobby, in view of the guard station", lat=14.6350, lng=121.0720,
             opens_at="00:00", closes_at="23:59", accepts="PET bottles", junkshop_id=c.id,
             description="Residents-only lobby, staffed around the clock.")
    k4 = loc(name="Sample Campus Gate Kiosk", kind="kiosk", setting="University",
             address="Gate 3 pedestrian entrance", lat=14.6410, lng=121.0762,
             opens_at="06:00", closes_at="20:00", accepts="PET bottles", junkshop_id=a.id,
             description="High foot traffic at the gate, with a guard post beside it.")
    refill = loc(name="Sample Refill Station", kind="refill", address="17C Lakandula",
                 lat=14.623830748650754, lng=11.06751758655128, opens_at="07:00", closes_at="20:00",
                 description="Filtered water refills. Redeem refill credits here.")
    cafe = loc(name="Sample Café", kind="shop", address="Esteban Abada St",
               lat=14.6359, lng=121.0729, opens_at="08:00", closes_at="22:00",
               description="Bring-your-own-cup discounts.")
    store = loc(name="Sample Eco Store", kind="shop", address="Katipunan Ave",
                lat=14.6412, lng=121.0738, opens_at="10:00", closes_at="20:00",
                description="Tumblers and reusable gear.")
    db.session.flush()

    rw = [
        Reward(name="1 refill", category="refill", cost=25, partner_id=refill.id,
               description="One 500 mL refill of filtered water. Cheaper than buying a bottle, and nothing to throw away."),
        Reward(name="5-refill punch card", category="refill", cost=110, partner_id=refill.id,
               description="A punch card for five refills. Show the code once and the station gives you the card."),
        Reward(name="₱10 off a drink with your own cup", category="byo", cost=30, partner_id=cafe.id,
               monthly_limit=4, description="Bring your own tumbler or cup and get ₱10 off any drink."),
        Reward(name="20% off a tumbler", category="tumbler", cost=150, partner_id=store.id,
               monthly_limit=1, description="Any tumbler or reusable bottle in the store."),
        Reward(name="Free tumbler", category="tumbler", cost=450, partner_id=store.id,
               monthly_limit=1, description="A 500 mL stainless steel tumbler. Limit one per month."),
        Reward(name="Bottle cleaning brush", category="tumbler", cost=60, partner_id=store.id,
               description="Keeps your tumbler clean so you actually keep using it."),
        Reward(name="Donate to a cleanup drive", category="giveback", cost=50, partner_id=None,
               description="Our sponsors turn donated points into gloves and sacks for Katipunan community cleanups."),
    ]
    db.session.add_all(rw)

    # Kaito's member code matches the static QR image in static/img/member-qr.svg
    kaito = User(name="Kaito", email=DEMO_EMAIL, member_code="WP-4K7Q")
    db.session.add(kaito)
    db.session.flush()

    # How long after a deposit each later stage happens
    offsets = [timedelta(0), timedelta(days=1), timedelta(days=1, hours=5), timedelta(days=2),
               timedelta(days=4), timedelta(days=8)]

    def move_along(t, when):
        for (field, _), off in zip(P.STAGES, offsets):
            if when + off < now - timedelta(hours=1):
                setattr(t, field, when + off)

    ws = P.week_start(now)
    this_week = max(now - timedelta(minutes=30), ws + timedelta(minutes=1))
    history = [  # (when, kiosk, kg, clean, method)
        (ws - timedelta(days=33), k1, 0.80, True, "qr"),
        (ws - timedelta(days=19), k2, 1.30, False, "qr"),   # went over that week's quota
        (ws - timedelta(days=12), k1, 0.50, True, "code"),
        (ws - timedelta(days=5), k4, 0.70, True, "qr"),
        (this_week, k1, 0.60, False, "qr"),
    ]
    for when, kiosk, kg, clean, method in history:
        t = Transaction(code=P.new_code("WX", Transaction), user_id=kaito.id, location_id=kiosk.id,
                        method=method, bottle_count=P.kg_to_bottles(kg), created_at=when - timedelta(minutes=2))
        db.session.add(t)
        db.session.flush()
        P.verify_transaction(t, kg, clean, f"{kiosk.name} (scale)", now=when)
        move_along(t, when)
        db.session.flush()

    # A code Kaito has generated but not used yet
    db.session.add(Transaction(code=P.new_code("WX", Transaction), user_id=kaito.id, location_id=k2.id,
                               method="code", bottle_count=40, created_at=now - timedelta(minutes=10)))
    db.session.add(Redemption(code=P.new_code("RW", Redemption), user_id=kaito.id, reward_id=1, cost=25,
                              status="used", created_at=ws - timedelta(days=10),
                              expires_at=ws + timedelta(days=20), used_at=ws - timedelta(days=9)))
    db.session.add(Redemption(code=P.new_code("RW", Redemption), user_id=kaito.id, reward_id=4, cost=150,
                              status="used", created_at=ws - timedelta(days=30),
                              expires_at=ws, used_at=ws - timedelta(days=28)))
    db.session.add(Redemption(code=P.new_code("RW", Redemption), user_id=kaito.id, reward_id=3, cost=30,
                              created_at=now - timedelta(days=2), expires_at=now + timedelta(days=28)))

    # Other users so the community numbers and kiosk bins aren't empty
    random.seed(7)
    for i in range(14):
        u = User(name=f"Demo user {i + 1}", email=f"demo{i + 1}@example.com",
                 member_code=P.new_code("WP", User, "member_code"))
        db.session.add(u)
        db.session.flush()
        for _ in range(random.randint(1, 3)):
            when = now - timedelta(days=random.randint(0, max(now.day - 1, 0)), hours=random.randint(0, 5))
            kiosk = random.choice([k1, k2, k3, k4])
            t = Transaction(code=P.new_code("WX", Transaction), user_id=u.id, location_id=kiosk.id,
                            method=random.choice(["qr", "code"]), bottle_count=30, created_at=when)
            db.session.add(t)
            db.session.flush()
            P.verify_transaction(t, round(random.uniform(0.3, 1.4), 2), random.random() > 0.5,
                                 f"{kiosk.name} (scale)", now=when)
            move_along(t, when)
            db.session.flush()

    db.session.commit()


@app.cli.command("init-db")
def init_db():
    """Reset the database back to the demo data."""
    db.drop_all()
    db.create_all()
    seed_demo()
    print("Demo data reset.")


# Create and fill the database automatically on first run
with app.app_context():
    db.create_all()
    if not User.query.first():
        seed_demo()
