# app.py - FactCheck AI with Journalist Fact Tracking

from fastapi import FastAPI, Request, Form, HTTPException, Depends, Cookie, UploadFile, File
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from dotenv import load_dotenv
from passlib.context import CryptContext
from groq import Groq
import os
import json
import sqlite3
import secrets
import uuid
import shutil
from datetime import datetime

load_dotenv()
GROQ_API_KEY = os.getenv("GROQ_API_KEY")
client = Groq(api_key=GROQ_API_KEY)

pwd_context = CryptContext(schemes=["pbkdf2_sha256"], deprecated="auto")

app = FastAPI()

# ==================== CREATE DIRECTORIES FIRST ====================
os.makedirs("static", exist_ok=True)
os.makedirs("static/images", exist_ok=True)
os.makedirs("uploads", exist_ok=True)
os.makedirs("uploads/press_cards", exist_ok=True)
os.makedirs("uploads/id_documents", exist_ok=True)
os.makedirs("uploads/selfies", exist_ok=True)

# ==================== MOUNT STATIC FILES ====================
app.mount("/static", StaticFiles(directory="static"), name="static")
app.mount("/uploads", StaticFiles(directory="uploads"), name="uploads")

# ==================== DATABASE SETUP ====================
def init_db():
    conn = sqlite3.connect("factcheck.db")
    c = conn.cursor()
    
    c.execute("""CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT UNIQUE NOT NULL,
        email TEXT UNIQUE NOT NULL,
        password_hash TEXT NOT NULL,
        is_admin INTEGER DEFAULT 0,
        is_journalist INTEGER DEFAULT 0,
        is_active INTEGER DEFAULT 1,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )""")
    
    c.execute("""CREATE TABLE IF NOT EXISTS chat_sessions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER,
        guest_id TEXT,
        title TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (user_id) REFERENCES users(id)
    )""")
    
    c.execute("""CREATE TABLE IF NOT EXISTS history (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER,
        session_id INTEGER,
        question TEXT NOT NULL,
        verdict TEXT NOT NULL,
        confidence INTEGER NOT NULL,
        explanation TEXT NOT NULL,
        deleted INTEGER DEFAULT 0,
        is_guest INTEGER DEFAULT 0,
        guest_id TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (user_id) REFERENCES users(id),
        FOREIGN KEY (session_id) REFERENCES chat_sessions(id)
    )""")
    
    c.execute("""CREATE TABLE IF NOT EXISTS custom_facts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        claim TEXT NOT NULL UNIQUE,
        verdict TEXT NOT NULL,
        confidence INTEGER NOT NULL,
        explanation TEXT NOT NULL,
        source TEXT,
        created_by INTEGER,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (created_by) REFERENCES users(id)
    )""")
    
    c.execute("""CREATE TABLE IF NOT EXISTS journalist_requests (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        full_name TEXT NOT NULL,
        media_outlet TEXT NOT NULL,
        job_title TEXT NOT NULL,
        professional_email TEXT NOT NULL,
        published_articles TEXT,
        press_card_url TEXT,
        id_document_url TEXT,
        selfie_url TEXT,
        additional_info TEXT,
        status TEXT DEFAULT 'pending',
        admin_notes TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        reviewed_at TIMESTAMP,
        FOREIGN KEY (user_id) REFERENCES users(id)
    )""")
    
    c.execute("SELECT id FROM users WHERE username = 'admin'")
    if not c.fetchone():
        admin_hash = pwd_context.hash("admin123")
        c.execute("INSERT INTO users (username, email, password_hash, is_admin) VALUES (?, ?, ?, ?)",
                  ("admin", "admin@factcheck.com", admin_hash, 1))
        admin_id = c.lastrowid
        print("Admin user created: admin / admin123")
        
        example_facts = [
            ("The Earth is flat", "False", 99, "Scientific evidence proves the Earth is an oblate spheroid.", "NASA", admin_id),
            ("Vaccines cause autism", "False", 98, "Numerous studies have found no link between vaccines and autism.", "WHO, CDC", admin_id),
            ("Water boils at 100 degrees Celsius", "True", 100, "At standard atmospheric pressure, water boils at 100 C.", "Physics", admin_id),
            ("Climate change is a hoax", "False", 97, "97 percent of climate scientists agree climate change is real.", "IPCC", admin_id),
            ("The capital of Cameroon is Yaounde", "True", 100, "Yaounde is the political capital of Cameroon.", "Geography", admin_id),
        ]
        
        for claim, verdict, confidence, explanation, source, created_by in example_facts:
            c.execute("""INSERT OR IGNORE INTO custom_facts 
                        (claim, verdict, confidence, explanation, source, created_by) 
                        VALUES (?, ?, ?, ?, ?, ?)""",
                      (claim, verdict, confidence, explanation, source, created_by))
        print("Example facts added")
    
    conn.commit()
    conn.close()
    print("Database initialized with journalist request support")

init_db()

# ==================== HELPER FUNCTIONS ====================
def hash_password(password: str) -> str:
    return pwd_context.hash(password)

def verify_password(plain: str, hashed: str) -> bool:
    return pwd_context.verify(plain, hashed)

def get_user_by_username(username: str):
    conn = sqlite3.connect("factcheck.db")
    c = conn.cursor()
    c.execute("SELECT id, username, email, password_hash, is_admin, is_journalist, is_active FROM users WHERE username = ?", (username,))
    user = c.fetchone()
    conn.close()
    return user

def get_user_by_email(email: str):
    conn = sqlite3.connect("factcheck.db")
    c = conn.cursor()
    c.execute("SELECT id, username, email, password_hash, is_admin, is_journalist, is_active FROM users WHERE email = ?", (email,))
    user = c.fetchone()
    conn.close()
    return user

def get_user_by_id(user_id: int):
    conn = sqlite3.connect("factcheck.db")
    c = conn.cursor()
    c.execute("SELECT id, username, email, is_admin, is_journalist, is_active, created_at FROM users WHERE id = ?", (user_id,))
    user = c.fetchone()
    conn.close()
    return user

def get_all_users(search_term=None):
    conn = sqlite3.connect("factcheck.db")
    c = conn.cursor()
    if search_term:
        c.execute("""SELECT id, username, email, is_admin, is_journalist, is_active, created_at 
                    FROM users 
                    WHERE username LIKE ? OR email LIKE ?
                    ORDER BY id""", (f'%{search_term}%', f'%{search_term}%'))
    else:
        c.execute("SELECT id, username, email, is_admin, is_journalist, is_active, created_at FROM users ORDER BY id")
    users = c.fetchall()
    conn.close()
    return users

def create_user(username: str, email: str, password: str, is_journalist: bool = False):
    conn = sqlite3.connect("factcheck.db")
    c = conn.cursor()
    try:
        c.execute("SELECT id FROM users WHERE username = ? OR email = ?", (username, email))
        if c.fetchone():
            conn.close()
            return None
        password_hash = hash_password(password)
        c.execute("INSERT INTO users (username, email, password_hash, is_journalist) VALUES (?, ?, ?, ?)",
                  (username, email, password_hash, 1 if is_journalist else 0))
        conn.commit()
        user_id = c.lastrowid
        conn.close()
        return user_id
    except Exception as e:
        print(f"Error: {e}")
        conn.close()
        return None

def promote_to_journalist(user_id: int):
    conn = sqlite3.connect("factcheck.db")
    c = conn.cursor()
    c.execute("UPDATE users SET is_journalist = 1 WHERE id = ?", (user_id,))
    conn.commit()
    conn.close()
    return True

def demote_journalist(user_id: int):
    conn = sqlite3.connect("factcheck.db")
    c = conn.cursor()
    c.execute("UPDATE users SET is_journalist = 0 WHERE id = ?", (user_id,))
    conn.commit()
    conn.close()
    return True

def update_user_email(user_id: int, new_email: str):
    conn = sqlite3.connect("factcheck.db")
    c = conn.cursor()
    try:
        c.execute("UPDATE users SET email = ? WHERE id = ?", (new_email, user_id))
        conn.commit()
        conn.close()
        return True
    except Exception as e:
        conn.close()
        return False

def update_user_password(user_id: int, new_password: str):
    conn = sqlite3.connect("factcheck.db")
    c = conn.cursor()
    try:
        password_hash = hash_password(new_password)
        c.execute("UPDATE users SET password_hash = ? WHERE id = ?", (password_hash, user_id))
        conn.commit()
        conn.close()
        return True
    except Exception as e:
        conn.close()
        return False

def save_history(user_id, session_id, question, verdict, confidence, explanation, is_guest=False, guest_id=None):
    conn = sqlite3.connect("factcheck.db")
    c = conn.cursor()
    c.execute("""INSERT INTO history (user_id, session_id, question, verdict, confidence, explanation, deleted, is_guest, guest_id) 
                VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?)""", 
              (user_id, session_id, question, verdict, confidence, explanation, 1 if is_guest else 0, guest_id))
    conn.commit()
    conn.close()

def get_user_history(user_id, session_id, search_term=None):
    conn = sqlite3.connect("factcheck.db")
    c = conn.cursor()
    if search_term:
        c.execute("""SELECT id, question, verdict, confidence, explanation, created_at 
                    FROM history 
                    WHERE user_id = ? AND session_id = ? AND deleted = 0 
                    AND (question LIKE ? OR explanation LIKE ?)
                    ORDER BY created_at ASC""", 
                  (user_id, session_id, f'%{search_term}%', f'%{search_term}%'))
    else:
        c.execute("""SELECT id, question, verdict, confidence, explanation, created_at 
                    FROM history 
                    WHERE user_id = ? AND session_id = ? AND deleted = 0
                    ORDER BY created_at ASC""", (user_id, session_id))
    history = c.fetchall()
    conn.close()
    return history

def delete_history_entry_user(history_id: int, user_id: int):
    conn = sqlite3.connect("factcheck.db")
    c = conn.cursor()
    c.execute("UPDATE history SET deleted = 1 WHERE id = ? AND user_id = ?", (history_id, user_id))
    conn.commit()
    affected = c.rowcount
    conn.close()
    return affected > 0

def delete_all_user_history_user(user_id: int):
    conn = sqlite3.connect("factcheck.db")
    c = conn.cursor()
    c.execute("UPDATE history SET deleted = 1 WHERE user_id = ?", (user_id,))
    conn.commit()
    affected = c.rowcount
    conn.close()
    return affected

def get_all_history_for_admin(search_term=None):
    conn = sqlite3.connect("factcheck.db")
    c = conn.cursor()
    if search_term:
        c.execute("""SELECT h.id, 
                    CASE WHEN h.is_guest = 1 THEN 'Guest' ELSE u.username END as username,
                    h.question, h.verdict, h.confidence, h.explanation, h.created_at, h.is_guest,
                    h.guest_id
                    FROM history h
                    LEFT JOIN users u ON h.user_id = u.id
                    WHERE h.deleted = 0
                    AND (h.question LIKE ? OR h.explanation LIKE ?)
                    ORDER BY h.created_at DESC""", 
                  (f'%{search_term}%', f'%{search_term}%'))
    else:
        c.execute("""SELECT h.id, 
                    CASE WHEN h.is_guest = 1 THEN 'Guest' ELSE u.username END as username,
                    h.question, h.verdict, h.confidence, h.explanation, h.created_at, h.is_guest,
                    h.guest_id
                    FROM history h
                    LEFT JOIN users u ON h.user_id = u.id
                    WHERE h.deleted = 0
                    ORDER BY h.created_at DESC""")
    history = c.fetchall()
    conn.close()
    return history

def get_user_history_for_admin(user_id, search_term=None):
    conn = sqlite3.connect("factcheck.db")
    c = conn.cursor()
    if search_term:
        c.execute("""SELECT id, question, verdict, confidence, explanation, created_at, deleted 
                    FROM history 
                    WHERE user_id = ? 
                    AND (question LIKE ? OR explanation LIKE ?)
                    ORDER BY created_at DESC""", 
                  (user_id, f'%{search_term}%', f'%{search_term}%'))
    else:
        c.execute("""SELECT id, question, verdict, confidence, explanation, created_at, deleted 
                    FROM history 
                    WHERE user_id = ? 
                    ORDER BY created_at DESC""", (user_id,))
    history = c.fetchall()
    conn.close()
    return history

def toggle_user_status(user_id: int, is_active: bool):
    conn = sqlite3.connect("factcheck.db")
    c = conn.cursor()
    c.execute("UPDATE users SET is_active = ? WHERE id = ?", (1 if is_active else 0, user_id))
    conn.commit()
    conn.close()

def delete_user(user_id: int):
    conn = sqlite3.connect("factcheck.db")
    c = conn.cursor()
    c.execute("DELETE FROM history WHERE user_id = ?", (user_id,))
    c.execute("DELETE FROM chat_sessions WHERE user_id = ?", (user_id,))
    c.execute("DELETE FROM users WHERE id = ?", (user_id,))
    conn.commit()
    conn.close()

def get_stats():
    conn = sqlite3.connect("factcheck.db")
    c = conn.cursor()
    c.execute("SELECT COUNT(*) FROM users WHERE is_admin = 0 AND is_journalist = 0")
    total_users = c.fetchone()[0]
    c.execute("SELECT COUNT(*) FROM users WHERE is_journalist = 1 AND is_admin = 0")
    total_journalists = c.fetchone()[0]
    c.execute("SELECT COUNT(*) FROM history WHERE verdict != 'Conversation' AND verdict != 'Info' AND verdict != 'Response'")
    total_verifications = c.fetchone()[0]
    c.execute("SELECT COUNT(*) FROM history WHERE verdict = 'True'")
    true_count = c.fetchone()[0]
    c.execute("SELECT COUNT(*) FROM history WHERE verdict = 'False'")
    false_count = c.fetchone()[0]
    c.execute("SELECT COUNT(*) FROM history WHERE verdict = 'Misleading'")
    misleading_count = c.fetchone()[0]
    c.execute("SELECT COUNT(*) FROM history WHERE verdict = 'Unverified'")
    unverified_count = c.fetchone()[0]
    c.execute("SELECT COUNT(*) FROM custom_facts")
    facts_count = c.fetchone()[0]
    c.execute("SELECT COUNT(*) FROM history WHERE is_guest = 1")
    guest_count = c.fetchone()[0]
    conn.close()
    return {
        "total_users": total_users,
        "total_journalists": total_journalists,
        "total_verifications": total_verifications,
        "true_count": true_count,
        "false_count": false_count,
        "misleading_count": misleading_count,
        "unverified_count": unverified_count,
        "facts_count": facts_count,
        "guest_count": guest_count
    }

# ==================== CUSTOM FACTS FUNCTIONS ====================
def get_all_facts():
    conn = sqlite3.connect("factcheck.db")
    c = conn.cursor()
    c.execute("""SELECT f.id, f.claim, f.verdict, f.confidence, f.explanation, f.source, f.created_at,
                 u.username as created_by_username
                 FROM custom_facts f
                 LEFT JOIN users u ON f.created_by = u.id
                 ORDER BY f.id""")
    facts = c.fetchall()
    conn.close()
    return facts

def get_fact_by_id(fact_id: int):
    conn = sqlite3.connect("factcheck.db")
    c = conn.cursor()
    c.execute("""SELECT f.id, f.claim, f.verdict, f.confidence, f.explanation, f.source, f.created_at,
                 u.username as created_by_username
                 FROM custom_facts f
                 LEFT JOIN users u ON f.created_by = u.id
                 WHERE f.id = ?""", (fact_id,))
    fact = c.fetchone()
    conn.close()
    return fact

def get_fact_by_claim(claim: str):
    conn = sqlite3.connect("factcheck.db")
    c = conn.cursor()
    c.execute("SELECT id, claim, verdict, confidence, explanation, source, created_by FROM custom_facts WHERE LOWER(claim) = LOWER(?)", (claim,))
    fact = c.fetchone()
    if not fact:
        c.execute("SELECT id, claim, verdict, confidence, explanation, source, created_by FROM custom_facts WHERE LOWER(claim) LIKE LOWER(?)", (f'%{claim}%',))
        fact = c.fetchone()
    conn.close()
    return fact

def get_facts_by_journalist(journalist_id: int):
    conn = sqlite3.connect("factcheck.db")
    c = conn.cursor()
    c.execute("""SELECT f.id, f.claim, f.verdict, f.confidence, f.explanation, f.source, f.created_at,
                 u.username as created_by_username
                 FROM custom_facts f
                 LEFT JOIN users u ON f.created_by = u.id
                 WHERE f.created_by = ?
                 ORDER BY f.created_at DESC""", (journalist_id,))
    facts = c.fetchall()
    conn.close()
    return facts

def get_fact_stats_by_journalist():
    conn = sqlite3.connect("factcheck.db")
    c = conn.cursor()
    c.execute("""SELECT u.id, u.username, COUNT(f.id) as fact_count,
                 SUM(CASE WHEN f.verdict = 'True' THEN 1 ELSE 0 END) as true_count,
                 SUM(CASE WHEN f.verdict = 'False' THEN 1 ELSE 0 END) as false_count,
                 SUM(CASE WHEN f.verdict = 'Misleading' THEN 1 ELSE 0 END) as misleading_count
                 FROM users u
                 LEFT JOIN custom_facts f ON u.id = f.created_by
                 WHERE u.is_journalist = 1 AND u.is_admin = 0
                 GROUP BY u.id
                 ORDER BY fact_count DESC""")
    stats = c.fetchall()
    conn.close()
    return stats

def add_fact(claim, verdict, confidence, explanation, source, created_by):
    conn = sqlite3.connect("factcheck.db")
    c = conn.cursor()
    try:
        c.execute("""INSERT INTO custom_facts (claim, verdict, confidence, explanation, source, created_by) 
                    VALUES (?, ?, ?, ?, ?, ?)""", (claim, verdict, confidence, explanation, source, created_by))
        conn.commit()
        fact_id = c.lastrowid
        conn.close()
        return fact_id
    except sqlite3.IntegrityError:
        conn.close()
        return None

def update_fact(fact_id, claim, verdict, confidence, explanation, source):
    conn = sqlite3.connect("factcheck.db")
    c = conn.cursor()
    c.execute("""UPDATE custom_facts 
                SET claim = ?, verdict = ?, confidence = ?, explanation = ?, source = ?, updated_at = CURRENT_TIMESTAMP
                WHERE id = ?""", (claim, verdict, confidence, explanation, source, fact_id))
    conn.commit()
    conn.close()
    return True

def delete_fact(fact_id):
    conn = sqlite3.connect("factcheck.db")
    c = conn.cursor()
    c.execute("DELETE FROM custom_facts WHERE id = ?", (fact_id,))
    conn.commit()
    conn.close()
    return True

# ==================== JOURNALIST REQUEST FUNCTIONS ====================

def create_journalist_request(user_id, full_name, media_outlet, job_title, professional_email, 
                              published_articles=None, press_card_url=None, 
                              id_document_url=None, selfie_url=None, additional_info=None):
    conn = sqlite3.connect("factcheck.db")
    c = conn.cursor()
    try:
        c.execute("""INSERT INTO journalist_requests 
                    (user_id, full_name, media_outlet, job_title, professional_email, 
                     published_articles, press_card_url, id_document_url, selfie_url, additional_info, status) 
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending')""",
                  (user_id, full_name, media_outlet, job_title, professional_email, 
                   published_articles, press_card_url, id_document_url, selfie_url, additional_info))
        conn.commit()
        request_id = c.lastrowid
        conn.close()
        return request_id
    except Exception as e:
        print(f"Error creating journalist request: {e}")
        conn.close()
        return None

def get_journalist_requests(status=None, user_id=None):
    conn = sqlite3.connect("factcheck.db")
    c = conn.cursor()
    if status and status != 'all' and user_id:
        c.execute("""SELECT jr.*, u.username, u.email 
                    FROM journalist_requests jr
                    JOIN users u ON jr.user_id = u.id
                    WHERE jr.status = ? AND jr.user_id = ?
                    ORDER BY jr.created_at DESC""", (status, user_id))
    elif status and status != 'all':
        c.execute("""SELECT jr.*, u.username, u.email 
                    FROM journalist_requests jr
                    JOIN users u ON jr.user_id = u.id
                    WHERE jr.status = ?
                    ORDER BY jr.created_at DESC""", (status,))
    elif user_id:
        c.execute("""SELECT jr.*, u.username, u.email 
                    FROM journalist_requests jr
                    JOIN users u ON jr.user_id = u.id
                    WHERE jr.user_id = ?
                    ORDER BY jr.created_at DESC""", (user_id,))
    else:
        c.execute("""SELECT jr.*, u.username, u.email 
                    FROM journalist_requests jr
                    JOIN users u ON jr.user_id = u.id
                    ORDER BY jr.created_at DESC""")
    requests = c.fetchall()
    conn.close()
    return requests

def get_journalist_request(request_id):
    conn = sqlite3.connect("factcheck.db")
    c = conn.cursor()
    c.execute("""SELECT jr.*, u.username, u.email 
                FROM journalist_requests jr
                JOIN users u ON jr.user_id = u.id
                WHERE jr.id = ?""", (request_id,))
    request = c.fetchone()
    conn.close()
    return request

def update_journalist_request_status(request_id, status, admin_notes=None):
    conn = sqlite3.connect("factcheck.db")
    c = conn.cursor()
    try:
        c.execute("""UPDATE journalist_requests 
                    SET status = ?, admin_notes = ?, reviewed_at = CURRENT_TIMESTAMP
                    WHERE id = ?""", (status, admin_notes, request_id))
        conn.commit()
        affected = c.rowcount
        conn.close()
        return affected > 0
    except Exception as e:
        print(f"Error updating journalist request: {e}")
        conn.close()
        return False

def has_pending_request(user_id):
    conn = sqlite3.connect("factcheck.db")
    c = conn.cursor()
    c.execute("SELECT id FROM journalist_requests WHERE user_id = ? AND status = 'pending'", (user_id,))
    result = c.fetchone()
    conn.close()
    return result is not None

def get_journalist_request_for_user(user_id):
    conn = sqlite3.connect("factcheck.db")
    c = conn.cursor()
    c.execute("""SELECT * FROM journalist_requests 
                WHERE user_id = ? 
                ORDER BY created_at DESC LIMIT 1""", (user_id,))
    result = c.fetchone()
    conn.close()
    return result

# ==================== SESSION MANAGEMENT ====================
user_sessions = {}
admin_sessions = {}

def get_current_user(user_token: str = Cookie(None)):
    if user_token and user_token in user_sessions:
        user_id = user_sessions[user_token]
        user = get_user_by_id(user_id)
        if user and user[5] == 1:
            return {"id": user[0], "username": user[1], "email": user[2], "is_admin": user[3], "is_journalist": user[4]}
    return None

def get_current_admin(admin_token: str = Cookie(None)):
    if admin_token and admin_token in admin_sessions:
        user_id = admin_sessions[admin_token]
        user = get_user_by_id(user_id)
        if user and user[5] == 1 and user[3] == 1:
            return {"id": user[0], "username": user[1], "email": user[2], "is_journalist": user[4]}
    return None

def require_admin(current_admin: dict = Depends(get_current_admin)):
    if not current_admin:
        raise HTTPException(status_code=403, detail="Admin access required")
    return current_admin

def require_journalist(current_user: dict = Depends(get_current_user)):
    if not current_user:
        raise HTTPException(status_code=401, detail="Not authenticated")
    if not current_user.get("is_journalist", False) and not current_user.get("is_admin", False):
        raise HTTPException(status_code=403, detail="Journalist access required")
    return current_user

# ==================== SHARED TOGGLES ====================
SHARED_TOGGLE_SCRIPT = """
<script>
function _applyTheme(theme) {
    document.body.classList.remove('light', 'dark');
    document.body.classList.add(theme);
    localStorage.setItem('factcheck_theme', theme);
    var btn = document.getElementById('themeToggleBtn');
    if (btn) btn.textContent = theme === 'dark' ? '☀️' : '🌙';
}
function toggleTheme() {
    var current = document.body.classList.contains('dark') ? 'dark' : 'light';
    _applyTheme(current === 'dark' ? 'light' : 'dark');
}
function _loadTheme() {
    var saved = localStorage.getItem('factcheck_theme') || 'light';
    _applyTheme(saved);
}
function setLanguage(lang) {
    localStorage.setItem('factcheck_lang', lang);
    var enBtn = document.getElementById('langBtnEn');
    var frBtn = document.getElementById('langBtnFr');
    if (enBtn) enBtn.classList.toggle('active', lang === 'en');
    if (frBtn) frBtn.classList.toggle('active', lang === 'fr');
    if (window._pageTranslations && window._applyTranslation) {
        var t = window._pageTranslations[lang];
        if (t) window._applyTranslation(lang, t);
    }
}
function _loadLanguage() {
    var saved = localStorage.getItem('factcheck_lang') || 'en';
    setLanguage(saved);
}
document.addEventListener('DOMContentLoaded', function() {
    _loadTheme();
    _loadLanguage();
});
</script>
"""

TOGGLE_BAR_HTML = """
<div class="toggle-bar">
    <div class="toggle-group-compact">
        <button id="langBtnEn" class="lang-btn active" onclick="setLanguage('en')">EN</button>
        <button id="langBtnFr" class="lang-btn" onclick="setLanguage('fr')">FR</button>
        <span class="toggle-divider">|</span>
        <button class="theme-btn" id="themeToggleBtn" onclick="toggleTheme()">🌙</button>
    </div>
</div>
"""

TOGGLE_CSS = """
<style>
.toggle-bar {
    position: fixed;
    bottom: 12px;
    right: 12px;
    z-index: 9999;
}
.toggle-group-compact {
    display: flex;
    align-items: center;
    gap: 4px;
    background: rgba(255,255,255,0.9);
    padding: 4px 8px;
    border-radius: 20px;
    box-shadow: 0 2px 10px rgba(0,0,0,0.12);
    backdrop-filter: blur(8px);
    font-size: 11px;
    transition: background 0.3s;
    border: 1px solid rgba(255,255,255,0.2);
}
body.dark .toggle-group-compact {
    background: rgba(30,41,59,0.92);
    border-color: rgba(255,255,255,0.05);
}
.toggle-group-compact .lang-btn {
    background: transparent;
    border: none;
    padding: 2px 8px;
    border-radius: 12px;
    cursor: pointer;
    font-size: 10px;
    font-weight: 600;
    color: #888;
    transition: all 0.2s;
    width: auto !important;
    margin: 0 !important;
    min-width: 20px;
}
body.dark .toggle-group-compact .lang-btn {
    color: #94a3b8;
}
.toggle-group-compact .lang-btn.active {
    background: #1a4a6f;
    color: #fff;
}
body.dark .toggle-group-compact .lang-btn.active {
    background: #38bdf8;
    color: #0f172a;
}
.toggle-group-compact .lang-btn:hover:not(.active) {
    opacity: 0.7;
}
.toggle-divider {
    color: #ccc;
    font-size: 10px;
    padding: 0 2px;
}
body.dark .toggle-divider {
    color: #475569;
}
.toggle-group-compact .theme-btn {
    background: transparent;
    border: none;
    padding: 2px 6px;
    border-radius: 12px;
    cursor: pointer;
    font-size: 13px;
    transition: all 0.2s;
    width: auto !important;
    margin: 0 !important;
    line-height: 1;
}
.toggle-group-compact .theme-btn:hover {
    transform: scale(1.1);
}
@media (max-width: 600px) {
    .toggle-bar {
        bottom: 8px;
        right: 8px;
    }
    .toggle-group-compact {
        padding: 3px 6px;
        gap: 2px;
    }
    .toggle-group-compact .lang-btn {
        font-size: 9px;
        padding: 1px 6px;
        min-width: 16px;
    }
    .toggle-group-compact .theme-btn {
        font-size: 11px;
        padding: 1px 4px;
    }
    .toggle-divider {
        font-size: 8px;
    }
}
</style>
"""

COMMON_CSS = f"""
{TOGGLE_CSS}
"""

# ==================== PROFESSIONAL GUEST HOME PAGE ====================
GUEST_CSS = """
<style>
* { margin: 0; padding: 0; box-sizing: border-box; }

:root {
    --primary: #2c3e6b;
    --primary-light: #3a5289;
    --accent: #4a6fa5;
    --success: #27ae60;
    --danger: #e74c3c;
    --warning: #f39c12;
    --gray-50: #f8fafc;
    --gray-100: #f1f5f9;
    --gray-200: #e2e8f0;
    --gray-300: #cbd5e1;
    --gray-400: #94a3b8;
    --gray-500: #64748b;
    --gray-600: #475569;
    --gray-700: #334155;
    --gray-800: #1e293b;
    --gray-900: #0f172a;
    --radius: 12px;
    --radius-lg: 20px;
    --shadow: 0 4px 24px rgba(0,0,0,0.06);
}

body {
    font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', 'Inter', Roboto, sans-serif;
    transition: background-color 0.4s, color 0.4s;
    min-height: 100vh;
    line-height: 1.6;
}

body.light { background: var(--gray-50); color: var(--gray-800); }
body.dark { background: var(--gray-900); color: var(--gray-200); }

body.light .card { background: #ffffff; color: var(--gray-800); border: 1px solid var(--gray-200); }
body.dark .card { background: var(--gray-800); color: var(--gray-200); border: 1px solid var(--gray-700); }

body.light .result { background: var(--gray-50); }
body.dark .result { background: var(--gray-900); }

body.light textarea { background: #fff; color: var(--gray-800); border-color: var(--gray-200); }
body.dark textarea { background: var(--gray-900); color: var(--gray-200); border-color: var(--gray-700); }

body.light .footer { color: var(--gray-400); }
body.dark .footer { color: var(--gray-500); }

.container { max-width: 880px; margin: 0 auto; padding: 40px 20px 60px; }

.hero-section {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 50px;
    padding: 40px 0 50px;
    flex-wrap: wrap;
    min-height: 340px;
}

.hero-text { flex: 1.2; min-width: 280px; }

.hero-text .badge {
    display: inline-flex;
    align-items: center;
    gap: 8px;
    background: linear-gradient(135deg, #2c3e6b, #4a6fa5);
    color: #fff;
    padding: 6px 18px;
    border-radius: 40px;
    font-size: 12px;
    font-weight: 600;
    letter-spacing: 0.5px;
    text-transform: uppercase;
    margin-bottom: 16px;
}
body.dark .hero-text .badge { background: linear-gradient(135deg, #3a5289, #6b8fc4); }

.hero-text h1 {
    font-size: 44px;
    font-weight: 800;
    color: var(--primary);
    line-height: 1.1;
    margin-bottom: 12px;
    letter-spacing: -0.5px;
}
body.dark .hero-text h1 { color: #f1f5f9; }

.hero-text h1 span {
    background: linear-gradient(135deg, #2c3e6b, #4a6fa5);
    -webkit-background-clip: text;
    -webkit-text-fill-color: transparent;
    background-clip: text;
}
body.dark .hero-text h1 span {
    background: linear-gradient(135deg, #6b8fc4, #a8c8e8);
    -webkit-background-clip: text;
    background-clip: text;
}

.hero-text .tagline { font-size: 18px; color: var(--gray-500); margin-bottom: 6px; }
body.dark .hero-text .tagline { color: var(--gray-400); }

.hero-text .sub { font-size: 14px; color: var(--gray-400); margin-top: 4px; }
body.dark .hero-text .sub { color: var(--gray-500); }

.hero-stats {
    display: flex;
    gap: 40px;
    margin-top: 24px;
    padding-top: 20px;
    border-top: 1px solid var(--gray-200);
}
body.dark .hero-stats { border-top-color: var(--gray-700); }

.hero-stats .stat { display: flex; flex-direction: column; }
.hero-stats .stat .number { font-size: 26px; font-weight: 700; color: var(--primary); }
body.dark .hero-stats .stat .number { color: #6b8fc4; }
.hero-stats .stat .label { font-size: 12px; color: var(--gray-400); text-transform: uppercase; letter-spacing: 0.3px; }
body.dark .hero-stats .stat .label { color: var(--gray-500); }

.hero-image { flex: 1; min-width: 200px; text-align: center; }
.hero-image .image-wrapper {
    position: relative;
    display: inline-block;
    border-radius: var(--radius-lg);
    overflow: hidden;
    box-shadow: var(--shadow);
    transition: transform 0.4s, box-shadow 0.4s;
}
.hero-image .image-wrapper:hover { transform: translateY(-4px); box-shadow: 0 8px 40px rgba(0,0,0,0.10); }
.hero-image .image-wrapper img { width: 100%; max-width: 400px; height: auto; display: block; border-radius: var(--radius-lg); }
.hero-image .image-wrapper .floating-badge {
    position: absolute;
    bottom: -8px;
    right: -8px;
    background: var(--success);
    color: #fff;
    padding: 6px 16px;
    border-radius: 40px;
    font-size: 12px;
    font-weight: 600;
    box-shadow: 0 4px 16px rgba(39, 174, 96, 0.3);
    display: flex;
    align-items: center;
    gap: 6px;
}

.card {
    border-radius: var(--radius-lg);
    padding: 28px 32px;
    box-shadow: var(--shadow);
    margin-bottom: 24px;
    transition: background 0.3s, color 0.3s, border 0.3s;
}

textarea {
    width: 100%;
    padding: 16px 18px;
    font-size: 15px;
    border: 2px solid;
    border-radius: var(--radius);
    font-family: inherit;
    resize: vertical;
    transition: border-color 0.3s, background 0.3s, color 0.3s;
    min-height: 120px;
}
textarea:focus {
    outline: none;
    border-color: var(--accent);
    box-shadow: 0 0 0 4px rgba(74, 111, 165, 0.15);
}

button {
    background: var(--primary);
    color: #fff;
    border: none;
    padding: 14px 28px;
    font-size: 16px;
    font-weight: 600;
    border-radius: 40px;
    cursor: pointer;
    width: 100%;
    margin-top: 16px;
    transition: background 0.3s, transform 0.2s;
}
button:hover { background: var(--primary-light); transform: translateY(-1px); }
button:active { transform: translateY(0); }
body.dark button { background: var(--accent); color: #fff; }
body.dark button:hover { background: #5a7fb5; }

.result {
    margin-top: 20px;
    padding: 20px 24px;
    border-radius: var(--radius);
    border-left: 5px solid var(--primary);
    transition: background 0.3s;
}
.verdict-true { border-left-color: var(--success); }
.verdict-false { border-left-color: var(--danger); }
.verdict-misleading { border-left-color: var(--warning); }
.verdict-unverified { border-left-color: var(--gray-400); }

.btn-group {
    display: flex;
    gap: 12px;
    justify-content: center;
    margin-top: 20px;
    flex-wrap: wrap;
}

.btn-user {
    text-decoration: none;
    padding: 12px 28px;
    border-radius: 40px;
    font-weight: 500;
    text-align: center;
    flex: 1;
    min-width: 140px;
    background: var(--primary);
    color: #fff;
    transition: all 0.3s;
    border: none;
    cursor: pointer;
    font-size: 15px;
    display: inline-block;
}
.btn-user:hover { background: var(--primary-light); transform: translateY(-1px); }
body.dark .btn-user { background: var(--accent); color: #fff; }
body.dark .btn-user:hover { background: #5a7fb5; }

.btn-user-outline {
    background: transparent;
    color: var(--primary);
    border: 2px solid var(--primary);
}
.btn-user-outline:hover { background: var(--primary); color: #fff; }
body.dark .btn-user-outline { color: var(--accent); border-color: var(--accent); }
body.dark .btn-user-outline:hover { background: var(--accent); color: #fff; }

.footer {
    text-align: center;
    margin-top: 24px;
    font-size: 13px;
    transition: color 0.3s;
    padding-bottom: 40px;
}

.loading {
    text-align: center;
    margin-top: 16px;
    display: none;
    padding: 12px;
    border-radius: var(--radius);
    background: var(--gray-100);
}
body.dark .loading { background: var(--gray-700); }

.verdict-badge {
    display: inline-block;
    padding: 4px 14px;
    border-radius: 40px;
    font-weight: 600;
    font-size: 14px;
}
.verdict-badge-true { background: #d4edda; color: #155724; }
.verdict-badge-false { background: #f8d7da; color: #721c24; }
.verdict-badge-misleading { background: #fff3cd; color: #856404; }
.verdict-badge-unverified { background: #e2e3e5; color: #383d41; }
body.dark .verdict-badge-true { background: #1a3c2a; color: #90ee90; }
body.dark .verdict-badge-false { background: #3c1a1a; color: #ffaaaa; }
body.dark .verdict-badge-misleading { background: #3c2a1a; color: #ffd700; }
body.dark .verdict-badge-unverified { background: #2a2a2a; color: #aaa; }

@media (max-width: 600px) {
    .container { padding: 20px 16px 70px; }
    .hero-text h1 { font-size: 30px; }
    .hero-section { padding: 20px 0 30px; gap: 30px; }
    .card { padding: 20px; }
    .hero-stats { gap: 24px; }
}
</style>
"""

@app.get("/", response_class=HTMLResponse)
def home():
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>FactCheck AI - Verify Claims</title>
{COMMON_CSS}
{GUEST_CSS}
</head>
<body class="light">
<div class="container">
    <div class="hero-section">
        <div class="hero-text">
            <div class="badge" id="t-badge">⚡ AI-Powered Verification</div>
            <h1>FactCheck <span>AI</span></h1>
            <p class="tagline" id="t-tagline">Verify claims with artificial intelligence</p>
            <p class="sub" id="t-sub">⚡ Stop misinformation before it spreads</p>
            <div class="hero-stats">
                <div class="stat"><span class="number">99%</span><span class="label" id="t-stat1">Accuracy</span></div>
                <div class="stat"><span class="number">2s</span><span class="label" id="t-stat2">Response</span></div>
                <div class="stat"><span class="number">24/7</span><span class="label" id="t-stat3">Available</span></div>
            </div>
        </div>
        <div class="hero-image">
            <div class="image-wrapper">
                <img src="/static/images/home-image.jpg" alt="FactCheck AI" onerror="this.style.display='none'">
                <div class="floating-badge" id="t-trusted">✓ Trusted</div>
            </div>
        </div>
    </div>
    <div class="card">
        <form id="verifyForm">
            <textarea name="text" id="questionText" rows="4" placeholder="Paste a news headline or claim to verify..." required></textarea>
            <button type="submit" id="t-verifyBtn">🔍 Verify Now</button>
            <div id="loading" class="loading">🤖 AI is analyzing...</div>
        </form>
        <div id="result"></div>
    </div>
    <div class="btn-group">
        <a href="/user/login"  class="btn-user" id="t-loginLink">Sign In</a>
        <a href="/user/signup" class="btn-user btn-user-outline" id="t-signupLink">Create Account</a>
    </div>
    <div class="footer" id="t-footer">⚡ Powered by Groq AI · Secure · Private</div>
</div>
{TOGGLE_BAR_HTML}
{SHARED_TOGGLE_SCRIPT}
<script>
window._pageTranslations = {{
    en: {{
        badge:      '⚡ AI-Powered Verification',
        tagline:    'Verify claims with artificial intelligence',
        sub:        '⚡ Stop misinformation before it spreads',
        stat1:      'Accuracy', stat2: 'Response', stat3: 'Available',
        trusted:    '✓ Trusted',
        placeholder:'Paste a news headline or claim to verify...',
        verifyBtn:  '🔍 Verify Now',
        loading:    '🤖 AI is analyzing...',
        loginLink:  'Sign In',
        signupLink: 'Create Account',
        footer:     '⚡ Powered by Groq AI · Secure · Private'
    }},
    fr: {{
        badge:      '⚡ Vérification par IA',
        tagline:    "Vérifiez les affirmations avec l'intelligence artificielle",
        sub:        "⚡ Arrêtez la désinformation avant qu'elle ne se propage",
        stat1:      'Précision', stat2: 'Réponse', stat3: 'Disponible',
        trusted:    '✓ Approuvé',
        placeholder:'Collez un titre ou une affirmation à vérifier...',
        verifyBtn:  '🔍 Vérifier',
        loading:    "🤖 L'IA analyse...",
        loginLink:  'Se connecter',
        signupLink: "S'inscrire",
        footer:     '⚡ Propulsé par Groq AI · Sécurisé · Privé'
    }}
}};
window._applyTranslation = function(lang, t) {{
    var set = function(id, val) {{ var el = document.getElementById(id); if (el) el.textContent = val; }};
    set('t-badge', t.badge); set('t-tagline', t.tagline); set('t-sub', t.sub);
    set('t-stat1', t.stat1); set('t-stat2', t.stat2); set('t-stat3', t.stat3);
    set('t-trusted', t.trusted);
    set('t-verifyBtn', t.verifyBtn); set('t-loading', t.loading);
    set('t-loginLink', t.loginLink); set('t-signupLink', t.signupLink);
    set('t-footer', t.footer);
    var ta = document.getElementById('questionText');
    if (ta) ta.placeholder = t.placeholder;
}};
document.getElementById('verifyForm').addEventListener('submit', async function(e) {{
    e.preventDefault();
    var text = document.getElementById('questionText').value;
    var loading = document.getElementById('loading');
    var resultDiv = document.getElementById('result');
    if (!text.trim()) return;
    loading.style.display = 'block';
    resultDiv.innerHTML = '';
    var formData = new FormData();
    formData.append('text', text);
    var response = await fetch('/guest-verify', {{ method: 'POST', body: formData }});
    var data = await response.json();
    loading.style.display = 'none';
    var cls = '';
    var badge = '';
    if (data.verdict === 'True') {{ cls = 'verdict-true'; badge = '✅ True'; }}
    else if (data.verdict === 'False') {{ cls = 'verdict-false'; badge = '❌ False'; }}
    else if (data.verdict === 'Misleading') {{ cls = 'verdict-misleading'; badge = '⚠️ Misleading'; }}
    else {{ cls = 'verdict-unverified'; badge = '❓ Unverified'; }}
    resultDiv.innerHTML = '<div class="result ' + cls + '"><span class="verdict-badge verdict-badge-' + data.verdict.toLowerCase() + '">' + badge + '</span><br><br><strong>Confidence:</strong> ' + data.confidence + '%<br><br>' + data.explanation + '</div>';
    document.getElementById('questionText').value = '';
}});
</script>
</body>
</html>"""

@app.post("/guest-verify")
async def guest_verify(request: Request):
    try:
        form_data = await request.form()
        text = form_data.get("text", "")
        if not text:
            return {"verdict": "Error", "confidence": 0, "explanation": "No text provided"}
        
        guest_id = request.cookies.get("guest_id")
        if not guest_id:
            guest_id = str(uuid.uuid4())
        
        fact = get_fact_by_claim(text)
        if fact:
            result = {"verdict": fact[2], "confidence": fact[3], "explanation": fact[4] + f" (Source: {fact[5] if fact[5] else 'Admin Verified'})"}
            save_history(None, None, text, result["verdict"], result["confidence"], result["explanation"], is_guest=True, guest_id=guest_id)
            return result
        
        completion = client.chat.completions.create(
            model="llama-3.3-70b-versatile",
            messages=[
                {"role": "system", "content": 'You are a helpful AI assistant. Respond conversationally. For fact-checking, use JSON: {"verdict":"True/False/Misleading/Unverified","confidence":0-100,"explanation":"explanation"}. For normal questions, just respond naturally.'},
                {"role": "user", "content": text}
            ],
            temperature=0.7
        )
        response_text = completion.choices[0].message.content
        cleaned = response_text.strip()
        if cleaned.startswith("```json"): cleaned = cleaned[7:]
        if cleaned.startswith("```"): cleaned = cleaned[3:]
        if cleaned.endswith("```"): cleaned = cleaned[:-3]
        try:
            result = json.loads(cleaned.strip())
            save_history(None, None, text, result["verdict"], result["confidence"], result["explanation"], is_guest=True, guest_id=guest_id)
            return result
        except:
            result = {"verdict": "Response", "confidence": 100, "explanation": cleaned.strip()}
            save_history(None, None, text, result["verdict"], result["confidence"], result["explanation"], is_guest=True, guest_id=guest_id)
            return result
    except Exception as e:
        return {"verdict": "Error", "confidence": 0, "explanation": str(e)}

# ==================== USER AUTH ====================
AUTH_CSS = """
<style>
:root {
    --primary: #2c3e6b;
    --primary-light: #3a5289;
    --accent: #4a6fa5;
    --gray-50: #f8fafc;
    --gray-100: #f1f5f9;
    --gray-200: #e2e8f0;
    --gray-300: #cbd5e1;
    --gray-400: #94a3b8;
    --gray-500: #64748b;
    --gray-600: #475569;
    --gray-700: #334155;
    --gray-800: #1e293b;
    --gray-900: #0f172a;
    --radius: 12px;
    --radius-lg: 20px;
    --shadow: 0 4px 24px rgba(0,0,0,0.06);
}

body {
    font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', 'Inter', Roboto, sans-serif;
    transition: background .4s, color .4s;
    min-height: 100vh;
    display: flex;
    align-items: center;
    justify-content: center;
}
body.light { background: var(--gray-50); }
body.dark  { background: var(--gray-900); }

.auth-container { max-width: 420px; width: 90%; margin: 20px auto; }
.auth-card {
    border-radius: var(--radius-lg);
    padding: 40px 32px;
    box-shadow: var(--shadow);
    transition: background .3s, border .3s;
    border: 1px solid var(--gray-200);
}
body.light .auth-card { background: #ffffff; border-color: var(--gray-200); }
body.dark  .auth-card { background: var(--gray-800); border-color: var(--gray-700); }

.auth-logo { text-align: center; margin-bottom: 28px; }
.auth-logo h1 { font-size: 24px; transition: color .3s; font-weight: 700; }
body.light .auth-logo h1 { color: var(--primary); }
body.dark  .auth-logo h1 { color: #f1f5f9; }

.auth-logo p { transition: color .3s; font-size: 14px; margin-top: 4px; }
body.light .auth-logo p { color: var(--gray-500); }
body.dark  .auth-logo p { color: var(--gray-400); }

input {
    width: 100%;
    padding: 14px 16px;
    margin: 10px 0;
    border: 2px solid;
    border-radius: var(--radius);
    font-size: 15px;
    transition: border-color .3s, background .3s, color .3s;
    font-family: inherit;
}
body.light input { background: #fff; color: var(--gray-800); border-color: var(--gray-200); }
body.dark  input { background: var(--gray-900); color: var(--gray-200); border-color: var(--gray-700); }
input:focus { outline: none; border-color: var(--accent); box-shadow: 0 0 0 4px rgba(74, 111, 165, 0.15); }

button {
    width: 100%;
    border: none;
    padding: 14px;
    font-size: 16px;
    font-weight: 600;
    border-radius: 40px;
    cursor: pointer;
    margin-top: 20px;
    transition: background .3s, transform .2s;
}
body.light button { background: var(--primary); color: #fff; }
body.dark  button { background: var(--accent); color: #fff; }
body.light button:hover { background: var(--primary-light); }
body.dark  button:hover { background: #5a7fb5; }
button:active { transform: scale(0.98); }

.auth-link { text-align: center; margin-top: 20px; font-size: 14px; }
.auth-link a { text-decoration: none; font-weight: 500; transition: color .3s; }
body.light .auth-link a { color: var(--primary); }
body.dark  .auth-link a { color: var(--accent); }
.auth-link a:hover { opacity: 0.8; }

.back-link { text-align: center; margin-top: 16px; display: block; text-decoration: none; font-size: 14px; transition: color .3s; }
body.light .back-link { color: var(--gray-500); }
body.dark  .back-link { color: var(--gray-400); }
.back-link:hover { opacity: 0.7; }
</style>
"""

@app.get("/user/signup", response_class=HTMLResponse)
def user_signup_page():
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Sign Up - FactCheck AI</title>
{COMMON_CSS}{AUTH_CSS}
</head>
<body class="light">
<div class="auth-container">
    <div class="auth-card">
        <div class="auth-logo">
            <h1 id="t-title">Create Account</h1>
            <p id="t-sub">Join FactCheck AI</p>
        </div>
        <form method="post" action="/user/signup">
            <input type="text" name="username" id="t-inp-user" placeholder="Username" required>
            <input type="email" name="email" id="t-inp-email" placeholder="Email" required>
            <input type="password" name="password" id="t-inp-pass" placeholder="Password" required>
            <button type="submit" id="t-btn">Create Account</button>
        </form>
        <div class="auth-link"><a href="/user/login" id="t-link">Already have an account? Sign in →</a></div>
    </div>
    <a href="/" class="back-link" id="t-back">← Back to Home</a>
</div>
{TOGGLE_BAR_HTML}
{SHARED_TOGGLE_SCRIPT}
<script>
window._pageTranslations = {{
    en: {{ title: 'Create Account', sub: 'Join FactCheck AI', user: 'Username', email: 'Email', pass: 'Password', btn: 'Create Account', link: 'Already have an account? Sign in →', back: '← Back to Home' }},
    fr: {{ title: 'Créer un compte', sub: 'Rejoignez FactCheck AI', user: "Nom d'utilisateur", email: 'Email', pass: 'Mot de passe', btn: "S'inscrire", link: 'Déjà un compte? Se connecter →', back: "← Retour à l'accueil" }}
}};
window._applyTranslation = function(lang, t) {{
    var s = function(id,v){{ var e=document.getElementById(id); if(e) e.textContent=v; }};
    var p = function(id,v){{ var e=document.getElementById(id); if(e) e.placeholder=v; }};
    s('t-title',t.title); s('t-sub',t.sub); s('t-btn',t.btn); s('t-link',t.link); s('t-back',t.back);
    p('t-inp-user',t.user); p('t-inp-email',t.email); p('t-inp-pass',t.pass);
}};
</script>
</body>
</html>"""

@app.post("/user/signup")
async def user_signup(username: str = Form(...), email: str = Form(...), password: str = Form(...)):
    user_id = create_user(username, email, password)
    if user_id:
        return RedirectResponse(url="/user/login", status_code=303)
    return HTMLResponse("<h3>Username or email already exists</h3><a href='/user/signup'>Try again</a>", status_code=400)

@app.get("/user/login", response_class=HTMLResponse)
def user_login_page():
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Sign In - FactCheck AI</title>
{COMMON_CSS}{AUTH_CSS}
</head>
<body class="light">
<div class="auth-container">
    <div class="auth-card">
        <div class="auth-logo">
            <h1 id="t-title">Welcome Back</h1>
            <p id="t-sub">Sign in to continue</p>
        </div>
        <form method="post" action="/user/login">
            <input type="text" name="username" id="t-inp-user" placeholder="Username" required>
            <input type="password" name="password" id="t-inp-pass" placeholder="Password" required>
            <button type="submit" id="t-btn">Sign In</button>
        </form>
        <div class="auth-link"><a href="/user/signup" id="t-link">Don't have an account? Create one →</a></div>
    </div>
    <a href="/" class="back-link" id="t-back">← Back to Home</a>
</div>
{TOGGLE_BAR_HTML}
{SHARED_TOGGLE_SCRIPT}
<script>
window._pageTranslations = {{
    en: {{ title: 'Welcome Back', sub: 'Sign in to continue', user: 'Username', pass: 'Password', btn: 'Sign In', link: "Don't have an account? Create one →", back: '← Back to Home' }},
    fr: {{ title: 'Bon retour', sub: 'Connectez-vous pour continuer', user: "Nom d'utilisateur", pass: 'Mot de passe', btn: 'Se connecter', link: "Pas de compte? S'inscrire →", back: "← Retour à l'accueil" }}
}};
window._applyTranslation = function(lang, t) {{
    var s = function(id,v){{ var e=document.getElementById(id); if(e) e.textContent=v; }};
    var p = function(id,v){{ var e=document.getElementById(id); if(e) e.placeholder=v; }};
    s('t-title',t.title); s('t-sub',t.sub); s('t-btn',t.btn); s('t-link',t.link); s('t-back',t.back);
    p('t-inp-user',t.user); p('t-inp-pass',t.pass);
}};
</script>
</body>
</html>"""

@app.post("/user/login")
async def user_login(response: RedirectResponse, username: str = Form(...), password: str = Form(...)):
    user = get_user_by_username(username)
    if user and verify_password(password, user[3]) and user[6] == 1:
        token = secrets.token_urlsafe(32)
        user_sessions[token] = user[0]
        redirect = RedirectResponse(url="/user/dashboard", status_code=303)
        redirect.set_cookie(key="user_token", value=token, httponly=True, path="/")
        return redirect
    return HTMLResponse("<h3>Invalid credentials</h3><a href='/user/login'>Try again</a>", status_code=401)

@app.get("/user/logout")
def user_logout():
    redirect = RedirectResponse(url="/", status_code=303)
    redirect.delete_cookie("user_token", path="/")
    return redirect

# ==================== USER PROFILE ====================
PROFILE_CSS = """
<style>
:root {
    --primary: #2c3e6b;
    --primary-light: #3a5289;
    --accent: #4a6fa5;
    --gray-50: #f8fafc;
    --gray-100: #f1f5f9;
    --gray-200: #e2e8f0;
    --gray-300: #cbd5e1;
    --gray-400: #94a3b8;
    --gray-500: #64748b;
    --gray-600: #475569;
    --gray-700: #334155;
    --gray-800: #1e293b;
    --gray-900: #0f172a;
    --radius: 12px;
    --radius-lg: 20px;
    --shadow: 0 4px 24px rgba(0,0,0,0.06);
}

body {
    font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', 'Inter', Roboto, sans-serif;
    transition: background .4s, color .4s;
    min-height: 100vh;
}
body.light { background: var(--gray-50); }
body.dark  { background: var(--gray-900); }

.navbar {
    padding: 16px 24px;
    display: flex;
    justify-content: space-between;
    align-items: center;
    flex-wrap: wrap;
    gap: 10px;
    transition: background .3s, border .3s;
    border-bottom: 1px solid var(--gray-200);
}
body.light .navbar { background: #ffffff; border-color: var(--gray-200); }
body.dark  .navbar { background: var(--gray-800); border-color: var(--gray-700); }
.navbar h1 { font-size: 20px; font-weight: 700; }
body.light .navbar h1 { color: var(--primary); }
body.dark  .navbar h1 { color: #f1f5f9; }

.nav-links a { text-decoration: none; margin-left: 16px; font-weight: 500; transition: color .3s; font-size: 14px; }
body.light .nav-links a { color: var(--gray-600); }
body.dark  .nav-links a { color: var(--gray-400); }
body.dark  .nav-links a:hover { color: var(--accent); }

.container { max-width: 600px; margin: 20px auto; padding: 0 16px 60px; }

.card {
    border-radius: var(--radius-lg);
    padding: 28px 32px;
    box-shadow: var(--shadow);
    transition: background .3s, border .3s;
    border: 1px solid var(--gray-200);
}
body.light .card { background: #ffffff; border-color: var(--gray-200); }
body.dark  .card { background: var(--gray-800); border-color: var(--gray-700); }

.card h2 { margin-bottom: 24px; font-size: 22px; font-weight: 700; }
body.light .card h2 { color: var(--primary); }
body.dark  .card h2 { color: #f1f5f9; }

.form-group { margin-bottom: 16px; }
label { display: block; margin-bottom: 6px; font-weight: 500; font-size: 14px; }
body.light label { color: var(--gray-700); }
body.dark  label { color: var(--gray-300); }

input {
    width: 100%;
    padding: 12px 16px;
    border: 2px solid;
    border-radius: var(--radius);
    font-size: 15px;
    transition: border-color .3s, background .3s, color .3s;
    font-family: inherit;
}
body.light input { background: #fff; color: var(--gray-800); border-color: var(--gray-200); }
body.dark  input { background: var(--gray-900); color: var(--gray-200); border-color: var(--gray-700); }
input:focus { outline: none; border-color: var(--accent); box-shadow: 0 0 0 4px rgba(74, 111, 165, 0.15); }
input:disabled { opacity: 0.6; cursor: not-allowed; }

button {
    border: none;
    padding: 12px 24px;
    font-size: 15px;
    font-weight: 600;
    border-radius: 40px;
    cursor: pointer;
    width: 100%;
    transition: background .3s, transform .2s;
}
body.light button { background: var(--primary); color: #fff; }
body.dark  button { background: var(--accent); color: #fff; }
body.light button:hover { background: var(--primary-light); }
body.dark  button:hover { background: #5a7fb5; }
button:active { transform: scale(0.98); }

.message { padding: 12px 16px; border-radius: var(--radius); margin-bottom: 20px; font-size: 14px; }
.message-success { background: #d4edda; color: #155724; }
.message-error   { background: #f8d7da; color: #721c24; }
body.dark .message-success { background: #1a3c2a; color: #90ee90; }
body.dark .message-error   { background: #3c1a1a; color: #ffaaaa; }

.divider { height: 1px; margin: 24px 0; }
body.light .divider { background: var(--gray-200); }
body.dark  .divider { background: var(--gray-700); }

.back-link { display: block; text-align: center; margin-top: 16px; text-decoration: none; font-weight: 500; transition: color .3s; }
body.light .back-link { color: var(--primary); }
body.dark  .back-link { color: var(--accent); }
.back-link:hover { opacity: 0.7; }
</style>
"""

@app.get("/user/profile", response_class=HTMLResponse)
def user_profile(request: Request, current_user: dict = Depends(get_current_user)):
    if not current_user:
        return RedirectResponse(url="/user/login", status_code=303)
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Profile - FactCheck AI</title>
{COMMON_CSS}{PROFILE_CSS}
</head>
<body class="light">
<div class="navbar">
    <h1>FactCheck AI</h1>
    <div class="nav-links">
        <a href="/user/dashboard" id="t-chat">Chat</a>
        <a href="/user/profile" id="t-profile">Profile</a>
        <a href="/user/logout" style="color:#e74c3c;" id="t-logout">Logout</a>
    </div>
</div>
<div class="container">
    <div class="card">
        <h2 id="t-title">Profile Settings</h2>
        <div id="emailMessage"></div>
        <form id="emailForm">
            <div class="form-group"><label id="t-lbl-cur-email">Current Email</label><input type="email" value="{current_user['email']}" disabled></div>
            <div class="form-group"><label id="t-lbl-new-email">New Email</label><input type="email" name="new_email" id="t-inp-new-email" placeholder="Enter new email" required></div>
            <button type="submit" id="t-btn-email">Update Email</button>
        </form>
        <div class="divider"></div>
        <div id="passwordMessage"></div>
        <form id="passwordForm">
            <div class="form-group"><label id="t-lbl-cur-pass">Current Password</label><input type="password" name="current_password" id="t-inp-cur-pass" placeholder="Enter current password" required></div>
            <div class="form-group"><label id="t-lbl-new-pass">New Password</label><input type="password" name="new_password" id="t-inp-new-pass" placeholder="Enter new password" required></div>
            <div class="form-group"><label id="t-lbl-confirm">Confirm New Password</label><input type="password" name="confirm_password" id="t-inp-confirm" placeholder="Confirm new password" required></div>
            <button type="submit" id="t-btn-pass">Change Password</button>
        </form>
    </div>
    <a href="/user/dashboard" class="back-link" id="t-back">← Back to Chat</a>
</div>
{TOGGLE_BAR_HTML}
{SHARED_TOGGLE_SCRIPT}
<script>
window._pageTranslations = {{
    en: {{
        chat:'Chat', profile:'Profile', logout:'Logout',
        title:'Profile Settings',
        curEmail:'Current Email', newEmail:'New Email', btnEmail:'Update Email',
        curPass:'Current Password', newPass:'New Password', confirm:'Confirm New Password',
        btnPass:'Change Password', back:'← Back to Chat',
        phNewEmail:'Enter new email', phCurPass:'Enter current password',
        phNewPass:'Enter new password', phConfirm:'Confirm new password'
    }},
    fr: {{
        chat:'Discussion', profile:'Profil', logout:'Déconnexion',
        title:'Paramètres du profil',
        curEmail:'Email actuel', newEmail:'Nouvel email', btnEmail:'Mettre à jour',
        curPass:'Mot de passe actuel', newPass:'Nouveau mot de passe', confirm:'Confirmer',
        btnPass:'Changer le mot de passe', back:'← Retour à la discussion',
        phNewEmail:'Entrez le nouvel email', phCurPass:'Mot de passe actuel',
        phNewPass:'Nouveau mot de passe', phConfirm:'Confirmer'
    }}
}};
window._applyTranslation = function(lang, t) {{
    var s=function(id,v){{var e=document.getElementById(id);if(e)e.textContent=v;}};
    var p=function(id,v){{var e=document.getElementById(id);if(e)e.placeholder=v;}};
    s('t-chat',t.chat); s('t-profile',t.profile); s('t-logout',t.logout);
    s('t-title',t.title);
    s('t-lbl-cur-email',t.curEmail); s('t-lbl-new-email',t.newEmail); s('t-btn-email',t.btnEmail);
    s('t-lbl-cur-pass',t.curPass);  s('t-lbl-new-pass',t.newPass);   s('t-lbl-confirm',t.confirm);
    s('t-btn-pass',t.btnPass); s('t-back',t.back);
    p('t-inp-new-email',t.phNewEmail); p('t-inp-cur-pass',t.phCurPass);
    p('t-inp-new-pass',t.phNewPass); p('t-inp-confirm',t.phConfirm);
}};
document.getElementById('emailForm').onsubmit = async function(e) {{
    e.preventDefault();
    var newEmail = this.new_email.value;
    var response = await fetch('/user/profile/update-email', {{method:'POST',headers:{{'Content-Type':'application/json'}},body:JSON.stringify({{new_email:newEmail}})}});
    var data = await response.json();
    var msg = document.getElementById('emailMessage');
    if (data.success) {{ msg.innerHTML='<div class="message message-success">✓ '+data.message+'</div>'; setTimeout(()=>location.reload(),2000); }}
    else {{ msg.innerHTML='<div class="message message-error">✗ '+data.message+'</div>'; }}
}};
document.getElementById('passwordForm').onsubmit = async function(e) {{
    e.preventDefault();
    var response = await fetch('/user/profile/change-password', {{method:'POST',headers:{{'Content-Type':'application/json'}},body:JSON.stringify({{current_password:this.current_password.value,new_password:this.new_password.value,confirm_password:this.confirm_password.value}})}});
    var data = await response.json();
    var msg = document.getElementById('passwordMessage');
    if (data.success) {{ msg.innerHTML='<div class="message message-success">✓ '+data.message+'</div>'; this.reset(); }}
    else {{ msg.innerHTML='<div class="message message-error">✗ '+data.message+'</div>'; }}
}};
</script>
</body>
</html>"""

@app.post("/user/profile/update-email")
async def update_email(request: Request, current_user: dict = Depends(get_current_user)):
    if not current_user:
        raise HTTPException(status_code=401, detail="Not authenticated")
    data = await request.json()
    new_email = data.get("new_email", "")
    if not new_email:
        return {"success": False, "message": "Email is required"}
    existing_user = get_user_by_email(new_email)
    if existing_user and existing_user[0] != current_user["id"]:
        return {"success": False, "message": "Email already in use"}
    if update_user_email(current_user["id"], new_email):
        return {"success": True, "message": "Email updated successfully!"}
    return {"success": False, "message": "Failed to update email"}

@app.post("/user/profile/change-password")
async def change_password(request: Request, current_user: dict = Depends(get_current_user)):
    if not current_user:
        raise HTTPException(status_code=401, detail="Not authenticated")
    data = await request.json()
    current_password = data.get("current_password", "")
    new_password = data.get("new_password", "")
    confirm_password = data.get("confirm_password", "")
    if not current_password or not new_password:
        return {"success": False, "message": "All fields required"}
    if new_password != confirm_password:
        return {"success": False, "message": "Passwords do not match"}
    if len(new_password) < 4:
        return {"success": False, "message": "Password must be at least 4 characters"}
    user = get_user_by_id(current_user["id"])
    if not user or not verify_password(current_password, user[3]):
        return {"success": False, "message": "Current password is incorrect"}
    if update_user_password(current_user["id"], new_password):
        return {"success": True, "message": "Password changed successfully!"}
    return {"success": False, "message": "Failed to change password"}

# ==================== DELETE HISTORY ====================
@app.post("/user/delete-history")
async def delete_history(request: Request, current_user: dict = Depends(get_current_user)):
    if not current_user:
        raise HTTPException(status_code=401, detail="Not authenticated")
    data = await request.json()
    history_id = data.get("history_id")
    if delete_history_entry_user(history_id, current_user["id"]):
        return {"success": True, "message": "Deleted from your view"}
    return {"success": False, "message": "Failed to delete"}

@app.post("/user/clear-history")
async def clear_history(request: Request, current_user: dict = Depends(get_current_user)):
    if not current_user:
        raise HTTPException(status_code=401, detail="Not authenticated")
    count = delete_all_user_history_user(current_user["id"])
    return {"success": True, "message": f"Deleted {count} messages"}

# ==================== USER DASHBOARD ====================
DASHBOARD_CSS = """
<style>
:root {
    --primary: #2c3e6b;
    --primary-light: #3a5289;
    --accent: #4a6fa5;
    --gray-50: #f8fafc;
    --gray-100: #f1f5f9;
    --gray-200: #e2e8f0;
    --gray-300: #cbd5e1;
    --gray-400: #94a3b8;
    --gray-500: #64748b;
    --gray-600: #475569;
    --gray-700: #334155;
    --gray-800: #1e293b;
    --gray-900: #0f172a;
    --radius: 12px;
    --radius-lg: 20px;
    --shadow: 0 4px 24px rgba(0,0,0,0.06);
}

body {
    font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', 'Inter', Roboto, sans-serif;
    transition: background .4s, color .4s;
    height: 100vh;
    display: flex;
    flex-direction: column;
}
body.light { background: var(--gray-50); }
body.dark  { background: var(--gray-900); }

.navbar {
    padding: 16px 24px;
    display: flex;
    justify-content: space-between;
    align-items: center;
    flex-shrink: 0;
    flex-wrap: wrap;
    gap: 10px;
    border-bottom: 1px solid var(--gray-200);
    transition: background .3s, border .3s;
}
body.light .navbar { background: #ffffff; border-color: var(--gray-200); }
body.dark  .navbar { background: var(--gray-800); border-color: var(--gray-700); }
.navbar h1 { font-size: 20px; font-weight: 700; }
body.light .navbar h1 { color: var(--primary); }
body.dark  .navbar h1 { color: #f1f5f9; }

.nav-links a { text-decoration: none; margin-left: 16px; font-weight: 500; transition: color .3s; font-size: 14px; }
body.light .nav-links a { color: var(--gray-600); }
body.dark  .nav-links a { color: var(--gray-400); }
body.dark  .nav-links a:hover { color: var(--accent); }

.chat-container {
    flex: 1;
    display: flex;
    flex-direction: column;
    max-width: 960px;
    margin: 16px auto;
    width: 95%;
    border-radius: var(--radius-lg);
    box-shadow: var(--shadow);
    overflow: hidden;
    border: 1px solid var(--gray-200);
}
body.light .chat-container { background: #ffffff; border-color: var(--gray-200); }
body.dark  .chat-container { background: var(--gray-800); border-color: var(--gray-700); }

.messages-header {
    display: flex;
    justify-content: space-between;
    align-items: center;
    padding: 12px 20px;
    border-bottom: 1px solid var(--gray-200);
    font-size: 14px;
    flex-wrap: wrap;
    gap: 10px;
}
body.light .messages-header { background: var(--gray-50); border-color: var(--gray-200); }
body.dark  .messages-header { background: var(--gray-900); border-color: var(--gray-700); }
body.light .messages-header { color: var(--gray-600); }
body.dark  .messages-header { color: var(--gray-400); }

.search-area { display: flex; gap: 8px; flex: 1; max-width: 350px; }
.search-input {
    flex: 1;
    padding: 8px 14px;
    border: 2px solid;
    border-radius: 40px;
    font-size: 13px;
    transition: border-color .3s, background .3s, color .3s;
}
body.light .search-input { background: #fff; color: var(--gray-800); border-color: var(--gray-200); }
body.dark  .search-input { background: var(--gray-900); color: var(--gray-200); border-color: var(--gray-700); }
.search-input:focus { outline: none; border-color: var(--accent); box-shadow: 0 0 0 3px rgba(74, 111, 165, 0.15); }

.search-btn { background: var(--primary); color: #fff; border: none; padding: 8px 14px; border-radius: 40px; cursor: pointer; font-size: 12px; font-weight: 600; transition: background .3s; }
body.dark .search-btn { background: var(--accent); }
.search-btn:hover { opacity: 0.85; }

.clear-search-btn { background: var(--gray-400) !important; }
.clear-all-btn { background: #e74c3c !important; }

.messages { flex: 1; overflow-y: auto; padding: 20px; display: flex; flex-direction: column; }
body.light .messages { background: var(--gray-50); }
body.dark  .messages { background: var(--gray-900); }

.message-user { text-align: right; margin: 8px 0; }
.message-user div { display: inline-block; padding: 10px 18px; border-radius: 20px; max-width: 80%; text-align: left; word-wrap: break-word; font-size: 14px; }
body.light .message-user div { background: var(--primary); color: #fff; }
body.dark  .message-user div { background: var(--accent); color: #fff; }

.message-ai { text-align: left; margin: 8px 0; }
.message-ai div { display: inline-block; padding: 10px 18px; border-radius: 20px; max-width: 85%; word-wrap: break-word; font-size: 14px; }
body.light .message-ai div { background: var(--gray-100); color: var(--gray-800); }
body.dark  .message-ai div { background: var(--gray-700); color: var(--gray-200); }

.delete-btn { background: none; border: none; cursor: pointer; font-size: 12px; margin-left: 8px; opacity: 0.4; transition: opacity .3s; }
.delete-btn:hover { opacity: 1; }

.input-area { display: flex; padding: 16px 20px; border-top: 1px solid var(--gray-200); gap: 12px; }
body.light .input-area { background: #ffffff; border-color: var(--gray-200); }
body.dark  .input-area { background: var(--gray-800); border-color: var(--gray-700); }

.input-area input {
    flex: 1;
    padding: 12px 18px;
    border: 2px solid;
    border-radius: 40px;
    font-size: 15px;
    transition: border-color .3s, background .3s, color .3s;
}
body.light .input-area input { background: #fff; color: var(--gray-800); border-color: var(--gray-200); }
body.dark  .input-area input { background: var(--gray-900); color: var(--gray-200); border-color: var(--gray-700); }
.input-area input:focus { outline: none; border-color: var(--accent); box-shadow: 0 0 0 4px rgba(74, 111, 165, 0.15); }

.input-area button { border: none; padding: 12px 24px; border-radius: 40px; cursor: pointer; font-weight: 600; transition: background .3s, transform .2s; font-size: 15px; }
body.light .input-area button { background: var(--primary); color: #fff; }
body.dark  .input-area button { background: var(--accent); color: #fff; }
.input-area button:hover { opacity: 0.85; }
.input-area button:active { transform: scale(0.97); }

.confidence { font-size: 12px; margin-top: 4px; opacity: 0.7; }

.empty-history { text-align: center; padding: 60px 20px; color: var(--gray-400); }

.search-badge { display: inline-block; background: var(--success); color: #fff; padding: 4px 12px; border-radius: 40px; font-size: 11px; font-weight: 600; margin-left: 10px; }
</style>
"""

@app.get("/user/dashboard", response_class=HTMLResponse)
def user_dashboard(request: Request, current_user: dict = Depends(get_current_user)):
    if not current_user:
        return RedirectResponse(url="/user/login", status_code=303)

    search_query = request.query_params.get("search", "")

    conn = sqlite3.connect("factcheck.db")
    c = conn.cursor()
    c.execute("SELECT id FROM chat_sessions WHERE user_id = ? ORDER BY created_at DESC LIMIT 1", (current_user["id"],))
    session = c.fetchone()
    if session:
        current_session_id = session[0]
    else:
        c.execute("INSERT INTO chat_sessions (user_id, title) VALUES (?, ?)", (current_user["id"], "New Conversation"))
        current_session_id = c.lastrowid
        conn.commit()

    if search_query:
        c.execute("""SELECT id, question, verdict, confidence, explanation, created_at
                    FROM history
                    WHERE user_id = ? AND session_id = ? AND deleted = 0
                    AND (question LIKE ? OR explanation LIKE ?)
                    ORDER BY created_at ASC""",
                  (current_user["id"], current_session_id, f'%{search_query}%', f'%{search_query}%'))
    else:
        c.execute("""SELECT id, question, verdict, confidence, explanation, created_at
                    FROM history
                    WHERE user_id = ? AND session_id = ? AND deleted = 0
                    ORDER BY created_at ASC""", (current_user["id"], current_session_id))
    history = c.fetchall()
    conn.close()

    chat_history_html = ""
    for h in history:
        hid = str(h[0])
        chat_history_html += f'<div class="message-user" id="msg-user-{hid}"><div>❓ {h[1]} <button class="delete-btn" onclick="deleteMessage({hid})">✕</button></div></div>'
        if h[2] in ["Conversation", "Info", "Response"]:
            chat_history_html += f'<div class="message-ai" id="msg-ai-{hid}"><div>{h[4]} <button class="delete-btn" onclick="deleteMessage({hid})">✕</button></div></div>'
        else:
            chat_history_html += f'<div class="message-ai" id="msg-ai-{hid}"><div><strong>📊 {h[2]}</strong><div class="confidence">🎯 Confidence: {h[3]}%</div><div>💡 {h[4]}</div><button class="delete-btn" onclick="deleteMessage({hid})">✕ Delete</button></div></div>'

    search_badge_html = f'<span class="search-badge">🔍 "{search_query}"</span>' if search_query else ''
    empty_message = ('<div class="empty-history">✨ No messages found matching your search.</div>'
                     if search_query and not chat_history_html else
                     '<div class="empty-history">✨ No messages yet. Start a conversation!</div>'
                     if not chat_history_html else '')

    username_js = current_user["username"].replace("'", "\\'")
    
    journalist_link = ''
    request_link = ''
    
    if current_user.get("is_journalist", False) or current_user.get("is_admin", False):
        journalist_link = '<a href="/journalist/dashboard" style="color:#fbbf24; margin-left:16px;">📰 Journalist Dashboard</a>'
    else:
        if has_pending_request(current_user["id"]):
            request_link = '<a href="/user/request-journalist" style="color:#fbbf24; margin-left:16px;">⏳ Request Pending</a>'
        else:
            request_link = '<a href="/user/request-journalist" style="color:#fbbf24; margin-left:16px;">📰 Apply Journalist</a>'

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Chat - FactCheck AI</title>
{COMMON_CSS}{DASHBOARD_CSS}
</head>
<body class="light">
<div class="navbar">
    <h1>FactCheck AI</h1>
    <div class="nav-links">
        <span id="t-welcome">👋 {current_user["username"]}</span>
        {journalist_link}
        {request_link}
        <a href="/user/profile" id="t-profile">Profile</a>
        <a href="/user/logout" style="color:#e74c3c;" id="t-logout">Logout</a>
    </div>
</div>
<div class="chat-container">
    <div class="messages-header">
        <span id="t-memory">🧠 AI remembers our conversation</span>
        <div class="search-area">
            <input type="text" id="searchInput" class="search-input" placeholder="Search history..." value="{search_query}">
            <button class="search-btn" onclick="searchHistory()" id="t-searchBtn">🔍</button>
            <button class="search-btn clear-search-btn" onclick="clearSearch()" id="t-clearBtn">✕</button>
            <button class="clear-all-btn" onclick="clearAllHistory()" id="t-clearAll">🗑 Clear</button>
        </div>
    </div>
    <div class="messages" id="messages">
        <div class="message-ai"><div id="t-welcomeMsg">👋 Hello! I remember our conversation.</div></div>
        {search_badge_html}
        {chat_history_html if chat_history_html else empty_message}
    </div>
    <div class="input-area">
        <input type="text" id="questionInput" placeholder="Type your message..." onkeypress="if(event.key==='Enter') sendMessage()">
        <button onclick="sendMessage()" id="t-sendBtn">Send</button>
    </div>
</div>
{TOGGLE_BAR_HTML}
{SHARED_TOGGLE_SCRIPT}
<script>
var currentSessionId = {current_session_id};
var messagesContainer = document.getElementById('messages');
messagesContainer.scrollTop = messagesContainer.scrollHeight;

window._pageTranslations = {{
    en: {{
        welcome:    '👋 {username_js}',
        profile:    'Profile',
        logout:     'Logout',
        memory:     '🧠 AI remembers our conversation',
        searchPh:   'Search history...',
        clearAll:   '🗑 Clear',
        welcomeMsg: '👋 Hello! I remember our conversation.',
        inputPh:    'Type your message...',
        sendBtn:    'Send'
    }},
    fr: {{
        welcome:    '👋 {username_js}',
        profile:    'Profil',
        logout:     'Déconnexion',
        memory:     "🧠 L'IA se souvient de notre conversation",
        searchPh:   "Rechercher dans l'historique...",
        clearAll:   '🗑 Effacer',
        welcomeMsg: '👋 Bonjour! Je me souviens de notre conversation.',
        inputPh:    'Tapez votre message...',
        sendBtn:    'Envoyer'
    }}
}};
window._applyTranslation = function(lang, t) {{
    var s=function(id,v){{var e=document.getElementById(id);if(e)e.textContent=v;}};
    var p=function(id,v){{var e=document.getElementById(id);if(e)e.placeholder=v;}};
    s('t-welcome',t.welcome); s('t-profile',t.profile); s('t-logout',t.logout);
    s('t-memory',t.memory); s('t-welcomeMsg',t.welcomeMsg); s('t-sendBtn',t.sendBtn);
    p('searchInput',t.searchPh); p('questionInput',t.inputPh);
}};

function searchHistory()  {{ var term=document.getElementById('searchInput').value; if(term) window.location.href='/user/dashboard?search='+encodeURIComponent(term); }}
function clearSearch()    {{ window.location.href='/user/dashboard'; }}

async function deleteMessage(historyId) {{
    if (!confirm('Delete this message?')) return;
    var r = await fetch('/user/delete-history',{{method:'POST',headers:{{'Content-Type':'application/json'}},body:JSON.stringify({{history_id:historyId}})}});
    var d = await r.json();
    if (d.success) {{
        var u=document.getElementById('msg-user-'+historyId);
        var a=document.getElementById('msg-ai-'+historyId);
        if(u) u.remove(); if(a) a.remove();
    }} else {{ alert('Failed to delete'); }}
}}

async function clearAllHistory() {{
    if (!confirm('Delete ALL your conversation history?')) return;
    var r = await fetch('/user/clear-history',{{method:'POST'}});
    if (r.ok) location.reload();
}}

async function sendMessage() {{
    var input = document.getElementById('questionInput');
    var question = input.value.trim();
    if (!question) return;
    messagesContainer.innerHTML += '<div class="message-user"><div>❓ '+question+'</div></div>';
    messagesContainer.scrollTop = messagesContainer.scrollHeight;
    input.value = '';
    var typingId = 'typing-'+Date.now();
    messagesContainer.innerHTML += '<div id="'+typingId+'" class="message-ai"><div>🤔 Thinking...</div></div>';
    messagesContainer.scrollTop = messagesContainer.scrollHeight;
    try {{
        var response = await fetch('/user/api/verify',{{method:'POST',headers:{{'Content-Type':'application/json'}},body:JSON.stringify({{text:question,session_id:currentSessionId}})}});
        var data = await response.json();
        var t = document.getElementById(typingId); if(t) t.remove();
        if (data.session_id) currentSessionId = data.session_id;
        if (data.verdict==='Conversation'||data.verdict==='Info'||data.verdict==='Response') {{
            messagesContainer.innerHTML += '<div class="message-ai"><div>💬 '+data.explanation+'</div></div>';
        }} else {{
            messagesContainer.innerHTML += '<div class="message-ai"><div><strong>📊 '+data.verdict+'</strong><div class="confidence">🎯 Confidence: '+data.confidence+'%</div><div>💡 '+data.explanation+'</div></div></div>';
        }}
        messagesContainer.scrollTop = messagesContainer.scrollHeight;
        location.reload();
    }} catch(error) {{
        var t2=document.getElementById(typingId); if(t2) t2.remove();
        messagesContainer.innerHTML += '<div class="message-ai"><div>❌ Error: '+error.message+'</div></div>';
        messagesContainer.scrollTop = messagesContainer.scrollHeight;
    }}
}}
</script>
</body>
</html>"""

@app.post("/user/api/verify")
async def user_api_verify(request: Request, current_user: dict = Depends(get_current_user)):
    if not current_user:
        raise HTTPException(status_code=401, detail="Not authenticated")
    data = await request.json()
    text = data.get("text", "")
    session_id = data.get("session_id", None)
    if not session_id:
        conn = sqlite3.connect("factcheck.db")
        c = conn.cursor()
        c.execute("INSERT INTO chat_sessions (user_id, title) VALUES (?, ?)", (current_user["id"], text[:50]))
        session_id = c.lastrowid
        conn.commit()
        conn.close()
    fact = get_fact_by_claim(text)
    if fact:
        result = {"verdict": fact[2], "confidence": fact[3], "explanation": fact[4] + f" (Source: {fact[5] if fact[5] else 'Admin Verified'})"}
        save_history(current_user["id"], session_id, text, result["verdict"], result["confidence"], result["explanation"])
        result["session_id"] = session_id
        return result
    conn = sqlite3.connect("factcheck.db")
    c = conn.cursor()
    c.execute("SELECT question, verdict, explanation FROM history WHERE user_id = ? AND session_id = ? ORDER BY id DESC LIMIT 10", (current_user["id"], session_id))
    previous_messages = c.fetchall()
    conn.close()
    conversation_context = []
    for msg in reversed(previous_messages):
        conversation_context.append({"role": "user", "content": msg[0]})
        if msg[1] in ("Conversation", "Info", "Response"):
            conversation_context.append({"role": "assistant", "content": msg[2]})
        else:
            conversation_context.append({"role": "assistant", "content": f"Verdict: {msg[1]}. {msg[2]}"})
    conversation_context.append({"role": "user", "content": text})
    completion = client.chat.completions.create(
        model="llama-3.3-70b-versatile",
        messages=[
            {"role": "system", "content": 'You are a helpful AI assistant with memory. For facts use JSON: {"verdict":"True/False/Misleading/Unverified","confidence":0-100,"explanation":"..."}. Otherwise respond naturally.'},
            *conversation_context
        ],
        temperature=0.7
    )
    response_text = completion.choices[0].message.content
    cleaned = response_text.strip()
    if cleaned.startswith("```json"): cleaned = cleaned[7:]
    if cleaned.startswith("```"): cleaned = cleaned[3:]
    if cleaned.endswith("```"): cleaned = cleaned[:-3]
    try:
        result = json.loads(cleaned.strip())
        if "verdict" in result:
            save_history(current_user["id"], session_id, text, result["verdict"], result["confidence"], result["explanation"])
            result["session_id"] = session_id
            return result
        else:
            save_history(current_user["id"], session_id, text, "Conversation", 100, cleaned.strip())
            return {"verdict": "Info", "confidence": 100, "explanation": cleaned.strip(), "session_id": session_id}
    except:
        save_history(current_user["id"], session_id, text, "Conversation", 100, cleaned.strip())
        return {"verdict": "Info", "confidence": 100, "explanation": cleaned.strip(), "session_id": session_id}

# ==================== JOURNALIST REQUEST PAGE ====================
REQUEST_CSS = """
<style>
:root {
    --primary: #2c3e6b;
    --primary-light: #3a5289;
    --accent: #4a6fa5;
    --gray-50: #f8fafc;
    --gray-100: #f1f5f9;
    --gray-200: #e2e8f0;
    --gray-300: #cbd5e1;
    --gray-400: #94a3b8;
    --gray-500: #64748b;
    --gray-600: #475569;
    --gray-700: #334155;
    --gray-800: #1e293b;
    --gray-900: #0f172a;
    --radius: 12px;
    --radius-lg: 20px;
    --shadow: 0 4px 24px rgba(0,0,0,0.06);
}

body {
    font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', 'Inter', Roboto, sans-serif;
    transition: background .4s, color .4s;
    min-height: 100vh;
}
body.light { background: var(--gray-50); }
body.dark  { background: var(--gray-900); }

.navbar {
    padding: 16px 24px;
    display: flex;
    justify-content: space-between;
    align-items: center;
    flex-wrap: wrap;
    gap: 10px;
    border-bottom: 1px solid var(--gray-200);
    transition: background .3s, border .3s;
}
body.light .navbar { background: #ffffff; border-color: var(--gray-200); }
body.dark  .navbar { background: var(--gray-800); border-color: var(--gray-700); }
.navbar h1 { font-size: 20px; font-weight: 700; }
body.light .navbar h1 { color: var(--primary); }
body.dark  .navbar h1 { color: #f1f5f9; }

.nav-links a { text-decoration: none; margin-left: 16px; font-weight: 500; transition: color .3s; font-size: 14px; }
body.light .nav-links a { color: var(--gray-600); }
body.dark  .nav-links a { color: var(--gray-400); }
body.dark  .nav-links a:hover { color: var(--accent); }

.container { max-width: 720px; margin: 20px auto; padding: 0 16px 60px; }

.card {
    border-radius: var(--radius-lg);
    padding: 32px;
    box-shadow: var(--shadow);
    transition: background .3s, border .3s;
    border: 1px solid var(--gray-200);
}
body.light .card { background: #ffffff; border-color: var(--gray-200); }
body.dark  .card { background: var(--gray-800); border-color: var(--gray-700); }

.card h2 { font-size: 26px; font-weight: 700; margin-bottom: 6px; }
body.light .card h2 { color: var(--primary); }
body.dark  .card h2 { color: #f1f5f9; }

.card .subtitle { font-size: 15px; color: var(--gray-500); margin-bottom: 24px; }

.form-group { margin-bottom: 18px; }
label { display: block; margin-bottom: 6px; font-weight: 500; font-size: 14px; }
body.light label { color: var(--gray-700); }
body.dark  label { color: var(--gray-300); }

input, textarea, select {
    width: 100%;
    padding: 12px 16px;
    border: 2px solid;
    border-radius: var(--radius);
    font-size: 15px;
    transition: border-color .3s, background .3s, color .3s;
    font-family: inherit;
}
body.light input, body.light textarea, body.light select { background: #fff; color: var(--gray-800); border-color: var(--gray-200); }
body.dark  input, body.dark textarea, body.dark select { background: var(--gray-900); color: var(--gray-200); border-color: var(--gray-700); }
input:focus, textarea:focus, select:focus { outline: none; border-color: var(--accent); box-shadow: 0 0 0 4px rgba(74, 111, 165, 0.15); }

input[type="file"] { padding: 10px 14px; background: transparent; border: 2px dashed var(--gray-300); }
body.light input[type="file"] { border-color: var(--gray-300); }
body.dark  input[type="file"] { border-color: var(--gray-600); }

.required { color: #e74c3c; margin-left: 4px; }

.btn-submit {
    width: 100%;
    border: none;
    padding: 14px;
    font-size: 16px;
    font-weight: 600;
    border-radius: 40px;
    cursor: pointer;
    transition: background .3s, transform .2s;
}
body.light .btn-submit { background: var(--primary); color: #fff; }
body.dark  .btn-submit { background: var(--accent); color: #fff; }
.btn-submit:hover { opacity: 0.85; }
.btn-submit:active { transform: scale(0.98); }
.btn-submit:disabled { opacity: 0.5; cursor: not-allowed; }

.back-link { display: block; text-align: center; margin-top: 16px; text-decoration: none; font-weight: 500; transition: color .3s; }
body.light .back-link { color: var(--primary); }
body.dark  .back-link { color: var(--accent); }
.back-link:hover { opacity: 0.7; }

.message-box { padding: 16px 20px; border-radius: var(--radius); margin-bottom: 20px; }
.message-success { background: #d4edda; color: #155724; }
.message-error   { background: #f8d7da; color: #721c24; }
.message-info    { background: #d1ecf1; color: #0c5460; }
body.dark .message-success { background: #1a3c2a; color: #90ee90; }
body.dark .message-error   { background: #3c1a1a; color: #ffaaaa; }
body.dark .message-info    { background: #1a2a3c; color: #90d5ff; }

.requirements {
    background: var(--gray-50);
    border-radius: var(--radius);
    padding: 20px 24px;
    margin-bottom: 24px;
    border: 1px solid var(--gray-200);
}
body.dark .requirements { background: var(--gray-900); border-color: var(--gray-700); }
.requirements h4 { margin-bottom: 8px; font-weight: 600; }
body.light .requirements h4 { color: var(--gray-800); }
body.dark  .requirements h4 { color: #f1f5f9; }
.requirements ul { padding-left: 20px; margin: 0; }
.requirements li { margin: 4px 0; font-size: 14px; }
body.light .requirements li { color: var(--gray-600); }
body.dark  .requirements li { color: var(--gray-400); }

.status-badge { display: inline-block; padding: 4px 14px; border-radius: 40px; font-size: 12px; font-weight: 600; }
.status-pending   { background: #fbbf24; color: #1e293b; }
.status-approved  { background: #4ade80; color: #1e293b; }
.status-rejected  { background: #f87171; color: #fff; }
</style>
"""

@app.get("/user/request-journalist", response_class=HTMLResponse)
def request_journalist_page(request: Request, current_user: dict = Depends(get_current_user)):
    if not current_user:
        return RedirectResponse(url="/user/login", status_code=303)
    
    has_pending = has_pending_request(current_user["id"])
    existing_request = get_journalist_request_for_user(current_user["id"])
    
    status_message = ""
    if existing_request:
        status = existing_request[11]
        if status == "pending":
            status_message = f"""
            <div class="message-box message-info">
                ⏳ You have a pending request (submitted {existing_request[13]}). 
                Our team is reviewing your application.
            </div>
            """
        elif status == "approved":
            status_message = f"""
            <div class="message-box message-success">
                ✅ Your journalist application was approved! You now have access to the 
                <a href="/journalist/dashboard" style="font-weight:600;">Journalist Dashboard</a>.
            </div>
            """
        elif status == "rejected":
            status_message = f"""
            <div class="message-box message-error">
                ❌ Your journalist application was rejected. 
                {f'Notes: {existing_request[12]}' if existing_request[12] else ''}
                You can submit a new application with additional documentation.
            </div>
            """
    
    if has_pending:
        status_message = """
        <div class="message-box message-info">
            ⏳ You already have a pending request. Please wait for review.
        </div>
        """
        form_disabled = "disabled"
        button_text = "⏳ Request Pending"
    else:
        form_disabled = ""
        button_text = "Submit Journalist Request"
    
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Request Journalist - FactCheck AI</title>
{COMMON_CSS}{REQUEST_CSS}
</head>
<body class="light">
<div class="navbar">
    <h1>FactCheck AI</h1>
    <div class="nav-links">
        <span>👋 {current_user["username"]}</span>
        <a href="/user/dashboard">Chat</a>
        <a href="/user/profile">Profile</a>
        <a href="/user/logout" style="color:#e74c3c;">Logout</a>
    </div>
</div>
<div class="container">
    <div class="card">
        <h2>📰 Request Journalist Status</h2>
        <p class="subtitle">Get verified as a journalist to manage the knowledge base</p>
        
        {status_message}
        
        <div class="requirements">
            <h4>📋 What You Need to Provide</h4>
            <ul>
                <li>📄 <strong>Press Card / Journalist ID</strong> - Official media identification</li>
                <li>🪪 <strong>Government ID</strong> - Passport or national ID for identity verification</li>
                <li>🤳 <strong>Selfie with ID</strong> - Hold your ID next to your face</li>
                <li>📰 <strong>Published Articles</strong> - Links to your work on legitimate news sites</li>
                <li>📧 <strong>Professional Email</strong> - Email from your media outlet (e.g., @nytimes.com)</li>
            </ul>
        </div>
        
        <form method="post" action="/user/request-journalist" enctype="multipart/form-data">
            <div class="form-group">
                <label>Full Name <span class="required">*</span></label>
                <input type="text" name="full_name" value="{current_user["username"]}" required {form_disabled}>
            </div>
            
            <div class="form-group">
                <label>Media Outlet <span class="required">*</span></label>
                <input type="text" name="media_outlet" placeholder="e.g., BBC, Le Monde, The Guardian" required {form_disabled}>
            </div>
            
            <div class="form-group">
                <label>Job Title <span class="required">*</span></label>
                <input type="text" name="job_title" placeholder="e.g., Senior Reporter, Investigative Journalist" required {form_disabled}>
            </div>
            
            <div class="form-group">
                <label>Professional Email <span class="required">*</span></label>
                <input type="email" name="professional_email" placeholder="yourname@mediaoutlet.com" required {form_disabled}>
            </div>
            
            <div class="form-group">
                <label>Published Articles (URLs, one per line)</label>
                <textarea name="published_articles" rows="3" placeholder="https://example.com/article1&#10;https://example.com/article2" {form_disabled}></textarea>
            </div>
            
            <div class="form-group">
                <label>📄 Press Card / Journalist ID <span class="required">*</span></label>
                <input type="file" name="press_card" accept="image/*,.pdf" required {form_disabled}>
            </div>
            
            <div class="form-group">
                <label>🪪 Government ID (Passport, National ID) <span class="required">*</span></label>
                <input type="file" name="id_document" accept="image/*,.pdf" required {form_disabled}>
            </div>
            
            <div class="form-group">
                <label>🤳 Selfie with your ID <span class="required">*</span></label>
                <input type="file" name="selfie" accept="image/*" required {form_disabled}>
            </div>
            
            <div class="form-group">
                <label>Additional Information</label>
                <textarea name="additional_info" rows="2" placeholder="Any additional context about your journalism work..." {form_disabled}></textarea>
            </div>
            
            <button type="submit" class="btn-submit" {form_disabled}>{button_text}</button>
        </form>
    </div>
    <a href="/user/dashboard" class="back-link">← Back to Chat</a>
</div>
{TOGGLE_BAR_HTML}
{SHARED_TOGGLE_SCRIPT}
</body>
</html>"""

@app.post("/user/request-journalist")
async def submit_journalist_request(request: Request, current_user: dict = Depends(get_current_user)):
    if not current_user:
        raise HTTPException(status_code=401, detail="Not authenticated")
    
    if has_pending_request(current_user["id"]):
        return HTMLResponse("""
        <div style="max-width:600px;margin:50px auto;padding:20px;border-radius:12px;background:#f8d7da;color:#721c24;">
            <h3>⏳ You already have a pending request</h3>
            <p>Please wait for your current request to be reviewed.</p>
            <a href="/user/dashboard" style="color:#721c24;">← Back to Dashboard</a>
        </div>
        """, status_code=400)
    
    form = await request.form()
    
    full_name = form.get("full_name", "")
    media_outlet = form.get("media_outlet", "")
    job_title = form.get("job_title", "")
    professional_email = form.get("professional_email", "")
    published_articles = form.get("published_articles", "")
    additional_info = form.get("additional_info", "")
    
    press_card = form.get("press_card")
    id_document = form.get("id_document")
    selfie = form.get("selfie")
    
    press_card_url = ""
    id_document_url = ""
    selfie_url = ""
    
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    user_dir = f"uploads/user_{current_user['id']}"
    os.makedirs(user_dir, exist_ok=True)
    os.makedirs(f"{user_dir}/press_cards", exist_ok=True)
    os.makedirs(f"{user_dir}/id_documents", exist_ok=True)
    os.makedirs(f"{user_dir}/selfies", exist_ok=True)
    
    if press_card and press_card.filename:
        filename = f"{timestamp}_{press_card.filename}"
        filepath = f"{user_dir}/press_cards/{filename}"
        with open(filepath, "wb") as f:
            shutil.copyfileobj(press_card.file, f)
        press_card_url = filepath
    
    if id_document and id_document.filename:
        filename = f"{timestamp}_{id_document.filename}"
        filepath = f"{user_dir}/id_documents/{filename}"
        with open(filepath, "wb") as f:
            shutil.copyfileobj(id_document.file, f)
        id_document_url = filepath
    
    if selfie and selfie.filename:
        filename = f"{timestamp}_{selfie.filename}"
        filepath = f"{user_dir}/selfies/{filename}"
        with open(filepath, "wb") as f:
            shutil.copyfileobj(selfie.file, f)
        selfie_url = filepath
    
    if not all([full_name, media_outlet, job_title, professional_email]):
        return HTMLResponse("""
        <div style="max-width:600px;margin:50px auto;padding:20px;border-radius:12px;background:#f8d7da;color:#721c24;">
            <h3>❌ Missing Required Fields</h3>
            <p>Please fill in all required fields.</p>
            <a href="/user/request-journalist" style="color:#721c24;">← Go Back</a>
        </div>
        """, status_code=400)
    
    request_id = create_journalist_request(
        user_id=current_user["id"],
        full_name=full_name,
        media_outlet=media_outlet,
        job_title=job_title,
        professional_email=professional_email,
        published_articles=published_articles,
        press_card_url=press_card_url,
        id_document_url=id_document_url,
        selfie_url=selfie_url,
        additional_info=additional_info
    )
    
    if request_id:
        return HTMLResponse(f"""
        <!DOCTYPE html>
        <html>
        <head><meta name="viewport" content="width=device-width, initial-scale=1.0">
        <title>Request Submitted - FactCheck AI</title>
        <style>
            body {{ font-family: -apple-system, sans-serif; background: #0f172a; color: #e2e8f0; display: flex; justify-content: center; align-items: center; min-height: 100vh; margin: 0; }}
            .container {{ max-width: 500px; padding: 40px; background: #1e293b; border-radius: 20px; text-align: center; }}
            h1 {{ color: #4ade80; }}
            .btn {{ display: inline-block; margin-top: 20px; padding: 12px 24px; background: #38bdf8; color: #0f172a; text-decoration: none; border-radius: 40px; font-weight: 600; }}
        </style>
        </head>
        <body>
        <div class="container">
            <h1>✅ Request Submitted!</h1>
            <p>Your journalist verification request has been submitted successfully.</p>
            <p style="color: #94a3b8; font-size: 14px;">Our team will review your application and notify you.</p>
            <a href="/user/dashboard" class="btn">← Back to Dashboard</a>
        </div>
        </body>
        </html>
        """)
    else:
        return HTMLResponse("""
        <div style="max-width:600px;margin:50px auto;padding:20px;border-radius:12px;background:#f8d7da;color:#721c24;">
            <h3>❌ Error Submitting Request</h3>
            <p>There was an error submitting your request. Please try again.</p>
            <a href="/user/request-journalist" style="color:#721c24;">← Go Back</a>
        </div>
        """, status_code=500)

# ==================== JOURNALIST PORTAL ====================
JOURNALIST_CSS = """
<style>
:root {
    --primary: #2c3e6b;
    --primary-light: #3a5289;
    --accent: #4a6fa5;
    --gray-50: #f8fafc;
    --gray-100: #f1f5f9;
    --gray-200: #e2e8f0;
    --gray-300: #cbd5e1;
    --gray-400: #94a3b8;
    --gray-500: #64748b;
    --gray-600: #475569;
    --gray-700: #334155;
    --gray-800: #1e293b;
    --gray-900: #0f172a;
    --radius: 12px;
    --radius-lg: 20px;
    --shadow: 0 4px 24px rgba(0,0,0,0.06);
}

body {
    font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', 'Inter', Roboto, sans-serif;
    transition: background .4s, color .4s;
    min-height: 100vh;
}
body.light { background: var(--gray-50); }
body.dark  { background: var(--gray-900); }

.navbar {
    padding: 16px 24px;
    display: flex;
    justify-content: space-between;
    align-items: center;
    flex-wrap: wrap;
    gap: 10px;
    border-bottom: 1px solid var(--gray-200);
    transition: background .3s, border .3s;
}
body.light .navbar { background: #ffffff; border-color: var(--gray-200); }
body.dark  .navbar { background: var(--gray-800); border-color: var(--gray-700); }
.navbar h1 { font-size: 20px; font-weight: 700; }
body.light .navbar h1 { color: var(--primary); }
body.dark  .navbar h1 { color: #f1f5f9; }

.nav-links a { text-decoration: none; margin-left: 16px; font-weight: 500; transition: color .3s; font-size: 14px; }
body.light .nav-links a { color: var(--gray-600); }
body.dark  .nav-links a { color: var(--gray-400); }
body.dark  .nav-links a:hover { color: var(--accent); }

.container { max-width: 1200px; margin: 20px auto; padding: 0 16px 60px; }

.fact-list {
    border-radius: var(--radius-lg);
    padding: 24px;
    overflow-x: auto;
    border: 1px solid var(--gray-200);
    transition: background .3s, border .3s;
}
body.light .fact-list { background: #ffffff; border-color: var(--gray-200); }
body.dark  .fact-list { background: var(--gray-800); border-color: var(--gray-700); }

.fact-list h2 { font-size: 18px; font-weight: 600; margin-bottom: 16px; }
body.light .fact-list h2 { color: var(--primary); }
body.dark  .fact-list h2 { color: #f1f5f9; }

table { width: 100%; border-collapse: collapse; min-width: 600px; }
th, td { padding: 12px 10px; text-align: left; font-size: 14px; }
body.light th, body.light td { color: var(--gray-700); border-bottom: 1px solid var(--gray-200); }
body.dark  th, body.dark  td { color: var(--gray-300); border-bottom: 1px solid var(--gray-700); }
th { font-weight: 600; padding: 14px 10px; }
body.light th { background: var(--gray-50); color: var(--gray-600); }
body.dark  th { background: var(--gray-900); color: var(--gray-400); }

.verdict-true { color: #27ae60; }
.verdict-false { color: #e74c3c; }
.verdict-misleading { color: #f39c12; }
.verdict-unverified { color: var(--gray-400); }

.btn { padding: 4px 12px; border: none; border-radius: 6px; cursor: pointer; text-decoration: none; display: inline-block; font-size: 12px; font-weight: 500; margin: 2px; transition: opacity .3s; }
.btn:hover { opacity: 0.8; }
.btn-edit { background: #f59e0b; color: #fff; }
.btn-delete { background: #e74c3c; color: #fff; }
.btn-add { background: #27ae60; color: #fff; padding: 8px 18px; font-size: 14px; font-weight: 600; }
.btn-back { background: var(--gray-400); color: #fff; }

.modal {
    display: none;
    position: fixed;
    top: 0; left: 0;
    width: 100%; height: 100%;
    background: rgba(0,0,0,0.6);
    justify-content: center;
    align-items: center;
    z-index: 1000;
    backdrop-filter: blur(4px);
}
.modal-content {
    padding: 32px;
    border-radius: var(--radius-lg);
    max-width: 520px;
    width: 90%;
    max-height: 80vh;
    overflow-y: auto;
    border: 1px solid var(--gray-200);
}
body.light .modal-content { background: #ffffff; border-color: var(--gray-200); }
body.dark  .modal-content { background: var(--gray-800); border-color: var(--gray-700); }
.modal-content h3 { margin-bottom: 16px; font-size: 20px; font-weight: 700; }
body.light .modal-content h3 { color: var(--primary); }
body.dark  .modal-content h3 { color: #f1f5f9; }

.close { float: right; cursor: pointer; font-size: 24px; transition: color .3s; }
body.light .close { color: var(--gray-400); }
body.dark  .close { color: var(--gray-500); }
.close:hover { color: var(--gray-600); }

form input, form select, form textarea {
    width: 100%;
    padding: 10px 14px;
    margin: 6px 0;
    border: 2px solid;
    border-radius: var(--radius);
    font-size: 14px;
    font-family: inherit;
    transition: border-color .3s, background .3s, color .3s;
}
body.light form input, body.light form select, body.light form textarea { background: #fff; color: var(--gray-800); border-color: var(--gray-200); }
body.dark  form input, body.dark form select, body.dark form textarea { background: var(--gray-900); color: var(--gray-200); border-color: var(--gray-700); }
form input:focus, form select:focus, form textarea:focus { outline: none; border-color: var(--accent); box-shadow: 0 0 0 4px rgba(74, 111, 165, 0.15); }

form label { display: block; font-size: 13px; font-weight: 500; margin-top: 8px; }
body.light form label { color: var(--gray-700); }
body.dark  form label { color: var(--gray-300); }
</style>
"""

@app.get("/journalist/dashboard", response_class=HTMLResponse)
def journalist_dashboard(request: Request, current_user: dict = Depends(require_journalist)):
    facts = get_all_facts()
    
    facts_html = ""
    for f in facts:
        # f: (id, claim, verdict, confidence, explanation, source, created_at, created_by_username)
        created_by = f[7] if len(f) > 7 and f[7] else "Admin"
        verdict_class = f"verdict-{f[2].lower()}"
        facts_html += f"""
        <tr>
            <td>{f[0]}</td>
            <td style="max-width:300px;">{f[1][:60]}{'...' if len(f[1]) > 60 else ''}</td>
            <td class="{verdict_class}">{f[2]}</td>
            <td>{f[3]}%</td>
            <td>{f[5] if f[5] else '-'}</td>
            <td><small>{created_by}</small></td>
            <td>
                <button onclick="editFact({f[0]})" class="btn btn-edit">Edit</button>
                <button onclick="deleteFact({f[0]})" class="btn btn-delete">Delete</button>
            </td>
        </tr>
        """
    
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Journalist Dashboard - FactCheck AI</title>
{COMMON_CSS}{JOURNALIST_CSS}
</head>
<body class="light">
<div class="navbar">
    <h1>📰 Journalist Dashboard</h1>
    <div class="nav-links">
        <span style="color:#fff;">👋 {current_user["username"]}</span>
        <a href="/journalist/dashboard" style="color:#fbbf24;">📚 Facts</a>
        <a href="/user/dashboard">Chat</a>
        <a href="/user/logout" style="color:#e74c3c;">Logout</a>
    </div>
</div>
<div class="container">
    <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:20px;">
        <h2 style="margin:0; font-weight:700;">📚 Knowledge Base</h2>
        <button onclick="openAddFactModal()" class="btn btn-add">➕ Add Fact</button>
    </div>
    <div class="fact-list">
        <table>
            <thead>
                <tr><th>ID</th><th>Claim</th><th>Verdict</th><th>Confidence</th><th>Source</th><th>Added By</th><th>Actions</th></tr>
            </thead>
            <tbody>
                {facts_html if facts_html else '<tr><td colspan="7" style="text-align:center; color:var(--gray-400);">No facts in knowledge base.</td></tr>'}
            </tbody>
        </table>
    </div>
    <div style="margin-top:20px;">
        <a href="/" class="btn btn-back">← Back to Home</a>
    </div>
</div>

<div id="factModal" class="modal">
    <div class="modal-content">
        <span class="close" onclick="closeModal()">&times;</span>
        <h3 id="modalTitle">Add Fact</h3>
        <form id="factForm">
            <input type="hidden" id="fact_id">
            <label>Claim</label>
            <input type="text" id="claim" required>
            <label>Verdict</label>
            <select id="verdict">
                <option value="True">✅ True</option>
                <option value="False">❌ False</option>
                <option value="Misleading">⚠️ Misleading</option>
                <option value="Unverified">❓ Unverified</option>
            </select>
            <label>Confidence (0-100)</label>
            <input type="number" id="confidence" min="0" max="100" value="95" required>
            <label>Explanation</label>
            <textarea id="explanation" rows="4" required></textarea>
            <label>Source (optional)</label>
            <input type="text" id="source" placeholder="e.g., WHO, CDC, Government Report">
            <div style="display:flex; gap:10px; margin-top:16px;">
                <button type="submit" style="background:#27ae60; color:#fff; border:none; padding:10px 20px; border-radius:40px; cursor:pointer; font-weight:600;">Save</button>
                <button type="button" onclick="closeModal()" style="background:var(--gray-400); color:#fff; border:none; padding:10px 20px; border-radius:40px; cursor:pointer; font-weight:600;">Cancel</button>
            </div>
        </form>
    </div>
</div>
{TOGGLE_BAR_HTML}
{SHARED_TOGGLE_SCRIPT}
<script>
function openAddFactModal() {{
    document.getElementById('modalTitle').innerText = 'Add Fact';
    document.getElementById('factForm').reset();
    document.getElementById('fact_id').value = '';
    document.getElementById('factModal').style.display = 'flex';
}}

async function editFact(factId) {{
    const response = await fetch('/admin/api/facts/' + factId);
    const fact = await response.json();
    document.getElementById('modalTitle').innerText = 'Edit Fact';
    document.getElementById('fact_id').value = fact.id;
    document.getElementById('claim').value = fact.claim;
    document.getElementById('verdict').value = fact.verdict;
    document.getElementById('confidence').value = fact.confidence;
    document.getElementById('explanation').value = fact.explanation;
    document.getElementById('source').value = fact.source || '';
    document.getElementById('factModal').style.display = 'flex';
}}

async function deleteFact(factId) {{
    if (confirm('Delete this fact permanently?')) {{
        await fetch('/admin/api/facts/' + factId + '/delete', {{ method: 'DELETE' }});
        location.reload();
    }}
}}

document.getElementById('factForm').onsubmit = async function(e) {{
    e.preventDefault();
    const factId = document.getElementById('fact_id').value;
    const data = {{
        claim: document.getElementById('claim').value,
        verdict: document.getElementById('verdict').value,
        confidence: parseInt(document.getElementById('confidence').value),
        explanation: document.getElementById('explanation').value,
        source: document.getElementById('source').value
    }};
    const url = factId ? '/admin/api/facts/' + factId + '/update' : '/admin/api/facts/add';
    const response = await fetch(url, {{
        method: 'POST',
        headers: {{'Content-Type': 'application/json'}},
        body: JSON.stringify(data)
    }});
    if (response.ok) {{
        location.reload();
    }} else {{
        alert('Error saving fact');
    }}
}};

function closeModal() {{
    document.getElementById('factModal').style.display = 'none';
}}

window.onclick = function(event) {{
    if (event.target === document.getElementById('factModal')) {{
        closeModal();
    }}
}};
</script>
</body>
</html>"""

# ==================== ADMIN AUTH ====================
ADMIN_AUTH_CSS = """
<style>
* { margin:0; padding:0; box-sizing:border-box; }
body { font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', 'Inter', Roboto, sans-serif; background: linear-gradient(135deg, #0f172a, #1e293b); min-height:100vh; display:flex; align-items:center; justify-content:center; }
.auth-container { max-width:400px; width:90%; margin:20px auto; }
.auth-card { background:#1e293b; border-radius:20px; padding:40px 32px; box-shadow:0 25px 60px rgba(0,0,0,.5); border:1px solid #334155; }
.auth-logo { text-align:center; margin-bottom:28px; }
.auth-logo h1 { font-size:24px; color:#38bdf8; font-weight:700; }
.auth-logo p { color:#94a3b8; margin-top:6px; font-size:14px; }
.admin-icon { font-size:48px; margin-bottom:12px; }
input { width:100%; padding:14px 16px; margin:10px 0; border:1px solid #334155; border-radius:12px; background:#0f172a; color:#fff; font-size:15px; transition:border-color .3s; }
input:focus { outline:none; border-color:#38bdf8; box-shadow:0 0 0 4px rgba(56,189,248,0.15); }
button { width:100%; background:#38bdf8; color:#0f172a; border:none; padding:14px; font-size:16px; font-weight:600; border-radius:40px; cursor:pointer; margin-top:20px; transition:all .3s; }
button:hover { background:#0ea5e9; transform:translateY(-2px); }
.security-note { text-align:center; margin-top:20px; font-size:12px; color:#64748b; }
.back-link { text-align:center; margin-top:16px; display:block; color:#38bdf8; text-decoration:none; font-size:14px; }
.back-link:hover { opacity:0.8; }
</style>
"""

@app.get("/admin/login", response_class=HTMLResponse)
def admin_login_page():
    return f"""<!DOCTYPE html>
<html><head><meta name="viewport" content="width=device-width, initial-scale=1.0"><title>Admin Login - FactCheck AI</title>{ADMIN_AUTH_CSS}</head>
<body>
<div class="auth-container"><div class="auth-card"><div class="auth-logo"><div class="admin-icon">👑</div><h1>Admin Portal</h1><p>Secure administrator access</p></div>
<form method="post" action="/admin/login">
<input type="text" name="username" placeholder="Admin Username" required autocomplete="off">
<input type="password" name="password" placeholder="Admin Password" required autocomplete="off">
<button type="submit">🔐 Login as Admin</button>
</form>
<div class="security-note">🔒 Secure, isolated admin area</div>
<a href="/" class="back-link">← Return to Main Site</a>
</div></div>
</body></html>"""

@app.post("/admin/login")
async def admin_login(response: RedirectResponse, username: str = Form(...), password: str = Form(...)):
    user = get_user_by_username(username)
    if user and verify_password(password, user[3]) and user[4] == 1 and user[6] == 1:
        token = secrets.token_urlsafe(32)
        admin_sessions[token] = user[0]
        redirect = RedirectResponse(url="/admin/dashboard", status_code=303)
        redirect.set_cookie(key="admin_token", value=token, httponly=True, path="/")
        return redirect
    return HTMLResponse(f"""<!DOCTYPE html><html><head>{ADMIN_AUTH_CSS}</head><body>
<div class="auth-container"><div class="auth-card" style="text-align:center; color:#fca5a5;">❌ Invalid admin credentials<br><a href="/admin/login" class="back-link">← Try Again</a></div></div>
</body></html>""", status_code=401)

@app.get("/admin/logout")
def admin_logout():
    redirect = RedirectResponse(url="/", status_code=303)
    redirect.delete_cookie("admin_token", path="/")
    return redirect

# ==================== ADMIN DASHBOARD ====================
ADMIN_CSS = """
<style>
:root {
    --primary: #2c3e6b;
    --primary-light: #3a5289;
    --accent: #4a6fa5;
    --gray-50: #f8fafc;
    --gray-100: #f1f5f9;
    --gray-200: #e2e8f0;
    --gray-300: #cbd5e1;
    --gray-400: #94a3b8;
    --gray-500: #64748b;
    --gray-600: #475569;
    --gray-700: #334155;
    --gray-800: #1e293b;
    --gray-900: #0f172a;
    --radius: 12px;
    --radius-lg: 20px;
    --shadow: 0 4px 24px rgba(0,0,0,0.06);
}

*, *::before, *::after { margin:0; padding:0; box-sizing:border-box; }
body { font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', 'Inter', Roboto, sans-serif; transition: background .4s, color .4s; }
body.dark  { background:var(--gray-900); color:var(--gray-200); }
body.light { background:var(--gray-50); color:var(--gray-800); }

.admin-nav {
    padding: 16px 24px;
    display: flex;
    justify-content: space-between;
    align-items: center;
    flex-wrap: wrap;
    gap: 10px;
    border-bottom: 1px solid var(--gray-200);
    transition: background .3s, border .3s;
}
body.dark  .admin-nav { background:var(--gray-800); border-color:var(--gray-700); }
body.light .admin-nav { background:#ffffff; border-color:var(--gray-200); }
.admin-nav h1 { font-size:20px; font-weight:700; }
body.dark  .admin-nav h1 { color:#f1f5f9; }
body.light .admin-nav h1 { color:var(--primary); }
.admin-nav span, .admin-nav a { transition:color .3s; }
body.dark  .admin-nav span { color:var(--gray-300); }
body.light .admin-nav span { color:var(--gray-600); }
body.dark  .admin-nav a { color:var(--gray-400); }
body.light .admin-nav a { color:var(--gray-600); }
body.dark  .admin-nav a:hover { color:var(--accent); }

.admin-theme-toggle { background:none; border:none; cursor:pointer; font-size:18px; width:36px; height:36px; border-radius:50%; transition:all .3s; }
body.dark  .admin-theme-toggle { background:var(--gray-700); color:#fbbf24; }
body.light .admin-theme-toggle { background:var(--gray-200); color:var(--gray-700); }

.container { max-width:1400px; margin:0 auto; padding:20px 24px 60px; }

.search-section { border-radius:var(--radius); padding:16px 20px; margin-bottom:20px; border:1px solid var(--gray-200); transition:background .3s, border .3s; }
body.dark  .search-section { background:var(--gray-800); border-color:var(--gray-700); }
body.light .search-section { background:#ffffff; border-color:var(--gray-200); }
.search-section h3 { font-size:15px; margin-bottom:12px; }
body.dark  .search-section h3 { color:#f1f5f9; }
body.light .search-section h3 { color:var(--gray-700); }

.admin-search { display:flex; gap:10px; max-width:400px; }
.admin-search-input { flex:1; padding:10px 14px; border:2px solid var(--gray-200); border-radius:var(--radius); font-size:14px; transition:border-color .3s, background .3s, color .3s; }
body.dark  .admin-search-input { background:var(--gray-900); color:var(--gray-200); border-color:var(--gray-700); }
body.light .admin-search-input { background:#fff; color:var(--gray-800); border-color:var(--gray-200); }
.admin-search-input:focus { outline:none; border-color:var(--accent); box-shadow:0 0 0 4px rgba(74,111,165,0.15); }

.admin-search-btn { padding:10px 16px; border:none; border-radius:var(--radius); cursor:pointer; font-weight:600; transition:background .3s; }
.admin-search-btn { background:var(--accent); color:#fff; }
.admin-search-btn:hover { opacity:0.85; }
.admin-clear-btn { background:var(--gray-400) !important; color:#fff !important; }

.stats-grid { display:grid; grid-template-columns:repeat(6,1fr); gap:12px; margin-bottom:20px; }
@media (max-width:900px) { .stats-grid { grid-template-columns:repeat(3,1fr); } }
@media (max-width:500px) { .stats-grid { grid-template-columns:repeat(2,1fr); } }

.stat-card { padding:16px; border-radius:var(--radius); text-align:center; border:1px solid var(--gray-200); transition:background .3s, border .3s; }
body.dark  .stat-card { background:var(--gray-800); border-color:var(--gray-700); }
body.light .stat-card { background:#ffffff; border-color:var(--gray-200); }
.stat-number { font-size:24px; font-weight:700; color:var(--accent); }
.stat-label  { font-size:11px; margin-top:4px; text-transform:uppercase; letter-spacing:0.3px; }
body.dark  .stat-label { color:var(--gray-500); }
body.light .stat-label { color:var(--gray-400); }

.two-columns { display:grid; grid-template-columns:repeat(2,1fr); gap:16px; margin-bottom:20px; }
@media (max-width:700px) { .two-columns { grid-template-columns:1fr; } }

.card { padding:20px; border-radius:var(--radius); border:1px solid var(--gray-200); transition:background .3s, border .3s; }
body.dark  .card { background:var(--gray-800); border-color:var(--gray-700); }
body.light .card { background:#ffffff; border-color:var(--gray-200); }
.card h3 { font-size:15px; font-weight:600; margin-bottom:12px; }
body.dark  .card h3 { color:#f1f5f9; }
body.light .card h3 { color:var(--gray-700); }

.fact-table, .users-table { padding:20px; border-radius:var(--radius); overflow-x:auto; margin-top:16px; border:1px solid var(--gray-200); transition:background .3s, border .3s; }
body.dark  .fact-table, body.dark  .users-table { background:var(--gray-800); border-color:var(--gray-700); }
body.light .fact-table, body.light .users-table { background:#ffffff; border-color:var(--gray-200); }
.fact-table h2, .users-table h2 { font-size:16px; font-weight:600; margin-bottom:12px; }
body.dark  .fact-table h2, body.dark  .users-table h2 { color:#f1f5f9; }
body.light .fact-table h2, body.light .users-table h2 { color:var(--gray-700); }

table { width:100%; border-collapse:collapse; min-width:600px; }
th, td { padding:10px 8px; text-align:left; font-size:13px; }
body.dark  th, body.dark  td { color:var(--gray-300); border-bottom:1px solid var(--gray-700); }
body.light th, body.light td { color:var(--gray-700); border-bottom:1px solid var(--gray-200); }
th { font-weight:600; padding:12px 8px; }
body.dark  th { background:var(--gray-900); color:var(--gray-400); }
body.light th { background:var(--gray-50); color:var(--gray-600); }

.verdict-true { color:#27ae60; }
.verdict-false { color:#e74c3c; }
.verdict-misleading { color:#f39c12; }
.verdict-unverified { color:var(--gray-400); }
.status-active { color:#27ae60; }
.status-inactive { color:#e74c3c; }

.btn { padding:4px 10px; border:none; border-radius:6px; cursor:pointer; text-decoration:none; display:inline-block; font-size:11px; font-weight:500; margin:2px; transition:opacity .3s; }
.btn:hover { opacity:0.8; }
.btn-add  { padding:8px 18px; font-size:13px; font-weight:600; background:#27ae60; color:#fff; }
.btn-view { background:var(--accent); color:#fff; }
.btn-edit { background:#f59e0b; color:#fff; }
.btn-delete { background:#e74c3c; color:#fff; }

.back-link { text-decoration:none; font-size:14px; font-weight:500; transition:color .3s; }
body.dark  .back-link { color:var(--accent); }
body.light .back-link { color:var(--primary); }
.back-link:hover { opacity:0.7; }

canvas { max-height:180px; width:100%; }

.modal { display:none; position:fixed; top:0; left:0; width:100%; height:100%; background:rgba(0,0,0,0.6); justify-content:center; align-items:center; z-index:1000; backdrop-filter:blur(4px); }
.modal-content { padding:32px; border-radius:var(--radius-lg); max-width:520px; width:90%; max-height:80vh; overflow-y:auto; border:1px solid var(--gray-200); }
body.dark  .modal-content { background:var(--gray-800); border-color:var(--gray-700); }
body.light .modal-content { background:#ffffff; border-color:var(--gray-200); }
.modal-content h3 { margin-bottom:16px; font-size:20px; font-weight:700; }
body.dark  .modal-content h3 { color:#f1f5f9; }
body.light .modal-content h3 { color:var(--primary); }

.close { float:right; cursor:pointer; font-size:24px; transition:color .3s; }
body.dark  .close { color:var(--gray-500); }
body.light .close { color:var(--gray-400); }
.close:hover { color:var(--gray-600); }

form input, form select, form textarea { width:100%; padding:10px 14px; margin:6px 0; border:2px solid var(--gray-200); border-radius:var(--radius); font-size:14px; font-family:inherit; transition:border-color .3s, background .3s, color .3s; }
body.dark  form input, body.dark form select, body.dark form textarea { background:var(--gray-900); color:var(--gray-200); border-color:var(--gray-700); }
body.light form input, body.light form select, body.light form textarea { background:#fff; color:var(--gray-800); border-color:var(--gray-200); }
form input:focus, form select:focus, form textarea:focus { outline:none; border-color:var(--accent); box-shadow:0 0 0 4px rgba(74,111,165,0.15); }
form label { font-size:13px; font-weight:500; display:block; margin-top:8px; }
body.dark  form label { color:var(--gray-300); }
body.light form label { color:var(--gray-700); }
</style>
<script src="https://cdn.jsdelivr.net/npm/chart.js"></script>
"""

@app.get("/admin/dashboard", response_class=HTMLResponse)
def admin_dashboard(request: Request, admin: dict = Depends(require_admin)):
    search_query = request.query_params.get("search", "")
    stats = get_stats()
    users = get_all_users()
    facts = get_all_facts()
    all_history = get_all_history_for_admin(search_query if search_query else None)
    journalist_stats = get_fact_stats_by_journalist()

    conn = sqlite3.connect("factcheck.db")
    c = conn.cursor()
    c.execute("SELECT COUNT(*) FROM users WHERE is_active=1 AND is_admin=0")
    active_users = c.fetchone()[0]
    c.execute("SELECT COUNT(*) FROM users WHERE is_active=0 AND is_admin=0")
    inactive_users = c.fetchone()[0]
    c.execute("SELECT date(created_at), COUNT(*) FROM history WHERE created_at >= date('now','-7 days') GROUP BY date(created_at) ORDER BY date(created_at)")
    daily_data = c.fetchall()
    c.execute("SELECT u.username, COUNT(h.id) FROM users u LEFT JOIN history h ON u.id=h.user_id WHERE u.is_admin=0 GROUP BY u.id ORDER BY COUNT(h.id) DESC LIMIT 5")
    top_users = c.fetchall()
    c.execute("SELECT verdict, COUNT(*) FROM history GROUP BY verdict")
    verdict_data = c.fetchall()
    conn.close()

    daily_labels = json.dumps([row[0] for row in daily_data])
    daily_counts = json.dumps([row[1] for row in daily_data])
    verdict_counts = {row[0]: row[1] for row in verdict_data}

    # Journalist Stats Table
    journalist_stats_html = ""
    for stat in journalist_stats:
        # stat: (id, username, fact_count, true_count, false_count, misleading_count)
        journalist_stats_html += f"""
        <tr>
            <td>{stat[0]}</td>
            <td><strong>{stat[1]}</strong></td>
            <td>{stat[2]}</td>
            <td style="color:#27ae60;">{stat[3]}</td>
            <td style="color:#e74c3c;">{stat[4]}</td>
            <td style="color:#f39c12;">{stat[5]}</td>
            <td><a href="/admin/journalist/{stat[0]}/facts" class="btn btn-view">View Facts</a></td>
        </tr>
        """
    no_journalist_stats = '<tr><td colspan="7" style="text-align:center;color:var(--gray-400);">No journalists have added facts yet.</td></tr>' if not journalist_stats_html else ""

    top_users_html = ""
    for i, user in enumerate(top_users, 1):
        top_users_html += f'<div style="display:flex;justify-content:space-between;padding:8px 0;border-bottom:1px solid var(--gray-700);"><span><strong>#{i}</strong> {user[0]}</span><span style="color:var(--accent);">{user[1]} verifications</span></div>'
    if not top_users_html:
        top_users_html = '<div style="padding:20px;text-align:center;color:var(--gray-400);">No data yet</div>'

    users_html = ""
    for u in users:
        if u[3] == 1: continue
        role = "Admin" if u[3] == 1 else ("Journalist" if u[4] == 1 else "User")
        users_html += f'<tr><td>{u[0]}</td><td>{u[1]}</td><td>{u[2][:25]}{"..." if len(u[2])>25 else ""}</td><td>{role}</td><td class="status-{"active" if u[5] else "inactive"}">{"Active" if u[5] else "Disabled"}</td><td><a href="/admin/user/{u[0]}" class="btn btn-view">View</a>{"<button onclick=\"toggleJournalist("+str(u[0])+","+str(not u[4]).lower()+",this)\" class=\"btn btn-edit\">" + ("Demote" if u[4] else "Promote") + "</button>" if u[3] == 0 else ""}<button onclick="toggleStatus({u[0]},{str(not u[5]).lower()})" class="btn btn-edit">{"Disable" if u[5] else "Enable"}</button><button onclick="deleteUser({u[0]})" class="btn btn-delete">Delete</button></td></tr>'

    facts_html = ""
    for f in facts:
        # f: (id, claim, verdict, confidence, explanation, source, created_at, created_by_username)
        created_by = f[7] if len(f) > 7 and f[7] else "Admin"
        verdict_class = f"verdict-{f[2].lower()}"
        facts_html += f'<tr><td>{f[0]}</td><td style="max-width:300px;">{f[1][:60]}{"..." if len(f[1])>60 else ""}</td><td class="{verdict_class}">{f[2]}</td><td>{f[3]}%</td><td>{f[5] if f[5] else "-"}</td><td><small>{created_by}</small></td><td><button onclick="editFact({f[0]})" class="btn btn-edit">Edit</button><button onclick="deleteFact({f[0]})" class="btn btn-delete">Delete</button></td></tr>'

    history_html = ""
    for h in all_history:
        user_display = "👤 Guest" if h[7] == 1 else f"👤 {h[1]}"
        history_html += f'<tr><td>{h[0]}</td><td>{user_display}</td><td style="max-width:250px;">{h[2][:50]}{"..." if len(h[2])>50 else ""}</td><td>{h[3]}</td><td>{h[4]}%</td><td><small>{h[6]}</small></td></tr>'

    no_history_row = '<tr><td colspan="6" style="text-align:center;color:var(--gray-400);">No history found</td></tr>' if not history_html else ""
    no_users_row   = '<tr><td colspan="6" style="text-align:center;color:var(--gray-400);">No users found</td></tr>'   if not users_html   else ""
    no_facts_row   = '<tr><td colspan="7" style="text-align:center;color:var(--gray-400);">No facts</td></tr>'         if not facts_html   else ""
    search_badge   = f'<span style="display:inline-block;background:var(--accent);color:#fff;padding:4px 12px;border-radius:40px;font-size:12px;font-weight:600;margin-left:10px;">🔍 "{search_query}"</span>' if search_query else ''

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Admin Dashboard - FactCheck AI</title>
{ADMIN_CSS}
</head>
<body class="dark">
<div class="admin-nav">
    <div style="display:flex;align-items:center;gap:10px;">
        <h1>👑 Admin Dashboard</h1>
        <button class="admin-theme-toggle" onclick="toggleAdminTheme()" id="adminThemeToggle">☀️</button>
    </div>
    <div><span>Welcome, {admin["username"]}</span> | <a href="/admin/logout" style="color:#e74c3c;">Logout</a></div>
</div>
<div class="container">
<div class="search-section">
    <h3>🔍 Search History {search_badge}</h3>
    <div class="admin-search">
        <input type="text" id="historySearch" class="admin-search-input" placeholder="Search by keyword..." value="{search_query}">
        <button class="admin-search-btn" onclick="searchHistory()">Search</button>
        <button class="admin-search-btn admin-clear-btn" onclick="clearSearch()">Clear</button>
    </div>
</div>
<div class="stats-grid">
    <div class="stat-card"><div class="stat-number">{stats['total_users']}</div><div class="stat-label">Regular Users</div></div>
    <div class="stat-card"><div class="stat-number">{stats['total_journalists']}</div><div class="stat-label">Journalists</div></div>
    <div class="stat-card"><div class="stat-number">{stats['guest_count']}</div><div class="stat-label">Guest Interactions</div></div>
    <div class="stat-card"><div class="stat-number">{active_users}</div><div class="stat-label">Active Users</div></div>
    <div class="stat-card"><div class="stat-number">{inactive_users}</div><div class="stat-label">Inactive Users</div></div>
    <div class="stat-card"><div class="stat-number">{stats['facts_count']}</div><div class="stat-label">Facts</div></div>
</div>
<div class="two-columns">
    <div class="card"><h3>📈 Verifications per Day</h3><canvas id="dailyChart"></canvas></div>
    <div class="card"><h3>🏆 Top Active Users</h3>{top_users_html}</div>
</div>
<div class="card">
    <h3>📊 Verdict Distribution</h3>
    <div style="display:flex;gap:20px;flex-wrap:wrap;">
        <div>✅ True: {verdict_counts.get('True',0)}</div>
        <div>❌ False: {verdict_counts.get('False',0)}</div>
        <div>⚠️ Misleading: {verdict_counts.get('Misleading',0)}</div>
        <div>❓ Unverified: {verdict_counts.get('Unverified',0)}</div>
    </div>
</div>

<!-- Journalist Statistics -->
<div class="fact-table">
    <h2>📊 Journalist Contribution Statistics</h2>
    <table>
        <thead>
            <tr>
                <th>ID</th>
                <th>Journalist</th>
                <th>Total Facts</th>
                <th>✅ True</th>
                <th>❌ False</th>
                <th>⚠️ Misleading</th>
                <th>Actions</th>
            </tr>
        </thead>
        <tbody>
            {journalist_stats_html if journalist_stats_html else no_journalist_stats}
        </tbody>
    </table>
</div>

<div class="fact-table">
    <div style="display:flex;justify-content:space-between;align-items:center;">
        <h2>📚 All Facts (with Journalist Attribution)</h2>
        <button onclick="openAddFactModal()" class="btn btn-add">➕ Add Fact</button>
    </div>
    <table>
        <thead>
            <tr><th>ID</th><th>Claim</th><th>Verdict</th><th>Confidence</th><th>Source</th><th>Added By</th><th>Actions</th></tr>
        </thead>
        <tbody>{facts_html if facts_html else no_facts_row}</tbody>
    </table>
</div>

<div class="users-table">
    <h2>👥 All Users</h2>
    <table><thead><tr><th>ID</th><th>Username</th><th>Email</th><th>Role</th><th>Status</th><th>Actions</th></tr></thead>
    <tbody>{users_html if users_html else no_users_row}</tbody></table>
</div>
<div class="users-table">
    <h2>📜 All Activity (Registered + Guests)</h2>
    <table><thead><tr><th>ID</th><th>User</th><th>Question</th><th>Verdict</th><th>Confidence</th><th>Date</th></tr></thead>
    <tbody>{history_html if history_html else no_history_row}</tbody></table>
</div>
<div style="margin-top:20px; display:flex; gap:16px; flex-wrap:wrap;">
    <a href="/admin/journalist-requests" class="back-link" style="display:inline-block;">📰 Manage Journalist Requests</a>
    <a href="/" class="back-link">← Return to Main Site</a>
</div>
</div>

<div id="factModal" class="modal">
    <div class="modal-content">
        <span class="close" onclick="closeModal()">&times;</span>
        <h3 id="modalTitle">Add Fact</h3>
        <form id="factForm">
            <input type="hidden" id="fact_id">
            <label>Claim</label><input type="text" id="claim" required>
            <label>Verdict</label>
            <select id="verdict"><option value="True">True</option><option value="False">False</option><option value="Misleading">Misleading</option><option value="Unverified">Unverified</option></select>
            <label>Confidence (0–100)</label><input type="number" id="confidence" min="0" max="100" value="95" required>
            <label>Explanation</label><textarea id="explanation" rows="4" required></textarea>
            <label>Source</label><input type="text" id="source">
            <div style="display:flex;gap:10px;margin-top:16px;">
                <button type="submit" style="background:#27ae60;color:#fff;border:none;padding:10px 20px;border-radius:40px;cursor:pointer;font-weight:600;">Save</button>
                <button type="button" onclick="closeModal()" style="background:var(--gray-400);color:#fff;border:none;padding:10px 20px;border-radius:40px;cursor:pointer;font-weight:600;">Cancel</button>
            </div>
        </form>
    </div>
</div>
{TOGGLE_BAR_HTML}
{SHARED_TOGGLE_SCRIPT}
<script>
function setAdminTheme(theme) {{
    document.body.classList.remove('dark','light');
    document.body.classList.add(theme);
    localStorage.setItem('factcheck_admin_theme', theme);
    document.getElementById('adminThemeToggle').textContent = theme === 'dark' ? '☀️' : '🌙';
}}
function toggleAdminTheme() {{
    setAdminTheme(document.body.classList.contains('dark') ? 'light' : 'dark');
}}
document.addEventListener('DOMContentLoaded', function() {{
    var saved = localStorage.getItem('factcheck_admin_theme') || 'dark';
    setAdminTheme(saved);
}});

function searchHistory() {{ var term=document.getElementById('historySearch').value; if(term) window.location.href='/admin/dashboard?search='+encodeURIComponent(term); else alert('Enter search term'); }}
function clearSearch()   {{ window.location.href='/admin/dashboard'; }}

new Chart(document.getElementById('dailyChart'), {{
    type:'line',
    data:{{ labels:{daily_labels}, datasets:[{{ label:'Verifications', data:{daily_counts}, borderColor:'#4a6fa5', fill:true, tension:0.3, backgroundColor:'rgba(74,111,165,0.1)' }}] }},
    options:{{ responsive:true, scales:{{ y:{{ ticks:{{color:'#94a3b8'}}, grid:{{color:'#334155'}} }}, x:{{ ticks:{{color:'#94a3b8'}}, grid:{{color:'#334155'}} }} }} }}
}});

async function toggleStatus(userId, activate) {{ await fetch('/admin/api/users/'+userId+'/toggle',{{method:'POST',headers:{{'Content-Type':'application/json'}},body:JSON.stringify({{activate:activate}})}}); location.reload(); }}
async function deleteUser(userId)  {{ if(confirm('Delete user permanently? All their data will be lost.')) {{ await fetch('/admin/api/users/'+userId+'/delete',{{method:'DELETE'}}); location.reload(); }} }}
async function toggleJournalist(userId, promote, btn) {{
    var action = promote ? 'promote' : 'demote';
    if(!confirm('Are you sure you want to ' + action + ' this user to journalist?')) return;
    var r = await fetch('/admin/api/users/'+userId+'/journalist', {{method:'POST',headers:{{'Content-Type':'application/json'}},body:JSON.stringify({{promote:promote}})}});
    if(r.ok) location.reload(); else alert('Failed to update role');
}}

function openAddFactModal() {{ document.getElementById('modalTitle').innerText='Add Fact'; document.getElementById('factForm').reset(); document.getElementById('fact_id').value=''; document.getElementById('factModal').style.display='flex'; }}
async function editFact(factId) {{
    var r=await fetch('/admin/api/facts/'+factId); var fact=await r.json();
    document.getElementById('modalTitle').innerText='Edit Fact';
    document.getElementById('fact_id').value=fact.id;
    document.getElementById('claim').value=fact.claim;
    document.getElementById('verdict').value=fact.verdict;
    document.getElementById('confidence').value=fact.confidence;
    document.getElementById('explanation').value=fact.explanation;
    document.getElementById('source').value=fact.source||'';
    document.getElementById('factModal').style.display='flex';
}}
async function deleteFact(factId) {{ if(confirm('Delete fact?')) {{ await fetch('/admin/api/facts/'+factId+'/delete',{{method:'DELETE'}}); location.reload(); }} }}
document.getElementById('factForm').onsubmit=async function(e){{
    e.preventDefault();
    var factId=document.getElementById('fact_id').value;
    var data={{claim:document.getElementById('claim').value,verdict:document.getElementById('verdict').value,confidence:parseInt(document.getElementById('confidence').value),explanation:document.getElementById('explanation').value,source:document.getElementById('source').value}};
    var url=factId?'/admin/api/facts/'+factId+'/update':'/admin/api/facts/add';
    var r=await fetch(url,{{method:'POST',headers:{{'Content-Type':'application/json'}},body:JSON.stringify(data)}});
    if(r.ok) location.reload(); else alert('Error');
}};
function closeModal() {{ document.getElementById('factModal').style.display='none'; }}
window.onclick=function(event){{ if(event.target===document.getElementById('factModal')) closeModal(); }};
</script>
</body>
</html>"""

# ==================== ADMIN API ENDPOINTS ====================
@app.post("/admin/api/users/{user_id}/toggle")
async def admin_toggle_user(user_id: int, request: Request, admin: dict = Depends(require_admin)):
    data = await request.json()
    toggle_user_status(user_id, data.get("activate", False))
    return {"status": "ok"}

@app.post("/admin/api/users/{user_id}/journalist")
async def admin_toggle_journalist(user_id: int, request: Request, admin: dict = Depends(require_admin)):
    data = await request.json()
    promote = data.get("promote", False)
    if promote:
        promote_to_journalist(user_id)
    else:
        demote_journalist(user_id)
    return {"status": "ok"}

@app.delete("/admin/api/users/{user_id}/delete")
async def admin_delete_user(user_id: int, admin: dict = Depends(require_admin)):
    delete_user(user_id)
    return {"status": "ok"}

@app.get("/admin/user/{user_id}", response_class=HTMLResponse)
async def admin_user_detail(request: Request, user_id: int, admin: dict = Depends(require_admin)):
    search_query = request.query_params.get("search", "")
    user = get_user_by_id(user_id)
    if not user:
        return HTMLResponse("<h3 style='color:white;'>User not found</h3><a href='/admin/dashboard' style='color:#4a6fa5;'>Back</a>", status_code=404)
    history = get_user_history_for_admin(user_id, search_query if search_query else None)
    history_html = ""
    for h in history:
        deleted_badge = '<span style="background:var(--gray-400);color:#fff;padding:2px 8px;border-radius:4px;font-size:10px;margin-left:6px;">Deleted</span>' if h[6] == 1 else ''
        history_html += f'<tr><td>{h[1][:50]}{"..." if len(h[1])>50 else ""} {deleted_badge}</td><td>{h[2]}</td><td>{h[3]}%</td><td><small>{h[5]}</small></td></tr>'

    search_badge_html = f'<div style="margin-top:10px;"><span style="background:var(--accent);color:#fff;padding:4px 12px;border-radius:40px;font-size:12px;font-weight:600;">🔍 "{search_query}"</span> <a href="/admin/user/{user_id}" style="color:var(--accent);font-size:12px;margin-left:10px;">Clear</a></div>' if search_query else ''
    no_history_row = '<tr><td colspan="4" style="text-align:center;color:var(--gray-400);">No history found</td></tr>' if not history_html else ''

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>User Details - FactCheck AI</title>
{ADMIN_CSS}
</head>
<body class="dark">
<div class="admin-nav">
    <div style="display:flex;align-items:center;gap:10px;">
        <h1>👤 User Details</h1>
        <button class="admin-theme-toggle" onclick="toggleAdminTheme()" id="adminThemeToggle">☀️</button>
    </div>
    <div><span>👑 {admin["username"]}</span> | <a href="/admin/logout" style="color:#e74c3c;">Logout</a></div>
</div>
<div class="container">
<div style="border-radius:var(--radius);padding:20px;margin-bottom:16px;border:1px solid var(--gray-200);">
    <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px;">
        <div>
            <p><strong>Username:</strong> {user[1]}</p>
            <p><strong>Email:</strong> {user[2]}</p>
            <p><strong>Role:</strong> {"Admin" if user[3] else ("Journalist" if user[4] else "User")}</p>
            <p><strong>Status:</strong> {"✅ Active" if user[5] else "❌ Disabled"}</p>
            <p><strong>Joined:</strong> {user[6]}</p>
        </div>
        <div style="min-width:200px;">
            <div style="display:flex;gap:8px;">
                <input type="text" id="historySearch" class="admin-search-input" placeholder="Search history..." value="{search_query}">
                <button class="admin-search-btn" onclick="searchHistory()">🔍</button>
                <button class="admin-search-btn admin-clear-btn" onclick="clearHistorySearch()">✕</button>
            </div>
        </div>
    </div>
    {search_badge_html}
    <p style="margin-top:12px;font-size:12px;color:var(--gray-500);"><em>📌 Items marked "Deleted" are still visible to you as admin</em></p>
</div>
<div class="users-table">
    <h2>📜 Complete History</h2>
    <table><thead><tr><th>Question</th><th>Verdict</th><th>Confidence</th><th>Date</th></tr></thead>
    <tbody>{history_html if history_html else no_history_row}</tbody></table>
</div>
<div style="margin-top:20px;"><a href="/admin/dashboard" class="back-link">← Back to Dashboard</a></div>
</div>
{TOGGLE_BAR_HTML}
{SHARED_TOGGLE_SCRIPT}
<script>
function setAdminTheme(theme) {{
    document.body.classList.remove('dark','light');
    document.body.classList.add(theme);
    localStorage.setItem('factcheck_admin_theme', theme);
    document.getElementById('adminThemeToggle').textContent = theme === 'dark' ? '☀️' : '🌙';
}}
function toggleAdminTheme() {{
    setAdminTheme(document.body.classList.contains('dark') ? 'light' : 'dark');
}}
document.addEventListener('DOMContentLoaded', function() {{
    var saved = localStorage.getItem('factcheck_admin_theme') || 'dark';
    setAdminTheme(saved);
}});
function searchHistory()     {{ var t=document.getElementById('historySearch').value; if(t) window.location.href='/admin/user/{user_id}?search='+encodeURIComponent(t); else alert('Enter search term'); }}
function clearHistorySearch(){{ window.location.href='/admin/user/{user_id}'; }}
</script>
</body>
</html>"""

# ==================== ADMIN JOURNALIST DETAIL ====================
@app.get("/admin/journalist/{journalist_id}/facts", response_class=HTMLResponse)
async def admin_journalist_facts(request: Request, journalist_id: int, admin: dict = Depends(require_admin)):
    journalist = get_user_by_id(journalist_id)
    if not journalist:
        return HTMLResponse("<h3 style='color:white;'>Journalist not found</h3><a href='/admin/dashboard' style='color:#4a6fa5;'>Back</a>", status_code=404)
    
    facts = get_facts_by_journalist(journalist_id)
    
    facts_html = ""
    for f in facts:
        verdict_class = f"verdict-{f[2].lower()}"
        facts_html += f"""
        <tr>
            <td>{f[0]}</td>
            <td style="max-width:300px;">{f[1][:60]}{'...' if len(f[1]) > 60 else ''}</td>
            <td class="{verdict_class}">{f[2]}</td>
            <td>{f[3]}%</td>
            <td>{f[5] if f[5] else '-'}</td>
            <td><small>{f[6]}</small></td>
            <td>
                <button onclick="editFact({f[0]})" class="btn btn-edit">Edit</button>
                <button onclick="deleteFact({f[0]})" class="btn btn-delete">Delete</button>
            </td>
        </tr>
        """
    no_facts = '<tr><td colspan="7" style="text-align:center;color:var(--gray-400);">This journalist has not added any facts yet.</td></tr>' if not facts_html else ""
    
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Journalist Facts - {journalist[1]}</title>
{ADMIN_CSS}
</head>
<body class="dark">
<div class="admin-nav">
    <div style="display:flex;align-items:center;gap:10px;">
        <h1>📰 Facts by {journalist[1]}</h1>
        <button class="admin-theme-toggle" onclick="toggleAdminTheme()" id="adminThemeToggle">☀️</button>
    </div>
    <div><span>👑 {admin["username"]}</span> | <a href="/admin/logout" style="color:#e74c3c;">Logout</a></div>
</div>
<div class="container">
    <div style="margin-bottom:16px;">
        <p><strong>Journalist:</strong> {journalist[1]}</p>
        <p><strong>Email:</strong> {journalist[2]}</p>
        <p><strong>Joined:</strong> {journalist[6]}</p>
        <p><strong>Total Facts Added:</strong> {len(facts)}</p>
    </div>
    <div class="fact-table">
        <h2>📚 Facts Added by {journalist[1]}</h2>
        <table>
            <thead>
                <tr><th>ID</th><th>Claim</th><th>Verdict</th><th>Confidence</th><th>Source</th><th>Added On</th><th>Actions</th></tr>
            </thead>
            <tbody>{facts_html if facts_html else no_facts}</tbody>
        </table>
    </div>
    <div style="margin-top:20px;">
        <a href="/admin/dashboard" class="back-link">← Back to Dashboard</a>
    </div>
</div>
{TOGGLE_BAR_HTML}
{SHARED_TOGGLE_SCRIPT}
<script>
function setAdminTheme(theme) {{
    document.body.classList.remove('dark','light');
    document.body.classList.add(theme);
    localStorage.setItem('factcheck_admin_theme', theme);
    document.getElementById('adminThemeToggle').textContent = theme === 'dark' ? '☀️' : '🌙';
}}
function toggleAdminTheme() {{
    setAdminTheme(document.body.classList.contains('dark') ? 'light' : 'dark');
}}
document.addEventListener('DOMContentLoaded', function() {{
    var saved = localStorage.getItem('factcheck_admin_theme') || 'dark';
    setAdminTheme(saved);
}});

async function editFact(factId) {{
    var r=await fetch('/admin/api/facts/'+factId); var fact=await r.json();
    document.getElementById('modalTitle').innerText='Edit Fact';
    document.getElementById('fact_id').value=fact.id;
    document.getElementById('claim').value=fact.claim;
    document.getElementById('verdict').value=fact.verdict;
    document.getElementById('confidence').value=fact.confidence;
    document.getElementById('explanation').value=fact.explanation;
    document.getElementById('source').value=fact.source||'';
    document.getElementById('factModal').style.display='flex';
}}
async function deleteFact(factId) {{ if(confirm('Delete fact?')) {{ await fetch('/admin/api/facts/'+factId+'/delete',{{method:'DELETE'}}); location.reload(); }} }}
</script>
</body>
</html>"""

# ==================== ADMIN JOURNALIST REQUEST MANAGEMENT ====================
@app.get("/admin/journalist-requests", response_class=HTMLResponse)
def admin_journalist_requests(request: Request, admin: dict = Depends(require_admin)):
    status_filter = request.query_params.get("status", "pending")
    requests = get_journalist_requests(status=status_filter)
    
    requests_html = ""
    for req in requests:
        status_color = {
            "pending": "🟡",
            "approved": "✅",
            "rejected": "❌"
        }.get(req[11], "❓")
        
        requests_html += f"""
        <tr>
            <td>{req[0]}</td>
            <td><strong>{req[2]}</strong><br><small style="color:var(--gray-400);">@{req[15]}</small></td>
            <td>{req[3]}</td>
            <td>{req[4]}</td>
            <td><a href="mailto:{req[5]}" style="color:var(--accent);">{req[5]}</a></td>
            <td>
                <a href="#" onclick="viewRequest({req[0]})" class="btn btn-view">View</a>
                <button onclick="approveRequest({req[0]})" class="btn btn-edit" style="background:#27ae60;">Approve</button>
                <button onclick="rejectRequest({req[0]})" class="btn btn-delete">Reject</button>
            </td>
            <td>{status_color} {req[11]}</td>
            <td><small>{req[13]}</small></td>
        </tr>
        """
    
    no_requests = '<tr><td colspan="8" style="text-align:center;color:var(--gray-400);">No requests found</td></tr>' if not requests_html else ""
    
    pending_count = len(get_journalist_requests(status="pending"))
    approved_count = len(get_journalist_requests(status="approved"))
    rejected_count = len(get_journalist_requests(status="rejected"))
    
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Journalist Requests - Admin</title>
{ADMIN_CSS}
</head>
<body class="dark">
<div class="admin-nav">
    <div style="display:flex;align-items:center;gap:10px;">
        <h1>📰 Journalist Requests</h1>
        <button class="admin-theme-toggle" onclick="toggleAdminTheme()" id="adminThemeToggle">☀️</button>
    </div>
    <div><span>👑 {admin["username"]}</span> | <a href="/admin/logout" style="color:#e74c3c;">Logout</a></div>
</div>
<div class="container">
    <div style="display:flex;gap:10px;margin-bottom:20px;flex-wrap:wrap;">
        <a href="/admin/journalist-requests?status=pending" class="btn" style="background:{'var(--accent)' if status_filter=='pending' else 'var(--gray-700)'};color:#fff;padding:8px 16px;border-radius:40px;text-decoration:none;font-weight:500;">
            🟡 Pending ({pending_count})
        </a>
        <a href="/admin/journalist-requests?status=approved" class="btn" style="background:{'var(--accent)' if status_filter=='approved' else 'var(--gray-700)'};color:#fff;padding:8px 16px;border-radius:40px;text-decoration:none;font-weight:500;">
            ✅ Approved ({approved_count})
        </a>
        <a href="/admin/journalist-requests?status=rejected" class="btn" style="background:{'var(--accent)' if status_filter=='rejected' else 'var(--gray-700)'};color:#fff;padding:8px 16px;border-radius:40px;text-decoration:none;font-weight:500;">
            ❌ Rejected ({rejected_count})
        </a>
        <a href="/admin/journalist-requests?status=all" class="btn" style="background:{'var(--accent)' if status_filter=='all' else 'var(--gray-700)'};color:#fff;padding:8px 16px;border-radius:40px;text-decoration:none;font-weight:500;">
            📋 All
        </a>
    </div>
    
    <div class="users-table">
        <h2>📋 Journalist Verification Requests</h2>
        <table>
            <thead>
                <tr>
                    <th>ID</th>
                    <th>Applicant</th>
                    <th>Media Outlet</th>
                    <th>Job Title</th>
                    <th>Email</th>
                    <th>Actions</th>
                    <th>Status</th>
                    <th>Submitted</th>
                </tr>
            </thead>
            <tbody>
                {requests_html if requests_html else no_requests}
            </tbody>
        </table>
    </div>
    
    <div style="margin-top:20px;">
        <a href="/admin/dashboard" class="back-link">← Back to Dashboard</a>
    </div>
</div>

<div id="requestModal" class="modal">
    <div class="modal-content" style="max-width:600px;">
        <span class="close" onclick="closeRequestModal()">&times;</span>
        <h3 id="modalRequestTitle">📄 Request Details</h3>
        <div id="requestDetails" style="margin-top:16px;"></div>
    </div>
</div>
{TOGGLE_BAR_HTML}
{SHARED_TOGGLE_SCRIPT}
<script>
function viewRequest(requestId) {{
    fetch('/admin/api/journalist-request/' + requestId)
        .then(r => r.json())
        .then(data => {{
            document.getElementById('modalRequestTitle').innerText = '📄 Request #' + requestId + ' - ' + data.full_name;
            document.getElementById('requestDetails').innerHTML = `
                <div style="display:grid;gap:8px;">
                    <p><strong>Full Name:</strong> ${{data.full_name}}</p>
                    <p><strong>Media Outlet:</strong> ${{data.media_outlet}}</p>
                    <p><strong>Job Title:</strong> ${{data.job_title}}</p>
                    <p><strong>Professional Email:</strong> <a href="mailto:${{data.professional_email}}" style="color:var(--accent);">${{data.professional_email}}</a></p>
                    <p><strong>Status:</strong> <span class="status-badge status-${{data.status}}">${{data.status}}</span></p>
                    <p><strong>Submitted:</strong> ${{data.created_at}}</p>
                    ${{data.published_articles ? `<p><strong>📰 Published Articles:</strong><br>${{data.published_articles.replace(/\\n/g, '<br>')}}</p>` : ''}}
                    ${{data.additional_info ? `<p><strong>Additional Info:</strong><br>${{data.additional_info}}</p>` : ''}}
                    ${{data.admin_notes ? `<p><strong>Admin Notes:</strong><br>${{data.admin_notes}}</p>` : ''}}
                    <p><strong>Username:</strong> @${{data.username}}</p>
                    <p><strong>Email:</strong> ${{data.email}}</p>
                    <div style="display:flex;gap:10px;margin-top:12px;flex-wrap:wrap;">
                        <a href="/${{data.press_card_url}}" target="_blank" class="btn btn-view">📄 Press Card</a>
                        <a href="/${{data.id_document_url}}" target="_blank" class="btn btn-view">🪪 ID Document</a>
                        <a href="/${{data.selfie_url}}" target="_blank" class="btn btn-view">🤳 Selfie</a>
                    </div>
                    ${{data.status === 'pending' ? `
                    <div style="display:flex;gap:10px;margin-top:16px;">
                        <button onclick="approveRequest(${{data.id}})" class="btn btn-edit" style="background:#27ae60;padding:10px 20px;font-weight:600;">✅ Approve</button>
                        <button onclick="rejectRequest(${{data.id}})" class="btn btn-delete" style="padding:10px 20px;font-weight:600;">❌ Reject</button>
                    </div>
                    ` : ''}}
                    <div style="margin-top:12px;">
                        <label style="font-weight:600;display:block;margin-bottom:4px;"><strong>Add Note:</strong></label>
                        <textarea id="adminNote" rows="2" style="width:100%;padding:10px;border-radius:8px;border:2px solid var(--gray-700);background:var(--gray-900);color:var(--gray-200);"></textarea>
                        <button onclick="addNote(${{data.id}})" class="btn btn-edit" style="margin-top:8px;padding:8px 16px;">💬 Add Note</button>
                    </div>
                </div>
            `;
            document.getElementById('requestModal').style.display = 'flex';
        }})
        .catch(err => alert('Error loading request: ' + err));
}}

function closeRequestModal() {{
    document.getElementById('requestModal').style.display = 'none';
}}

async function approveRequest(requestId) {{
    if(!confirm('Approve this journalist request?')) return;
    await fetch('/admin/api/journalist-request/' + requestId + '/approve', {{method:'POST'}});
    location.reload();
}}

async function rejectRequest(requestId) {{
    const note = prompt('Reason for rejection (optional):');
    await fetch('/admin/api/journalist-request/' + requestId + '/reject', {{
        method:'POST',
        headers:{{'Content-Type':'application/json'}},
        body:JSON.stringify({{admin_notes: note || ''}})
    }});
    location.reload();
}}

async function addNote(requestId) {{
    const note = document.getElementById('adminNote').value;
    if(!note) {{ alert('Please enter a note'); return; }}
    await fetch('/admin/api/journalist-request/' + requestId + '/note', {{
        method:'POST',
        headers:{{'Content-Type':'application/json'}},
        body:JSON.stringify({{admin_notes: note}})
    }});
    alert('Note added!');
    document.getElementById('adminNote').value = '';
    viewRequest(requestId);
}}

window.onclick = function(event) {{
    if(event.target === document.getElementById('requestModal')) {{
        closeRequestModal();
    }}
}};
</script>
</body>
</html>"""

# ==================== ADMIN JOURNALIST REQUEST API ====================
@app.get("/admin/api/journalist-request/{request_id}")
async def admin_get_journalist_request(request_id: int, admin: dict = Depends(require_admin)):
    req = get_journalist_request(request_id)
    if not req:
        raise HTTPException(status_code=404, detail="Request not found")
    
    return {
        "id": req[0],
        "user_id": req[1],
        "full_name": req[2],
        "media_outlet": req[3],
        "job_title": req[4],
        "professional_email": req[5],
        "published_articles": req[6],
        "press_card_url": req[7],
        "id_document_url": req[8],
        "selfie_url": req[9],
        "additional_info": req[10],
        "status": req[11],
        "admin_notes": req[12],
        "created_at": req[13],
        "reviewed_at": req[14],
        "username": req[15],
        "email": req[16]
    }

@app.post("/admin/api/journalist-request/{request_id}/approve")
async def admin_approve_journalist(request_id: int, admin: dict = Depends(require_admin)):
    req = get_journalist_request(request_id)
    if not req:
        raise HTTPException(status_code=404, detail="Request not found")
    
    if update_journalist_request_status(request_id, "approved"):
        promote_to_journalist(req[1])
        return {"status": "ok", "message": "Journalist approved"}
    else:
        raise HTTPException(status_code=500, detail="Failed to approve")

@app.post("/admin/api/journalist-request/{request_id}/reject")
async def admin_reject_journalist(request_id: int, request: Request, admin: dict = Depends(require_admin)):
    req = get_journalist_request(request_id)
    if not req:
        raise HTTPException(status_code=404, detail="Request not found")
    
    data = await request.json()
    admin_notes = data.get("admin_notes", "")
    
    if update_journalist_request_status(request_id, "rejected", admin_notes):
        return {"status": "ok", "message": "Journalist rejected"}
    else:
        raise HTTPException(status_code=500, detail="Failed to reject")

@app.post("/admin/api/journalist-request/{request_id}/note")
async def admin_add_journalist_note(request_id: int, request: Request, admin: dict = Depends(require_admin)):
    req = get_journalist_request(request_id)
    if not req:
        raise HTTPException(status_code=404, detail="Request not found")
    
    data = await request.json()
    admin_notes = data.get("admin_notes", "")
    
    conn = sqlite3.connect("factcheck.db")
    c = conn.cursor()
    c.execute("UPDATE journalist_requests SET admin_notes = ? WHERE id = ?", (admin_notes, request_id))
    conn.commit()
    conn.close()
    
    return {"status": "ok", "message": "Note added"}

# ==================== FACT API ENDPOINTS ====================
@app.get("/admin/api/facts/{fact_id}")
async def admin_get_fact(fact_id: int, admin: dict = Depends(require_admin)):
    fact = get_fact_by_id(fact_id)
    if not fact:
        raise HTTPException(status_code=404, detail="Fact not found")
    return {"id": fact[0], "claim": fact[1], "verdict": fact[2], "confidence": fact[3], "explanation": fact[4], "source": fact[5]}

@app.post("/admin/api/facts/add")
async def admin_add_fact(request: Request, admin: dict = Depends(require_admin)):
    data = await request.json()
    fact_id = add_fact(data['claim'], data['verdict'], data['confidence'], data['explanation'], data.get('source',''), admin['id'])
    if not fact_id:
        raise HTTPException(status_code=400, detail="Fact already exists")
    return {"status": "ok", "id": fact_id}

@app.post("/admin/api/facts/{fact_id}/update")
async def admin_update_fact(fact_id: int, request: Request, admin: dict = Depends(require_admin)):
    data = await request.json()
    update_fact(fact_id, data['claim'], data['verdict'], data['confidence'], data['explanation'], data.get('source',''))
    return {"status": "ok"}

@app.delete("/admin/api/facts/{fact_id}/delete")
async def admin_delete_fact(fact_id: int, admin: dict = Depends(require_admin)):
    delete_fact(fact_id)
    return {"status": "ok"}

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=8000)