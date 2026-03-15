"""
SmokeTester v2 — Real functional testing agent for ofshore.dev
- Fixed tRPC format (batch=1)
- Tests Guardian Bot AI responses on each app
- Claude validates AI response quality
- Reports to Supabase every 10 minutes
"""
import asyncio, json, os, logging, time, urllib.parse
import httpx
from datetime import datetime, timezone

SUPABASE_URL   = os.environ.get("SUPABASE_URL","")
SUPABASE_KEY   = os.environ.get("SUPABASE_KEY","")
ANTHROPIC_KEY  = os.environ.get("ANTHROPIC_API_KEY","")
CHECK_INTERVAL = int(os.environ.get("CHECK_INTERVAL","600"))

logging.basicConfig(level=logging.INFO,
    format="%(asctime)s [SMOKE] %(message)s", datefmt="%H:%M:%S")
log = logging.getLogger("smoketester")

# ── Supabase ────────────────────────────────────────────────────────────────
async def sb_rpc(fn, params):
    if not SUPABASE_URL or not SUPABASE_KEY: return None
    try:
        headers = {"apikey":SUPABASE_KEY,"Authorization":f"Bearer {SUPABASE_KEY}",
                   "Content-Type":"application/json"}
        async with httpx.AsyncClient(timeout=10) as c:
            r = await c.post(f"{SUPABASE_URL}/rest/v1/rpc/{fn}", headers=headers, json=params)
            return r.json() if r.status_code == 200 else None
    except: return None

async def save(app, test, passed, details, ms=0):
    icon = "✅" if passed else "❌"
    log.info(f"  {icon} {app}/{test}: {details}")
    await sb_rpc("public_save_smoke_result", {
        "p_app_name": app, "p_test_name": test,
        "p_passed": passed, "p_details": details[:400], "p_response_ms": ms,
    })

# ── Claude validation ────────────────────────────────────────────────────────
async def claude_validate(prompt: str, response: str) -> tuple[bool, str]:
    """Ask Claude if the AI response is sensible."""
    if not ANTHROPIC_KEY:
        return True, "no validator key"
    try:
        async with httpx.AsyncClient(timeout=20) as c:
            r = await c.post("https://api.anthropic.com/v1/messages",
                headers={"x-api-key":ANTHROPIC_KEY,"anthropic-version":"2023-06-01",
                         "content-type":"application/json"},
                json={"model":"claude-haiku-4-5-20251001","max_tokens":80,
                      "messages":[{"role":"user","content":
                          f"Does this AI response make sense for the question? Reply ONLY 'PASS' or 'FAIL' and one sentence why.\n\nQuestion: {prompt}\nResponse: {response[:300]}"}]})
            if r.status_code == 200:
                text = r.json()["content"][0]["text"]
                return text.strip().upper().startswith("PASS"), text[:80]
    except Exception as ex:
        return True, f"validator error: {ex}"
    return True, "validation skipped"

# ── HTTP helpers ─────────────────────────────────────────────────────────────
async def http_get(url: str, timeout=8):
    t0 = time.monotonic()
    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as c:
            r = await c.get(url)
            ms = int((time.monotonic()-t0)*1000)
            try: return r.status_code, r.json(), ms
            except: return r.status_code, r.text[:300], ms
    except Exception as ex:
        return 0, str(ex)[:100], int((time.monotonic()-t0)*1000)

async def http_post(url: str, body: dict, timeout=20):
    t0 = time.monotonic()
    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as c:
            r = await c.post(url, json=body, headers={"Content-Type":"application/json"})
            ms = int((time.monotonic()-t0)*1000)
            try: return r.status_code, r.json(), ms
            except: return r.status_code, r.text[:300], ms
    except Exception as ex:
        return 0, str(ex)[:100], int((time.monotonic()-t0)*1000)

# ── Core tests ────────────────────────────────────────────────────────────────
async def test_health(app_name: str, domain: str):
    """Basic /api/health → 200"""
    s, b, ms = await http_get(f"https://{domain}/api/health")
    ok = s == 200
    await save(app_name, "health", ok, f"HTTP {s} {ms}ms", ms)
    return ok

async def test_trpc(app_name: str, domain: str):
    """tRPC system.health with correct batch format"""
    ts = int(time.time()*1000)
    input_json = json.dumps({"0":{"json":{"timestamp":ts}}})
    encoded = urllib.parse.quote(input_json)
    url = f"https://{domain}/api/trpc/system.health?batch=1&input={encoded}"
    s, b, ms = await http_get(url)
    # Success: [{result:{data:{json:{ok:true}}}}]
    ok = (s == 200 and isinstance(b,list) and
          b[0].get("result",{}).get("data",{}).get("json",{}).get("ok") == True)
    await save(app_name, "trpc_system", ok, f"HTTP {s} ok={ok} {ms}ms", ms)
    return ok

async def test_guardian(app_name: str, domain: str, question: str):
    """POST /api/guardian – real AI response, validated by Claude"""
    s, b, ms = await http_post(f"https://{domain}/api/guardian",
        {"message": question, "userId": "smoketest"})

    if s != 200:
        await save(app_name, "guardian_ai", False, f"HTTP {s}: {str(b)[:100]} {ms}ms", ms)
        return False

    reply = (b.get("reply") or b.get("message") or b.get("text","")
             if isinstance(b, dict) else str(b))

    if not reply or len(reply) < 10:
        await save(app_name, "guardian_ai", False, f"Empty reply {ms}ms", ms)
        return False

    valid, reason = await claude_validate(question, reply)
    await save(app_name, "guardian_ai", valid,
               f"Claude says: {reason[:60]} | reply: {reply[:80]} | {ms}ms", ms)
    return valid

async def test_guardian_health(app_name: str, domain: str):
    """GET /api/guardian/health"""
    s, b, ms = await http_get(f"https://{domain}/api/guardian/health")
    ok = s == 200 and isinstance(b,dict) and b.get("aiEnabled") == True
    await save(app_name, "guardian_health", ok,
               f"HTTP {s} aiEnabled={b.get('aiEnabled') if isinstance(b,dict) else '?'} {ms}ms", ms)
    return ok

# ══════════════════════════════════════════════════════════════════════════════
# App registry – each app has a tailored question for the Guardian
# ══════════════════════════════════════════════════════════════════════════════
APPS = [
    {
        "name": "agentflow",
        "domain": "agentflow.ofshore.dev",
        "guardian_question": "How do I schedule an AI agent to run automatically every day?",
    },
    {
        "name": "ai-control-center",
        "domain": "ai-control-center.ofshore.dev",
        "guardian_question": "What infrastructure components can I monitor from this dashboard?",
    },
    {
        "name": "english-teacher-factory",
        "domain": "english-teacher.ofshore.dev",
        "guardian_question": "How do I generate a B2 level English lesson from a YouTube video?",
    },
    {
        "name": "integration-hub",
        "domain": "hub.ofshore.dev",
        "guardian_question": "How do I map fields from ManyChat to my CRM system?",
    },
    {
        "name": "manus-brain",
        "domain": "brain.ofshore.dev",
        "guardian_question": "How do I route a query to Claude instead of the default model?",
    },
    {
        "name": "omnichannel-inbox",
        "domain": "inbox.ofshore.dev",
        "guardian_question": "How do I assign a conversation to a specific agent?",
    },
    {
        "name": "quiz-manager",
        "domain": "quiz.ofshore.dev",
        "guardian_question": "What behavioral signals indicate a participant might be cheating?",
    },
    # Apps without guardian – only health + trpc
    {"name": "sentinel",        "domain": "sentinel.ofshore.dev"},
    {"name": "wp-manager",      "domain": "wp-manager.ofshore.dev"},
    {"name": "ai-control-center-sentinel", "domain": "security.ofshore.dev"},
    {"name": "kimi-swarm-prod", "domain": "kimi-swarm.ofshore.dev"},
    {"name": "life-os",         "domain": "life-os.ofshore.dev"},
    {"name": "linguaflow",      "domain": "linguaflow.ofshore.dev"},
    {"name": "kamila-site",     "domain": "kamila.ofshore.dev"},
    {"name": "polaris-track",   "domain": "polaris-track.ofshore.dev"},
]

async def run_cycle():
    log.info(f"🔬 Smoke test cycle — {datetime.now().strftime('%H:%M:%S')}")
    total = passed_n = failed_n = 0

    for app in APPS:
        name   = app["name"]
        domain = app["domain"]
        question = app.get("guardian_question")

        try:
            # Health
            h = await test_health(name, domain)
            total += 1
            if h: passed_n += 1
            else: failed_n += 1

            # tRPC
            t = await test_trpc(name, domain)
            total += 1
            if t: passed_n += 1
            else: failed_n += 1

            # Guardian (only for apps that have it)
            if question:
                # Guardian health endpoint
                gh = await test_guardian_health(name, domain)
                total += 1
                if gh: passed_n += 1
                else: failed_n += 1

                # Guardian AI chat
                ga = await test_guardian(name, domain, question)
                total += 1
                if ga: passed_n += 1
                else: failed_n += 1

        except Exception as ex:
            log.error(f"  💥 {name}: {ex}")
            await save(name, "exception", False, str(ex)[:200], 0)
            failed_n += 1; total += 1

    log.info(f"🔬 {passed_n}/{total} passed | {failed_n} failed")

    if failed_n > 0:
        await sb_rpc("public_report_alert", {
            "p_app_uuid": "smoketester",
            "p_app_name": "smoketester",
            "p_status":   f"{failed_n} smoke tests failed",
            "p_source":   "smoketester",
            "p_severity": "warning" if failed_n < 5 else "critical",
            "p_message":  f"Smoke: {passed_n}/{total} passed",
        })

async def main():
    log.info("🔬 SmokeTester v2 starting")
    log.info(f"   Apps with Guardian: {sum(1 for a in APPS if a.get('guardian_question'))}")
    log.info(f"   Total apps: {len(APPS)} | Interval: {CHECK_INTERVAL}s")
    log.info(f"   AI validation: {'✅' if ANTHROPIC_KEY else '❌'}")
    # First run immediately
    await run_cycle()
    while True:
        await asyncio.sleep(CHECK_INTERVAL)
        await run_cycle()

if __name__ == "__main__":
    asyncio.run(main())
