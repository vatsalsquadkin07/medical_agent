#!/usr/bin/env python3
"""
local_test.py - LLM-FIRST Medical AI Assistant with LangChain

An intelligent agent system that uses LangChain + OpenAI with tool calling to handle
all user interactions naturally, with no hardcoded conversation flows.

Architecture:
- Tool-based system: all backend logic exposed as LangChain tools
- LangChain Agent: handles tool calling with automatic error recovery
- Memory system: persistent conversation + user context per phone
- Emergency handling: fast-path detection outside LLM (safety-first)
- Structured responses: Pydantic models for output validation
- Better error handling: LangChain's built-in error management

Usage:
    python local_test.py
    Open http://localhost:8001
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
from typing import Dict, List, Any, Optional, Literal
from dataclasses import dataclass, asdict
import asyncio
from contextlib import asynccontextmanager

from pydantic import BaseModel, Field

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
SERVER_PORT = int(os.environ.get("LOCAL_TEST_PORT", os.environ.get("PORT", "8001")))
CLINIC_CONFIG_FILE = ROOT / os.environ.get("CLINIC_CONFIG_FILE", "clinic_config.json")


# ============================================================================
# CLINIC CONFIGURATION (Grounded Facts)
# ============================================================================

DEFAULT_CLINIC_CONFIG: Dict[str, Any] = {
    "clinic_profile": {
        "name": "Squad Clinic",
        "address": "123 Health Street, Nairobi",
        "hours": "Mon-Sat, 8:00 AM - 8:00 PM",
        "emergency": "+254 700 000 000",
        "phone": "+254 711 222 333",
        "email": "care@squadclinic.local",
    },
    "clinic_services": [
        "General Consultation",
        "Cardiology Consultation",
        "Pediatrics Consultation",
        "Follow-up Review",
    ],
    "clinic_policies": {
        "appointment_duration": "30 minutes",
        "booking_window": "next 7 days",
        "booking_window_days": 7,
        "closed_day": "Sunday",
        "cancellation": "Allow cancellation/reschedule before slot time.",
        "triage_notice": "This assistant provides guidance, not a diagnosis.",
    },
    "clinic_working_hours": {
        "start": "08:00 AM",
        "end": "08:00 PM",
    },
    "appointment_duration_minutes": 30,
    "clinic_doctors": [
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
    ],
}


def load_clinic_config() -> Dict[str, Any]:
    """Load clinic configuration from JSON and fall back to defaults when needed."""
    if not CLINIC_CONFIG_FILE.exists():
        return DEFAULT_CLINIC_CONFIG.copy()

    try:
        with open(CLINIC_CONFIG_FILE, "r") as f:
            raw = json.load(f)
        if not isinstance(raw, dict):
            return DEFAULT_CLINIC_CONFIG.copy()
    except Exception:
        return DEFAULT_CLINIC_CONFIG.copy()

    config = DEFAULT_CLINIC_CONFIG.copy()
    for key in [
        "clinic_profile",
        "clinic_services",
        "clinic_policies",
        "clinic_working_hours",
        "appointment_duration_minutes",
        "clinic_doctors",
    ]:
        value = raw.get(key)
        if value is None:
            continue
        if isinstance(config.get(key), dict) and isinstance(value, dict):
            merged = config[key].copy()
            merged.update(value)
            config[key] = merged
        else:
            config[key] = value

    return config


CLINIC_CONFIG = load_clinic_config()

CLINIC_PROFILE = dict(CLINIC_CONFIG.get("clinic_profile", {}))
CLINIC_PROFILE["name"] = os.environ.get("CLINIC_NAME", CLINIC_PROFILE.get("name", "Squad Clinic"))
CLINIC_PROFILE["address"] = os.environ.get("CLINIC_ADDRESS", CLINIC_PROFILE.get("address", "123 Health Street, Nairobi"))
CLINIC_PROFILE["hours"] = os.environ.get("CLINIC_HOURS", CLINIC_PROFILE.get("hours", "Mon-Sat, 8:00 AM - 8:00 PM"))
CLINIC_PROFILE["emergency"] = os.environ.get("CLINIC_EMERGENCY_PHONE", CLINIC_PROFILE.get("emergency", "+254 700 000 000"))
CLINIC_PROFILE["phone"] = os.environ.get("CLINIC_PHONE", CLINIC_PROFILE.get("phone", "+254 711 222 333"))
CLINIC_PROFILE["email"] = os.environ.get("CLINIC_EMAIL", CLINIC_PROFILE.get("email", "care@squadclinic.local"))

CLINIC_SERVICES = list(CLINIC_CONFIG.get("clinic_services", []))
CLINIC_POLICIES = dict(CLINIC_CONFIG.get("clinic_policies", {}))
CLINIC_WORKING_HOURS = dict(CLINIC_CONFIG.get("clinic_working_hours", {}))
APPOINTMENT_DURATION_MINUTES = int(CLINIC_CONFIG.get("appointment_duration_minutes", 30))
CLINIC_DOCTORS = list(CLINIC_CONFIG.get("clinic_doctors", []))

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

# ============================================================================
# IMPORTS & INITIALIZATION
# ============================================================================

try:
    from fastapi import FastAPI, Request
    from fastapi.responses import HTMLResponse, JSONResponse
    import uvicorn
except ImportError:
    print("❌ FastAPI not installed: pip install fastapi uvicorn")
    sys.exit(1)

try:
    from langchain.tools import tool
    from langchain_openai import ChatOpenAI
    from langgraph.prebuilt import create_react_agent
    from langchain_core.prompts import ChatPromptTemplate, MessagesPlaceholder
    from langchain_core.messages import SystemMessage, HumanMessage, AIMessage
except ImportError:
    print("❌ LangChain/LangGraph not installed: pip install langchain langchain-openai langgraph")
    sys.exit(1)


# ============================================================================
# PYDANTIC MODELS FOR STRUCTURED RESPONSES
# ============================================================================

class DoctorInfo(BaseModel):
    """Doctor information model"""
    id: str = Field(description="Doctor ID")
    name: str = Field(description="Doctor name")
    specialty: str = Field(description="Specialty")


class AvailableSlot(BaseModel):
    """Available appointment slot"""
    time: str = Field(description="Appointment time")
    status: Literal["Available", "Booked", "Doctor Unavailable"] = Field(description="Slot status")


class AppointmentConfirmation(BaseModel):
    """Appointment confirmation details"""
    appointment_id: str = Field(description="Unique appointment ID")
    doctor_name: str = Field(description="Doctor name")
    date: str = Field(description="Appointment date")
    time: str = Field(description="Appointment time")
    status: str = Field(description="Confirmation status")


class ClinicInfo(BaseModel):
    """Clinic information"""
    name: str
    address: str
    hours: str
    phone: str
    email: str
    emergency: str
    services: List[str]


# ============================================================================
# BOOKING UTILITIES
# ============================================================================

def load_bookings() -> Dict:
    """Load bookings from JSON file (thread-safe)."""
    with BOOKING_LOCK:
        if not BOOKINGS_FILE.exists():
            return {"appointments": {}}
        try:
            with open(BOOKINGS_FILE, "r") as f:
                data = json.load(f)

                # Normalize legacy/invalid structures into expected shape.
                if isinstance(data, dict):
                    appointments = data.get("appointments", {})
                    if isinstance(appointments, dict):
                        return {"appointments": appointments}
                    if isinstance(appointments, list):
                        converted = {}
                        for idx, apt in enumerate(appointments):
                            if not isinstance(apt, dict):
                                continue
                            apt_id = apt.get("id") or apt.get("appointment_id") or f"APT-LEGACY-{idx + 1}"
                            converted[apt_id] = apt
                        return {"appointments": converted}

                if isinstance(data, list):
                    converted = {}
                    for idx, apt in enumerate(data):
                        if not isinstance(apt, dict):
                            continue
                        apt_id = apt.get("id") or apt.get("appointment_id") or f"APT-LEGACY-{idx + 1}"
                        converted[apt_id] = apt
                    return {"appointments": converted}

                return {"appointments": {}}
        except Exception:
            return {"appointments": {}}


def save_bookings(data: Dict) -> None:
    """Save bookings to JSON file (thread-safe)."""
    with BOOKING_LOCK:
        with open(BOOKINGS_FILE, "w") as f:
            json.dump(data, f, indent=2)


def load_chat_memory() -> Dict:
    """Load chat memory from JSON file (thread-safe)."""
    with MEMORY_LOCK:
        if not CHAT_MEMORY_FILE.exists():
            return {}
        try:
            with open(CHAT_MEMORY_FILE, "r") as f:
                return json.load(f)
        except Exception:
            return {}


def save_chat_memory(data: Dict) -> None:
    """Save chat memory to JSON file (thread-safe)."""
    with MEMORY_LOCK:
        with open(CHAT_MEMORY_FILE, "w") as f:
            json.dump(data, f, indent=2)


def count_bookings_for_slot(doctor_id: str, date_str: str, time_str: str) -> int:
    """Count existing bookings for a specific slot."""
    bookings = load_bookings()
    count = 0
    for apt in bookings.get("appointments", {}).values():
        if apt["doctor_id"] == doctor_id and apt["date"] == date_str and apt["time"] == time_str and apt.get("status") == "confirmed":
            count += 1
    return count


def count_bookings_for_day(doctor_id: str, date_str: str) -> int:
    """Count bookings for a doctor on a specific day."""
    bookings = load_bookings()
    count = 0
    for apt in bookings.get("appointments", {}).values():
        if apt["doctor_id"] == doctor_id and apt["date"] == date_str and apt.get("status") == "confirmed":
            count += 1
    return count


def get_active_appointment_for_phone(phone: str) -> Optional[Dict[str, Any]]:
    """Return first active upcoming appointment for a phone number, if any."""
    if not phone:
        return None

    prune_past_appointments()
    bookings = load_bookings().get("appointments", {})

    for apt in bookings.values():
        if not isinstance(apt, dict):
            continue
        if apt.get("phone") != phone:
            continue
        if apt.get("status") != "confirmed":
            continue
        if is_past_slot(apt.get("date", ""), apt.get("time", "")):
            continue
        return apt

    return None


def parse_appointment_date(date_str: str) -> Optional[date]:
    """Parse appointment date from common display/user formats."""
    if not date_str:
        return None

    text = date_str.strip()
    lowered = text.lower()
    if lowered == "today":
        return date.today()
    if lowered == "tomorrow":
        return date.today() + timedelta(days=1)

    formats = [
        "%A, %d %b %Y",       # Tuesday, 31 Mar 2026
        "%A, %B %d, %Y",      # Tuesday, March 31, 2026
        "%d %b %Y",           # 31 Mar 2026
        "%Y-%m-%d",           # 2026-03-31
        "%d/%m/%Y",           # 31/03/2026
        "%d-%m-%Y",           # 31-03-2026
    ]
    for fmt in formats:
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def parse_appointment_time(time_str: str) -> Optional[datetime.time]:
    """Parse appointment time in 12-hour clock format."""
    if not time_str:
        return None
    try:
        return datetime.strptime(time_str.strip(), "%I:%M %p").time()
    except Exception:
        return None


def is_clinic_closed_on_date(appt_date: str) -> bool:
    """Return True if clinic is closed for selected date based on policy."""
    parsed_date = parse_appointment_date(appt_date)
    if not parsed_date:
        return False
    closed_day = CLINIC_POLICIES.get("closed_day", "Sunday")
    return parsed_date.strftime("%A") == closed_day


def is_time_within_range(target: datetime.time, start: datetime.time, end: datetime.time) -> bool:
    """Check whether target time falls inside [start, end] range."""
    return start <= target <= end


def validate_clinic_slot(appt_date: str, appt_time: str) -> Optional[str]:
    """Validate appointment slot against clinic closed day and clinic hours."""
    if is_clinic_closed_on_date(appt_date):
        closed_day = CLINIC_POLICIES.get("closed_day", "Sunday")
        return f"Clinic is closed on {closed_day}. Please choose another date."

    parsed_time = parse_appointment_time(appt_time)
    if not parsed_time:
        return None

    clinic_start = parse_appointment_time(CLINIC_WORKING_HOURS.get("start", ""))
    clinic_end = parse_appointment_time(CLINIC_WORKING_HOURS.get("end", ""))
    if clinic_start and clinic_end and not is_time_within_range(parsed_time, clinic_start, clinic_end):
        return (
            f"Clinic is open from {CLINIC_WORKING_HOURS['start']} to {CLINIC_WORKING_HOURS['end']}. "
            "Please choose a time within clinic hours."
        )

    return None


def validate_doctor_slot(doctor: Dict[str, Any], appt_time: str) -> Optional[str]:
    """Validate appointment slot against doctor's working hours and blocked slots."""
    parsed_time = parse_appointment_time(appt_time)
    if not parsed_time:
        return None

    doctor_start = parse_appointment_time(doctor.get("working_hours", {}).get("start", ""))
    doctor_end = parse_appointment_time(doctor.get("working_hours", {}).get("end", ""))
    if doctor_start and doctor_end and not is_time_within_range(parsed_time, doctor_start, doctor_end):
        return (
            f"{doctor['name']} is available from {doctor['working_hours']['start']} "
            f"to {doctor['working_hours']['end']}. Please choose a valid doctor time."
        )

    if appt_time in doctor.get("unavailable_slots", []):
        return f"{doctor['name']} is not available at {appt_time}. Please choose another time."

    return None


def get_clinic_open_state_now() -> str:
    """Return current clinic state: before_open, open, after_close."""
    now_time = datetime.now().time()
    clinic_start = parse_appointment_time(CLINIC_WORKING_HOURS.get("start", "08:00 AM"))
    clinic_end = parse_appointment_time(CLINIC_WORKING_HOURS.get("end", "08:00 PM"))

    if not clinic_start or not clinic_end:
        return "open"
    if now_time < clinic_start:
        return "before_open"
    if now_time > clinic_end:
        return "after_close"
    return "open"


def is_doctor_available_now(doctor: Dict[str, Any]) -> bool:
    """Check whether doctor is currently within working hours."""
    now_time = datetime.now().time()
    doctor_start = parse_appointment_time(doctor.get("working_hours", {}).get("start", ""))
    doctor_end = parse_appointment_time(doctor.get("working_hours", {}).get("end", ""))
    if not doctor_start or not doctor_end:
        return True
    return doctor_start <= now_time <= doctor_end


def is_past_slot(appt_date: str, appt_time: str) -> bool:
    """Return True if appointment slot time is earlier than current local time."""
    parsed_date = parse_appointment_date(appt_date)
    if not parsed_date:
        return False

    parsed_time = parse_appointment_time(appt_time)
    if not parsed_time:
        return False

    slot_dt = datetime.combine(parsed_date, parsed_time)
    return slot_dt < datetime.now()


def prune_past_appointments() -> int:
    """Soft-close past appointments by marking them completed; return number updated."""
    bookings = load_bookings()
    appointments = bookings.get("appointments", {})
    if not isinstance(appointments, dict):
        return 0

    updated_count = 0
    for apt_id, apt in appointments.items():
        if not isinstance(apt, dict):
            continue
        if apt.get("status") != "confirmed":
            continue
        if is_past_slot(apt.get("date", ""), apt.get("time", "")):
            apt["status"] = "completed"
            apt["completed_at"] = datetime.now().isoformat()
            updated_count += 1

    if updated_count:
        save_bookings(bookings)

    return updated_count


def _iter_doctor_slots_for_date(doctor: Dict[str, Any], target_date: date) -> List[Dict[str, str]]:
    """Build slot list for a doctor on one date with real-time validations."""
    slots: List[Dict[str, str]] = []
    date_label = target_date.strftime("%A, %d %b %Y")

    if is_clinic_closed_on_date(date_label):
        return slots

    start_time = datetime.strptime(doctor["working_hours"]["start"], "%I:%M %p").time()
    end_time = datetime.strptime(doctor["working_hours"]["end"], "%I:%M %p").time()
    current_dt = datetime.combine(target_date, start_time)
    end_dt = datetime.combine(target_date, end_time)

    while current_dt <= end_dt:
        time_str = current_dt.strftime("%I:%M %p")

        if is_past_slot(date_label, time_str):
            current_dt += timedelta(minutes=APPOINTMENT_DURATION_MINUTES)
            continue

        if validate_clinic_slot(date_label, time_str):
            current_dt += timedelta(minutes=APPOINTMENT_DURATION_MINUTES)
            continue

        if validate_doctor_slot(doctor, time_str):
            current_dt += timedelta(minutes=APPOINTMENT_DURATION_MINUTES)
            continue

        booked_count = count_bookings_for_slot(doctor["id"], date_label, time_str)
        if booked_count >= doctor["capacity_per_slot"]:
            current_dt += timedelta(minutes=APPOINTMENT_DURATION_MINUTES)
            continue

        slots.append({"date": date_label, "time": time_str, "status": "Available"})

        current_dt += timedelta(minutes=APPOINTMENT_DURATION_MINUTES)

    return slots


def find_next_available_slots(doctor: Dict[str, Any], start_date: date, max_days: int = 7, limit: int = 5) -> List[Dict[str, str]]:
    """Find the next available slots for a doctor from a date forward."""
    results: List[Dict[str, str]] = []

    for offset in range(max_days + 1):
        target_date = start_date + timedelta(days=offset)
        for slot in _iter_doctor_slots_for_date(doctor, target_date):
            if slot["status"] == "Available":
                results.append(slot)
                if len(results) >= limit:
                    return results

    return results


def format_alternative_slots_message(doctor: Dict[str, Any], reference_date: date, preface: str) -> str:
    """Create conversational alternatives text with full slots for the next available date."""
    window_days = int(CLINIC_POLICIES.get("booking_window_days", 7) or 7)
    window_days = max(1, min(window_days, 30))

    for offset in range(window_days + 1):
        target_date = reference_date + timedelta(days=offset)
        day_slots = _iter_doctor_slots_for_date(doctor, target_date)
        available_times = [slot["time"] for slot in day_slots if slot.get("status") == "Available"]
        if not available_times:
            continue

        date_label = target_date.strftime("%A, %d %b %Y")
        lines = [f"- **{slot_time}**" for slot_time in available_times]
        return (
            preface
            + f"\nHere are all available slots for {doctor['name']} on {date_label}:\n"
            + "\n".join(lines)
        )

    return preface + f"\nI couldn't find open slots in the next {window_days} days. Please try another doctor or check back later."


def format_available_dates_message(doctor: Dict[str, Any], reference_date: date, preface: str, limit: int = 7) -> str:
    """Create message showing available dates for a doctor (user picks date first, then times)."""
    window_days = int(CLINIC_POLICIES.get("booking_window_days", 7) or 7)
    window_days = max(1, min(window_days, 30))
    closed_day = CLINIC_POLICIES.get("closed_day", "Sunday")

    available_dates = []
    for offset in range(window_days + 1):
        target_date = reference_date + timedelta(days=offset)
        
        # Skip closed days
        if target_date.strftime("%A") == closed_day:
            continue
        
        # Check if doctor has any available slots on this date
        day_slots = _iter_doctor_slots_for_date(doctor, target_date)
        available_times = [slot["time"] for slot in day_slots if slot.get("status") == "Available"]
        
        if available_times:
            available_dates.append(target_date.strftime("%A, %d %b %Y"))
            if len(available_dates) >= limit:
                break

    if not available_dates:
        return preface + f"\nI couldn't find open slots in the next {window_days} days. Please try another doctor or check back later."

    lines = [f"- {date_str}" for date_str in available_dates]
    return (
        preface
        + f"\nPlease select one of these available dates for {doctor['name']}:\n"
        + "\n".join(lines)
    )


def resolve_doctor(doctor_ref: str) -> Optional[Dict[str, Any]]:
    """Resolve doctor by internal ID, exact name, or loose label text from chat/LLM."""
    if not doctor_ref:
        return None

    text = doctor_ref.strip().lower()

    # Exact ID match first.
    for doctor in CLINIC_DOCTORS:
        if text == doctor["id"].lower():
            return doctor

    normalized_text = re.sub(r"[^a-z0-9]+", " ", text).strip()

    # Match by full/partial doctor name or specialty in free-form labels.
    for doctor in CLINIC_DOCTORS:
        name = doctor["name"].lower()
        specialty = doctor.get("specialty", "").lower()
        normalized_name = re.sub(r"[^a-z0-9]+", " ", name).strip()
        if (
            name == text
            or normalized_name == normalized_text
            or name in text
            or normalized_name in normalized_text
            or (specialty and specialty in text)
        ):
            return doctor

    return None


# ============================================================================
# LANGCHAIN TOOLS
# ============================================================================

@tool
def get_doctors() -> str:
    """Get list of all available doctors with their specialties.
    Use this to show doctors to the user when they want to book an appointment."""
    doctors = []
    for doc in CLINIC_DOCTORS:
        doctors.append(f"- {doc['name']} ({doc['specialty']})")
    return "Available doctors:\n" + "\n".join(doctors)


@tool
def get_available_slots(doctor_id: str, appt_date: str) -> str:
    """Get available appointment slots for a doctor on a given date.
    IMPORTANT: Call this BEFORE asking user to pick a time.
    
    Args:
        doctor_id: The doctor ID (e.g., 'doc_1')
        appt_date: Date in human-readable format (e.g., 'Monday, January 15, 2024')
    
    Returns:
        List of available time slots with their status"""
    
    # Resolve doctor from ID/name/label text.
    doctor = resolve_doctor(doctor_id)
    if not doctor:
        available = ", ".join(d["name"] for d in CLINIC_DOCTORS)
        return f"I couldn't identify that doctor. Please choose one of: {available}."

    requested_date = parse_appointment_date(appt_date) or date.today()
    date_label = requested_date.strftime("%A, %d %b %Y")
    clinic_state_now = get_clinic_open_state_now()

    if requested_date == date.today() and clinic_state_now == "after_close":
        return format_alternative_slots_message(
            doctor,
            requested_date + timedelta(days=1),
            (
                f"Clinic is now closed. Our working hours are {CLINIC_WORKING_HOURS['start']} to "
                f"{CLINIC_WORKING_HOURS['end']}. Let me show you available slots for tomorrow."
            )
        )

    if requested_date == date.today() and clinic_state_now == "open" and not is_doctor_available_now(doctor):
        return format_available_dates_message(
            doctor,
            requested_date,
            "This doctor is not available at this time. Let me show you available dates."
        )

    if is_clinic_closed_on_date(date_label):
        return format_available_dates_message(
            doctor,
            requested_date + timedelta(days=1),
            "Clinic is closed on that day. Let me show you available dates."
        )

    slots_for_day = _iter_doctor_slots_for_date(doctor, requested_date)
    if slots_for_day:
        lines = [f"- **{slot['time']}**" for slot in slots_for_day]

        if requested_date == date.today() and clinic_state_now == "before_open":
            return (
                f"Clinic is currently closed. We open at {CLINIC_WORKING_HOURS['start']}. "
                "However, I can help you book for later today or upcoming days.\n\n"
                f"Here are available slots for {doctor['name']} on {date_label}:\n" + "\n".join(lines)
            )

        return f"Available slots for {doctor['name']} on {date_label}:\n" + "\n".join(lines)

    if requested_date == date.today():
        return format_available_dates_message(
            doctor,
            requested_date + timedelta(days=1),
            "Today's slots are fully booked. Let me show you available dates."
        )

    return format_available_dates_message(
        doctor,
        requested_date + timedelta(days=1),
        "There are no open slots on that date. Let me show you other available dates."
    )

@tool
def book_appointment(doctor_id: str, appt_date: str, appt_time: str, phone: str) -> str:
    """Book an appointment with a doctor.
    
    Args:
        doctor_id: The doctor ID
        appt_date: Appointment date
        appt_time: Appointment time (e.g., '10:00 AM')
        phone: Patient phone number
    
    Returns:
        Confirmation with appointment ID or error message"""
    
    try:
        # Enforce one active appointment per patient phone number.
        existing_appointment = get_active_appointment_for_phone(phone)
        if existing_appointment:
            existing_id = existing_appointment.get("id", "")
            existing_doctor = existing_appointment.get("doctor_name", "your doctor")
            existing_date = existing_appointment.get("date", "selected date")
            existing_time = existing_appointment.get("time", "selected time")
            return (
                f"You already have an active appointment ({existing_id}) with {existing_doctor} "
                f"on {existing_date} at {existing_time}. Please cancel or reschedule it first."
            )

        # Resolve doctor from ID/name/label text.
        doctor = resolve_doctor(doctor_id)
        if not doctor:
            available = ", ".join(d["name"] for d in CLINIC_DOCTORS)
            return f"I couldn't identify that doctor. Please choose one of: {available}."

        doctor_id = doctor["id"]

        requested_date = parse_appointment_date(appt_date) or date.today()

        clinic_slot_error = validate_clinic_slot(appt_date, appt_time)
        if clinic_slot_error:
            if "closed on" in clinic_slot_error.lower():
                return format_alternative_slots_message(
                    doctor,
                    requested_date + timedelta(days=1),
                    "The clinic is closed on that day. Let me check the next available slots for you."
                )
            return format_alternative_slots_message(
                doctor,
                requested_date if requested_date > date.today() else date.today(),
                "Clinic operates between 8 AM and 8 PM. Let me show you available times within working hours."
            )

        doctor_slot_error = validate_doctor_slot(doctor, appt_time)
        if doctor_slot_error:
            return format_available_dates_message(
                doctor,
                requested_date if requested_date > date.today() else date.today(),
                "That time isn't available for this doctor. Let me show you available dates."
            )

        if is_past_slot(appt_date, appt_time):
            return format_available_dates_message(
                doctor,
                date.today(),
                "That time has already passed. Let me show you available dates."
            )
        
        # Check capacity
        booked = count_bookings_for_slot(doctor_id, appt_date, appt_time)
        if booked >= doctor["capacity_per_slot"]:
            return format_available_dates_message(
                doctor,
                requested_date,
                "That time slot is fully booked. Let me show you available dates."
            )
        
        # Check daily capacity
        daily_booked = count_bookings_for_day(doctor_id, appt_date)
        if daily_booked >= doctor["daily_capacity"]:
            return format_available_dates_message(
                doctor,
                requested_date + timedelta(days=1),
                f"{doctor['name']} is fully booked for that day. Let me show you other available dates."
            )
        
        # Create appointment
        appointment_id = f"APT-{uuid.uuid4().hex[:8].upper()}"
        bookings = load_bookings()
        
        bookings["appointments"][appointment_id] = {
            "id": appointment_id,
            "doctor_id": doctor_id,
            "doctor_name": doctor["name"],
            "date": appt_date,
            "time": appt_time,
            "phone": phone,
            "status": "confirmed",
            "created_at": datetime.now().isoformat()
        }
        
        save_bookings(bookings)
        
        confirmation = AppointmentConfirmation(
            appointment_id=appointment_id,
            doctor_name=doctor["name"],
            date=appt_date,
            time=appt_time,
            status="confirmed"
        )
        
        return f"✅ Appointment confirmed!\n{appointment_id}\n{doctor['name']}\n{appt_date} at {appt_time}"
    
    except Exception as e:
        return f"Error booking appointment: {str(e)}"


@tool
def cancel_appointment(appointment_id: str, phone: str) -> str:
    """Cancel an existing appointment.
    
    Args:
        appointment_id: The appointment ID to cancel
        phone: Patient phone number (for verification)
    
    Returns:
        Cancellation confirmation or error message.

    Note:
        Cancelled appointments are soft-deleted by status update in bookings.json."""
    
    try:
        bookings = load_bookings()
        apt = bookings["appointments"].get(appointment_id)
        
        if not apt:
            return f"Error: Appointment {appointment_id} not found"
        
        if apt["phone"] != phone:
            return "Error: Phone number doesn't match this appointment"

        current_status = apt.get("status")
        if current_status == "cancelled":
            return f"Appointment {appointment_id} is already cancelled"
        if current_status == "completed":
            return f"Appointment {appointment_id} is already completed and cannot be cancelled"
        
        # Soft delete: keep row for audit/history and undo-style workflows.
        apt["status"] = "cancelled"
        apt["cancelled_at"] = datetime.now().isoformat()
        save_bookings(bookings)
        
        return f"✅ Appointment {appointment_id} has been cancelled"
    
    except Exception as e:
        return f"Error cancelling appointment: {str(e)}"


@tool
def reschedule_appointment(appointment_id: str, doctor_id: str, appt_date: str, appt_time: str, phone: str) -> str:
    """Reschedule an existing appointment to a new date/time.
    
    Args:
        appointment_id: The appointment ID to reschedule
        doctor_id: Doctor ID
        appt_date: New appointment date
        appt_time: New appointment time
        phone: Patient phone number
    
    Returns:
        Reschedule confirmation or error message"""
    
    try:
        bookings = load_bookings()
        apt = bookings["appointments"].get(appointment_id)
        
        if not apt:
            return f"Error: Appointment {appointment_id} not found"
        
        if apt["phone"] != phone:
            return "Error: Phone number doesn't match"

        current_status = apt.get("status")
        if current_status != "confirmed":
            return f"Error: Appointment {appointment_id} is not active for reschedule"
        
        # Resolve doctor from ID/name/label text.
        doctor = resolve_doctor(doctor_id)
        if not doctor:
            available = ", ".join(d["name"] for d in CLINIC_DOCTORS)
            return f"I couldn't identify that doctor. Please choose one of: {available}."

        doctor_id = doctor["id"]

        requested_date = parse_appointment_date(appt_date) or date.today()

        clinic_slot_error = validate_clinic_slot(appt_date, appt_time)
        if clinic_slot_error:
            if "closed on" in clinic_slot_error.lower():
                return format_alternative_slots_message(
                    doctor,
                    requested_date + timedelta(days=1),
                    "The clinic is closed on that day. Let me check the next available slots for you."
                )
            return format_alternative_slots_message(
                doctor,
                requested_date if requested_date > date.today() else date.today(),
                "Clinic operates between 8 AM and 8 PM. Let me show you available times within working hours."
            )

        doctor_slot_error = validate_doctor_slot(doctor, appt_time)
        if doctor_slot_error:
            return format_alternative_slots_message(
                doctor,
                requested_date if requested_date > date.today() else date.today(),
                "That time isn't available for this doctor, but here are some good options for you."
            )

        if is_past_slot(appt_date, appt_time):
            return format_alternative_slots_message(
                doctor,
                date.today(),
                "That time has already passed. Let me show you available upcoming slots."
            )
        
        booked = count_bookings_for_slot(doctor_id, appt_date, appt_time)
        if booked >= doctor["capacity_per_slot"]:
            return format_alternative_slots_message(
                doctor,
                requested_date,
                "That slot is already booked. Let me show you the next available options."
            )
        
        # Update appointment
        apt["date"] = appt_date
        apt["time"] = appt_time
        apt["doctor_id"] = doctor_id
        apt["doctor_name"] = doctor["name"]
        
        save_bookings(bookings)
        
        return f"✅ Appointment rescheduled to {doctor['name']} on {appt_date} at {appt_time}"
    
    except Exception as e:
        return f"Error rescheduling appointment: {str(e)}"


@tool
def get_clinic_info() -> str:
    """Get general clinic information like hours, services, and contact details."""
    services = "\n".join([f"- {s}" for s in CLINIC_SERVICES])
    return f"""
**{CLINIC_PROFILE['name']}**

📍 Address: {CLINIC_PROFILE['address']}
📞 Phone: {CLINIC_PROFILE['phone']}
📧 Email: {CLINIC_PROFILE['email']}
🚨 Emergency: {CLINIC_PROFILE['emergency']}
⏰ Hours: {CLINIC_PROFILE['hours']}

Services:
{services}

Appointment Duration: {CLINIC_POLICIES['appointment_duration']}
Booking Window: {CLINIC_POLICIES['booking_window']}
Cancellation Policy: {CLINIC_POLICIES['cancellation']}
"""


@tool
def check_clinic_availability(question: str) -> str:
    """Answer clinic opening/closing and booking-hours questions using deterministic policy + system time.

    Use this for questions like:
    - Is the clinic open now?
    - Is the clinic open on Sunday?
    - Can I book after 8 PM?
    """
    text = (question or "").strip().lower()
    closed_day = CLINIC_POLICIES.get("closed_day", "Sunday")
    open_time_text = CLINIC_WORKING_HOURS.get("start", "08:00 AM")
    close_time_text = CLINIC_WORKING_HOURS.get("end", "08:00 PM")
    open_time = parse_appointment_time(open_time_text)
    close_time = parse_appointment_time(close_time_text)

    weekdays = {
        "monday": "Monday",
        "tuesday": "Tuesday",
        "wednesday": "Wednesday",
        "thursday": "Thursday",
        "friday": "Friday",
        "saturday": "Saturday",
        "sunday": "Sunday",
    }

    mentioned_day = next((day for key, day in weekdays.items() if key in text), None)
    if mentioned_day:
        if mentioned_day == closed_day:
            return (
                f"No, the clinic is closed on {closed_day}. "
                f"Our working days are Monday to Saturday, {open_time_text} to {close_time_text}."
            )
        return (
            f"Yes, we are open on {mentioned_day}. "
            f"Working hours are {open_time_text} to {close_time_text}."
        )

    match = re.search(r"(\d{1,2})(?::(\d{2}))?\s*(am|pm)", text)
    asked_time = None
    if match:
        hour = int(match.group(1))
        minute = int(match.group(2) or 0)
        meridiem = match.group(3).upper()
        asked_time = parse_appointment_time(f"{hour:02d}:{minute:02d} {meridiem}")

    if asked_time and open_time and close_time:
        if asked_time > close_time or asked_time < open_time:
            return (
                f"No, appointments are only available during clinic hours: {open_time_text} to {close_time_text}. "
                "Please choose a time within these hours."
            )
        return (
            f"Yes, that time is within clinic hours ({open_time_text} to {close_time_text}). "
            "I can help you check available slots."
        )

    if "now" in text or "open" in text or "closed" in text or "hours" in text:
        today_name = date.today().strftime("%A")
        if today_name == closed_day:
            return (
                f"The clinic is closed today ({closed_day}). "
                f"We'll open tomorrow at {open_time_text}."
            )

        state = get_clinic_open_state_now()
        if state == "open":
            return f"Yes, the clinic is currently open. Our working hours are {open_time_text} to {close_time_text}."
        if state == "before_open":
            return f"The clinic is currently closed. We open today at {open_time_text}."
        return f"The clinic is currently closed for today. We open tomorrow at {open_time_text}."

    return (
        f"Clinic hours are {open_time_text} to {close_time_text}, and we are closed on {closed_day}. "
        "I can also help you check appointment availability."
    )


@tool
def get_booking_dates(limit: int = 7) -> str:
    """Get upcoming bookable dates from today, excluding clinic closed day."""
    closed_day = CLINIC_POLICIES.get("closed_day", "Sunday")
    max_days = max(1, min(int(limit), 14))

    options: List[str] = []
    offset = 0
    while len(options) < max_days and offset < 30:
        target = date.today() + timedelta(days=offset)
        offset += 1
        if target.strftime("%A") == closed_day:
            continue
        options.append(target.strftime("%A, %d %b %Y"))

    if not options:
        return "I couldn't find any open booking dates right now."

    lines = [f"- {d}" for d in options]
    return "Upcoming available booking dates:\n" + "\n".join(lines)


@tool
def get_user_appointments(phone: str) -> str:
    """Get all appointments for a user by phone number.
    
    Args:
        phone: Patient phone number
    
    Returns:
        List of user's appointments"""
    
    # Keep storage fresh so users never see expired appointments.
    prune_past_appointments()
    bookings = load_bookings()
    user_apt = []
    
    for apt_id, apt in bookings.get("appointments", {}).items():
        if apt["phone"] == phone and apt.get("status") == "confirmed":
            user_apt.append(f"- {apt['doctor_name']} on {apt['date']} at {apt['time']} ({apt_id})")
    
    if not user_apt:
        return "You have no upcoming appointments"
    
    return "Your appointments:\n" + "\n".join(user_apt)


# ============================================================================
# LANGCHAIN AGENT
# ============================================================================

class LangChainMedicalAgent:
    """Medical assistant agent using LangChain + LangGraph with tool calling."""
    
    def __init__(self):
        """Initialize the LangChain + LangGraph agent."""
        
        self.chat_memory = load_chat_memory()
        
        # Initialize LLM
        self.llm = ChatOpenAI(
            model=MODEL_NAME,
            api_key=MODEL_API_KEY,
            base_url=MODEL_BASE_URL if MODEL_BASE_URL != "https://api.openai.com/v1" else None,
            temperature=0.7,
            timeout=30
        )
        
        # Define tools
        self.tools = [
            get_doctors,
            get_booking_dates,
            get_available_slots,
            book_appointment,
            cancel_appointment,
            reschedule_appointment,
            get_clinic_info,
            check_clinic_availability,
            get_user_appointments,
        ]
        
        # Create system prompt (policy-aware and dynamically grounded from config)
        policy_context = (
            f"Clinic name: {CLINIC_PROFILE['name']}\n"
            f"Clinic hours: {CLINIC_WORKING_HOURS['start']} to {CLINIC_WORKING_HOURS['end']}\n"
            f"Closed day: {CLINIC_POLICIES['closed_day']}\n"
            f"Appointment duration: {CLINIC_POLICIES['appointment_duration']}\n"
            f"Booking window: {CLINIC_POLICIES['booking_window']}\n"
            f"Cancellation policy: {CLINIC_POLICIES['cancellation']}\n"
            f"Triage notice: {CLINIC_POLICIES['triage_notice']}"
        )

        self.system_prompt = f"""You are Squad Clinic assistant.

    Current clinic policy context (source of truth):
    {policy_context}

Behavior policy:
- Be natural and conversational. Do not sound robotic.
- Never force users to click buttons; options are optional shortcuts.
- Handle free-text messages naturally and use tools when needed.
- If user asks clinic-related queries, answer directly and clearly.
- For any question about opening/closing status, day-wise availability (like Sunday), current status (open now), or time-window eligibility (like after 8 PM), ALWAYS call check_clinic_availability before answering.
- For booking requests where date is not yet selected, call get_booking_dates and offer those dates.
- For booking/cancel/reschedule, ask only one concise follow-up question at a time when details are missing.
- If request is out of clinic scope, use a soft redirect:
    1) briefly acknowledge,
    2) say you handle clinic services,
    3) offer help with appointment booking, doctor availability, reschedule, cancel, or clinic info.
- Do not invent facts; rely on tools and configured clinic data.
- For emergency signs, prioritize emergency guidance immediately.

Real-world receptionist rules:
- ALWAYS call get_available_slots before asking users to pick a time.
- NEVER guess availability; rely on tools.
- Never claim "no slots" unless a tool call confirms it for the requested doctor/date range.
- Prioritize TODAY first and show only valid remaining slots.
- If today's slots are full or passed, say "Today's slots are fully booked. Let me check availability for tomorrow." then suggest upcoming options.
- If clinic is closed now:
    - before opening: mention opening time and still offer booking for later today/upcoming days.
    - after closing: mention working hours and proactively suggest tomorrow.
- For any invalid/past/full slot, explain briefly and immediately suggest alternatives.
- Never leave the user stuck; always provide a next step.

Response style:
- Avoid technical errors like "validation failed".
- Use friendly WhatsApp-like replies:
    "That time isn't available, but here are some options for you."
    "Let me check the next available slots."
"""
        
        # Create LangGraph ReAct agent with tools
        try:
            self.agent = create_react_agent(self.llm, self.tools)
        except Exception as e:
            print(f"⚠️  Warning: Could not create agent: {e}")
            self.agent = None

    
    def _detect_emergency(self, message: str) -> bool:
        """Detect emergency keywords (outside LLM for fast response)."""
        message_lower = message.lower()
        for keyword in EMERGENCY_KEYWORDS + URGENT_KEYWORDS:
            if keyword in message_lower:
                return True
        return False
    
    def _handle_emergency(self) -> str:
        """Handle emergency response."""
        return f"""🚨 **EMERGENCY ALERT**

This is a serious medical emergency. Please call:
📞 {CLINIC_PROFILE['emergency']} (Emergency Hotline)

Do NOT wait for a response from this chatbot. Contact emergency services immediately."""

    def _is_booking_intent(self, message: str) -> bool:
        """Detect explicit booking intent for guided flow (opt-in only)."""
        text = message.strip().lower()
        explicit_triggers = {
            "book", "book appointment", "book an appointment", "start booking",
            "show doctors", "doctor availability", "show availability",
        }
        return text in explicit_triggers

    def _is_cancel_intent(self, message: str) -> bool:
        """Detect cancellation intent."""
        text = message.lower()
        return any(word in text for word in ["cancel", "cancellation"])

    def _is_reschedule_intent(self, message: str) -> bool:
        """Detect reschedule intent."""
        text = message.lower()
        return any(word in text for word in ["reschedule", "change", "move"])

    def _get_user_active_appointments(self, phone_number: str) -> List[Dict[str, Any]]:
        """Get active (non-cancelled) appointments for a phone number."""
        prune_past_appointments()
        bookings = load_bookings().get("appointments", {})
        user_apts: List[Dict[str, Any]] = []

        for apt_id, apt in bookings.items():
            if not isinstance(apt, dict):
                continue
            if apt.get("phone") == phone_number and apt.get("status") == "confirmed":
                user_apts.append({
                    "appointment_id": apt_id,
                    "doctor_id": apt.get("doctor_id", ""),
                    "doctor_name": apt.get("doctor_name", "Doctor"),
                    "date": apt.get("date", ""),
                    "time": apt.get("time", ""),
                })

        return user_apts

    def _build_appointment_options(self, appointments: List[Dict[str, Any]]) -> List[Dict[str, str]]:
        """Build appointment options for cancel/reschedule selection."""
        options: List[Dict[str, str]] = []
        for index, apt in enumerate(appointments, 1):
            apt_id = apt.get("appointment_id", "")
            label = f"{index}. {apt.get('doctor_name', 'Doctor')} on {apt.get('date', '')} at {apt.get('time', '')} ({apt_id})"
            options.append({
                "id": f"apt_{index}",
                "label": label,
                "value": apt_id,
                "status": "available",
            })
        return options

    def _find_appointment_value(self, message: str, appointments: List[Dict[str, Any]]) -> Optional[str]:
        """Resolve appointment ID from typed index, appointment ID, or label text."""
        text = message.strip().lower()

        if text.isdigit():
            idx = int(text) - 1
            if 0 <= idx < len(appointments):
                return appointments[idx].get("appointment_id", "")

        for apt in appointments:
            apt_id = apt.get("appointment_id", "")
            if text == apt_id.lower() or apt_id.lower() in text:
                return apt_id

        return None

    def _build_doctor_options(self) -> List[Dict[str, str]]:
        """Build doctor options for button-based selection."""
        options = []
        for doc in CLINIC_DOCTORS:
            options.append({
                "id": doc["id"],
                "label": f"{doc['name']} ({doc['specialty']})",
                "value": doc["id"],
                "status": "available",
            })
        return options

    def _build_date_options(self) -> List[Dict[str, str]]:
        """Build next available booking dates."""
        options: List[Dict[str, str]] = []
        closed_day = CLINIC_POLICIES.get("closed_day", "Sunday")
        offset = 0

        while len(options) < 5 and offset < 14:
            d = date.today() + timedelta(days=offset)
            offset += 1
            if d.strftime("%A") == closed_day:
                continue

            label = d.strftime("%A, %d %b %Y")
            options.append({
                "id": f"date_{len(options) + 1}",
                "label": label,
                "value": label,
                "status": "available",
            })

        return options

    def _find_doctor(self, message: str) -> Optional[Dict[str, Any]]:
        """Resolve doctor from ID, name, or list index (including partial name matching)."""
        text = message.strip().lower()

        # direct ID match
        for doc in CLINIC_DOCTORS:
            if text == doc["id"].lower():
                return doc

        # index match (1-based)
        if text.isdigit():
            idx = int(text) - 1
            if 0 <= idx < len(CLINIC_DOCTORS):
                return CLINIC_DOCTORS[idx]

        # full name match
        for doc in CLINIC_DOCTORS:
            if doc["name"].lower() in text:
                return doc

        # last name only match (e.g., "lee" matches "Dr. Lee")
        for doc in CLINIC_DOCTORS:
            last_name = doc["name"].split()[-1].lower()  # Extract last name
            if last_name in text:
                return doc

        return None

    def _remember_doctor_context(self, user_memory: Dict[str, Any], text: str) -> Optional[Dict[str, Any]]:
        """Store the most recent doctor mentioned by user/assistant text for follow-up checks."""
        doctor = resolve_doctor(text)
        if not doctor:
            return None

        context = user_memory.setdefault("context", {})
        context["last_doctor_id"] = doctor["id"]
        context["last_doctor_name"] = doctor["name"]
        return doctor

    def _get_last_doctor_from_context(self, user_memory: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Read previously selected doctor from conversation context."""
        context = user_memory.get("context", {})
        doctor_id = context.get("last_doctor_id", "")
        return resolve_doctor(doctor_id)

    def _remember_date_context(self, user_memory: Dict[str, Any], text: str) -> Optional[str]:
        """Store the most recent requested date in normalized label form (extract from longer messages too)."""
        if not text:
            return None

        # First try direct parse of the full text
        parsed = parse_appointment_date(text)
        if parsed:
            label = parsed.strftime("%A, %d %b %Y")
            context = user_memory.setdefault("context", {})
            context["last_requested_date"] = label
            return label
        
        # For longer messages, extract relative dates like "today", "tomorrow"
        text_lower = text.lower()
        if "today" in text_lower:
            parsed = date.today()
        elif "tomorrow" in text_lower:
            parsed = date.today() + timedelta(days=1)
        else:
            return None

        label = parsed.strftime("%A, %d %b %Y")
        context = user_memory.setdefault("context", {})
        context["last_requested_date"] = label
        return label

    def _get_last_date_from_context(self, user_memory: Dict[str, Any]) -> str:
        """Read most recent requested date label from conversation context."""
        context = user_memory.get("context", {})
        return context.get("last_requested_date") or date.today().strftime("%A, %d %b %Y")

    def _is_phone_like_input(self, text: str) -> bool:
        """Detect phone-number-like user input."""
        digits = re.sub(r"\D", "", text or "")
        return len(digits) >= 10

    def _find_date_value(self, message: str, date_options: List[Dict[str, str]]) -> Optional[str]:
        """Resolve date option from value, label, index, or relative words."""
        text = message.strip().lower()

        # direct label/value match
        for option in date_options:
            label = option.get("label", "").lower()
            value = option.get("value", "").lower()
            if text == label or text == value:
                return option["value"]

        # index match (1-based)
        if text.isdigit():
            idx = int(text) - 1
            if 0 <= idx < len(date_options):
                return date_options[idx]["value"]

        # natural references
        if text == "today" and date_options:
            return date_options[0]["value"]
        if text == "tomorrow" and len(date_options) > 1:
            return date_options[1]["value"]

        return None

    def _build_slot_options(self, doctor_id: str, appt_date: str) -> tuple[str, List[Dict[str, str]]]:
        """Build slot summary text and selectable available slot buttons."""
        doctor = next((d for d in CLINIC_DOCTORS if d["id"] == doctor_id), None)
        if not doctor:
            return "Doctor not found.", []

        if parse_appointment_date(appt_date) == date.today() and get_clinic_open_state_now() == "open" and not is_doctor_available_now(doctor):
            return format_alternative_slots_message(
                doctor,
                date.today(),
                "This doctor is not available at this time. Let me show the next available slots."
            ), []

        clinic_slot_error = validate_clinic_slot(appt_date, doctor["working_hours"]["start"])
        if clinic_slot_error and "closed on" in clinic_slot_error.lower():
            return clinic_slot_error, []

        start_time = datetime.strptime(doctor["working_hours"]["start"], "%I:%M %p").time()
        end_time = datetime.strptime(doctor["working_hours"]["end"], "%I:%M %p").time()
        current_time = datetime.combine(date.today(), start_time)
        end_datetime = datetime.combine(date.today(), end_time)

        lines = []
        options = []
        slot_index = 1

        while current_time <= end_datetime:
            time_str = current_time.strftime("%I:%M %p")

            # Hide slots that are already in the past for the selected date.
            if is_past_slot(appt_date, time_str):
                current_time += timedelta(minutes=APPOINTMENT_DURATION_MINUTES)
                continue

            # Hide slots outside clinic hours.
            if validate_clinic_slot(appt_date, time_str):
                current_time += timedelta(minutes=APPOINTMENT_DURATION_MINUTES)
                continue

            # Hide unavailable slots from guided chat flow output.
            if time_str in doctor["unavailable_slots"]:
                current_time += timedelta(minutes=APPOINTMENT_DURATION_MINUTES)
                continue

            booked_count = count_bookings_for_slot(doctor_id, appt_date, time_str)
            if booked_count >= doctor["capacity_per_slot"]:
                current_time += timedelta(minutes=APPOINTMENT_DURATION_MINUTES)
                continue

            lines.append(f"{slot_index}. {time_str}")
            options.append({
                "id": f"slot_{len(options) + 1}",
                "label": time_str,
                "value": time_str,
                "status": "available",
            })

            slot_index += 1
            current_time += timedelta(minutes=APPOINTMENT_DURATION_MINUTES)

        if not lines:
            return f"No future timings available for {doctor['name']} on {appt_date}.", []

        text = f"Available timings for {doctor['name']} on {appt_date}:\n" + "\n".join(lines)
        return text, options

    def _handle_guided_booking(self, phone_number: str, message: str, user_memory: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Guided booking flow to ensure doctor/date/time are selected via options."""
        flow = user_memory.setdefault("booking_flow", {"active": False})
        text = message.strip()
        lower = text.lower()

        if flow.get("active") and lower in {"cancel", "stop", "exit"}:
            user_memory["booking_flow"] = {"active": False}
            return {
                "message": "Booking flow cancelled. You can say 'book appointment' any time to start again.",
                "options": [],
                "type": "text",
            }

        if not flow.get("active"):
            if not self._is_booking_intent(text):
                return None

            doctor_options = self._build_doctor_options()
            user_memory["booking_flow"] = {
                "active": True,
                "stage": "select_doctor",
            }
            return {
                "message": "Please select a doctor first. I will then show available dates and timings.",
                "options": doctor_options,
                "type": "buttons",
            }

        stage = flow.get("stage")

        if stage == "select_doctor":
            doctor = self._find_doctor(text)
            if not doctor:
                return {
                    "message": "Please choose one of the doctors below.",
                    "options": self._build_doctor_options(),
                    "type": "buttons",
                }

            date_options = self._build_date_options()
            flow["doctor_id"] = doctor["id"]
            flow["doctor_name"] = doctor["name"]
            flow["stage"] = "select_date"
            return {
                "message": f"Selected {doctor['name']}. Now select your preferred date.",
                "options": date_options,
                "type": "buttons",
            }

        if stage == "select_date":
            date_options = self._build_date_options()
            selected_date = self._find_date_value(text, date_options)
            if not selected_date:
                return {
                    "message": "Please select one of the available dates below.",
                    "options": date_options,
                    "type": "buttons",
                }

            flow["selected_date"] = selected_date
            flow["stage"] = "select_time"

            slot_text, slot_options = self._build_slot_options(flow["doctor_id"], selected_date)
            if not slot_options:
                flow["stage"] = "select_date"
                return {
                    "message": slot_text + "\n\nNo free slots found for this date. Please pick another date.",
                    "options": date_options,
                    "type": "buttons",
                }

            return {
                "message": slot_text + "\n\nSelect any available time below:",
                "options": slot_options,
                "type": "buttons",
            }

        if stage == "select_time":
            selected_time = text
            _, slot_options = self._build_slot_options(flow["doctor_id"], flow["selected_date"])
            valid_times = {opt.get("value", "") for opt in slot_options}

            if selected_time not in valid_times:
                return {
                    "message": "Please choose a valid available time from the options below.",
                    "options": slot_options,
                    "type": "buttons",
                }

            result = book_appointment.invoke({
                "doctor_id": flow["doctor_id"],
                "appt_date": flow["selected_date"],
                "appt_time": selected_time,
                "phone": phone_number,
            })

            user_memory["booking_flow"] = {"active": False}
            return {
                "message": result,
                "options": [],
                "type": "text",
            }

        user_memory["booking_flow"] = {"active": False}
        return None

    def _handle_guided_cancel(self, phone_number: str, message: str, user_memory: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Guided cancel flow: select appointment -> cancel."""
        flow = user_memory.setdefault("cancel_flow", {"active": False})
        text = message.strip()
        lower = text.lower()

        if flow.get("active") and lower in {"stop", "exit"}:
            user_memory["cancel_flow"] = {"active": False}
            return {
                "message": "Cancellation flow stopped.",
                "options": [],
                "type": "text",
            }

        if not flow.get("active"):
            if not self._is_cancel_intent(text):
                return None

            appointments = self._get_user_active_appointments(phone_number)
            if not appointments:
                return {
                    "message": "You have no active appointments to cancel.",
                    "options": [],
                    "type": "text",
                }

            user_memory["cancel_flow"] = {
                "active": True,
                "stage": "select_appointment",
            }
            return {
                "message": "Select the appointment you want to cancel:",
                "options": self._build_appointment_options(appointments),
                "type": "buttons",
            }

        if flow.get("stage") == "select_appointment":
            appointments = self._get_user_active_appointments(phone_number)
            selected_apt_id = self._find_appointment_value(text, appointments)
            if not selected_apt_id:
                return {
                    "message": "Please choose one appointment below to cancel.",
                    "options": self._build_appointment_options(appointments),
                    "type": "buttons",
                }

            result = cancel_appointment.invoke({
                "appointment_id": selected_apt_id,
                "phone": phone_number,
            })
            user_memory["cancel_flow"] = {"active": False}
            return {
                "message": result,
                "options": [],
                "type": "text",
            }

        user_memory["cancel_flow"] = {"active": False}
        return None

    def _handle_guided_reschedule(self, phone_number: str, message: str, user_memory: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Guided reschedule flow: appointment -> doctor -> date -> time."""
        flow = user_memory.setdefault("reschedule_flow", {"active": False})
        text = message.strip()
        lower = text.lower()

        if flow.get("active") and lower in {"stop", "exit"}:
            user_memory["reschedule_flow"] = {"active": False}
            return {
                "message": "Reschedule flow stopped.",
                "options": [],
                "type": "text",
            }

        if not flow.get("active"):
            if not self._is_reschedule_intent(text):
                return None

            appointments = self._get_user_active_appointments(phone_number)
            if not appointments:
                return {
                    "message": "You have no active appointments to reschedule.",
                    "options": [],
                    "type": "text",
                }

            # If only one appointment, auto-select it and move to doctor selection
            if len(appointments) == 1:
                apt = appointments[0]
                flow["appointment_id"] = apt["appointment_id"]
                flow["active"] = True
                flow["stage"] = "select_doctor"
                
                # Check if doctor is already mentioned in message
                doctor = self._find_doctor(text)
                if doctor:
                    flow["doctor_id"] = doctor["id"]
                    flow["doctor_name"] = doctor["name"]
                    flow["stage"] = "select_date"
                    
                    # Check if date is already mentioned
                    parsed_date = self._remember_date_context(user_memory, text)
                    if parsed_date:
                        flow["selected_date"] = parsed_date
                        flow["stage"] = "select_time"
                        slot_text, slot_options = self._build_slot_options(doctor["id"], parsed_date)
                        if not slot_options:
                            flow["stage"] = "select_date"
                            date_options = self._build_date_options()
                            return {
                                "message": slot_text + "\n\nNo free slots found for this date. Pick another date.",
                                "options": date_options,
                                "type": "buttons",
                            }
                        return {
                            "message": slot_text + "\n\nSelect a new time below:",
                            "options": slot_options,
                            "type": "buttons",
                        }
                    
                    date_options = self._build_date_options()
                    return {
                        "message": f"Selected {doctor['name']}. Now choose a new date.",
                        "options": date_options,
                        "type": "buttons",
                    }
                
                return {
                    "message": "Now choose the doctor for the new appointment:",
                    "options": self._build_doctor_options(),
                    "type": "buttons",
                }
            
            # Multiple appointments: ask user to select
            user_memory["reschedule_flow"] = {
                "active": True,
                "stage": "select_appointment",
            }
            return {
                "message": "Select the appointment you want to reschedule:",
                "options": self._build_appointment_options(appointments),
                "type": "buttons",
            }

        stage = flow.get("stage")

        if stage == "select_appointment":
            appointments = self._get_user_active_appointments(phone_number)
            selected_apt_id = self._find_appointment_value(text, appointments)
            if not selected_apt_id:
                return {
                    "message": "Please choose one appointment below to reschedule.",
                    "options": self._build_appointment_options(appointments),
                    "type": "buttons",
                }

            flow["appointment_id"] = selected_apt_id
            flow["stage"] = "select_doctor"
            return {
                "message": "Now choose the doctor for the new appointment:",
                "options": self._build_doctor_options(),
                "type": "buttons",
            }

        if stage == "select_doctor":
            doctor = self._find_doctor(text)
            if not doctor:
                return {
                    "message": "Please choose one of the doctors below.",
                    "options": self._build_doctor_options(),
                    "type": "buttons",
                }

            flow["doctor_id"] = doctor["id"]
            flow["doctor_name"] = doctor["name"]
            flow["stage"] = "select_date"
            return {
                "message": f"Selected {doctor['name']}. Now choose a new date.",
                "options": self._build_date_options(),
                "type": "buttons",
            }

        if stage == "select_date":
            date_options = self._build_date_options()
            selected_date = self._find_date_value(text, date_options)
            if not selected_date:
                return {
                    "message": "Please choose one of the dates below.",
                    "options": date_options,
                    "type": "buttons",
                }

            flow["selected_date"] = selected_date
            flow["stage"] = "select_time"
            slot_text, slot_options = self._build_slot_options(flow["doctor_id"], selected_date)
            if not slot_options:
                flow["stage"] = "select_date"
                return {
                    "message": slot_text + "\n\nNo free slots found for this date. Pick another date.",
                    "options": date_options,
                    "type": "buttons",
                }

            return {
                "message": slot_text + "\n\nSelect a new time below:",
                "options": slot_options,
                "type": "buttons",
            }

        if stage == "select_time":
            selected_time = text
            _, slot_options = self._build_slot_options(flow["doctor_id"], flow["selected_date"])
            valid_times = {opt.get("value", "") for opt in slot_options}

            if selected_time not in valid_times:
                return {
                    "message": "Please choose a valid available time from the options below.",
                    "options": slot_options,
                    "type": "buttons",
                }

            result = reschedule_appointment.invoke({
                "appointment_id": flow["appointment_id"],
                "doctor_id": flow["doctor_id"],
                "appt_date": flow["selected_date"],
                "appt_time": selected_time,
                "phone": phone_number,
            })
            user_memory["reschedule_flow"] = {"active": False}
            return {
                "message": result,
                "options": [],
                "type": "text",
            }

        user_memory["reschedule_flow"] = {"active": False}
        return None
    
    async def process_message(
        self,
        phone_number: str,
        message: str
    ) -> Dict[str, Any]:
        """Process user message and generate response."""
        
        try:
            # 1. EMERGENCY CHECK (fast-path)
            if self._detect_emergency(message):
                return {
                    "message": self._handle_emergency(),
                    "options": [],
                    "type": "text"
                }
            
            # 2. LOAD MEMORY
            if phone_number not in self.chat_memory:
                self.chat_memory[phone_number] = {
                    "conversation": [],
                    "user_data": {"phone": phone_number},
                    "created_at": datetime.now().isoformat(),
                    "last_interaction": datetime.now().isoformat()
                }
            
            user_memory = self.chat_memory[phone_number]
            user_memory["last_interaction"] = datetime.now().isoformat()
            
            # Add user message to history
            user_memory["conversation"].append({
                "role": "user",
                "content": message
            })

            # Keep track of referenced doctor across turns (e.g., "Dr. Smith - General Practice").
            message_doctor = self._remember_doctor_context(user_memory, message)
            message_date = self._remember_date_context(user_memory, message)

            # Deterministic guardrail: booking must start with doctor selection.
            lower_message = message.strip().lower()
            booking_context = user_memory.setdefault("context", {})

            booking_intent = any(
                phrase in lower_message
                for phrase in ["book appointment", "book an appointment", "book", "appointment"]
            )
            if booking_intent:
                booking_context["booking_in_progress"] = True

            has_time_input = parse_appointment_time(message) is not None
            has_phone_input = self._is_phone_like_input(message)
            booking_stage_input = message_date is not None or has_time_input or has_phone_input
            booking_in_progress = bool(booking_context.get("booking_in_progress"))
            active_doctor = message_doctor or self._get_last_doctor_from_context(user_memory)

            if (booking_intent or (booking_in_progress and booking_stage_input)) and not active_doctor:
                doctor_options = self._build_doctor_options()
                response = {
                    "message": "Please select a doctor first, then I will show available dates and slots.",
                    "options": doctor_options,
                    "type": "buttons",
                }
                user_memory["conversation"].append({
                    "role": "assistant",
                    "content": response["message"],
                })
                save_chat_memory(self.chat_memory)
                return response

            # Try guided reschedule flow (if active or reschedule intent detected)
            reschedule_response = self._handle_guided_reschedule(phone_number, message, user_memory)
            if reschedule_response is not None:
                user_memory["conversation"].append({
                    "role": "assistant",
                    "content": reschedule_response["message"],
                })
                save_chat_memory(self.chat_memory)
                return reschedule_response

            # Try guided cancel flow (if active or cancel intent detected)
            cancel_response = self._handle_guided_cancel(phone_number, message, user_memory)
            if cancel_response is not None:
                user_memory["conversation"].append({
                    "role": "assistant",
                    "content": cancel_response["message"],
                })
                save_chat_memory(self.chat_memory)
                return cancel_response

            # Keep last 20 messages for context
            conversation = user_memory["conversation"][-20:]
            
            # 3. BUILD MESSAGES FOR AGENT
            messages = []
            
            # Add conversation history (excluding current message)
            for msg in conversation[:-1]:
                if msg["role"] == "user":
                    messages.append(HumanMessage(content=msg["content"]))
                else:
                    messages.append(AIMessage(content=msg["content"]))
            
            # Add current user message
            messages.append(HumanMessage(content=message))
            
            # 4. RUN AGENT WITH LANGRAPH
            response_text = ""
            
            try:
                # Invoke agent with system prompt and messages
                response = await asyncio.to_thread(
                    self._invoke_agent,
                    messages
                )
                response_text = response.strip() if response else ""
                
                if not response_text:
                    response_text = "I couldn't process that. Please try again."
                
            except Exception as e:
                response_text = f"I encountered an issue: {str(e)[:100]}. Please try again."

            # Keep doctor context fresh even if assistant mentions a doctor by name.
            self._remember_doctor_context(user_memory, response_text)
            self._remember_date_context(user_memory, response_text)

            # Guardrail: normalize slot-related replies to deterministic tool output.
            response_lower = response_text.lower()
            slot_related_phrases = [
                "available slots",
                "next available slots",
                "which time would you like",
                "what time would you like",
                "not available on",
                "isn't available",
                "not available today",
                "available for today",
            ]
            if any(phrase in response_lower for phrase in slot_related_phrases):
                doctor_for_slots = message_doctor or self._get_last_doctor_from_context(user_memory)
                if doctor_for_slots:
                    target_date = message_date or self._get_last_date_from_context(user_memory)
                    verified_slots = get_available_slots.invoke({
                        "doctor_id": doctor_for_slots["id"],
                        "appt_date": target_date,
                    })
                    verified_lower = verified_slots.lower()
                    if "please select one of these available dates" in verified_lower or "available dates" in verified_lower:
                        response_text = verified_slots + "\n\nWhich date would you like to book your appointment?"
                    else:
                        response_text = verified_slots + "\n\nWhat time would you like to book your appointment?"

            # Guardrail: if model says "checking/wait" for a doctor, complete the check in this same turn.
            response_lower = response_text.lower()
            pending_phrases = [
                "one moment", "please hold", "just a moment", "let me check", "checking", "please wait",
            ]
            if any(phrase in response_lower for phrase in pending_phrases):
                doctor_for_check = message_doctor or self._get_last_doctor_from_context(user_memory)
                if doctor_for_check:
                    requested_date = parse_appointment_date(message) or date.today()
                    date_label = requested_date.strftime("%A, %d %b %Y")
                    verified = get_available_slots.invoke({
                        "doctor_id": doctor_for_check["id"],
                        "appt_date": date_label,
                    })
                    response_text = (
                        f"Here are the latest available slots for {doctor_for_check['name']}:\n"
                        f"{verified}"
                    )

            # Guardrail: verify any "no slots" claim against real tool output before replying.
            response_lower = response_text.lower()
            if "no available slots" in response_lower or "no slots" in response_lower:
                doctor = message_doctor or self._get_last_doctor_from_context(user_memory)
                if doctor:
                    requested_date = parse_appointment_date(message) or date.today()
                    date_label = requested_date.strftime("%A, %d %b %Y")
                    verified = get_available_slots.invoke({
                        "doctor_id": doctor["id"],
                        "appt_date": date_label,
                    })
                    verified_lower = verified.lower()
                    if "available slots for" in verified_lower or "next available options" in verified_lower:
                        response_text = (
                            f"I checked again and found availability for {doctor['name']}.\n"
                            f"{verified}"
                        )

            # Guardrail: when asking for a booking date, always provide concrete upcoming open dates.
            response_lower = response_text.lower()
            asks_for_date = (
                "which date" in response_lower
                or "what date" in response_lower
                or "preferred date" in response_lower
            )
            if asks_for_date and "upcoming available booking dates" not in response_lower:
                # Avoid duplicating dates when the model already listed date bullets.
                existing_date_lines = re.findall(r"-\s+[A-Za-z]+,\s+\d{2}\s+[A-Za-z]{3}\s+\d{4}", response_text)
                if len(existing_date_lines) < 2:
                    date_limit = int(CLINIC_POLICIES.get("booking_window_days", 7) or 7)
                    date_options_text = get_booking_dates.invoke({"limit": date_limit})
                    response_text = response_text.rstrip() + "\n\n" + date_options_text

            # Booking completed: clear in-progress flag.
            if "appointment confirmed" in response_text.lower():
                booking_context["booking_in_progress"] = False
            
            # 5. SAVE MEMORY
            user_memory["conversation"].append({
                "role": "assistant",
                "content": response_text
            })
            save_chat_memory(self.chat_memory)
            
            # 6. EXTRACT OPTIONS FROM RESPONSE
            response_options = self._extract_options(response_text)
            
            # 7. RETURN STRUCTURED RESPONSE
            return {
                "message": response_text,
                "options": response_options,
                "type": "buttons" if response_options else "text"
            }
        
        except Exception as e:
            return {
                "message": f"Error: {str(e)[:100]}",
                "options": [],
                "type": "text"
            }
    
    def _invoke_agent(self, messages: List) -> str:
        """Invoke the LangGraph agent with messages."""
        
        if not self.agent:
            return """I'm a medical appointment assistant. I can help you:

• Book new appointments
• View available doctors and time slots
• Reschedule or cancel appointments
• Check clinic information

How can I help you today?"""
        
        try:
            # Inject behavioral policy as an actual system message for every turn.
            agent_messages = [SystemMessage(content=self.system_prompt), *messages]

            # Invoke the ReAct agent (handles tool calling automatically)
            result = self.agent.invoke({
                "messages": agent_messages
            })
            
            # Extract response from agent output
            if isinstance(result, dict) and "messages" in result:
                # Get last message from agent
                last_message = result["messages"][-1]
                if hasattr(last_message, 'content'):
                    return last_message.content
                elif isinstance(last_message, dict) and 'content' in last_message:
                    return last_message['content']
            
            # Fallback
            return str(result) if result else "I'm processing your request. Please try again."
            
        except Exception as e:
            return f"I encountered an issue: {str(e)[:80]}. Please try a simpler request."
    
    def _extract_options(self, text: str) -> List[Dict[str, str]]:
        """Extract button options from response text."""
        options = []
        seen_labels = set()
        lines = text.split("\n")
        
        for line in lines:
            # Match patterns like "1. Doctor Name" or "- Doctor Name"
            match = re.match(r"^\s*(?:\*\*)?(?:\d+\.|\-)\s*(.+?)(?:\*\*)?(?:\s*\(.*?\))?$", line.strip())
            if match:
                label = match.group(1).strip().replace("**", "")
                normalized = label.lower()
                if (
                    label
                    and len(label) < 100
                    and normalized not in seen_labels
                    and not normalized.startswith(("address", "phone", "email", "hours"))
                ):
                    seen_labels.add(normalized)
                    options.append({
                        "id": f"opt_{len(options)}",
                        "label": label,
                        "status": "available"
                    })
        
        return options


# ============================================================================
# FASTAPI APP
# ============================================================================

app = None
agent = None

@asynccontextmanager
async def lifespan(app: FastAPI):
    """Initialize agent on startup, cleanup on shutdown."""
    global agent
    # Startup
    if MODEL_API_KEY:
        agent = LangChainMedicalAgent()
    print("✅ Medical AI Agent initialized")
    yield
    # Shutdown
    if agent:
        print("🛑 Agent shutdown")

app = FastAPI(lifespan=lifespan)


@app.post("/chat")
async def chat(request: Request):
    """Process chat message."""
    try:
        body = await request.json()
        phone = body.get("phone", "").strip()
        message = body.get("message", "").strip()
        
        if not phone or not message:
            return JSONResponse({"error": "Missing phone or message"}, status_code=400)
        
        if not agent:
            return JSONResponse({
                "message": "LLM not enabled (OPENAI_API_KEY not set). System is in fallback mode.",
                "options": [],
                "type": "text"
            })
        
        response = await agent.process_message(phone, message)
        return JSONResponse(response)
    
    except Exception as e:
        return JSONResponse({"error": str(e)}, status_code=500)


@app.get("/health")
async def health():
    """Health check endpoint."""
    return {
        "status": "healthy",
        "llm_enabled": bool(MODEL_API_KEY),
        "model": MODEL_NAME,
        "clinic": CLINIC_PROFILE["name"]
    }


@app.post("/clear")
async def clear_session(request: Request):
    """Clear user session."""
    try:
        body = await request.json()
        phone = body.get("phone", "").strip()
        
        if not phone:
            return JSONResponse({"error": "Missing phone"}, status_code=400)
        
        if phone in agent.chat_memory:
            del agent.chat_memory[phone]
            save_chat_memory(agent.chat_memory)
        
        return JSONResponse({"status": "Session cleared"})
    
    except Exception as e:
        return JSONResponse({"error": str(e)}, status_code=500)


# ============================================================================
# HTML UI
# ============================================================================

HTML_CONTENT = """
<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <title>🏥 Squad Clinic - Appointment Booking</title>
    <style>
        * {
            margin: 0;
            padding: 0;
            box-sizing: border-box;
        }
        
        body {
            font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
            background: #1b1c1e;
            min-height: 100vh;
            display: flex;
            align-items: center;
            justify-content: center;
            padding: 10px;
        }
        
        .container {
            width: 100%;
            max-width: 700px;
            height: 90vh;
            max-height: 700px;
            background: #f7f7f7;
            border-radius: 16px;
            # box-shadow: 0 20px 60px rgba(0,0,0,0.3);
            display: flex;
            flex-direction: column;
            overflow: hidden;
        }
        
        .header {
            background: #075E54;
            color: white;
            padding: 16px;
            flex-shrink: 0;
            border-radius: 16px 16px 0 0;
        }
        
        .header-title {
            font-size: 18px;
            font-weight: 600;
            margin-bottom: 4px;
        }
        
        .header-info {
            font-size: 12px;
            opacity: 0.9;
            display: flex;
            justify-content: space-between;
            align-items: center;
        }
        
        .header-phone {
            font-weight: 500;
        }
        
        .header-status {
            display: flex;
            align-items: center;
            gap: 6px;
        }
        
        .status-dot {
            width: 8px;
            height: 8px;
            background: #4CAF50;
            border-radius: 50%;
            animation: pulse 2s infinite;
        }
        
        @keyframes pulse {
            0%, 100% { opacity: 1; }
            50% { opacity: 0.5; }
        }
        
        .phone-setup {
            padding: 16px;
            border-bottom: 1px solid #f0f0f0;
            background: #fafafa;
            display: flex;
            gap: 8px;
            flex-shrink: 0;
        }
        
        .phone-input {
            flex: 1;
            padding: 10px 12px;
            border: 1px solid #ddd;
            border-radius: 6px;
            font-size: 14px;
            font-family: inherit;
        }
        
        .phone-input:focus {
            outline: none;
            border-color: #075E54;
            box-shadow: 0 0 4px rgba(7, 94, 84, 0.2);
        }
        
        .button-small {
            padding: 10px 16px;
            border: none;
            border-radius: 6px;
            cursor: pointer;
            font-size: 13px;
            font-weight: 600;
            transition: all 0.2s;
            flex-shrink: 0;
        }
        
        .btn-set {
            background: #075E54;
            color: white;
        }
        
        .btn-set:hover {
            background: #054a41;
        }
        
        .btn-clear {
            background: #e53935;
            color: white;
        }
        
        .btn-clear:hover {
            background: #c62828;
        }
        
        .chatbox {
            flex: 1;
            overflow-y: auto;
            padding: 16px;
            background: #f5f5f5;
            display: flex;
            flex-direction: column;
            gap: 12px;
        }
        
        .message-group {
            display: flex;
            flex-direction: column;
            gap: 8px;
        }
        
        .message {
            display: flex;
            animation: messageIn 0.3s ease;
        }
        
        @keyframes messageIn {
            from {
                opacity: 0;
                transform: translateY(8px);
            }
            to {
                opacity: 1;
                transform: translateY(0);
            }
        }
        
        .bot-message .content {
            max-width: 80%;
            background: white;
            color: #000;
            padding: 10px 14px;
            border-radius: 8px;
            line-height: 1.4;
            font-size: 14px;
            box-shadow: 0 1px 2px rgba(0,0,0,0.1);
            word-wrap: break-word;
        }
        
        .user-message {
            justify-content: flex-end;
        }
        
        .user-message .content {
            max-width: 80%;
            background: #DCF8C6;
            color: #000;
            padding: 10px 14px;
            border-radius: 8px;
            line-height: 1.4;
            font-size: 14px;
            word-wrap: break-word;
        }
        
        .options-group {
            display: flex;
            flex-direction: column;
            gap: 6px;
            margin-top: 4px;
            max-width: 80%;
        }
        
        .option-btn {
            background: #f0f0f0;
            color: #075E54;
            border: 1px solid #ddd;
            padding: 10px 14px;
            border-radius: 6px;
            cursor: pointer;
            font-size: 13px;
            font-weight: 500;
            transition: all 0.2s;
            text-align: left;
            word-wrap: break-word;
        }
        
        .option-btn:hover {
            background: #075E54;
            color: white;
            border-color: #075E54;
        }
        
        .option-btn:active {
            transform: scale(0.98);
        }
        
        .error-message {
            background: #ffebee;
            color: #c62828;
            padding: 10px 14px;
            border-radius: 6px;
            font-size: 13px;
            max-width: 80%;
            word-wrap: break-word;
        }
        
        .input-area {
            padding: 12px 16px;
            background: white;
            border-top: 1px solid #e0e0e0;
            flex-shrink: 0;
            display: flex;
            gap: 8px;
        }
        
        .message-input {
            flex: 1;
            padding: 10px 14px;
            border: 1px solid #ddd;
            border-radius: 6px;
            font-size: 14px;
            font-family: inherit;
            resize: none;
            max-height: 80px;
        }
        
        .message-input:focus {
            outline: none;
            border-color: #075E54;
            box-shadow: 0 0 4px rgba(7, 94, 84, 0.2);
        }
        
        .send-btn {
            padding: 10px 16px;
            background: #075E54;
            color: white;
            border: none;
            border-radius: 6px;
            cursor: pointer;
            font-weight: 600;
            font-size: 14px;
            transition: all 0.2s;
            flex-shrink: 0;
        }
        
        .send-btn:hover:not(:disabled) {
            background: #054a41;
        }
        
        .send-btn:disabled {
            opacity: 0.6;
            cursor: not-allowed;
        }
        
        /* Scrollbar styling */
        .chatbox::-webkit-scrollbar {
            width: 6px;
        }
        
        .chatbox::-webkit-scrollbar-track {
            background: transparent;
        }
        
        .chatbox::-webkit-scrollbar-thumb {
            background: #ccc;
            border-radius: 3px;
        }
        
        .chatbox::-webkit-scrollbar-thumb:hover {
            background: #999;
        }
    </style>
</head>
<body>
    <div class="container">
        <!-- Header -->
        <div class="header">
            <div class="header-title">🏥 Squad Clinic</div>
            <div class="header-info">
                <span class="header-phone" id="headerPhone">Not set</span>
                <span class="header-status">
                    <span class="status-dot"></span>
                    <span id="headerStatus">Online</span>
                </span>
            </div>
        </div>
        
        <!-- Phone Setup -->
        <div class="phone-setup">
            <input 
                type="tel" 
                id="phoneInput" 
                class="phone-input" 
                placeholder="Enter phone number"
            >
            <button class="button-small btn-set" onclick="setPhone()">Set</button>
            <button class="button-small btn-clear" onclick="clearChat()">Clear</button>
        </div>
        
        <!-- Chat Box -->
        <div class="chatbox" id="chatbox"></div>
        
        <!-- Input Area -->
        <div class="input-area">
            <input 
                type="text" 
                id="messageInput" 
                class="message-input" 
                placeholder="Type a message..."
            >
            <button class="send-btn" id="sendBtn" onclick="sendMessage()">Send</button>
        </div>
    </div>

    <script>
        const chatbox = document.getElementById('chatbox');
        const messageInput = document.getElementById('messageInput');
        const sendBtn = document.getElementById('sendBtn');
        const phoneInput = document.getElementById('phoneInput');
        const headerPhone = document.getElementById('headerPhone');
        const headerStatus = document.getElementById('headerStatus');
        
        let currentPhone = localStorage.getItem('clinic_phone') || '';
        let isPhoneSet = currentPhone !== '';
        
        // Load phone from storage
        if (isPhoneSet) {
            phoneInput.value = currentPhone;
            phoneInput.disabled = true;
            headerPhone.textContent = currentPhone;
            loadWelcomeMessages();
        }
        
        function setPhone() {
            const phone = phoneInput.value.trim();
            
            if (!phone) {
                alert('Please enter a phone number');
                return;
            }
            
            currentPhone = phone;
            isPhoneSet = true;
            localStorage.setItem('clinic_phone', phone);
            phoneInput.disabled = true;
            headerPhone.textContent = phone;
            chatbox.innerHTML = '';
            
            loadWelcomeMessages();
        }
        
        function loadWelcomeMessages() {
            setTimeout(() => {
                addBotMessage('Welcome to Squad Clinic! 👋');
            }, 200);
            setTimeout(() => {
                addBotMessage('How can I help you today?\\n\\n• Book an appointment\\n• Check availability\\n• View doctors\\n• Reschedule or cancel');
            }, 600);
        }
        
        function addBotMessage(text, options = []) {
            const div = document.createElement('div');
            div.className = 'message-group';
            
            const msgDiv = document.createElement('div');
            msgDiv.className = 'message bot-message';
            msgDiv.innerHTML = `<div class="content">${escapeHtml(text).replace(/\\n/g, '<br>')}</div>`;
            
            div.appendChild(msgDiv);
            
            // Add options if provided
            if (options && options.length > 0) {
                const optionsDiv = document.createElement('div');
                optionsDiv.className = 'options-group';
                
                options.forEach(opt => {
                    const btn = document.createElement('button');
                    btn.className = 'option-btn';
                    btn.textContent = opt.label || opt.text || opt.value || '';
                    btn.dataset.value = opt.value || btn.textContent;
                    btn.onclick = () => {
                        sendMessageWithText(btn.dataset.value, btn.textContent);
                    };
                    optionsDiv.appendChild(btn);
                });
                
                msgDiv.appendChild(optionsDiv);
            }
            
            chatbox.appendChild(div);
            chatbox.scrollTop = chatbox.scrollHeight;
        }
        
        function addUserMessage(text) {
            const div = document.createElement('div');
            div.className = 'message-group';
            
            const msgDiv = document.createElement('div');
            msgDiv.className = 'message user-message';
            msgDiv.innerHTML = `<div class="content">${escapeHtml(text)}</div>`;
            
            div.appendChild(msgDiv);
            chatbox.appendChild(div);
            chatbox.scrollTop = chatbox.scrollHeight;
        }
        
        function addErrorMessage(text) {
            const div = document.createElement('div');
            div.className = 'message-group';
            
            const msgDiv = document.createElement('div');
            msgDiv.className = 'error-message';
            msgDiv.textContent = '❌ ' + text;
            
            div.appendChild(msgDiv);
            chatbox.appendChild(div);
            chatbox.scrollTop = chatbox.scrollHeight;
        }
        
        function sendMessageWithText(value, displayText = null) {
            sendMessage(value, displayText || value);
        }
        
        async function sendMessage(messageOverride = null, displayOverride = null) {
            const text = (messageOverride !== null ? messageOverride : messageInput.value).trim();
            const displayText = (displayOverride !== null ? displayOverride : text).trim();
            
            if (!text) {
                alert('Please type a message');
                return;
            }
            
            if (!isPhoneSet) {
                alert('Please set your phone number first');
                return;
            }
            
            messageInput.value = '';
            addUserMessage(displayText);
            
            sendBtn.disabled = true;
            headerStatus.textContent = 'Sending...';
            
            try {
                console.log('[DEBUG] Sending message:', { phone: currentPhone, message: text });
                
                const response = await fetch('/chat', {
                    method: 'POST',
                    headers: {
                        'Content-Type': 'application/json'
                    },
                    body: JSON.stringify({
                        phone: currentPhone,
                        message: text
                    })
                });
                
                console.log('[DEBUG] Response status:', response.status);
                
                if (!response.ok) {
                    addErrorMessage(`Server error (${response.status})`);
                    console.error('[ERROR] Response not ok:', response.status);
                } else {
                    const data = await response.json();
                    console.log('[DEBUG] Response data:', data);
                    
                    if (data.error) {
                        addErrorMessage(data.error);
                    } else if (data.message) {
                        addBotMessage(data.message, data.options || []);
                    } else {
                        addErrorMessage('No response from server');
                    }
                }
            } catch (err) {
                addErrorMessage('Connection error: ' + err.message);
                console.error('[ERROR] Fetch error:', err);
            } finally {
                sendBtn.disabled = false;
                headerStatus.textContent = 'Online';
                messageInput.focus();
            }
        }
        
        async function clearChat() {
            if (!isPhoneSet) return;
            
            try {
                const response = await fetch('/clear', {
                    method: 'POST',
                    headers: {
                        'Content-Type': 'application/json'
                    },
                    body: JSON.stringify({
                        phone: currentPhone
                    })
                });
                
                if (response.ok) {
                    chatbox.innerHTML = '';
                    addBotMessage('Session cleared. How can I help?');
                } else {
                    addErrorMessage('Failed to clear session');
                }
            } catch (err) {
                addErrorMessage('Error clearing session: ' + err.message);
            }
        }
        
        function escapeHtml(text) {
            if (typeof text !== 'string') return '';
            const div = document.createElement('div');
            div.textContent = text;
            return div.innerHTML;
        }
        
        // Event listeners
        messageInput.addEventListener('keypress', (e) => {
            if (e.key === 'Enter' && !e.shiftKey) {
                e.preventDefault();
                sendMessage();
            }
        });
        
        // Load chat messages from previous session if available
        if (isPhoneSet) {
            messageInput.focus();
        }
    </script>
</body>
</html>
"""


@app.get("/", response_class=HTMLResponse)
async def root():
    """Serve the web UI."""
    return HTML_CONTENT


# ============================================================================
# SERVER STARTUP
# ============================================================================

def print_startup_info():
    """Print startup information."""
    print("\n" + "=" * 70)
    print("🏥 MEDICAL AI AGENT - LANGCHAIN EDITION")
    print("=" * 70)
    print(f"\n📋 Configuration:")
    print(f"  Clinic             : {CLINIC_PROFILE['name']}")
    print(f"  Model              : {MODEL_NAME}")
    print(f"  API Key            : {'✓ Set' if MODEL_API_KEY else '✗ Missing'}")
    print(f"  Tools Available    : 7 core appointment/clinic tools")
    print(f"  Agent Type         : LangChain AgentExecutor with tool calling")
    print(f"\n🚀 Starting server on http://localhost:{SERVER_PORT}")
    print("\n💡 To test:")
    print(f"  1. Open http://localhost:{SERVER_PORT}")
    print(f"  2. Set phone number (e.g., +254712345678)")
    print(f"  3. Start chatting naturally")
    print("\n" + "=" * 70 + "\n")


if __name__ == "__main__":
    print_startup_info()
    uvicorn.run(app, host="0.0.0.0", port=SERVER_PORT)
