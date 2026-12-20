import calendar
import csv
import io
import json
import math
import os
import re
import urllib.request
import urllib.parse
import uuid
import zipfile
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta

from config import Config
from database.init_db import infer_bank_code

_BANK_MAP = {b['code']: b for b in Config.BANK_PROVIDERS}


def get_bank_brand(bank_code='', name='', institution='', account_type=''):
    code = (bank_code or '').strip().lower()
    if not code or code == 'other':
        code = infer_bank_code(name, institution, account_type)
    return _BANK_MAP.get(code, _BANK_MAP['other'])


# ==========================================
# DATE & HELPER UTILITIES
# ==========================================

def is_valid_date(date_str):
    try:
        datetime.strptime(date_str, '%Y-%m-%d')
        return True
    except (TypeError, ValueError):
        return False


def shift_month(month_str, delta_months):
    """Shift a YYYY-MM string by delta_months."""
    dt = datetime.strptime(month_str + '-01', '%Y-%m-%d').date()
    idx = dt.year * 12 + (dt.month - 1) + delta_months
    year, month = divmod(idx, 12)
    return f"{year:04d}-{month + 1:02d}"


def format_month_label(month_str):
    try:
        return datetime.strptime(month_str + '-01', '%Y-%m-%d').strftime('%B %Y')
    except ValueError:
        return month_str


def add_months(d, months):
    month_index = d.month - 1 + months
    year = d.year + month_index // 12
    month = month_index % 12 + 1
    day = min(d.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


def next_due_date(d, frequency):
    if frequency == 'daily':
        return d + timedelta(days=1)
    if frequency == 'weekly':
        return d + timedelta(days=7)
    if frequency == 'monthly':
        return add_months(d, 1)
    return add_months(d, 12)


# ==========================================
# MULTIPLE WALLET / ACCOUNT MANAGEMENT
# ==========================================

def get_user_accounts_with_balances(db, user_id):
    """Return every account for user_id with calculated inflows, outflows, transfers, and live balance."""
    accounts = db.execute(
        "SELECT * FROM accounts WHERE user_id = ? ORDER BY id ASC",
        (user_id,)
    ).fetchall()

    tx_rows = db.execute("""
        SELECT
            account_id,
            COALESCE(SUM(CASE WHEN type = 'income' THEN amount ELSE 0 END), 0) AS inc,
            COALESCE(SUM(CASE WHEN type = 'expense' THEN amount ELSE 0 END), 0) AS exp,
            COUNT(id) AS tx_count
        FROM transactions
        WHERE user_id = ? AND account_id IS NOT NULL
        GROUP BY account_id
    """, (user_id,)).fetchall()
    tx_map = {r['account_id']: r for r in tx_rows}

    transfers_out = db.execute("""
        SELECT from_account_id AS acc_id, COALESCE(SUM(amount), 0) AS total
        FROM account_transfers
        WHERE user_id = ?
        GROUP BY from_account_id
    """, (user_id,)).fetchall()
    out_map = {r['acc_id']: r['total'] for r in transfers_out}

    transfers_in = db.execute("""
        SELECT to_account_id AS acc_id, COALESCE(SUM(amount), 0) AS total
        FROM account_transfers
        WHERE user_id = ?
        GROUP BY to_account_id
    """, (user_id,)).fetchall()
    in_map = {r['acc_id']: r['total'] for r in transfers_in}

    result = []
    for acc in accounts:
        aid = acc['id']
        tx = tx_map.get(aid)
        inc = tx['inc'] if tx else 0.0
        exp = tx['exp'] if tx else 0.0
        tx_count = tx['tx_count'] if tx else 0
        t_in = in_map.get(aid, 0.0)
        t_out = out_map.get(aid, 0.0)
        balance = round(acc['initial_balance'] + inc - exp + t_in - t_out, 2)
        bcode = acc['bank_code'] if 'bank_code' in acc.keys() else 'other'
        last4 = acc['account_last4'] if 'account_last4' in acc.keys() else ''
        brand = get_bank_brand(bcode, acc['name'], acc['institution'] or '', acc['account_type'])
        result.append({
            'id': aid,
            'name': acc['name'],
            'account_type': acc['account_type'],
            'institution': acc['institution'] or brand['name'],
            'bank_code': brand['code'],
            'account_last4': last4 or '',
            'brand': brand,
            'initial_balance': acc['initial_balance'],
            'total_income': round(inc, 2),
            'total_expense': round(exp, 2),
            'transfers_in': round(t_in, 2),
            'transfers_out': round(t_out, 2),
            'tx_count': tx_count,
            'balance': balance,
            'created_at': acc['created_at'],
        })
    return result


def get_total_liquidity(db, user_id):
    """Total balance across all accounts plus any unassigned legacy transactions."""
    accounts = get_user_accounts_with_balances(db, user_id)
    unassigned = db.execute("""
        SELECT
            COALESCE(SUM(CASE WHEN type = 'income' THEN amount ELSE 0 END), 0) -
            COALESCE(SUM(CASE WHEN type = 'expense' THEN amount ELSE 0 END), 0) AS net
        FROM transactions
        WHERE user_id = ? AND account_id IS NULL
    """, (user_id,)).fetchone()['net']
    return round(sum(a['balance'] for a in accounts) + unassigned, 2)


# ==========================================
# MONTHLY EXPENSE COMPARISON
# ==========================================

def _pct_change(old_val, new_val):
    if old_val == 0:
        if new_val == 0:
            return 0.0
        return 100.0
    return round(((new_val - old_val) / old_val) * 100.0, 1)


def resolve_period_range(mode, period_str=None, default_offset=0):
    """Resolve weekly (YYYY-Www), monthly (YYYY-MM), or yearly (YYYY) into (key, start, end, label)."""
    today = date.today()
    mode = mode if mode in ('weekly', 'monthly', 'yearly') else 'monthly'

    if mode == 'weekly':
        if period_str:
            m = re.fullmatch(r'(\d{4})-W(\d{2})', str(period_str).strip())
            if m:
                iso_y, iso_w = int(m.group(1)), int(m.group(2))
                try:
                    start_dt = date.fromisocalendar(iso_y, iso_w, 1)
                    end_dt = start_dt + timedelta(days=6)
                    key = f"{iso_y:04d}-W{iso_w:02d}"
                    label = f"Week {iso_w}, {iso_y} ({start_dt.strftime('%b %d')} - {end_dt.strftime('%b %d')})"
                    return key, start_dt.isoformat(), end_dt.isoformat(), label
                except ValueError:
                    pass
        target = today + timedelta(weeks=default_offset)
        iso_y, iso_w, _ = target.isocalendar()
        start_dt = date.fromisocalendar(iso_y, iso_w, 1)
        end_dt = start_dt + timedelta(days=6)
        key = f"{iso_y:04d}-W{iso_w:02d}"
        label = f"Week {iso_w}, {iso_y} ({start_dt.strftime('%b %d')} - {end_dt.strftime('%b %d')})"
        return key, start_dt.isoformat(), end_dt.isoformat(), label

    if mode == 'yearly':
        year = None
        if period_str and re.fullmatch(r'\d{4}', str(period_str).strip()):
            year = int(str(period_str).strip())
        if year is None or not (2000 <= year <= 2099):
            year = today.year + default_offset
        key = f"{year:04d}"
        return key, f"{year:04d}-01-01", f"{year:04d}-12-31", f"Year {year:04d}"

    # monthly (default)
    m_str = None
    if period_str and re.fullmatch(r'\d{4}-\d{2}', str(period_str).strip()):
        m_str = str(period_str).strip()
    if not m_str:
        m_str = shift_month(today.strftime('%Y-%m'), default_offset)
    try:
        dt = datetime.strptime(m_str + '-01', '%Y-%m-%d').date()
    except ValueError:
        m_str = today.strftime('%Y-%m')
        dt = today.replace(day=1)
    last_day = calendar.monthrange(dt.year, dt.month)[1]
    end_dt = dt.replace(day=last_day)
    return m_str, dt.isoformat(), end_dt.isoformat(), format_month_label(m_str)


def compute_period_comparison(db, user_id, mode='monthly', period_a=None, period_b=None):
    """Compare two weeks, months, or years across income, expenses, savings, and categories."""
    mode = mode if mode in ('weekly', 'monthly', 'yearly') else 'monthly'
    key_a, start_a, end_a, label_a = resolve_period_range(mode, period_a, default_offset=-1)
    key_b, start_b, end_b, label_b = resolve_period_range(mode, period_b, default_offset=0)

    def period_totals(s_date, e_date):
        row = db.execute("""
            SELECT
                COALESCE(SUM(CASE WHEN type = 'income' THEN amount ELSE 0 END), 0) AS inc,
                COALESCE(SUM(CASE WHEN type = 'expense' THEN amount ELSE 0 END), 0) AS exp,
                COUNT(id) AS cnt
            FROM transactions
            WHERE user_id = ? AND date BETWEEN ? AND ?
        """, (user_id, s_date, e_date)).fetchone()
        inc = round(row['inc'], 2)
        exp = round(row['exp'], 2)
        sav = round(inc - exp, 2)
        rate = round((sav / inc) * 100.0, 1) if inc > 0 else 0.0
        return {'income': inc, 'expense': exp, 'savings': sav, 'savings_rate': rate, 'count': row['cnt']}

    stats_a = period_totals(start_a, end_a)
    stats_b = period_totals(start_b, end_b)

    cat_a_rows = db.execute("""
        SELECT category, COALESCE(SUM(amount), 0) AS total
        FROM transactions
        WHERE user_id = ? AND type = 'expense' AND date BETWEEN ? AND ?
        GROUP BY category
    """, (user_id, start_a, end_a)).fetchall()
    cat_b_rows = db.execute("""
        SELECT category, COALESCE(SUM(amount), 0) AS total
        FROM transactions
        WHERE user_id = ? AND type = 'expense' AND date BETWEEN ? AND ?
        GROUP BY category
    """, (user_id, start_b, end_b)).fetchall()

    map_a = {r['category']: round(r['total'], 2) for r in cat_a_rows}
    map_b = {r['category']: round(r['total'], 2) for r in cat_b_rows}
    all_cats = sorted(set(map_a.keys()) | set(map_b.keys()))

    category_rows = []
    for cat in all_cats:
        val_a = map_a.get(cat, 0.0)
        val_b = map_b.get(cat, 0.0)
        diff = round(val_b - val_a, 2)
        pct = _pct_change(val_a, val_b)
        category_rows.append({
            'category': cat,
            'amount_a': val_a,
            'amount_b': val_b,
            'diff': diff,
            'pct_change': pct,
        })
    category_rows.sort(key=lambda r: max(r['amount_a'], r['amount_b']), reverse=True)

    return {
        'mode': mode,
        'period_a': key_a,
        'period_b': key_b,
        'month_a': key_a,
        'month_b': key_b,
        'start_a': start_a,
        'end_a': end_a,
        'start_b': start_b,
        'end_b': end_b,
        'label_a': label_a,
        'label_b': label_b,
        'stats_a': stats_a,
        'stats_b': stats_b,
        'income_change_pct': _pct_change(stats_a['income'], stats_b['income']),
        'expense_change_pct': _pct_change(stats_a['expense'], stats_b['expense']),
        'expense_diff': round(stats_b['expense'] - stats_a['expense'], 2),
        'savings_diff': round(stats_b['savings'] - stats_a['savings'], 2),
        'savings_rate_diff': round(stats_b['savings_rate'] - stats_a['savings_rate'], 1),
        'categories': category_rows,
    }


def compute_monthly_comparison(db, user_id, month_a, month_b):
    """Backward-compatible wrapper for monthly comparison."""
    return compute_period_comparison(db, user_id, 'monthly', month_a, month_b)


# ==========================================
# EXCEL (.XLSX) & CSV IMPORT PARSER
# ==========================================

def _normalize_date_value(raw):
    if raw is None:
        return None
    s = str(raw).strip()
    if not s:
        return None
    # Excel serial number support (days since 1899-12-30)
    if re.fullmatch(r'\d+(\.\d+)?', s):
        try:
            serial = float(s)
            if 20000 <= serial <= 80000:
                dt = datetime(1899, 12, 30) + timedelta(days=int(serial))
                return dt.strftime('%Y-%m-%d')
        except Exception:
            pass
    for fmt in ('%Y-%m-%d', '%d/%m/%Y', '%d-%m-%Y', '%m/%d/%Y', '%Y/%m/%d', '%d %b %Y', '%d-%b-%Y'):
        try:
            return datetime.strptime(s, fmt).strftime('%Y-%m-%d')
        except ValueError:
            continue
    return None


def _read_xlsx_rows(file_bytes):
    """Pure-Python stdlib .xlsx worksheet reader returning list of dict rows."""
    ns = {'s': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
    with zipfile.ZipFile(io.BytesIO(file_bytes), 'r') as zf:
        shared_strings = []
        if 'xl/sharedStrings.xml' in zf.namelist():
            root = ET.fromstring(zf.read('xl/sharedStrings.xml'))
            for si in root.findall('s:si', ns):
                texts = [t.text or '' for t in si.findall('.//s:t', ns)]
                shared_strings.append(''.join(texts))

        sheet_names = sorted(
            n for n in zf.namelist()
            if n.startswith('xl/worksheets/sheet') and n.endswith('.xml')
        )
        if not sheet_names:
            raise ValueError('No worksheet found inside the Excel workbook.')

        sheet_root = ET.fromstring(zf.read(sheet_names[0]))
        grid = []
        for row_el in sheet_root.findall('.//s:sheetData/s:row', ns):
            row_cells = {}
            max_col = -1
            for c in row_el.findall('s:c', ns):
                ref = c.attrib.get('r', '')
                col_letters = ''.join(ch for ch in ref if ch.isalpha())
                col_idx = 0
                for ch in col_letters:
                    col_idx = col_idx * 26 + (ord(ch.upper()) - ord('A') + 1)
                col_idx = max(0, col_idx - 1) if col_letters else (max_col + 1)
                max_col = max(max_col, col_idx)

                ctype = c.attrib.get('t', '')
                val = ''
                if ctype == 'inlineStr':
                    val = ''.join(t.text or '' for t in c.findall('.//s:t', ns))
                else:
                    v_el = c.find('s:v', ns)
                    if v_el is not None and v_el.text is not None:
                        raw_v = v_el.text
                        if ctype == 's':
                            idx = int(raw_v)
                            val = shared_strings[idx] if 0 <= idx < len(shared_strings) else ''
                        else:
                            val = raw_v
                row_cells[col_idx] = val
            if max_col >= 0:
                grid.append([row_cells.get(i, '') for i in range(max_col + 1)])

    if not grid:
        return []
    headers = [str(h).strip() for h in grid[0]]
    rows = []
    for raw_row in grid[1:]:
        if not any(str(x).strip() for x in raw_row):
            continue
        item = {}
        for i, h in enumerate(headers):
            if h:
                item[h] = raw_row[i] if i < len(raw_row) else ''
        rows.append(item)
    return rows


def _read_csv_rows(file_bytes):
    text = file_bytes.decode('utf-8-sig', errors='replace')
    reader = csv.DictReader(io.StringIO(text))
    return [dict(r) for r in reader if any(str(v or '').strip() for v in r.values())]


def _pick_field(row_lower, candidates):
    for cand in candidates:
        if cand in row_lower and str(row_lower[cand] or '').strip() != '':
            return str(row_lower[cand]).strip()
    return ''


def parse_import_file(file_bytes, filename, db, user_id, fallback_account_id=None):
    """Parse CSV or XLSX rows, validate fields, and detect duplicates against DB & batch."""
    ext = os.path.splitext(filename.lower())[1]
    if ext == '.csv':
        raw_rows = _read_csv_rows(file_bytes)
        file_type = 'CSV'
    elif ext == '.xlsx':
        raw_rows = _read_xlsx_rows(file_bytes)
        file_type = 'Excel (.xlsx)'
    else:
        raise ValueError('Unsupported file format. Please upload a .csv or .xlsx file.')

    accounts = db.execute("SELECT id, name FROM accounts WHERE user_id = ?", (user_id,)).fetchall()
    account_by_name = {a['name'].strip().lower(): a['id'] for a in accounts}
    account_name_by_id = {a['id']: a['name'] for a in accounts}

    user_cats = db.execute("SELECT name, type FROM categories WHERE user_id = ?", (user_id,)).fetchall()
    income_cats = {c.lower(): c for c in Config.INCOME_CATEGORIES}
    expense_cats = {c.lower(): c for c in Config.EXPENSE_CATEGORIES}
    for c in user_cats:
        if c['type'] == 'income':
            income_cats[c['name'].lower()] = c['name']
        else:
            expense_cats[c['name'].lower()] = c['name']

    existing_rows = db.execute("""
        SELECT date, type, amount, LOWER(TRIM(title)) AS norm_title
        FROM transactions WHERE user_id = ?
    """, (user_id,)).fetchall()
    existing_keys = {
        (r['date'], r['type'], round(float(r['amount']), 2), r['norm_title'])
        for r in existing_rows
    }
    seen_in_batch = set()

    parsed = []
    valid_count = 0
    duplicate_count = 0
    error_count = 0

    for idx, raw in enumerate(raw_rows, start=1):
        row_lower = {str(k).strip().lower(): v for k, v in raw.items() if k is not None}

        t_type = _pick_field(row_lower, ('type', 'transaction type', 'tx_type')).lower()
        title = _pick_field(row_lower, ('title', 'merchant', 'name', 'narration', 'particulars'))
        amount_raw = _pick_field(row_lower, ('amount', 'value', 'amt'))
        cat_raw = _pick_field(row_lower, ('category', 'cat'))
        date_raw = _pick_field(row_lower, ('date', 'tx_date', 'transaction date'))
        desc = _pick_field(row_lower, ('description', 'notes', 'note', 'remarks'))
        acc_raw = _pick_field(row_lower, ('account', 'wallet', 'account_name'))

        errors = []
        if t_type not in ('income', 'expense'):
            errors.append('Type must be income or expense')
        if not title:
            errors.append('Missing title')

        amount_val = None
        if not amount_raw:
            errors.append('Missing amount')
        else:
            cleaned_amt = amount_raw.replace(',', '').replace('₹', '').replace('$', '').strip()
            try:
                amount_val = round(float(cleaned_amt), 2)
                if math.isnan(amount_val) or amount_val <= 0:
                    errors.append('Amount must be > 0')
            except ValueError:
                errors.append('Invalid amount')

        norm_date = _normalize_date_value(date_raw)
        if not norm_date:
            errors.append('Invalid date')

        if t_type == 'income':
            cat_name = income_cats.get(cat_raw.lower(), cat_raw or 'Other income')
        else:
            cat_name = expense_cats.get(cat_raw.lower(), cat_raw or 'Other expenses')

        acc_id = account_by_name.get(acc_raw.lower()) if acc_raw else fallback_account_id
        if acc_id is None and accounts:
            acc_id = fallback_account_id or accounts[0]['id']
        acc_label = account_name_by_id.get(acc_id, 'Unassigned')

        status = 'valid'
        if errors:
            status = 'invalid'
            error_count += 1
        else:
            key = (norm_date, t_type, amount_val, title.strip().lower())
            if key in existing_keys or key in seen_in_batch:
                status = 'duplicate'
                duplicate_count += 1
            else:
                seen_in_batch.add(key)
                valid_count += 1

        parsed.append({
            'row_num': idx,
            'type': t_type or 'expense',
            'title': title,
            'amount': amount_val if amount_val is not None else 0.0,
            'amount_raw': amount_raw,
            'category': cat_name,
            'date': norm_date or date_raw,
            'description': desc,
            'account_id': acc_id,
            'account_name': acc_label,
            'status': status,
            'errors': errors,
        })

    return {
        'filename': filename,
        'file_type': file_type,
        'total_rows': len(parsed),
        'valid_count': valid_count,
        'duplicate_count': duplicate_count,
        'error_count': error_count,
        'rows': parsed,
    }


# ==========================================
# FINANCIAL CALENDAR EVENTS
# ==========================================

def build_calendar_events(db, user_id, start_str, end_str):
    """Build FullCalendar event list and daily summaries for [start_str, end_str]."""
    txs = db.execute("""
        SELECT t.*, a.name AS account_name
        FROM transactions t
        LEFT JOIN accounts a ON t.account_id = a.id
        WHERE t.user_id = ? AND t.date BETWEEN ? AND ?
        ORDER BY t.date ASC, t.id ASC
    """, (user_id, start_str, end_str)).fetchall()

    events = []
    daily_totals = {}
    for t in txs:
        d_str = t['date']
        entry = daily_totals.setdefault(d_str, {'income': 0.0, 'expense': 0.0, 'count': 0})
        if t['type'] == 'income':
            entry['income'] += t['amount']
            color = '#059669'
        else:
            entry['expense'] += t['amount']
            color = '#e11d48'
        entry['count'] += 1

        events.append({
            'id': f"tx-{t['id']}",
            'title': f"{'+' if t['type'] == 'income' else '-'}{t['amount']:.0f} {t['title']}",
            'start': d_str,
            'allDay': True,
            'backgroundColor': color,
            'borderColor': color,
            'extendedProps': {
                'kind': 'transaction',
                'tx_type': t['type'],
                'raw_title': t['title'],
                'amount': round(t['amount'], 2),
                'category': t['category'],
                'account': t['account_name'] or 'Default',
                'description': t['description'] or '',
            }
        })

    # Project upcoming active recurring payments within the range
    try:
        range_start = datetime.strptime(start_str[:10], '%Y-%m-%d').date()
        range_end = datetime.strptime(end_str[:10], '%Y-%m-%d').date()
    except ValueError:
        range_start = date.today().replace(day=1)
        range_end = add_months(range_start, 1)

    recs = db.execute("""
        SELECT r.*, a.name AS account_name
        FROM recurring_payments r
        LEFT JOIN accounts a ON r.account_id = a.id
        WHERE r.user_id = ? AND r.is_active = 1
    """, (user_id,)).fetchall()

    for r in recs:
        try:
            due = datetime.strptime(r['next_due_date'], '%Y-%m-%d').date()
        except ValueError:
            continue
        steps = 0
        while due <= range_end and steps < 60:
            if due >= range_start:
                events.append({
                    'id': f"rec-{r['id']}-{due.isoformat()}",
                    'title': f"Due: {r['title']} ({r['amount']:.0f})",
                    'start': due.isoformat(),
                    'allDay': True,
                    'backgroundColor': '#d4af37',
                    'borderColor': '#b45309',
                    'textColor': '#0a1120',
                    'extendedProps': {
                        'kind': 'recurring',
                        'tx_type': r['type'],
                        'raw_title': r['title'],
                        'amount': round(r['amount'], 2),
                        'category': r['category'],
                        'frequency': r['frequency'],
                        'account': r['account_name'] or 'Default',
                        'description': r['description'] or 'Scheduled recurring payment',
                    }
                })
            due = next_due_date(due, r['frequency'])
            steps += 1

    # Daily spending summary badges
    for d_str, tot in daily_totals.items():
        if tot['expense'] > 0:
            events.append({
                'id': f"sum-{d_str}",
                'title': f"Day Spend: {tot['expense']:.0f}",
                'start': d_str,
                'allDay': True,
                'backgroundColor': '#0f172a',
                'borderColor': '#d4af37',
                'textColor': '#fef08a',
                'extendedProps': {
                    'kind': 'daily_summary',
                    'income': round(tot['income'], 2),
                    'expense': round(tot['expense'], 2),
                    'count': tot['count'],
                }
            })

    return events


# ==========================================
# EXPENSE PREDICTION & UNUSUAL SPENDING
# ==========================================

def compute_predictions_and_insights(db, user_id, persist_insights=False):
    """Analyze historical spending to predict next month, detect spikes, and generate insights."""
    today = date.today()
    current_month = today.strftime('%Y-%m')
    next_month = shift_month(current_month, 1)

    months = [shift_month(current_month, -i) for i in range(5, -1, -1)]
    monthly_series = []
    for m in months:
        row = db.execute("""
            SELECT
                COALESCE(SUM(CASE WHEN type = 'income' THEN amount ELSE 0 END), 0) AS inc,
                COALESCE(SUM(CASE WHEN type = 'expense' THEN amount ELSE 0 END), 0) AS exp
            FROM transactions
            WHERE user_id = ? AND strftime('%Y-%m', date) = ?
        """, (user_id, m)).fetchone()
        monthly_series.append({
            'month': m,
            'label': datetime.strptime(m + '-01', '%Y-%m-%d').strftime('%b %Y'),
            'income': round(row['inc'], 2),
            'expense': round(row['exp'], 2),
        })

    # Completed or active prior months (exclude empty zero months)
    historical_months = [m for m in monthly_series[:-1] if m['expense'] > 0 or m['income'] > 0]
    active_exp_months = [m['expense'] for m in monthly_series if m['expense'] > 0]
    active_inc_months = [m['income'] for m in monthly_series if m['income'] > 0]

    def weighted_forecast(vals):
        if not vals:
            return 0.0
        if len(vals) == 1:
            return round(vals[0], 2)
        weights = list(range(1, len(vals) + 1))
        w_avg = sum(v * w for v, w in zip(vals, weights)) / sum(weights)
        # Blend weighted average with simple momentum
        slope = (vals[-1] - vals[0]) / max(1, len(vals) - 1)
        pred = max(0.0, 0.75 * w_avg + 0.25 * (vals[-1] + 0.5 * slope))
        return round(pred, 2)

    predicted_next_expense = weighted_forecast(active_exp_months)
    predicted_next_income = weighted_forecast(active_inc_months)
    current_liquidity = get_total_liquidity(db, user_id)

    # Current month pace projection (month-end balance forecast)
    curr_spent = monthly_series[-1]['expense']
    curr_income = monthly_series[-1]['income']
    days_in_month = calendar.monthrange(today.year, today.month)[1]
    days_elapsed = max(1, today.day)
    daily_burn = curr_spent / days_elapsed
    projected_current_month_expense = round(daily_burn * days_in_month, 2)
    remaining_days = max(0, days_in_month - today.day)
    predicted_month_end_balance = round(current_liquidity - (daily_burn * remaining_days), 2)
    predicted_next_month_net = round(predicted_next_income - predicted_next_expense, 2)

    # Category-wise predictions across last 3 months
    recent_3 = [shift_month(current_month, -i) for i in range(2, -1, -1)]
    cat_rows = db.execute("""
        SELECT category, strftime('%Y-%m', date) AS m, SUM(amount) AS total
        FROM transactions
        WHERE user_id = ? AND type = 'expense' AND strftime('%Y-%m', date) IN (?, ?, ?)
        GROUP BY category, m
    """, (user_id, recent_3[0], recent_3[1], recent_3[2])).fetchall()

    cat_by_month = {}
    for r in cat_rows:
        cat_by_month.setdefault(r['category'], {})[r['m']] = r['total']

    category_predictions = []
    for cat, m_map in cat_by_month.items():
        vals = [m_map.get(m, 0.0) for m in recent_3]
        non_zero = [v for v in vals if v > 0]
        avg_val = round(sum(non_zero) / len(non_zero), 2) if non_zero else 0.0
        pred_val = weighted_forecast(non_zero) if non_zero else 0.0
        prev_val = m_map.get(recent_3[1], 0.0)
        curr_val = m_map.get(recent_3[2], 0.0)
        trend_pct = _pct_change(prev_val, curr_val) if prev_val > 0 else 0.0
        category_predictions.append({
            'category': cat,
            'current_month': round(curr_val, 2),
            'previous_month': round(prev_val, 2),
            'avg_monthly': avg_val,
            'predicted_next': pred_val,
            'trend_pct': trend_pct,
        })
    category_predictions.sort(key=lambda x: x['predicted_next'], reverse=True)

    # Unusual expense detection (transactions >= 1.6x category average and >= 500)
    all_expenses = db.execute("""
        SELECT id, title, amount, category, date
        FROM transactions
        WHERE user_id = ? AND type = 'expense'
        ORDER BY date DESC
    """, (user_id,)).fetchall()

    cat_amounts = {}
    for e in all_expenses:
        cat_amounts.setdefault(e['category'], []).append(e['amount'])

    unusual_expenses = []
    for e in all_expenses[:60]:
        vals = cat_amounts.get(e['category'], [])
        if len(vals) >= 2:
            mean_v = sum(vals) / len(vals)
            variance = sum((x - mean_v) ** 2 for x in vals) / len(vals)
            std_v = math.sqrt(variance)
            threshold = max(mean_v * 1.5, mean_v + std_v)
            if e['amount'] > threshold and e['amount'] >= 500:
                unusual_expenses.append({
                    'id': e['id'],
                    'title': e['title'],
                    'amount': round(e['amount'], 2),
                    'category': e['category'],
                    'date': e['date'],
                    'category_avg': round(mean_v, 2),
                    'ratio': round(e['amount'] / mean_v, 1) if mean_v > 0 else 1.0,
                })

    # Generate concise financial insights
    insights = []
    if category_predictions:
        top_cat = category_predictions[0]
        insights.append({
            'type': 'top_category',
            'title': f"Highest Cost Center: {top_cat['category']}",
            'message': f"{top_cat['category']} is projected at {top_cat['predicted_next']:.2f} next month (avg {top_cat['avg_monthly']:.2f}/mo).",
            'severity': 'info',
        })

    if len(monthly_series) >= 2 and monthly_series[-2]['expense'] > 0:
        mom_pct = _pct_change(monthly_series[-2]['expense'], curr_spent)
        if mom_pct > 15:
            insights.append({
                'type': 'spending_spike',
                'title': 'Monthly Spending Pace Elevated',
                'message': f"Spending this month is {mom_pct}% higher than {monthly_series[-2]['label']}.",
                'severity': 'warning',
            })
        elif mom_pct < -10:
            insights.append({
                'type': 'spending_drop',
                'title': 'Great Cost Control This Month',
                'message': f"Spending is down {abs(mom_pct)}% compared to {monthly_series[-2]['label']}.",
                'severity': 'success',
            })

    if unusual_expenses:
        top_u = unusual_expenses[0]
        insights.append({
            'type': 'unusual_expense',
            'title': f"Unusual Expense Detected: {top_u['title']}",
            'message': f"{top_u['amount']:.2f} in {top_u['category']} is {top_u['ratio']}x your typical category spend.",
            'severity': 'danger',
        })

    # Budget health insight
    over_budgets = db.execute("""
        SELECT b.category, b.amount AS limit_amt, COALESCE(SUM(t.amount), 0) AS spent
        FROM budgets b
        LEFT JOIN transactions t
          ON t.user_id = b.user_id AND t.category = b.category
         AND t.type = 'expense' AND strftime('%Y-%m', t.date) = b.month
        WHERE b.user_id = ? AND b.month = ?
        GROUP BY b.id
        HAVING spent > limit_amt * 0.85
    """, (user_id, current_month)).fetchall()
    for ob in over_budgets[:2]:
        pct = round((ob['spent'] / ob['limit_amt']) * 100, 1) if ob['limit_amt'] > 0 else 0
        insights.append({
            'type': 'budget_alert',
            'title': f"Budget Watch: {ob['category']}",
            'message': f"You have used {pct}% of your {ob['category']} budget ({ob['spent']:.2f} / {ob['limit_amt']:.2f}).",
            'severity': 'danger' if pct >= 100 else 'warning',
        })

    if curr_income > 0:
        sav_rate = round(((curr_income - curr_spent) / curr_income) * 100, 1)
        if sav_rate >= 20:
            insights.append({
                'type': 'savings_rate',
                'title': f"Healthy Savings Rate ({sav_rate}%)",
                'message': f"You are retaining {sav_rate}% of this month's income toward savings and goals.",
                'severity': 'success',
            })
        elif sav_rate < 10:
            insights.append({
                'type': 'savings_rate',
                'title': f"Low Savings Buffer ({sav_rate}%)",
                'message': "Try trimming discretionary categories like Shopping or Entertainment to target a 20% savings rate.",
                'severity': 'warning',
            })

    if persist_insights and insights:
        db.execute(
            "DELETE FROM financial_insights WHERE user_id = ? AND month = ?",
            (user_id, current_month)
        )
        db.executemany("""
            INSERT INTO financial_insights (user_id, insight_type, title, message, severity, month)
            VALUES (?, ?, ?, ?, ?, ?)
        """, [(user_id, i['type'], i['title'], i['message'], i['severity'], current_month) for i in insights])
        db.commit()

    return {
        'current_month': current_month,
        'next_month': next_month,
        'next_month_label': format_month_label(next_month),
        'monthly_series': monthly_series,
        'predicted_next_expense': predicted_next_expense,
        'predicted_next_income': predicted_next_income,
        'predicted_next_month_net': predicted_next_month_net,
        'projected_current_month_expense': projected_current_month_expense,
        'predicted_month_end_balance': predicted_month_end_balance,
        'current_liquidity': current_liquidity,
        'daily_burn_rate': round(daily_burn, 2),
        'category_predictions': category_predictions,
        'unusual_expenses': unusual_expenses[:8],
        'insights': insights,
        'historical_count': len(historical_months),
    }


# ==========================================
# AI FINANCIAL ASSISTANT ENGINE
# ==========================================

def _build_user_finance_context(db, user_id, currency):
    today = date.today()
    curr_m = today.strftime('%Y-%m')
    prev_m = shift_month(curr_m, -1)

    accounts = get_user_accounts_with_balances(db, user_id)
    total_balance = get_total_liquidity(db, user_id)
    comp = compute_monthly_comparison(db, user_id, prev_m, curr_m)
    pred = compute_predictions_and_insights(db, user_id, persist_insights=False)

    upcoming = db.execute("""
        SELECT title, type, amount, category, next_due_date, frequency
        FROM recurring_payments
        WHERE user_id = ? AND is_active = 1
        ORDER BY next_due_date ASC
        LIMIT 5
    """, (user_id,)).fetchall()

    goals = db.execute("""
        SELECT name, current_amount, target_amount, target_date
        FROM savings_goals
        WHERE user_id = ?
        ORDER BY target_date ASC
    """, (user_id,)).fetchall()

    return {
        'currency': currency,
        'current_month': curr_m,
        'current_month_label': format_month_label(curr_m),
        'previous_month_label': format_month_label(prev_m),
        'total_balance': total_balance,
        'accounts': accounts,
        'comparison': comp,
        'predictions': pred,
        'upcoming_recurring': [dict(u) for u in upcoming],
        'savings_goals': [dict(g) for g in goals],
    }


def _try_external_gemini(question, context_summary):
    api_key = os.environ.get('GEMINI_API_KEY', '').strip()
    if not api_key:
        return None
    try:
        payload = {
            'contents': [{
                'parts': [{
                    'text': (
                        "You are a concise, helpful personal finance assistant inside Daily Expense Tracker. "
                        "Answer strictly using the user's financial summary below.\n\n"
                        f"Financial Summary:\n{json.dumps(context_summary, default=str)}\n\n"
                        f"User Question: {question}"
                    )
                }]
            }]
        }
        req = urllib.request.Request(
            f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.0-flash:generateContent?key={api_key}",
            data=json.dumps(payload).encode('utf-8'),
            headers={'Content-Type': 'application/json'},
            method='POST'
        )
        with urllib.request.urlopen(req, timeout=8) as resp:
            data = json.loads(resp.read().decode('utf-8'))
            return data['candidates'][0]['content']['parts'][0]['text']
    except Exception:
        return None


def answer_financial_question(db, user_id, currency, question):
    """Answer user questions about expenses, budgets, accounts, predictions, and saving tips."""
    q = (question or '').strip()
    if not q:
        return {'reply': 'Please ask a question about your spending, accounts, budgets, or predictions.', 'mode': 'local'}

    ctx = _build_user_finance_context(db, user_id, currency)

    # Optional external AI API when GEMINI_API_KEY is configured
    external_reply = _try_external_gemini(q, {
        'currency': currency,
        'total_balance': ctx['total_balance'],
        'accounts': [{'name': a['name'], 'type': a['account_type'], 'balance': a['balance']} for a in ctx['accounts']],
        'this_month': ctx['comparison']['stats_b'],
        'last_month': ctx['comparison']['stats_a'],
        'top_categories': ctx['predictions']['category_predictions'][:5],
        'predicted_next_expense': ctx['predictions']['predicted_next_expense'],
        'unusual_expenses': ctx['predictions']['unusual_expenses'][:3],
        'upcoming_recurring': ctx['upcoming_recurring'],
    })
    if external_reply:
        return {'reply': external_reply, 'mode': 'gemini-api'}

    ql = q.lower()
    comp = ctx['comparison']
    sb = comp['stats_b']
    sa = comp['stats_a']
    pred = ctx['predictions']
    c = currency

    # Intent 1: Accounts / Wallet balances
    if any(k in ql for k in ('account', 'wallet', 'upi', 'bank', 'cash', 'balance', 'liquidity')):
        if not ctx['accounts']:
            return {'reply': f"Your current net balance is {c}{ctx['total_balance']:,.2f}. Visit Accounts & Wallets to add Cash, Bank, or UPI accounts.", 'mode': 'local'}
        lines = [f"Your total liquidity across {len(ctx['accounts'])} accounts is {c}{ctx['total_balance']:,.2f}:"]
        for a in ctx['accounts']:
            lines.append(f"• {a['name']} ({a['account_type']}): {c}{a['balance']:,.2f}")
        return {'reply': '\n'.join(lines), 'mode': 'local'}

    # Intent 2: Unusual / spike / anomaly expenses
    if any(k in ql for k in ('unusual', 'spike', 'anomaly', 'weird', 'high expense', 'overspend')):
        unusual = pred['unusual_expenses']
        lines = []
        if unusual:
            lines.append("Here are the largest unusual expenses detected compared to your category averages:")
            for u in unusual[:4]:
                lines.append(f"• {u['title']} ({u['category']}, {u['date']}): {c}{u['amount']:,.2f} — {u['ratio']}x your usual {c}{u['category_avg']:,.2f}")
        else:
            lines.append("No major unusual single-transaction spikes were detected recently.")
        if comp['categories']:
            top = comp['categories'][0]
            lines.append(f"\nTop spending category this month: {top['category']} ({c}{top['amount_b']:,.2f}).")
        return {'reply': '\n'.join(lines), 'mode': 'local'}

    # Intent 3: Prediction / forecast / next month
    if any(k in ql for k in ('predict', 'forecast', 'next month', 'estimate', 'month-end', 'month end')):
        lines = [
            f"Expense & Balance Forecast for {pred['next_month_label']}:",
            f"• Predicted Next Month Expenses: {c}{pred['predicted_next_expense']:,.2f}",
            f"• Expected Next Month Income: {c}{pred['predicted_next_income']:,.2f}",
            f"• Projected Net Monthly Surplus: {c}{pred['predicted_next_month_net']:,.2f}",
            f"• Current Daily Burn Rate: {c}{pred['daily_burn_rate']:,.2f}/day (projected month-end balance: {c}{pred['predicted_month_end_balance']:,.2f})",
        ]
        if pred['category_predictions']:
            top = pred['category_predictions'][0]
            lines.append(f"• Highest projected category: {top['category']} (~{c}{top['predicted_next']:,.2f})")
        return {'reply': '\n'.join(lines), 'mode': 'local'}

    # Intent 4: Saving suggestions / advice / tips
    if any(k in ql for k in ('save', 'saving', 'tip', 'advice', 'reduce', 'cut', 'improve')):
        tips = [f"Personalized Saving Recommendations for {ctx['current_month_label']}:"]
        if sb['income'] > 0:
            tips.append(f"• Current savings rate: {sb['savings_rate']}% ({c}{sb['savings']:,.2f} retained this month).")
        top_cats = [x for x in pred['category_predictions'] if x['current_month'] > 0][:3]
        for cat in top_cats:
            cut_15 = round(cat['current_month'] * 0.15, 2)
            tips.append(f"• Trimming {cat['category']} by 15% saves ~{c}{cut_15:,.2f}/month.")
        if ctx['savings_goals']:
            g = ctx['savings_goals'][0]
            rem = max(0.0, g['target_amount'] - g['current_amount'])
            tips.append(f"• Next goal '{g['name']}' needs {c}{rem:,.2f} more by {g['target_date']}.")
        if len(tips) == 1:
            tips.append("• Record a few income and expense entries first so I can calculate category-specific saving opportunities.")
        return {'reply': '\n'.join(tips), 'mode': 'local'}

    # Intent 5: Recurring / upcoming bills
    if any(k in ql for k in ('recurring', 'bill', 'upcoming', 'due', 'subscription', 'rent')):
        if not ctx['upcoming_recurring']:
            return {'reply': 'You have no active upcoming recurring payments scheduled.', 'mode': 'local'}
        lines = ["Upcoming scheduled recurring payments:"]
        for r in ctx['upcoming_recurring']:
            lines.append(f"• {r['title']} ({r['type'].capitalize()}, {r['frequency']}): {c}{r['amount']:,.2f} due on {r['next_due_date']}")
        return {'reply': '\n'.join(lines), 'mode': 'local'}

    # Intent 6: Compare months
    if any(k in ql for k in ('compare', 'last month', 'previous month', 'difference', 'vs')):
        lines = [
            f"Comparison: {comp['label_a']} vs {comp['label_b']}:",
            f"• Expenses: {c}{sa['expense']:,.2f} -> {c}{sb['expense']:,.2f} ({comp['expense_change_pct']:+.1f}%)",
            f"• Income: {c}{sa['income']:,.2f} -> {c}{sb['income']:,.2f} ({comp['income_change_pct']:+.1f}%)",
            f"• Net Savings Change: {c}{comp['savings_diff']:+,.2f} ({comp['savings_rate_diff']:+.1f} pts)",
        ]
        return {'reply': '\n'.join(lines), 'mode': 'local'}

    # Default: Comprehensive spending summary
    lines = [
        f"Financial Summary for {ctx['current_month_label']}:",
        f"• Income: {c}{sb['income']:,.2f} | Expenses: {c}{sb['expense']:,.2f} | Net: {c}{sb['savings']:,.2f} ({sb['savings_rate']}% savings rate)",
        f"• Total Liquidity Across Accounts: {c}{ctx['total_balance']:,.2f}",
        f"• Month-over-Month Expense Change: {comp['expense_change_pct']:+.1f}% vs {comp['label_a']}",
        f"• Predicted Next Month Expenses: {c}{pred['predicted_next_expense']:,.2f}",
    ]
    if pred['category_predictions']:
        top3 = ', '.join(f"{x['category']} ({c}{x['current_month']:,.0f})" for x in pred['category_predictions'][:3])
        lines.append(f"• Top Categories: {top3}")
    return {'reply': '\n'.join(lines), 'mode': 'local'}


# ==========================================
# FINANCIAL HEALTH SCORE & ADMIN ANALYTICS
# ==========================================

def compute_financial_health_score(db, user_id):
    """Compute a transparent 0-100 Financial Health Score across 4 pillars."""
    curr_m = date.today().strftime('%Y-%m')
    row = db.execute("""
        SELECT
            COALESCE(SUM(CASE WHEN type = 'income' AND strftime('%Y-%m', date) = ? THEN amount ELSE 0 END), 0) AS m_inc,
            COALESCE(SUM(CASE WHEN type = 'expense' AND strftime('%Y-%m', date) = ? THEN amount ELSE 0 END), 0) AS m_exp
        FROM transactions WHERE user_id = ?
    """, (curr_m, curr_m, user_id)).fetchone()

    m_inc = row['m_inc']
    m_exp = row['m_exp']
    liquidity = get_total_liquidity(db, user_id)

    # Pillar 1: Savings Rate (0-35 pts)
    if m_inc > 0:
        sav_rate = max(0.0, (m_inc - m_exp) / m_inc)
        sav_pts = round(min(35.0, (sav_rate / 0.30) * 35.0), 1)
        sav_note = f"{round(sav_rate * 100, 1)}% monthly savings rate"
    else:
        sav_pts = 0.0
        sav_note = "Add income to score savings rate"

    # Pillar 2: Budget Discipline (0-25 pts)
    budget_amt = db.execute(
        "SELECT COALESCE(SUM(amount), 0) AS b FROM budgets WHERE user_id = ? AND month = ?",
        (user_id, curr_m)
    ).fetchone()['b']
    if budget_amt > 0:
        ratio = m_exp / budget_amt
        if ratio <= 0.85:
            bud_pts = 25.0
        elif ratio <= 1.0:
            bud_pts = 18.0
        else:
            bud_pts = max(5.0, round(25.0 - (ratio - 1.0) * 25.0, 1))
        bud_note = f"{round(ratio * 100, 1)}% of monthly budget used"
    else:
        bud_pts = 12.0 if m_exp > 0 else 0.0
        bud_note = "Set monthly category budgets for full score"

    # Pillar 3: Liquidity Buffer (0-25 pts)
    if liquidity > 0 and m_exp > 0:
        months_cover = liquidity / m_exp
        liq_pts = round(min(25.0, (months_cover / 3.0) * 25.0), 1)
        liq_note = f"{round(months_cover, 1)} months expense coverage"
    elif liquidity > 0:
        liq_pts = 20.0
        liq_note = "Positive net liquidity"
    else:
        liq_pts = 0.0
        liq_note = "Build positive account reserve"

    # Pillar 4: Savings Goals Progress (0-15 pts)
    g_row = db.execute("""
        SELECT COALESCE(SUM(current_amount), 0) AS saved,
               COALESCE(SUM(target_amount), 0) AS target
        FROM savings_goals WHERE user_id = ?
    """, (user_id,)).fetchone()
    if g_row['target'] > 0:
        goal_ratio = min(1.0, g_row['saved'] / g_row['target'])
        goal_pts = round(goal_ratio * 15.0, 1)
        goal_note = f"{round(goal_ratio * 100, 1)}% toward savings goals"
    else:
        goal_pts = 5.0 if liquidity > 0 else 0.0
        goal_note = "Create savings goals to track milestones"

    total = int(round(min(100.0, sav_pts + bud_pts + liq_pts + goal_pts)))
    if total >= 85:
        grade, label, color = 'A+', 'Excellent Financial Health', '#059669'
    elif total >= 70:
        grade, label, color = 'A', 'Strong & Balanced', '#10b981'
    elif total >= 55:
        grade, label, color = 'B', 'Stable Progress', '#d4af37'
    elif total >= 35:
        grade, label, color = 'C', 'Needs Budget Attention', '#d97706'
    else:
        grade, label, color = 'D', 'Getting Started / At Risk', '#e11d48'

    return {
        'score': total,
        'grade': grade,
        'label': label,
        'color': color,
        'pillars': [
            {'name': 'Savings Rate', 'points': sav_pts, 'max': 35, 'note': sav_note},
            {'name': 'Budget Discipline', 'points': bud_pts, 'max': 25, 'note': bud_note},
            {'name': 'Liquidity Buffer', 'points': liq_pts, 'max': 25, 'note': liq_note},
            {'name': 'Goal Progress', 'points': goal_pts, 'max': 15, 'note': goal_note},
        ],
    }


def get_admin_dashboard_data(db, search_q=''):
    """Aggregate platform-wide metrics, user directory, and audit logs for admins."""
    kpis = db.execute("""
        SELECT
            (SELECT COUNT(*) FROM users) AS total_users,
            (SELECT COUNT(*) FROM users WHERE is_active = 1) AS active_users,
            (SELECT COUNT(*) FROM users WHERE role = 'admin') AS admin_users,
            (SELECT COUNT(*) FROM transactions) AS total_transactions,
            (SELECT COALESCE(SUM(CASE WHEN type = 'income' THEN amount ELSE 0 END), 0) FROM transactions) AS total_income_vol,
            (SELECT COALESCE(SUM(CASE WHEN type = 'expense' THEN amount ELSE 0 END), 0) FROM transactions) AS total_expense_vol,
            (SELECT COUNT(*) FROM accounts) AS total_accounts,
            (SELECT COUNT(*) FROM account_transfers) AS total_transfers,
            (SELECT COUNT(*) FROM import_history) AS total_imports,
            (SELECT COUNT(*) FROM budgets) AS total_budgets,
            (SELECT COUNT(*) FROM savings_goals) AS total_goals
    """).fetchone()

    user_sql = """
        SELECT
            u.id, u.username, u.email, u.full_name, u.currency, u.role, u.is_active, u.created_at,
            COUNT(DISTINCT a.id) AS account_count,
            COUNT(DISTINCT t.id) AS tx_count,
            COALESCE(SUM(CASE WHEN t.type = 'income' THEN t.amount ELSE 0 END), 0) AS total_income,
            COALESCE(SUM(CASE WHEN t.type = 'expense' THEN t.amount ELSE 0 END), 0) AS total_expense
        FROM users u
        LEFT JOIN accounts a ON a.user_id = u.id
        LEFT JOIN transactions t ON t.user_id = u.id
    """
    params = []
    if search_q:
        user_sql += " WHERE u.username LIKE ? OR u.full_name LIKE ? OR u.email LIKE ?"
        like = f"%{search_q}%"
        params.extend([like, like, like])
    user_sql += " GROUP BY u.id ORDER BY u.created_at DESC, u.id DESC"
    users = db.execute(user_sql, params).fetchall()

    top_categories = db.execute("""
        SELECT category, SUM(amount) AS total, COUNT(id) AS cnt
        FROM transactions
        WHERE type = 'expense'
        GROUP BY category
        ORDER BY total DESC
        LIMIT 8
    """).fetchall()

    recent_activity = db.execute("""
        SELECT al.*, u.username
        FROM activity_log al
        JOIN users u ON u.id = al.user_id
        ORDER BY al.created_at DESC, al.id DESC
        LIMIT 25
    """).fetchall()

    recent_imports = db.execute("""
        SELECT ih.*, u.username
        FROM import_history ih
        JOIN users u ON u.id = ih.user_id
        ORDER BY ih.created_at DESC, ih.id DESC
        LIMIT 15
    """).fetchall()

    return {
        'kpis': kpis,
        'users': users,
        'top_categories': top_categories,
        'recent_activity': recent_activity,
        'recent_imports': recent_imports,
    }


def suggest_category_from_text(text, tx_type='expense'):
    t = str(text or '').lower()
    if tx_type == 'income':
        if any(k in t for k in ('salary', 'payroll', 'stipend')):
            return 'Salary'
        if any(k in t for k in ('cashback', 'reward', 'refund')):
            return 'Cashback'
        if any(k in t for k in ('freelance', 'client', 'project')):
            return 'Freelancing'
        if any(k in t for k in ('business', 'consult')):
            return 'Business'
        return 'Other income'
    if any(k in t for k in ('mart', 'grocery', 'food', 'cafe', 'coffee', 'bistro', 'swiggy', 'zomato', 'restaurant', 'dairy')):
        return 'Food'
    if any(k in t for k in ('power', 'electric', 'water', 'fiber', 'wifi', 'broadband', 'bill', 'bescom', 'gas', 'rent')):
        return 'Utilities and Bills'
    if any(k in t for k in ('recharge', 'jio', 'airtel', 'vi ', 'prepaid')):
        return 'Mobile Recharge'
    if any(k in t for k in ('metro', 'uber', 'ola', 'cab', 'petrol', 'fuel', 'rail', 'bus', 'flight')):
        return 'Transportation'
    if any(k in t for k in ('pharmacy', 'clinic', 'hospital', 'doctor', 'apollo', 'med', 'dental')):
        return 'Healthcare'
    if any(k in t for k in ('book', 'course', 'exam', 'tuition', 'college', 'school', 'udemy')):
        return 'Education'
    if any(k in t for k in ('movie', 'netflix', 'hotstar', 'spotify', 'cinema', 'game')):
        return 'Entertainment'
    if any(k in t for k in ('shop', 'store', 'amazon', 'flipkart', 'mall', 'clothes', 'shoes')):
        return 'Shopping'
    return 'Other expenses'


