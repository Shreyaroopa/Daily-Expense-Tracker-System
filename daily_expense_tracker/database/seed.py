import os
import sqlite3
import sys
from datetime import date, timedelta
from werkzeug.security import generate_password_hash

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))
from config import Config
from database.init_db import init_db, get_db_connection

def seed_demo_data():
    init_db()
    conn = get_db_connection()
    cursor = conn.cursor()

    cursor.execute("SELECT id FROM users WHERE username = ?", ('demo',))
    existing_user = cursor.fetchone()

    if existing_user:
        user_id = existing_user['id']
        cursor.execute("UPDATE users SET currency = '₹' WHERE id = ?", (user_id,))
        conn.commit()
        conn.close()
        return

    password_hash = generate_password_hash('password123')
    cursor.execute("""
        INSERT INTO users (username, email, password_hash, full_name, currency)
        VALUES (?, ?, ?, ?, ?)
    """, ('demo', 'demo@expensetracker.com', password_hash, 'Alex Morgan', '₹'))
    user_id = cursor.lastrowid

    today = date.today()
    current_month_str = today.strftime('%Y-%m')

    # Seed multiple accounts/wallets for demo
    demo_accounts = [
        ('HDFC Bank Account', 'Bank Account', 25000.00, 'HDFC Bank', 'hdfc', '4821'),
        ('Cash Wallet', 'Cash', 3500.00, 'Physical Wallet', 'cash', ''),
        ('Google Pay UPI', 'UPI', 5000.00, 'Google Pay (GPay)', 'gpay', '9014'),
        ('Amazon Pay Wallet', 'Wallet', 2000.00, 'Amazon Pay', 'amazonpay', '7732'),
    ]
    cursor.executemany("""
        INSERT OR IGNORE INTO accounts (user_id, name, account_type, initial_balance, institution, bank_code, account_last4)
        VALUES (?, ?, ?, ?, ?, ?, ?)
    """, [(user_id, name, atype, bal, inst, bcode, last4) for name, atype, bal, inst, bcode, last4 in demo_accounts])

    acc_rows = cursor.execute(
        "SELECT id, name FROM accounts WHERE user_id = ?", (user_id,)
    ).fetchall()
    acc_map = {r['name']: r['id'] for r in acc_rows}
    bank_id = acc_map.get('HDFC Bank Account')
    cash_id = acc_map.get('Cash Wallet')
    upi_id = acc_map.get('Google Pay UPI')
    wallet_id = acc_map.get('Amazon Pay Wallet')

    budgets = [
        ('Food', current_month_str, 12000.00),
        ('Shopping', current_month_str, 8000.00),
        ('Transportation', current_month_str, 5000.00),
        ('Utilities and Bills', current_month_str, 7500.00),
        ('Entertainment', current_month_str, 4500.00),
        ('Healthcare', current_month_str, 3500.00),
        ('Education', current_month_str, 5000.00),
        ('Mobile Recharge', current_month_str, 999.00),
        ('Other expenses', current_month_str, 3000.00)
    ]
    cursor.executemany("""
        INSERT OR REPLACE INTO budgets (user_id, category, month, amount)
        VALUES (?, ?, ?, ?)
    """, [(user_id, cat, m, amt) for cat, m, amt in budgets])

    savings_goals = [
        ('Emergency Fund', 300000.00, 215000.00, (today + timedelta(days=180)).isoformat(), 'Safe 6-month buffer in high-interest fixed deposit.'),
        ('New MacBook Pro M3', 175000.00, 132000.00, (today + timedelta(days=60)).isoformat(), 'Professional laptop for development projects.'),
        ('Goa & Kerala Vacation', 45000.00, 28000.00, (today + timedelta(days=120)).isoformat(), 'Resort bookings and travel activities.'),
        ('Electric Two-Wheeler Down Payment', 60000.00, 42000.00, (today + timedelta(days=240)).isoformat(), 'Down payment for daily electric commuter scooter.')
    ]
    cursor.executemany("""
        INSERT INTO savings_goals (user_id, name, target_amount, current_amount, target_date, description)
        VALUES (?, ?, ?, ?, ?, ?)
    """, [(user_id, name, target, curr, target_date, desc) for name, target, curr, target_date, desc in savings_goals])

    def d(days_ago):
        return (today - timedelta(days=days_ago)).isoformat()

    def month_day(months_ago, day_num):
        year = today.year
        month = today.month - months_ago
        while month <= 0:
            month += 12
            year -= 1
        return date(year, month, min(day_num, 28)).isoformat()

    transactions = [
        # Current month & recent
        ('income', 'Software Engineer Monthly Salary', 85000.00, 'Salary', month_day(0, 1), 'Direct deposit monthly tech salary', bank_id),
        ('income', 'Freelance Full-Stack Project', 28500.00, 'Freelancing', d(8), 'Milestone delivery for e-commerce website', bank_id),
        ('income', 'Credit Card Cashback Reward', 1250.00, 'Cashback', d(5), 'Cashback reward points redemption', wallet_id),
        ('income', 'Technical Consulting Retainer', 15000.00, 'Business', d(2), 'Advisory session for startup tech architecture', bank_id),

        ('expense', 'Supermarket Monthly Groceries', 4850.00, 'Food', d(1), 'Provisions, vegetables and kitchen supplies', upi_id),
        ('expense', 'Electricity & Power Board Bill', 2450.00, 'Utilities and Bills', d(3), 'Monthly state power corporation bill', bank_id),
        ('expense', 'Monthly Metro SmartCard Recharge', 1200.00, 'Transportation', d(4), 'Commuter metro rail transit card top-up', upi_id),
        ('expense', 'Fiber Broadband Internet Bill', 999.00, 'Utilities and Bills', d(5), 'Airtel/Jio fiber 300 Mbps unlimited plan', bank_id),
        ('expense', 'Weekend Family Dinner at Bistro', 2850.00, 'Food', d(6), 'Dinner and dessert with family', upi_id),
        ('expense', 'Noise Cancelling Headphones', 5499.00, 'Shopping', d(7), 'Wireless headphones for study & coding sessions', bank_id),
        ('expense', 'Prepaid 5G Annual Recharge', 899.00, 'Mobile Recharge', d(9), 'Unlimited 5G daily talk & data pack', wallet_id),
        ('expense', 'Dental Clinic Checkup & X-Ray', 1800.00, 'Healthcare', d(10), 'Routine bi-annual dental hygiene cleaning', cash_id),
        ('expense', 'Multiplex Movie Tickets & Snacks', 950.00, 'Entertainment', d(11), 'Weekend IMAX premiere cinema tickets', wallet_id),
        ('expense', 'Cloud Certification Exam Voucher', 4500.00, 'Education', d(13), 'AWS Certified Solutions Architect voucher', bank_id),
        ('expense', 'Petrol / Fuel Fill-up', 1800.00, 'Transportation', d(14), 'Full tank petrol for commuter vehicle', cash_id),

        # Previous month (month_day(1, ...))
        ('income', 'Previous Month Salary', 85000.00, 'Salary', month_day(1, 1), 'Prior month salary credit', bank_id),
        ('income', 'Mutual Fund Dividends', 3450.00, 'Other income', month_day(1, 15), 'Quarterly mutual fund SIP returns', bank_id),
        ('expense', 'Organic Mart Groceries', 4100.00, 'Food', month_day(1, 4), 'Monthly food and provisions', upi_id),
        ('expense', 'Casual Apparel & Running Shoes', 3499.00, 'Shopping', month_day(1, 9), 'Sports shoes and casual shirts', bank_id),
        ('expense', 'Pharmacy & Health Supplements', 1150.00, 'Healthcare', month_day(1, 12), 'Multivitamins, protein shake and first aid', cash_id),
        ('expense', 'Cafe Coffee Day & Snacks', 480.00, 'Food', month_day(1, 14), 'Team evening coffee & snacks', cash_id),
        ('expense', 'OTT Streaming Subscriptions', 799.00, 'Entertainment', month_day(1, 18), 'Netflix 4K and Hotstar monthly plan', wallet_id),
        ('expense', 'Municipal Water Tax & Maintenance', 850.00, 'Utilities and Bills', month_day(1, 20), 'Monthly apartment maintenance & water bill', bank_id),
        ('expense', 'Office Desk Cable Organizer', 450.00, 'Other expenses', month_day(1, 22), 'Desk ergonomics cable management clips', wallet_id),
        ('expense', 'Ola / Uber Cab Fare', 620.00, 'Transportation', month_day(1, 24), 'Late evening airport ride', upi_id),
        ('expense', 'Daily Milk & Dairy Delivery', 1450.00, 'Food', month_day(1, 26), 'Monthly milk and dairy subscription', cash_id),
        ('expense', 'Designing Data-Intensive Applications Book', 1200.00, 'Education', month_day(1, 27), 'Computer science technical paperback', bank_id),

        # Two months ago (month_day(2, ...)) for richer trend & prediction analysis
        ('income', 'Tech Salary Credit', 82000.00, 'Salary', month_day(2, 1), 'Monthly salary deposit', bank_id),
        ('income', 'Weekend Workshop Bonus', 6000.00, 'Freelancing', month_day(2, 16), 'Guest coding bootcamp mentor fee', bank_id),
        ('expense', 'Monthly Grocery Basket', 3900.00, 'Food', month_day(2, 5), 'Pantry & kitchen essentials', upi_id),
        ('expense', 'Electricity & Utility Bill', 2100.00, 'Utilities and Bills', month_day(2, 8), 'Monthly home electricity bill', bank_id),
        ('expense', 'Metro & Commuter Pass', 1400.00, 'Transportation', month_day(2, 10), 'Monthly travel pass', upi_id),
        ('expense', 'Weekend Dining Out', 1950.00, 'Food', month_day(2, 17), 'Dinner with friends', upi_id),
        ('expense', 'Online Course Renewal', 2400.00, 'Education', month_day(2, 21), 'Annual programming platform renewal', bank_id),
        ('expense', 'Home Medical Kit Restock', 900.00, 'Healthcare', month_day(2, 25), 'Pharmacy essentials', cash_id),
    ]

    cursor.executemany("""
        INSERT INTO transactions (user_id, type, title, amount, category, date, description, account_id)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
    """, [(user_id, t_type, title, amt, cat, t_date, desc, acc_id) for t_type, title, amt, cat, t_date, desc, acc_id in transactions])

    # Seed sample account transfers
    transfers = [
        (user_id, bank_id, cash_id, 3000.00, d(6), 'ATM cash withdrawal for daily expenses'),
        (user_id, bank_id, upi_id, 5000.00, d(4), 'UPI wallet top-up for groceries & transit'),
    ]
    cursor.executemany("""
        INSERT INTO account_transfers (user_id, from_account_id, to_account_id, amount, date, note)
        VALUES (?, ?, ?, ?, ?, ?)
    """, transfers)

    # Seed upcoming recurring payments
    recurring = [
        (user_id, 'expense', 'House Rent', 14000.00, 'Utilities and Bills', 'monthly', (today + timedelta(days=5)).isoformat(), 1, 'Monthly apartment rent', bank_id),
        (user_id, 'expense', 'OTT & Cloud Storage Bundle', 799.00, 'Entertainment', 'monthly', (today + timedelta(days=10)).isoformat(), 1, 'Streaming & backup subscription', wallet_id),
        (user_id, 'income', 'Monthly Tech Salary', 85000.00, 'Salary', 'monthly', (today + timedelta(days=20)).isoformat(), 1, 'Recurring salary deposit', bank_id),
    ]
    cursor.executemany("""
        INSERT INTO recurring_payments (user_id, type, title, amount, category, frequency, next_due_date, is_active, description, account_id)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, recurring)

    conn.commit()
    conn.close()

if __name__ == '__main__':
    seed_demo_data()
