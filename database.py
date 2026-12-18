import sqlite3
import json
import re
from datetime import datetime, timedelta, timezone
from config import Config

def get_db_connection():
    conn = sqlite3.connect(Config.DATABASE)
    conn.row_factory = sqlite3.Row
    # Enable foreign keys
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn

def init_db():
    import os
    conn = get_db_connection()
    schema_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'schema.sql')
    with open(schema_path, 'r') as f:
        conn.executescript(f.read())
    conn.commit()
    conn.close()

# --- PROFILE CRUD OPERATIONS ---

def get_profiles():
    conn = get_db_connection()
    rows = conn.execute("SELECT * FROM profiles ORDER BY id DESC").fetchall()
    conn.close()
    return [dict(row) for row in rows]

def get_profile(profile_id):
    conn = get_db_connection()
    row = conn.execute("SELECT * FROM profiles WHERE id = ?", (profile_id,)).fetchone()
    conn.close()
    return dict(row) if row else None

def create_profile(name, age, gender, height_cm, weight_kg, activity_level, diet_type, allergies,
                   target_calories=2000, target_protein=60, target_carbs=250, target_fat=65):
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("""
        INSERT INTO profiles (name, age, gender, height_cm, weight_kg, activity_level, diet_type, allergies,
                              target_calories, target_protein, target_carbs, target_fat)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (name, age, gender, height_cm, weight_kg, activity_level, diet_type, allergies,
          target_calories, target_protein, target_carbs, target_fat))
    profile_id = cursor.lastrowid
    conn.commit()
    conn.close()
    return profile_id

def update_profile(profile_id, name, age, gender, height_cm, weight_kg, activity_level, diet_type, allergies,
                   target_calories, target_protein, target_carbs, target_fat):
    conn = get_db_connection()
    conn.execute("""
        UPDATE profiles
        SET name = ?, age = ?, gender = ?, height_cm = ?, weight_kg = ?, activity_level = ?,
            diet_type = ?, allergies = ?, target_calories = ?, target_protein = ?, target_carbs = ?, target_fat = ?
        WHERE id = ?
    """, (name, age, gender, height_cm, weight_kg, activity_level, diet_type, allergies,
          target_calories, target_protein, target_carbs, target_fat, profile_id))
    conn.commit()
    conn.close()
    return True

def delete_profile(profile_id):
    conn = get_db_connection()
    conn.execute("DELETE FROM profiles WHERE id = ?", (profile_id,))
    conn.commit()
    conn.close()
    return True

# --- CHAT HISTORY OPERATIONS ---

def get_chat_history(profile_id, limit=30):
    conn = get_db_connection()
    rows = conn.execute("""
        SELECT role, message, timestamp FROM chat_history
        WHERE profile_id = ?
        ORDER BY id ASC
    """, (profile_id,)).fetchall()
    conn.close()
    return [dict(row) for row in rows]

def add_chat_message(profile_id, role, message):
    conn = get_db_connection()
    conn.execute("""
        INSERT INTO chat_history (profile_id, role, message)
        VALUES (?, ?, ?)
    """, (profile_id, role, message))
    conn.commit()
    conn.close()

def clear_chat_history(profile_id):
    conn = get_db_connection()
    conn.execute("DELETE FROM chat_history WHERE profile_id = ?", (profile_id,))
    conn.commit()
    conn.close()

# --- MEAL PLANS OPERATIONS ---

def get_meal_plans(profile_id):
    conn = get_db_connection()
    rows = conn.execute("""
        SELECT id, goal, duration, plan_data, created_at FROM meal_plans
        WHERE profile_id = ?
        ORDER BY id DESC
    """, (profile_id,)).fetchall()
    conn.close()
    return [dict(row) for row in rows]

def add_meal_plan(profile_id, goal, duration, plan_data):
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("""
        INSERT INTO meal_plans (profile_id, goal, duration, plan_data)
        VALUES (?, ?, ?, ?)
    """, (profile_id, goal, duration, plan_data))
    plan_id = cursor.lastrowid
    conn.commit()
    conn.close()
    return plan_id

# --- NUTRITION LOGS OPERATIONS ---

def get_nutrition_logs(profile_id, limit=7):
    conn = get_db_connection()
    rows = conn.execute("""
        SELECT date, calories, protein, carbs, fat FROM nutrition_logs
        WHERE profile_id = ?
        ORDER BY date DESC
        LIMIT ?
    """, (profile_id, limit)).fetchall()
    conn.close()
    # Reverse to return in chronological order
    return [dict(row) for row in reversed(rows)]

def add_nutrition_log(profile_id, calories, protein, carbs, fat, date):
    conn = get_db_connection()
    try:
        conn.execute("""
            INSERT INTO nutrition_logs (profile_id, calories, protein, carbs, fat, date)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(profile_id, date) DO UPDATE SET
                calories = excluded.calories,
                protein = excluded.protein,
                carbs = excluded.carbs,
                fat = excluded.fat
        """, (profile_id, calories, protein, carbs, fat, date))
        conn.commit()
        success = True
    except sqlite3.Error:
        success = False
    finally:
        conn.close()
    return success

# --- SUBSCRIPTION & UPI PAYMENT OPERATIONS ---

def _parse_utc_timestamp(value):
    if value is None or value == '':
        return None
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(float(value), tz=timezone.utc)
    text = str(value).strip()
    if text.isdigit():
        return datetime.fromtimestamp(float(text), tz=timezone.utc)
    dt = datetime.fromisoformat(text.replace('Z', '+00:00'))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt

def get_owner_subscription(owner_id):
    conn = get_db_connection()
    row = conn.execute("SELECT * FROM subscriptions WHERE owner_id = ?", (owner_id,)).fetchone()
    conn.close()
    if row:
        return dict(row)
    return {
        'owner_id': owner_id,
        'status': 'free',
        'current_period_end': None
    }

def upsert_subscription(owner_id, status='free', current_period_end=None):
    conn = get_db_connection()
    existing = conn.execute("SELECT id FROM subscriptions WHERE owner_id = ?", (owner_id,)).fetchone()
    if existing:
        conn.execute("""
            UPDATE subscriptions
            SET status = ?, current_period_end = ?, updated_at = CURRENT_TIMESTAMP
            WHERE owner_id = ?
        """, (status, current_period_end, owner_id))
    else:
        conn.execute("""
            INSERT INTO subscriptions (owner_id, status, current_period_end)
            VALUES (?, ?, ?)
        """, (owner_id, status, current_period_end))
    conn.commit()
    conn.close()
    return True

def is_subscription_active(owner_id):
    sub = get_owner_subscription(owner_id)
    if sub.get('status') != 'active':
        return False
    period_end = _parse_utc_timestamp(sub.get('current_period_end'))
    if period_end is not None and period_end <= datetime.now(timezone.utc):
        conn = get_db_connection()
        conn.execute("""
            UPDATE subscriptions
            SET status = 'expired', updated_at = CURRENT_TIMESTAMP
            WHERE owner_id = ?
        """, (owner_id,))
        conn.commit()
        conn.close()
        return False
    return True

def create_payment_request(owner_id, amount_inr=499, upi_txn_ref=None):
    conn = get_db_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO payments (owner_id, amount_inr, upi_txn_ref, status)
            VALUES (?, ?, ?, 'pending')
        """, (owner_id, amount_inr, upi_txn_ref))
        payment_id = cursor.lastrowid
        conn.commit()
        return payment_id
    finally:
        conn.close()

def submit_utr(owner_id, upi_txn_ref, amount_inr=499):
    utr = (upi_txn_ref or '').strip()
    if not re.fullmatch(r'\d{12}', utr):
        raise ValueError("Please enter a valid 12-digit UPI transaction reference (UTR).")

    active = is_subscription_active(owner_id)
    conn = get_db_connection()
    try:
        existing = conn.execute(
            "SELECT id FROM payments WHERE upi_txn_ref = ?",
            (utr,)
        ).fetchone()
        if existing:
            raise ValueError("This UPI transaction reference (UTR) has already been submitted.")

        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO payments (owner_id, amount_inr, upi_txn_ref, status)
            VALUES (?, ?, ?, 'pending')
        """, (owner_id, amount_inr, utr))
        payment_id = cursor.lastrowid

        if not active:
            sub = conn.execute(
                "SELECT id FROM subscriptions WHERE owner_id = ?",
                (owner_id,)
            ).fetchone()
            if sub:
                conn.execute("""
                    UPDATE subscriptions
                    SET status = 'pending', updated_at = CURRENT_TIMESTAMP
                    WHERE owner_id = ?
                """, (owner_id,))
            else:
                conn.execute("""
                    INSERT INTO subscriptions (owner_id, status)
                    VALUES (?, 'pending')
                """, (owner_id,))

        conn.commit()
        return payment_id
    except sqlite3.IntegrityError:
        raise ValueError("This UPI transaction reference (UTR) has already been submitted.")
    finally:
        conn.close()

def list_pending_payments():
    conn = get_db_connection()
    rows = conn.execute("""
        SELECT id, owner_id, amount_inr, upi_txn_ref, status, created_at, verified_at
        FROM payments
        WHERE status = 'pending'
        ORDER BY created_at DESC, id DESC
    """).fetchall()
    conn.close()
    return [dict(row) for row in rows]

def approve_payment(payment_id):
    conn = get_db_connection()
    try:
        payment = conn.execute(
            "SELECT * FROM payments WHERE id = ?",
            (payment_id,)
        ).fetchone()
        if not payment or payment['status'] != 'pending':
            return False

        now_utc = datetime.now(timezone.utc)
        verified_at_str = now_utc.strftime('%Y-%m-%d %H:%M:%S')
        period_end_str = (now_utc + timedelta(days=30)).strftime('%Y-%m-%d %H:%M:%S')

        conn.execute("""
            UPDATE payments
            SET status = 'verified', verified_at = ?
            WHERE id = ?
        """, (verified_at_str, payment_id))

        owner_id = payment['owner_id']
        existing_sub = conn.execute(
            "SELECT id FROM subscriptions WHERE owner_id = ?",
            (owner_id,)
        ).fetchone()
        if existing_sub:
            conn.execute("""
                UPDATE subscriptions
                SET status = 'active', current_period_end = ?, updated_at = CURRENT_TIMESTAMP
                WHERE owner_id = ?
            """, (period_end_str, owner_id))
        else:
            conn.execute("""
                INSERT INTO subscriptions (owner_id, status, current_period_end)
                VALUES (?, 'active', ?)
            """, (owner_id, period_end_str))

        conn.commit()
        return True
    finally:
        conn.close()

def reject_payment(payment_id):
    conn = get_db_connection()
    try:
        payment = conn.execute(
            "SELECT * FROM payments WHERE id = ?",
            (payment_id,)
        ).fetchone()
        if not payment or payment['status'] != 'pending':
            return False

        verified_at_str = datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')
        conn.execute("""
            UPDATE payments
            SET status = 'rejected', verified_at = ?
            WHERE id = ?
        """, (verified_at_str, payment_id))

        owner_id = payment['owner_id']
        other_pending = conn.execute(
            "SELECT id FROM payments WHERE owner_id = ? AND status = 'pending' AND id != ?",
            (owner_id, payment_id)
        ).fetchone()
        sub = conn.execute(
            "SELECT status FROM subscriptions WHERE owner_id = ?",
            (owner_id,)
        ).fetchone()
        if sub and sub['status'] == 'pending' and not other_pending:
            conn.execute("""
                UPDATE subscriptions
                SET status = 'free', updated_at = CURRENT_TIMESTAMP
                WHERE owner_id = ?
            """, (owner_id,))

        conn.commit()
        return True
    finally:
        conn.close()

# --- CHAT USAGE & QUOTA OPERATIONS ---

def get_daily_chat_usage(owner_id, date_str=None):
    if not date_str:
        date_str = datetime.today().strftime('%Y-%m-%d')
    conn = get_db_connection()
    row = conn.execute("SELECT count FROM chat_usage WHERE owner_id = ? AND date = ?", (owner_id, date_str)).fetchone()
    conn.close()
    return row['count'] if row else 0

def increment_daily_chat_usage(owner_id, date_str=None):
    if not date_str:
        date_str = datetime.today().strftime('%Y-%m-%d')
    conn = get_db_connection()
    conn.execute("""
        INSERT INTO chat_usage (owner_id, date, count)
        VALUES (?, ?, 1)
        ON CONFLICT(owner_id, date) DO UPDATE SET count = count + 1
    """, (owner_id, date_str))
    conn.commit()
    conn.close()
    return True

def check_chat_quota(owner_id, free_limit=None):
    """
    Returns (allowed: bool, remaining: int, is_paid: bool, total_limit: int)
    """
    if is_subscription_active(owner_id):
        return True, -1, True, -1
    
    limit = free_limit if free_limit is not None else Config.FREE_DAILY_CHAT_LIMIT
    usage = get_daily_chat_usage(owner_id)
    remaining = max(0, limit - usage)
    allowed = usage < limit
    return allowed, remaining, False, limit

