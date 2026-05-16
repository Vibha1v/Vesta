"""
VESTA — Medication Monitor
===========================
Tracks medication schedules with:
  - Configurable per-medication timers
  - 30-minute escalation to guardian
  - Confirmation tracking
  - Daily compliance reporting
"""

import os
import json
import datetime
import logging
from typing import Optional
from dataclasses import dataclass, field, asdict

logger = logging.getLogger("vesta.meds")


@dataclass
class Medication:
    name: str
    schedule_times: list[str]  # e.g. ["08:00", "16:00", "21:00"]
    dosage: str = ""
    notes: str = ""


@dataclass
class MedDose:
    medication: str
    scheduled_time: str  # "HH:MM"
    date: str  # "YYYY-MM-DD"
    reminder_sent: bool = False
    reminder_sent_at: Optional[str] = None
    confirmed: bool = False
    confirmed_at: Optional[str] = None
    escalated: bool = False
    escalated_at: Optional[str] = None


class MedsMonitor:
    """
    Manages medication schedules, reminders, confirmations, and escalation.

    Flow:
      1. At scheduled time → send reminder via WhatsApp
      2. Wait for "Yes" / "Done" / confirmation
      3. If no confirmation within 30 minutes → escalate to guardian
    """

    ESCALATION_WINDOW_MINUTES = 30

    def __init__(self, state_dir: str, senior_id: int, senior_name: str, guardian_name: str = ""):
        self.state_dir = state_dir
        self.senior_id = senior_id
        self.senior_name = senior_name
        self.guardian_name = guardian_name
        self.state_file = os.path.join(state_dir, f"senior_{senior_id}_meds_state.json")
        self.schedule_file = os.path.join(state_dir, f"senior_{senior_id}_meds_schedule.json")

        os.makedirs(state_dir, exist_ok=True)

        self.medications: list[Medication] = self._load_schedule()
        self.today_doses: list[MedDose] = self._load_state()

        logger.info(
            "MedsMonitor ready for %s. %d medications tracked.",
            senior_name,
            len(self.medications),
        )

    # ------------------------------------------------------------------
    # Persistence
    # ------------------------------------------------------------------
    def _load_schedule(self) -> list[Medication]:
        if os.path.exists(self.schedule_file):
            try:
                with open(self.schedule_file, "r") as f:
                    data = json.load(f)
                return [Medication(**m) for m in data]
            except Exception as e:
                logger.error("Error loading med schedule: %s", e)
        return []

    def _load_state(self) -> list[MedDose]:
        today = datetime.date.today().isoformat()
        if os.path.exists(self.state_file):
            try:
                with open(self.state_file, "r") as f:
                    data = json.load(f)
                # Only load today's doses
                return [MedDose(**d) for d in data if d.get("date") == today]
            except Exception as e:
                logger.error("Error loading med state: %s", e)
        return []

    def _save_state(self):
        # Merge today's doses with any historical data
        historical = []
        today = datetime.date.today().isoformat()
        if os.path.exists(self.state_file):
            try:
                with open(self.state_file, "r") as f:
                    data = json.load(f)
                historical = [d for d in data if d.get("date") != today]
            except Exception:
                pass

        all_data = historical + [asdict(d) for d in self.today_doses]
        with open(self.state_file, "w") as f:
            json.dump(all_data, f, indent=2)

    def _save_schedule(self):
        with open(self.schedule_file, "w") as f:
            json.dump([asdict(m) for m in self.medications], f, indent=2)

    # ------------------------------------------------------------------
    # Schedule Management
    # ------------------------------------------------------------------
    def add_medication(self, name: str, times: list[str], dosage: str = "", notes: str = ""):
        """
        Add a medication to the schedule.
        times: list of "HH:MM" strings (24h format).
        """
        med = Medication(name=name, schedule_times=times, dosage=dosage, notes=notes)
        # Remove existing entry with same name
        self.medications = [m for m in self.medications if m.name.lower() != name.lower()]
        self.medications.append(med)
        self._save_schedule()
        logger.info("Added medication: %s at %s", name, times)

    def remove_medication(self, name: str) -> bool:
        before = len(self.medications)
        self.medications = [m for m in self.medications if m.name.lower() != name.lower()]
        if len(self.medications) < before:
            self._save_schedule()
            return True
        return False

    def list_medications(self) -> list[dict]:
        return [asdict(m) for m in self.medications]

    # ------------------------------------------------------------------
    # Reminder Logic
    # ------------------------------------------------------------------
    def get_due_reminders(self, now: Optional[datetime.datetime] = None) -> list[dict]:
        """
        Check which medications need a reminder RIGHT NOW.
        Returns list of {"medication": str, "time": str, "message": str}.
        """
        now = now or datetime.datetime.now()
        today = now.date().isoformat()
        current_time = now.strftime("%H:%M")

        due = []
        for med in self.medications:
            for sched_time in med.schedule_times:
                # Check if this dose already has a record for today
                existing = self._find_dose(med.name, sched_time, today)
                if existing and existing.reminder_sent:
                    continue  # Already sent

                # Is it time? (within a 2-minute window)
                sched_minutes = self._time_to_minutes(sched_time)
                curr_minutes = self._time_to_minutes(current_time)
                if 0 <= (curr_minutes - sched_minutes) <= 2:
                    # Create dose record
                    dose = MedDose(
                        medication=med.name,
                        scheduled_time=sched_time,
                        date=today,
                        reminder_sent=True,
                        reminder_sent_at=now.isoformat(),
                    )
                    self.today_doses.append(dose)
                    self._save_state()

                    due.append(
                        {
                            "medication": med.name,
                            "time": sched_time,
                            "dosage": med.dosage,
                            "message": (
                                f"It's time for your {med.name}"
                                + (f" ({med.dosage})" if med.dosage else "")
                                + f", {self.senior_name}. Have you had your dose yet?"
                            ),
                        }
                    )

        return due

    def get_escalations(self, now: Optional[datetime.datetime] = None) -> list[dict]:
        """
        Check which doses need ESCALATION (30 min with no confirmation).
        Returns list of {"medication": str, "time": str, "alert_message": str}.
        """
        now = now or datetime.datetime.now()
        escalations = []

        for dose in self.today_doses:
            if dose.confirmed or dose.escalated:
                continue
            if not dose.reminder_sent or not dose.reminder_sent_at:
                continue

            sent_at = datetime.datetime.fromisoformat(dose.reminder_sent_at)
            elapsed = (now - sent_at).total_seconds() / 60

            if elapsed >= self.ESCALATION_WINDOW_MINUTES:
                dose.escalated = True
                dose.escalated_at = now.isoformat()
                self._save_state()

                escalations.append(
                    {
                        "medication": dose.medication,
                        "time": dose.scheduled_time,
                        "alert_message": (
                            f"⚠️ MEDICATION ALERT for {self.senior_name}\n\n"
                            f"{self.senior_name} has not confirmed taking "
                            f"{dose.medication} (scheduled at {dose.scheduled_time}). "
                            f"It has been {int(elapsed)} minutes since the reminder was sent.\n\n"
                            f"Last known status: Reminder sent at {dose.reminder_sent_at}.\n"
                            f"Please check on {self.senior_name}."
                        ),
                    }
                )

        return escalations

    # ------------------------------------------------------------------
    # Confirmation
    # ------------------------------------------------------------------
    def confirm_medication(
        self, medication_name: str, now: Optional[datetime.datetime] = None
    ) -> bool:
        """
        Mark a medication as confirmed taken.
        Matches by name (case-insensitive), finds the most recent unconfirmed dose.
        """
        now = now or datetime.datetime.now()
        today = now.date().isoformat()

        for dose in reversed(self.today_doses):
            if (
                dose.medication.lower() == medication_name.lower()
                and dose.date == today
                and not dose.confirmed
            ):
                dose.confirmed = True
                dose.confirmed_at = now.isoformat()
                self._save_state()
                logger.info("Confirmed: %s at %s", medication_name, dose.scheduled_time)
                return True

        return False

    def confirm_all_pending(self, now: Optional[datetime.datetime] = None) -> int:
        """Confirm ALL unconfirmed doses for today. Returns count confirmed."""
        now = now or datetime.datetime.now()
        today = now.date().isoformat()
        count = 0

        for dose in self.today_doses:
            if dose.date == today and not dose.confirmed:
                dose.confirmed = True
                dose.confirmed_at = now.isoformat()
                count += 1

        if count:
            self._save_state()
        return count

    # ------------------------------------------------------------------
    # Reporting
    # ------------------------------------------------------------------
    def get_daily_compliance(self, date: Optional[str] = None) -> dict:
        """
        Generate compliance report for a given date.
        Returns: {"date": str, "medications": [{"name": str, "doses": [...]}], "all_confirmed": bool}
        """
        date = date or datetime.date.today().isoformat()
        doses = [d for d in self.today_doses if d.date == date]

        # Also check state file for historical data
        if not doses and os.path.exists(self.state_file):
            try:
                with open(self.state_file, "r") as f:
                    data = json.load(f)
                doses = [MedDose(**d) for d in data if d.get("date") == date]
            except Exception:
                pass

        report = {"date": date, "medications": [], "all_confirmed": True}

        for med in self.medications:
            med_doses = [d for d in doses if d.medication.lower() == med.name.lower()]
            dose_reports = []
            for sched_time in med.schedule_times:
                matching = [d for d in med_doses if d.scheduled_time == sched_time]
                if matching:
                    d = matching[0]
                    dose_reports.append(
                        {
                            "time": sched_time,
                            "reminded": d.reminder_sent,
                            "confirmed": d.confirmed,
                            "escalated": d.escalated,
                        }
                    )
                    if not d.confirmed:
                        report["all_confirmed"] = False
                else:
                    dose_reports.append(
                        {
                            "time": sched_time,
                            "reminded": False,
                            "confirmed": False,
                            "escalated": False,
                        }
                    )
                    report["all_confirmed"] = False

            report["medications"].append({"name": med.name, "doses": dose_reports})

        return report

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    def _find_dose(self, med_name: str, sched_time: str, date: str) -> Optional[MedDose]:
        for d in self.today_doses:
            if (
                d.medication.lower() == med_name.lower()
                and d.scheduled_time == sched_time
                and d.date == date
            ):
                return d
        return None

    @staticmethod
    def _time_to_minutes(time_str: str) -> int:
        parts = time_str.split(":")
        return int(parts[0]) * 60 + int(parts[1])
