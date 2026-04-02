import os
from datetime import datetime, timezone

from flask import Flask, request, jsonify
from flask_cors import CORS
from flask_sqlalchemy import SQLAlchemy
from flask_mail import Mail, Message
from dotenv import load_dotenv

load_dotenv()

# ─────────────────────────────────────────────────────────────
# App setup
# ─────────────────────────────────────────────────────────────
app = Flask(__name__)

app.config["SECRET_KEY"] = os.getenv("SECRET_KEY", "dev-secret-change-me")
app.config["SQLALCHEMY_DATABASE_URI"] = os.getenv("DATABASE_URL", "sqlite:///contacts.db")
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False

# Mail (optional — only used when MAIL_USERNAME is set)
app.config["MAIL_SERVER"]   = os.getenv("MAIL_SERVER", "smtp.gmail.com")
app.config["MAIL_PORT"]     = int(os.getenv("MAIL_PORT", 587))
app.config["MAIL_USE_TLS"]  = os.getenv("MAIL_USE_TLS", "true").lower() == "true"
app.config["MAIL_USERNAME"] = os.getenv("MAIL_USERNAME", "")
app.config["MAIL_PASSWORD"] = os.getenv("MAIL_PASSWORD", "")

db   = SQLAlchemy(app)
mail = Mail(app)

# CORS — allow specified origins (or all if ALLOWED_ORIGINS=*)
raw_origins = os.getenv("ALLOWED_ORIGINS", "*")
origins = [o.strip() for o in raw_origins.split(",")] if raw_origins != "*" else "*"
CORS(app, resources={r"/api/*": {"origins": origins}})


# ─────────────────────────────────────────────────────────────
# Model
# ─────────────────────────────────────────────────────────────
class ContactSubmission(db.Model):
    __tablename__ = "contact_submissions"

    id         = db.Column(db.Integer, primary_key=True)
    name       = db.Column(db.String(120), nullable=False)
    email      = db.Column(db.String(255), nullable=False)
    role_type  = db.Column(db.String(80),  nullable=True)
    message    = db.Column(db.Text,        nullable=False)
    status     = db.Column(db.String(20),  default="unread")   # unread | read | replied
    created_at = db.Column(db.DateTime,    default=lambda: datetime.now(timezone.utc))

    def to_dict(self):
        return {
            "id":         self.id,
            "name":       self.name,
            "email":      self.email,
            "role_type":  self.role_type,
            "message":    self.message,
            "status":     self.status,
            "created_at": self.created_at.isoformat(),
        }


# ─────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────
def validate_contact(data: dict) -> list[str]:
    errors = []
    if not data.get("name", "").strip():
        errors.append("Name is required.")
    if not data.get("email", "").strip():
        errors.append("Email is required.")
    elif "@" not in data["email"] or "." not in data["email"].split("@")[-1]:
        errors.append("Email is invalid.")
    if not data.get("message", "").strip():
        errors.append("Message is required.")
    return errors


def send_notification(submission: ContactSubmission):
    """Send an email notification — best-effort, never raises."""
    if not app.config.get("MAIL_USERNAME"):
        return
    try:
        notify_to = os.getenv("NOTIFY_EMAIL", app.config["MAIL_USERNAME"])
        body = (
            f"New portfolio contact\n"
            f"─────────────────────\n"
            f"Name:      {submission.name}\n"
            f"Email:     {submission.email}\n"
            f"Role type: {submission.role_type or 'N/A'}\n\n"
            f"{submission.message}"
        )
        msg = Message(
            subject=f"[Portfolio] Message from {submission.name}",
            sender=app.config["MAIL_USERNAME"],
            recipients=[notify_to],
            body=body,
        )
        mail.send(msg)
    except Exception as e:
        app.logger.warning(f"Email notification failed: {e}")


# ─────────────────────────────────────────────────────────────
# Routes
# ─────────────────────────────────────────────────────────────

@app.get("/health")
def health():
    return jsonify({"status": "ok"})


# ── Public: submit contact form ───────────────────────────────
@app.post("/api/contact")
def submit_contact():
    data = request.get_json(silent=True) or {}

    errors = validate_contact(data)
    if errors:
        return jsonify({"success": False, "errors": errors}), 400

    submission = ContactSubmission(
        name      = data["name"].strip(),
        email     = data["email"].strip().lower(),
        role_type = data.get("role_type", "").strip() or None,
        message   = data["message"].strip(),
    )
    db.session.add(submission)
    db.session.commit()

    send_notification(submission)

    return jsonify({
        "success": True,
        "message": "Thanks! I'll get back to you soon.",
        "id": submission.id,
    }), 201


# ── Admin: list all submissions ───────────────────────────────
@app.get("/api/admin/contacts")
def list_contacts():
    # Simple token auth via ?token= or Authorization header
    if not _is_authorized():
        return jsonify({"error": "Unauthorized"}), 401

    status_filter = request.args.get("status")        # optional: unread / read / replied
    q = ContactSubmission.query.order_by(ContactSubmission.created_at.desc())
    if status_filter:
        q = q.filter_by(status=status_filter)

    return jsonify([s.to_dict() for s in q.all()])


# ── Admin: update status ──────────────────────────────────────
@app.patch("/api/admin/contacts/<int:submission_id>/status")
def update_status(submission_id):
    if not _is_authorized():
        return jsonify({"error": "Unauthorized"}), 401

    s = db.session.get(ContactSubmission, submission_id)
    if not s:
        return jsonify({"error": "Not found"}), 404

    data = request.get_json(silent=True) or {}
    new_status = data.get("status", "")
    if new_status not in ("unread", "read", "replied"):
        return jsonify({"error": "status must be: unread | read | replied"}), 400

    s.status = new_status
    db.session.commit()
    return jsonify(s.to_dict())


# ── Admin: delete submission ──────────────────────────────────
@app.delete("/api/admin/contacts/<int:submission_id>")
def delete_contact(submission_id):
    if not _is_authorized():
        return jsonify({"error": "Unauthorized"}), 401

    s = db.session.get(ContactSubmission, submission_id)
    if not s:
        return jsonify({"error": "Not found"}), 404

    db.session.delete(s)
    db.session.commit()
    return jsonify({"success": True}), 200


# ─────────────────────────────────────────────────────────────
# Auth helper (simple token check — good enough for a portfolio)
# ─────────────────────────────────────────────────────────────
def _is_authorized() -> bool:
    secret = app.config["SECRET_KEY"]
    # Accept via query param: ?token=<SECRET_KEY>
    if request.args.get("token") == secret:
        return True
    # Accept via Authorization header: Bearer <SECRET_KEY>
    auth_header = request.headers.get("Authorization", "")
    if auth_header.startswith("Bearer ") and auth_header[7:] == secret:
        return True
    return False


# ─────────────────────────────────────────────────────────────
# Entry point
# ─────────────────────────────────────────────────────────────
if __name__ == "__main__":
    with app.app_context():
        db.create_all()
        print("✓ Database tables ready")
    app.run(debug=os.getenv("FLASK_ENV") == "development", host="0.0.0.0", port=5000)
