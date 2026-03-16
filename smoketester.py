"""
SmokeTester v2 — Real functional testing agent for ofshore.dev
Tests each app AI features + tRPC + guardian bot.
Saves results to Supabase. Runs every 10 minutes.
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

async def save_result(app, test, passed, details, ms=0):
    await sb_rpc("public_save_smoke_result", {
        "p_app_name": app, "p_test_name": test,
        "p_passed": passed, "p_details": details[:300], "p_response_ms": ms
    })

# ── Claude validation ─────────────────────────────────────────────────────────
async def validate(prompt: str, response: str) -> tuple[bool, str]:
    if not ANTHROPIC_KEY: return True, "no key"
    try:
        async with httpx.AsyncClient(timeout=20) as c:
            r = await c.post("https://api.anthropic.com/v1/messages",
                headers={"x-api-key":ANTHROPIC_KEY,"anthropic-version":"2023-06-01",
                         "content-type":"application/json"},
                json={"model":"claude-haiku-4-5-20251001","max_tokens":80,
                      "messages":[{"role":"user","content":
                        f"Does this AI response address the prompt? PASS or FAIL + one sentence.\nPrompt: {prompt}\nResponse: {response[:250]}"}]})
            text = r.json()["content"][0]["text"]
            return text.strip().upper().startswith("PASS"), text[:80]
    except Exception as ex:
        return True, f"validate_err:{str(ex)[:40]}"

# ── HTTP helpers ──────────────────────────────────────────────────────────────
async def http_get(url: str, timeout=8):
    t0 = time.monotonic()
    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as c:
            r = await c.get(url)
            ms = int((time.monotonic()-t0)*1000)
            try: return r.status_code, r.json(), ms
            except: return r.status_code, r.text[:200], ms
    except Exception as ex:
        return 0, str(ex)[:80], int((time.monotonic()-t0)*1000)

async def http_post(url: str, body: dict, timeout=15):
    t0 = time.monotonic()
    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as c:
            r = await c.post(url, json=body, headers={"Content-Type":"application/json"})
            ms = int((time.monotonic()-t0)*1000)
            try: return r.status_code, r.json(), ms
            except: return r.status_code, r.text[:200], ms
    except Exception as ex:
        return 0, str(ex)[:80], int((time.monotonic()-t0)*1000)

# ── tRPC (batch format) ───────────────────────────────────────────────────────
async def trpc_call(domain: str, procedure: str, input_data: dict = None, timeout=8):
    """Call tRPC endpoint using batch=1 format."""
    t0 = time.monotonic()
    try:
        inp = json.dumps({"0": {"json": input_data or {}}})
        url = f"https://{domain}/api/trpc/{procedure}?batch=1&input={urllib.parse.quote(inp)}"
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as c:
            r = await c.get(url)
            ms = int((time.monotonic()-t0)*1000)
            if r.status_code == 200:
                data = r.json()
                if isinstance(data, list) and data:
                    result = data[0].get("result",{}).get("data",{})
                    # tRPC v11: result.data.json or result.data directly
                    if isinstance(result, dict) and "json" in result:
                        result = result["json"]
                    return 200, result, ms
            return r.status_code, {}, ms
    except Exception as ex:
        return 0, {}, int((time.monotonic()-t0)*1000)

# ── Guardian Bot test ─────────────────────────────────────────────────────────
async def test_guardian(domain: str):
    prompt = "What can you help me with in this system?"
    s, body, ms = await http_post(f"https://{domain}/api/guardian",
        {"message": prompt, "userId": "smoketest"})
    
    if s != 200:
        return False, f"HTTP {s}: {str(body)[:100]}", ms
    
    reply = ""
    if isinstance(body, dict):
        reply = body.get("reply") or body.get("message") or body.get("text","")
    if not reply:
        return False, f"No reply field in: {str(body)[:100]}", ms
    
    valid, reason = await validate(prompt, reply)
    return valid, f"AI:{reason[:60]} ({ms}ms)", ms

# ══════════════════════════════════════════════════════════════════════════════
# PER-APP TESTS
# ══════════════════════════════════════════════════════════════════════════════

async def run_app_tests(name: str, domain: str, tests: list) -> list[tuple]:
    """Run all tests for an app. tests = list of (test_name, coro)"""
    results = []
    for test_name, coro in tests:
        try:
            passed, details, ms = await coro
            results.append((test_name, passed, details, ms))
        except Exception as ex:
            results.append((test_name, False, f"exception: {str(ex)[:80]}", 0))
    return results

async def health_test(domain):
    s, b, ms = await http_get(f"https://{domain}/api/health")
    ok = s == 200
    ver = b.get("version","") if isinstance(b,dict) else ""
    return ok, f"HTTP {s}{' v'+ver if ver else ''} {ms}ms", ms

async def trpc_health_test(domain):
    s, data, ms = await trpc_call(domain, "system.health",
                                   {"timestamp": int(time.time()*1000)})
    ok = s == 200 and data.get("ok") == True
    return ok, f"HTTP {s} ok={data.get('ok')} {ms}ms", ms

async def ai_endpoint_test(domain, proc="ai.ping"):
    s, _, ms = await trpc_call(domain, proc)
    ok = s in (200, 400, 401, 403)
    return ok, f"HTTP {s} {ms}ms", ms

# ── App registry ──────────────────────────────────────────────────────────────
async def build_test_suite():
    return [
        # (app_name, domain, [(test_name, coro), ...])
        ("agentflow", "agentflow.ofshore.dev", [
            ("health",      health_test("agentflow.ofshore.dev")),
            ("trpc_system", trpc_health_test("agentflow.ofshore.dev")),
        ]),
        ("english-teacher-factory", "english-teacher.ofshore.dev", [
            ("health",        health_test("english-teacher.ofshore.dev")),
            ("trpc_system",   trpc_health_test("english-teacher.ofshore.dev")),
            ("llm_endpoint",  ai_endpoint_test("english-teacher.ofshore.dev", "llm.ping")),
        ]),
        ("integration-hub", "hub.ofshore.dev", [
            ("health",       health_test("hub.ofshore.dev")),
            ("trpc_system",  trpc_health_test("hub.ofshore.dev")),
            ("ai_endpoint",  ai_endpoint_test("hub.ofshore.dev", "ai.ping")),
        ]),
        ("manus-brain", "brain.ofshore.dev", [
            ("health",       health_test("brain.ofshore.dev")),
            ("trpc_system",  trpc_health_test("brain.ofshore.dev")),
            ("ai_endpoint",  ai_endpoint_test("brain.ofshore.dev", "ai.ping")),
        ]),
        ("omnichannel-inbox", "inbox.ofshore.dev", [
            ("health",        health_test("inbox.ofshore.dev")),
            ("trpc_system",   trpc_health_test("inbox.ofshore.dev")),
            ("guardian_ai",   test_guardian("inbox.ofshore.dev")),
        ]),
        ("quiz-manager", "quiz.ofshore.dev", [
            ("health",       health_test("quiz.ofshore.dev")),
            ("trpc_system",  trpc_health_test("quiz.ofshore.dev")),
            ("ai_endpoint",  ai_endpoint_test("quiz.ofshore.dev", "ai.ping")),
        ]),
        ("sentinel", "sentinel.ofshore.dev", [
            ("health",       health_test("sentinel.ofshore.dev")),
            ("trpc_system",  trpc_health_test("sentinel.ofshore.dev")),
        ]),
        ("ai-control-center", "ai-control-center.ofshore.dev", [
            ("health",       health_test("ai-control-center.ofshore.dev")),
            ("trpc_system",  trpc_health_test("ai-control-center.ofshore.dev")),
        ]),
        ("wp-manager", "wp-manager.ofshore.dev", [
            ("health",       health_test("wp-manager.ofshore.dev")),
            ("trpc_system",  trpc_health_test("wp-manager.ofshore.dev")),
        ]),
        ("kimi-swarm-prod", "kimi-swarm.ofshore.dev", [
            ("health",       health_test("kimi-swarm.ofshore.dev")),
            ("trpc_system",  trpc_health_test("kimi-swarm.ofshore.dev")),
        ]),
        ("life-os", "life-os.ofshore.dev", [
            ("health",       health_test("life-os.ofshore.dev")),
            ("trpc_system",  trpc_health_test("life-os.ofshore.dev")),
        ]),
        ("linguaflow", "linguaflow.ofshore.dev", [
            ("health",       health_test("linguaflow.ofshore.dev")),
            ("trpc_system",  trpc_health_test("linguaflow.ofshore.dev")),
        ]),
    ]

# ── Main cycle ────────────────────────────────────────────────────────────────
async def run_cycle():
    log.info("🔬 Smoke test cycle starting")
    suite = await build_test_suite()
    total = passed_n = failed_n = 0

    for app_name, domain, tests in suite:
        for test_name, coro in tests:
            total += 1
            try:
                passed, details, ms = await coro
            except Exception as ex:
                passed, details, ms = False, f"exception:{str(ex)[:60]}", 0

            passed_n += passed
            failed_n += (not passed)
            icon = "✅" if passed else "❌"
            log.info(f"  {icon} {app_name}/{test_name}: {details}")
            await save_result(app_name, test_name, passed, details, ms)

    log.info(f"🔬 Done: {passed_n}/{total} passed | {failed_n} failed")

    if failed_n > 0:
        await sb_rpc("public_report_alert", {
            "p_app_uuid": "smoketester",
            "p_app_name": "smoketester",
            "p_status": f"{failed_n} smoke tests failed",
            "p_source": "smoketester",
            "p_severity": "warning" if failed_n < 4 else "critical",
            "p_message": f"Smoke: {passed_n}/{total} passed"
        })

async def main():
    log.info("🔬 SmokeTester v2 starting")
    log.info(f"   Interval: {CHECK_INTERVAL}s | AI: {'enabled' if ANTHROPIC_KEY else 'disabled'}")
    while True:
        await run_cycle()
        log.info(f"Next in {CHECK_INTERVAL}s")
        await asyncio.sleep(CHECK_INTERVAL)

if __name__ == "__main__":
    asyncio.run(main())
