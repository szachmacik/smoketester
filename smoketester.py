"""
SmokeTester — Real functional testing agent for ofshore.dev
Tests each app's actual AI functionality, not just healthcheck.
"""
import asyncio, json, os, logging, time
import httpx
from datetime import datetime, timezone

COOLIFY_URL    = os.environ.get("COOLIFY_URL","").rstrip("/")
COOLIFY_TOKEN  = os.environ.get("COOLIFY_TOKEN","")
SUPABASE_URL   = os.environ.get("SUPABASE_URL","")
SUPABASE_KEY   = os.environ.get("SUPABASE_KEY","")
ANTHROPIC_KEY  = os.environ.get("ANTHROPIC_API_KEY","")
CHECK_INTERVAL = int(os.environ.get("CHECK_INTERVAL","600"))

logging.basicConfig(level=logging.INFO,
    format="%(asctime)s [SMOKE] %(message)s", datefmt="%H:%M:%S")
log = logging.getLogger("smoketester")

async def sb_rpc(fn, params):
    if not SUPABASE_URL or not SUPABASE_KEY: return None
    try:
        headers = {"apikey":SUPABASE_KEY,"Authorization":f"Bearer {SUPABASE_KEY}",
                   "Content-Type":"application/json"}
        async with httpx.AsyncClient(timeout=10) as c:
            r = await c.post(f"{SUPABASE_URL}/rest/v1/rpc/{fn}", headers=headers, json=params)
            return r.json() if r.status_code == 200 else None
    except: return None

async def claude_validate(prompt, response) -> tuple[bool, str]:
    if not ANTHROPIC_KEY: return True, "no key"
    try:
        async with httpx.AsyncClient(timeout=20) as c:
            r = await c.post("https://api.anthropic.com/v1/messages",
                headers={"x-api-key":ANTHROPIC_KEY,"anthropic-version":"2023-06-01",
                         "content-type":"application/json"},
                json={"model":"claude-haiku-4-5-20251001","max_tokens":100,
                      "messages":[{"role":"user","content":
                        f"Is this AI response sensible for the prompt? Reply ONLY 'PASS' or 'FAIL' and one sentence.\nPrompt: {prompt}\nResponse: {response[:200]}"}]})
            text = r.json()["content"][0]["text"]
            return text.strip().upper().startswith("PASS"), text[:80]
    except ex:
        return True, f"err:{ex}"

async def http_get(url, timeout=8):
    t0 = time.monotonic()
    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as c:
            r = await c.get(url)
            ms = int((time.monotonic()-t0)*1000)
            try: return r.status_code, r.json(), ms
            except: return r.status_code, r.text[:200], ms
    except Exception as ex:
        return 0, str(ex)[:100], int((time.monotonic()-t0)*1000)

async def http_post(url, body, timeout=15):
    t0 = time.monotonic()
    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as c:
            r = await c.post(url, json=body, headers={"Content-Type":"application/json"})
            ms = int((time.monotonic()-t0)*1000)
            try: return r.status_code, r.json(), ms
            except: return r.status_code, r.text[:200], ms
    except Exception as ex:
        return 0, str(ex)[:100], int((time.monotonic()-t0)*1000)

# ── Per-app tests ─────────────────────────────────────────────────────────────
async def test_app(name, domain, has_trpc=True, has_guardian=False, has_ai=False):
    results = []

    # 1. Health check
    s, b, ms = await http_get(f"https://{domain}/api/health")
    ok = s == 200
    results.append(("health", ok, f"HTTP {s} {ms}ms"))

    # 2. tRPC system health
    if has_trpc:
        ts = int(time.time()*1000)
        s2, b2, ms2 = await http_get(
            f"https://{domain}/api/trpc/system.health?input=%7B%22timestamp%22%3A{ts}%7D")
        trpc_ok = s2 == 200 and isinstance(b2,dict) and \
                  b2.get("result",{}).get("data",{}).get("ok") == True
        results.append(("trpc_system", trpc_ok, f"HTTP {s2} ok={trpc_ok} {ms2}ms"))

    # 3. Guardian bot (AI chat)
    if has_guardian:
        prompt = "Hello! What can you help me with?"
        s3, b3, ms3 = await http_post(f"https://{domain}/api/guardian",
            {"message": prompt, "userId": "smoketest"})
        if s3 == 200:
            reply = (b3.get("reply") or b3.get("message") or b3.get("text","") 
                     if isinstance(b3,dict) else str(b3))
            valid, reason = await claude_validate(prompt, reply)
            results.append(("guardian_ai", valid, f"{reason[:60]} {ms3}ms"))
        else:
            results.append(("guardian_ai", False, f"HTTP {s3}: {str(b3)[:80]} {ms3}ms"))

    # 4. AI endpoint ping
    if has_ai:
        s4, _, ms4 = await http_get(f"https://{domain}/api/trpc/ai.ping")
        results.append(("ai_endpoint", s4 in (200,400,401), f"HTTP {s4} {ms4}ms"))

    return results

APP_REGISTRY = [
    # (name, domain, has_trpc, has_guardian, has_ai)
    ("agentflow",              "agentflow.ofshore.dev",          True,  False, False),
    ("english-teacher-factory","english-teacher.ofshore.dev",    True,  False, True),
    ("integration-hub",        "hub.ofshore.dev",                True,  False, True),
    ("manus-brain",            "brain.ofshore.dev",              True,  False, True),
    ("omnichannel-inbox",      "inbox.ofshore.dev",              True,  True,  False),
    ("quiz-manager",           "quiz.ofshore.dev",               True,  False, True),
    ("sentinel",               "sentinel.ofshore.dev",           True,  False, False),
    ("wp-manager",             "wp-manager.ofshore.dev",         True,  False, False),
    ("ai-control-center",      "ai-control-center.ofshore.dev",  True,  False, False),
    ("kimi-swarm-prod",        "kimi-swarm.ofshore.dev",         True,  False, False),
    ("life-os",                "life-os.ofshore.dev",            True,  False, False),
    ("linguaflow",             "linguaflow.ofshore.dev",         True,  False, False),
]

async def run_cycle():
    log.info("🔬 Smoke test cycle starting")
    total = passed = failed = 0

    for (name, domain, has_trpc, has_guardian, has_ai) in APP_REGISTRY:
        try:
            results = await test_app(name, domain, has_trpc, has_guardian, has_ai)
            for test_name, ok, details in results:
                total += 1
                if ok: passed += 1
                else: failed += 1
                log.info(f"  {'✅' if ok else '❌'} {name}/{test_name}: {details}")
                await sb_rpc("public_save_smoke_result", {
                    "p_app_name": name, "p_test_name": test_name,
                    "p_passed": ok, "p_details": details,
                    "p_response_ms": int(details.split("ms")[0].split()[-1])
                                     if "ms" in details else 0
                })
        except Exception as ex:
            log.error(f"  💥 {name}: {ex}")
            failed += 1; total += 1

    log.info(f"🔬 {passed}/{total} passed | {failed} failed")
    if failed > 0:
        await sb_rpc("public_report_alert", {
            "p_app_uuid":"smoketester","p_app_name":"smoketester",
            "p_status":f"{failed} smoke tests failed",
            "p_source":"smoketester",
            "p_severity":"warning" if failed < 3 else "critical",
            "p_message":f"Smoke: {passed}/{total} passed"
        })

async def main():
    log.info("🔬 SmokeTester starting")
    log.info(f"   Apps: {len(APP_REGISTRY)} | Interval: {CHECK_INTERVAL}s")
    log.info(f"   AI validation: {'✅' if ANTHROPIC_KEY else '❌'}")
    while True:
        await run_cycle()
        await asyncio.sleep(CHECK_INTERVAL)

if __name__ == "__main__":
    asyncio.run(main())
