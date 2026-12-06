# StudySync

StudySync is a responsive study-planning dashboard built with Flask, SQLite, vanilla JavaScript, and Chart.js. It includes local student accounts, persistent task management, deadline reminders, timetable generation, missed-session rescue recommendations, productivity charts, and an optional OpenAI-compatible AI assistant.

## Project structure

```text
Study with me/
|-- app.py                 Flask routes, validation, SQLite schema, and planning algorithms
|-- requirements.txt       Python dependencies
|-- .env.example           Optional configuration reference
|-- instance/
|   `-- studysync.db       Created automatically on first run
|-- templates/
|   `-- index.html         Landing page and dashboard shell
`-- static/
    |-- css/style.css      Responsive light-blue and purple design
    `-- js/app.js          UI, API client, charts, and interactions
```

## Run locally

1. Install Python 3.9 or later.
2. From this directory, create and activate a virtual environment:

   ```powershell
   py -m venv .venv
   .\.venv\Scripts\Activate.ps1
   ```

3. Install dependencies and start the server:

   ```powershell
   pip install -r requirements.txt
   python app.py
   ```

4. Open <http://127.0.0.1:5000>.

The database and demonstration account are created automatically. Demo login:

- Email: `demo@studysync.app`
- Password: `StudySync123!`

Use the demo account for a walkthrough; its tasks are shared by anyone using this local database. Register a separate account for isolated tasks. Keep the demo password and development secret key out of any public deployment.

## AI assistant setup (optional)

The assistant does not simulate answers. Without a configured provider, it returns an explicit setup message. Set these environment variables to use an OpenAI-compatible `/chat/completions` endpoint:

```powershell
$env:STUDYSYNC_AI_API_KEY = "your-provider-key"
$env:STUDYSYNC_AI_BASE_URL = "https://api.openai.com/v1"
$env:STUDYSYNC_AI_MODEL = "your-chat-model"
python app.py
```

Set `STUDYSYNC_SECRET_KEY` to a long random value before deployment and enable `STUDYSYNC_COOKIE_SECURE=true` when serving through HTTPS. The app stores password hashes, keeps user tasks separated, and uses `STUDYSYNC_DATABASE` if a custom SQLite path is needed.

## What is implemented

- Registration, login, logout, per-user task isolation, and password hashing.
- Task create, edit, complete/reopen, delete, deadline, study-plan, category, and validation flows.
- Dashboard stats, weekly completed-task chart, task-priority chart, and upcoming/overdue reminders.
- Timetable generator that orders tasks by priority and deadline and stores generated slots.
- Smart Deadline Rescue scans past-due planned sessions, ranks them by urgency and task type, suggests a new slot, and only updates a task when the student applies the suggestion.
- Optional AI study assistant configured through environment variables.

Chart.js is loaded from its published CDN; an internet connection is needed to render the charts. Other app features run locally.
