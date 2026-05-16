"""
VESTA — Database Manager
========================
Handles multi-user registration, senior profiles, and 
mapping phone numbers to specific memory collections.
"""

import sqlite3
import json
import os
from dataclasses import dataclass
from typing import Optional

DB_PATH = "./data/vesta_platform.db"

@dataclass
class SeniorProfile:
    id: int
    guardian_phone: str
    senior_name: str
    guardian_name: str
    med_schedule: list
    created_at: str

class VestaDB:
    def __init__(self, db_path: str = DB_PATH):
        self.db_path = db_path
        self._init_db()

    def _init_db(self):
        os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.cursor()
            # Users/Seniors Table
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS seniors (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    guardian_phone TEXT UNIQUE,
                    senior_name TEXT,
                    guardian_name TEXT,
                    med_schedule TEXT,
                    created_at DATETIME DEFAULT CURRENT_TIMESTAMP
                )
            """)
            # Location Alerts Table (Anti-Spam)
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS location_alerts (
                    senior_id INTEGER,
                    location_name TEXT,
                    last_alert_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (senior_id, location_name)
                )
            """)
            conn.commit()

    def should_alert_location(self, senior_id: int, location_name: str, cooldown_hours: int = 4) -> bool:
        """Check if we should send a proactive alert for this location."""
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT last_alert_at FROM location_alerts WHERE senior_id = ? AND location_name = ?",
                (senior_id, location_name)
            )
            row = cursor.fetchone()
            if not row:
                return True
            
            from datetime import datetime, timedelta
            last_alert = datetime.strptime(row[0], "%Y-%m-%d %H:%M:%S")
            return (datetime.now() - last_alert) > timedelta(hours=cooldown_hours)

    def log_location_alert(self, senior_id: int, location_name: str):
        """Update the last alert timestamp for a location."""
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.cursor()
            cursor.execute(
                "INSERT OR REPLACE INTO location_alerts (senior_id, location_name, last_alert_at) VALUES (?, ?, CURRENT_TIMESTAMP)",
                (senior_id, location_name)
            )
            conn.commit()

    def register_senior(self, guardian_phone: str, senior_name: str, guardian_name: str):
        """Register a new family on the platform."""
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.cursor()
            cursor.execute(
                "INSERT OR REPLACE INTO seniors (guardian_phone, senior_name, guardian_name, med_schedule) VALUES (?, ?, ?, ?)",
                (guardian_phone, senior_name, guardian_name, json.dumps([]))
            )
            conn.commit()
            return cursor.lastrowid

    def get_profile_by_phone(self, phone: str) -> Optional[dict]:
        """Look up a senior profile by the incoming WhatsApp number."""
        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM seniors WHERE guardian_phone = ?", (phone,))
            row = cursor.fetchone()
            if row:
                d = dict(row)
                d['med_schedule'] = json.loads(d['med_schedule'])
                return d
        return None

    def update_meds(self, phone: str, schedule: list):
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.cursor()
            cursor.execute(
                "UPDATE seniors SET med_schedule = ? WHERE guardian_phone = ?",
                (json.dumps(schedule), phone)
            )
            conn.commit()

    def list_all_seniors(self):
        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM seniors")
            return [dict(r) for r in cursor.fetchall()]
