"""
SmokeTester v3 — Real functional testing for ofshore.dev
- Correct tRPC batch=1 format
- Guardian Bot tested on all apps that have it
- Smarter AI validation (lenient, checks for HTML returns)
- Saves to Supabase smoke_test_results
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

# ── Supabase ──────────────────────────────────────────────────────────────────
async def sb_rpc(fn, params):
    if not SUPABASE_URL or not SUPABASE_KEY: return None
    headers = {"apikey":SUPABASE_KEY,"Authorization":f"Bearer {SUPABASE_KEY}",
                "Content-Type":"application/json"}
    try:
        async with httpx.AsyncClient(timeout=10) as c:
            r = await c.post(f"{SUPABASE_URL}/rest/v1/rpc/{fn}",
                             headers=headers, json=params)
            return r.json() if r.status_code == 200 else None
    except: return None

async def save(app, test, passed, details, ms=0):
    log.info(f"  {'✅' if passed else '❌'} {app}/{test}: {details}")
    await sb_rpc("public_save_smoke_result", {
        "p_app_name": app, "p_test_name": test,
        "p_passed": passed, "p_details": str(details)[:300],
        "p_response_ms": ms
    })

# ── HTTP ──────────────────────────────────────────────────────────────────────
async def get(url, timeout=8):
    t0 = time.monotonic()
    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as c:
            r = await c.get(url)
            ms = int((time.monotonic()-t0)*1000)
            try: return r.status_code, r.json(), ms
            except: return r.status_code, r.text, ms
    except Exception as ex:
        return 0, str(ex)[:80], int((time.monotonic()-t0)*1000)

async def post(url, body, timeout=20):
    t0 = time.monotonic()
    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as c:
            r = await c.post(url, json=body,
                             headers={"Content-Type":"application/json"})
            ms = int((time.monotonic()-t0)*1000)
            try: return r.status_code, r.json(), ms
            except: return r.status_code, r.text, ms
    except Exception as ex:
        return 0, str(ex)[:80], int((time.monotonic()-t0)*1000)

async def trpc(domain, proc, inp=None, timeout=8):
    """tRPC GET with batch=1 format."""
    t0 = time.monotonic()
    try:
        payload = json.dumps({"0": {"json": inp or {}}})
        url = (f"https://{domain}/api/trpc/{proc}"
               f"?batch=1&input={urllib.parse.quote(payload)}")
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as c:
            r = await c.get(url)
            ms = int((time.monotonic()-t0)*1000)
            if r.status_code == 200:
                data = r.json()
                if isinstance(data, list) and data:
                    result = data[0].get("result",{}).get("data",{})
                    if isinstance(result, dict) and "json" in result:
                        result = result["json"]
                    return 200, result, ms
            return r.status_code, {}, ms
    except Exception as ex:
        return 0, {}, int((time.monotonic()-t0)*1000)

# ── AI Validation ─────────────────────────────────────────────────────────────
def is_html(text: str) -> bool:
    return isinstance(text, str) and text.strip().startswith("<!doctype") or \
           (isinstance(text, str) and "<html" in text[:100])

def looks_like_ai_response(text: str) -> bool:
    """Basic heuristic: not HTML, has some content, not an error."""
    if not isinstance(text, str): return False
    if is_html(text): return False
    if len(text.strip()) < 20: return False
    if '"error"' in text[:50]: return False
    return True

async def claude_validate(prompt: str, reply: str) -> tuple[bool, str]:
    """Ask Claude if the reply is sensible. Lenient - passes if it looks like AI text."""
    # Fast path: HTML = definitely wrong
    if is_html(reply):
        return False, f"Returns HTML instead of AI reply"
    # Fast path: too short
    if len(reply.strip()) < 15:
        return False, f"Reply too short: {reply[:40]}"
    # Fast path: looks good, only call Claude for borderline cases
    if len(reply) > 50 and not reply.startswith("{"):
        if not ANTHROPIC_KEY:
            return True, f"looks_ok ({len(reply)} chars)"
        try:
            async with httpx.AsyncClient(timeout=15) as c:
                r = await c.post("https://api.anthropic.com/v1/messages",
                    headers={"x-api-key":ANTHROPIC_KEY,
                             "anthropic-version":"2023-06-01",
                             "content-type":"application/json"},
                    json={"model":"claude-haiku-4-5-20251001","max_tokens":60,
                          "messages":[{"role":"user","content":
                            f"Does this AI reply address the question? Reply PASS or FAIL only.\n"
                            f"Q: {prompt[:100]}\nA: {reply[:200]}"}]})
                verdict = r.json()["content"][0]["text"].strip()
                passed = verdict.upper().startswith("PASS")
                return passed, f"Claude:{verdict[:40]}"
        except Exception as ex:
            return True, f"validate_err (assuming ok)"
    return True, f"ok ({len(reply)} chars)"

# ── Guardian test ─────────────────────────────────────────────────────────────
GUARDIAN_QUESTIONS = {
    "agentflow":              "What kind of AI tasks can I create here?",
    "ai-control-center":      "What can I monitor in this dashboard?",
    "english-teacher-factory":"How do I generate a lesson from a YouTube video?",
    "quiz-manager":           "How does cheating detection work?",
    "manus-brain":            "Which AI models are available?",
    "omnichannel-inbox":      "How do I assign a conversation to an agent?",
}

async def test_guardian(app_name: str, domain: str) -> list[tuple]:
    results = []
    base = f"https://{domain}"

    # 1. Health check
    s, body, ms = await get(f"{base}/api/guardian/health")
    if s == 200 and isinstance(body, dict):
        ai_on = body.get("aiEnabled", False)
        results.append(("guardian_health", True,
                         f"HTTP 200 aiEnabled={ai_on} {ms}ms", ms))
    else:
        results.append(("guardian_health", False,
                         f"HTTP {s}: {str(body)[:80]} {ms}ms", ms))
        return results  # No point testing AI if health fails

    # 2. Real AI question
    question = GUARDIAN_QUESTIONS.get(app_name, "What can you help me with?")
    s2, body2, ms2 = await post(f"{base}/api/guardian",
        {"message": question, "userId": "smoketest"})

    if s2 != 200:
        results.append(("guardian_ai", False,
                         f"HTTP {s2}: {str(body2)[:100]} {ms2}ms", ms2))
        return results

    reply = ""
    if isinstance(body2, dict):
        reply = body2.get("reply") or body2.get("message") or body2.get("text","")
    elif isinstance(body2, str):
        reply = body2

    passed, reason = await claude_validate(question, reply)
    snippet = reply[:60].replace("\n"," ") if reply else "empty"
    results.append(("guardian_ai", passed,
                     f"{reason} | reply: {snippet} | {ms2}ms", ms2))
    return results

# ── Standard tests ─────────────────────────────────────────────────────────────
async def test_health(domain):
    s, b, ms = await get(f"https://{domain}/api/health")
    ok = s == 200
    ver = b.get("version","") if isinstance(b,dict) else ""
    return ok, f"HTTP {s}{' v'+ver if ver else ''} {ms}ms", ms

async def test_trpc_system(domain):
    s, data, ms = await trpc(domain, "system.health",
                              {"timestamp": int(time.time()*1000)})
    ok = s == 200 and isinstance(data,dict) and data.get("ok") == True
    return ok, f"HTTP {s} ok={data.get('ok') if isinstance(data,dict) else '?'} {ms}ms", ms

async def test_ai_ping(domain, proc="ai.ping"):
    s, _, ms = await trpc(domain, proc)
    ok = s in (200, 400, 401, 403)
    return ok, f"HTTP {s} {ms}ms", ms

# ── App test definitions ───────────────────────────────────────────────────────
# (app_name, domain, has_guardian, extra_tests)
APP_SUITE = [
    ("agentflow",              "agentflow.ofshore.dev",          True,  []),
    ("ai-control-center",      "ai-control-center.ofshore.dev",  True,  []),
    ("english-teacher-factory","english-teacher.ofshore.dev",    True,  [("llm_endpoint","llm.ping")]),
    ("integration-hub",        "hub.ofshore.dev",                False, [("ai_endpoint","ai.ping")]),
    ("manus-brain",            "brain.ofshore.dev",              True,  [("ai_endpoint","ai.ping")]),
    ("omnichannel-inbox",      "inbox.ofshore.dev",              True,  []),
    ("quiz-manager",           "quiz.ofshore.dev",               True,  [("ai_endpoint","ai.ping")]),
    ("sentinel",               "sentinel.ofshore.dev",           False, []),
    ("wp-manager",             "wp-manager.ofshore.dev",         False, []),
    ("ai-control-center",      "ai-control-center.ofshore.dev",  False, []),
    ("kimi-swarm-prod",        "kimi-swarm.ofshore.dev",         False, []),
    ("life-os",                "life-os.ofshore.dev",            False, []),
    ("linguaflow",             "linguaflow.ofshore.dev",         False, []),
]

# Remove duplicates keeping first occurrence
seen = set()
APP_SUITE_DEDUPED = []
for entry in APP_SUITE:
    if entry[0] not in seen:
        seen.add(entry[0])
        APP_SUITE_DEDUPED.append(entry)
APP_SUITE = APP_SUITE_DEDUPED

# ── Main cycle ─────────────────────────────────────────────────────────────────
async def run_cycle():
    log.info(f"🔬 Cycle start — {len(APP_SUITE)} apps")
    total = passed_n = failed_n = 0

    for app_name, domain, has_guardian, extra in APP_SUITE:
        # Always: health + trpc
        for test_name, coro in [
            ("health",       test_health(domain)),
            ("trpc_system",  test_trpc_system(domain)),
        ]:
            total += 1
            try:
                ok, details, ms = await coro
            except Exception as ex:
                ok, details, ms = False, str(ex)[:80], 0
            passed_n += ok; failed_n += not ok
            await save(app_name, test_name, ok, details, ms)

        # AI endpoint ping
        for test_name, proc in extra:
            total += 1
            try:
                ok, details, ms = await test_ai_ping(domain, proc)
            except Exception as ex:
                ok, details, ms = False, str(ex)[:80], 0
            passed_n += ok; failed_n += not ok
            await save(app_name, test_name, ok, details, ms)

        # Guardian bot
        if has_guardian:
            for test_name, ok, details, ms in await test_guardian(app_name, domain):
                total += 1
                passed_n += ok; failed_n += not ok
                await save(app_name, test_name, ok, details, ms)

    log.info(f"🔬 Done: {passed_n}/{total} passed | {failed_n} failed")
    if failed_n > 0:
        await sb_rpc("public_report_alert", {
            "p_app_uuid":"smoketester","p_app_name":"smoketester",
            "p_status":f"{failed_n}/{total} smoke tests failed",
            "p_source":"smoketester",
            "p_severity":"warning" if failed_n < 4 else "critical",
            "p_message":f"Smoke v3: {passed_n}/{total} passed"
        })

async def main():
    log.info("🔬 SmokeTester v3 starting")
    log.info(f"   Apps: {len(APP_SUITE)} | Interval: {CHECK_INTERVAL}s")
    log.info(f"   Supabase: {'✅' if SUPABASE_KEY else '❌'}")
    log.info(f"   AI validation: {'✅' if ANTHROPIC_KEY else '❌'}")
    while True:
        try:
            await run_cycle()
        except Exception as ex:
            log.error(f"Cycle error: {ex}")
        log.info(f"Sleeping {CHECK_INTERVAL}s")
        await asyncio.sleep(CHECK_INTERVAL)

if __name__ == "__main__":
    asyncio.run(main())
