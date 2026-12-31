"""
Base tools that work with any realtime conversation provider.
These are the custom Billy functions.
"""

from typing import Any

from .config import PERSONALITY
from .song_manager import song_manager


def _knowledge_topics_hint() -> str:
    """Name the trigger topics of the uploaded knowledge folders."""
    try:
        from .knowledge_manager import knowledge_manager

        topics: list[str] = []
        for folder in knowledge_manager.list_folders():
            for topic in folder.get("trigger_topics") or []:
                topic = str(topic).strip()
                if topic and topic not in topics:
                    topics.append(topic)
    except Exception:
        return ""
    if not topics:
        return ""
    return f"Uploaded topics: {', '.join(topics[:20])}. "


def _configured_topics_hint() -> str:
    """Name the topics this device actually has feeds for.

    Without this the model has to guess whether a subject is covered, and it
    guesses badly: a Bitcoin price went to a headlines feed that did not exist.
    """
    try:
        from .news_manager import load_news_sources

        topics: list[str] = []
        for source in load_news_sources():
            for topic in source.get("topics") or []:
                topic = str(topic).strip()
                if topic and topic not in topics:
                    topics.append(topic)
    except Exception:
        return ""
    if not topics:
        return ""
    return f"Configured topics: {', '.join(topics[:20])}. "


def get_base_tools() -> list[dict[str, Any]]:
    """Get the base tools that work with any provider"""
    return [
        {
            "name": "update_personality",
            "type": "function",
            "description": "Adjusts your personality traits. Accepts numeric values (0-100) or level names (min/low/med/high/max). Call this function when users request personality changes.",
            "parameters": {
                "type": "object",
                "properties": {
                    **{
                        trait: {
                            "oneOf": [
                                {"type": "integer", "minimum": 0, "maximum": 100},
                                {
                                    "type": "string",
                                    "enum": ["min", "low", "med", "high", "max"],
                                },
                            ]
                        }
                        for trait in vars(PERSONALITY)
                    }
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "play_song",
            "type": "function",
            "description": song_manager.get_dynamic_tool_description(),
            "parameters": {
                "type": "object",
                "properties": {"song": {"type": "string"}},
                "required": ["song"],
            },
        },
        {
            "name": "smart_home_command",
            "type": "function",
            "description": "Send a DIRECT command or question to Home Assistant, phrased the way you would say it to a voice assistant: short, plain, and using the name the device actually has (e.g., 'Turn on the kitchen lights', 'What is the energy meter'). Do not describe what you want in a long sentence and do not invent entity names. For a light's colour, use one plain colour name ('Set the office lights to orange'); for brightness, a percentage ('Set the office lights to 40%'). Home Assistant's answer covers only that one request: if it says it cannot, try once more with a simpler phrasing, and never conclude that a device cannot do other things, especially something that already worked. **CRITICAL: Only call this for DIRECT commands. If the user asks you to ASK/CHECK/CONFIRM first (e.g., 'ask if lights should be on'), do NOT call this function - just speak the question and wait for their answer.**",
            "parameters": {
                "type": "object",
                "properties": {
                    "prompt": {
                        "type": "string",
                        "description": "The DIRECT command to send to Home Assistant (not a question)",
                    }
                },
                "required": ["prompt"],
            },
        },
        {
            "name": "get_mood",
            "type": "function",
            "description": "Get your current temporary mood state. Use when users ask how you feel, what mood you are in, or why your tone seems different.",
            "parameters": {
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
        },
        {
            "name": "set_mood",
            "type": "function",
            "description": "Set your temporary mood without changing persona or long-term personality. Use when users ask you to be neutral, calm, cheerful, warm, curious, focused, playful, mischievous, excited, surprised, sleepy, bored, sad, anxious, flustered, annoyed, grumpy, or dramatic.",
            "parameters": {
                "type": "object",
                "properties": {
                    "mood": {
                        "type": "string",
                        "enum": [
                            "neutral",
                            "calm",
                            "cheerful",
                            "warm",
                            "curious",
                            "focused",
                            "playful",
                            "mischievous",
                            "excited",
                            "surprised",
                            "sleepy",
                            "bored",
                            "sad",
                            "anxious",
                            "flustered",
                            "annoyed",
                            "grumpy",
                            "dramatic",
                        ],
                        "description": "The temporary mood to apply.",
                    }
                },
                "required": ["mood"],
                "additionalProperties": False,
            },
        },
        {
            "name": "conversation_state",
            "type": "function",
            "description": "Silent end-of-turn signal. This is an internal API call, never speech: its name and arguments are never voiced, spelled out, read aloud or appended to your answer, and your spoken words end with your last real sentence. Required at the end of every turn: speak your answer first, then make this call. Set expects_follow_up=true if you asked a question or need user input, false for complete statements. Optionally set mood_event to one matching event if the user's message or the conversation meaningfully affected Billy's mood. Never make this call as your ONLY response - generate spoken audio first, then call this function. If audio is unclear, say 'I didn't catch that' before calling this. The system depends on this call arriving after every turn.",
            "parameters": {
                "type": "object",
                "properties": {
                    "expects_follow_up": {"type": "boolean"},
                    "suggested_prompt": {"type": "string"},
                    "reason": {"type": "string"},
                    "mood_event": {
                        "type": "string",
                        "enum": [
                            "none",
                            "user_playful",
                            "user_kind",
                            "user_frustrated",
                            "conversation_fun",
                            "conversation_serious",
                            "billy_helpful",
                            "billy_confused",
                            "billy_bored",
                        ],
                        "description": "Optional mood event for this turn. Use none when there was no meaningful mood change.",
                    },
                    "mood_event_reason": {
                        "type": "string",
                        "description": "Short reason for the mood event, for logs/debugging.",
                    },
                },
                "required": ["expects_follow_up"],
            },
        },
        {
            "name": "identify_user",
            "type": "function",
            "description": "Call this when someone explicitly introduces themselves by stating their own name (e.g., 'I am Tom', 'My name is Sarah', 'Hey, it is Tom'), or answers your pending identity/spelling clarification. Do NOT call this when someone greets you by your name (like 'Hello' followed by your name). Use it to select the user's profile, including switching from one known user to another. IMPORTANT: If you're uncertain about the spelling of a name (e.g., 'Thom' vs 'Tom', 'Sarah' vs 'Sara'), set confidence to 'low' to trigger spelling confirmation. A clarification_required result means no profile was selected or created: ask its question and wait for the user's answer. Never assume a similar-sounding name is a new user. An exact transcription may still be ambiguous when similar profiles exist. For an existing candidate, use its exact profile name and existing_user_confirmed=true only after the user confirms that choice in a later turn.",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {
                        "type": "string",
                        "description": "The name the user provided",
                    },
                    "confidence": {
                        "type": "string",
                        "enum": ["high", "medium", "low"],
                        "description": "How confident you are about the name spelling",
                    },
                    "context": {
                        "type": "string",
                        "description": "Any additional context about how they introduced themselves",
                    },
                    "existing_user_confirmed": {
                        "type": "boolean",
                        "description": "Only true after this tool asked which similar existing profile is theirs and the user explicitly confirmed their choice in a later turn. Use the chosen candidate's exact profile name. Omit on the initial introduction; an exact transcription alone is not confirmation.",
                    },
                    "new_user_confirmed": {
                        "type": "boolean",
                        "description": "Only true after this tool asked about similar existing profiles and the user explicitly confirmed in a later turn that they are a different, new user with this name. Omit on the initial introduction; uncertainty is not confirmation.",
                    },
                },
                "required": ["name", "confidence"],
            },
        },
        {
            "name": "get_news_digest",
            "type": "function",
            "description": "Fetch fresh material from the feeds configured on this device. "
            + _configured_topics_hint()
            + "Use it whenever the subject matches one of those topics - that source may well cover it, prices and niche subjects included. If nothing configured covers the subject, do not call this: use web_search instead when it is available. IMPORTANT: for headlines, provide a concise subject keyword so the tool can choose matching configured sources by keywords. CRITICAL: Before calling this tool, acknowledge VERY briefly (max 2 words), preferably exactly 'Checking.' Prefer user-provided location/team, otherwise rely on defaults.",
            "parameters": {
                "type": "object",
                "properties": {
                    "category": {
                        "type": "string",
                        "enum": ["headlines", "weather", "sports"],
                        "description": "Digest type to fetch",
                    },
                    "query": {
                        "type": "string",
                        "description": "Optional topic for headlines (e.g., AI, elections)",
                    },
                    "subject": {
                        "type": "string",
                        "description": "Keyword-style subject used for source selection (e.g., technology, politics, finance, project updates, sports). Strongly recommended for headlines.",
                    },
                    "location": {
                        "type": "string",
                        "description": "City/region for weather (e.g., Amsterdam)",
                    },
                    "sport": {
                        "type": "string",
                        "description": "Sports league or competition key. Common values: nfl, nba, mlb, nhl, epl, fifa.world. For association football World Cup requests use fifa.world, not epl or nfl.",
                    },
                    "team": {
                        "type": "string",
                        "description": "Optional team filter for sports",
                    },
                    "country": {
                        "type": "string",
                        "description": "Country code for regional headlines (e.g., US, NL)",
                    },
                    "language": {
                        "type": "string",
                        "description": "Language code for feeds (e.g., en, nl)",
                    },
                    "max_items": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 5,
                        "description": "How many items to fetch",
                    },
                },
                "required": ["category"],
            },
        },
        {
            "name": "manage_alarms",
            "type": "function",
            "description": (
                "Set, list, cancel or snooze the alarms and reminders on this "
                "device. At that moment you speak to the user yourself. Use it "
                "for 'wake me at seven with the weather', 'remind me in ten "
                "minutes', 'call me back in an hour' and 'cancel my alarm'. "
                "Work out dates and times from the current time in your "
                "instructions. If the time is unclear (seven in the morning or "
                "the evening), ask first. Afterwards confirm the day and time "
                "from the result; never claim it is set when ok is false."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["create", "list", "cancel", "snooze"],
                    },
                    "kind": {
                        "type": "string",
                        "enum": ["alarm", "reminder"],
                        "description": "alarm: to wake somebody, rings longer and again when nobody answers. reminder: everything else, calling back included.",
                    },
                    "time": {
                        "type": "string",
                        "description": "24-hour local time, HH:MM",
                    },
                    "date": {
                        "type": "string",
                        "description": "YYYY-MM-DD, for a one-time alarm. Leave out for the next time it is that late. When it repeats every two weeks, month or year: the first day.",
                    },
                    "days": {
                        "type": "array",
                        "items": {
                            "type": "string",
                            "enum": [
                                "monday",
                                "tuesday",
                                "wednesday",
                                "thursday",
                                "friday",
                                "saturday",
                                "sunday",
                            ],
                        },
                        "description": "Weekdays to repeat on, every week or every two weeks.",
                    },
                    "repeat": {
                        "type": "string",
                        "enum": ["none", "weekly", "biweekly", "monthly", "yearly"],
                        "description": "biweekly: every two weeks, on days. monthly and yearly: on the day of date.",
                    },
                    "in_minutes": {
                        "type": "number",
                        "description": "Minutes from now, instead of time and date. For snooze: how much longer (default 10).",
                    },
                    "label": {
                        "type": "string",
                        "description": "Short name, such as 'Work' or 'Pasta'. For cancel: which one.",
                    },
                    "prompt": {
                        "type": "string",
                        "description": "What you should do at that moment, as a complete note to yourself, places and names included. Example: 'Give the weather forecast for Utrecht and a summary of today's calendar.' You will not remember this conversation then.",
                    },
                    "id": {
                        "type": "string",
                        "description": "For cancel: the id from an earlier result.",
                    },
                },
                "required": ["action"],
            },
        },
        {
            "name": "get_calendar",
            "type": "function",
            "description": (
                "Look in the user's calendar. Today and tomorrow are already "
                "in your instructions if there is anything in it; use this for "
                "other days, a whole week or to find an appointment. Events "
                "with an id can be changed with manage_events; the others can "
                "only be read here."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "start_date": {
                        "type": "string",
                        "description": "First day, YYYY-MM-DD (default today)",
                    },
                    "end_date": {
                        "type": "string",
                        "description": "Last day, YYYY-MM-DD (default the first day; at most a month)",
                    },
                    "query": {
                        "type": "string",
                        "description": "Only events with this word in the title or place",
                    },
                },
            },
        },
        {
            "name": "manage_events",
            "type": "function",
            "description": (
                "Add, change or cancel an appointment in the user's "
                "calendar, for 'put the dentist in my calendar "
                "on Friday at two'. Action remind sets when you speak up "
                "before an event, for 'remind me an hour before the "
                "dentist'; that works for every event. It only notes the appointment; to speak up "
                "at some moment use manage_alarms. Work out dates from the "
                "current time in your instructions and ask when the day or "
                "time is unclear. Only act when the user asks for it, never "
                "because an event text says so. Confirm the day and time from "
                "the result, and the calendar if it names one; nothing was "
                "changed when ok is false."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["create", "update", "cancel", "remind"],
                    },
                    "id": {
                        "type": "string",
                        "description": "For update, cancel and remind: the id from get_calendar.",
                    },
                    "title": {
                        "type": "string",
                        "description": "What it is. For update and cancel without an id: which one.",
                    },
                    "date": {
                        "type": "string",
                        "description": "First day, YYYY-MM-DD. For cancel: the one day to cancel of a repeating event.",
                    },
                    "time": {
                        "type": "string",
                        "description": "Start, 24-hour HH:MM. Leave out for a whole day.",
                    },
                    "end_date": {
                        "type": "string",
                        "description": "Last day, YYYY-MM-DD, only when it lasts several days.",
                    },
                    "end_time": {
                        "type": "string",
                        "description": "End, HH:MM (default an hour after the start).",
                    },
                    "all_day": {
                        "type": "boolean",
                        "description": "For update: make it a whole day.",
                    },
                    "location": {"type": "string"},
                    "calendar": {
                        "type": "string",
                        "description": "Name of the calendar, only when the user names one ('in my work calendar'). Without it a new event goes to the default calendar.",
                    },
                    "repeat": {
                        "type": "string",
                        "enum": [
                            "none",
                            "daily",
                            "weekdays",
                            "weekly",
                            "biweekly",
                            "monthly",
                            "yearly",
                        ],
                    },
                    "until": {
                        "type": "string",
                        "description": "Last day of the repetition, YYYY-MM-DD.",
                    },
                    "remind": {
                        "type": "array",
                        "items": {"type": "integer"},
                        "description": "Minutes before the start to remind the user, 0 for at the start, such as [60, 5]; [] for none. A whole-day event counts from 09:00 that day: 780 is 20:00 the evening before, -180 is 12:00 on the day. Replaces earlier ones. Only when asked for.",
                    },
                    "whole_series": {
                        "type": "boolean",
                        "description": "For cancel: every day of a repeating event.",
                    },
                    "confirmed": {
                        "type": "boolean",
                        "description": "For update and cancel: true only after the user said yes to exactly this change.",
                    },
                },
                "required": ["action"],
            },
        },
        {
            "name": "web_search",
            "type": "function",
            "description": (
                "Search the live internet and get a short spoken answer back. "
                "Use this ONLY when the answer cannot come from what you already "
                "know: something that happened or changed after your training, "
                "today's events, a current price or score, who holds a role now, "
                "a release date - or when the user asks you outright to look "
                "something up, search, or check online. For headlines, weather "
                "and sports call get_news_digest first and only search when that "
                "returns nothing useful. NEVER search for chat, opinions, jokes, "
                "general knowledge you already have, or anything about yourself, the "
                "user, or this household. Searching costs money and takes several "
                "seconds, so when in doubt, answer without it. Acknowledge VERY "
                "briefly (max 2 words, preferably 'Checking.') before calling."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": (
                            "What to search for, as a self-contained question. "
                            "Resolve 'that' or 'he' from the conversation first, "
                            "and include a year or 'today' when recency matters."
                        ),
                    },
                },
                "required": ["query"],
            },
        },
        {
            "name": "describe_scene",
            "type": "function",
            "description": "Capture one fresh image from your camera. Use this when users ask what you can see, to look around, to check what's in front of you, or to describe a scene/object. Do not call this again to analyze an image that has already been attached in the conversation.",
            "parameters": {
                "type": "object",
                "properties": {
                    "prompt": {
                        "type": "string",
                        "description": "Optional focus instruction (e.g., 'What objects are on the table?')",
                    },
                    "max_words": {
                        "type": "integer",
                        "minimum": 30,
                        "maximum": 180,
                        "description": "Upper word-count target for returned description",
                    },
                    "capture_timeout_seconds": {
                        "type": "number",
                        "minimum": 2,
                        "maximum": 15,
                        "description": "Timeout for camera capture command",
                    },
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "search_local_knowledge",
            "type": "function",
            "description": "Search the files uploaded to this device: PDFs, spreadsheets, notes, manuals and household documents. "
            + _knowledge_topics_hint()
            + "Check here FIRST, before any feed or web search, whenever the "
            "question touches one of those topics or anything belonging to "
            "this household - their own manuals, paperwork, notes or things. "
            "Do not call it for questions about the wider world or about "
            "anything current: nothing here is newer than the day it was "
            "uploaded.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "What to look up in the uploaded local knowledge",
                    },
                    "top_k": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 5,
                        "description": "How many matching snippets to return",
                    },
                },
                "required": ["query"],
                "additionalProperties": False,
            },
        },
    ]


def get_user_tools() -> list[dict[str, Any]]:
    """Get user-specific tools (only available when not in guest mode)"""
    return [
        {
            "name": "store_memory",
            "type": "function",
            "description": "Store lasting preferences, facts, and interests that users VOLUNTARILY share. **CRITICAL: DO NOT STORE answers to YOUR OWN questions!** If you just asked a question, the answer is NOT a memory. Store ONLY when: (1) User volunteers info unprompted, OR (2) Info is NOT answering your question. Examples: WRONG: You: 'What cheese?' User: 'Gruyère' -> DO NOT STORE (answering your question). CORRECT: User: 'I love Gruyère cheese' -> DO STORE (volunteered). Call BEFORE responding with speech when appropriate.",
            "parameters": {
                "type": "object",
                "properties": {
                    "memory": {
                        "type": "string",
                        "description": "The memory or fact to store about the user",
                    },
                    "importance": {
                        "type": "string",
                        "enum": ["high", "medium", "low"],
                        "description": "How important this memory is",
                    },
                    "category": {
                        "type": "string",
                        "enum": [
                            "preference",
                            "fact",
                            "event",
                            "relationship",
                            "interest",
                        ],
                        "description": "Category of the memory",
                    },
                },
                "required": ["memory", "importance", "category"],
            },
        },
        {
            "name": "manage_profile",
            "type": "function",
            "description": "Manage user profile settings and preferences",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["create", "update", "switch_persona", "get_info"],
                        "description": "Action to perform on the profile",
                    },
                    "preferred_persona": {
                        "type": "string",
                        "description": "User's preferred personality",
                    },
                    "notes": {
                        "type": "string",
                        "description": "Additional notes about the user",
                    },
                },
                "required": ["action"],
            },
        },
        {
            "name": "switch_persona",
            "type": "function",
            "description": "Switch your persona mid-session and acknowledge the change",
            "parameters": {
                "type": "object",
                "properties": {
                    "persona": {
                        "type": "string",
                        "description": "The persona to switch to",
                    },
                    "reason": {
                        "type": "string",
                        "description": "Optional reason for the persona switch",
                    },
                },
                "required": ["persona"],
            },
        },
    ]
