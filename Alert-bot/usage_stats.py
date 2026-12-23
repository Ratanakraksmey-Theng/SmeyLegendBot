
import os
import sqlite3
from datetime import datetime
from zoneinfo import ZoneInfo

CAMBODIA_TZ = ZoneInfo("Asia/Phnom_Penh")


def get_db_path():
    return os.getenv("STAGING_USAGE_DB_PATH", "staging_usage_stats.db")


def get_connection():
    conn = sqlite3.connect(get_db_path(), timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def today():
    return datetime.now(CAMBODIA_TZ).strftime("%Y-%m-%d")


def initialize_usage_db():
    with get_connection() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS daily_usage (
                date TEXT PRIMARY KEY,
                total_requests INTEGER NOT NULL DEFAULT 0,
                successful_requests INTEGER NOT NULL DEFAULT 0,
                failed_requests INTEGER NOT NULL DEFAULT 0,
                fallback_activations INTEGER NOT NULL DEFAULT 0
            )
        """)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS model_usage (
                date TEXT NOT NULL,
                model TEXT NOT NULL,
                attempts INTEGER NOT NULL DEFAULT 0,
                successes INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (date, model)
            )
        """)


def record_model_attempt(model, success):
    with get_connection() as conn:
        conn.execute("""
            INSERT INTO model_usage (date, model, attempts, successes)
            VALUES (?, ?, 1, ?)
            ON CONFLICT(date, model) DO UPDATE SET
                attempts = attempts + 1,
                successes = successes + excluded.successes
        """, (today(), model, int(success)))


def record_request(success, fallback_used=False):
    with get_connection() as conn:
        conn.execute("""
            INSERT INTO daily_usage (
                date, total_requests, successful_requests,
                failed_requests, fallback_activations
            )
            VALUES (?, 1, ?, ?, ?)
            ON CONFLICT(date) DO UPDATE SET
                total_requests = total_requests + 1,
                successful_requests =
                    successful_requests + excluded.successful_requests,
                failed_requests =
                    failed_requests + excluded.failed_requests,
                fallback_activations =
                    fallback_activations + excluded.fallback_activations
        """, (
            today(),
            int(success),
            int(not success),
            int(fallback_used)
        ))


def get_usage():
    date = today()

    with get_connection() as conn:
        daily = conn.execute(
            "SELECT * FROM daily_usage WHERE date = ?",
            (date,)
        ).fetchone()

        models = conn.execute("""
            SELECT model, attempts, successes
            FROM model_usage
            WHERE date = ?
            ORDER BY attempts DESC, model ASC
        """, (date,)).fetchall()

    return {
        "date": date,
        "total": daily["total_requests"] if daily else 0,
        "successful": daily["successful_requests"] if daily else 0,
        "failed": daily["failed_requests"] if daily else 0,
        "fallbacks": daily["fallback_activations"] if daily else 0,
        "models": [dict(row) for row in models]
    }


def reset_usage():
    with get_connection() as conn:
        conn.execute("DELETE FROM daily_usage")
        conn.execute("DELETE FROM model_usage")
