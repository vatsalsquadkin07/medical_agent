# Medical AI Agent - LLM-First Architecture

## Overview

This is a **completely refactored** medical clinic chatbot that transforms from a **rule-based system** into a **fully LLM-driven agent** with tool calling, persistent memory, and natural language understanding.

### Key Transformation

**Old System** ❌
- Hardcoded conversation flows (if-else trees)
- Manual state management (`in_appointment_flow`, `in_cancel_flow`, etc.)
- Step-by-step decision logic
- Predefined responses ("Select a doctor", "Choose time", etc.)

**New System** ✅
- **LLM makes all decisions** using function calling
- **No hardcoded flows** – everything is natural
- **Tool-based operations** – LLM calls tools when needed
- **Memory system** – persistent conversation history per user
- **Safety-first** – emergency detection outside LLM

---

## Architecture Layers

### 1. **Tool Layer** (Backend Operations)

The LLM has access to 7 core tools:

```
get_doctors()
  → Returns list of all doctors with specialties and hours

get_available_slots(doctor_id, date)
  → Returns all appointment slots with status (available/booked/unavailable)

book_appointment(doctor_id, date, time, phone)
  → Books an appointment (validates capacity, returns confirmation)

cancel_appointment(appointment_id, phone)
  → Cancels an existing appointment

reschedule_appointment(appointment_id, doctor_id, date, time, phone)
  → Reschedules to new date/time (validates availability)

get_clinic_info()
  → Returns clinic hours, services, contact, policies

get_user_appointments(phone)
  → Returns all active appointments for a user
```

**Key Point**: All backend logic (capacity checks, slot validation, booking locks) remains intact. Tools execute these operations safely and atomically.

### 2. **LLM Layer** (Intelligence & Decision Making)

The LLM (GPT-4o-mini by default) receives:

```python
system_prompt = """
You are a friendly medical clinic assistant.

CORE RULES:
1. Use only the tools provided (never fake data)
2. ALWAYS get available slots BEFORE asking user to pick time
3. When showing options, format naturally as bullet points
4. For out-of-scope questions, politely redirect to clinic services
5. Be conversational and helpful

CLINIC FACTS:
[Clinic name, hours, services, doctors, policies]
"""

messages = [
    {"role": "system", "content": system_prompt},
    {"role": "user", "content": "I want to book"},
    # ... conversation history
]

# LLM responds with optionally calling tools
# If tools are called, results are provided and LLM responds again
```

**Tool Calling Loop** (up to 3 iterations):
1. LLM receives system prompt + conversation history + available tools
2. LLM decides what to do and what tools to call
3. Tools execute and return results
4. LLM sees results and generates final response
5. Response is sent to user

### 3. **Memory Layer** (Persistence)

**Per-User Memory** (stored in `chat_memory.json`):

```python
{
  "+254712345678": {
    "conversation": [
      {"role": "user", "content": "I want to book"},
      {"role": "assistant", "content": "Sure..."},
      ...
    ],
    "user_data": {
      "phone": "+254712345678",
      "preferences": {}  # Can store favorite doctor, time, etc.
    },
    "created_at": "2024-01-15T10:30:00",
    "last_interaction": "2024-01-15T10:35:00"
  }
}
```

- Conversation history is maintained across sessions
- User preferences can be extracted from conversation
- Emergency calls and successful bookings are recorded
- Memory is thread-safe (using locks)

### 4. **Safety Layer** (Emergency Detection)

**Outside the LLM** for immediate response:

```python
EMERGENCY_KEYWORDS = [
    "chest pain", "heart attack", "can't breathe", 
    "stroke", "severe bleeding", ...
]

URGENT_KEYWORDS = [
    "high fever", "severe vomiting", "broken bone", ...
]

# If message contains these, respond immediately with emergency info
# WITHOUT waiting for LLM
```

---

## User Interaction Flow

### Example: Booking an Appointment

```
User: "I want to book an appointment"
    ↓
[Emergency check: No keywords → continue]
    ↓
[Load user memory from chat_memory.json]
    ↓
[Call LLM with conversation history + system prompt + tools]
    ↓
LLM decides: "I should get available doctors"
    ↓
[Execute tool: get_doctors()]
    ↓
LLM sees doctor list, responds:
"I have 3 doctors available: Dr. Smith (General), Dr. Johnson (Cardiology), Dr. Lee (Pediatrics). Which would you prefer?"
    ↓
[Shows as buttons to user]
    ↓
User: "Dr. Smith"
    ↓
[Save to memory, call LLM again]
    ↓
LLM sees user chose Dr. Smith, decides: "Now I need to get slots for Dr. Smith"
    ↓
[Execute tool: get_available_slots("doc_1", "Monday, January 15")]
    ↓
LLM sees available slots, responds:
"Here are available times for Dr. Smith on Monday:
• 09:00 AM - Available
• 10:00 AM - Available
• 11:00 AM - Booked
• 02:00 PM - Doctor Unavailable"
    ↓
User: "10:00 AM"
    ↓
[Execute tool: book_appointment(...)]
    ↓
Success! LLM responds:
"Great! Your appointment is confirmed:
✓ Dr. Smith
✓ Monday, January 15, 2024
✓ 10:00 AM
Confirmation ID: APT-12345"
    ↓
[Save appointment + memory]
```

---

## Technical Details

### Request Flow (API)

```
POST /chat
├─ Request: { phone, message }
│
├─ Detect emergency (regex on keywords)
│  └─ If critical/urgent → return emergency response
│
├─ Load memory from chat_memory.json
│  └─ Retrieve conversation history
│
├─ Call LLM with tools
│  ├─ Send: system prompt + history + message + tool defs
│  ├─ LLM responds with optional tool_calls
│  ├─ Execute tools (with locking on bookings.json)
│  ├─ Send tool results back to LLM
│  └─ Get final text response
│
├─ Save memory (conversation + timestamp)
│
└─ Response: { message, options[], type, latency_ms }
```

### File Structure

```
├── local_test.py              # Main application
├── bookings.json              # All appointments (protected by lock)
├── chat_memory.json          # Per-user conversation + preferences
│
├── README.md                 # Setup instructions
└── ARCHITECTURE.md           # This file
```

### Database Schema

**bookings.json** (thread-safe with BOOKING_LOCK):
```json
[
  {
    "appointment_id": "APT-12345",
    "doctor_id": "doc_1",
    "date": "monday, january 15, 2024",
    "time": "10:00 am",
    "phone": "+254712345678",
    "status": "confirmed",  // or "locked" (temporary)
    "expires_at": "2024-01-15T10:02:00",  // lock expiration
    "created_at": "2024-01-15T10:00:00"
  }
]
```

**chat_memory.json** (thread-safe with MEMORY_LOCK):
```json
{
  "+254712345678": {
    "conversation": [
      {"role": "user", "content": "..."},
      {"role": "assistant", "content": "..."}
    ],
    "user_data": {
      "phone": "+254712345678",
      "preferences": {}
    },
    "created_at": "ISO-8601",
    "last_interaction": "ISO-8601"
  }
}
```

---

## Removed Code

What **NO LONGER EXISTS**:

```python
# ❌ GONE: Manual flow state
if message_lower in {"menu", "start"}:
    state["in_appointment_flow"] = False

# ❌ GONE: Step-by-step logic
if not appt_state.get("service_type"):
    # ... 300+ lines of flow logic

# ❌ GONE: Hardcoded responses
def response_buttons(text: str, options: List):
    return {"message": text, "options": options}

# ❌ GONE: Manual conversation trees
if any(w in message_lower for w in ["appointment", "book", "schedule"]):
    return await self._process_appointment_flow(...)
```

What **REMAINS** (unchanged):

```python
# ✅ KEPT: All booking logic
- Capacity validation
- Slot generation
- Lock/unlock appointments
- Doctor availability checks
- Date/time parsing

# ✅ KEPT: All backend operations
- Bookings file I/O
- Thread-safe access
- Expiration handling
- Normalization & validation
```

---

## Usage

### Running the System

```bash
# Install dependencies
pip install fastapi uvicorn httpx python-dotenv

# Set API key (optional, enables live LLM)
export OPENAI_API_KEY="sk-..."

# Run
python local_test.py

# Open browser
open http://localhost:8000
```

### Without OpenAI API Key

If `OPENAI_API_KEY` is not set, the system still works but returns:

```
"Live LLM not enabled. You can still:
- 'clinic info' for hours
- 'doctors' to see available doctors
- 'book appointment' (will use fallback logic)
- 'my appointments' to see bookings"
```

### With OpenAI API Key

Full LLM capabilities:
- Natural conversation
- Smart context awareness
- Tool calling
- Adaptive responses

---

## API Endpoints

### `POST /chat`

Send a message and get a response.

**Request**:
```json
{
  "phone": "+254712345678",
  "message": "I want to book an appointment"
}
```

**Response**:
```json
{
  "message": "Here are our available doctors...",
  "type": "buttons",
  "options": [
    {"id": "doc_1", "label": "Dr. Smith (General)", "status": "available"},
    {"id": "doc_2", "label": "Dr. Johnson (Cardiology)", "status": "available"}
  ],
  "latency_ms": 1234,
  "history_count": 3
}
```

### `POST /clear`

Clear user session and memory.

**Request**:
```json
{
  "phone": "+254712345678"
}
```

### `GET /health`

Check system status.

**Response**:
```json
{
  "status": "ok",
  "mode": "llm-driven-no-infra",
  "live_model_enabled": true,
  "model": "gpt-4o-mini",
  "sessions": 3
}
```

---

## Key Improvements Over Old System

| Aspect | Old System | New System |
|--------|-----------|-----------|
| **Decision Making** | Rules (if-else) | LLM (AI-driven) |
| **User Interaction** | Robotic steps | Natural conversation |
| **Memory** | Session only | Persistent + context-aware |
| **Tool Calls** | None | 7 core tools |
| **Responses** | Hardcoded | LLM-generated |
| **Emergency Handling** | In LLM | Fast-path outside LLM |
| **Scalability** | Limited by rules | LLM can handle new scenarios |
| **User Experience** | Linear flows | Adaptive & intelligent |

---

## Security & Safety

1. **Emergency Bypass**: Keyword detection happens BEFORE LLM – guaranteed fast response
2. **Data Validation**: All tool inputs are validated before execution
3. **Capacity Locks**: Atomic booking operations prevent overbooking
4. **Memory Isolation**: Each user has separate memory (by phone)
5. **Thread Safety**: All shared resources use locks (bookings, memory)
6. **Error Handling**: Graceful fallbacks if LLM fails

---

## Customization

### Add a New Tool

1. Implement in `ToolExecutor.get_function_name()`
2. Add to `get_tool_definitions()`
3. Register in `__init__`
4. LLM can now use it automatically

Example:
```python
def get_doctor_schedule(self, doctor_id: str, days: int = 7) -> ToolResult:
    """Get the full schedule for a doctor."""
    # Implementation
    return ToolResult(success=True, data={...})
```

### Customize System Prompt

Edit the `system_prompt` in `_call_llm_with_tools()`:

```python
system_prompt = f"""You are a...
[Customize behavior, tone, constraints]
"""
```

### Add User Preferences

Store in memory:

```python
user_memory["user_data"]["preferences"] = {
    "favorite_doctor": "doc_1",
    "preferred_time": "10:00 AM",
    "specialization": "General Practice"
}

# LLM can use these in decisions
```

---

## Limitations & Future Work

### Current Limitations

- Single-turn tool calling (3 iterations max per message)
- Manual option extraction from LLM response
- No integration with real patient/EMR databases
- No appointment reminders or notifications

### Future Enhancements

1. **Multi-turn Conversations**: Let LLM drive longer interactions
2. **Context Learning**: Extract and use patient preferences
3. **Database Integration**: Real patient records, medical history
4. **Advanced Scheduling**: Suggest best available slots proactively
5. **Notifications**: SMS/email confirmations and reminders
6. **Analytics**: Track booking patterns, cancellations, no-shows
7. **Multi-language**: Support multiple languages via LLM
8. **Integration**: Connect to clinic management systems

---

## Testing the System

### Manual Testing Scenarios

```
1. Emergency Test
   Input: "I have severe chest pain"
   Expected: Immediate emergency response (no LLM call)

2. Booking Test
   Input: "Book appointment"
   → LLM gets doctors
   → User selects doctor
   → LLM gets slots
   → User selects time
   → LLM books appointment

3. Reschedule Test
   Input: "Reschedule my appointment"
   → LLM fetches user appointments
   → LLM handles rescheduling flow

4. Out-of-Scope Test
   Input: "Tell me a joke"
   Expected: Polite redirect to clinic services
```

### Load Testing

```bash
# Simple load test (requires Python)
for i in {1..10}; do
  curl -X POST http://localhost:8000/chat \
    -H "Content-Type: application/json" \
    -d "{\"phone\": \"+254$i\", \"message\": \"Book appointment\"}"
done
```

---

## Troubleshooting

### "Live LLM not enabled"
- Set `OPENAI_API_KEY` environment variable
- Verify in `/health` endpoint (check `live_model_enabled`)

### "Too many tool calls"
- LLM might be looping. Check max_iterations (set to 3)
- Simplify system prompt if LLM is overthinking

### "Appointment not found"
- User session was cleared (`POST /clear`)
- Memory file was deleted
- Appointment expired (locked for >2 minutes)

### "Doctor fully booked"
- All daily slots filled (check `daily_capacity`)
- All time slots booked (check `capacity_per_slot`)
- Try different date or doctor

---

## Conclusion

This refactored system demonstrates a **modern approach to conversational AI**:

✅ **Natural**: LLM handles all conversation, no hardcoded flows  
✅ **Intelligent**: Tool calling enables real operations with context  
✅ **Safe**: Emergency detection outside LLM ensures safety  
✅ **Scalable**: New tools and scenarios don't require code changes  
✅ **Maintainable**: Clean separation between AI and backend logic  
✅ **Production-Ready**: Error handling, validation, thread safety

The system is ready for integration with WhatsApp, SMS, or any other messaging platform.
