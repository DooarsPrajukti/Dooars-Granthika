# 📚 Dooars Granthika — Library Management System

A multi-tenant, SaaS-ready Library Management System built with **Django 6.0.2**, designed for institutional, government-rural, and government-urban libraries. Each library operates in a fully isolated environment with its own configurable rules, member roles, fine policies, and subscription plan.



---

## 📸 Screenshots

| Dashboard | Book Catalogue | Members Management |
|-----------|----------------|----------------|
| *![alt text](Readme_imgs/image.png)* | *![alt text](Readme_imgs/image-1.png)* | *![alt text](Readme_imgs/image-2.png)* |

| Issue Book | Transactions | Reports |
|------------|-----------------|---------|
| *![alt text](Readme_imgs/image-3.png)* | *![alt text](Readme_imgs/image-6.png)* | *![alt text](Readme_imgs/image-5.png)* |

| Subscription | Finance Overview | Settings |
|------------|-----------------|---------|
| *![alt text](Readme_imgs/image-7.png)* | *![alt text](Readme_imgs/image-4.png)* | *![alt text](Readme_imgs/image-8.png)* |
---

## 🚀 Features at a Glance

| Module | Highlights |
|---|---|
| 🏛 Library Management | Multi-tenant onboarding, Indian Library Types catalogue (`Library.INSTITUTE_TYPE_CHOICES`), auto-detected Country → State → District cascading dropdowns, auto-generated library codes |
| 🔐 Passwordless OTP Auth | Email-OTP registration & login: Company/Board/Staff sign in strictly with auto-generated **Employee ID (`EMP-...`) + Email OTP**; Library Admins & Students sign in strictly with **User ID + Email OTP** via unified **Sign In** or **Admin** login |
| 👑 Superuser, Roles & Staff Control | CEO / Founder self-registration (auto-generated Employee ID), 23 blueprint default roles (`superuser/default_roles.py`) + custom roles, Co-Founder counted in Staff, Staff Photo & ID Proof uploads, separate `/staff/login/`, granular permission flags |
| 🎨 Branding & Content CMS | Main-admin control over app name, version, uploaded logo (`/site-logo/`), and Home / About / Contact copy (`SiteSettings`) |
| 📊 Validated Revenue & Analytics | Monthly Revenue charts computed strictly from verified `BillingTransaction` data (no fake fallback charts) + 13 tenant-scoped report functions |
| 💳 Flexible Subscriptions | Unrestricted access for all customer features while zero company plans exist; strict per-library feature & quota enforcement once plans are published |
| 📖 Book Catalogue | ISBN tracking, cover images, multi-language, Excel import/export |
| 📦 Copy Tracking | Physical copy IDs, borrow/return lifecycle, stock dashboard |
| 🧑‍🎓 Members, Portals & Pre-Bookings | Student / Teacher / Member dashboards via unified **Sign In**, specific library branding, classrooms, study materials, book pre-booking for Students, Teachers & Members, active-only onboarding & clearance workflow |
| 🔔 Admin Notifications & Pre-Booking Queue | Real-time Library Admin **Book Pre-Bookings Queue** on Dashboard, top Notification Bar, interactive Notification Bell Icon, and dedicated `/dashboard/notifications/` alert page |
| 📤 Transactions | Issue, return, renew, lost-book marking, pre-booking auto-fulfillment & queue promotion, full audit trail |
| 💰 Fines | Auto-calculated, background sync, payment tracking |
| 📊 Reports | 13 tenant-scoped report functions, CSV/Excel export |
| 📜 Clearance PDF | ReportLab-generated clearance certificate per member |
| 📧 Notifications | 25 transactional email functions with anti-spam domain validation & aligned headers + WhatsApp Business mirroring |
| 💳 Subscriptions | Basic → Enterprise plans, 30-day trial, SaaS superuser panel & Razorpay checkout support |
| 🖥 Desktop Wrapper | Optional Electron desktop runtime (`package.json` / `electron/`) |

---

## 🔄 Core Workflows

### 1. Passwordless OTP Registration, Login & Onboarding

All accounts across the platform authenticate using **Email OTP** (one-time verification code via `core.otp_service`, stored hashed in `core.OTPVerification`), cleanly separating **Company IDs (`Employee ID`)** from **Customer IDs (`User ID`)**:

```
Library Registration (/authentication/sign_up/)
        │
        ▼
Fill registration form (library name, Indian library type category,
email, auto-detected Country → State → District cascading selects)
        │
        ▼
Request & verify 6-digit Email OTP
        │
        ▼
Account created → Library Code (DG-XXXX) & User ID generated
→ Registration Confirmation Email sent (with User ID & Library Code)
        │
        ▼
First login (/authentication/admin_login/ or /authentication/sign_in/ strictly via User ID + Email OTP)
→ Login Confirmation Email sent → Redirected to /authentication/library_setup/
        │
        ├── Step 1: Configure borrowing rules (fine rate, loan period, grace period)
        ├── Step 2: Set member borrow limits (student / teacher / general)
        ├── Step 3: Choose timezone and working days
        └── Step 4: Setup complete → Dashboard unlocked
```

Passwordless authentication by audience:

- **Public Homepage & Header**: Displays **Sign In** (`/authentication/sign_in/`) and **Admin** (`/authentication/admin_login/`). Library registration (**Sign Up**) is placed inside the **Admin** login page.
- **Admin Login (`/authentication/admin_login/`)**: Library administrators log in strictly with their **User ID + Email OTP** (Email IDs and Library Codes are not accepted).
- **Unified Sign In (`/authentication/sign_in/`)**: Single login entry point that routes Students, Teachers, General Members, and Library Admins to their respective workspace according to the ID entered. **Library Admins** and **Students** must sign in strictly with **User ID + Email OTP**; **Teachers** and **General Members** may sign in using their User ID or unique Email ID + Email OTP. Portal dashboards display the member's specific Library name and uploaded logo.
- **Dooars-Granthika Login (`/superuser/login/` & `/superuser/register/`)**: Accessible from the `Dooars-Granthika Login` button in the Contact section of the footer. Main CEO / Founder serves as the `Founder / Main Admin` account (no duplicate staff record required), self-registers via Email OTP with an auto-generated **Employee ID** (`EMP-XXXXXX`), and signs in strictly using **Employee ID + Email OTP**.
- **Company Staff & Board Login (`/staff/login/` or `/superuser/staff/login/`)**: Co-Founders, CTO/CFO/COO/CMO, Leads, Executives, Designers, and Interns log in strictly with their auto-generated **Employee ID (`EMP-XXXXXX`) + Email OTP** (Email ID and User ID are not accepted), governed by `can_access_portal` and `access_permissions`. Staff profiles also support Photo & ID Proof uploads.

### Book Pre-Bookings & Library Admin Notifications

- **Students, Teachers & General Members** can browse the catalog and place **Book Pre-Bookings** from their portal.
- Every new pre-booking, queue promotion on book return, or cancellation triggers an in-app **Library Admin Notification**:
  - **Top Notification Bar** (`site-notif-bar`) across admin dashboard pages showing unread pre-booking alerts.
  - **Notification Bell Icon & Dropdown** in the Dashboard topbar with unread badge and quick mark-read action.
  - **Notifications Page (`/dashboard/notifications/`)** & Sidebar badge with filter tabs (`All`, `Unread`, `Pre-Booking Alerts`) and direct **Issue Book** / **Mark Ready** / **Cancel** controls.
  - **Book Pre-Bookings Queue (`#prebookings-section`)** and **Recent Activity** right on the Admin Dashboard (`/dashboard/`).

Every successful registration sends a confirmation email containing the account's **Employee ID** (company/board) or **User ID** (libraries/members), and every successful login sends a **Login Confirmation Email** to the account email address.

A unique library code (`DG-XXXX`) is auto-generated at registration and can be regenerated via AJAX from the setup page. All settings sub-records — rules, member config, security, notifications, appearance, and subscription — are created automatically the moment the library account is saved.

---

### 2. Book Issue Workflow

```
Staff opens Issue Book page
        │
        ▼
Search member by name / ID  (AJAX autocomplete)
        │
        ▼
Search book by title / ISBN  (AJAX autocomplete)
        │
        ▼
System checks:
  ├── Is member active? (not blocked / expired)
  ├── Is member within borrow limit for their role?
  └── Is an available copy of this book in stock?
        │
        ▼  (all checks pass)
Select a specific physical copy
(auto-selected if only one available)
        │
        ▼
Confirm issue date → Transaction record created
  • Copy status flipped to Borrowed
  • Transaction ID auto-generated (e.g. DGDOOTR2648392071)
  • Fine rate snapshotted from current library rules
        │
        ▼
Email + WhatsApp notification sent to member
```

---

### 3. Book Return Workflow

```
Staff searches for the transaction
(by member name, member ID, or book title)
        │
        ▼
Select return condition: Good / Fair / Damaged / Lost
        │
        ▼
System calculates fine:

  effective_days = max(0, overdue_days − grace_period)
  fine = (effective_days × fine_rate) + damage_charge

        │
        ├── Fine = ₹0 ──────────────────────────────────────────────────┐
        │                                                                │
        └── Fine > ₹0                                                   │
              │                                                          │
              ├── Collect now? ─── Fine marked Paid immediately ────────┤
              │                                                          │
              └── Collect later ── Fine row saved as Unpaid             │
                                   (picked up by fine sync daemon)      │
                                                                        ▼
                                               Copy status → Available
                                               Transaction → Returned / Overdue Settled
                                               Email + WhatsApp sent to member
```

---

### 4. Fine Sync Daemon (Background Process)

A background thread starts automatically when the server boots and runs every 60 seconds across all libraries on the platform.

```
Every 60 seconds (for each library):
        │
        ├── Step 1 — Flip statuses
        │     Any issued transaction whose due date has passed
        │     → status updated to Overdue
        │
        ├── Step 2 — Upsert Fine rows  (skipped if auto_fine = OFF)
        │     For every Overdue or Issued transaction:
        │       effective_days = max(0, overdue_days − grace_period)
        │       amount = effective_days × live_fine_rate
        │       → Create Fine(TYPE_OVERDUE) if not exists
        │       → Update amount if Fine already exists and is Unpaid
        │       → Create Fine(TYPE_DAMAGE) if damage_charge > 0
        │
        ├── Step 3 — Auto-block members
        │     Any active member with ≥ 1 overdue loan
        │     → member status set to Blocked
        │
        ├── Step 4 — Auto-mark lost  (only if toggle ON in library rules)
        │     Transactions overdue > 60 days
        │     → status set to Lost
        │     → MissingBook record created
        │     → Fine(TYPE_LOST) created if auto_fine is also ON
        │
        └── Step 5 — Daily reminder emails
              Runs only between 11:00 AM – 11:00 PM, once per library per day
              Groups all unpaid fines by member
              → Sends one reminder email per affected member
```

---

### 5. Member Clearance Workflow

```
Member requests clearance
(all books returned, all fines paid)
        │
        ▼
Librarian verifies:
  ├── No active or overdue loans in the system
  └── No unpaid Fine rows linked to this member
        │
        ▼
Librarian marks member as Cleared
(records the clearing staff member + exact date)
        │
        ▼
System generates PDF clearance certificate
  • Certificate number:  INST / PREFIX / YEAR / SERIAL
  • Role-aware body text:
      Student → "Registration No. … has returned all library materials"
      Teacher → "Employee ID … working as [designation] … has returned all materials"
  • Optional digital audit footer showing who cleared the member and when
        │
        ▼
PDF streamed as HTTP download
Email confirmation sent to member
```

---

### 6. ID Generation — Two Schemes

The platform uses two complementary ID schemes depending on the context.

#### Book Copy ID  (14 characters — sequential, month-scoped, collision-safe)

```
Segment   Width   Example   Meaning
────────  ──────  ────────  ──────────────────────────────────────
DG          2     DG        System brand prefix
LIB3        3     DOO       First 3 chars of library name, uppercased
BK          2     BK        Module code for books
MM          2     03        Month of generation, zero-padded
YY          2     26        Last 2 digits of the year
SERIAL      3     001       Sequential number, resets to 001 each new month
────────  ──────  ────────────────────────────────────────────────
Total      14     DGDOOBK0326001
```

The serial counter is protected by a database-level `SELECT FOR UPDATE` lock on the prefix range, making bulk creation safe under concurrent load. The serial resets independently per month and year, so January 2026 and January 2027 maintain separate sequences.

#### Compact Random ID  (18 characters — cryptographically secure, used for members, transactions, fines)

```
Segment    Width   Example     Meaning
─────────  ──────  ──────────  ──────────────────────────────────────────
DG           2     DG          System brand prefix
LIB3         3     DOO         First 3 alphanumeric chars of library name
MODULE       2     ST          Entity code (see table below)
YY           2     26          Last 2 digits of the year
RANDOM       8     48392071    8-digit number generated by secrets module
─────────  ──────  ──────────────────────────────────────────────────────
Total       18     DGDOOST2648392071
```

Module codes:

| Code | Entity |
|---|---|
| BK | Book |
| ST | Student member |
| TC | Teacher member |
| GM | General member |
| TR | Transaction |
| FN | Fine |

The random component uses Python's `secrets.randbelow()` (CSPRNG — cryptographically secure). The first digit is never zero, giving a range of 10,000,000 – 99,999,999 (90 million possible values per prefix+year). Uniqueness is verified with a single indexed SELECT before returning the ID; up to 10 retries are attempted on the astronomically unlikely event of a collision. No sequence tables, no locks, and safe for concurrent bulk Excel imports.

---

## 🗂 Project Structure

**Installed apps:** `core`, `accounts`, `books`, `dashboards`, `members`, `transactions`, `reports`, `finance`, `subscriptions`, `superuser`, `portal`
*(A `staff` directory exists in the workspace template structure, while `portal` and `superuser` handle live user portals and company staff management.)*

```
Dooars-Granthika/
├── config/
│   ├── settings.py              Django 6.0.2 settings
│   │                            (SQLite active default via SQLITE_PATH/db.sqlite3;
│   │                             PostgreSQL & MySQL blocks ready for production)
│   └── urls.py                  Root URL dispatcher — mounts all 11 active app URLs + /staff/login/
│
├── core/                        Public website, CMS settings, OTP & messaging services
│   ├── models.py                ContactMessage, OTPVerification, SiteSettings
│   ├── views.py                 home, about, pricing, contact, privacy, terms, site_logo_view
│   ├── context_processors.py    site_settings (`site_cfg` global template context)
│   ├── otp_service.py           Channel-based OTP issuer, verifier & account resolvers
│   ├── id_generator.py          Centralised CSPRNG compact ID generator
│   ├── email_service.py         25 transactional email functions (anti-spam checks, background-threaded)
│   └── whatsapp_service.py      WhatsApp Business API (Meta Cloud API)
│
├── accounts/                    Library accounts & all settings
│   ├── models.py                Library, LibraryRuleSettings, MemberSettings,
│   │                            SecuritySettings, NotificationSettings,
│   │                            AppearanceSettings, Subscription
│   ├── views.py                 Email-OTP sign-in/sign-up, onboarding wizard, settings
│   └── utils.py                 Username & token generation helpers
│
├── portal/                      Member / Student / Teacher self-service portals
│   ├── models.py                Classroom, ClassroomEnrollment, StudyMaterial,
│   │                            BookPreBooking, PortalNotification
│   └── views.py                 Role OTP logins, dashboards, classrooms, materials, pre-bookings
│
├── books/                       Book catalogue & physical copy management
│   ├── models.py                Category, Book, BookCopy
│   ├── services.py              Sequential copy ID generation (SELECT FOR UPDATE)
│   ├── forms.py                 BookForm, ExcelImportForm
│   └── views.py                 CRUD, borrow/return, stock dashboard, import/export
│
├── members/                     Library patron management
│   ├── models.py                Member, Department, Course, AcademicYear, Semester
│   ├── forms.py                 Role-specific forms (student / teacher / general)
│   └── clearance_certificate.py ReportLab PDF clearance certificate generator
│
├── transactions/                Borrowing events & missing book tracking
│   ├── models.py                Transaction, MissingBook (tenant-scoped)
│   ├── forms.py                 IssueBookForm, ReturnBookForm, MarkFinePaidForm,
│   │                            MarkLostForm, AddPenaltyForm
│   └── fine_sync.py             Background daemon — overdue flip, fine upsert,
│                                auto-block, auto-mark-lost, daily reminder emails
│
├── finance/                     Fine records & payment tracking
│   └── models.py                Fine (overdue / damage / lost), payment tracking
│
├── reports/                     Analytics & data export
│   └── utils.py                 13 tenant-scoped report functions
│
├── subscriptions/               SaaS plan definitions & feature gating
│   ├── models.py                Plan (feature flags, limits), Subscription
│   └── features.py              Unrestricted launch mode until plans exist; strict per-library feature & quota enforcement once plans are published
│
├── superuser/                   Platform-level admin, Branding CMS, Staff & Technical Console
│   ├── models.py                Invoice, BillingTransaction, ActivityLog,
│   │                            StaffRole, StaffMember (with Photo & ID Proof), StaffTask
│   ├── default_roles.py         23 blueprint default roles + idempotent restore helper
│   ├── context_processors.py    staff_permissions (`staff_perms`, `staff_member`, `is_main_admin`)
│   └── views.py                 Employee-ID OTP auth, Staff OTP login, Branding CMS,
│                                Technical overview, validated revenue charts, staff media & access control
│
├── dashboards/                  Library portal dashboard
├── electron/                    Desktop wrapper (main.js, preload.js, launcher.py, splash.html)
├── templates/                   All HTML templates (Porcelain & Emerald-Teal Superuser/Staff UI)
├── static/                      CSS, JS (`location_cascade.js`, `admin.js`, etc.), images
├── package.json                 Electron desktop scripts (`npm start`, `npm run build`)
├── pyrefly.toml                 Static type-check configuration
└── .env                         Environment configuration (never commit this)
```

---

## 🔗 URL Map

| URL prefix | App | Purpose |
|---|---|---|
| `/` | `core` | Public website — home, about, pricing, contact, privacy, terms, `/site-logo/` |
| `/authentication/` | `accounts` | Email-OTP sign-in, sign-up, password/OTP recovery, settings, onboarding wizard |
| `/dashboard/` | `dashboards` | Library admin dashboard |
| `/books/` | `books` | Catalogue, borrow/return, stock dashboard, import/export |
| `/members/` | `members` | Member CRUD, clearance, ID card download |
| `/transactions/` | `transactions` | Issue, return, renew, mark lost, fine payment |
| `/finance/` | `finance` | Fine listing, waiver, payment recording |
| `/reports/` | `reports` | All analytics reports and CSV/Excel exports |
| `/subscriptions/` | `subscriptions` | Plan management & checkout |
| `/portal/` | `portal` | Student, Teacher, and Member OTP logins, classrooms, study materials, pre-bookings |
| `/staff/login/` | `superuser` | Dedicated Company Staff / Board Member Employee-ID + Email-OTP login |
| `/superuser/` | `superuser` | SaaS platform admin (`login/`, `register/`), libraries, billing, invoices, `branding-cms/`, `technical/`, staff photos & ID proofs, default/custom roles |
| `/admin/` | Django admin | Raw model admin panel |

---

## 📐 Data Model Relationships

### Library & Settings

Every `Library` record is automatically linked to six companion records the moment it is created (via Django `post_save` signal). No manual setup is required.

```
Library
  ├── LibraryRuleSettings    borrowing period, fine rate, grace period, renewal limit
  ├── MemberSettings         borrow limits by role, membership validity, self-registration
  ├── SecuritySettings       2FA, login lockout, multi-device login
  ├── NotificationSettings   email/SMS toggle per notification event
  ├── AppearanceSettings     dark mode, primary colour, compact view
  └── Subscription           active plan, start date, expiry date
```

### Books & Copies

```
Category ◄── Book ──► BookCopy (one row per physical copy)
               │          ├── Unique copy ID  (14 chars, e.g. DGDOOBK0326001)
               │          ├── Status: available / borrowed / lost / damaged
               │          └── borrowed_at and returned_at timestamps
               └── Cover image  (stored as binary blob, no media server needed)
```

### Members

```
Member
  ├── Role:             student | teacher | general
  ├── Status:           active | blocked | inactive
  ├── Clearance status: pending | cleared
  └── Linked taxonomy:  Department, Course, AcademicYear, Semester
```

### Transactions & Fines

```
Transaction (tenant-scoped — always linked to one Library)
  ├── Member ──► Book ──► BookCopy
  ├── Status:  issued → overdue → returned | overdue_settled | lost
  ├── Fine rate snapshotted at issue time
  │   (changing rules later does not affect existing transactions)
  └── Fine amount is a computed property — never stored on Transaction itself

Fine (tenant-scoped)
  ├── Linked to Transaction
  ├── Type:   overdue | damage | lost
  └── Status: unpaid | paid | waived

MissingBook (one-to-one with Transaction)
  └── Status: missing | lost | recovered
```

---

## 📊 Reports Available

All 13 reports are strictly tenant-scoped — a library can never see another library's data.

| Report | What it shows |
|---|---|
| Overview / KPIs | Total books, members, issued, overdue, fines collected and pending |
| Transaction report | Issues filtered by date range and status |
| Monthly trend | Month-by-month issue counts, suitable for line chart rendering |
| Book popularity | Issue counts per book, sorted highest to lowest |
| Most popular books | Top N titles by all-time borrow count |
| Least borrowed | Books never or rarely borrowed |
| Member report | Loans and unpaid fines per member, filterable by role and status |
| Top borrowers | Members with the most total loans |
| Fine report | Fines by date range and payment status |
| Fine summary | Aggregated paid / unpaid / waived totals for a given period |
| Overdue report | All currently overdue loans, sorted by oldest first |
| Inventory report | Full stock list with status per book |
| Stock summary | Available / low-stock / out-of-stock counts |

---

## 📧 Email Notifications

All emails dispatch in a background thread so they never delay a view response. Before sending, `core.email_service` validates recipient addresses/domains (`is_deliverable_recipient`) and applies aligned `From` / `Reply-To` headers without dead placeholder links to minimize spam flagging. WhatsApp Business mirrors key library events, and both channels use exception-swallowing wrappers so a notification failure never causes a server error.

| Event | Notification |
|---|---|
| Email OTP request | 6-digit verification code sent for registration or sign-in |
| Account registered (all roles) | Registration confirmation email containing **Employee ID** (company/CEO) or **User ID** (and Library Code for libraries) |
| Account login (all roles) | Login confirmation alert sent to the signed-in account email |
| Library registered (OTP-verified) | Passwordless onboarding summary & Library Code sent to librarian |
| First login | Welcome email |
| Password / account recovery | Recovery notice or reset link delivered by email |
| Member added / approved | Confirmation to member |
| Member reactivated | Reactivation notice to member |
| Member blocked | Block alert to member |
| Member cleared | Clearance confirmation to member |
| Overdue (manual trigger) | Overdue reminder to member |
| Member deleted | Deletion notice to member |
| Book issued | Issue confirmation to member |
| Book returned | Return confirmation with fine summary |
| Book renewed | Renewal confirmation |
| Book marked lost | Lost notice to member |
| Book recovered | Recovery notice to member |
| Book pre-booking available | Availability alert when a reserved book returns |
| Fine created | Fine notice to member |
| Fine payment recorded | Payment confirmation |
| Fine marked paid (admin) | Receipt to member |
| Daily fine reminder (auto) | Sent once per day per library, 11 AM–11 PM only |
| Membership nearing expiry | Renewal reminder |
| Company staff onboarded | Passwordless onboarding notice (login strictly via Employee ID + Email OTP; no plaintext password or User ID sent) |
| Portal member onboarded | Role portal access summary with dedicated **User ID** (`USR...`) for Email-OTP sign-in |

---

## ⚙️ Per-Library Settings

Every setting is configurable independently per library from the Settings dashboard.

| Section | Options |
|---|---|
| **Library Rules** | Late fine per day, borrowing period, max renewal count, grace period, lost-book charge formula, auto-fine toggle, auto-mark-lost toggle, advance booking toggle |
| **Member Settings** | Borrow limit by role (student / teacher / general), membership validity days, self-registration toggle, admin approval requirement, member ID download, profile edit permission |
| **Security** | Two-factor auth, login lockout after N failed attempts, forced password reset, login email notification, multi-device login |
| **Notifications** | Overdue email reminders, SMS reminders, monthly usage report, weekly database backup, daily activity summary |
| **Appearance** | Dark mode, compact view, dashboard animation, welcome message, primary colour |

---

## 💳 Subscription Plans

| Plan | Target |
|---|---|
| Basic | Small single-room libraries |
| Silver | Growing school or college libraries |
| Gold | Mid-size institutional libraries |
| Pro | Multi-branch or high-volume libraries |
| Enterprise | Government or university-scale deployments |

Plans control limits including max books, max members, max copies, staff seats, and feature flags such as reports, CSV/Excel export, SMS, API access, and custom branding. A 30-day trial subscription is created automatically at registration.

---

## 🛠 Installation & Setup

### Prerequisites
- Python 3.10+ (verified on Python 3.14)
- SQLite 3 (active local default), or PostgreSQL 14+ / MySQL 8+ for production
- `pip` or `uv`
- Node.js (optional, only for running/building the Electron desktop wrapper)

### Key Python Dependencies
- `django` 6.0.2
- `python-decouple` and `python-dotenv` — environment variable loading from `.env`
- `cryptography` — encrypted secrets/tokens
- `mysqlclient` and `psycopg2-binary` — optional MySQL / PostgreSQL drivers
- `whitenoise` — static file serving with compression
- `reportlab` — clearance certificate PDF generation
- `openpyxl` and `pillow` — Excel import/export and image handling
- `razorpay` — SaaS billing checkout integration

### Setup Steps
1. Clone the repository and create/activate a virtual environment (`.venv`).
2. Install Python dependencies via `pip install -r requirements.txt` (or `uv pip install -r requirements.txt`).
3. Create `.env` in the project root with your Django secret key, SMTP credentials, and optional billing/WhatsApp keys.
4. Run `python manage.py migrate` to apply all database migrations (creates `db.sqlite3` by default unless `SQLITE_PATH` or an external DB backend is configured).
5. Start the development server with `python manage.py runserver`.
6. Self-register the main platform admin (`CEO / Founder`) at `/superuser/register/` (or create one via `python manage.py createsuperuser`).
7. *(Optional Desktop Mode)* Run `npm install` and `npm start` to launch the Electron desktop wrapper (`electron/main.js`).

The fine sync daemon starts automatically in the background when the server boots — no separate process, Celery worker, or cron job is needed.

---

## 🌍 Environment Variables

| Variable | Description |
|---|---|
| `SECRET_KEY` / `SK` | Django secret key |
| `DEBUG` | `True` for development, `False` for production |
| `ALLOWED_HOSTS` | Comma-separated list of allowed hostnames |
| `SQLITE_PATH` | Optional custom path for the active SQLite database file |
| `DB_NAME`, `DB_USER`, `DB_PASSWORD`, `DB_HOST`, `DB_PORT` | Database connection details (when enabling PostgreSQL or MySQL in `config/settings.py`) |
| `EMAIL_HOST`, `EMAIL_PORT`, `EMAIL_USE_TLS`, `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD` | SMTP server credentials for Email OTP, confirmation, and notification emails |
| `DEFAULT_FROM_EMAIL` | Sender address for all outgoing emails |
| `SUPERUSER_REGISTRATION_KEY` | Optional shared key protecting `/superuser/register/` when set |
| `DG_OFFLINE_MODE`, `ALLOW_DEMO_CHECKOUT` | Offline desktop mode and demo subscription checkout flags |
| `WA_PHONE_NUMBER_ID`, `WA_ACCESS_TOKEN` | WhatsApp Business API credentials |
| `FINE_SYNC_INTERVAL` | Seconds between fine sync cycles (default: 60) |
| `FINE_DAILY_REMINDER` | Set to `False` to disable daily fine reminder emails globally |

> ⚠️ **Never commit `.env` to version control.** Add it to `.gitignore`.

---

## 🚢 Deployment

The project is configured for **Render** (`dooars-granthika.onrender.com`) or standard WSGI (`gunicorn`) hosting.

For any production deployment:

- Set `DEBUG = False` and add your domain to `ALLOWED_HOSTS` (with `SESSION_COOKIE_SECURE` / `CSRF_COOKIE_SECURE` enabled).
- Switch the `DATABASES` block in `config/settings.py` from the default SQLite setup to PostgreSQL or MySQL (both configuration blocks are present in `config/settings.py`).
- Configure valid SMTP credentials (`EMAIL_HOST`, `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD`, `DEFAULT_FROM_EMAIL`) so Email OTP verification and confirmation emails deliver reliably.
- WhiteNoise handles static file serving — no separate nginx config is needed for static assets.
- The fine sync daemon runs inside the Django process — no worker dyno or task queue required.

---

## 🧪 Running Tests

Run the test suite per app using Django's standard test runner:

- `python manage.py test` (runs the full 70+ test suite across all apps including `accounts`, `books`, `dashboards`, `finance`, `members`, `portal`, `subscriptions`, `superuser`)

---

## 📄 License

This project is proprietary software developed for **Dooars Granthika**. All rights reserved.

### Razorpay configuration

Set RAZORPAY_KEY_ID, RAZORPAY_KEY_SECRET, and RAZORPAY_WEBHOOK_SECRET in the project-root .env file. The platform environment credentials are used when a library does not have its own complete active Razorpay configuration; a library's active credentials take precedence. The key ID may be sent to Razorpay Checkout in the browser. The key secret and webhook secret stay server-side. Restart Django after changing .env.
