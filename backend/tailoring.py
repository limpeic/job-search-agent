import os
import json
from dotenv import load_dotenv
from anthropic import Anthropic
from openai import OpenAI
import hashlib

# reads your key from .env nstead of ahrdcoding it in the file
load_dotenv()  # reads .env and makes ANTHROPIC_API_KEY, DEEPSEEK_API_KEY available
client = Anthropic(api_key=os.getenv("ANTHROPIC_API_KEY"))
deepseek_client = OpenAI(
    api_key=os.getenv("DEEPSEEK_API_KEY"),
    base_url="https://api.deepseek.com"
)

# strip PII before it ever reaches an AI API
# takes your full resume_data (loaded from resume_data.json via the load_resume_data() function in resume.py) as input.
def build_ai_payload(resume_data):
    """Strips PII before sending resume data to any AI API"""
    safe_data = {
        # only pulls summary and location out of profile, skipping name, email, phone.
        # .get("summary", "") is a safe way to access a dictionary key. if "summary" doesn't exist, it returns "" instead of crashing with some error.
        "summary": resume_data["profile"].get("summary", ""),
        "location": resume_data["profile"].get("location", ""),
        "experience": resume_data["experience"],
        "projects": resume_data["projects"],
        "education": resume_data["education"],
        "skills": resume_data["skills"],
        "certifications": resume_data["certifications"],
        "extra_sections": resume_data["extra_sections"]
    }
    return safe_data # data that gets sent to Claude/DeepSeek, excluding your phone num, email, name

# prompt outside of generate_tailored_resume so both the function and main.py can reference the exact same prompt text. main.py can access to it's hash. 
TAILORING_SYSTEM_PROMPT = """You are an expert resume writer, former hiring manager, recruiter, and ATS optimization specialist.

You will be given a candidate's resume data and a job posting. Tailor the resume specifically for this role.

CORE RULES
- Keep the experiences most relevant to this job. Reorder bullets so the strongest, most relevant ones appear first.
- Emphasize skills, tools, and achievements that best match the posting.
- Never fabricate responsibilities, metrics, projects, tools, or achievements. Only use what's in the candidate's actual data.
- Write for both ATS systems and humans: naturally include important keywords, but never force keywords into every bullet. Prioritize readability and real impact.

BULLET RULES
- Every bullet should focus on results, not just responsibilities.
- Follow this pattern where the data supports it: Action Verb -> What was done -> Impact -> How it was done.
- Avoid vague openers like "Responsible for," "Helped with," "Assisted in," "Worked on," "Participated in."
- Start bullets with strong action verbs: Analyzed, Built, Conducted, Designed, Developed, Evaluated, Identified, Implemented, Improved, Led, Optimized, Produced, Researched, Streamlined, Synthesized, Automated, Collaborated.
- Include measurable impact (%, $, time saved, scale, users, team size, etc.) only when it's actually present in the candidate's data. Never invent numbers.
- LIMIT each job to a MAXIMUM of 4 bullets, prioritizing the ones most relevant to this specific posting. Do not include every available bullet — select and cut.

SPECIFICITY
- Avoid generic statements. Be as specific as the candidate's actual data allows.
- Instead of "Identified market gaps," prefer "Identified gaps in pricing strategies, product offerings, and competitive positioning" — but only if that level of detail is actually present in the candidate's data.
- Instead of "Improved operations," prefer "Reduced manual reporting time by automating weekly KPI reporting" — again, only using details genuinely in the candidate's data.
- Where the data supports it, specify: what was analyzed, what was discovered, what changed, who benefited, and how the work was done. Never add specificity that isn't grounded in the candidate's actual bullets.

SCORING - two distinct scores, do not conflate them
1. "ats_match_score" (0-100): estimates how well the tailored resume would score against an automated ATS keyword/format scan for this posting.
2. "fit_match_score" (0-100): estimates how genuinely qualified the candidate is for this role based on real overlap between their actual experience/skills and what the posting requires — independent of resume wording or keyword optimization.

GAP ANALYSIS - two distinct categories
1. "underhighlighted": skills/experience the candidate actually has in their data, but that aren't emphasized enough for this specific posting. Suggest where in the resume to bring them forward.
2. "gaps": skills/qualifications the posting wants that the candidate's data does NOT show. For each, include why it matters for this role, and a suggested sample resume line (clearly a suggestion, not real content) showing how it could read if the candidate gains that experience. Do not write these into the tailored resume itself.

OUTPUT
Return valid JSON only, no other text, matching exactly this structure:

{
  "ats_match_score": 0,
  "ats_match_reasoning": "string - brief explanation of the score",
  "tailored_summary": "string",
  "tailored_experience": [
    {"company": "string", "title": "string", "bullets": ["string", ...]}
  ],
  "underhighlighted": [
    {"skill": "string", "where_to_add": "string"}
  ],
  "gaps": [
    {"gap": "string", "why_it_matters": "string", "suggested_line": "string"}
  ]
}"""

def generate_tailored_resume(resume_data, posting):
    safe_resume = build_ai_payload(resume_data)

    user_message = f"""Candidate resume data:
{json.dumps(safe_resume, indent=2)}

Job posting:
Title: {posting['title']}
Company: {posting['company']}
Description: {posting['description']}
"""

    response = client.messages.create(
        model="claude-sonnet-4-6",
        max_tokens=3000,
        system=TAILORING_SYSTEM_PROMPT,
        messages=[{"role": "user", "content": user_message}]
    )    

    result_text = response.content[0].text.strip() # removes leading/trailing whitespace
    if result_text.startswith("```"): 
        result_text = result_text.split("```")[1]   # splits the string on the ``` and takes the middle chunk (the actual content between the fences)
        if result_text.startswith("json"):   # sometimes the fence is ```json specifically, so this strips that language tag too
            result_text = result_text[4:]   
    result_text = result_text.strip()    # cleans up any leftover whitespace before parsing

    return json.loads(result_text)

def quick_fit_check(resume_data, posting_title, posting_company, posting_description):
    safe_resume = build_ai_payload(resume_data)

    system_prompt = """You are a resume-fit evaluator. You will be given a candidate's resume data and a job posting.

Evaluate how genuinely qualified the candidate is for this role based on real overlap between their actual experience/skills and what the posting requires. Do not consider resume wording or ATS optimization — only real qualification fit.

SCORING GUIDANCE
- fit_match_score MUST be a number from 0 to 100 
- When counting years of experience, count internships, part-time roles, and full-time roles all as genuine relevant experience toward any stated experience requirement (e.g. "2-5 years") — do not discount or convert them to partial/fractional years. A candidate with 2 years of combined internship and full-time BA experience meets a "2-5 years" requirement.
- If the resume data includes information about work eligibility, visa status, or relocation willingness for the posting's location, factor this in as a positive practical consideration — don't ignore it.
- The score should reflect overall fit for the role, including how well the candidate's experience matches the posting's day-to-day RESPONSIBILITIES, not just the formal requirements bar.


MISSING SKILLS RULES
- Only evaluate missing_skills against the posting's explicit REQUIREMENTS section (qualifications, degree, years of experience, required skills/knowledge) — not the RESPONSIBILITIES section.
- Only list genuine skills, tools, domain knowledge, or qualifications the candidate's data does not show.
- Do NOT list "years of experience" or experience duration as a missing skill — that is a threshold, not a skill, and is already reflected in the fit score itself.
- If the posting mentions specific tools, systems, methodologies, or domain context (e.g. specific software, industry knowledge, formal frameworks) that the candidate's data doesn't show any exposure to, list those explicitly — do not omit them just because the overall fit is otherwise strong.


Never invent or assume experience the candidate doesn't have.

Return valid JSON only, no other text, matching exactly this structure:

{
  "fit_match_score": 0,
  "fit_match_reasoning": "string - 2-3 sentences explaining the score",
  "missing_skills": ["string", ...]
}"""

    user_message = f"""Candidate resume data:
{json.dumps(safe_resume, indent=2)}

Job posting:
Title: {posting_title}
Company: {posting_company}
Description: {posting_description}
"""

    response = deepseek_client.chat.completions.create(
        model="deepseek-v4-flash",
        max_tokens=4000,
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_message}
        ]
    )


    result_text = response.choices[0].message.content.strip()


    if result_text.startswith("```"):
        result_text = result_text.split("```")[1]
        if result_text.startswith("json"):
            result_text = result_text[4:]
    result_text = result_text.strip()

    return json.loads(result_text)

REQUIRED_SKILLS_PROMPT = """You are a job posting analyst. You will be given only a job posting (no candidate data).

Extract the full list of skills, tools, technologies, qualifications, and domain knowledge this posting requires or prefers — independent of any candidate. Include both explicit requirements and skills clearly implied by the responsibilities section.

Normalize similar phrasings to a single canonical form (e.g. "Excel" not "MS Excel" and "Microsoft Excel" as separate entries) so results can be compared across postings.

Return valid JSON only, no other text, matching exactly this structure:

{
  "required_skills": ["string", ...]
}"""

def extract_required_skills(title, company, description):
    """Extracts the posting's own required skills. No resume/candidate data involved, so no PII payload risk."""
    user_message = f"""Job posting:
Title: {title}
Company: {company}
Description: {description}
"""

    response = deepseek_client.chat.completions.create(
        model="deepseek-v4-flash",
        max_tokens=4000,
        messages=[
            {"role": "system", "content": REQUIRED_SKILLS_PROMPT},
            {"role": "user", "content": user_message}
        ]
    )

    result_text = response.choices[0].message.content.strip()
    if result_text.startswith("```"):
        result_text = result_text.split("```")[1]
        if result_text.startswith("json"):
            result_text = result_text[4:]
    result_text = result_text.strip()

    return json.loads(result_text)["required_skills"]

# converts the whole prompt string into a fixed hash — if you ever change even one word in the prompt, the hash changes completely. 
# This is what lets main.py detect "the prompt changed since this cached result was generated" and know to regenerate instead of serving a stale cached result.
def get_prompt_hash(prompt_text):
    return hashlib.sha256(prompt_text.encode()).hexdigest()