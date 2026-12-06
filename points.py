"""
points.py: all the rules for points, the weekly quota, streaks and rewards.

The anti-gaming design in one place:
  * Points only come from weight the KIOSK's scale confirms (users can't type their own weight).
  * Weekly quota: only the first WEEKLY_QUOTA_KG per week earns points. Extra bottles are
    still accepted, recycled and shown in history, they just earn nothing. This is sized to
    roughly what a person (or a household) actually uses, so buying more drinks to farm
    points doesn't pay.
  * The streak bonus is flat and once a week, so returning a little every week beats
    stockpiling. Splitting one batch into many small returns earns nothing extra.
  * Rewards are reuse items (refills, tumblers), so spending points means buying fewer bottles.
  * Points have no cash value. Monthly limits stop one account from draining big rewards.
  * One account per email, and a cap on open (unverified) returns per account.
"""
import secrets
from datetime import datetime, timedelta

from sqlalchemy import func

from models import db, Transaction, Redemption

# ---- Tunable rules -------------------------------------------------------
WEEKLY_QUOTA_KG = 1.0       # weight per week that earns points
POINTS_PER_KG = 100         # 1 point per 10 g
CLEAN_BONUS = 0.20          # +20% on a deposit's points if the kiosk's sensor marks it clean
STREAK_BONUS = 20           # flat bonus for your first verified return each week
BOTTLES_PER_KG = 40         # rough average for 500 mL PET bottles (~25 g each)
MAX_OPEN_RETURNS = 5        # return codes waiting to be used at a kiosk, at once
CODE_EXPIRY_DAYS = 30       # reward codes expire, and unused points come back

CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # no 0/O or 1/I/L mix-ups


# ---- Helpers ---------------------------------------------------------------
def week_start(dt=None):
    """Monday 00:00 of the week containing dt."""
    dt = dt or datetime.now()
    monday = dt - timedelta(days=dt.weekday())
    return monday.replace(hour=0, minute=0, second=0, microsecond=0)


def new_code(prefix, model, field="code"):
    """Unique short code like WX-7K2Q (returns), RW-9PDA (rewards) or WP-4K7Q (members)."""
    while True:
        code = f"{prefix}-" + "".join(secrets.choice(CODE_ALPHABET) for _ in range(4))
        if not model.query.filter(getattr(model, field) == code).first():
            return code


# Where a batch goes after the kiosk weighs it. (field on Transaction, label)
STAGES = [
    ("verified_at", "Weighed at kiosk"),
    ("collected_at", "Collected from kiosk"),
    ("delivered_at", "Delivered to junkshop"),
    ("sorted_at", "Sorted"),
    ("baled_at", "Baled"),
    ("recycled_at", "Sent to recycler"),
]


def current_stage(txn):
    """Index into STAGES of the latest stage this transaction has reached."""
    reached = 0
    for i, (field, _) in enumerate(STAGES):
        if getattr(txn, field) is not None:
            reached = i
    return reached


def kg_to_bottles(kg):
    return round((kg or 0) * BOTTLES_PER_KG)


# ---- Quota -----------------------------------------------------------------
def counted_kg_in_week(user_id, start, exclude_id=None):
    q = db.session.query(func.coalesce(func.sum(Transaction.counted_kg), 0.0)).filter(
        Transaction.user_id == user_id,
        Transaction.status == "verified",
        Transaction.verified_at >= start,
        Transaction.verified_at < start + timedelta(days=7),
    )
    if exclude_id:
        q = q.filter(Transaction.id != exclude_id)
    return float(q.scalar() or 0)


def quota_status(user, now=None):
    now = now or datetime.now()
    start = week_start(now)
    used = min(counted_kg_in_week(user.id, start), WEEKLY_QUOTA_KG)
    left = round(WEEKLY_QUOTA_KG - used, 2)
    resets_at = start + timedelta(days=7)
    days_left = (resets_at.date() - now.date()).days
    return {
        "quota_kg": WEEKLY_QUOTA_KG,
        "used_kg": round(used, 2),
        "left_kg": left,
        "left_bottles": kg_to_bottles(left),
        "quota_bottles": kg_to_bottles(WEEKLY_QUOTA_KG),
        "pct": used / WEEKLY_QUOTA_KG if WEEKLY_QUOTA_KG else 0,
        "full": left <= 0,
        "resets_at": resets_at,
        "days_left": days_left,
        "max_points": round(WEEKLY_QUOTA_KG * POINTS_PER_KG * (1 + CLEAN_BONUS)) + STREAK_BONUS,
    }


# ---- Verification (called when the kiosk weighs a deposit) -----------------
def verify_transaction(txn, weight_kg, clean, staff_name, now=None):
    """Kiosk confirms the weight. Works out how much counts toward the quota and the points."""
    now = now or datetime.now()
    start = week_start(now)
    already = counted_kg_in_week(txn.user_id, start, exclude_id=txn.id)
    left = max(WEEKLY_QUOTA_KG - already, 0)

    counted = round(min(weight_kg, left), 2)
    base = round(counted * POINTS_PER_KG)
    clean_bonus = round(base * CLEAN_BONUS) if clean else 0

    first_this_week = not Transaction.query.filter(
        Transaction.user_id == txn.user_id,
        Transaction.status == "verified",
        Transaction.verified_at >= start,
        Transaction.id != txn.id,
    ).first()

    txn.weight_kg = round(weight_kg, 2)
    txn.clean = bool(clean)
    txn.counted_kg = counted
    txn.points = base + clean_bonus
    txn.bonus_points = STREAK_BONUS if first_this_week else 0
    txn.status = "verified"
    txn.verified_by = staff_name
    txn.verified_at = now
    return {"base": base, "clean_bonus": clean_bonus, "streak_bonus": txn.bonus_points}


def points_breakdown(txn):
    """Split a verified transaction's points back into parts, for the receipt."""
    base = round((txn.counted_kg or 0) * POINTS_PER_KG)
    return {"base": base, "clean_bonus": (txn.points or 0) - base, "streak_bonus": txn.bonus_points or 0}


# ---- Balance & streak --------------------------------------------------------
def points_balance(user):
    earned = sum(t.total_points for t in user.transactions if t.status == "verified")
    spent = sum(r.cost for r in user.redemptions if r.effective_status in ("active", "used"))
    return {"earned": earned, "spent": spent, "balance": earned - spent}


def streak_weeks(user, now=None):
    """Consecutive weeks with at least one verified return. This week counts once you return;
    until then the streak from last week is still alive."""
    weeks = {week_start(t.verified_at) for t in user.transactions
             if t.status == "verified" and t.verified_at}
    current = week_start(now)
    if current not in weeks:
        current -= timedelta(days=7)
    streak = 0
    while current in weeks:
        streak += 1
        current -= timedelta(days=7)
    return streak


# ---- Rewards -----------------------------------------------------------------
def redeem_check(user, reward, balance=None, now=None):
    """Returns (ok, reason). reason is a short message to show when ok is False."""
    now = now or datetime.now()
    balance = points_balance(user)["balance"] if balance is None else balance
    if not reward.active:
        return False, "This reward isn't available right now."
    if balance < reward.cost:
        return False, f"You need {reward.cost - balance} more points."
    if reward.monthly_limit:
        month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        count = Redemption.query.filter(
            Redemption.user_id == user.id,
            Redemption.reward_id == reward.id,
            Redemption.created_at >= month_start,
        ).count()
        if count >= reward.monthly_limit:
            return False, f"Limit of {reward.monthly_limit} per month reached."
    return True, ""


def redeem(user, reward, now=None):
    now = now or datetime.now()
    r = Redemption(
        code=new_code("RW", Redemption), user_id=user.id, reward_id=reward.id,
        cost=reward.cost, created_at=now, expires_at=now + timedelta(days=CODE_EXPIRY_DAYS),
    )
    db.session.add(r)
    return r
