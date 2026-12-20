import os

class Config:
    SECRET_KEY = os.environ.get('SECRET_KEY', 'aurum-luxury-gold-navy-key-2026')
    BASE_DIR = os.path.abspath(os.path.dirname(__file__))
    DATABASE = os.path.join(BASE_DIR, 'instance', 'expense_tracker.db')
    IMPORT_STAGING_DIR = os.path.join(BASE_DIR, 'instance', 'import_staging')

    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = 'Lax'
    MAX_CONTENT_LENGTH = 5 * 1024 * 1024  # 5 MB upload cap

    DEFAULT_THEME = 'aurum'
    THEMES = [
        {
            'id': 'aurum',
            'name': 'Aurum Navy',
            'subtitle': 'Royal Navy & Metallic Gold',
            'mode': 'light',
            'swatches': ['#0f172a', '#d4af37', '#eef4ff'],
            'icon': 'fa-crown',
        },
        {
            'id': 'midnight',
            'name': 'Midnight Dark',
            'subtitle': 'Obsidian Slate & Luminous Gold',
            'mode': 'dark',
            'swatches': ['#070b14', '#facc15', '#111827'],
            'icon': 'fa-moon',
        },
        {
            'id': 'emerald',
            'name': 'Emerald Mint',
            'subtitle': 'Deep Pine & Jade Wealth',
            'mode': 'light',
            'swatches': ['#064e3b', '#10b981', '#ecfdf5'],
            'icon': 'fa-leaf',
        },
        {
            'id': 'ocean',
            'name': 'Ocean Sapphire',
            'subtitle': 'Cobalt Marine & Cyan Accent',
            'mode': 'light',
            'swatches': ['#0c4a6e', '#0284c7', '#e0f2fe'],
            'icon': 'fa-water',
        },
        {
            'id': 'amethyst',
            'name': 'Royal Amethyst',
            'subtitle': 'Imperial Violet & Lavender Mist',
            'mode': 'light',
            'swatches': ['#2e1065', '#8b5cf6', '#f5f3ff'],
            'icon': 'fa-gem',
        },
        {
            'id': 'rose',
            'name': 'Sunset Rose',
            'subtitle': 'Velvet Plum & Warm Coral',
            'mode': 'light',
            'swatches': ['#4c0519', '#e11d48', '#fff1f2'],
            'icon': 'fa-sun',
        },
    ]

    ACCOUNT_TYPES = [
        'Bank Account',
        'Cash',
        'UPI',
        'Wallet',
        'Credit Card'
    ]

    BANK_PROVIDERS = [
        {'code': 'hdfc', 'name': 'HDFC Bank', 'color': '#004c8f', 'accent': '#ed232a', 'short': 'HDFC', 'kind': 'Bank Account'},
        {'code': 'sbi', 'name': 'State Bank of India (SBI)', 'color': '#1d4ed8', 'accent': '#38bdf8', 'short': 'SBI', 'kind': 'Bank Account'},
        {'code': 'icici', 'name': 'ICICI Bank', 'color': '#b45309', 'accent': '#f97316', 'short': 'ICICI', 'kind': 'Bank Account'},
        {'code': 'axis', 'name': 'Axis Bank', 'color': '#97144d', 'accent': '#f43f5e', 'short': 'AXIS', 'kind': 'Bank Account'},
        {'code': 'kotak', 'name': 'Kotak Mahindra Bank', 'color': '#dc2626', 'accent': '#1e293b', 'short': 'KOTAK', 'kind': 'Bank Account'},
        {'code': 'pnb', 'name': 'Punjab National Bank', 'color': '#7f1d1d', 'accent': '#facc15', 'short': 'PNB', 'kind': 'Bank Account'},
        {'code': 'bob', 'name': 'Bank of Baroda', 'color': '#ea580c', 'accent': '#fed7aa', 'short': 'BOB', 'kind': 'Bank Account'},
        {'code': 'canara', 'name': 'Canara Bank', 'color': '#0284c7', 'accent': '#facc15', 'short': 'CNRB', 'kind': 'Bank Account'},
        {'code': 'gpay', 'name': 'Google Pay (GPay)', 'color': '#1a73e8', 'accent': '#34a853', 'short': 'GPay', 'kind': 'UPI'},
        {'code': 'phonepe', 'name': 'PhonePe UPI', 'color': '#5f259f', 'accent': '#c084fc', 'short': 'Pe', 'kind': 'UPI'},
        {'code': 'paytm', 'name': 'Paytm Payments', 'color': '#00baf2', 'accent': '#002970', 'short': 'Paytm', 'kind': 'Wallet'},
        {'code': 'amazonpay', 'name': 'Amazon Pay', 'color': '#232f3e', 'accent': '#ff9900', 'short': 'aPay', 'kind': 'Wallet'},
        {'code': 'cash', 'name': 'Physical Cash', 'color': '#059669', 'accent': '#a7f3d0', 'short': 'CASH', 'kind': 'Cash'},
        {'code': 'card', 'name': 'Credit / Debit Card', 'color': '#0f172a', 'accent': '#d4af37', 'short': 'CARD', 'kind': 'Credit Card'},
        {'code': 'other', 'name': 'Other Bank / Wallet', 'color': '#334155', 'accent': '#d4af37', 'short': 'BANK', 'kind': 'Bank Account'},
    ]

    INCOME_CATEGORIES = [
        'Salary',
        'Cashback',
        'Business',
        'Freelancing',
        'Other income'
    ]
    
    EXPENSE_CATEGORIES = [
        'Food',
        'Shopping',
        'Transportation',
        'Education',
        'Entertainment',
        'Healthcare',
        'Utilities and Bills',
        'Mobile Recharge',
        'Other expenses'
    ]
