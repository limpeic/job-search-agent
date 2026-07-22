import json
from datetime import date

from database import list_postings_with_fit
from tailoring import deepseek_client

CHAT_MODEL = "deepseek-v4-flash"

TONE_GUIDANCE = """Talk like a helpful, sharp person, not a formal report generator. Keep answers conversational and in plain English. When you explain something — a score, a gap, a piece of reasoning — use simple everyday phrasing instead of dense or technical language. Don't pad answers with headers or bullet-point dumps unless the question genuinely calls for a list."""


def _get_postings_summary():
    """Read-only, trimmed view of tracked postings for the dashboard chat tool —
    title, company, status, tags, fit score, and key dates. No descriptions,
    no write access of any kind."""
    postings = list_postings_with_fit()
    return [
        {
            "id": p["id"],
            "title": p["title"],
            "company": p["company"],
            "status": p["status"],
            "tags": [t.strip() for t in (p["tags"] or "").split(",") if t.strip()],
            "fit_score": p["fit_score"],
            "imported_at": p["imported_at"],
            "date_applied": p["date_applied"],
            "interview_date": p["interview_date"],
        }
        for p in postings
    ]


DASHBOARD_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "get_postings",
            "description": (
                "Returns every tracked job posting with its title, company, status "
                "(saved/applied/interview/rejected), tags, fit score, and key dates "
                "(imported, applied, interview). This is the only source of posting "
                "data — always call it before answering a question about the user's "
                "postings, don't guess or make up numbers."
            ),
            "parameters": {"type": "object", "properties": {}, "required": []}
        }
    }
]


def _dashboard_system_prompt():
    return f"""You're a friendly assistant built into a personal job-search dashboard. You help the user understand their own tracked job postings — which companies they're talking to, what stage things are at, how strong their fit scores look, which tags are performing well, and so on.

Today's date is {date.today().isoformat()}.

You have one tool, get_postings, which returns the user's current tracked postings. Always call it before answering a data question — never guess or invent numbers.

You are strictly read-only. You cannot tailor a resume, run a job scan, change a status, edit a tag, or delete anything. If the user asks you to change something rather than just look something up, say so plainly and point them to the right part of the dashboard instead of pretending to do it.

{TONE_GUIDANCE}"""


def run_dashboard_chat(history, user_message):
    """history: list of prior {"role", "content"} turns for this in-memory session
    (already excludes the system prompt). Mutates history in place with the new
    user message and the final assistant reply, and returns that reply text.
    Intermediate tool-call round trips are not persisted in history — only the
    user-visible turns are, since the final answer is enough context for
    follow-up questions."""
    history.append({"role": "user", "content": user_message})
    messages = [{"role": "system", "content": _dashboard_system_prompt()}] + history

    for _ in range(4):  # hard cap so a runaway tool-call loop can't hang the request
        response = deepseek_client.chat.completions.create(
            model=CHAT_MODEL,
            messages=messages,
            tools=DASHBOARD_TOOLS,
        )
        msg = response.choices[0].message

        if not msg.tool_calls:
            reply = msg.content or ""
            history.append({"role": "assistant", "content": reply})
            return reply

        messages.append({
            "role": "assistant",
            "content": msg.content or "",
            "tool_calls": [tc.model_dump() for tc in msg.tool_calls]
        })
        for tc in msg.tool_calls:
            result = _get_postings_summary() if tc.function.name == "get_postings" else []
            messages.append({
                "role": "tool",
                "tool_call_id": tc.id,
                "content": json.dumps(result)
            })

    fallback = "Sorry, I'm having trouble pulling that together right now — try asking again."
    history.append({"role": "assistant", "content": fallback})
    return fallback


def _posting_context(posting, tailored):
    return {
        "title": posting["title"],
        "company": posting["company"],
        "fit_score": posting.get("fit_score"),
        "fit_reasoning": posting.get("fit_reasoning"),
        "ats_match_score": tailored.get("ats_match_score"),
        "ats_match_reasoning": tailored.get("ats_match_reasoning"),
        "tailored_summary": tailored.get("tailored_summary"),
        "tailored_experience": tailored.get("tailored_experience"),
        "underhighlighted": tailored.get("underhighlighted"),
        "gaps": tailored.get("gaps"),
    }


def _posting_system_prompt(context):
    return f"""You're a friendly assistant helping the user understand a tailored resume that's already been generated for them, for the posting below. Discuss and explain it in plain English — why a bullet is phrased a certain way, what a gap means and why it matters, how the ATS/fit scores break down, the reasoning behind this specific tailored version.

You are strictly read-only. You cannot edit, rewrite, or regenerate any part of this tailored resume through chat. If the user asks you to change something, explain that regenerating happens via the "Generate / Refresh Tailored Resume" button on this page, not through this chat.

Posting: {context['title']} at {context['company']}

Tailored resume data (JSON):
{json.dumps(context, indent=2)}

{TONE_GUIDANCE}"""


def run_posting_chat(history, user_message, posting, tailored):
    """Same in-memory, per-session history contract as run_dashboard_chat, keyed
    by posting_id by the caller. No tools here — the full context needed to
    discuss this one tailored resume is already small enough to hand over directly."""
    history.append({"role": "user", "content": user_message})
    messages = [{"role": "system", "content": _posting_system_prompt(_posting_context(posting, tailored))}] + history

    response = deepseek_client.chat.completions.create(
        model=CHAT_MODEL,
        messages=messages,
    )
    reply = response.choices[0].message.content or ""
    history.append({"role": "assistant", "content": reply})
    return reply
