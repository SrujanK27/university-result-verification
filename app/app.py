import os
import sqlite3
import threading
from datetime import datetime, timedelta
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path
import re

import smtplib
from flask import (
    Flask,
    flash,
    g,
    current_app,
    redirect,
    render_template,
    request,
    send_file,
    session,
    url_for,
)
from fpdf import FPDF

BASE_DIR = Path(__file__).resolve().parent.parent
DB_PATH = BASE_DIR / "instance" / "university_portal.db"
DOB_PATTERN = re.compile(r"^\d{2}-\d{2}-\d{4}$")
SUBJECT_DETAILS = {
    "MAT501": ("Engineering Mathematics V", 100),
    "CSE502": ("Database Management Systems", 100),
    "CSE503": ("Operating Systems", 100),
    "CSE504": ("Computer Networks", 100),
    "CSE505": ("Software Engineering", 100),
}


def load_env_file():
    env_path = BASE_DIR / ".env"
    if not env_path.exists():
        return
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip("'").strip('"')
        os.environ.setdefault(key, value)


def create_app():
    load_env_file()
    app = Flask(__name__, instance_relative_config=True)
    smtp_user = os.getenv("SMTP_USER", "")
    app.config.update(
        SECRET_KEY=os.getenv("SECRET_KEY", "dev-secret-change-me"),
        ADMIN_ID=os.getenv("ADMIN_ID", "admin01"),
        ADMIN_PASSWORD=os.getenv("ADMIN_PASSWORD", "Admin@123"),
        SMTP_HOST=os.getenv("SMTP_HOST", "smtp.gmail.com"),
        SMTP_PORT=int(os.getenv("SMTP_PORT", "587")),
        SMTP_USER=smtp_user,
        SMTP_PASSWORD=os.getenv("SMTP_PASSWORD", ""),
        EMAIL_FROM=os.getenv("EMAIL_FROM", smtp_user or "noreply@university.edu"),
        HELPDESK_NUMBER=os.getenv("HELPDESK_NUMBER", "+1-800-555-0100"),
        PHOTOCOPY_PDF_PATH=os.getenv(
            "PHOTOCOPY_PDF_PATH",
            str(BASE_DIR / "app" / "static" / "forms" / "photocopy.pdf"),
        ),
        REVALUATION_PDF_PATH=os.getenv(
            "REVALUATION_PDF_PATH",
            str(BASE_DIR / "app" / "static" / "forms" / "revaluation.pdf"),
        ),
    )

    os.makedirs(app.instance_path, exist_ok=True)

    @app.before_request
    def before_request():
        g.db = get_db()

    @app.teardown_appcontext
    def close_db(_error):
        db = g.pop("db", None)
        if db is not None:
            db.close()

    @app.route("/")
    def home():
        return render_template("index.html")

    @app.route("/admin/login", methods=["GET", "POST"])
    def admin_login():
        if request.method == "POST":
            admin_id = request.form.get("admin_id", "").strip()
            password = request.form.get("password", "")

            status = "success" if (
                admin_id == app.config["ADMIN_ID"] and password == app.config["ADMIN_PASSWORD"]
            ) else "failed"
            log_event("admin_login_attempt", status)

            if status == "success":
                session.clear()
                session["role"] = "admin"
                session["admin_id"] = admin_id
                flash("Welcome to the Admin Dashboard.", "success")
                return redirect(url_for("admin_dashboard"))

            flash("Invalid admin credentials.", "error")

        return render_template("admin_login.html")

    @app.route("/student/login", methods=["GET", "POST"])
    def student_login():
        if request.method == "POST":
            usn = request.form.get("usn", "").strip().upper()
            dob_input = request.form.get("dob", "").strip()
            dob = normalize_dob(dob_input)

            if not dob:
                flash("DOB must be in dd-mm-yyyy format.", "error")
                return redirect(url_for("student_login"))

            student = query_one(
                "SELECT * FROM students WHERE usn = ? AND dob = ?",
                (usn, dob),
            )

            status = "success" if student else "failed"
            log_event("student_login_attempt", status, usn)

            if not student:
                flash("Invalid USN or Date of Birth.", "error")
                return redirect(url_for("student_login"))

            session.clear()
            session["role"] = "student"
            session["student_id"] = student["id"]
            log_event("student_login_success", "success", usn)
            trigger_parent_email(student)
            return redirect(url_for("student_portal"))

        return render_template("student_login.html")

    @app.route("/admin/dashboard")
    def admin_dashboard():
        if session.get("role") != "admin":
            return redirect(url_for("admin_login"))

        metrics = {
            "total_login_attempts": query_value(
                "SELECT COUNT(*) FROM analytics WHERE event_type IN ('admin_login_attempt', 'student_login_attempt')"
            ),
            "result_views": query_value(
                "SELECT COUNT(*) FROM analytics WHERE event_type = 'result_view'"
            ),
            "email_success": query_value(
                "SELECT COUNT(*) FROM analytics WHERE event_type = 'parent_email' AND status = 'success'"
            ),
            "email_failed": query_value(
                "SELECT COUNT(*) FROM analytics WHERE event_type = 'parent_email' AND status = 'failed'"
            ),
            "photocopy_count": query_value(
                "SELECT COUNT(*) FROM applications WHERE application_type = 'photocopy'"
            ),
            "revaluation_count": query_value(
                "SELECT COUNT(*) FROM applications WHERE application_type = 'revaluation'"
            ),
            "student_logins": query_value(
                "SELECT COUNT(*) FROM analytics WHERE event_type = 'student_login_success'"
            ),
            "parent_email_sends": query_value(
                "SELECT COUNT(*) FROM analytics WHERE event_type = 'parent_email' AND status = 'success'"
            ),
        }

        students = query_all(
            "SELECT usn, dob, student_name, semester, sgpa, result_status, parent_email FROM students ORDER BY usn"
        )

        return render_template("admin_dashboard.html", metrics=metrics, students=students)

    @app.route("/student/portal")
    def student_portal():
        if session.get("role") != "student":
            return redirect(url_for("student_login"))

        student = get_current_student()
        if not student:
            return redirect(url_for("student_login"))

        log_event("result_view", "success", student["usn"])
        marks = parse_mark_rows(student["marks_json"])

        return render_template(
            "student_portal.html",
            student=student,
            marks=marks,
            helpdesk=app.config["HELPDESK_NUMBER"],
        )

    @app.route("/student/download-result")
    def download_result_pdf():
        student = get_student_session_guard()
        if not student:
            return redirect(url_for("student_login"))

        pdf_path = build_result_pdf(student)
        return send_file(pdf_path, as_attachment=True, download_name=f"{student['usn']}_result.pdf")

    @app.route("/student/apply/<application_type>")
    def apply_service(application_type):
        student = get_student_session_guard()
        if not student:
            return redirect(url_for("student_login"))

        if application_type not in {"photocopy", "revaluation"}:
            flash("Invalid application type.", "error")
            return redirect(url_for("student_portal"))

        g.db.execute(
            "INSERT INTO applications (student_id, application_type, created_at) VALUES (?, ?, ?)",
            (student["id"], application_type, now_ts()),
        )
        g.db.commit()

        pdf_path = resolve_application_pdf(student, application_type)
        flash(f"{application_type.title()} application created.", "success")
        return send_file(
            pdf_path,
            as_attachment=True,
            download_name=f"{student['usn']}_{application_type}_application.pdf",
        )

    @app.route("/logout")
    def logout():
        session.clear()
        return redirect(url_for("home"))

    init_db()
    seed_demo_students()

    return app


def get_db():
    if "db" not in g:
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        g.db = conn
    return g.db


def query_all(sql, params=()):
    return get_db().execute(sql, params).fetchall()


def query_one(sql, params=()):
    return get_db().execute(sql, params).fetchone()


def query_value(sql, params=()):
    row = query_one(sql, params)
    return row[0] if row else 0


def now_ts():
    return datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")


def normalize_dob(value):
    if not DOB_PATTERN.fullmatch(value):
        return None
    try:
        dob_dt = datetime.strptime(value, "%d-%m-%Y")
    except ValueError:
        return None
    return dob_dt.strftime("%d-%m-%Y")


def parse_mark_rows(marks_json):
    rows = []
    for entry in marks_json.split(";"):
        parts = entry.split(",")
        if len(parts) < 2:
            continue
        code = parts[0]
        marks = parts[1]
        subject_name, max_marks = SUBJECT_DETAILS.get(code, ("Subject", 100))
        computed_grade = compute_grade(marks)
        rows.append(
            {
                "code": code,
                "subject_name": subject_name,
                "marks": marks,
                "max_marks": max_marks,
                "grade": computed_grade,
            }
        )
    return rows


def compute_grade(marks):
    try:
        score = int(str(marks).strip())
    except (TypeError, ValueError):
        return "NA"

    if score > 91:
        return "A+"
    if score > 81:
        return "A"
    if score > 71:
        return "B+"
    if score > 61:
        return "B"
    if score > 51:
        return "C+"
    if score > 35:
        return "C"
    return "F"


def init_db():
    conn = sqlite3.connect(DB_PATH)
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS students (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            usn TEXT UNIQUE NOT NULL,
            dob TEXT NOT NULL,
            student_name TEXT NOT NULL,
            parent_email TEXT NOT NULL,
            semester TEXT NOT NULL,
            cgpa REAL NOT NULL,
            sgpa REAL NOT NULL,
            result_status TEXT NOT NULL,
            marks_json TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS analytics (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            event_type TEXT NOT NULL,
            status TEXT NOT NULL,
            actor TEXT,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS applications (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            student_id INTEGER NOT NULL,
            application_type TEXT NOT NULL,
            created_at TEXT NOT NULL,
            FOREIGN KEY(student_id) REFERENCES students(id)
        );
        """
    )
    conn.commit()
    conn.close()


def seed_demo_students():
    conn = sqlite3.connect(DB_PATH)
    existing = conn.execute("SELECT COUNT(*) FROM students").fetchone()[0]
    has_requested_seed = conn.execute(
        "SELECT COUNT(*) FROM students WHERE usn = ? AND dob = ?",
        ("23CS033", "18-07-2007"),
    ).fetchone()[0]
    if existing >= 10 and has_requested_seed:
        conn.close()
        return

    conn.execute("DELETE FROM applications")
    conn.execute("DELETE FROM students")

    parent_emails = [
        "madhavcris7@gmail.com",
        "madhavmessi61@gmail.com",
        "srujank942@gmail.com",
        "srujankokati@gmail.com",
    ]
    student_names = [
        "Aarav Rao",
        "Diya Menon",
        "Kiran S",
        "Nisha Patel",
        "Rohan Das",
        "Sana Iqbal",
        "Tejas B",
        "Meera Joshi",
        "Yash Khanna",
        "Ananya Roy",
    ]
    grades = [
        (8.51, 8.72, "MAT501,89,A+;CSE502,84,A;CSE503,91,A+;CSE504,79,B+;CSE505,88,A"),
        (8.02, 8.21, "MAT501,81,A;CSE502,76,B+;CSE503,86,A;CSE504,73,B;CSE505,82,A"),
        (7.74, 7.93, "MAT501,75,B+;CSE502,71,B;CSE503,78,B+;CSE504,69,C+;CSE505,80,A"),
        (9.11, 9.34, "MAT501,94,O;CSE502,90,A+;CSE503,95,O;CSE504,88,A;CSE505,92,A+"),
        (6.85, 7.10, "MAT501,68,C+;CSE502,66,C+;CSE503,72,B;CSE504,64,C;CSE505,70,B"),
        (8.66, 8.88, "MAT501,87,A;CSE502,85,A;CSE503,90,A+;CSE504,83,A;CSE505,89,A+"),
        (7.41, 7.65, "MAT501,73,B;CSE502,70,B;CSE503,74,B;CSE504,68,C+;CSE505,76,B+"),
        (8.95, 9.04, "MAT501,90,A+;CSE502,88,A;CSE503,92,A+;CSE504,87,A;CSE505,89,A+"),
        (6.51, 6.70, "MAT501,64,C;CSE502,62,C;CSE503,69,C+;CSE504,60,C;CSE505,67,C+"),
        (8.31, 8.55, "MAT501,84,A;CSE502,82,A;CSE503,85,A;CSE504,80,A;CSE505,86,A"),
    ]

    start_dob = datetime.strptime("18-07-2007", "%d-%m-%Y")
    demo_students = []
    for i in range(10):
        usn = f"23CS{33 + i:03d}"
        dob = (start_dob + timedelta(days=i)).strftime("%d-%m-%Y")
        cgpa, sgpa, marks_json = grades[i]
        demo_students.append(
            (
                usn,
                dob,
                student_names[i],
                parent_emails[i % len(parent_emails)],
                "5",
                cgpa,
                sgpa,
                "PASS",
                marks_json,
            )
        )

    conn.executemany(
        """
        INSERT OR IGNORE INTO students
        (usn, dob, student_name, parent_email, semester, cgpa, sgpa, result_status, marks_json)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        demo_students,
    )
    conn.commit()
    conn.close()


def get_current_student():
    student_id = session.get("student_id")
    if not student_id:
        return None
    return query_one("SELECT * FROM students WHERE id = ?", (student_id,))


def get_student_session_guard():
    if session.get("role") != "student":
        return None
    return get_current_student()


def log_event(event_type, status, actor=None):
    db = get_db()
    db.execute(
        "INSERT INTO analytics (event_type, status, actor, created_at) VALUES (?, ?, ?, ?)",
        (event_type, status, actor, now_ts()),
    )
    db.commit()


def trigger_parent_email(student):
    app_ctx = current_app._get_current_object()

    def _send():
        with app_ctx.app_context():
            success = send_parent_email(student)
            log_event("parent_email", "success" if success else "failed", student["usn"])

    threading.Thread(target=_send, daemon=True).start()


def send_parent_email(student):
    from flask import current_app

    smtp_user = current_app.config["SMTP_USER"]
    smtp_password = current_app.config["SMTP_PASSWORD"]
    if not smtp_user or not smtp_password:
        return False

    marks = parse_mark_rows(student["marks_json"])
    rows = "".join(
        f"<tr>"
        f"<td style='padding:6px;border:1px solid #ddd'>{row['code']}</td>"
        f"<td style='padding:6px;border:1px solid #ddd'>{row['subject_name']}</td>"
        f"<td style='padding:6px;border:1px solid #ddd'>{row['marks']}</td>"
        f"<td style='padding:6px;border:1px solid #ddd'>{row['max_marks']}</td>"
        f"<td style='padding:6px;border:1px solid #ddd'>{row['grade']}</td>"
        f"</tr>"
        for row in marks
    )

    msg = MIMEMultipart("alternative")
    msg["Subject"] = f"Semester Result Notification - {student['student_name']} ({student['usn']})"
    msg["From"] = current_app.config["EMAIL_FROM"]
    msg["To"] = student["parent_email"]

    html = f"""
    <html><body>
      <h3>Official Semester Result</h3>
      <p>Dear Parent,</p>
      <p>Your ward <b>{student['student_name']}</b> has logged in and viewed the semester results.</p>
      <table style='border-collapse:collapse'>
        <tr>
          <th style='padding:6px;border:1px solid #ddd'>Code</th>
          <th style='padding:6px;border:1px solid #ddd'>Subject</th>
          <th style='padding:6px;border:1px solid #ddd'>Marks</th>
          <th style='padding:6px;border:1px solid #ddd'>Max</th>
          <th style='padding:6px;border:1px solid #ddd'>Grade</th>
        </tr>
        {rows}
      </table>
      <p>SGPA: <b>{student['sgpa']}</b> | CGPA: <b>{student['cgpa']}</b></p>
      <p>For support, contact helpdesk: <b>{current_app.config['HELPDESK_NUMBER']}</b></p>
    </body></html>
    """
    msg.attach(MIMEText(html, "html"))

    try:
        with smtplib.SMTP(current_app.config["SMTP_HOST"], current_app.config["SMTP_PORT"], timeout=15) as server:
            server.starttls()
            server.login(smtp_user, smtp_password)
            server.sendmail(msg["From"], [msg["To"]], msg.as_string())
        return True
    except Exception as exc:
        current_app.logger.exception("Parent email send failed: %s", exc)
        return False


def build_result_pdf(student):
    marks = parse_mark_rows(student["marks_json"])
    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("Helvetica", "B", 16)
    pdf.cell(0, 10, "University Examination Portal - Result", ln=1)
    pdf.set_font("Helvetica", "", 11)
    pdf.cell(0, 8, f"Name: {student['student_name']}", ln=1)
    pdf.cell(0, 8, f"USN: {student['usn']}", ln=1)
    pdf.cell(0, 8, f"Semester: {student['semester']}", ln=1)
    pdf.cell(0, 8, f"SGPA: {student['sgpa']}  CGPA: {student['cgpa']}  Status: {student['result_status']}", ln=1)
    pdf.cell(0, 8, f"Helpdesk: {current_app.config['HELPDESK_NUMBER']}", ln=1)
    pdf.ln(4)

    pdf.set_font("Helvetica", "B", 11)
    pdf.cell(25, 8, "Code", border=1)
    pdf.cell(75, 8, "Subject Name", border=1)
    pdf.cell(20, 8, "Marks", border=1)
    pdf.cell(20, 8, "Max", border=1)
    pdf.cell(20, 8, "Grade", border=1, ln=1)
    pdf.set_font("Helvetica", "", 11)

    for row in marks:
        pdf.cell(25, 8, row["code"], border=1)
        pdf.cell(75, 8, row["subject_name"], border=1)
        pdf.cell(20, 8, str(row["marks"]), border=1)
        pdf.cell(20, 8, str(row["max_marks"]), border=1)
        pdf.cell(20, 8, row["grade"], border=1, ln=1)

    output = BASE_DIR / "instance" / f"{student['usn']}_result.pdf"
    pdf.output(str(output))
    return output


def build_application_pdf(student, application_type):
    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("Helvetica", "B", 16)
    title = f"{application_type.title()} Registration Form"
    pdf.cell(0, 10, title, ln=1)

    pdf.set_font("Helvetica", "", 12)
    pdf.cell(0, 8, f"USN: {student['usn']}", ln=1)
    pdf.cell(0, 8, f"Student Name: {student['student_name']}", ln=1)
    pdf.cell(0, 8, f"Semester: {student['semester']}", ln=1)
    pdf.cell(0, 8, f"Generated On: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}", ln=1)
    pdf.ln(6)
    pdf.multi_cell(0, 8, "Declaration: I hereby request the university to process this application. I agree to all applicable rules and fees.")
    pdf.ln(10)
    pdf.cell(0, 8, "Student Signature: ______________________", ln=1)

    output = BASE_DIR / "instance" / f"{student['usn']}_{application_type}.pdf"
    pdf.output(str(output))
    return output


def resolve_application_pdf(student, application_type):
    custom_path = get_custom_application_pdf_path(application_type)
    if custom_path:
        return custom_path
    return build_application_pdf(student, application_type)


def get_custom_application_pdf_path(application_type):
    config_key = f"{application_type.upper()}_PDF_PATH"
    raw_path = current_app.config.get(config_key)
    if not raw_path:
        return None

    pdf_path = Path(raw_path)
    if not pdf_path.is_absolute():
        pdf_path = BASE_DIR / pdf_path

    if pdf_path.exists() and pdf_path.suffix.lower() == ".pdf":
        return pdf_path
    return None


app = create_app()


if __name__ == "__main__":
    app.run(debug=True)
