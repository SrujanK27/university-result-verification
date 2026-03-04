# University Examination Portal (Flask + Tailwind)

A full-stack demo portal with:
- Admin authentication (`ID + Password`)
- Student authentication (`USN + DOB`)
- Admin analytics dashboard with Chart.js
- Parent email trigger when student logs in
- Result PDF and service application PDF generation
- SQLite database seeded with 10 demo student records

## Project Structure

```text
University result verification/
+-- app/
¦   +-- app.py
¦   +-- static/
¦   ¦   +-- css/
¦   +-- templates/
¦       +-- base.html
¦       +-- index.html
¦       +-- admin_login.html
¦       +-- student_login.html
¦       +-- admin_dashboard.html
¦       +-- student_portal.html
+-- instance/
¦   +-- university_portal.db        # auto-created
+-- .env.example
+-- requirements.txt
+-- README.md
+-- src/
    +-- Main.java                    # existing file kept as-is
```

## Setup

1. Create and activate a virtual environment.
2. Install dependencies:

```bash
pip install -r requirements.txt
```

3. Configure environment variables (copy `.env.example` values into your shell).
4. Run app:

```bash
python app/app.py
```

Server: `http://127.0.0.1:5000`

## Demo Credentials

- Admin ID: `admin01`
- Admin Password: `Admin@123`
- Student sample: `USN=4VV21CS001`, `DOB=2003-01-14`

## Feature Notes

- Parent email runs in a background thread after successful student login.
- Email status is tracked in analytics (`success`/`failed`).
- If SMTP credentials are not configured, email attempts are marked failed and the app still works.
- CSRF token validation is enabled for login forms.
- Login attempts are rate-limited (`MAX_FAILED_ATTEMPTS` within `LOGIN_LOCKOUT_MINUTES`).
- PDF downloads are generated in memory per request (no persistent PDF files).
- Buttons available in student portal:
  - Download Result PDF
  - Apply for Photocopy (PDF form download)
  - Apply for Revaluation (PDF form download)
  - Logout

## Security/Runtime Config

```env
SESSION_COOKIE_SECURE=false
MAX_FAILED_ATTEMPTS=5
LOGIN_LOCKOUT_MINUTES=10
FLASK_DEBUG=false
```

## Database Tables

- `students`: 10 seeded demo records with USN, DOB, semester, SGPA/CGPA, marks, and parent email.
- `analytics`: login attempts, result views, and email send status.
- `applications`: photocopy/revaluation requests for analytics tracking.
