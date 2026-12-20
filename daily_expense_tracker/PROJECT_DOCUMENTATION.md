# Daily Expense Tracker Pro — Smart Finance Management System

## Project Overview
A full-stack personal and administrative financial management platform built with **Python Flask**, **SQLite3**, **Chart.js**, **FullCalendar.js**, and **ReportLab**.

## Key Implemented Modules
1. **Multi-Account & Bank Logo Management (`/accounts`)**: Cash, Bank Accounts (HDFC, SBI, ICICI, Axis, Kotak, PNB, BOB, Canara), UPI (GPay, PhonePe, Paytm), Wallets, and Credit Cards with brand logos, masked last-4 digits, live balances, and internal transfers excluded from income/expense totals.
2. **Executive Dashboard & Financial Health Score (`/dashboard`)**: Live KPIs, Bank/Wallet cards, 0–100 Financial Health Score across 4 pillars, Upcoming Payments, Smart Insights, and 6-month Chart.js trends.
3. **Monthly Expense Comparison (`/comparison`)**: Side-by-side comparison of any two months with percentage deltas, savings improvement, and grouped category chart.
4. **Excel (`.xlsx`) & CSV Bulk Import (`/import`)**: Spreadsheet upload, validation preview, duplicate detection, sample template download, and audit history.
5. **Interactive Financial Calendar (`/calendar`)**: FullCalendar.js visualization of income, expenses, daily spend totals, and upcoming recurring payment due dates.
6. **Expense Prediction & Unusual Spending Detection (`/predictions`)**: Weighted historical forecast, projected month-end balance, daily burn rate, and outlier detection.
7. **AI Financial Assistant (`/assistant`)**: Natural-language Q&A backed by live SQLite data (with optional `GEMINI_API_KEY` REST integration).
8. **Executive PDF & Data Exports (`/reports/pdf`, `/transactions/export`, `/transactions/export/pdf`, `/profile/export-backup`)**.
9. **Admin Control Center (`/admin`)**: Role-Based Access Control (`admin` vs `user`), platform-wide KPIs, user role/status management, password reset, global audit logs, and broadcast announcements.

## Default Demo Credentials
- **Standard User:** `demo` / `password123` (or 1-click Demo button)
- **Administrator:** `admin` / `admin123` (or 1-click Admin Demo button)

## ER Diagram
```mermaid
erDiagram
    USERS ||--o{ ACCOUNTS : owns
    USERS ||--o{ TRANSACTIONS : records
    USERS ||--o{ ACCOUNT_TRANSFERS : initiates
    USERS ||--o{ BUDGETS : sets
    USERS ||--o{ SAVINGS_GOALS : tracks
    USERS ||--o{ RECURRING_PAYMENTS : schedules
    USERS ||--o{ IMPORT_HISTORY : uploads
    USERS ||--o{ FINANCIAL_INSIGHTS : receives
    ACCOUNTS ||--o{ TRANSACTIONS : holds
    ACCOUNTS ||--o{ ACCOUNT_TRANSFERS : source_or_dest
```

## Level-1 Data Flow Diagram (DFD)
```mermaid
flowchart LR
    U[User / Admin] -->|Auth & CSRF Token| A[Flask Auth & RBAC Layer]
    U -->|Income, Expense, Transfer| B[Transaction & Wallet Engine]
    U -->|CSV / XLSX File| C[Import Validator & Dedup]
    B --> D[(SQLite3 Database)]
    C --> D
    D --> E[Comparison & Prediction Engine]
    D --> F[Calendar & Health Score]
    E --> G[Dashboard, Charts & AI Assistant]
    F --> G
    D -->|ReportLab / CSV| H[PDF & CSV Export Service]
```

## Security & Validation Controls
- Werkzeug salted password hashing (`generate_password_hash` / `check_password_hash`)
- Session CSRF token verification on all state-changing `POST` requests
- `HttpOnly` & `SameSite=Lax` session cookies + 5 MB file upload limit
- Strict user isolation (`WHERE user_id = ?`) and `@admin_required` RBAC guards
- Server-side positive amount, valid ISO date, and duplicate checks
