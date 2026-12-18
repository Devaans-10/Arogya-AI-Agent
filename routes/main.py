import os
import io
import hmac
import base64
from urllib.parse import quote
import qrcode
from flask import Blueprint, render_template, redirect, url_for, request, flash, jsonify, session
from config import Config
import database as db

main_bp = Blueprint('main', __name__)

def get_current_owner_id():
    """
    Returns the account/owner identifier.
    In this household/multi-profile application, all profiles belong
    to the active owner/household account.
    We check request headers/params first, then session['owner_id'],
    defaulting to 'default_owner' if not set.
    """
    owner = request.headers.get('X-Owner-Id') or request.args.get('owner_id')
    if owner:
        return owner
    if 'owner_id' not in session:
        session['owner_id'] = 'default_owner'
    return session['owner_id']

def _is_demo_mode():
    return os.environ.get('DEMO_MODE', '1' if Config.DEMO_MODE else '0') == '1'

def _get_provided_admin_token():
    provided = (
        request.args.get('token')
        or request.headers.get('X-Admin-Token')
        or request.form.get('token')
        or ''
    )
    if not provided:
        auth_header = request.headers.get('Authorization', '')
        if auth_header.startswith('Bearer '):
            provided = auth_header[7:].strip()
    return provided

def _is_admin_authorized():
    expected = os.environ.get('ADMIN_TOKEN') or Config.ADMIN_TOKEN
    if not expected:
        return False
    provided = _get_provided_admin_token()
    if not provided:
        return False
    return hmac.compare_digest(str(provided), str(expected))

def _build_upi_qr_context():
    upi_id = os.environ.get('UPI_ID') or Config.UPI_ID
    payee_name = os.environ.get('PAYEE_NAME') or Config.PAYEE_NAME or 'Arogya AI'
    upi_link = (
        f"upi://pay?pa={quote(upi_id, safe='@._-')}"
        f"&pn={quote(payee_name)}"
        f"&am={Config.PRO_PRICE_INR}&cu=INR&tn={quote('Arogya AI Pro')}"
    )
    qr = qrcode.QRCode(version=1, box_size=8, border=2)
    qr.add_data(upi_link)
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    qr_code_b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return {
        'upi_id': upi_id,
        'payee_name': payee_name,
        'upi_link': upi_link,
        'qr_code_b64': qr_code_b64,
        'price_inr': Config.PRO_PRICE_INR,
    }

@main_bp.route('/')
def index():
    profiles = db.get_profiles()
    if not profiles:
        flash("Welcome! Please create a family profile first to start using the Nutrition Agent.", "info")
        return redirect(url_for('main.profiles_page'))
    
    # Get active profile from query param or default to the most recent one
    active_profile_id = request.args.get('profile_id', type=int)
    active_profile = None
    
    if active_profile_id:
        active_profile = db.get_profile(active_profile_id)
        
    if not active_profile:
        active_profile = profiles[0]
        
    # Get last 7 days of logs for the active profile
    logs = db.get_nutrition_logs(active_profile['id'], limit=7)
    
    # Get latest meal plans for active profile
    meal_plans = db.get_meal_plans(active_profile['id'])
    latest_meal_plan = meal_plans[0] if meal_plans else None
    
    return render_template(
        'dashboard.html',
        profiles=profiles,
        active_profile=active_profile,
        logs=logs,
        latest_meal_plan=latest_meal_plan
    )

@main_bp.route('/chat')
def chat_page():
    profiles = db.get_profiles()
    if not profiles:
        flash("Please create a family profile first to start chatting.", "warning")
        return redirect(url_for('main.profiles_page'))
        
    active_profile_id = request.args.get('profile_id', type=int)
    active_profile = None
    if active_profile_id:
        active_profile = db.get_profile(active_profile_id)
    if not active_profile:
        active_profile = profiles[0]
        
    history = db.get_chat_history(active_profile['id'])

    owner_id = get_current_owner_id()
    allowed_chat, remaining_messages, is_paid, free_limit = db.check_chat_quota(owner_id)

    return render_template(
        'chat.html',
        profiles=profiles,
        active_profile=active_profile,
        chat_history=history,
        allowed_chat=allowed_chat,
        remaining_messages=remaining_messages,
        is_paid=is_paid,
        free_daily_limit=free_limit
    )

@main_bp.route('/meal-planner')
def meal_planner_page():
    profiles = db.get_profiles()
    if not profiles:
        flash("Please create a family profile first to use the Meal Planner.", "warning")
        return redirect(url_for('main.profiles_page'))
        
    active_profile_id = request.args.get('profile_id', type=int)
    active_profile = None
    if active_profile_id:
        active_profile = db.get_profile(active_profile_id)
    if not active_profile:
        active_profile = profiles[0]
        
    # Get meal plans generated for this profile
    plans = db.get_meal_plans(active_profile['id'])
    
    return render_template(
        'meal_planner.html',
        profiles=profiles,
        active_profile=active_profile,
        meal_plans=plans
    )

@main_bp.route('/bmi')
def bmi_page():
    # Standalone page - load profiles if any to auto-fill height/weight
    profiles = db.get_profiles()
    return render_template('bmi.html', profiles=profiles)

@main_bp.route('/profiles')
def profiles_page():
    profiles = db.get_profiles()
    return render_template('profiles.html', profiles=profiles)

@main_bp.route('/pricing', methods=['GET'])
def pricing_page():
    owner_id = get_current_owner_id()
    is_paid = db.is_subscription_active(owner_id)
    subscription = db.get_owner_subscription(owner_id)
    free_limit = Config.FREE_DAILY_CHAT_LIMIT
    daily_usage = db.get_daily_chat_usage(owner_id)
    remaining_messages = max(0, free_limit - daily_usage) if not is_paid else -1

    return render_template(
        'pricing.html',
        owner_id=owner_id,
        subscription=subscription,
        is_paid=is_paid,
        free_limit=free_limit,
        daily_usage=daily_usage,
        remaining_messages=remaining_messages,
        demo_mode=_is_demo_mode(),
    )

@main_bp.route('/upgrade', methods=['GET'])
def upgrade_page():
    owner_id = get_current_owner_id()
    is_paid = db.is_subscription_active(owner_id)
    subscription = db.get_owner_subscription(owner_id)
    ctx = _build_upi_qr_context()
    return render_template(
        'upgrade.html',
        owner_id=owner_id,
        subscription=subscription,
        is_paid=is_paid,
        error_message=None,
        pending_message='Pending verification' if subscription.get('status') == 'pending' else None,
        submitted_utr='',
        **ctx,
    )

@main_bp.route('/upgrade/submit', methods=['POST'])
def upgrade_submit():
    owner_id = get_current_owner_id()
    data = request.get_json(silent=True) if request.is_json else request.form
    upi_txn_ref = (data.get('upi_txn_ref') or data.get('utr') or '').strip() if data else ''

    try:
        payment_id = db.submit_utr(owner_id, upi_txn_ref, amount_inr=Config.PRO_PRICE_INR)
    except ValueError as err:
        if request.is_json:
            return jsonify({'success': False, 'error': str(err)}), 400
        is_paid = db.is_subscription_active(owner_id)
        subscription = db.get_owner_subscription(owner_id)
        ctx = _build_upi_qr_context()
        return render_template(
            'upgrade.html',
            owner_id=owner_id,
            subscription=subscription,
            is_paid=is_paid,
            error_message=str(err),
            pending_message=None,
            submitted_utr=upi_txn_ref,
            **ctx,
        ), 400

    if request.is_json:
        return jsonify({
            'success': True,
            'payment_id': payment_id,
            'status': 'pending',
            'message': 'Pending verification',
        }), 200

    is_paid = db.is_subscription_active(owner_id)
    subscription = db.get_owner_subscription(owner_id)
    ctx = _build_upi_qr_context()
    return render_template(
        'upgrade.html',
        owner_id=owner_id,
        subscription=subscription,
        is_paid=is_paid,
        error_message=None,
        pending_message='Pending verification',
        submitted_utr=upi_txn_ref,
        **ctx,
    ), 200

@main_bp.route('/upgrade/demo', methods=['POST'])
def upgrade_demo():
    if not _is_demo_mode():
        return jsonify({'error': 'Demo mode is disabled'}), 403
    owner_id = get_current_owner_id()
    db.upsert_subscription(owner_id=owner_id, status='active', current_period_end=None)
    flash("Pro Subscription activated in Demo Mode (DEMO_MODE=1).", "success")
    return redirect(url_for('main.chat_page'))

@main_bp.route('/upgrade/demo-reset', methods=['POST'])
def reset_demo_subscription():
    if not _is_demo_mode():
        return jsonify({'error': 'Demo mode is disabled'}), 403
    owner_id = get_current_owner_id()
    db.upsert_subscription(owner_id=owner_id, status='free', current_period_end=None)
    flash("Subscription reset to Free Tier.", "info")
    return redirect(url_for('main.pricing_page'))

@main_bp.route('/admin/payments', methods=['GET'])
def admin_payments():
    if not _is_admin_authorized():
        return "Forbidden: Invalid or missing admin token.", 403
    pending_payments = db.list_pending_payments()
    token_param = request.args.get('token', '')
    return render_template(
        'admin_payments.html',
        payments=pending_payments,
        admin_token=token_param,
    )

@main_bp.route('/admin/payments/<int:payment_id>/approve', methods=['POST'])
def admin_approve_payment(payment_id):
    if not _is_admin_authorized():
        return "Forbidden: Invalid or missing admin token.", 403
    ok = db.approve_payment(payment_id)
    if request.is_json:
        return jsonify({'success': ok}), (200 if ok else 404)
    if ok:
        flash(f"Payment #{payment_id} verified and Pro subscription activated for 30 days.", "success")
    else:
        flash(f"Payment #{payment_id} not found or already processed.", "warning")
    token_param = request.form.get('token') or request.args.get('token') or ''
    if token_param:
        return redirect(url_for('main.admin_payments', token=token_param))
    return redirect(url_for('main.admin_payments'))

@main_bp.route('/admin/payments/<int:payment_id>/reject', methods=['POST'])
def admin_reject_payment(payment_id):
    if not _is_admin_authorized():
        return "Forbidden: Invalid or missing admin token.", 403
    ok = db.reject_payment(payment_id)
    if request.is_json:
        return jsonify({'success': ok}), (200 if ok else 404)
    if ok:
        flash(f"Payment #{payment_id} marked as rejected.", "info")
    else:
        flash(f"Payment #{payment_id} not found or already processed.", "warning")
    token_param = request.form.get('token') or request.args.get('token') or ''
    if token_param:
        return redirect(url_for('main.admin_payments', token=token_param))
    return redirect(url_for('main.admin_payments'))
