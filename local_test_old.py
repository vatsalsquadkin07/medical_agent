#!/usr/bin/env python3
"""
local_test.py - LLM-FIRST Medical AI Assistant

An intelligent agent system that uses LLM with tool calling to handle
all user interactions naturally, with no hardcoded conversation flows.

Architecture:
- Tool-based system: all backend logic exposed as tools
- LLM-driven: all decisions made by LLM, never by rules
- Memory system: persistent conversation + user context per phone
- Emergency handling: fast-path detection outside LLM (safety-first)
- Structured responses: LLM text + options formatted for UI

Usage:
    python local_test.py
    Open http://localhost:8000
"""

from __future__ import annotations

import os
import json
import re
import sys
import threading
import time
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Any, Optional
from dataclasses import dataclass, asdict
import asyncio


ROOT = Path(__file__).resolve().parent
PROJECT_ROOT = ROOT.parent
BOOKINGS_FILE = ROOT / "bookings.json"
CHAT_MEMORY_FILE = ROOT / "chat_memory.json"
BOOKING_LOCK = threading.Lock()
MEMORY_LOCK = threading.Lock()

sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(PROJECT_ROOT))

try:
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env")
except Exception:
    pass

os.environ.setdefault("OPENAI_API_KEY", "")
os.environ.setdefault("WHATSAPP_PHONE_NUMBER", "+10000000000")
os.environ.setdefault("WHATSAPP_API_PROVIDER", "twilio")
os.environ.setdefault("WHATSAPP_ACCOUNT_SID", "AC_LOCAL_TEST")
os.environ.setdefault("WHATSAPP_AUTH_TOKEN", "local-test-token")

MODEL_API_KEY = os.environ.get("OPENAI_API_KEY", "").strip()
MODEL_NAME = os.environ.get("OPENAI_MODEL", "gpt-4o-mini").strip() or "gpt-4o-mini"
MODEL_BASE_URL = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
SERVER_PORT = int(os.environ.get("LOCAL_TEST_PORT", os.environ.get("PORT", "8000")))


# ============================================================================
# CLINIC CONFIGURATION (Grounded Facts)
# ============================================================================

CLINIC_PROFILE = {
    "name": os.environ.get("CLINIC_NAME", "Squad Clinic"),
    "address": os.environ.get("CLINIC_ADDRESS", "123 Health Street, Nairobi"),
    "hours": os.environ.get("CLINIC_HOURS", "Mon-Sat, 8:00 AM - 8:00 PM"),
    "emergency": os.environ.get("CLINIC_EMERGENCY_PHONE", "+254 700 000 000"),
    "phone": os.environ.get("CLINIC_PHONE", "+254 711 222 333"),
    "email": os.environ.get("CLINIC_EMAIL", "care@squadclinic.local"),
}

CLINIC_SERVICES = [
    "General Consultation",
    "Cardiology Consultation",
    "Pediatrics Consultation",
    "Follow-up Review",
]

CLINIC_POLICIES = {
    "appointment_duration": "30 minutes",
    "booking_window": "next 7 days",
    "closed_day": "Sunday",
    "cancellation": "Allow cancellation/reschedule before slot time.",
    "triage_notice": "This assistant provides guidance, not a diagnosis.",
}

CLINIC_WORKING_HOURS = {
    "start": "08:00 AM",
    "end": "08:00 PM",
}

APPOINTMENT_DURATION_MINUTES = 30

CLINIC_DOCTORS = [
    {
        "id": "doc_1",
        "name": "Dr. Smith",
        "specialty": "General Practice",
        "capacity_per_slot": 1,
        "daily_capacity": 15,
        "working_hours": {"start": "09:00 AM", "end": "08:00 PM"},
        "unavailable_slots": ["01:30 PM", "02:00 PM"],
    },
    {
        "id": "doc_2",
        "name": "Dr. Johnson",
        "specialty": "Cardiology",
        "capacity_per_slot": 1,
        "daily_capacity": 12,
        "working_hours": {"start": "10:00 AM", "end": "04:00 PM"},
        "unavailable_slots": ["02:00 PM", "02:30 PM", "03:00 PM"],
    },
    {
        "id": "doc_3",
        "name": "Dr. Lee",
        "specialty": "Pediatrics",
        "capacity_per_slot": 1,
        "daily_capacity": 2,
        "working_hours": {"start": "09:00 AM", "end": "10:00 AM"},
        "unavailable_slots": [],
    },
]

# ============================================================================
# EMERGENCY DETECTION (Outside LLM - Safety First)
# ============================================================================

EMERGENCY_KEYWORDS = [
    "chest pain", "heart attack", "cardiac arrest",
    "can't breathe", "cannot breathe", "difficulty breathing", "shortness of breath",
    "stroke", "seizure", "unconscious", "unresponsive",
    "severe bleeding", "heavy bleeding", "bleeding profusely",
    "poisoning", "overdose", "suicide", "anaphylaxis",
]

URGENT_KEYWORDS = [
    "high fever", "very high temperature", "severe vomiting", "severe diarrhea",
    "severe abdominal pain", "severe stomach pain", "broken bone", "fracture",
    "head injury", "pregnancy bleeding",
]


try:
    import httpx
    from fastapi import FastAPI, Request
    from fastapi.responses import HTMLResponse, JSONResponse
    import uvicorn
except ImportError:
    print("Install dependencies: pip install fastapi uvicorn httpx python-dotenv")
    raise


DEFAULT_PHONE = "+12345678901"
_SESSIONS: Dict[str, "LLMDrivenMedicalAgent"] = {}
_HISTORY: Dict[str, List[Dict[str, str]]] = {}


# ============================================================================
# UTILITY FUNCTIONS FOR BOOKING SYSTEM
# ============================================================================

def _ensure_files() -> None:
    if not BOOKINGS_FILE.exists():
        BOOKINGS_FILE.write_text("[]", encoding="utf-8")
    if not CHAT_MEMORY_FILE.exists():
        CHAT_MEMORY_FILE.write_text("{}", encoding="utf-8")


def load_bookings() -> List[Dict[str, str]]:
    _ensure_files()
    try:
        data = json.loads(BOOKINGS_FILE.read_text(encoding="utf-8"))
    except Exception:
        data = []
    return data if isinstance(data, list) else []


def save_bookings(bookings: List[Dict[str, str]]) -> None:
    BOOKINGS_FILE.write_text(json.dumps(bookings, indent=2), encoding="utf-8")


def load_chat_memory() -> Dict[str, Dict]:
    _ensure_files()
    try:
        data = json.loads(CHAT_MEMORY_FILE.read_text(encoding="utf-8"))
    except Exception:
        data = {}
    return data if isinstance(data, dict) else {}


def save_chat_memory(memory: Dict[str, Dict]) -> None:
    CHAT_MEMORY_FILE.write_text(json.dumps(memory, indent=2, default=str), encoding="utf-8")


def normalize_value(value: str) -> str:
    return value.strip().lower()


def make_slot_key(doctor: str, date_value: str, time_value: str) -> str:
    return f"{normalize_value(doctor)}|{normalize_value(date_value)}|{normalize_value(time_value)}"


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def parse_iso_utc(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except Exception:
        return None


def release_expired_locks(bookings: List[Dict[str, str]]) -> List[Dict[str, str]]:
    current_time = now_utc()
    kept: List[Dict[str, str]] = []
    for booking in bookings:
        status = booking.get("status", "confirmed")
        if status != "locked":
            kept.append(booking)
            continue
        expires_at = parse_iso_utc(booking.get("expires_at"))
        if expires_at and expires_at > current_time:
            kept.append(booking)
    return kept


def active_bookings() -> List[Dict[str, str]]:
    with BOOKING_LOCK:
        bookings = load_bookings()
        cleaned = release_expired_locks(bookings)
        if len(cleaned) != len(bookings):
            save_bookings(cleaned)
        return cleaned


def get_doctor(doctor_id: str) -> Dict[str, str] | None:
    for doc in CLINIC_DOCTORS:
        if doc.get("id") == doctor_id:
            return doc
    return None


def get_doctor_capacity(doctor_id: str) -> int:
    """Get the capacity per slot for a specific doctor."""
    for doc in CLINIC_DOCTORS:
        if doc.get("id") == doctor_id:
            return doc.get("capacity_per_slot", 1)
    return 1


def get_doctor_daily_capacity(doctor_id: str) -> int:
    """Get the maximum number of appointments a doctor can take in one day."""
    for doc in CLINIC_DOCTORS:
        if doc.get("id") == doctor_id:
            return doc.get("daily_capacity", 10)
    return 10


def _time_to_minutes(value: str) -> int:
    try:
        parsed = datetime.strptime(value.strip(), "%I:%M %p")
        return parsed.hour * 60 + parsed.minute
    except Exception:
        return -1


def is_within_hours(hours: Dict[str, str], slot: str) -> bool:
    start = _time_to_minutes(hours.get("start", ""))
    end = _time_to_minutes(hours.get("end", ""))
    current = _time_to_minutes(slot)
    if start < 0 or end < 0 or current < 0:
        return False
    return start <= current <= end


def generate_dynamic_slots(start_time: str, end_time: str, interval: int) -> List[str]:
    """Generate time slots between start and end with the given interval in minutes."""
    slots: List[str] = []
    try:
        start = datetime.strptime(start_time, "%I:%M %p")
        end = datetime.strptime(end_time, "%I:%M %p")
    except Exception:
        return slots

    current = start
    while current < end:
        slots.append(current.strftime("%I:%M %p"))
        current += timedelta(minutes=interval)

    return slots


def count_bookings_for_slot(doctor_id: str, date_value: str, time_value: str) -> int:
    """Count the number of active bookings for a specific doctor, date, and time."""
    bookings = active_bookings()
    return sum(
        1 for b in bookings
        if make_slot_key(
            b.get("doctor_id", ""),
            b.get("date", ""),
            b.get("time", "")
        ) == make_slot_key(doctor_id, date_value, time_value)
        and b.get("status") in ["confirmed", "locked"]
    )


def count_bookings_for_day(doctor_id: str, date_value: str) -> int:
    """Count active bookings for a doctor on a specific day."""
    bookings = active_bookings()
    return sum(
        1 for b in bookings
        if normalize_value(b.get("doctor_id", "")) == normalize_value(doctor_id)
        and normalize_value(b.get("date", "")) == normalize_value(date_value)
        and b.get("status") in ["confirmed", "locked"]
    )


with BOOKING_LOCK:
    _ensure_files()


# ============================================================================
# TOOL DEFINITIONS (LLM-Accessible Operations)
# ============================================================================

@dataclass
class ToolResult:
    """Result from executing a tool."""
    success: bool
    data: Any
    error: Optional[str] = None


class ToolExecutor:
    """Executes all available tools for the LLM agent."""

    def __init__(self):
        self.tools = {
            "get_doctors": self.get_doctors,
            "get_available_slots": self.get_available_slots,
            "book_appointment": self.book_appointment,
            "cancel_appointment": self.cancel_appointment,
            "reschedule_appointment": self.reschedule_appointment,
            "get_clinic_info": self.get_clinic_info,
            "get_user_appointments": self.get_user_appointments,
        }

    def get_tool_definitions(self) -> List[Dict[str, Any]]:
        """Return OpenAI-style tool definitions for the LLM."""
        return [
            {
                "type": "function",
                "function": {
                    "name": "get_doctors",
                    "description": "Get list of all available doctors with their specialties and availability",
                    "parameters": {
                        "type": "object",
                        "properties": {},
                        "required": []
                    }
                }
            },
            {
                "type": "function",
                "function": {
                    "name": "get_available_slots",
                    "description": "Get available appointment slots for a specific doctor on a given date. Call this BEFORE asking user to pick a time.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "doctor_id": {"type": "string", "description": "The doctor ID (e.g., 'doc_1')"},
                            "date": {"type": "string", "description": "Date in format like 'Monday, January 15, 2024' or similar"}
                        },
                        "required": ["doctor_id", "date"]
                    }
                }
            },
            {
                "type": "function",
                "function": {
                    "name": "book_appointment",
                    "description": "Book an appointment for a patient with a specific doctor at a given date and time",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "doctor_id": {"type": "string", "description": "The doctor ID"},
                            "date": {"type": "string", "description": "Appointment date"},
                            "time": {"type": "string", "description": "Appointment time (e.g., '10:00 AM')"},
                            "phone": {"type": "string", "description": "Patient phone number"}
                        },
                        "required": ["doctor_id", "date", "time", "phone"]
                    }
                }
            },
            {
                "type": "function",
                "function": {
                    "name": "cancel_appointment",
                    "description": "Cancel an existing appointment",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "appointment_id": {"type": "string", "description": "The appointment ID to cancel"},
                            "phone": {"type": "string", "description": "Patient phone number"}
                        },
                        "required": ["appointment_id", "phone"]
                    }
                }
            },
            {
                "type": "function",
                "function": {
                    "name": "reschedule_appointment",
                    "description": "Reschedule an existing appointment to a new date/time",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "appointment_id": {"type": "string"},
                            "doctor_id": {"type": "string"},
                            "date": {"type": "string"},
                            "time": {"type": "string"},
                            "phone": {"type": "string"}
                        },
                        "required": ["appointment_id", "doctor_id", "date", "time", "phone"]
                    }
                }
            },
            {
                "type": "function",
                "function": {
                    "name": "get_clinic_info",
                    "description": "Get general clinic information like hours, services, contact details",
                    "parameters": {
                        "type": "object",
                        "properties": {},
                        "required": []
                    }
                }
            },
            {
                "type": "function",
                "function": {
                    "name": "get_user_appointments",
                    "description": "Get all appointments for a specific patient",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "phone": {"type": "string", "description": "Patient phone number"}
                        },
                        "required": ["phone"]
                    }
                }
            }
        ]

    def get_doctors(self) -> ToolResult:
        """Return all available doctors."""
        try:
            doctors = []
            for doc in CLINIC_DOCTORS:
                doctors.append({
                    "id": doc["id"],
                    "name": doc["name"],
                    "specialty": doc["specialty"],
                    "daily_capacity": doc["daily_capacity"],
                    "working_hours": doc["working_hours"]
                })
            return ToolResult(success=True, data=doctors)
        except Exception as e:
            return ToolResult(success=False, data=None, error=str(e))

    def get_available_slots(self, doctor_id: str, date: str) -> ToolResult:
        """Get available slots for a doctor on a specific date."""
        try:
            doctor = get_doctor(doctor_id)
            if not doctor:
                return ToolResult(success=False, data=None, error=f"Doctor not found")

            date_value = date
            all_slots = generate_dynamic_slots(
                doctor.get("working_hours", {}).get("start", CLINIC_WORKING_HOURS["start"]),
                doctor.get("working_hours", {}).get("end", CLINIC_WORKING_HOURS["end"]),
                APPOINTMENT_DURATION_MINUTES,
            )

            capacity = doctor.get("capacity_per_slot", 1)
            daily_capacity = doctor.get("daily_capacity", 10)
            daily_count = count_bookings_for_day(doctor_id, date_value)

            options = []
            for slot in all_slots:
                if not is_within_hours(CLINIC_WORKING_HOURS, slot):
                    continue

                if daily_count >= daily_capacity:
                    options.append({
                        "time": slot,
                        "status": "full",
                        "reason": "Doctor fully booked this day"
                    })
                    continue

                if slot in doctor.get("unavailable_slots", []):
                    options.append({
                        "time": slot,
                        "status": "unavailable",
                        "reason": "Doctor unavailable"
                    })
                    continue

                booked_count = count_bookings_for_slot(doctor_id, date_value, slot)
                if booked_count >= capacity:
                    options.append({
                        "time": slot,
                        "status": "full",
                        "reason": "Slot booked"
                    })
                else:
                    options.append({
                        "time": slot,
                        "status": "available",
                        "reason": "Available"
                    })

            return ToolResult(success=True, data={"doctor_id": doctor_id, "date": date_value, "slots": options})
        except Exception as e:
            return ToolResult(success=False, data=None, error=str(e))

    def book_appointment(self, doctor_id: str, date: str, time: str, phone: str) -> ToolResult:
        """Book an appointment."""
        try:
            doctor = get_doctor(doctor_id)
            if not doctor:
                return ToolResult(success=False, data=None, error="Doctor not found")

            date_normalized = normalize_value(date)
            time_normalized = normalize_value(time)

            with BOOKING_LOCK:
                bookings = load_bookings()
                bookings = release_expired_locks(bookings)

                daily_count = sum(
                    1 for b in bookings
                    if normalize_value(b.get("doctor_id", "")) == normalize_value(doctor_id)
                    and normalize_value(b.get("date", "")) == date_normalized
                    and b.get("status") in ["confirmed", "locked"]
                )
                daily_capacity = get_doctor_daily_capacity(doctor_id)

                if daily_count >= daily_capacity:
                    return ToolResult(success=False, data=None, error="Doctor fully booked for this day")

                slot_count = sum(
                    1 for b in bookings
                    if make_slot_key(b.get("doctor_id", ""), b.get("date", ""), b.get("time", ""))
                    == make_slot_key(doctor_id, date, time)
                    and b.get("status") in ["confirmed", "locked"]
                )
                slot_capacity = get_doctor_capacity(doctor_id)

                if slot_count >= slot_capacity:
                    return ToolResult(success=False, data=None, error="Time slot already booked")

                appointment_id = f"APT-{int(time.time() * 1000) % 100000}"
                bookings.append({
                    "appointment_id": appointment_id,
                    "doctor_id": normalize_value(doctor_id),
                    "date": date_normalized,
                    "time": time_normalized,
                    "status": "confirmed",
                    "expires_at": "",
                    "phone": phone,
                    "created_at": now_utc().isoformat(),
                })
                save_bookings(bookings)

            return ToolResult(success=True, data={
                "appointment_id": appointment_id,
                "doctor": doctor["name"],
                "doctor_id": doctor_id,
                "date": date,
                "time": time,
                "status": "confirmed"
            })
        except Exception as e:
            return ToolResult(success=False, data=None, error=str(e))

    def cancel_appointment(self, appointment_id: str, phone: str) -> ToolResult:
        """Cancel an appointment."""
        try:
            with BOOKING_LOCK:
                bookings = load_bookings()
                target_idx = None
                for idx, booking in enumerate(bookings):
                    if booking.get("appointment_id") == appointment_id and booking.get("phone") == phone:
                        target_idx = idx
                        break

                if target_idx is None:
                    return ToolResult(success=False, data=None, error="Appointment not found")

                booking = bookings.pop(target_idx)
                save_bookings(bookings)

            return ToolResult(success=True, data={
                "appointment_id": appointment_id,
                "message": "Cancelled successfully"
            })
        except Exception as e:
            return ToolResult(success=False, data=None, error=str(e))

    def reschedule_appointment(self, appointment_id: str, doctor_id: str, date: str, time: str, phone: str) -> ToolResult:
        """Reschedule an appointment."""
        try:
            doctor = get_doctor(doctor_id)
            if not doctor:
                return ToolResult(success=False, data=None, error="Doctor not found")

            date_normalized = normalize_value(date)
            time_normalized = normalize_value(time)

            with BOOKING_LOCK:
                bookings = load_bookings()
                bookings = release_expired_locks(bookings)

                booking_idx = None
                for idx, b in enumerate(bookings):
                    if b.get("appointment_id") == appointment_id:
                        booking_idx = idx
                        break

                if booking_idx is None:
                    return ToolResult(success=False, data=None, error="Appointment not found")

                daily_count = sum(
                    1 for b in bookings
                    if b.get("appointment_id") != appointment_id
                    and normalize_value(b.get("doctor_id", "")) == normalize_value(doctor_id)
                    and normalize_value(b.get("date", "")) == date_normalized
                    and b.get("status") in ["confirmed", "locked"]
                )
                daily_capacity = get_doctor_daily_capacity(doctor_id)

                if daily_count >= daily_capacity:
                    return ToolResult(success=False, data=None, error="Doctor fully booked for new date")

                slot_count = sum(
                    1 for b in bookings
                    if b.get("appointment_id") != appointment_id
                    and make_slot_key(b.get("doctor_id", ""), b.get("date", ""), b.get("time", ""))
                    == make_slot_key(doctor_id, date, time)
                    and b.get("status") in ["confirmed", "locked"]
                )
                slot_capacity = get_doctor_capacity(doctor_id)

                if slot_count >= slot_capacity:
                    return ToolResult(success=False, data=None, error="New slot already booked")

                booking = bookings[booking_idx]
                booking["doctor_id"] = normalize_value(doctor_id)
                booking["date"] = date_normalized
                booking["time"] = time_normalized
                save_bookings(bookings)

            return ToolResult(success=True, data={
                "appointment_id": appointment_id,
                "doctor": doctor["name"],
                "date": date,
                "time": time,
                "status": "rescheduled"
            })
        except Exception as e:
            return ToolResult(success=False, data=None, error=str(e))

    def get_clinic_info(self) -> ToolResult:
        """Get clinic information."""
        try:
            return ToolResult(success=True, data={
                "profile": CLINIC_PROFILE,
                "services": CLINIC_SERVICES,
                "policies": CLINIC_POLICIES,
                "working_hours": CLINIC_WORKING_HOURS
            })
        except Exception as e:
            return ToolResult(success=False, data=None, error=str(e))

    def get_user_appointments(self, phone: str) -> ToolResult:
        """Get all appointments for a user."""
        try:
            bookings = active_bookings()
            user_appointments = [
                {
                    "appointment_id": b.get("appointment_id"),
                    "doctor_id": b.get("doctor_id"),
                    "date": b.get("date"),
                    "time": b.get("time"),
                    "status": b.get("status")
                }
                for b in bookings if b.get("phone") == phone
            ]
            return ToolResult(success=True, data={"appointments": user_appointments, "count": len(user_appointments)})
        except Exception as e:
            return ToolResult(success=False, data=None, error=str(e))

    def execute(self, tool_name: str, arguments: Dict[str, Any]) -> ToolResult:
        """Execute a tool by name with given arguments."""
        if tool_name not in self.tools:
            return ToolResult(success=False, data=None, error=f"Unknown tool: {tool_name}")
        try:
            return self.tools[tool_name](**arguments)
        except Exception as e:
            return ToolResult(success=False, data=None, error=str(e))


# ============================================================================
# LLM-DRIVEN MEDICAL AGENT
# ============================================================================

class LLMDrivenMedicalAgent:
    """LLM-first medical agent with tool calling and persistent memory."""

    def __init__(self):
        self.tool_executor = ToolExecutor()
        self.chat_memory = load_chat_memory()

    def _detect_emergency(self, message: str) -> Optional[tuple[str, List[str]]]:
        """Check for emergency/urgent keywords outside LLM for safety."""
        message_lower = message.lower()
        
        critical_matches = [kw for kw in EMERGENCY_KEYWORDS if kw in message_lower]
        if critical_matches:
            return ("critical", critical_matches)
        
        urgent_matches = [kw for kw in URGENT_KEYWORDS if kw in message_lower]
        if urgent_matches:
            return ("urgent", urgent_matches)
        
        return None

    def _handle_emergency(self, level: str, keywords: List[str]) -> str:
        """Return emergency response without LLM."""
        profile = CLINIC_PROFILE
        matched_text = ", ".join(keywords[:3]) if keywords else "serious symptoms"

        if level == "critical":
            return (
                "🚨 EMERGENCY ALERT\n\n"
                f"I detected possible critical symptoms: {matched_text}\n\n"
                "CALL EMERGENCY SERVICES IMMEDIATELY (999 or 112)\n"
                f"Clinic emergency hotline: {profile['emergency']}\n"
                f"Clinic main line: {profile['phone']}\n\n"
                "Do not wait. Get emergency help now."
            )
        else:
            return (
                "⚠️ URGENT MEDICAL ATTENTION NEEDED\n\n"
                f"Your symptoms suggest urgency: {matched_text}\n\n"
                "Please seek care TODAY. Options:\n"
                f"1. Call clinic: {profile['phone']}\n"
                f"2. Emergency line: {profile['emergency']}\n"
                f"3. Clinic hours: {profile['hours']}"
            )

    async def process_message(
        self,
        phone_number: str,
        message: str,
        message_id: str | None = None,
        media_url: str | None = None,
    ) -> Dict[str, Any]:
        """Process user message with LLM + tool calling."""

        # 1. EMERGENCY CHECK (no LLM)
        emergency = self._detect_emergency(message)
        if emergency:
            level, keywords = emergency
            return {
                "message": self._handle_emergency(level, keywords),
                "options": [],
                "type": "text"
            }

        # 2. LOAD/INITIALIZE MEMORY
        with MEMORY_LOCK:
            if phone_number not in self.chat_memory:
                self.chat_memory[phone_number] = {
                    "conversation": [],
                    "user_data": {"phone": phone_number, "preferences": {}},
                    "created_at": now_utc().isoformat()
                }
            
            user_memory = self.chat_memory[phone_number]
            user_memory["conversation"].append({"role": "user", "content": message})
            save_chat_memory(self.chat_memory)

        # 3. BUILD LLM PROMPT WITH CONTEXT
        conversation = user_memory["conversation"][-20:]  # Last 20 messages
        clinic_info = self._build_clinic_context(phone_number)
        
        system_prompt = f"""You are a friendly and helpful medical clinic assistant for {CLINIC_PROFILE['name']}.

CORE RULES:
1. ALWAYS be natural, conversational, and helpful - not robotic
2. Use the tools provided to accomplish user requests
3. ALWAYS call get_available_slots BEFORE asking user to pick a time
4. When showing appointment options, format them as bullet points with status info
5. If user asks about out-of-scope topics, politely redirect to clinic services
6. Do NOT make up information - use only tool results
7. Be cautious about medical advice - always recommend professional consultation

CLINIC FACTS:
{clinic_info}

When booking/rescheduling appointments:
- ALWAYS get doctors first if not mentioned
- ALWAYS get available slots before asking for time
- Show available slots with clear status (Available / Booked / Dr Unavailable)
- Confirm appointment details clearly

Current user context:
- Phone: {phone_number}
- Conversation history available
"""

        messages = [
            {"role": "system", "content": system_prompt}
        ] + [
            {"role": m["role"], "content": m["content"]}
            for m in conversation
        ]

        # 4. CALL LLM WITH TOOLS
        response_text = None
        response_options = []
        
        if not MODEL_API_KEY:
            response_text = (
                "Live LLM not enabled (OPENAI_API_KEY not set).\n\n"
                "You can still explore:\n"
                "- 'clinic info' for hours & services\n"
                "- 'doctors' to see available doctors\n"
                "- 'book appointment' to schedule\n"
                "- 'my appointments' to see bookings"
            )
        else:
            response_text, response_options = await self._call_llm_with_tools(
                messages, phone_number
            )

        # 5. SAVE RESPONSE TO MEMORY
        with MEMORY_LOCK:
            user_memory["conversation"].append({"role": "assistant", "content": response_text})
            user_memory["last_interaction"] = now_utc().isoformat()
            save_chat_memory(self.chat_memory)

        # 6. RETURN STRUCTURED RESPONSE
        return {
            "message": response_text,
            "options": response_options,
            "type": "buttons" if response_options else "text"
        }

    def _build_clinic_context(self, phone_number: str) -> str:
        """Build structured clinic context for LLM."""
        profile = CLINIC_PROFILE
        services = "\n".join([f"- {s}" for s in CLINIC_SERVICES])
        doctors = "\n".join([f"- {d['name']} ({d['specialty']})" for d in CLINIC_DOCTORS])
        
        return f"""
Organization: {profile['name']}
Address: {profile['address']}
Hours: {profile['hours']}
Phone: {profile['phone']}
Email: {profile['email']}
Emergency: {profile['emergency']}

Services:
{services}

Doctors:
{doctors}

Booking Policy: {CLINIC_POLICIES['booking_window']} | Appointment Duration: {CLINIC_POLICIES['appointment_duration']} | Cancellation: {CLINIC_POLICIES['cancellation']}
"""

    async def _call_llm_with_tools(
        self,
        messages: List[Dict[str, str]],
        phone_number: str
    ) -> tuple[str, List[Dict[str, str]]]:
        """Call LLM with tool-use capability and handle tool responses."""
        
        tools = self.tool_executor.get_tool_definitions()
        
        payload = {
            "model": MODEL_NAME,
            "messages": messages,
            "tools": tools,
            "tool_choice": "auto",
            "temperature": 0.7,
            "max_tokens": 500,
        }
        
        headers = {
            "Authorization": f"Bearer {MODEL_API_KEY}",
            "Content-Type": "application/json",
        }

        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                resp = await client.post(
                    f"{MODEL_BASE_URL}/chat/completions",
                    headers=headers,
                    json=payload
                )
            
            # Handle HTTP errors with better diagnostics
            if resp.status_code != 200:
                error_text = resp.text
                try:
                    error_data = resp.json()
                    error_msg = error_data.get("error", {}).get("message", error_text)
                except:
                    error_msg = error_text
                raise Exception(f"OpenAI API Error ({resp.status_code}): {error_msg}")
            
            data = resp.json()
            
            # Process response with potential tool calls
            response_message = data["choices"][0]["message"]
            
            # Handle tool calls in a loop (up to 3 iterations max)
            iterations = 0
            max_iterations = 3
            
            while "tool_calls" in response_message and iterations < max_iterations:
                iterations += 1
                
                # Process tool calls
                tool_calls = response_message.get("tool_calls", [])
                tool_results = []
                
                for tool_call in tool_calls:
                    tool_name = tool_call["function"]["name"]
                    tool_args = json.loads(tool_call["function"]["arguments"])
                    
                    result = self.tool_executor.execute(tool_name, tool_args)
                    tool_results.append({
                        "tool_call_id": tool_call["id"],
                        "tool_name": tool_name,
                        "result": result.data if result.success else f"Error: {result.error}",
                        "is_error": not result.success
                    })
                
                # Add assistant response to messages (IMPORTANT: must include tool_calls)
                messages.append(response_message)
                
                # Add tool results in OpenAI format (role="tool", NOT "user")
                for tr in tool_results:
                    # Convert result to string for OpenAI
                    if isinstance(tr["result"], (dict, list)):
                        result_content = json.dumps(tr["result"])
                    else:
                        result_content = str(tr["result"])
                    
                    messages.append({
                        "role": "tool",
                        "tool_call_id": tr["tool_call_id"],
                        "content": result_content
                    })
                
                # Call LLM again to process tool results
                payload["messages"] = messages
                async with httpx.AsyncClient(timeout=30.0) as client:
                    resp = await client.post(
                        f"{MODEL_BASE_URL}/chat/completions",
                        headers=headers,
                        json=payload
                    )
                
                # Handle HTTP errors
                if resp.status_code != 200:
                    error_text = resp.text
                    try:
                        error_data = resp.json()
                        error_msg = error_data.get("error", {}).get("message", error_text)
                    except:
                        error_msg = error_text
                    raise Exception(f"OpenAI API Error ({resp.status_code}): {error_msg}")
                
                data = resp.json()
                response_message = data["choices"][0]["message"]
            
            # Extract final text response
            response_text = response_message.get("content", "").strip()
            if not response_text:
                response_text = "I couldn't process that. Please try again."
            
            # Extract options if mentioned (simple approach)
            response_options = self._extract_options_from_response(response_text, phone_number)
            
            return response_text, response_options

        except Exception as exc:
            return f"Error processing request: {str(exc)}", []

    def _extract_options_from_response(self, response: str, phone_number: str) -> List[Dict[str, str]]:
        """Extract button options from LLM response if present."""
        options = []
        
        # Look for numbered lists or bullet points
        lines = response.split("\n")
        for line in lines:
            # Match patterns like "1. Doctor Name" or "- Doctor Name"
            match = re.match(r"^\s*(?:\d+\.|\-)\s*(.+?)(?:\s*\(.*?\))?$", line)
            if match:
                label = match.group(1).strip()
                if label and len(label) < 100:  # Reasonable label length
                    options.append({
                        "id": f"opt_{len(options)}",
                        "label": label,
                        "status": "available"
                    })
        
        # Only return if we found reasonable options
        return options[:5] if options else []


# ============================================================================
# FASTAPI APP
# ============================================================================

HTML = r"""<!doctype html>
<html>
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Medical AI - LLM Driven</title>
  <style>
    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: "Segoe UI", Tahoma, sans-serif;
      background: linear-gradient(160deg, #edf4f5, #dceef0);
      height: 100vh;
      display: flex;
      flex-direction: column;
      align-items: center;
    }
    .header {
      width: min(820px, 100%);
      background: #0f6738;
      color: #fff;
      padding: 12px 16px;
      font-weight: 600;
      display: flex;
      justify-content: space-between;
      gap: 12px;
    }
    .header small { opacity: 0.8; font-weight: 500; }
    .toolbar {
      width: min(820px, 100%);
      background: #f4f7f7;
      border-bottom: 1px solid #d1dcdc;
      padding: 8px 12px;
      display: flex;
      gap: 8px;
      align-items: center;
      font-size: 13px;
      flex-wrap: wrap;
    }
    .toolbar input {
      border: 1px solid #c6d6d8;
      border-radius: 6px;
      padding: 6px 8px;
      width: 190px;
      font-family: inherit;
    }
    .toolbar button {
      border: 0;
      border-radius: 6px;
      background: #0f6738;
      color: #fff;
      padding: 6px 10px;
      cursor: pointer;
    }
    .messages {
      width: min(820px, 100%);
      flex: 1;
      overflow-y: auto;
      padding: 12px;
      display: flex;
      flex-direction: column;
      gap: 8px;
    }
    .bubble {
      max-width: 82%;
      padding: 10px 12px;
      border-radius: 10px;
      line-height: 1.45;
      font-size: 14px;
      white-space: pre-wrap;
    }
    .me {
      align-self: flex-end;
      background: #c7f2cf;
      border-bottom-right-radius: 2px;
    }
    .bot {
      align-self: flex-start;
      background: #fff;
      border-bottom-left-radius: 2px;
      box-shadow: 0 1px 3px rgba(0, 0, 0, 0.08);
    }
    .err {
      align-self: flex-start;
      background: #ffe8e8;
      border-bottom-left-radius: 2px;
    }
    .typing {
      display: inline-flex;
      gap: 4px;
      align-items: center;
    }
    .typing span {
      width: 8px;
      height: 8px;
      border-radius: 50%;
      background: #8ea8ab;
      animation: bounce 1s infinite ease-in-out;
    }
    .typing span:nth-child(2) { animation-delay: 0.15s; }
    .typing span:nth-child(3) { animation-delay: 0.3s; }
    @keyframes bounce {
      0%, 80%, 100% { transform: translateY(0); opacity: 0.5; }
      40% { transform: translateY(-5px); opacity: 1; }
    }
    .inputbar {
      width: min(820px, 100%);
      background: #f4f7f7;
      border-top: 1px solid #d1dcdc;
      padding: 10px;
      display: flex;
      gap: 8px;
    }
    .inputbar input {
      flex: 1;
      border: 1px solid #c6d6d8;
      border-radius: 24px;
      padding: 10px 14px;
      font-size: 14px;
    }
    .inputbar button {
      border: 0;
      border-radius: 24px;
      background: #0f6738;
      color: #fff;
      min-width: 92px;
      cursor: pointer;
    }
    .option-group {
      align-self: flex-start;
      display: flex;
      flex-wrap: wrap;
      gap: 6px;
      margin-top: -2px;
      margin-bottom: 2px;
      max-width: 82%;
    }
    .option-btn {
      border: 1px solid #0f6738;
      border-radius: 999px;
      background: #ffffff;
      color: #0f6738;
      padding: 6px 10px;
      font-size: 13px;
      cursor: pointer;
    }
    .option-btn:disabled {
      opacity: 0.5;
      cursor: default;
    }
    .option-btn.full {
      border-color: #b24d4d;
      color: #9f2b2b;
      background: #fff5f5;
    }
    .option-btn.unavailable {
      border-color: #8a8a8a;
      color: #666666;
      background: #f3f3f3;
    }
  </style>
</head>
<body>
  <div class="header">
    <span>Medical AI Agent (LLM-Driven)</span>
    <small id="mode"></small>
  </div>
  <div class="toolbar">
    <label for="phone">Phone:</label>
    <input id="phone" value="DEFAULT_PHONE" />
    <button onclick="setPhone()">Set</button>
    <button onclick="clearChat()">Clear</button>
    <span id="status" style="margin-left:auto;color:#567;">Ready</span>
  </div>
  <div id="messages" class="messages"></div>
  <div class="inputbar">
    <input id="message" placeholder="Type a message" />
    <button id="sendBtn" onclick="sendMessage()">Send</button>
  </div>

  <script>
    let phone = "DEFAULT_PHONE";
    let typingEl = null;
    const messages = document.getElementById("messages");
    const messageInput = document.getElementById("message");
    const sendBtn = document.getElementById("sendBtn");
    const statusText = document.getElementById("status");
    const modeText = document.getElementById("mode");

    function add(role, text) {
      const div = document.createElement("div");
      div.className = "bubble " + role;
      div.textContent = text;
      messages.appendChild(div);
      messages.scrollTop = messages.scrollHeight;
      return div;
    }

    function clearOptionButtons() {
      document.querySelectorAll('.option-group').forEach(el => el.remove());
    }

    function renderOptionButtons(options) {
      if (!Array.isArray(options) || options.length === 0) {
        return;
      }
      clearOptionButtons();
      const group = document.createElement("div");
      group.className = "option-group";
      options.forEach((option) => {
        const btn = document.createElement("button");
        btn.className = "option-btn";
        const status = (option.status || "").toLowerCase();
        if (status === "full" || status === "unavailable") {
          btn.disabled = true;
          btn.classList.add(status);
        }
        btn.textContent = option.label;
        btn.onclick = () => {
          add("me", option.label);
          clearOptionButtons();
          sendMessage(option.id, true);
        };
        group.appendChild(btn);
      });
      messages.appendChild(group);
      messages.scrollTop = messages.scrollHeight;
    }

    function showTyping() {
      typingEl = add("bot", "");
      typingEl.innerHTML = '<span class="typing"><span></span><span></span><span></span></span>';
    }

    function hideTyping() {
      if (typingEl && typingEl.parentNode) {
        typingEl.parentNode.removeChild(typingEl);
      }
      typingEl = null;
    }

    async function loadHealth() {
      try {
        const res = await fetch('/health');
        const data = await res.json();
        modeText.textContent = data.live_model_enabled ? '🔵 Live LLM: ON' : '⚪ Live LLM: OFF';
      } catch { }
    }

    function setPhone() {
      phone = document.getElementById("phone").value.trim();
      add("bot", "Phone set to " + phone);
    }

    function clearChat() {
      fetch("/clear", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ phone })
      }).catch(() => {});
      messages.innerHTML = "";
      clearOptionButtons();
      showWelcome();
    }

    function showWelcome() {
      add("bot", 
        "Welcome to Squad Clinic AI Assistant\n\n" +
        "I'm your LLM-powered appointment assistant. I can help you:\n" +
        "• Book appointments\n" +
        "• Reschedule existing appointments\n" +
        "• Cancel appointments\n" +
        "• Check clinic info and hours\n" +
        "• View available doctors\n\n" +
        "Try: 'I want to book an appointment'"
      );
    }

    async function sendMessage(forcedText = null, skipUserBubble = false) {
      const text = (forcedText === null ? messageInput.value.trim() : String(forcedText).trim());
      if (!text || sendBtn.disabled) return;
      
      if (!skipUserBubble) add("me", text);
      if (forcedText === null) messageInput.value = "";
      
      sendBtn.disabled = true;
      statusText.textContent = "Thinking...";
      showTyping();

      try {
        const res = await fetch("/chat", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ phone, message: text })
        });
        const data = await res.json();
        hideTyping();

        if (!res.ok || data.error) {
          add("err", "Error: " + (data.error || "Unknown"));
        } else {
          add("bot", data.message || "(empty)");
          renderOptionButtons(data.options || []);
          statusText.textContent = "Ready (" + (data.latency_ms || 0) + "ms)";
        }
      } catch (err) {
        hideTyping();
        add("err", "Cannot reach server");
      } finally {
        sendBtn.disabled = false;
        messageInput.focus();
      }
    }

    messageInput.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        sendMessage();
      }
    });

    loadHealth();
    showWelcome();
    messageInput.focus();
  </script>
</body>
</html>
"""

app = FastAPI(title="Medical AI - LLM Driven", docs_url=None, redoc_url=None)
HTML = HTML.replace("DEFAULT_PHONE", DEFAULT_PHONE)


def get_orchestrator(phone: str) -> LLMDrivenMedicalAgent:
    if phone not in _SESSIONS:
        _SESSIONS[phone] = LLMDrivenMedicalAgent()
        _HISTORY[phone] = []
    return _SESSIONS[phone]


@app.get("/", response_class=HTMLResponse)
async def index() -> str:
    return HTML


@app.get("/health")
async def health() -> dict:
    return {
        "status": "ok",
        "mode": "llm-driven-no-infra",
        "live_model_enabled": bool(MODEL_API_KEY),
        "model": MODEL_NAME,
        "sessions": len(_SESSIONS),
    }


@app.post("/clear")
async def clear(req: Request) -> JSONResponse:
    try:
        body = await req.json()
        phone = (body.get("phone") or DEFAULT_PHONE).strip()
    except Exception:
        phone = DEFAULT_PHONE

    _SESSIONS.pop(phone, None)
    _HISTORY.pop(phone, None)
    
    with MEMORY_LOCK:
        memory = load_chat_memory()
        memory.pop(phone, None)
        save_chat_memory(memory)
    
    return JSONResponse({"status": "cleared", "phone": phone})


@app.post("/chat")
async def chat(req: Request) -> JSONResponse:
    try:
        body = await req.json()
    except Exception:
        return JSONResponse({"error": "Bad JSON"}, status_code=400)

    phone = (body.get("phone") or DEFAULT_PHONE).strip()
    message = (body.get("message") or "").strip()
    if not message:
        return JSONResponse({"error": "Empty message"}, status_code=400)

    try:
        agent = get_orchestrator(phone)
        message_id = f"local-{int(time.time() * 1000)}"

        _HISTORY.setdefault(phone, []).append({"role": "user", "text": message})
        started = time.perf_counter()
        response = await agent.process_message(
            phone_number=phone,
            message=message,
            message_id=message_id,
            media_url=None,
        )
        
        if isinstance(response, dict):
            message_text = response.get("message", "")
            response_type = response.get("type", "text")
            response_options = response.get("options", [])
        else:
            message_text = str(response)
            response_type = "text"
            response_options = []

        elapsed_ms = int((time.perf_counter() - started) * 1000)
        _HISTORY[phone].append({"role": "assistant", "text": message_text})

        return JSONResponse({
            "response": message_text,
            "message": message_text,
            "type": response_type,
            "options": response_options,
            "message_id": message_id,
            "history_count": len(_HISTORY[phone]),
            "latency_ms": elapsed_ms,
        })
    except Exception as exc:
        return JSONResponse({"error": str(exc)}, status_code=500)


if __name__ == "__main__":
    print("=" * 70)
    print("  MEDICAL AI AGENT - LLM-DRIVEN (Local Test)")
    print("=" * 70)
    print(f"  OPENAI_API_KEY       : {'✓ Set' if MODEL_API_KEY else '✗ Missing'}")
    print(f"  Model                : {MODEL_NAME}")
    print(f"  Base URL             : {MODEL_BASE_URL}")
    print(f"  Architecture         : LLM-first with tool calling")
    print(f"  Tools Available      : 7 core appointment/clinic tools")
    print(f"  Memory System        : Persistent JSON-based per user")
    print(f"  Emergency Detection  : Outside LLM (safety-first)")
    print(f"  Open in browser      : http://localhost:{SERVER_PORT}")
    print("=" * 70)
    uvicorn.run(app, host="0.0.0.0", port=SERVER_PORT, log_level="warning")


