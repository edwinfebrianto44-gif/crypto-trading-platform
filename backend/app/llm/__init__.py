"""Gemini adapter (milestones M9 and M11): budgeted JSON calls for news labels and the opt-in text parser.

Rules (SPEC §B.8, AGENT_DESIGN §11): an explicit model id, temperature 0, a JSON ``responseSchema``, at most
``GEMINI_DAILY_BUDGET`` requests per UTC day and ``GEMINI_PER_MINUTE`` per minute, and only public news text
or the user's own message leaves the process. Every answer is validated; without a valid answer the rules
decide.
"""
