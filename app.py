from flask import Flask, render_template, request, redirect, jsonify
import os
import psycopg
from psycopg.rows import dict_row
import random
from datetime import datetime

app = Flask(__name__)

VALID_DIFFICULTIES = {'easy', 'medium', 'hard'}

SUBJECTS = ['WT', 'AIML', 'PPY', 'PME', 'PPL', 'ST&DA']

AI_TIPS = {
    'hard': [
        "Break this into 25-min Pomodoro sessions with 5-min breaks.",
        "Teach this topic to someone else — the Feynman Technique works best for hard topics.",
        "Use spaced repetition: revisit after 1 day, 3 days, then 7 days.",
        "Create a mind map before diving into details.",
        "Solve at least 10 practice problems after each study session."
    ],
    'medium': [
        "Summarize each section in your own words after reading.",
        "Connect this topic to something you already know well.",
        "Use active recall: close the book and write what you remember.",
        "Group similar concepts together for faster retention.",
        "A 45-minute focused session is ideal for medium topics."
    ],
    'easy': [
        "Quick review in the morning locks in memory efficiently.",
        "Flashcards work great for easy topics — make a set today.",
        "You can combine 2-3 easy topics in a single study session.",
        "Perfect this topic first — it'll boost your confidence for harder ones.",
        "Test yourself with past questions to confirm mastery."
    ]
}

def get_db():
    database_url = os.environ.get("DATABASE_URL")
    if not database_url:
        raise RuntimeError("DATABASE_URL is required. Add your Neon Postgres connection string before running the app.")

    return psycopg.connect(database_url, row_factory=dict_row)

def init_db():
    with get_db() as conn:
        conn.execute('''
            CREATE TABLE IF NOT EXISTS tasks (
                id BIGSERIAL PRIMARY KEY,
                subject TEXT NOT NULL,
                topic TEXT NOT NULL,
                difficulty TEXT NOT NULL CHECK(difficulty IN ('easy','medium','hard')),
                status TEXT DEFAULT 'pending' CHECK(status IN ('pending','in_progress','done')),
                priority INTEGER DEFAULT 0,
                estimated_hours REAL DEFAULT 1.0,
                notes TEXT DEFAULT '',
                created_at TIMESTAMPTZ DEFAULT now(),
                completed_at TIMESTAMPTZ
            )
        ''')
        conn.commit()

def get_smart_tip(difficulty):
    tips = AI_TIPS.get(difficulty, AI_TIPS['medium'])
    return random.choice(tips)

def get_analytics(cursor):
    cursor.execute("SELECT COUNT(*) as total FROM tasks")
    total = cursor.fetchone()['total']

    cursor.execute("SELECT COUNT(*) as done FROM tasks WHERE status='done'")
    done = cursor.fetchone()['done']

    cursor.execute("SELECT COUNT(*) as pending FROM tasks WHERE status='pending'")
    pending = cursor.fetchone()['pending']

    cursor.execute("SELECT COUNT(*) as inprog FROM tasks WHERE status='in_progress'")
    in_progress = cursor.fetchone()['inprog']

    cursor.execute("""
        SELECT difficulty, COUNT(*) as count FROM tasks GROUP BY difficulty
    """)
    diff_rows = cursor.fetchall()
    by_difficulty = {r['difficulty']: r['count'] for r in diff_rows}

    cursor.execute("""
        SELECT subject, COUNT(*) as total,
               SUM(CASE WHEN status='done' THEN 1 ELSE 0 END) as done_count
        FROM tasks GROUP BY subject ORDER BY total DESC LIMIT 6
    """)
    subject_rows = cursor.fetchall()
    by_subject = [{'subject': r['subject'], 'total': r['total'], 'done': r['done_count']} for r in subject_rows]

    completion_rate = round((done / total * 100), 1) if total > 0 else 0

    return {
        'total': total,
        'done': done,
        'pending': pending,
        'in_progress': in_progress,
        'completion_rate': completion_rate,
        'by_difficulty': by_difficulty,
        'by_subject': by_subject
    }

@app.route('/')
def index():
    filter_status = request.args.get('status', 'all')
    filter_subject = request.args.get('subject', 'all')
    sort_by = request.args.get('sort', 'created_at')

    conn = get_db()
    cursor = conn.cursor()

    query = "SELECT * FROM tasks WHERE 1=1"
    params = []

    if filter_status != 'all':
        query += " AND status=%s"
        params.append(filter_status)
    if filter_subject != 'all':
        query += " AND subject=%s"
        params.append(filter_subject)

    sort_map = {
        'created_at': 'created_at DESC',
        'difficulty': "CASE difficulty WHEN 'hard' THEN 1 WHEN 'medium' THEN 2 ELSE 3 END",
        'subject': 'subject ASC',
        'status': 'status ASC'
    }
    query += f" ORDER BY {sort_map.get(sort_by, 'created_at DESC')}"

    cursor.execute(query, params)
    tasks = cursor.fetchall()

    analytics = get_analytics(cursor)

    cursor.execute("SELECT DISTINCT subject FROM tasks ORDER BY subject")
    subjects_in_db = [r['subject'] for r in cursor.fetchall()]

    conn.close()

    tasks_with_tips = []
    for task in tasks:
        task_dict = dict(task)
        task_dict['tip'] = get_smart_tip(task['difficulty'])
        tasks_with_tips.append(task_dict)

    return render_template('index.html',
                           tasks=tasks_with_tips,
                           analytics=analytics,
                           subjects=SUBJECTS,
                           subjects_in_db=subjects_in_db,
                           filter_status=filter_status,
                           filter_subject=filter_subject,
                           sort_by=sort_by)

@app.route('/add', methods=['POST'])
def add_task():
    subject = request.form.get('subject', '').strip()
    topic = request.form.get('topic', '').strip()
    difficulty = request.form.get('difficulty', '').strip()
    estimated_hours = request.form.get('estimated_hours', '1.0').strip()
    notes = request.form.get('notes', '').strip()

    if not subject or not topic or difficulty not in VALID_DIFFICULTIES:
        return redirect('/')

    try:
        hours = float(estimated_hours)
        if hours <= 0 or hours > 24:
            hours = 1.0
    except ValueError:
        hours = 1.0

    priority_map = {'hard': 1, 'medium': 2, 'easy': 3}
    priority = priority_map.get(difficulty, 2)

    try:
        with get_db() as conn:
            conn.execute(
                "INSERT INTO tasks (subject, topic, difficulty, estimated_hours, notes, priority) VALUES (%s, %s, %s, %s, %s, %s)",
                (subject, topic, difficulty, hours, notes, priority)
            )
            conn.commit()
    except Exception:
        pass

    return redirect('/')

@app.route('/update_status/<int:task_id>', methods=['POST'])
def update_status(task_id):
    new_status = request.form.get('status', 'pending')
    if new_status not in ('pending', 'in_progress', 'done'):
        return redirect('/')

    completed_at = datetime.now() if new_status == 'done' else None

    try:
        with get_db() as conn:
            conn.execute(
                "UPDATE tasks SET status=%s, completed_at=%s WHERE id=%s",
                (new_status, completed_at, task_id)
            )
            conn.commit()
    except Exception:
        pass

    return redirect('/')

@app.route('/complete/<int:task_id>')
def complete(task_id):
    try:
        with get_db() as conn:
            conn.execute(
                "UPDATE tasks SET status='done', completed_at=%s WHERE id=%s",
                (datetime.now(), task_id)
            )
            conn.commit()
    except Exception:
        pass
    return redirect('/')

@app.route('/delete/<int:task_id>', methods=['POST'])
def delete_task(task_id):
    try:
        with get_db() as conn:
            conn.execute("DELETE FROM tasks WHERE id=%s", (task_id,))
            conn.commit()
    except Exception:
        pass
    return redirect('/')

@app.route('/api/analytics')
def api_analytics():
    conn = get_db()
    cursor = conn.cursor()
    data = get_analytics(cursor)
    conn.close()
    return jsonify(data)

@app.route('/api/tip/<difficulty>')
def api_tip(difficulty):
    if difficulty not in AI_TIPS:
        difficulty = 'medium'
    return jsonify({'tip': get_smart_tip(difficulty)})

init_db()

if __name__ == '__main__':
    app.run(debug=True)
