import os
import sqlite3
import csv
import io
import json
import calendar
import secrets
import uuid
from datetime import datetime, date, timedelta
from functools import wraps
from flask import (
    Flask, render_template, request, redirect, url_for,
    flash, session, jsonify, Response, g, abort
)
from werkzeug.security import generate_password_hash, check_password_hash

from config import Config
from database.init_db import get_db_connection, init_db, ensure_user_default_accounts, infer_bank_code
from database.seed import seed_demo_data
from finance_engine import (
    is_valid_date,
    shift_month,
    format_month_label,
    add_months,
    next_due_date as next_due,
    get_bank_brand,
    get_user_accounts_with_balances,
    get_total_liquidity,
    compute_period_comparison,
    compute_monthly_comparison,
    parse_import_file,
    build_calendar_events,
    compute_predictions_and_insights,
    answer_financial_question,
    compute_financial_health_score,
    get_admin_dashboard_data,
)

app = Flask(__name__)
app.config.from_object(Config)
app.jinja_env.globals['get_bank_brand'] = get_bank_brand

def setup_database_if_needed():
    if not os.path.exists(Config.DATABASE):
        seed_demo_data()
    else:
        init_db()

setup_database_if_needed()

def get_db():
    if 'db' not in g:
        g.db = get_db_connection()
    return g.db

@app.teardown_appcontext
def close_db(error):
    db = g.pop('db', None)
    if db is not None:
        db.close()

def generate_csrf_token():
    if '_csrf_token' not in session:
        session['_csrf_token'] = secrets.token_hex(24)
    return session['_csrf_token']

@app.before_request
def csrf_protect():
    if request.method == 'POST':
        expected = session.get('_csrf_token')
        provided = request.form.get('csrf_token') or request.headers.get('X-CSRF-Token')
        if not expected or not provided or not secrets.compare_digest(expected, provided):
            if request.path.startswith('/api/'):
                return jsonify({'error': 'Invalid or missing CSRF token'}), 403
            abort(403)

def resolve_user_account_id(db, user_id, raw_account_id):
    """Verify raw_account_id belongs to user_id, falling back to user's primary account."""
    if raw_account_id is not None and str(raw_account_id).strip() != '':
        try:
            aid = int(raw_account_id)
            row = db.execute(
                "SELECT id FROM accounts WHERE id = ? AND user_id = ?",
                (aid, user_id)
            ).fetchone()
            if row:
                return row['id']
        except (TypeError, ValueError):
            pass
    first = db.execute(
        "SELECT id FROM accounts WHERE user_id = ? ORDER BY id ASC LIMIT 1",
        (user_id,)
    ).fetchone()
    return first['id'] if first else None

def process_recurring(db, user_id):
    """Create transactions for every recurring payment that is due, then move the due date forward."""
    today = date.today()
    due_items = db.execute("""
        SELECT * FROM recurring_payments
        WHERE user_id = ? AND is_active = 1 AND next_due_date <= ?
    """, (user_id, today.isoformat())).fetchall()
    created = 0
    for item in due_items:
        try:
            due = datetime.strptime(item['next_due_date'], '%Y-%m-%d').date()
        except ValueError:
            continue
        acc_id = item['account_id'] if 'account_id' in item.keys() else None
        count = 0
        while due <= today and count < 366:
            db.execute("""
                INSERT INTO transactions (user_id, type, title, amount, category, date, description, account_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, (user_id, item['type'], item['title'], item['amount'], item['category'],
                  due.isoformat(), item['description'] or 'Recurring payment', acc_id))
            due = next_due(due, item['frequency'])
            count += 1
        db.execute("UPDATE recurring_payments SET next_due_date = ? WHERE id = ?", (due.isoformat(), item['id']))
        created += count
        db.execute("INSERT INTO notifications (user_id, message, level) VALUES (?, ?, ?)",
                   (user_id, f'Recurring {item["type"]} "{item["title"]}" was added {count} time(s).', 'info'))
    if due_items:
        db.commit()
    return created

@app.before_request
def run_recurring_payments():
    if request.endpoint in (None, 'static') or 'user_id' not in session:
        return
    process_recurring(get_db(), session['user_id'])

def log_activity(db, user_id, action, details=''):
    db.execute("INSERT INTO activity_log (user_id, action, details) VALUES (?, ?, ?)", (user_id, action, details))
    db.commit()

def add_notification(db, user_id, message, level='info'):
    db.execute("INSERT INTO notifications (user_id, message, level) VALUES (?, ?, ?)", (user_id, message, level))
    db.commit()

def login_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if 'user_id' not in session:
            flash('Please log in to access this page.', 'warning')
            return redirect(url_for('login', next=request.url))
        db = get_db()
        row = db.execute("SELECT is_active FROM users WHERE id = ?", (session['user_id'],)).fetchone()
        if not row or not row['is_active']:
            session.clear()
            flash('Your account is suspended or unavailable. Contact an administrator.', 'danger')
            return redirect(url_for('login'))
        return f(*args, **kwargs)
    return decorated_function


def admin_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if 'user_id' not in session:
            flash('Please sign in with an administrator account.', 'warning')
            return redirect(url_for('login', next=request.url))
        db = get_db()
        row = db.execute("SELECT role, is_active FROM users WHERE id = ?", (session['user_id'],)).fetchone()
        if not row or not row['is_active'] or row['role'] != 'admin':
            flash('Administrator privileges are required to access this section.', 'danger')
            return redirect(url_for('dashboard'))
        return f(*args, **kwargs)
    return decorated_function

VALID_THEME_IDS = {t['id'] for t in Config.THEMES}

def normalize_theme(theme_id):
    if theme_id and str(theme_id).strip() in VALID_THEME_IDS:
        return str(theme_id).strip()
    return Config.DEFAULT_THEME


@app.context_processor
def inject_global_data():
    currency = '₹'
    theme = normalize_theme(session.get('theme'))
    user_info = None
    unread_notifications = 0
    recent_notifications = []
    user_accounts = []
    income_cats = list(Config.INCOME_CATEGORIES)
    expense_cats = list(Config.EXPENSE_CATEGORIES)

    if 'user_id' in session:
        db = get_db()
        user = db.execute("SELECT * FROM users WHERE id = ?", (session['user_id'],)).fetchone()
        if user and user['is_active']:
            currency = user['currency']
            user_theme = user['theme'] if 'theme' in user.keys() and user['theme'] else Config.DEFAULT_THEME
            theme = normalize_theme(user_theme)
            session['theme'] = theme
            user_info = user
            unread_notifications = db.execute(
                "SELECT COUNT(*) AS n FROM notifications WHERE user_id = ? AND is_read = 0",
                (session['user_id'],)
            ).fetchone()['n']
            recent_notifications = db.execute(
                "SELECT id, message, level, is_read, created_at FROM notifications WHERE user_id = ? ORDER BY id DESC LIMIT 8",
                (session['user_id'],)
            ).fetchall()
            for c in db.execute("SELECT name, type FROM categories WHERE user_id = ? ORDER BY name", (session['user_id'],)).fetchall():
                target = income_cats if c['type'] == 'income' else expense_cats
                if c['name'] not in target:
                    target.append(c['name'])
            user_accounts = db.execute(
                "SELECT id, name, account_type, institution, bank_code, account_last4 FROM accounts WHERE user_id = ? ORDER BY id ASC",
                (session['user_id'],)
            ).fetchall()

    return {
        'current_user': user_info,
        'currency': currency,
        'current_theme': theme,
        'available_themes': Config.THEMES,
        'unread_notifications': unread_notifications,
        'recent_notifications': recent_notifications,
        'income_categories': income_cats,
        'expense_categories': expense_cats,
        'user_accounts': user_accounts,
        'account_types': Config.ACCOUNT_TYPES,
        'bank_providers': Config.BANK_PROVIDERS,
        'get_bank_brand': get_bank_brand,
        'csrf_token': generate_csrf_token,
        'today': date.today().isoformat(),
        'current_month': date.today().strftime('%Y-%m')
    }

# ==========================================
# PUBLIC FRONT PAGE & 1-CLICK DEMO LOGIN
# ==========================================

@app.route('/')
@app.route('/home')
def home():
    summary = {'logged_in': False, 'income': 0, 'expense': 0,
               'balance': 0, 'budget_pct': 0.0, 'title': 'Fresh Account Balance'}
    if 'user_id' in session:
        db = get_db()
        month = date.today().strftime('%Y-%m')
        row = db.execute("""
            SELECT
                COALESCE(SUM(CASE WHEN type = 'income' THEN amount ELSE 0 END), 0) AS inc,
                COALESCE(SUM(CASE WHEN type = 'expense' THEN amount ELSE 0 END), 0) AS exp,
                COALESCE(SUM(CASE WHEN type = 'expense' AND strftime('%Y-%m', date) = ? THEN amount ELSE 0 END), 0) AS m_exp
            FROM transactions WHERE user_id = ?
        """, (month, session['user_id'])).fetchone()
        budget = db.execute(
            "SELECT COALESCE(SUM(amount), 0) AS b FROM budgets WHERE user_id = ? AND month = ?",
            (session['user_id'], month)).fetchone()['b']
        summary.update({
            'logged_in': True,
            'income': row['inc'],
            'expense': row['exp'],
            'balance': get_total_liquidity(db, session['user_id']),
            'budget_pct': round(row['m_exp'] / budget * 100, 1) if budget > 0 else 0.0,
            'title': 'Your Account Balance',
        })
    return render_template('index.html', summary=summary)

@app.route('/demo-login')
def demo_login():
    db = get_db()
    user = db.execute("SELECT * FROM users WHERE username = 'demo'").fetchone()
    if user:
        ensure_user_default_accounts(db, user['id'])
        db.commit()
        session.clear()
        session['user_id'] = user['id']
        session['username'] = user['username']
        session['full_name'] = user['full_name']
        session['role'] = user['role']
        flash(f'Welcome, {user["full_name"]}! Signed in via 1-Click Demo.', 'success')
        return redirect(url_for('dashboard'))
    flash('Demo account not found. Initializing now...', 'info')
    seed_demo_data()
    return redirect(url_for('demo_login'))


@app.route('/admin-demo-login')
def admin_demo_login():
    db = get_db()
    init_db()
    admin_user = db.execute("SELECT * FROM users WHERE role = 'admin' AND is_active = 1 ORDER BY id ASC LIMIT 1").fetchone()
    if not admin_user:
        flash('No active administrator account available.', 'danger')
        return redirect(url_for('login'))
    session.clear()
    session['user_id'] = admin_user['id']
    session['username'] = admin_user['username']
    session['full_name'] = admin_user['full_name']
    session['role'] = admin_user['role']
    flash(f'Signed in as {admin_user["full_name"]} (Admin Control Center).', 'success')
    return redirect(url_for('admin_panel'))

@app.route('/zero-account')
def zero_account():
    db = get_db()
    user = db.execute("SELECT * FROM users WHERE username = 'fresh_user'").fetchone()
    if not user:
        password_hash = generate_password_hash('password123')
        cursor = db.cursor()
        cursor.execute("""
            INSERT INTO users (username, email, password_hash, full_name, currency)
            VALUES (?, ?, ?, ?, ?)
        """, ('fresh_user', 'student@expensetracker.com', password_hash, 'Student User', '₹'))
        db.commit()
        user_id = cursor.lastrowid
    else:
        user_id = user['id']
        db.execute("DELETE FROM transactions WHERE user_id = ?", (user_id,))
        db.execute("DELETE FROM account_transfers WHERE user_id = ?", (user_id,))
        db.execute("DELETE FROM accounts WHERE user_id = ?", (user_id,))
        db.execute("DELETE FROM budgets WHERE user_id = ?", (user_id,))
        db.execute("DELETE FROM savings_goals WHERE user_id = ?", (user_id,))
        db.execute("DELETE FROM recurring_payments WHERE user_id = ?", (user_id,))
        db.execute("DELETE FROM notifications WHERE user_id = ?", (user_id,))
        db.execute("DELETE FROM activity_log WHERE user_id = ?", (user_id,))
        db.execute("DELETE FROM import_history WHERE user_id = ?", (user_id,))
        db.execute("DELETE FROM financial_insights WHERE user_id = ?", (user_id,))
        db.commit()

    ensure_user_default_accounts(db, user_id)
    db.commit()

    session.clear()
    session['user_id'] = user_id
    session['username'] = 'fresh_user'
    session['full_name'] = 'Student User'
    flash('Signed in to Fresh Account with ₹0 Balance. Ready to add your own records!', 'success')
    return redirect(url_for('dashboard'))

# ==========================================
# AUTHENTICATION ROUTES
# ==========================================

@app.route('/register', methods=['GET', 'POST'])
def register():
    if 'user_id' in session:
        return redirect(url_for('dashboard'))

    if request.method == 'POST':
        full_name = request.form.get('full_name', '').strip()
        username = request.form.get('username', '').strip().lower()
        email = request.form.get('email', '').strip().lower()
        currency = request.form.get('currency', '₹').strip()
        password = request.form.get('password', '')
        confirm_password = request.form.get('confirm_password', '')

        if not full_name or not username or not email or not password:
            flash('All required fields must be filled.', 'danger')
            return render_template('register.html')

        if len(username) < 3:
            flash('Username must be at least 3 characters long.', 'danger')
            return render_template('register.html')

        if '@' not in email or '.' not in email:
            flash('Please enter a valid email address.', 'danger')
            return render_template('register.html')

        if len(password) < 6:
            flash('Password must be at least 6 characters long.', 'danger')
            return render_template('register.html')

        if password != confirm_password:
            flash('Passwords do not match.', 'danger')
            return render_template('register.html')

        db = get_db()
        existing = db.execute("SELECT id FROM users WHERE username = ? OR email = ?", (username, email)).fetchone()
        if existing:
            flash('Username or email already exists. Please choose another or login.', 'warning')
            return render_template('register.html')

        password_hash = generate_password_hash(password)
        cursor = db.cursor()
        cursor.execute("""
            INSERT INTO users (username, email, password_hash, full_name, currency)
            VALUES (?, ?, ?, ?, ?)
        """, (username, email, password_hash, full_name, currency))
        new_user_id = cursor.lastrowid
        ensure_user_default_accounts(db, new_user_id)
        db.commit()

        session['user_id'] = new_user_id
        session['username'] = username
        session['full_name'] = full_name
        flash(f'Welcome, {full_name}! Your fresh ₹0 account has been created.', 'success')
        return redirect(url_for('dashboard'))

    return render_template('register.html')

@app.route('/login', methods=['GET', 'POST'])
def login():
    if 'user_id' in session:
        return redirect(url_for('dashboard'))

    if request.method == 'POST':
        login_identifier = request.form.get('login_identifier', '').strip().lower()
        password = request.form.get('password', '')

        if not login_identifier or not password:
            flash('Please enter both your username/email and password.', 'danger')
            return render_template('login.html')

        db = get_db()
        user = db.execute("""
            SELECT * FROM users WHERE username = ? OR email = ?
        """, (login_identifier, login_identifier)).fetchone()

        if user and check_password_hash(user['password_hash'], password):
            if not user['is_active']:
                flash('Your account has been suspended by an administrator.', 'danger')
                return render_template('login.html')
            ensure_user_default_accounts(db, user['id'])
            db.commit()
            session.clear()
            session['user_id'] = user['id']
            session['username'] = user['username']
            session['full_name'] = user['full_name']
            session['role'] = user['role']
            flash(f'Welcome back, {user["full_name"]}!', 'success')
            next_page = request.args.get('next')
            if not next_page and user['role'] == 'admin':
                return redirect(url_for('admin_panel'))
            return redirect(next_page or url_for('dashboard'))
        else:
            flash('Invalid username/email or password. Please try again.', 'danger')

    return render_template('login.html')
@app.route('/forgot-password', methods=['GET', 'POST'])
def forgot_password():
    if 'user_id' in session:
        return redirect(url_for('dashboard'))

    if request.method == 'POST':
        username = request.form.get('username', '').strip().lower()
        email = request.form.get('email', '').strip().lower()
        new_password = request.form.get('new_password', '')
        confirm_password = request.form.get('confirm_password', '')

        if not username or not email or not new_password or not confirm_password:
            flash('All fields are required.', 'danger')
            return render_template('forgot_password.html')

        if len(new_password) < 6:
            flash('New password must be at least 6 characters long.', 'danger')
            return render_template('forgot_password.html')

        if new_password != confirm_password:
            flash('Passwords do not match.', 'danger')
            return render_template('forgot_password.html')

        db = get_db()
        user = db.execute("SELECT id FROM users WHERE username = ? AND email = ?", (username, email)).fetchone()
        if not user:
            flash('No account matches that username and email.', 'danger')
            return render_template('forgot_password.html')

        db.execute("UPDATE users SET password_hash = ? WHERE id = ?",
                   (generate_password_hash(new_password), user['id']))
        db.commit()
        flash('Password reset successfully. Please sign in with your new password.', 'success')
        return redirect(url_for('login'))

    return render_template('forgot_password.html')
@app.route('/logout')
def logout():
    session.clear()
    flash('You have been logged out successfully.', 'info')
    return redirect(url_for('home'))

# ==========================================
# DASHBOARD ROUTE
# ==========================================

@app.route('/dashboard')
@login_required
def dashboard():
    user_id = session['user_id']
    db = get_db()
    today = date.today()
    current_month_str = today.strftime('%Y-%m')
    prev_month_str = shift_month(current_month_str, -1)

    stats = db.execute("""
        SELECT 
            COALESCE(SUM(CASE WHEN type = 'income' THEN amount ELSE 0 END), 0) AS total_income,
            COALESCE(SUM(CASE WHEN type = 'expense' THEN amount ELSE 0 END), 0) AS total_expenses,
            COALESCE(SUM(CASE WHEN type = 'income' AND strftime('%Y-%m', date) = ? THEN amount ELSE 0 END), 0) AS monthly_income,
            COALESCE(SUM(CASE WHEN type = 'expense' AND strftime('%Y-%m', date) = ? THEN amount ELSE 0 END), 0) AS monthly_expenses
        FROM transactions
        WHERE user_id = ?
    """, (current_month_str, current_month_str, user_id)).fetchone()

    total_income = stats['total_income']
    total_expenses = stats['total_expenses']
    current_balance = get_total_liquidity(db, user_id)
    monthly_income = stats['monthly_income']
    monthly_expenses = stats['monthly_expenses']

    budget_row = db.execute("""
        SELECT COALESCE(SUM(amount), 0) AS total_budget
        FROM budgets
        WHERE user_id = ? AND month = ?
    """, (user_id, current_month_str)).fetchone()
    monthly_budget = budget_row['total_budget'] if budget_row else 0.0

    budget_spent_pct = 0.0
    if monthly_budget > 0:
        budget_spent_pct = round((monthly_expenses / monthly_budget) * 100, 1)

    savings_row = db.execute("""
        SELECT COALESCE(SUM(current_amount), 0) AS total_saved
        FROM savings_goals
        WHERE user_id = ?
    """, (user_id,)).fetchone()
    total_savings = savings_row['total_saved'] if savings_row else 0.0

    recent_transactions = db.execute("""
        SELECT t.*, a.name AS account_name, a.bank_code AS bank_code, a.account_last4 AS account_last4
        FROM transactions t
        LEFT JOIN accounts a ON t.account_id = a.id
        WHERE t.user_id = ?
        ORDER BY t.date DESC, t.id DESC
        LIMIT 7
    """, (user_id,)).fetchall()

    accounts = get_user_accounts_with_balances(db, user_id)
    predictions = compute_predictions_and_insights(db, user_id, persist_insights=True)
    comparison = compute_monthly_comparison(db, user_id, prev_month_str, current_month_str)
    health = compute_financial_health_score(db, user_id)
    upcoming_recurring = db.execute("""
        SELECT r.*, a.name AS account_name
        FROM recurring_payments r
        LEFT JOIN accounts a ON r.account_id = a.id
        WHERE r.user_id = ? AND r.is_active = 1
        ORDER BY r.next_due_date ASC
        LIMIT 5
    """, (user_id,)).fetchall()

    return render_template('dashboard.html',
        total_income=total_income,
        total_expenses=total_expenses,
        current_balance=current_balance,
        monthly_income=monthly_income,
        monthly_expenses=monthly_expenses,
        monthly_budget=monthly_budget,
        budget_spent_pct=budget_spent_pct,
        total_savings=total_savings,
        recent_transactions=recent_transactions,
        accounts=accounts,
        predictions=predictions,
        comparison=comparison,
        health=health,
        upcoming_recurring=upcoming_recurring,
        month_name=today.strftime('%B %Y')
    )

# ==========================================
# INCOME MANAGEMENT
# ==========================================

@app.route('/income')
@login_required
def income():
    user_id = session['user_id']
    db = get_db()
    current_month_str = date.today().strftime('%Y-%m')

    incomes = db.execute("""
        SELECT t.*, a.name AS account_name, a.bank_code AS bank_code, a.account_last4 AS account_last4
        FROM transactions t
        LEFT JOIN accounts a ON t.account_id = a.id
        WHERE t.user_id = ? AND t.type = 'income'
        ORDER BY t.date DESC, t.id DESC
    """, (user_id,)).fetchall()

    stats = db.execute("""
        SELECT 
            COALESCE(SUM(amount), 0) AS total_income,
            COALESCE(SUM(CASE WHEN strftime('%Y-%m', date) = ? THEN amount ELSE 0 END), 0) AS month_income,
            COUNT(id) AS count,
            COALESCE(AVG(amount), 0) AS avg_income
        FROM transactions
        WHERE user_id = ? AND type = 'income'
    """, (current_month_str, user_id)).fetchone()

    top_cat_row = db.execute("""
        SELECT category, SUM(amount) AS sum_amount
        FROM transactions
        WHERE user_id = ? AND type = 'income'
        GROUP BY category
        ORDER BY sum_amount DESC
        LIMIT 1
    """, (user_id,)).fetchone()

    top_category = top_cat_row['category'] if top_cat_row else 'None'

    return render_template('income.html',
        incomes=incomes,
        total_income=stats['total_income'],
        month_income=stats['month_income'],
        income_count=stats['count'],
        avg_income=stats['avg_income'],
        top_category=top_category
    )

@app.route('/income/add', methods=['POST'])
@login_required
def add_income():
    user_id = session['user_id']
    title = request.form.get('title', '').strip()
    amount = request.form.get('amount', type=float)
    category = request.form.get('category', '').strip()
    t_date = request.form.get('date', '').strip()
    description = request.form.get('description', '').strip()
    raw_account_id = request.form.get('account_id')

    if not title or not amount or amount <= 0 or not category or not is_valid_date(t_date):
        flash('Please provide valid title, positive amount, category, and date.', 'danger')
        return redirect(url_for('income'))

    db = get_db()
    account_id = resolve_user_account_id(db, user_id, raw_account_id)
    acc_row = db.execute("SELECT name FROM accounts WHERE id = ?", (account_id,)).fetchone() if account_id else None
    acc_label = acc_row['name'] if acc_row else 'Primary Account'
    u_row = db.execute("SELECT currency FROM users WHERE id = ?", (user_id,)).fetchone()
    cur = u_row['currency'] if u_row else '₹'

    db.execute("""
        INSERT INTO transactions (
            user_id, type, title, amount, category, date, description, account_id
        )
        VALUES (?, 'income', ?, ?, ?, ?, ?, ?)
    """, (user_id, title, amount, category, t_date, description, account_id))
    db.commit()

    add_notification(
        db,
        user_id,
        f'Income added: +{cur}{amount:,.2f} — "{title}" credited to {acc_label} ({category}).',
        'success'
    )
    log_activity(
        db,
        user_id,
        'Added income',
        f'{title} - {cur}{amount:.2f} ({category})'
    )

    flash(f'Income added: +{cur}{amount:,.2f} ("{title}") credited to {acc_label}!', 'success')
    return redirect(url_for('income'))

@app.route('/income/edit/<int:id>', methods=['POST'])
@login_required
def edit_income(id):
    user_id = session['user_id']

    title = request.form.get('title', '').strip()
    amount = request.form.get('amount', type=float)
    category = request.form.get('category', '').strip()
    t_date = request.form.get('date', '').strip()
    description = request.form.get('description', '').strip()
    raw_account_id = request.form.get('account_id')

    if not title or not amount or amount <= 0 or not category or not is_valid_date(t_date):
        flash('Please provide valid income details.', 'danger')
        return redirect(url_for('income'))

    db = get_db()
    account_id = resolve_user_account_id(db, user_id, raw_account_id)

    result = db.execute("""
        UPDATE transactions
        SET title = ?, amount = ?, category = ?, date = ?, description = ?, account_id = ?
        WHERE id = ? AND user_id = ? AND type = 'income'
    """, (title, amount, category, t_date, description, account_id, id, user_id))

    db.commit()

    if result.rowcount > 0:
        log_activity(
            db,
            user_id,
            'Edited income',
            f'{title} - ₹{amount:.2f} ({category})'
        )
        flash('Income updated successfully!', 'success')
    else:
        flash('Income record not found.', 'danger')

    return redirect(url_for('income'))

@app.route('/income/delete/<int:id>', methods=['POST'])
@login_required
def delete_income(id):
    user_id = session['user_id']
    db = get_db()

    result = db.execute(
        "DELETE FROM transactions WHERE id = ? AND user_id = ? AND type = 'income'",
        (id, user_id)
    )
    db.commit()

    if result.rowcount > 0:
        flash('Income deleted successfully.', 'info')
    else:
        flash('Record not found or unauthorized.', 'danger')

    return redirect(url_for('income'))
# ==========================================
# EXPENSE MANAGEMENT
# ==========================================

@app.route('/expenses')
@login_required
def expenses():
    user_id = session['user_id']
    db = get_db()
    current_month_str = date.today().strftime('%Y-%m')

    expense_list = db.execute("""
        SELECT t.*, a.name AS account_name, a.bank_code AS bank_code, a.account_last4 AS account_last4
        FROM transactions t
        LEFT JOIN accounts a ON t.account_id = a.id
        WHERE t.user_id = ? AND t.type = 'expense'
        ORDER BY t.date DESC, t.id DESC
    """, (user_id,)).fetchall()

    stats = db.execute("""
        SELECT 
            COALESCE(SUM(amount), 0) AS total_expense,
            COALESCE(SUM(CASE WHEN strftime('%Y-%m', date) = ? THEN amount ELSE 0 END), 0) AS month_expense,
            COUNT(id) AS count,
            COALESCE(AVG(amount), 0) AS avg_expense
        FROM transactions
        WHERE user_id = ? AND type = 'expense'
    """, (current_month_str, user_id)).fetchone()

    top_cat_row = db.execute("""
        SELECT category, SUM(amount) AS sum_amount
        FROM transactions
        WHERE user_id = ? AND type = 'expense'
        GROUP BY category
        ORDER BY sum_amount DESC
        LIMIT 1
    """, (user_id,)).fetchone()

    top_category = top_cat_row['category'] if top_cat_row else 'None'

    return render_template('expenses.html',
        expenses=expense_list,
        total_expense=stats['total_expense'],
        month_expense=stats['month_expense'],
        expense_count=stats['count'],
        avg_expense=stats['avg_expense'],
        top_category=top_category
    )

@app.route('/expenses/add', methods=['POST'])
@login_required
def add_expense():
    user_id = session['user_id']
    title = request.form.get('title', '').strip()
    amount = request.form.get('amount', type=float)
    category = request.form.get('category', '').strip()
    t_date = request.form.get('date', '').strip()
    description = request.form.get('description', '').strip()
    raw_account_id = request.form.get('account_id')

    if not title or not amount or amount <= 0 or not category or not is_valid_date(t_date):
        flash('Please provide valid title, positive amount, category, and date.', 'danger')
        return redirect(url_for('expenses'))

    db = get_db()
    account_id = resolve_user_account_id(db, user_id, raw_account_id)
    acc_row = db.execute("SELECT name FROM accounts WHERE id = ?", (account_id,)).fetchone() if account_id else None
    acc_label = acc_row['name'] if acc_row else 'Primary Account'
    u_row = db.execute("SELECT currency FROM users WHERE id = ?", (user_id,)).fetchone()
    cur = u_row['currency'] if u_row else '₹'

    db.execute("""
        INSERT INTO transactions (
            user_id, type, title, amount, category, date, description, account_id
        )
        VALUES (?, 'expense', ?, ?, ?, ?, ?, ?)
    """, (user_id, title, amount, category, t_date, description, account_id))
    db.commit()
    add_notification(
        db,
        user_id,
        f'Expense added: -{cur}{amount:,.2f} — "{title}" paid from {acc_label} ({category}).',
        'info'
    )
    log_activity(db, user_id, 'Added expense', f'{title} - {cur}{amount:.2f} ({category})')
    month_str = t_date[:7]

    budget_row = db.execute("""
        SELECT amount FROM budgets
        WHERE user_id = ? AND category = ? AND month = ?
    """, (user_id, category, month_str)).fetchone()

    if budget_row:
        spent_row = db.execute("""
            SELECT SUM(amount) as total_spent
            FROM transactions
            WHERE user_id = ? AND category = ?
            AND strftime('%Y-%m', date) = ?
            AND type = 'expense'
        """, (user_id, category, month_str)).fetchone()

        spent = spent_row['total_spent'] or 0.0
        budget = budget_row['amount']

        if spent > budget:
            msg = f'Budget exceeded for {category} ({month_str}): spent ₹{spent:.2f} of ₹{budget:.2f}.'
            add_notification(db, user_id, msg, 'danger')
            flash(
                f'Warning: You have exceeded your {category} budget '
                f'of ₹{budget:.2f} (Total spent: ₹{spent:.2f})!',
                'danger'
            )
        elif spent >= budget * 0.85:
            pct_used = int((spent / budget) * 100)
            add_notification(db, user_id, f'{category} budget is {pct_used}% used ({month_str}).', 'warning')
            flash(
                f'Notice: You have used {pct_used}% '
                f'of your {category} budget.',
                'warning'
            )
        else:
            flash(
                f'Expense "{title}" recorded successfully!',
                'success'
            )
    else:
        flash(
            f'Expense "{title}" recorded successfully!',
            'success'
        )

    return redirect(url_for('expenses'))

@app.route('/expenses/edit/<int:id>', methods=['POST'])
@login_required
def edit_expense(id):
    user_id = session['user_id']

    title = request.form.get('title', '').strip()
    amount = request.form.get('amount', type=float)
    category = request.form.get('category', '').strip()
    t_date = request.form.get('date', '').strip()
    description = request.form.get('description', '').strip()
    raw_account_id = request.form.get('account_id')

    if not title or not amount or amount <= 0 or not category or not is_valid_date(t_date):
        flash('Please provide valid expense details.', 'danger')
        return redirect(url_for('expenses'))

    db = get_db()
    account_id = resolve_user_account_id(db, user_id, raw_account_id)

    result = db.execute("""
        UPDATE transactions
        SET title = ?, amount = ?, category = ?, date = ?, description = ?, account_id = ?
        WHERE id = ? AND user_id = ? AND type = 'expense'
    """, (title, amount, category, t_date, description, account_id, id, user_id))

    db.commit()

    if result.rowcount > 0:
        log_activity(
            db,
            user_id,
            'Edited expense',
            f'{title} - ₹{amount:.2f} ({category})'
        )
        flash('Expense updated successfully!', 'success')
    else:
        flash('Expense record not found.', 'danger')

    return redirect(url_for('expenses'))

@app.route('/expenses/delete/<int:id>', methods=['POST'])
@login_required
def delete_expense(id):
    user_id = session['user_id']
    db = get_db()

    result = db.execute(
        "DELETE FROM transactions WHERE id = ? AND user_id = ? AND type = 'expense'",
        (id, user_id)
    )
    db.commit()

    if result.rowcount > 0:
        log_activity(
            db,
            user_id,
            'Deleted expense',
            f'Record #{id}'
        )
        flash('Expense deleted successfully!', 'success')
    else:
        flash('Expense record not found.', 'danger')

    return redirect(url_for('expenses'))

# ==========================================
# TRANSACTION HISTORY & CSV EXPORT
# ==========================================

def _build_transaction_filter_sql(user_id):
    search_q = request.args.get('q', '').strip()
    filter_type = request.args.get('type', 'all').strip()
    filter_category = request.args.get('category', 'all').strip()
    filter_account = request.args.get('account_id', 'all').strip()
    start_date = request.args.get('start_date', '').strip()
    end_date = request.args.get('end_date', '').strip()
    sort_by = request.args.get('sort', 'date_desc').strip()

    where_sql = " WHERE t.user_id = ?"
    params = [user_id]

    if search_q:
        where_sql += " AND (t.title LIKE ? OR t.description LIKE ?)"
        params.extend([f"%{search_q}%", f"%{search_q}%"])

    if filter_type in ('income', 'expense'):
        where_sql += " AND t.type = ?"
        params.append(filter_type)

    if filter_category and filter_category != 'all':
        where_sql += " AND t.category = ?"
        params.append(filter_category)

    if filter_account and filter_account != 'all':
        try:
            where_sql += " AND t.account_id = ?"
            params.append(int(filter_account))
        except ValueError:
            filter_account = 'all'

    if start_date:
        where_sql += " AND t.date >= ?"
        params.append(start_date)

    if end_date:
        where_sql += " AND t.date <= ?"
        params.append(end_date)

    order_sql = " ORDER BY t.date DESC, t.id DESC"
    if sort_by == 'date_asc':
        order_sql = " ORDER BY t.date ASC, t.id ASC"
    elif sort_by == 'amount_desc':
        order_sql = " ORDER BY t.amount DESC, t.date DESC"
    elif sort_by == 'amount_asc':
        order_sql = " ORDER BY t.amount ASC, t.date DESC"

    return where_sql, order_sql, params, {
        'search_q': search_q,
        'filter_type': filter_type,
        'filter_category': filter_category,
        'filter_account': filter_account,
        'start_date': start_date,
        'end_date': end_date,
        'sort_by': sort_by,
    }


@app.route('/transactions')
@login_required
def transactions():
    user_id = session['user_id']
    db = get_db()

    where_sql, order_sql, params, filters = _build_transaction_filter_sql(user_id)
    query = f"""
        SELECT t.*, a.name AS account_name, a.bank_code AS bank_code, a.account_last4 AS account_last4
        FROM transactions t
        LEFT JOIN accounts a ON t.account_id = a.id
        {where_sql}
        {order_sql}
    """
    records = db.execute(query, params).fetchall()

    total_inc = sum(r['amount'] for r in records if r['type'] == 'income')
    total_exp = sum(r['amount'] for r in records if r['type'] == 'expense')
    net_diff = total_inc - total_exp

    custom_cats = [
        r['name'] for r in db.execute(
            "SELECT name FROM categories WHERE user_id = ?", (user_id,)
        ).fetchall()
    ]
    all_categories = sorted(list(set(Config.INCOME_CATEGORIES + Config.EXPENSE_CATEGORIES + custom_cats)))

    return render_template('transactions.html',
        transactions=records,
        total_income=total_inc,
        total_expense=total_exp,
        net_diff=net_diff,
        all_categories=all_categories,
        search_q=filters['search_q'],
        filter_type=filters['filter_type'],
        filter_category=filters['filter_category'],
        filter_account=filters['filter_account'],
        start_date=filters['start_date'],
        end_date=filters['end_date'],
        sort_by=filters['sort_by']
    )

@app.route('/transactions/export')
@login_required
def export_transactions_csv():
    user_id = session['user_id']
    db = get_db()

    where_sql, _, params, _ = _build_transaction_filter_sql(user_id)
    query = f"""
        SELECT t.id, t.type, t.title, t.amount, t.category,
               COALESCE(a.name, 'Unassigned') AS account_name,
               t.date, t.description, t.created_at
        FROM transactions t
        LEFT JOIN accounts a ON t.account_id = a.id
        {where_sql}
        ORDER BY t.date DESC, t.id DESC
    """
    rows = db.execute(query, params).fetchall()

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(['Transaction ID', 'Type', 'Title', 'Amount', 'Category', 'Account', 'Date', 'Description', 'Recorded At'])

    for row in rows:
        writer.writerow([
            row['id'],
            row['type'].upper(),
            row['title'],
            f"{row['amount']:.2f}",
            row['category'],
            row['account_name'],
            row['date'],
            row['description'] or '',
            row['created_at']
        ])

    filename = f"transactions_export_{date.today().isoformat()}.csv"
    return Response(
        output.getvalue(),
        mimetype="text/csv",
        headers={"Content-disposition": f"attachment; filename={filename}"}
    )

@app.route('/transactions/export/pdf')
@login_required
def export_transactions_pdf():
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer

    user_id = session['user_id']
    db = get_db()

    where_sql, _, params, _ = _build_transaction_filter_sql(user_id)
    query = f"""
        SELECT t.type, t.title, t.amount, t.category,
               COALESCE(a.name, 'Default') AS account_name,
               t.date, t.description
        FROM transactions t
        LEFT JOIN accounts a ON t.account_id = a.id
        {where_sql}
        ORDER BY t.date DESC, t.id DESC
    """
    rows = db.execute(query, params).fetchall()

    total_inc = sum(r['amount'] for r in rows if r['type'] == 'income')
    total_exp = sum(r['amount'] for r in rows if r['type'] == 'expense')

    user = db.execute("SELECT full_name FROM users WHERE id = ?", (user_id,)).fetchone()
    styles = getSampleStyleSheet()
    cell = styles['BodyText']
    cell.fontSize = 8
    cell.leading = 10

    buffer = io.BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=landscape(A4),
                            leftMargin=12*mm, rightMargin=12*mm, topMargin=12*mm, bottomMargin=12*mm,
                            title="Transaction Report")
    elements = [
        Paragraph("Daily Expense Tracker - Transaction Report", styles['Title']),
        Paragraph(f"User: {user['full_name'] if user else ''} &nbsp;&nbsp; Generated: {date.today().isoformat()}", styles['Normal']),
        Spacer(1, 4*mm),
        Paragraph(f"Total Income: Rs. {total_inc:,.2f} &nbsp;&nbsp; Total Expense: Rs. {total_exp:,.2f} "
                  f"&nbsp;&nbsp; Net: Rs. {total_inc - total_exp:,.2f}", styles['Normal']),
        Spacer(1, 4*mm),
    ]

    data = [['#', 'Date', 'Type', 'Title', 'Category', 'Account', 'Amount (Rs.)', 'Description']]
    for i, r in enumerate(rows, 1):
        sign = '+' if r['type'] == 'income' else '-'
        data.append([
            str(i), r['date'], r['type'].capitalize(),
            Paragraph(str(r['title']).replace('&', '&amp;').replace('<', '&lt;'), cell),
            r['category'],
            r['account_name'],
            f"{sign}{r['amount']:,.2f}",
            Paragraph(str(r['description'] or '').replace('&', '&amp;').replace('<', '&lt;'), cell),
        ])
    if not rows:
        data.append(['', 'No records found', '', '', '', '', '', ''])

    table = Table(data, repeatRows=1,
                  colWidths=[9*mm, 22*mm, 18*mm, 52*mm, 34*mm, 32*mm, 28*mm, 67*mm])
    table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#0d1b2e')),
        ('TEXTCOLOR', (0, 0), (-1, 0), colors.HexColor('#facc15')),
        ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
        ('FONTSIZE', (0, 0), (-1, -1), 8),
        ('ALIGN', (6, 0), (6, -1), 'RIGHT'),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#f3f4f6')]),
        ('GRID', (0, 0), (-1, -1), 0.25, colors.HexColor('#d1d5db')),
    ]))
    elements.append(table)
    doc.build(elements)

    filename = f"transactions_export_{date.today().isoformat()}.pdf"
    return Response(
        buffer.getvalue(),
        mimetype="application/pdf",
        headers={"Content-disposition": f"attachment; filename={filename}"}
    )

@app.route('/transactions/delete/<int:id>', methods=['POST'])
@login_required
def delete_transaction(id):
    user_id = session['user_id']
    db = get_db()
    row = db.execute("SELECT title, amount FROM transactions WHERE id = ? AND user_id = ?", (id, user_id)).fetchone()
    result = db.execute("DELETE FROM transactions WHERE id = ? AND user_id = ?", (id, user_id))
    db.commit()

    if result.rowcount > 0:
        flash('Transaction deleted successfully.', 'info')
        log_activity(db, user_id, 'Deleted transaction', f'{row["title"]} - ₹{row["amount"]:.2f}' if row else f'Record #{id}')
    else:
        flash('Record not found or unauthorized.', 'danger')

    return redirect(request.referrer or url_for('transactions'))

@app.route('/transactions/edit/<int:id>', methods=['POST'])
@login_required
def edit_transaction(id):
    user_id = session['user_id']
    title = request.form.get('title', '').strip()
    amount = request.form.get('amount', type=float)
    category = request.form.get('category', '').strip()
    t_date = request.form.get('date', '').strip()
    description = request.form.get('description', '').strip()
    raw_account_id = request.form.get('account_id')

    if not title or not amount or amount <= 0 or not category or not is_valid_date(t_date):
        flash('Invalid transaction details.', 'danger')
        return redirect(request.referrer or url_for('transactions'))

    db = get_db()
    account_id = resolve_user_account_id(db, user_id, raw_account_id)
    result = db.execute("""
        UPDATE transactions
        SET title = ?, amount = ?, category = ?, date = ?, description = ?, account_id = ?
        WHERE id = ? AND user_id = ?
    """, (title, amount, category, t_date, description, account_id, id, user_id))
    db.commit()

    if result.rowcount > 0:
        log_activity(db, user_id, 'Edited transaction', f'{title} - ₹{amount:.2f} ({category})')
        flash('Transaction updated successfully.', 'success')
    else:
        flash('Record not found or unauthorized.', 'danger')

    return redirect(request.referrer or url_for('transactions'))

# ==========================================
# MONTHLY BUDGET MANAGEMENT
# ==========================================

@app.route('/budget')
@login_required
def budget():
    user_id = session['user_id']
    db = get_db()
    selected_month = request.args.get('month', date.today().strftime('%Y-%m'))

    budget_records = db.execute("""
        SELECT * FROM budgets
        WHERE user_id = ? AND month = ?
        ORDER BY amount DESC
    """, (user_id, selected_month)).fetchall()

    spending_records = db.execute("""
        SELECT category, SUM(amount) AS spent
        FROM transactions
        WHERE user_id = ? AND type = 'expense' AND strftime('%Y-%m', date) = ?
        GROUP BY category
    """, (user_id, selected_month)).fetchall()

    spending_map = {row['category']: row['spent'] for row in spending_records}

    total_budgeted = sum(b['amount'] for b in budget_records)
    total_spent_in_month = sum(spending_map.values())
    total_remaining = total_budgeted - total_spent_in_month
    overall_spent_pct = round((total_spent_in_month / total_budgeted * 100), 1) if total_budgeted > 0 else 0

    budget_details = []
    for b in budget_records:
        cat = b['category']
        spent = spending_map.get(cat, 0.0)
        allocated = b['amount']
        remaining = allocated - spent
        pct = round((spent / allocated) * 100, 1) if allocated > 0 else 0
        
        status = 'safe'
        if pct >= 100:
            status = 'danger'
        elif pct >= 80:
            status = 'warning'

        budget_details.append({
            'id': b['id'],
            'category': cat,
            'allocated': allocated,
            'spent': spent,
            'remaining': remaining,
            'percentage': pct,
            'status': status
        })

    budgeted_cats = {b['category'] for b in budget_records}
    available_categories = [c for c in Config.EXPENSE_CATEGORIES if c not in budgeted_cats]

    try:
        month_dt = datetime.strptime(selected_month, '%Y-%m')
        readable_month = month_dt.strftime('%B %Y')
    except ValueError:
        readable_month = selected_month

    return render_template('budget.html',
        selected_month=selected_month,
        readable_month=readable_month,
        budget_details=budget_details,
        total_budgeted=total_budgeted,
        total_spent=total_spent_in_month,
        total_remaining=total_remaining,
        overall_spent_pct=overall_spent_pct,
        available_categories=available_categories
    )

@app.route('/budget/set', methods=['POST'])
@login_required
def set_budget():
    user_id = session['user_id']
    category = request.form.get('category', '').strip()
    month = request.form.get('month', '').strip()
    amount = request.form.get('amount', type=float)

    if not category or not month or not amount or amount <= 0:
        flash('Please provide valid category, month (YYYY-MM), and positive budget amount.', 'danger')
        return redirect(url_for('budget', month=month))

    db = get_db()
    existing = db.execute("""
        SELECT id FROM budgets WHERE user_id = ? AND category = ? AND month = ?
    """, (user_id, category, month)).fetchone()

    if existing:
        db.execute("UPDATE budgets SET amount = ? WHERE id = ?", (amount, existing['id']))
        flash(f'Budget for {category} updated to ₹{amount:.2f} for {month}.', 'success')
    else:
        db.execute("""
            INSERT INTO budgets (user_id, category, month, amount)
            VALUES (?, ?, ?, ?)
        """, (user_id, category, month, amount))
        flash(f'Budget for {category} set to ₹{amount:.2f} for {month}.', 'success')

    db.commit()
    return redirect(url_for('budget', month=month))

@app.route('/budget/delete/<int:id>', methods=['POST'])
@login_required
def delete_budget(id):
    user_id = session['user_id']
    month = request.form.get('month', date.today().strftime('%Y-%m'))
    db = get_db()
    db.execute("DELETE FROM budgets WHERE id = ? AND user_id = ?", (id, user_id))
    db.commit()
    flash('Budget allocation removed.', 'info')
    return redirect(url_for('budget', month=month))

# ==========================================
# SAVINGS GOALS
# ==========================================

@app.route('/savings')
@login_required
def savings():
    user_id = session['user_id']
    db = get_db()

    goals = db.execute("""
        SELECT * FROM savings_goals
        WHERE user_id = ?
        ORDER BY target_date ASC
    """, (user_id,)).fetchall()

    goal_list = []
    total_target = 0.0
    total_saved = 0.0
    today = date.today()

    for g in goals:
        target = g['target_amount']
        current = g['current_amount']
        total_target += target
        total_saved += current

        pct = min(100.0, round((current / target) * 100, 1)) if target > 0 else 0.0
        remaining = max(0.0, target - current)

        try:
            target_dt = datetime.strptime(g['target_date'], '%Y-%m-%d').date()
            days_left = (target_dt - today).days
        except Exception:
            days_left = 0

        goal_list.append({
            'id': g['id'],
            'name': g['name'],
            'target_amount': target,
            'current_amount': current,
            'target_date': g['target_date'],
            'description': g['description'] or '',
            'percentage': pct,
            'remaining': remaining,
            'days_left': days_left,
            'is_completed': current >= target
        })

    overall_pct = round((total_saved / total_target) * 100, 1) if total_target > 0 else 0.0

    return render_template('savings.html',
        goals=goal_list,
        total_target=total_target,
        total_saved=total_saved,
        total_remaining=max(0.0, total_target - total_saved),
        overall_pct=overall_pct
    )

@app.route('/savings/add', methods=['POST'])
@login_required
def add_savings_goal():
    user_id = session['user_id']
    name = request.form.get('name', '').strip()
    target_amount = request.form.get('target_amount', type=float)
    current_amount = request.form.get('current_amount', 0.0, type=float)
    target_date = request.form.get('target_date', '').strip()
    description = request.form.get('description', '').strip()

    if not name or not target_amount or target_amount <= 0 or not target_date:
        flash('Please provide a goal name, positive target amount, and target completion date.', 'danger')
        return redirect(url_for('savings'))

    db = get_db()
    db.execute("""
        INSERT INTO savings_goals (user_id, name, target_amount, current_amount, target_date, description)
        VALUES (?, ?, ?, ?, ?, ?)
    """, (user_id, name, target_amount, current_amount or 0.0, target_date, description))
    db.commit()

    flash(f'Savings goal "{name}" created successfully!', 'success')
    return redirect(url_for('savings'))

@app.route('/savings/edit/<int:id>', methods=['POST'])
@login_required
def edit_savings_goal(id):
    user_id = session['user_id']
    name = request.form.get('name', '').strip()
    target_amount = request.form.get('target_amount', type=float)
    current_amount = request.form.get('current_amount', type=float)
    target_date = request.form.get('target_date', '').strip()
    description = request.form.get('description', '').strip()

    if not name or not target_amount or target_amount <= 0 or not target_date or current_amount is None:
        flash('Invalid goal details. Please check your inputs.', 'danger')
        return redirect(url_for('savings'))

    db = get_db()
    result = db.execute("""
        UPDATE savings_goals
        SET name = ?, target_amount = ?, current_amount = ?, target_date = ?, description = ?
        WHERE id = ? AND user_id = ?
    """, (name, target_amount, current_amount, target_date, description, id, user_id))
    db.commit()

    if result.rowcount > 0:
        flash('Savings goal updated successfully.', 'success')
    else:
        flash('Goal not found or unauthorized.', 'danger')

    return redirect(url_for('savings'))

@app.route('/savings/add_funds/<int:id>', methods=['POST'])
@login_required
def add_funds_savings(id):
    user_id = session['user_id']
    deposit_amount = request.form.get('amount', type=float)

    if not deposit_amount or deposit_amount <= 0:
        flash('Please enter a valid deposit amount greater than zero.', 'danger')
        return redirect(url_for('savings'))

    db = get_db()
    goal = db.execute("SELECT * FROM savings_goals WHERE id = ? AND user_id = ?", (id, user_id)).fetchone()
    if not goal:
        flash('Goal not found.', 'danger')
        return redirect(url_for('savings'))

    new_total = goal['current_amount'] + deposit_amount
    db.execute("UPDATE savings_goals SET current_amount = ? WHERE id = ? AND user_id = ?", (new_total, id, user_id))
    db.commit()

    flash(f'Added funds successfully! Current total: ₹{new_total:.2f}', 'success')
    return redirect(url_for('savings'))

@app.route('/savings/delete/<int:id>', methods=['POST'])
@login_required
def delete_savings_goal(id):
    user_id = session['user_id']
    db = get_db()
    result = db.execute("DELETE FROM savings_goals WHERE id = ? AND user_id = ?", (id, user_id))
    db.commit()

    if result.rowcount > 0:
        flash('Savings goal deleted successfully.', 'info')
    else:
        flash('Goal not found or unauthorized.', 'danger')

    return redirect(url_for('savings'))

# ==========================================
# REPORTS & ANALYTICS
# ==========================================

@app.route('/reports')
@login_required
def reports():
    user_id = session['user_id']
    db = get_db()
    today = date.today()

    period = request.args.get('period', 'monthly')
    
    if period == 'weekly':
        start_date = (today - timedelta(days=7)).isoformat()
        end_date = today.isoformat()
        period_title = "Last 7 Days"
    elif period == 'yearly':
        start_date = date(today.year, 1, 1).isoformat()
        end_date = date(today.year, 12, 31).isoformat()
        period_title = f"Year {today.year}"
    elif period == 'all':
        start_date = '2000-01-01'
        end_date = '2099-12-31'
        period_title = "All Time"
    else:
        period = 'monthly'
        start_date = date(today.year, today.month, 1).isoformat()
        next_month = today.replace(day=28) + timedelta(days=4)
        end_of_month = next_month - timedelta(days=next_month.day)
        end_date = end_of_month.isoformat()
        period_title = today.strftime('%B %Y')

    summary = db.execute("""
        SELECT 
            COALESCE(SUM(CASE WHEN type = 'income' THEN amount ELSE 0 END), 0) AS total_income,
            COALESCE(SUM(CASE WHEN type = 'expense' THEN amount ELSE 0 END), 0) AS total_expenses,
            COUNT(id) AS transaction_count
        FROM transactions
        WHERE user_id = ? AND date BETWEEN ? AND ?
    """, (user_id, start_date, end_date)).fetchone()

    total_income = summary['total_income']
    total_expenses = summary['total_expenses']
    net_savings = total_income - total_expenses
    savings_rate = round((net_savings / total_income * 100), 1) if total_income > 0 else 0.0

    category_expenses = db.execute("""
        SELECT category, SUM(amount) AS total, COUNT(id) AS count
        FROM transactions
        WHERE user_id = ? AND type = 'expense' AND date BETWEEN ? AND ?
        GROUP BY category
        ORDER BY total DESC
    """, (user_id, start_date, end_date)).fetchall()

    cat_breakdown = []
    for row in category_expenses:
        pct = round((row['total'] / total_expenses * 100), 1) if total_expenses > 0 else 0
        cat_breakdown.append({
            'category': row['category'],
            'total': row['total'],
            'count': row['count'],
            'percentage': pct
        })

    category_income = db.execute("""
        SELECT category, SUM(amount) AS total, COUNT(id) AS count
        FROM transactions
        WHERE user_id = ? AND type = 'income' AND date BETWEEN ? AND ?
        GROUP BY category
        ORDER BY total DESC
    """, (user_id, start_date, end_date)).fetchall()

    inc_breakdown = []
    for row in category_income:
        pct = round((row['total'] / total_income * 100), 1) if total_income > 0 else 0
        inc_breakdown.append({
            'category': row['category'],
            'total': row['total'],
            'count': row['count'],
            'percentage': pct
        })

    return render_template('reports.html',
        period=period,
        period_title=period_title,
        start_date=start_date,
        end_date=end_date,
        total_income=total_income,
        total_expenses=total_expenses,
        net_savings=net_savings,
        savings_rate=savings_rate,
        transaction_count=summary['transaction_count'],
        cat_breakdown=cat_breakdown,
        inc_breakdown=inc_breakdown
    )

# ==========================================
# JSON API ENDPOINTS FOR CHARTS
# ==========================================

@app.route('/api/charts/income_vs_expense')
@login_required
def api_chart_income_vs_expense():
    user_id = session['user_id']
    db = get_db()
    today = date.today()

    months = []
    for i in range(5, -1, -1):
        m_date = today.replace(day=1) - timedelta(days=i*30)
        m_str = m_date.strftime('%Y-%m')
        if m_str not in [m['key'] for m in months]:
            months.append({
                'key': m_str,
                'label': m_date.strftime('%b %Y')
            })

    curr_m_str = today.strftime('%Y-%m')
    if curr_m_str not in [m['key'] for m in months]:
        months.append({'key': curr_m_str, 'label': today.strftime('%b %Y')})

    labels = [m['label'] for m in months]
    income_data = []
    expense_data = []

    for m in months:
        row = db.execute("""
            SELECT 
                COALESCE(SUM(CASE WHEN type = 'income' THEN amount ELSE 0 END), 0) AS inc,
                COALESCE(SUM(CASE WHEN type = 'expense' THEN amount ELSE 0 END), 0) AS exp
            FROM transactions
            WHERE user_id = ? AND strftime('%Y-%m', date) = ?
        """, (user_id, m['key'])).fetchone()
        income_data.append(row['inc'])
        expense_data.append(row['exp'])

    return jsonify({
        'labels': labels,
        'income': income_data,
        'expense': expense_data
    })

@app.route('/api/charts/expense_categories')
@login_required
def api_chart_expense_categories():
    user_id = session['user_id']
    db = get_db()
    month = request.args.get('month', date.today().strftime('%Y-%m'))

    rows = db.execute("""
        SELECT category, SUM(amount) AS total
        FROM transactions
        WHERE user_id = ? AND type = 'expense' AND strftime('%Y-%m', date) = ?
        GROUP BY category
        ORDER BY total DESC
    """, (user_id, month)).fetchall()

    labels = [r['category'] for r in rows]
    data = [round(r['total'], 2) for r in rows]

    return jsonify({
        'labels': labels,
        'data': data
    })

@app.route('/api/charts/monthly_spending_trends')
@login_required
def api_chart_monthly_trends():
    user_id = session['user_id']
    db = get_db()
    today = date.today()
    month_str = request.args.get('month', today.strftime('%Y-%m'))

    rows = db.execute("""
        SELECT date, SUM(amount) AS daily_total
        FROM transactions
        WHERE user_id = ? AND type = 'expense' AND strftime('%Y-%m', date) = ?
        GROUP BY date
        ORDER BY date ASC
    """, (user_id, month_str)).fetchall()

    labels = [r['date'] for r in rows]
    data = [round(r['daily_total'], 2) for r in rows]

    return jsonify({
        'labels': labels,
        'data': data
    })
@app.route('/categories')
@login_required
def categories():
    db = get_db()
    custom = db.execute("SELECT * FROM categories WHERE user_id = ? ORDER BY name", (session['user_id'],)).fetchall()
    return render_template('categories.html',
        custom_income=[c for c in custom if c['type'] == 'income'],
        custom_expense=[c for c in custom if c['type'] == 'expense'],
        default_income=Config.INCOME_CATEGORIES,
        default_expense=Config.EXPENSE_CATEGORIES
    )

@app.route('/categories/add', methods=['POST'])
@login_required
def add_category():
    name = request.form.get('name', '').strip()
    cat_type = request.form.get('type', '').strip()

    if not name or cat_type not in ('income', 'expense'):
        flash('Please enter a category name and choose income or expense.', 'danger')
        return redirect(url_for('categories'))

    if len(name) > 40:
        flash('Category name must be 40 characters or fewer.', 'danger')
        return redirect(url_for('categories'))

    defaults = Config.INCOME_CATEGORIES if cat_type == 'income' else Config.EXPENSE_CATEGORIES
    if name.lower() in [d.lower() for d in defaults]:
        flash(f'"{name}" already exists as a built-in {cat_type} category.', 'warning')
        return redirect(url_for('categories'))

    db = get_db()
    exists = db.execute("SELECT id FROM categories WHERE user_id = ? AND type = ? AND LOWER(name) = LOWER(?)",
                        (session['user_id'], cat_type, name)).fetchone()
    if exists:
        flash(f'You already added "{name}".', 'warning')
        return redirect(url_for('categories'))

    db.execute("INSERT INTO categories (user_id, name, type) VALUES (?, ?, ?)", (session['user_id'], name, cat_type))
    db.commit()
    flash(f'Category "{name}" added. You can now pick it when adding {cat_type} records.', 'success')
    return redirect(url_for('categories'))

@app.route('/categories/delete/<int:id>', methods=['POST'])
@login_required
def delete_category(id):
    db = get_db()
    result = db.execute("DELETE FROM categories WHERE id = ? AND user_id = ?", (id, session['user_id']))
    db.commit()
    if result.rowcount > 0:
        flash('Category removed. Existing records that use it are kept.', 'info')
    else:
        flash('Category not found.', 'danger')
    return redirect(url_for('categories'))
@app.route('/notifications')
@login_required
def notifications():
    db = get_db()
    items = db.execute("SELECT * FROM notifications WHERE user_id = ? ORDER BY created_at DESC, id DESC LIMIT 100",
                       (session['user_id'],)).fetchall()
    return render_template('notifications.html', items=items)

@app.route('/notifications/read_all', methods=['POST'])
@login_required
def notifications_read_all():
    db = get_db()
    db.execute("UPDATE notifications SET is_read = 1 WHERE user_id = ?", (session['user_id'],))
    db.commit()
    return redirect(url_for('notifications'))

@app.route('/notifications/delete/<int:id>', methods=['POST'])
@login_required
def delete_notification(id):
    db = get_db()
    db.execute("DELETE FROM notifications WHERE id = ? AND user_id = ?", (id, session['user_id']))
    db.commit()
    return redirect(url_for('notifications'))

@app.route('/notifications/clear', methods=['POST'])
@login_required
def clear_notifications():
    db = get_db()
    db.execute("DELETE FROM notifications WHERE user_id = ?", (session['user_id'],))
    db.commit()
    flash('All notifications cleared.', 'info')
    return redirect(url_for('notifications')) 
@app.route('/recurring')
@login_required
def recurring():
    db = get_db()
    items = db.execute("""
        SELECT r.*, a.name AS account_name
        FROM recurring_payments r
        LEFT JOIN accounts a ON r.account_id = a.id
        WHERE r.user_id = ?
        ORDER BY r.is_active DESC, r.next_due_date ASC
    """, (session['user_id'],)).fetchall()
    return render_template('recurring.html', items=items)

@app.route('/recurring/add', methods=['POST'])
@login_required
def add_recurring():
    user_id = session['user_id']
    rtype = request.form.get('type', '').strip()
    title = request.form.get('title', '').strip()
    amount = request.form.get('amount', type=float)
    category = request.form.get('category', '').strip()
    frequency = request.form.get('frequency', '').strip()
    start = request.form.get('start_date', '').strip()
    description = request.form.get('description', '').strip()
    raw_account_id = request.form.get('account_id')

    if (rtype not in ('income', 'expense') or not title or not amount or amount <= 0 or not category
            or frequency not in ('daily', 'weekly', 'monthly', 'yearly') or not is_valid_date(start)):
        flash('Please fill in type, title, a positive amount, category, frequency and a valid start date.', 'danger')
        return redirect(url_for('recurring'))

    db = get_db()
    account_id = resolve_user_account_id(db, user_id, raw_account_id)
    db.execute("""
        INSERT INTO recurring_payments (user_id, type, title, amount, category, frequency, next_due_date, description, account_id)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (user_id, rtype, title, amount, category, frequency, start, description, account_id))
    db.commit()
    log_activity(db, user_id, 'Added recurring payment', f'{title} - ₹{amount:.2f} ({frequency})')
    flash(f'Recurring {rtype} "{title}" saved. It will be added automatically on each due date.', 'success')
    process_recurring(db, user_id)
    return redirect(url_for('recurring'))

@app.route('/recurring/toggle/<int:id>', methods=['POST'])
@login_required
def toggle_recurring(id):
    db = get_db()
    db.execute("UPDATE recurring_payments SET is_active = 1 - is_active WHERE id = ? AND user_id = ?", (id, session['user_id']))
    db.commit()
    return redirect(url_for('recurring'))

@app.route('/recurring/delete/<int:id>', methods=['POST'])
@login_required
def delete_recurring(id):
    db = get_db()
    result = db.execute("DELETE FROM recurring_payments WHERE id = ? AND user_id = ?", (id, session['user_id']))
    db.commit()
    if result.rowcount > 0:
        flash('Recurring payment removed. Transactions already created are kept.', 'info')
    else:
        flash('Recurring payment not found.', 'danger')
    return redirect(url_for('recurring'))
@app.route('/activity')
@login_required
def activity():
    db = get_db()
    items = db.execute("SELECT * FROM activity_log WHERE user_id = ? ORDER BY created_at DESC, id DESC LIMIT 200",
                       (session['user_id'],)).fetchall()
    return render_template('activity.html', items=items)

@app.route('/activity/clear', methods=['POST'])
@login_required
def clear_activity():
    db = get_db()
    db.execute("DELETE FROM activity_log WHERE user_id = ?", (session['user_id'],))
    db.commit()
    flash('Activity history cleared.', 'info')
    return redirect(url_for('activity'))  
# ==========================================
# PROFILE MANAGEMENT
# ==========================================

@app.route('/profile')
@login_required
def profile():
    user_id = session['user_id']
    db = get_db()
    user = db.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()

    stats = db.execute("""
        SELECT 
            COUNT(id) AS total_transactions,
            COALESCE(SUM(CASE WHEN type = 'income' THEN amount ELSE 0 END), 0) AS total_income,
            COALESCE(SUM(CASE WHEN type = 'expense' THEN amount ELSE 0 END), 0) AS total_expenses
        FROM transactions
        WHERE user_id = ?
    """, (user_id,)).fetchone()

    total_income = stats['total_income']
    total_expenses = stats['total_expenses']
    net_worth = get_total_liquidity(db, user_id)
    health = compute_financial_health_score(db, user_id)
    account_count = db.execute("SELECT COUNT(*) AS n FROM accounts WHERE user_id = ?", (user_id,)).fetchone()['n']
    goals_count = db.execute("SELECT COUNT(*) AS n FROM savings_goals WHERE user_id = ?", (user_id,)).fetchone()['n']
    transfers_count = db.execute("SELECT COUNT(*) AS n FROM account_transfers WHERE user_id = ?", (user_id,)).fetchone()['n']

    return render_template('profile.html',
        user=user,
        total_transactions=stats['total_transactions'],
        total_income=total_income,
        total_expenses=total_expenses,
        net_worth=net_worth,
        health=health,
        account_count=account_count,
        goals_count=goals_count,
        transfers_count=transfers_count
    )

@app.route('/profile/update', methods=['POST'])
@login_required
def update_profile():
    user_id = session['user_id']
    full_name = request.form.get('full_name', '').strip()
    currency = request.form.get('currency', '₹').strip()
    raw_theme = request.form.get('theme')

    if not full_name:
        flash('Full name cannot be empty.', 'danger')
        return redirect(url_for('profile'))

    db = get_db()
    if raw_theme is not None:
        theme = normalize_theme(raw_theme)
        db.execute("UPDATE users SET full_name = ?, currency = ?, theme = ? WHERE id = ?", (full_name, currency, theme, user_id))
        session['theme'] = theme
    else:
        db.execute("UPDATE users SET full_name = ?, currency = ? WHERE id = ?", (full_name, currency, user_id))
    db.commit()

    session['full_name'] = full_name
    flash('Profile details updated successfully.', 'success')
    return redirect(url_for('profile'))

@app.route('/profile/change_password', methods=['POST'])
@login_required
def change_password():
    user_id = session['user_id']
    current_password = request.form.get('current_password', '')
    new_password = request.form.get('new_password', '')
    confirm_password = request.form.get('confirm_password', '')

    if not current_password or not new_password or not confirm_password:
        flash('All password fields are required.', 'danger')
        return redirect(url_for('profile'))

    if len(new_password) < 6:
        flash('New password must be at least 6 characters long.', 'danger')
        return redirect(url_for('profile'))

    if new_password != confirm_password:
        flash('New passwords do not match.', 'danger')
        return redirect(url_for('profile'))

    db = get_db()
    user = db.execute("SELECT password_hash FROM users WHERE id = ?", (user_id,)).fetchone()

    if not user or not check_password_hash(user['password_hash'], current_password):
        flash('Incorrect current password.', 'danger')
        return redirect(url_for('profile'))

    new_hash = generate_password_hash(new_password)
    db.execute("UPDATE users SET password_hash = ? WHERE id = ?", (new_hash, user_id))
    db.commit()

    flash('Password successfully changed!', 'success')
    return redirect(url_for('profile'))

# ==========================================
# FEATURE 1: WEEKLY / MONTHLY / YEARLY COMPARISON
# ==========================================

@app.route('/comparison')
@login_required
def comparison():
    user_id = session['user_id']
    db = get_db()
    mode = request.args.get('mode', 'monthly').strip().lower()
    if mode not in ('weekly', 'monthly', 'yearly'):
        mode = 'monthly'

    period_a = (request.args.get('period_a') or request.args.get('month_a') or '').strip() or None
    period_b = (request.args.get('period_b') or request.args.get('month_b') or '').strip() or None
    data = compute_period_comparison(db, user_id, mode=mode, period_a=period_a, period_b=period_b)
    years = list(range(date.today().year + 1, 2019, -1))

    return render_template('comparison.html', comp=data, available_years=years)


@app.route('/api/charts/period_comparison')
@app.route('/api/charts/monthly_comparison')
@login_required
def api_chart_monthly_comparison():
    user_id = session['user_id']
    db = get_db()
    mode = request.args.get('mode', 'monthly').strip().lower()
    if mode not in ('weekly', 'monthly', 'yearly'):
        mode = 'monthly'

    period_a = (request.args.get('period_a') or request.args.get('month_a') or '').strip() or None
    period_b = (request.args.get('period_b') or request.args.get('month_b') or '').strip() or None
    data = compute_period_comparison(db, user_id, mode=mode, period_a=period_a, period_b=period_b)

    return jsonify({
        'mode': data['mode'],
        'label_a': data['label_a'],
        'label_b': data['label_b'],
        'categories': [c['category'] for c in data['categories']],
        'amounts_a': [c['amount_a'] for c in data['categories']],
        'amounts_b': [c['amount_b'] for c in data['categories']],
        'summary_labels': ['Income', 'Expenses', 'Net Savings'],
        'summary_a': [data['stats_a']['income'], data['stats_a']['expense'], data['stats_a']['savings']],
        'summary_b': [data['stats_b']['income'], data['stats_b']['expense'], data['stats_b']['savings']],
    })


# ==========================================
# FEATURE 2: MULTIPLE WALLET / ACCOUNT MANAGEMENT
# ==========================================

@app.route('/accounts')
@login_required
def accounts():
    user_id = session['user_id']
    db = get_db()
    account_list = get_user_accounts_with_balances(db, user_id)
    total_liquidity = get_total_liquidity(db, user_id)

    transfers = db.execute("""
        SELECT t.*, fa.name AS from_name, ta.name AS to_name
        FROM account_transfers t
        JOIN accounts fa ON t.from_account_id = fa.id
        JOIN accounts ta ON t.to_account_id = ta.id
        WHERE t.user_id = ?
        ORDER BY t.date DESC, t.id DESC
        LIMIT 50
    """, (user_id,)).fetchall()

    return render_template('accounts.html',
        accounts=account_list,
        transfers=transfers,
        total_liquidity=total_liquidity
    )


@app.route('/accounts/add', methods=['POST'])
@login_required
def add_account():
    user_id = session['user_id']
    name = request.form.get('name', '').strip()
    account_type = request.form.get('account_type', '').strip()
    initial_balance = request.form.get('initial_balance', 0.0, type=float)
    institution = request.form.get('institution', '').strip()
    bank_code = request.form.get('bank_code', '').strip().lower()
    account_last4 = ''.join(ch for ch in request.form.get('account_last4', '').strip() if ch.isdigit())[:4]

    if not name or account_type not in Config.ACCOUNT_TYPES or initial_balance is None or initial_balance < 0:
        flash('Please provide a valid account name, type, and non-negative opening balance.', 'danger')
        return redirect(url_for('accounts'))

    if not bank_code:
        bank_code = infer_bank_code(name, institution, account_type)
    if not institution:
        institution = get_bank_brand(bank_code, name, '', account_type)['name']

    db = get_db()
    exists = db.execute(
        "SELECT id FROM accounts WHERE user_id = ? AND LOWER(name) = LOWER(?)",
        (user_id, name)
    ).fetchone()
    if exists:
        flash(f'Account "{name}" already exists.', 'warning')
        return redirect(url_for('accounts'))

    db.execute("""
        INSERT INTO accounts (user_id, name, account_type, initial_balance, institution, bank_code, account_last4)
        VALUES (?, ?, ?, ?, ?, ?, ?)
    """, (user_id, name, account_type, round(initial_balance, 2), institution, bank_code, account_last4))
    db.commit()
    log_activity(db, user_id, 'Added account', f'{name} ({institution})')
    flash(f'Account "{name}" created successfully!', 'success')
    return redirect(url_for('accounts'))


@app.route('/accounts/edit/<int:id>', methods=['POST'])
@login_required
def edit_account(id):
    user_id = session['user_id']
    name = request.form.get('name', '').strip()
    account_type = request.form.get('account_type', '').strip()
    initial_balance = request.form.get('initial_balance', 0.0, type=float)
    institution = request.form.get('institution', '').strip()
    bank_code = request.form.get('bank_code', '').strip().lower()
    account_last4 = ''.join(ch for ch in request.form.get('account_last4', '').strip() if ch.isdigit())[:4]

    if not name or account_type not in Config.ACCOUNT_TYPES or initial_balance is None or initial_balance < 0:
        flash('Please provide valid account details.', 'danger')
        return redirect(url_for('accounts'))

    if not bank_code:
        bank_code = infer_bank_code(name, institution, account_type)
    if not institution:
        institution = get_bank_brand(bank_code, name, '', account_type)['name']

    db = get_db()
    dup = db.execute(
        "SELECT id FROM accounts WHERE user_id = ? AND LOWER(name) = LOWER(?) AND id != ?",
        (user_id, name, id)
    ).fetchone()
    if dup:
        flash(f'Another account named "{name}" already exists.', 'warning')
        return redirect(url_for('accounts'))

    result = db.execute("""
        UPDATE accounts
        SET name = ?, account_type = ?, initial_balance = ?, institution = ?, bank_code = ?, account_last4 = ?
        WHERE id = ? AND user_id = ?
    """, (name, account_type, round(initial_balance, 2), institution, bank_code, account_last4, id, user_id))
    db.commit()

    if result.rowcount > 0:
        log_activity(db, user_id, 'Updated account', f'{name} ({institution})')
        flash(f'Account "{name}" updated!', 'success')
    else:
        flash('Account not found.', 'danger')
    return redirect(url_for('accounts'))


@app.route('/accounts/delete/<int:id>', methods=['POST'])
@login_required
def delete_account(id):
    user_id = session['user_id']
    db = get_db()
    count = db.execute("SELECT COUNT(*) AS n FROM accounts WHERE user_id = ?", (user_id,)).fetchone()['n']
    if count <= 1:
        flash('You must keep at least one active account.', 'warning')
        return redirect(url_for('accounts'))

    row = db.execute("SELECT name FROM accounts WHERE id = ? AND user_id = ?", (id, user_id)).fetchone()
    result = db.execute("DELETE FROM accounts WHERE id = ? AND user_id = ?", (id, user_id))
    db.commit()

    if result.rowcount > 0:
        log_activity(db, user_id, 'Deleted account', row['name'] if row else f'Account #{id}')
        flash('Account deleted. Existing transactions remain preserved.', 'info')
    else:
        flash('Account not found.', 'danger')
    return redirect(url_for('accounts'))


@app.route('/accounts/transfer', methods=['POST'])
@login_required
def transfer_between_accounts():
    user_id = session['user_id']
    from_id = request.form.get('from_account_id', type=int)
    to_id = request.form.get('to_account_id', type=int)
    amount = request.form.get('amount', type=float)
    t_date = request.form.get('date', '').strip()
    note = request.form.get('note', '').strip()

    if not from_id or not to_id or from_id == to_id or not amount or amount <= 0 or not is_valid_date(t_date):
        flash('Select two different accounts, a positive amount, and a valid date.', 'danger')
        return redirect(url_for('accounts'))

    db = get_db()
    from_acc = db.execute("SELECT id, name FROM accounts WHERE id = ? AND user_id = ?", (from_id, user_id)).fetchone()
    to_acc = db.execute("SELECT id, name FROM accounts WHERE id = ? AND user_id = ?", (to_id, user_id)).fetchone()
    if not from_acc or not to_acc:
        flash('Invalid account selection.', 'danger')
        return redirect(url_for('accounts'))

    db.execute("""
        INSERT INTO account_transfers (user_id, from_account_id, to_account_id, amount, date, note)
        VALUES (?, ?, ?, ?, ?, ?)
    """, (user_id, from_id, to_id, round(amount, 2), t_date, note))
    db.commit()

    u_row = db.execute("SELECT currency FROM users WHERE id = ?", (user_id,)).fetchone()
    cur = u_row['currency'] if u_row else '₹'
    add_notification(
        db,
        user_id,
        f'Money Transferred: {cur}{amount:,.2f} sent from {from_acc["name"]} to {to_acc["name"]}.',
        'info'
    )
    log_activity(db, user_id, 'Account transfer', f'{from_acc["name"]} -> {to_acc["name"]}: {cur}{amount:.2f}')
    flash(f'Transferred {cur}{amount:.2f} from {from_acc["name"]} to {to_acc["name"]} (excluded from income/expense totals).', 'success')
    return redirect(url_for('accounts'))


@app.route('/accounts/transfer/delete/<int:id>', methods=['POST'])
@login_required
def delete_transfer(id):
    user_id = session['user_id']
    db = get_db()
    result = db.execute("DELETE FROM account_transfers WHERE id = ? AND user_id = ?", (id, user_id))
    db.commit()
    if result.rowcount > 0:
        log_activity(db, user_id, 'Deleted transfer', f'Transfer #{id}')
        flash('Transfer record deleted.', 'info')
    else:
        flash('Transfer not found.', 'danger')
    return redirect(url_for('accounts'))


# ==========================================
# FEATURE 3: EXCEL / CSV IMPORT
# ==========================================

def _staging_path(token):
    os.makedirs(Config.IMPORT_STAGING_DIR, exist_ok=True)
    safe = ''.join(ch for ch in str(token) if ch.isalnum() or ch in ('-', '_'))
    return os.path.join(Config.IMPORT_STAGING_DIR, f"{safe}.json")


@app.route('/import')
@login_required
def import_transactions():
    user_id = session['user_id']
    db = get_db()
    history = db.execute("""
        SELECT * FROM import_history
        WHERE user_id = ?
        ORDER BY created_at DESC, id DESC
        LIMIT 20
    """, (user_id,)).fetchall()

    preview = None
    token = session.get('import_token')
    if token:
        spath = _staging_path(token)
        if os.path.exists(spath):
            with open(spath, 'r', encoding='utf-8') as f:
                preview = json.load(f)
        else:
            session.pop('import_token', None)

    return render_template('import.html', history=history, preview=preview)


@app.route('/import/sample')
@login_required
def download_import_sample():
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(['type', 'title', 'amount', 'category', 'date', 'account', 'description'])
    today_str = date.today().isoformat()
    writer.writerow(['expense', 'Grocery Store', '1250.00', 'Food', today_str, 'UPI Wallet', 'Weekly groceries'])
    writer.writerow(['income', 'Client Invoice', '15000.00', 'Freelancing', today_str, 'Main Bank Account', 'UI design milestone'])
    return Response(
        output.getvalue(),
        mimetype='text/csv',
        headers={'Content-disposition': 'attachment; filename=sample_transactions_import.csv'}
    )


@app.route('/import/preview', methods=['POST'])
@login_required
def preview_import():
    user_id = session['user_id']
    uploaded = request.files.get('file')
    raw_account_id = request.form.get('default_account_id')

    if not uploaded or not uploaded.filename:
        flash('Please choose a .csv or .xlsx file to upload.', 'danger')
        return redirect(url_for('import_transactions'))

    db = get_db()
    fallback_acc_id = resolve_user_account_id(db, user_id, raw_account_id)

    try:
        file_bytes = uploaded.read()
        parsed = parse_import_file(file_bytes, uploaded.filename, db, user_id, fallback_acc_id)
    except Exception as exc:
        flash(f'Could not parse file: {exc}', 'danger')
        return redirect(url_for('import_transactions'))

    if parsed['total_rows'] == 0:
        flash('The uploaded file contained no data rows.', 'warning')
        return redirect(url_for('import_transactions'))

    old_token = session.pop('import_token', None)
    if old_token and os.path.exists(_staging_path(old_token)):
        os.remove(_staging_path(old_token))

    token = uuid.uuid4().hex
    with open(_staging_path(token), 'w', encoding='utf-8') as f:
        json.dump(parsed, f)
    session['import_token'] = token

    flash(
        f'Preview ready: {parsed["valid_count"]} valid, {parsed["duplicate_count"]} duplicate(s), '
        f'{parsed["error_count"]} invalid row(s).',
        'info'
    )
    return redirect(url_for('import_transactions'))


@app.route('/import/confirm', methods=['POST'])
@login_required
def confirm_import():
    user_id = session['user_id']
    token = session.get('import_token')
    if not token or not os.path.exists(_staging_path(token)):
        flash('No staged import found. Please upload a file first.', 'warning')
        return redirect(url_for('import_transactions'))

    with open(_staging_path(token), 'r', encoding='utf-8') as f:
        parsed = json.load(f)

    db = get_db()
    include_duplicates = request.form.get('include_duplicates') == '1'
    imported = 0
    for row in parsed['rows']:
        if row['status'] == 'valid' or (include_duplicates and row['status'] == 'duplicate'):
            acc_id = resolve_user_account_id(db, user_id, row.get('account_id'))
            db.execute("""
                INSERT INTO transactions (user_id, type, title, amount, category, date, description, account_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                user_id, row['type'], row['title'], row['amount'],
                row['category'], row['date'], row.get('description', ''), acc_id
            ))
            imported += 1

    db.execute("""
        INSERT INTO import_history (user_id, filename, file_type, total_rows, imported_count, duplicate_count, error_count)
        VALUES (?, ?, ?, ?, ?, ?, ?)
    """, (
        user_id, parsed['filename'], parsed['file_type'],
        parsed['total_rows'], imported, parsed['duplicate_count'], parsed['error_count']
    ))
    db.commit()

    os.remove(_staging_path(token))
    session.pop('import_token', None)

    log_activity(db, user_id, 'Imported transactions', f'{imported} record(s) from {parsed["filename"]}')
    add_notification(db, user_id, f'Imported {imported} transaction(s) from "{parsed["filename"]}".', 'success')
    flash(f'Successfully imported {imported} record(s) into SQLite!', 'success')
    return redirect(url_for('import_transactions'))


@app.route('/import/cancel', methods=['POST'])
@login_required
def cancel_import():
    token = session.pop('import_token', None)
    if token and os.path.exists(_staging_path(token)):
        os.remove(_staging_path(token))
    flash('Import preview discarded.', 'info')
    return redirect(url_for('import_transactions'))


# ==========================================
# FEATURE 4: FINANCIAL CALENDAR
# ==========================================

@app.route('/calendar')
@login_required
def financial_calendar():
    user_id = session['user_id']
    db = get_db()
    curr_m = date.today().strftime('%Y-%m')

    month_summary = db.execute("""
        SELECT
            COALESCE(SUM(CASE WHEN type = 'income' THEN amount ELSE 0 END), 0) AS inc,
            COALESCE(SUM(CASE WHEN type = 'expense' THEN amount ELSE 0 END), 0) AS exp
        FROM transactions
        WHERE user_id = ? AND strftime('%Y-%m', date) = ?
    """, (user_id, curr_m)).fetchone()

    upcoming_due = db.execute("""
        SELECT r.*, a.name AS account_name
        FROM recurring_payments r
        LEFT JOIN accounts a ON r.account_id = a.id
        WHERE r.user_id = ? AND r.is_active = 1
        ORDER BY r.next_due_date ASC
        LIMIT 8
    """, (user_id,)).fetchall()

    return render_template('calendar.html',
        month_income=month_summary['inc'],
        month_expense=month_summary['exp'],
        upcoming_due=upcoming_due
    )


@app.route('/api/calendar/events')
@login_required
def api_calendar_events():
    user_id = session['user_id']
    db = get_db()
    today = date.today()
    default_start = today.replace(day=1).isoformat()
    default_end = add_months(today.replace(day=1), 1).isoformat()
    start_str = (request.args.get('start') or default_start)[:10]
    end_str = (request.args.get('end') or default_end)[:10]
    return jsonify(build_calendar_events(db, user_id, start_str, end_str))


# ==========================================
# FEATURE 5: EXPENSE PREDICTION & INSIGHTS
# ==========================================

@app.route('/predictions')
@login_required
def predictions():
    user_id = session['user_id']
    db = get_db()
    data = compute_predictions_and_insights(db, user_id, persist_insights=True)
    return render_template('predictions.html', pred=data)


@app.route('/api/charts/expense_prediction')
@login_required
def api_chart_expense_prediction():
    user_id = session['user_id']
    db = get_db()
    data = compute_predictions_and_insights(db, user_id, persist_insights=False)
    labels = [m['label'] for m in data['monthly_series']] + [data['next_month_label'] + ' (Pred)']
    actual_expenses = [m['expense'] for m in data['monthly_series']] + [None]
    predicted_series = [None] * (len(data['monthly_series']) - 1) + [
        data['monthly_series'][-1]['expense'],
        data['predicted_next_expense']
    ]
    return jsonify({
        'labels': labels,
        'actual': actual_expenses,
        'predicted': predicted_series,
    })


# ==========================================
# FEATURE 6: AI FINANCIAL ASSISTANT
# ==========================================

@app.route('/assistant')
@login_required
def assistant():
    user_id = session['user_id']
    db = get_db()
    pred = compute_predictions_and_insights(db, user_id, persist_insights=False)
    accounts = get_user_accounts_with_balances(db, user_id)
    has_external_ai = bool(os.environ.get('GEMINI_API_KEY', '').strip())
    return render_template('assistant.html',
        pred=pred,
        accounts=accounts,
        has_external_ai=has_external_ai
    )


@app.route('/api/assistant/ask', methods=['POST'])
@login_required
def api_assistant_ask():
    user_id = session['user_id']
    db = get_db()
    user = db.execute("SELECT currency FROM users WHERE id = ?", (user_id,)).fetchone()
    currency = user['currency'] if user else '₹'

    payload = request.get_json(silent=True) or {}
    question = payload.get('question') or request.form.get('question', '')
    result = answer_financial_question(db, user_id, currency, question)
    return jsonify(result)


@app.route('/api/notifications/mark-read', methods=['POST'])
@login_required
def api_notifications_mark_read():
    db = get_db()
    payload = request.get_json(silent=True) or {}
    nid = payload.get('id')
    if nid:
        db.execute("UPDATE notifications SET is_read = 1 WHERE id = ? AND user_id = ?", (nid, session['user_id']))
    else:
        db.execute("UPDATE notifications SET is_read = 1 WHERE user_id = ?", (session['user_id'],))
    db.commit()
    unread = db.execute(
        "SELECT COUNT(*) AS n FROM notifications WHERE user_id = ? AND is_read = 0",
        (session['user_id'],)
    ).fetchone()['n']
    return jsonify({'ok': True, 'unread': unread})


@app.route('/api/theme', methods=['POST'])
def api_set_theme():
    payload = request.get_json(silent=True) or {}
    raw_theme = payload.get('theme') or request.form.get('theme')
    if not raw_theme or str(raw_theme).strip() not in VALID_THEME_IDS:
        return jsonify({'ok': False, 'error': 'Invalid theme selection'}), 400
    theme = str(raw_theme).strip()
    session['theme'] = theme
    if 'user_id' in session:
        db = get_db()
        db.execute("UPDATE users SET theme = ? WHERE id = ?", (theme, session['user_id']))
        db.commit()
    theme_meta = next((t for t in Config.THEMES if t['id'] == theme), None)
    return jsonify({'ok': True, 'theme': theme, 'meta': theme_meta})


# ==========================================
# EXECUTIVE PDF REPORT & PERSONAL BACKUP
# ==========================================

@app.route('/reports/pdf')
@login_required
def export_executive_report_pdf():
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer

    user_id = session['user_id']
    db = get_db()
    today = date.today()
    curr_m = today.strftime('%Y-%m')
    user = db.execute("SELECT full_name, username, email FROM users WHERE id = ?", (user_id,)).fetchone()
    accounts = get_user_accounts_with_balances(db, user_id)
    health = compute_financial_health_score(db, user_id)
    pred = compute_predictions_and_insights(db, user_id, persist_insights=False)
    comp = compute_monthly_comparison(db, user_id, shift_month(curr_m, -1), curr_m)

    styles = getSampleStyleSheet()
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=14*mm, rightMargin=14*mm,
                            topMargin=14*mm, bottomMargin=14*mm, title="Executive Financial Statement")

    elements = [
        Paragraph("Daily Expense Tracker Pro - Executive Financial Statement", styles['Title']),
        Paragraph(f"Account Holder: {user['full_name']} ({user['email']}) &nbsp;&nbsp;|&nbsp;&nbsp; Date: {today.isoformat()}", styles['Normal']),
        Spacer(1, 4*mm),
        Paragraph(f"<b>Financial Health Score:</b> {health['score']}/100 (Grade {health['grade']} - {health['label']})", styles['Normal']),
        Paragraph(f"<b>Total Liquidity:</b> Rs. {pred['current_liquidity']:,.2f} &nbsp;&nbsp;|&nbsp;&nbsp; "
                  f"<b>Predicted Next Month Expense:</b> Rs. {pred['predicted_next_expense']:,.2f}", styles['Normal']),
        Spacer(1, 5*mm),
        Paragraph("<b>1. Bank & Wallet Balances</b>", styles['Heading3']),
    ]

    acc_data = [['Account Name', 'Bank / Provider', 'Type', 'Last 4', 'Balance (Rs.)']]
    for a in accounts:
        acc_data.append([
            a['name'], a['institution'], a['account_type'],
            a['account_last4'] or '-', f"{a['balance']:,.2f}"
        ])
    t1 = Table(acc_data, repeatRows=1, colWidths=[42*mm, 45*mm, 28*mm, 18*mm, 38*mm])
    t1.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#0d1b2e')),
        ('TEXTCOLOR', (0, 0), (-1, 0), colors.HexColor('#facc15')),
        ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
        ('FONTSIZE', (0, 0), (-1, -1), 8.5),
        ('ALIGN', (4, 0), (4, -1), 'RIGHT'),
        ('GRID', (0, 0), (-1, -1), 0.3, colors.HexColor('#cbd5e1')),
        ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#f8fafc')]),
    ]))
    elements.extend([t1, Spacer(1, 5*mm), Paragraph(f"<b>2. Monthly Comparison ({comp['label_a']} vs {comp['label_b']})</b>", styles['Heading3'])])

    comp_data = [['Category', comp['label_a'], comp['label_b'], 'Change %']]
    for c in comp['categories'][:10]:
        comp_data.append([c['category'], f"{c['amount_a']:,.2f}", f"{c['amount_b']:,.2f}", f"{c['pct_change']:+.1f}%"])
    if len(comp_data) == 1:
        comp_data.append(['No expenses recorded', '0.00', '0.00', '0.0%'])
    t2 = Table(comp_data, repeatRows=1, colWidths=[58*mm, 38*mm, 38*mm, 37*mm])
    t2.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#0d1b2e')),
        ('TEXTCOLOR', (0, 0), (-1, 0), colors.HexColor('#facc15')),
        ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
        ('FONTSIZE', (0, 0), (-1, -1), 8.5),
        ('ALIGN', (1, 0), (-1, -1), 'RIGHT'),
        ('GRID', (0, 0), (-1, -1), 0.3, colors.HexColor('#cbd5e1')),
        ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#f8fafc')]),
    ]))
    elements.extend([t2, Spacer(1, 5*mm), Paragraph("<b>3. Smart Insights & Recommendations</b>", styles['Heading3'])])
    for ins in pred['insights']:
        elements.append(Paragraph(f"&bull; <b>{ins['title']}:</b> {ins['message']}", styles['Normal']))

    doc.build(elements)
    return Response(
        buf.getvalue(),
        mimetype='application/pdf',
        headers={'Content-disposition': f'attachment; filename=executive_statement_{today.isoformat()}.pdf'}
    )


@app.route('/profile/export-backup')
@login_required
def export_personal_backup():
    user_id = session['user_id']
    db = get_db()
    user = dict(db.execute(
        "SELECT id, username, email, full_name, currency, role, created_at FROM users WHERE id = ?",
        (user_id,)
    ).fetchone())
    payload = {
        'exported_at': datetime.now().isoformat(),
        'user': user,
        'accounts': [dict(r) for r in db.execute("SELECT * FROM accounts WHERE user_id = ?", (user_id,)).fetchall()],
        'transactions': [dict(r) for r in db.execute("SELECT * FROM transactions WHERE user_id = ? ORDER BY date DESC", (user_id,)).fetchall()],
        'transfers': [dict(r) for r in db.execute("SELECT * FROM account_transfers WHERE user_id = ?", (user_id,)).fetchall()],
        'budgets': [dict(r) for r in db.execute("SELECT * FROM budgets WHERE user_id = ?", (user_id,)).fetchall()],
        'savings_goals': [dict(r) for r in db.execute("SELECT * FROM savings_goals WHERE user_id = ?", (user_id,)).fetchall()],
        'recurring_payments': [dict(r) for r in db.execute("SELECT * FROM recurring_payments WHERE user_id = ?", (user_id,)).fetchall()],
    }
    return Response(
        json.dumps(payload, indent=2, default=str),
        mimetype='application/json',
        headers={'Content-disposition': f'attachment; filename=finance_backup_{user["username"]}_{date.today().isoformat()}.json'}
    )


# ==========================================
# ADMIN CONTROL CENTER (RBAC)
# ==========================================

@app.route('/admin')
@admin_required
def admin_panel():
    db = get_db()
    search_q = request.args.get('q', '').strip()
    data = get_admin_dashboard_data(db, search_q=search_q)
    return render_template('admin.html', admin=data, search_q=search_q)


@app.route('/admin/users/<int:id>/toggle-role', methods=['POST'])
@admin_required
def admin_toggle_role(id):
    if id == session['user_id']:
        flash('You cannot change your own administrator role.', 'warning')
        return redirect(url_for('admin_panel'))
    db = get_db()
    user = db.execute("SELECT username, role FROM users WHERE id = ?", (id,)).fetchone()
    if not user:
        flash('User not found.', 'danger')
        return redirect(url_for('admin_panel'))
    new_role = 'user' if user['role'] == 'admin' else 'admin'
    db.execute("UPDATE users SET role = ? WHERE id = ?", (new_role, id))
    db.commit()
    log_activity(db, session['user_id'], 'Admin changed user role', f'{user["username"]} -> {new_role}')
    flash(f'Updated "{user["username"]}" role to {new_role.upper()}.', 'success')
    return redirect(url_for('admin_panel'))


@app.route('/admin/users/<int:id>/toggle-status', methods=['POST'])
@admin_required
def admin_toggle_status(id):
    if id == session['user_id']:
        flash('You cannot suspend your own active admin account.', 'warning')
        return redirect(url_for('admin_panel'))
    db = get_db()
    user = db.execute("SELECT username, is_active FROM users WHERE id = ?", (id,)).fetchone()
    if not user:
        flash('User not found.', 'danger')
        return redirect(url_for('admin_panel'))
    new_status = 0 if user['is_active'] else 1
    db.execute("UPDATE users SET is_active = ? WHERE id = ?", (new_status, id))
    db.commit()
    state_lbl = 'Activated' if new_status else 'Suspended'
    log_activity(db, session['user_id'], f'Admin {state_lbl.lower()} user', user['username'])
    flash(f'User "{user["username"]}" {state_lbl.lower()}.', 'info')
    return redirect(url_for('admin_panel'))


@app.route('/admin/users/<int:id>/reset-password', methods=['POST'])
@admin_required
def admin_reset_password(id):
    new_pw = request.form.get('new_password', '')
    if len(new_pw) < 6:
        flash('Reset password must be at least 6 characters.', 'danger')
        return redirect(url_for('admin_panel'))
    db = get_db()
    user = db.execute("SELECT username FROM users WHERE id = ?", (id,)).fetchone()
    if not user:
        flash('User not found.', 'danger')
        return redirect(url_for('admin_panel'))
    db.execute("UPDATE users SET password_hash = ? WHERE id = ?", (generate_password_hash(new_pw), id))
    db.commit()
    log_activity(db, session['user_id'], 'Admin reset password', user['username'])
    flash(f'Password reset for "{user["username"]}".', 'success')
    return redirect(url_for('admin_panel'))


@app.route('/admin/users/<int:id>/delete', methods=['POST'])
@admin_required
def admin_delete_user(id):
    if id == session['user_id']:
        flash('You cannot delete your own logged-in admin account.', 'warning')
        return redirect(url_for('admin_panel'))
    db = get_db()
    user = db.execute("SELECT username FROM users WHERE id = ?", (id,)).fetchone()
    if not user:
        flash('User not found.', 'danger')
        return redirect(url_for('admin_panel'))
    db.execute("DELETE FROM users WHERE id = ?", (id,))
    db.commit()
    log_activity(db, session['user_id'], 'Admin deleted user', user['username'])
    flash(f'User "{user["username"]}" and all associated records removed.', 'info')
    return redirect(url_for('admin_panel'))


@app.route('/admin/broadcast', methods=['POST'])
@admin_required
def admin_broadcast():
    message = request.form.get('message', '').strip()
    level = request.form.get('level', 'info').strip()
    if level not in ('info', 'warning', 'danger', 'success'):
        level = 'info'
    if not message:
        flash('Broadcast message cannot be empty.', 'danger')
        return redirect(url_for('admin_panel'))
    db = get_db()
    users = db.execute("SELECT id FROM users WHERE is_active = 1").fetchall()
    db.executemany(
        "INSERT INTO notifications (user_id, message, level) VALUES (?, ?, ?)",
        [(u['id'], f'[Admin Notice] {message}', level) for u in users]
    )
    db.commit()
    log_activity(db, session['user_id'], 'Admin broadcast', f'Sent to {len(users)} users: {message[:80]}')
    flash(f'Announcement delivered to {len(users)} active user(s).', 'success')
    return redirect(url_for('admin_panel'))


if __name__ == '__main__':
    app.run(debug=True, port=5000)
