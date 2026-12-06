import json
import os
import sqlite3
from datetime import datetime, timedelta
from functools import wraps
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from flask import Flask, g, jsonify, render_template, request, session
from werkzeug.security import check_password_hash, generate_password_hash


BASE_DIR = Path(__file__).resolve().parent
INSTANCE_DIR = BASE_DIR / "instance"
DATABASE = Path(os.environ.get("STUDYSYNC_DATABASE", INSTANCE_DIR / "studysync.db"))
DEMO_EMAIL = "demo@studysync.app"
DEMO_PASSWORD = "StudySync123!"

app = Flask(__name__)
app.config.update(
    SECRET_KEY=os.environ.get("STUDYSYNC_SECRET_KEY", "local-development-key-change-me"),
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.environ.get("STUDYSYNC_COOKIE_SECURE", "").lower() == "true",
    MAX_CONTENT_LENGTH=1024 * 1024,
)


def get_db():
    if "db" not in g:
        DATABASE.parent.mkdir(parents=True, exist_ok=True)
        g.db = sqlite3.connect(DATABASE)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


@app.teardown_appcontext
def close_db(_error=None):
    database = g.pop("db", None)
    if database is not None:
        database.close()


def utc_now():
    return datetime.now().replace(microsecond=0)


def init_db():
    database = get_db()
    database.executescript(
        """
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            email TEXT NOT NULL UNIQUE,
            password_hash TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS tasks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            title TEXT NOT NULL,
            subject TEXT NOT NULL,
            category TEXT NOT NULL DEFAULT 'Study',
            priority TEXT NOT NULL DEFAULT 'Medium'
                CHECK(priority IN ('Low', 'Medium', 'High')),
            deadline TEXT,
            planned_start TEXT,
            planned_end TEXT,
            estimated_minutes INTEGER NOT NULL DEFAULT 60
                CHECK(estimated_minutes BETWEEN 15 AND 720),
            status TEXT NOT NULL DEFAULT 'pending'
                CHECK(status IN ('pending', 'completed')),
            completed_at TEXT,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS tasks_user_deadline
            ON tasks(user_id, status, deadline);
        """
    )
    task_columns = {row["name"] for row in database.execute("PRAGMA table_info(tasks)")}
    if "completed_at" not in task_columns:
        database.execute("ALTER TABLE tasks ADD COLUMN completed_at TEXT")
    demo = database.execute("SELECT id FROM users WHERE email = ?", (DEMO_EMAIL,)).fetchone()
    if demo is None:
        cursor = database.execute(
            "INSERT INTO users (name, email, password_hash, created_at) VALUES (?, ?, ?, ?)",
            ("Alex Morgan", DEMO_EMAIL, generate_password_hash(DEMO_PASSWORD), utc_now().isoformat()),
        )
        user_id = cursor.lastrowid
        today = utc_now().replace(hour=0, minute=0)
        samples = [
            ("Review organic chemistry", "Chemistry", "Exam", "High", 1, 9, 60, "Focus on reaction mechanisms and flashcards."),
            ("Finish research outline", "Literature", "Assignment", "High", 2, 14, 90, "Draft the thesis and three supporting points."),
            ("Practice calculus problems", "Mathematics", "Study", "Medium", 3, 10, 75, "Complete questions 1-12 from chapter 6."),
            ("Read cell biology notes", "Biology", "Study", "Low", 5, 16, 45, "Summarize the lecture notes."),
            ("Submit lab report", "Physics", "Assignment", "High", -1, 9, 90, "Check calculations and references before submission."),
        ]
        for title, subject, category, priority, day_offset, hour, minutes, notes in samples:
            deadline = (today + timedelta(days=max(day_offset, 0), hours=23)).isoformat() if day_offset >= 0 else (today + timedelta(days=day_offset, hours=23)).isoformat()
            planned_day = today + timedelta(days=day_offset)
            planned = planned_day.replace(hour=hour)
            database.execute(
                """INSERT INTO tasks
                   (user_id, title, subject, category, priority, deadline, planned_start,
                    planned_end, estimated_minutes, status, notes, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?)""",
                (user_id, title, subject, category, priority, deadline, planned.isoformat(),
                 (planned + timedelta(minutes=minutes)).isoformat(), minutes, notes,
                 utc_now().isoformat(), utc_now().isoformat()),
            )
    database.commit()


with app.app_context():
    init_db()


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if session.get("user_id") is None:
            return jsonify(error="Please sign in to continue."), 401
        return view(*args, **kwargs)

    return wrapped


def current_user():
    return get_db().execute(
        "SELECT id, name, email FROM users WHERE id = ?", (session.get("user_id"),)
    ).fetchone()


def error(message, status=400):
    return jsonify(error=message), status


def read_datetime(value, field, optional=True):
    if value in (None, ""):
        if optional:
            return None
        raise ValueError("{} is required.".format(field))
    if not isinstance(value, str):
        raise ValueError("{} must be a date and time.".format(field))
    try:
        return datetime.fromisoformat(value).replace(tzinfo=None).isoformat(timespec="minutes")
    except ValueError:
        raise ValueError("{} must be a valid ISO date and time.".format(field))


def validate_task(payload, existing=None):
    if not isinstance(payload, dict):
        raise ValueError("A task object is required.")
    existing = existing or {}

    def text_field(name, max_length, required=True, default=""):
        value = payload.get(name, existing.get(name, default))
        if not isinstance(value, str):
            raise ValueError("{} must be text.".format(name.capitalize()))
        value = value.strip()
        if required and not value:
            raise ValueError("{} is required.".format(name.capitalize()))
        if len(value) > max_length:
            raise ValueError("{} must be {} characters or fewer.".format(name.capitalize(), max_length))
        return value

    priority = payload.get("priority", existing.get("priority", "Medium"))
    category = payload.get("category", existing.get("category", "Study"))
    status = payload.get("status", existing.get("status", "pending"))
    if priority not in ("Low", "Medium", "High"):
        raise ValueError("Choose a valid priority.")
    if category not in ("Study", "Assignment", "Exam", "Revision"):
        raise ValueError("Choose a valid task type.")
    if status not in ("pending", "completed"):
        raise ValueError("Choose a valid task status.")

    minutes = payload.get("estimated_minutes", existing.get("estimated_minutes", 60))
    try:
        minutes = int(minutes)
    except (ValueError, TypeError):
        raise ValueError("Estimated minutes must be a whole number.")
    if minutes < 15 or minutes > 720:
        raise ValueError("Estimated time must be between 15 minutes and 12 hours.")
    return {
        "title": text_field("title", 120),
        "subject": text_field("subject", 80),
        "category": category,
        "priority": priority,
        "deadline": read_datetime(payload.get("deadline", existing.get("deadline")), "Deadline"),
        "planned_start": read_datetime(payload.get("planned_start", existing.get("planned_start")), "Planned start"),
        "planned_end": read_datetime(payload.get("planned_end", existing.get("planned_end")), "Planned end"),
        "estimated_minutes": minutes,
        "status": status,
        "notes": text_field("notes", 1000, required=False),
    }


def task_query(user_id, task_id=None):
    sql = "SELECT * FROM tasks WHERE user_id = ?"
    values = [user_id]
    if task_id is not None:
        sql += " AND id = ?"
        values.append(task_id)
    return sql, values


@app.get("/")
def home():
    return render_template("index.html")


@app.get("/api/me")
def me():
    user = current_user() if session.get("user_id") else None
    return jsonify(user=dict(user) if user else None)


@app.post("/api/register")
def register():
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return error("A registration form is required.")
    name = payload.get("name", "").strip() if isinstance(payload.get("name"), str) else ""
    email = payload.get("email", "").strip().lower() if isinstance(payload.get("email"), str) else ""
    password = payload.get("password", "") if isinstance(payload.get("password"), str) else ""
    if not name or len(name) > 80:
        return error("Enter your name (up to 80 characters).")
    if len(email) > 254 or "@" not in email or "." not in email.rsplit("@", 1)[-1]:
        return error("Enter a valid email address.")
    if len(password) < 8 or len(password) > 128:
        return error("Password must be between 8 and 128 characters.")
    database = get_db()
    try:
        cursor = database.execute(
            "INSERT INTO users (name, email, password_hash, created_at) VALUES (?, ?, ?, ?)",
            (name, email, generate_password_hash(password), utc_now().isoformat()),
        )
        database.commit()
    except sqlite3.IntegrityError:
        return error("An account with that email already exists.", 409)
    session.clear()
    session["user_id"] = cursor.lastrowid
    return jsonify(user=dict(current_user())), 201


@app.post("/api/login")
def login():
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return error("A login form is required.")
    email = payload.get("email", "").strip().lower() if isinstance(payload.get("email"), str) else ""
    password = payload.get("password", "") if isinstance(payload.get("password"), str) else ""
    user = get_db().execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
    if user is None or not check_password_hash(user["password_hash"], password):
        return error("Email or password is incorrect.", 401)
    session.clear()
    session["user_id"] = user["id"]
    return jsonify(user={"id": user["id"], "name": user["name"], "email": user["email"]})


@app.post("/api/logout")
def logout():
    session.clear()
    return jsonify(ok=True)


@app.get("/api/tasks")
@login_required
def list_tasks():
    user = current_user()
    rows = get_db().execute(
        "SELECT * FROM tasks WHERE user_id = ? ORDER BY CASE status WHEN 'pending' THEN 0 ELSE 1 END, deadline IS NULL, deadline ASC, created_at DESC",
        (user["id"],),
    ).fetchall()
    return jsonify(tasks=[dict(row) for row in rows])


@app.post("/api/tasks")
@login_required
def create_task():
    try:
        task = validate_task(request.get_json(silent=True) or {})
    except ValueError as exc:
        return error(str(exc))
    now = utc_now().isoformat()
    user = current_user()
    columns = ["user_id"] + list(task.keys()) + ["completed_at", "created_at", "updated_at"]
    values = [user["id"]] + list(task.values()) + [
        now if task["status"] == "completed" else None, now, now,
    ]
    placeholders = ", ".join(["?"] * len(values))
    cursor = get_db().execute(
        "INSERT INTO tasks ({}) VALUES ({})".format(", ".join(columns), placeholders), values
    )
    get_db().commit()
    row = get_db().execute("SELECT * FROM tasks WHERE id = ?", (cursor.lastrowid,)).fetchone()
    return jsonify(task=dict(row)), 201


@app.route("/api/tasks/<int:task_id>", methods=["PATCH", "PUT"])
@login_required
def update_task(task_id):
    user = current_user()
    row = get_db().execute(
        "SELECT * FROM tasks WHERE id = ? AND user_id = ?", (task_id, user["id"])
    ).fetchone()
    if row is None:
        return error("Task not found.", 404)
    try:
        task = validate_task(request.get_json(silent=True) or {}, dict(row))
    except ValueError as exc:
        return error(str(exc))
    timestamp = utc_now().isoformat()
    task["completed_at"] = (
        timestamp if task["status"] == "completed" and row["status"] != "completed"
        else None if task["status"] != "completed"
        else row["completed_at"]
    )
    task["updated_at"] = timestamp
    assignments = ", ".join("{} = ?".format(key) for key in task)
    get_db().execute(
        "UPDATE tasks SET {} WHERE id = ? AND user_id = ?".format(assignments),
        list(task.values()) + [task_id, user["id"]],
    )
    get_db().commit()
    updated = get_db().execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
    return jsonify(task=dict(updated))


@app.delete("/api/tasks/<int:task_id>")
@login_required
def delete_task(task_id):
    user = current_user()
    cursor = get_db().execute(
        "DELETE FROM tasks WHERE id = ? AND user_id = ?", (task_id, user["id"])
    )
    get_db().commit()
    if cursor.rowcount == 0:
        return error("Task not found.", 404)
    return jsonify(ok=True)


def priority_score(task, now):
    priority = {"High": 30, "Medium": 20, "Low": 10}.get(task["priority"], 10)
    if task["category"] == "Exam":
        priority += 18
    elif task["category"] == "Assignment":
        priority += 10
    deadline = task.get("deadline")
    if deadline:
        try:
            hours_left = (datetime.fromisoformat(deadline) - now).total_seconds() / 3600
            if hours_left < 0:
                priority += 40
            elif hours_left < 24:
                priority += 35
            elif hours_left < 72:
                priority += 24
            elif hours_left < 168:
                priority += 12
        except ValueError:
            pass
    return priority


@app.get("/api/stats")
@login_required
def stats():
    user = current_user()
    rows = get_db().execute(
        "SELECT * FROM tasks WHERE user_id = ?", (user["id"],)
    ).fetchall()
    tasks = [dict(row) for row in rows]
    now = utc_now()
    today = now.date().isoformat()
    week_start = (now.date() - timedelta(days=now.weekday()))
    days = [(week_start + timedelta(days=i)) for i in range(7)]
    completed_days = {day.isoformat(): 0 for day in days}
    for task in tasks:
        if task["status"] == "completed" and task["completed_at"]:
            day = task["completed_at"][:10]
            if day in completed_days:
                completed_days[day] += 1
    pending = [task for task in tasks if task["status"] == "pending"]
    overdue = [task for task in pending if task["deadline"] and task["deadline"][:10] < today]
    due_soon = [
        task for task in pending
        if task["deadline"] and now <= datetime.fromisoformat(task["deadline"]) <= now + timedelta(days=7)
    ]
    return jsonify(
        total=len(tasks),
        completed=sum(task["status"] == "completed" for task in tasks),
        pending=len(pending),
        overdue=len(overdue),
        due_soon=len(due_soon),
        completion_rate=round(100 * sum(task["status"] == "completed" for task in tasks) / len(tasks)) if tasks else 0,
        weekly_labels=[day.strftime("%a") for day in days],
        weekly_completed=[completed_days[day.isoformat()] for day in days],
        priority_counts={
            level: sum(task["priority"] == level and task["status"] == "pending" for task in tasks)
            for level in ("High", "Medium", "Low")
        },
        focus_minutes=sum(task["estimated_minutes"] for task in tasks if task["status"] == "completed"),
    )


@app.get("/api/reminders")
@login_required
def reminders():
    user = current_user()
    now = utc_now()
    rows = get_db().execute(
        "SELECT * FROM tasks WHERE user_id = ? AND status = 'pending' AND deadline IS NOT NULL",
        (user["id"],),
    ).fetchall()
    upcoming = []
    for row in rows:
        deadline = datetime.fromisoformat(row["deadline"])
        if deadline <= now + timedelta(hours=48):
            item = dict(row)
            item["reminder_state"] = "overdue" if deadline < now else "upcoming"
            upcoming.append(item)
    upcoming.sort(key=lambda item: item["deadline"])
    return jsonify(reminders=upcoming)


@app.post("/api/timetable/generate")
@login_required
def generate_timetable():
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return error("Timetable settings are required.")
    try:
        days = int(payload.get("days", 7))
        daily_hours = float(payload.get("daily_hours", 3))
        start_time = datetime.strptime(payload.get("day_start", "09:00"), "%H:%M").time()
        end_time = datetime.strptime(payload.get("day_end", "20:00"), "%H:%M").time()
    except (ValueError, TypeError):
        return error("Choose valid timetable settings.")
    if days < 1 or days > 14 or daily_hours < 1 or daily_hours > 12 or end_time <= start_time:
        return error("Use 1-14 days, 1-12 study hours per day, and a valid time window.")

    user = current_user()
    rows = get_db().execute(
        "SELECT * FROM tasks WHERE user_id = ? AND status = 'pending'", (user["id"],)
    ).fetchall()
    now = utc_now()
    tasks = sorted(
        [dict(row) for row in rows],
        key=lambda task: (-priority_score(task, now), task["deadline"] or "9999"),
    )
    day_cursor = now.replace(hour=0, minute=0)
    day_index = 0
    used_minutes = 0
    cursor = max(datetime.combine(day_cursor.date(), start_time), now)
    window_end = datetime.combine(day_cursor.date(), end_time)
    schedule = []
    for task in tasks:
        duration = task["estimated_minutes"]
        while day_index < days:
            if cursor < datetime.combine(day_cursor.date(), start_time):
                cursor = datetime.combine(day_cursor.date(), start_time)
            window_end = datetime.combine(day_cursor.date(), end_time)
            remaining_window = int((window_end - cursor).total_seconds() / 60)
            remaining_budget = int(daily_hours * 60) - used_minutes
            if remaining_window >= duration and remaining_budget >= duration:
                break
            day_cursor += timedelta(days=1)
            day_index += 1
            used_minutes = 0
            cursor = datetime.combine(day_cursor.date(), start_time)
        if day_index >= days:
            break
        start = cursor
        end = start + timedelta(minutes=duration)
        deadline = datetime.fromisoformat(task["deadline"]) if task["deadline"] else None
        if deadline and end > deadline:
            continue
        schedule.append({
            "id": task["id"],
            "title": task["title"],
            "subject": task["subject"],
            "priority": task["priority"],
            "start": start.isoformat(timespec="minutes"),
            "end": end.isoformat(timespec="minutes"),
            "estimated_minutes": duration,
        })
        cursor = end + timedelta(minutes=15)
        used_minutes += duration

    database = get_db()
    timestamp = utc_now().isoformat()
    for slot in schedule:
        database.execute(
            "UPDATE tasks SET planned_start = ?, planned_end = ?, updated_at = ? WHERE id = ? AND user_id = ?",
            (slot["start"], slot["end"], timestamp, slot["id"], user["id"]),
        )
    database.commit()
    return jsonify(schedule=schedule, unscheduled=len(tasks) - len(schedule))


def rescue_recommendation(tasks, now, days=7, hours_per_day=3):
    stale = [
        task for task in tasks
        if task["status"] == "pending" and task["planned_end"]
        and datetime.fromisoformat(task["planned_end"]) < now
    ]
    stale.sort(key=lambda task: (-priority_score(task, now), task["deadline"] or "9999"))
    recommendations = []
    day_index = 0
    cursor = (now + timedelta(minutes=15)).replace(second=0, microsecond=0)
    daily_used = 0
    for task in stale:
        duration = task["estimated_minutes"]
        while day_index < days:
            workday_start = (now + timedelta(days=day_index)).replace(hour=9, minute=0, second=0, microsecond=0)
            workday_end = workday_start.replace(hour=20)
            if cursor < workday_start:
                cursor = workday_start
            if cursor >= workday_end or daily_used + duration > hours_per_day * 60:
                day_index += 1
                daily_used = 0
                if day_index < days:
                    cursor = (now + timedelta(days=day_index)).replace(hour=9, minute=0, second=0, microsecond=0)
                continue
            end = cursor + timedelta(minutes=duration)
            deadline = datetime.fromisoformat(task["deadline"]) if task["deadline"] else None
            if end > workday_end:
                day_index += 1
                daily_used = 0
                if day_index < days:
                    cursor = (now + timedelta(days=day_index)).replace(hour=9, minute=0, second=0, microsecond=0)
                continue
            if deadline and end > deadline:
                recommendations.append({
                    "id": task["id"],
                    "title": task["title"],
                    "subject": task["subject"],
                    "priority": task["priority"],
                    "deadline": task["deadline"],
                    "start": None,
                    "end": None,
                    "estimated_minutes": duration,
                    "reason": "No available slot in the next 7 days before its deadline.",
                })
                break
            recommendations.append({
                "id": task["id"],
                "title": task["title"],
                "subject": task["subject"],
                "priority": task["priority"],
                "deadline": task["deadline"],
                "start": cursor.isoformat(timespec="minutes"),
                "end": end.isoformat(timespec="minutes"),
                "estimated_minutes": duration,
                "reason": "Missed planned session; prioritized by urgency, task type, and estimated time.",
            })
            cursor = end + timedelta(minutes=15)
            daily_used += duration
            break
        else:
            recommendations.append({
                "id": task["id"], "title": task["title"], "subject": task["subject"],
                "priority": task["priority"], "deadline": task["deadline"],
                "start": None, "end": None, "estimated_minutes": duration,
                "reason": "No available slot in the next 7 days before its deadline.",
            })
    return recommendations


@app.get("/api/rescue")
@login_required
def rescue_scan():
    user = current_user()
    rows = get_db().execute(
        "SELECT * FROM tasks WHERE user_id = ? AND status = 'pending' AND planned_end IS NOT NULL",
        (user["id"],),
    ).fetchall()
    tasks = [dict(row) for row in rows]
    return jsonify(
        missed_count=sum(datetime.fromisoformat(task["planned_end"]) < utc_now() for task in tasks),
        recommendations=rescue_recommendation(tasks, utc_now()),
    )


@app.get("/api/assistant/status")
@login_required
def assistant_status():
    configured = bool(
        os.environ.get("STUDYSYNC_AI_API_KEY", "").strip()
        and os.environ.get("STUDYSYNC_AI_MODEL", "").strip()
    )
    return jsonify(configured=configured)


@app.post("/api/rescue/<int:task_id>/apply")
@login_required
def rescue_apply(task_id):
    user = current_user()
    row = get_db().execute(
        "SELECT * FROM tasks WHERE id = ? AND user_id = ? AND status = 'pending'",
        (task_id, user["id"]),
    ).fetchone()
    if row is None:
        return error("Pending task not found.", 404)
    task = dict(row)
    if not task["planned_end"] or datetime.fromisoformat(task["planned_end"]) >= utc_now():
        return error("This task does not have a missed planned session.", 409)
    recommendation = next(
        (item for item in rescue_recommendation([task], utc_now()) if item["id"] == task_id),
        None,
    )
    if recommendation is None or recommendation["start"] is None:
        return error("No available slot was found before this task's deadline.", 409)
    get_db().execute(
        "UPDATE tasks SET planned_start = ?, planned_end = ?, updated_at = ? WHERE id = ? AND user_id = ?",
        (recommendation["start"], recommendation["end"], utc_now().isoformat(), task_id, user["id"]),
    )
    get_db().commit()
    return jsonify(recommendation=recommendation)


@app.post("/api/assistant")
@login_required
def assistant():
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return error("A message is required.")
    message = payload.get("message", "").strip() if isinstance(payload.get("message"), str) else ""
    if not message or len(message) > 2000:
        return error("Enter a message of up to 2,000 characters.")
    api_key = os.environ.get("STUDYSYNC_AI_API_KEY", "").strip()
    if not api_key:
        return error(
            "AI assistant is not configured. Set STUDYSYNC_AI_API_KEY and STUDYSYNC_AI_MODEL to enable it.",
            503,
        )

    user = current_user()
    upcoming = get_db().execute(
        """SELECT title, subject, category, priority, deadline, estimated_minutes
           FROM tasks WHERE user_id = ? AND status = 'pending'
           ORDER BY deadline IS NULL, deadline LIMIT 12""",
        (user["id"],),
    ).fetchall()
    context = json.dumps([dict(task) for task in upcoming], ensure_ascii=True)
    base_url = os.environ.get("STUDYSYNC_AI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
    model = os.environ.get("STUDYSYNC_AI_MODEL", "").strip()
    if not model:
        return error("AI assistant is not configured. Set STUDYSYNC_AI_MODEL.", 503)
    body = json.dumps({
        "model": model,
        "messages": [
            {"role": "system", "content": (
                "You are StudySync, a practical study-planning assistant. Give concise, "
                "specific study advice. Use the student's pending tasks when relevant. "
                "Do not claim to change their saved schedule; the student must use the app controls."
                "\nPending task context (JSON): " + context
            )},
            {"role": "user", "content": message},
        ],
        "temperature": 0.6,
    }).encode("utf-8")
    request_object = Request(
        base_url + "/chat/completions", data=body, method="POST",
        headers={"Authorization": "Bearer " + api_key, "Content-Type": "application/json"},
    )
    try:
        with urlopen(request_object, timeout=30) as response:
            result = json.loads(response.read().decode("utf-8"))
        answer = result["choices"][0]["message"]["content"]
        if not isinstance(answer, str) or not answer.strip():
            return error("The configured AI provider returned an empty response.", 502)
        return jsonify(reply=answer.strip(), model=result.get("model", model))
    except HTTPError as exc:
        detail = exc.read(1000).decode("utf-8", errors="replace")
        app.logger.warning("AI provider returned HTTP %s: %s", exc.code, detail)
        return error("The configured AI provider returned an error (HTTP {}).".format(exc.code), 502)
    except (URLError, TimeoutError) as exc:
        app.logger.warning("AI provider request failed: %s", exc)
        return error("Could not reach the configured AI provider. Check the API URL and network.", 502)
    except (json.JSONDecodeError, KeyError, IndexError, TypeError) as exc:
        app.logger.warning("Unexpected AI provider response: %s", exc)
        return error("The configured AI provider returned an invalid response.", 502)


@app.errorhandler(413)
def request_too_large(_exc):
    return error("Request is too large.", 413)


if __name__ == "__main__":
    app.run(
        host=os.environ.get("HOST", "127.0.0.1"),
        port=int(os.environ.get("PORT", "5000")),
        debug=os.environ.get("FLASK_DEBUG", "").lower() == "true",
    )
