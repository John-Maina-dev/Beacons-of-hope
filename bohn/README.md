# Beacons of Hope Network (BoHN) — Web Platform & Operations Hub
Operating in Kisii County, Kenya.

## Architecture Highlights
- **Ultra-Modern Frontend UI/UX**: Tailwind CSS, Alpine.js, Swiper.js, Plus Jakarta Sans, Lucide Icons.
- **Dynamic Hero Slider**: Admin-managed homepage carousel via `HeroSlide` model.
- **Session Media Gallery & Lightbox**: Interactive filtering of ICT and Smart Agriculture field photos & videos with popup modal lightbox.
- **Custom Frontend Admin Command Center (`/dashboard/admin/`)**:
  - Overview KPIs: pending approvals, completed gifts, active trainees, unread messages, delivery rate.
  - User Management: One-click user approval with automated welcome email & notification, on-the-spot password reset link generation.
  - Homepage & Slider Manager: Add/reorder/toggle slides, edit site settings & urgent appeal banner.
  - Session Media Uploader: Drag-and-drop style upload for training sessions with program tagging.
  - Communications & SMTP: Target audience broadcast composer, email logs with "Resend Now", live SMTP configuration & test diagnostic.
  - Content & Applications Manager: Review trainee applications (Accept/Waitlist), volunteer applications, donation ledger, and transparency documents.
- **User & Beneficiary Portal (`/portal/`)**:
  - Split-screen registration and login.
  - Reassuring "Account Under Review by BoHN Admin" status page for pending users (`/accounts/pending/`).
  - Student & volunteer dashboard with enrolment tracking, learning resources, and notification center.
- **Dynamic Database Email Backend**:
  - Live SMTP server credentials loaded dynamically from database without server restart.
  - Fallback to safe console logging for development.
  - Complete logging into `EmailLog`.

## Quick Start & Login Credentials

### Activate and Run Server:
```powershell
cd bohn
.\venv\Scripts\Activate.ps1
python manage.py runserver
```
Site available at: **http://127.0.0.1:8000/**

### Pre-Configured Test Accounts (created via `seed_bohn`):
| Username | Password | Role | Approval Status | Purpose |
| :--- | :--- | :--- | :--- | :--- |
| **admin** | **Admin1234!** | Admin / Superuser | **Approved** | Access `/dashboard/admin/` Command Center |
| **trainee_kevin** | **Password123!** | Trainee | **Pending Review** | Test pending review screen & admin approval |
| **volunteer_sarah** | **Password123!** | Volunteer | **Approved** | Test User Portal (`/portal/`) |
| **partner_david** | **Password123!** | Partner | **Approved** | Test User Portal (`/portal/`) |

### Key URLs:
- Public Homepage: `http://127.0.0.1:8000/`
- Field Sessions Gallery: `http://127.0.0.1:8000/sessions/`
- Interactive Donation Portal: `http://127.0.0.1:8000/donate/`
- User Portal: `http://127.0.0.1:8000/portal/`
- Custom Admin Command Center: `http://127.0.0.1:8000/dashboard/admin/`
- User Registration: `http://127.0.0.1:8000/accounts/register/`
- Sign In: `http://127.0.0.1:8000/accounts/login/`

