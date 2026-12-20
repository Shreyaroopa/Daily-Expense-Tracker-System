import os
import sqlite3
import sys
from werkzeug.security import generate_password_hash

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))
from config import Config

DEFAULT_USER_ACCOUNTS = [
    ('Main Bank Account', 'Bank Account', 0.0, 'HDFC Bank', 'hdfc', '1042'),
    ('Cash Wallet', 'Cash', 0.0, 'Physical Cash', 'cash', ''),
    ('UPI Wallet', 'UPI', 0.0, 'Google Pay (GPay)', 'gpay', '8821'),
]


def infer_bank_code(name='', institution='', account_type=''):
    text = f"{name} {institution}".lower()
    for code, keywords in (
        ('hdfc', ('hdfc',)),
        ('sbi', ('sbi', 'state bank')),
        ('icici', ('icici',)),
        ('axis', ('axis',)),
        ('kotak', ('kotak',)),
        ('pnb', ('pnb', 'punjab national')),
        ('bob', ('baroda', 'bob')),
        ('canara', ('canara',)),
        ('gpay', ('gpay', 'google pay')),
        ('phonepe', ('phonepe',)),
        ('paytm', ('paytm',)),
        ('amazonpay', ('amazon',)),
    ):
        if any(k in text for k in keywords):
            return code
    if account_type == 'Cash':
        return 'cash'
    if account_type == 'Credit Card':
        return 'card'
    if account_type == 'UPI':
        return 'gpay'
    if account_type == 'Wallet':
        return 'paytm'
    return 'other'


def get_db_connection():
    db_path = Config.DATABASE
    os.makedirs(os.path.dirname(db_path), exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def _table_columns(conn, table_name):
    rows = conn.execute(f"PRAGMA table_info({table_name})").fetchall()
    return {r['name'] for r in rows}


def ensure_user_default_accounts(conn, user_id):
    """Create starter accounts for a user if they have none and attach orphan transactions."""
    existing = conn.execute(
        "SELECT id FROM accounts WHERE user_id = ? ORDER BY id ASC",
        (user_id,)
    ).fetchall()
    if not existing:
        for name, acc_type, init_bal, inst, bcode, last4 in DEFAULT_USER_ACCOUNTS:
            conn.execute("""
                INSERT OR IGNORE INTO accounts (user_id, name, account_type, initial_balance, institution, bank_code, account_last4)
                VALUES (?, ?, ?, ?, ?, ?, ?)
            """, (user_id, name, acc_type, init_bal, inst, bcode, last4))
        primary = conn.execute(
            "SELECT id FROM accounts WHERE user_id = ? ORDER BY id ASC LIMIT 1",
            (user_id,)
        ).fetchone()
    else:
        primary = existing[0]

    if primary:
        conn.execute("""
            UPDATE transactions
            SET account_id = ?
            WHERE user_id = ? AND account_id IS NULL
        """, (primary['id'], user_id))
        conn.execute("""
            UPDATE recurring_payments
            SET account_id = ?
            WHERE user_id = ? AND account_id IS NULL
        """, (primary['id'], user_id))


def ensure_admin_user(conn):
    """Ensure a built-in system administrator account exists."""
    has_admin = conn.execute("SELECT id FROM users WHERE role = 'admin' LIMIT 1").fetchone()
    if not has_admin:
        existing_admin = conn.execute("SELECT id FROM users WHERE username = 'admin'").fetchone()
        if existing_admin:
            conn.execute("UPDATE users SET role = 'admin', is_active = 1 WHERE id = ?", (existing_admin['id'],))
        else:
            pw_hash = generate_password_hash('admin123')
            cur = conn.cursor()
            cur.execute("""
                INSERT INTO users (username, email, password_hash, full_name, currency, role, is_active)
                VALUES (?, ?, ?, ?, ?, 'admin', 1)
            """, ('admin', 'admin@expensetracker.com', pw_hash, 'System Administrator', '₹'))
            ensure_user_default_accounts(conn, cur.lastrowid)


def run_migrations(conn):
    """Safely upgrade an existing SQLite database without losing records."""
    user_cols = _table_columns(conn, 'users')
    if 'role' not in user_cols:
        conn.execute("ALTER TABLE users ADD COLUMN role TEXT NOT NULL DEFAULT 'user'")
    if 'is_active' not in user_cols:
        conn.execute("ALTER TABLE users ADD COLUMN is_active INTEGER NOT NULL DEFAULT 1")
    if 'theme' not in user_cols:
        conn.execute("ALTER TABLE users ADD COLUMN theme TEXT NOT NULL DEFAULT 'aurum'")

    acc_cols = _table_columns(conn, 'accounts')
    if 'bank_code' not in acc_cols:
        conn.execute("ALTER TABLE accounts ADD COLUMN bank_code TEXT DEFAULT 'other'")
    if 'account_last4' not in acc_cols:
        conn.execute("ALTER TABLE accounts ADD COLUMN account_last4 TEXT DEFAULT ''")

    # Backfill bank_code for existing accounts if still empty/other
    for a in conn.execute("SELECT id, name, institution, account_type, bank_code FROM accounts").fetchall():
        if not a['bank_code'] or a['bank_code'] == 'other':
            inferred = infer_bank_code(a['name'], a['institution'] or '', a['account_type'])
            if inferred != a['bank_code']:
                conn.execute("UPDATE accounts SET bank_code = ? WHERE id = ?", (inferred, a['id']))

    tx_cols = _table_columns(conn, 'transactions')
    if 'account_id' not in tx_cols:
        conn.execute(
            "ALTER TABLE transactions ADD COLUMN account_id INTEGER REFERENCES accounts(id) ON DELETE SET NULL"
        )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_transactions_account ON transactions(user_id, account_id)")

    rec_cols = _table_columns(conn, 'recurring_payments')
    if 'account_id' not in rec_cols:
        conn.execute(
            "ALTER TABLE recurring_payments ADD COLUMN account_id INTEGER REFERENCES accounts(id) ON DELETE SET NULL"
        )

    users = conn.execute("SELECT id FROM users").fetchall()
    for u in users:
        ensure_user_default_accounts(conn, u['id'])
    ensure_admin_user(conn)


def init_db():
    schema_path = os.path.join(os.path.dirname(__file__), 'schema.sql')
    conn = get_db_connection()
    with open(schema_path, 'r', encoding='utf-8') as f:
        conn.executescript(f.read())
    run_migrations(conn)
    conn.commit()
    conn.close()


if __name__ == '__main__':
    init_db()
