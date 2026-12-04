"""Browser adapters; contexts are owned and closed by MoviePilot/Browserless."""
import importlib
import json
import re
import time
import uuid
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from .http_diagnostics import safe_url
from .site_access import challenge_info
from .site_profile import inspect_html


class BrowserRecoveryError(Exception):
    """A static, credential-free browser failure code."""


def safe_browser_diagnostics(value):
    """Allow only bounded transport metadata, never browser console/body text."""
    if not isinstance(value, dict):
        return {}
    result = {}
    choices = {"engine": {"flaresolverr", "moviepilot_browser", "browserless"},
               "launcher": {"app.sdk.browser", "app.helper.browser", "cloakbrowser"},
               "referer_state": {"applied", "absent", "unsupported"},
               "wait_state": {"service_wait", "shell_after_service_wait", "ready", "poll_ready", "timeout"},
               "wait_error": {"Error", "TimeoutError", "TypeError", "AttributeError", "NotImplementedError", "RuntimeError", "OtherError"}}
    for name, allowed in choices.items():
        item = value.get(name)
        if isinstance(item, str) and item in allowed:
            result[name] = item
    for name in ("wait_ms", "elapsed_ms", "requested_wait_ms", "page_errors", "input_cookie_count", "returned_cookie_count"):
        item = value.get(name)
        if isinstance(item, (int, float)) and not isinstance(item, bool) and 0 <= item <= 3600000:
            result[name] = int(item)
    failures = []
    for item in (value.get("asset_failures") or [])[:8] if isinstance(value.get("asset_failures"), list) else []:
        if not isinstance(item, dict):
            continue
        kind = item.get("kind")
        if kind not in ("document", "script", "stylesheet", "xhr", "fetch"):
            continue
        entry = {"kind": kind, "url": safe_url(item.get("url", ""))}
        if isinstance(item.get("status"), int) and 100 <= item["status"] <= 599:
            entry["status"] = item["status"]
        error = item.get("error", "")
        if isinstance(error, str) and re.fullmatch(r"(?:net::)?ERR_[A-Z0-9_]+|request_failed", error):
            entry["error"] = error
        failures.append(entry)
    if failures:
        result["asset_failures"] = failures
    return result


def _rendered_dom(page, deadline, diagnostics):
    """Wait for real HTML; a failed JS waiter must not silently end rendering."""
    started = time.monotonic()
    until = min(deadline - 0.5, started + 20)
    try:
        page.wait_for_function(PAGE_READY_SCRIPT, polling=200, timeout=max(1, int((until - time.monotonic()) * 1000)))
    except Exception as error:
        diagnostics["wait_error"] = type(error).__name__
    while True:
        try:
            html = page.content()
            if inspect_html(html, str(page.url))["kind"] != "dynamic_shell":
                diagnostics["wait_state"] = "poll_ready" if diagnostics.get("wait_error") else "ready"
                break
        except Exception as error:
            diagnostics.setdefault("wait_error", type(error).__name__)
            html = None
        if time.monotonic() >= until:
            diagnostics["wait_state"] = "timeout"
            break
        time.sleep(min(0.25, max(0, until - time.monotonic())))
    diagnostics["wait_ms"] = int((time.monotonic() - started) * 1000)
    if html is None:
        raise BrowserRecoveryError("MOVIEPILOT_BROWSER_DOM_UNAVAILABLE")
    return html

# Only token callbacks or standalone verification forms are eligible. Never submit
# a login, email, invitation, purchase or arbitrary business form automatically.
TOKEN_SCRIPT = r"""({token,kind,respKey}) => {
  const names = kind === 'turnstile' ? ['cf-turnstile-response'] : ['g-recaptcha-response','h-captcha-response'];
  const extraNames = ['h-captcha-resp-key','hcaptcha_respkey'];
  const widgets = [...document.querySelectorAll('[data-sitekey]')];
  let applied = false;
  for (const name of names) {
    for (const input of document.getElementsByName(name)) {
      input.value = token;
      input.dispatchEvent(new Event('input', {bubbles:true}));
      input.dispatchEvent(new Event('change', {bubbles:true}));
    }
  }
  if(respKey) for(const name of extraNames) for(const input of document.getElementsByName(name)) input.value=respKey;
  for (const widget of widgets) {
    const callback = widget.getAttribute('data-callback');
    if (callback && /^[A-Za-z_$][\w$]*$/.test(callback) && typeof window[callback] === 'function') {
      const form = widget.closest('form');
      if (form && [...form.elements].some(x => /password|email|username|invite|buy|purchase/i.test(x.name || x.type || ''))) continue;
      window[callback](token,respKey); applied = true;
    }
  }
  if (applied) return true;
  for (const form of document.forms) {
    const action = new URL(form.action || location.href, location.href);
    if (action.origin !== location.origin || !/captcha|challenge|verify|verification|security/i.test(action.pathname)) continue;
    const fields = [...form.elements].filter(x => x.name && !['submit','button'].includes(x.type));
    if (!fields.some(x => names.includes(x.name)) && !form.querySelector('[data-sitekey]')) continue;
    if (fields.some(x => !names.includes(x.name) && !extraNames.includes(x.name) && !/^(?:_?csrf(?:_token)?|csrfmiddlewaretoken|__RequestVerificationToken|_?token|xsrf[-_]token|nonce|timestamp|redirect|return_?url)$/i.test(x.name))) continue;
    for(const name of names) {let input=form.querySelector(`[name="${name}"]`);if(!input){input=document.createElement('input');input.type='hidden';input.name=name;form.appendChild(input)}input.value=token;}
    if(respKey) {for(const input of form.querySelectorAll('[name="h-captcha-resp-key"],[name="hcaptcha_respkey"]')) input.value=respKey;}
    form.requestSubmit(); return true;
  }
  return false;
}"""

TWO_FACTOR_SCRIPT = r"""() => {
  const route=/(?:^|\/)(?:take2fa\.php|2fa(?:\.php)?|two[-_]factor[-_]challenge)\/?$/i;
  if (route.test(decodeURIComponent(location.pathname))) return true;
  return [...document.forms].some(form=>{
    if (form.closest('[hidden]')) return false;
    const fields=[...form.querySelectorAll('input:not([type="hidden"]):not([type="submit"]):not([type="button"]):not([disabled])')];
    if (!fields.length) return false;
    try {
      const target=new URL(form.getAttribute('action')||location.href,location.href);
      return target.origin===location.origin&&route.test(decodeURIComponent(target.pathname));
    } catch {return false;}
  });
}"""

PAGE_READY_SCRIPT = r"""() => {
  if (TWO_FACTOR_CALLBACK()) return true;
  if (/(?:^|\/)(?:login|log-in|signin|sign-in|sign_in|takelogin)(?:\.php)?(?:\/|$)/i.test(location.pathname)) return true;
  if (document.querySelector('input[type="password"], form[action*="takelogin.php"]')) return true;
  const clone = document.body?.cloneNode(true); if (!clone) return false;
  clone.querySelectorAll('script,style,noscript,template,[hidden],#app-boot').forEach(node=>node.remove());
  const text = (clone.textContent||'').replace(/\s+/g,' ').trim();
  const content = text.replace(document.title,'').trim();
  if (!content || /^(?:正在加载|加载中|载入中|loading|please wait)[\s.…!！。]*$/i.test(content)) return false;
  return !!clone.querySelector('table,form,nav a,main a,[role="table"],#info_block') || content.length > 80;
}""".replace("TWO_FACTOR_CALLBACK", "(" + TWO_FACTOR_SCRIPT + ")")

FUNCTION_BODY = r"""async ({page, context: c}) => {
  const deadline = Date.now() + c.timeout * 1000;
  const left = () => Math.max(1, deadline - Date.now());
  const content = async () => {while(Date.now()<deadline){try{return await page.content()}catch(error){await new Promise(resolve=>setTimeout(resolve,Math.min(100,left())))}}throw new Error('BROWSER_NAVIGATION_TIMEOUT')};
  const cloudflare = /just a moment|checking your browser|cf-browser-verification|attention required! \| cloudflare|\b_cf_chl_opt\s*=|\/cdn-cgi\/challenge-platform\/[^\s"'<>]*orchestrate\/|__cf_chl_rt_tk/i;
  const otherChallenge = /safelinechallenge|safeline-challenge|sl-challenge|sl_challenge|__jsl_clearance|acw_sc__v2|<title[^>]*>[^<]*(?:人机验证|人机校验|安全验证|verify you are human)/i;
  const blocked = html => cloudflare.test(html) || otherChallenge.test(html) ||
    (c.markers||[]).some(marker=>html.toLowerCase().includes(marker.toLowerCase()));
  const needsTwoFactor = () => page.evaluate(TWO_FACTOR_CALLBACK);
  if (c.proxyAuth) await page.authenticate(c.proxyAuth);
  if (c.ua) await page.setUserAgent(c.ua);
  const headers = Object.fromEntries(Object.entries(c.headers).filter(([name]) => !['cookie','user-agent','host','content-length','connection'].includes(name.toLowerCase())));
  const referer = Object.entries(headers).find(([name])=>name.toLowerCase()==='referer')?.[1];
  const targetOrigin = new URL(c.url).origin;
  await page.setRequestInterception(true);
  page.on('request',request => {
    if(request.isInterceptResolutionHandled && request.isInterceptResolutionHandled()) return;
    const scoped = {...request.headers()};
    try {if(new URL(request.url()).origin === targetOrigin) Object.assign(scoped,headers);} catch(error) {}
    request.continue({headers:scoped}).catch(()=>{});
  });
  if (c.cookies.length) await page.setCookie(...c.cookies);
  let response;
  const diagnostics={engine:'browserless',page_errors:0,asset_failures:[],referer_state:referer?'applied':'absent'};
  if (c.render) {
    page.on('response',r=>{
      if(r.request().isNavigationRequest() && r.frame()===page.mainFrame()) response=r;
      const kind=r.request().resourceType();
      if(r.status()>=400 && ['document','script','stylesheet','xhr','fetch'].includes(kind) && diagnostics.asset_failures.length<8) diagnostics.asset_failures.push({kind,url:r.url(),status:r.status()});
    });
    page.on('requestfailed',r=>{
      const kind=r.resourceType();
      if(['document','script','stylesheet','xhr','fetch'].includes(kind) && diagnostics.asset_failures.length<8){
        const match=String(r.failure()?.errorText||'').match(/net::ERR_[A-Z0-9_]+/);
        diagnostics.asset_failures.push({kind,url:r.url(),error:match?match[0]:'request_failed'});
      }
    });
    page.on('pageerror',()=>{diagnostics.page_errors++;});
  }
  const navigation = {waitUntil:'domcontentloaded', timeout:left()};
  if (referer) navigation.referer=referer;
  response = await page.goto(c.method === 'GET' ? c.url : new URL(c.url).origin, navigation);
  if (c.token) {
    const navigation = page.waitForNavigation({waitUntil:'domcontentloaded',timeout:Math.min(left(),5000)}).catch(() => null);
    let applied = false; const applyDeadline=Math.min(deadline,Date.now()+3000);
    do {applied=await page.evaluate(TOKEN_CALLBACK,{token:c.token,kind:c.kind,respKey:c.respKey});if(!applied)await new Promise(resolve=>setTimeout(resolve,Math.min(200,left())));}while(!applied&&Date.now()<applyDeadline);
    if (!applied) return {error:'TOKEN_APPLICATION_UNSUPPORTED'};
    await navigation;
  }
  let html = await content();
  while (blocked(html) && !await needsTwoFactor() && Date.now() < deadline) {
    await new Promise(resolve => setTimeout(resolve, Math.min(1000, left())));
    html = await content();
  }
  let status = response ? response.status() : 200;
  let url = page.url();
  let contentType = 'text/html; charset=utf-8';
  if (blocked(html) && !await needsTwoFactor()) return {data:{body:html,status:403,url,contentType,cookies:await page.cookies(),ua:await page.evaluate(() => navigator.userAgent)},type:'application/json'};
  if (c.render) {
    const waiting=Date.now();
    try {await page.waitForFunction(PAGE_READY_CALLBACK,{polling:200,timeout:Math.max(1,Math.min(left()-500,20000))});}
    catch(error){diagnostics.wait_error=['TimeoutError','TypeError','Error'].includes(error?.name)?error.name:'OtherError';}
    diagnostics.wait_ms=Date.now()-waiting;
    diagnostics.wait_state=await page.evaluate(PAGE_READY_CALLBACK)?'ready':'timeout';
    html = await content(); url = page.url(); status = response ? response.status() : status;
    return {data:{body:html,status,url,contentType,cookies:await page.cookies(),ua:await page.evaluate(() => navigator.userAgent),diagnostics},type:'application/json'};
  }
  if (c.method !== 'GET' || !blocked(html)) {
    const result = await page.evaluate(async ({url,method,headers,body,timeout}) => {
      const controller = new AbortController(); const timer=setTimeout(()=>controller.abort(),timeout);
      try {const r = await fetch(url,{method,headers,body,credentials:'include',signal:controller.signal});
        return {body:await r.text(),status:r.status,url:r.url,contentType:r.headers.get('content-type')};
      } finally {clearTimeout(timer);}
    },{url:c.url,method:c.method,headers,body:c.body,timeout:left()});
    if (c.token || c.method !== 'GET' || /json/i.test(result.contentType || '') || result.status >= 400 || blocked(result.body)) html = result.body;
    status = result.status; url = result.url; contentType = result.contentType;
  }
  return {data:{body:html,status,url,contentType,cookies:await page.cookies(),ua:await page.evaluate(() => navigator.userAgent)},type:'application/json'};
}""".replace("TOKEN_CALLBACK", TOKEN_SCRIPT).replace("PAGE_READY_CALLBACK", PAGE_READY_SCRIPT).replace("TWO_FACTOR_CALLBACK", "(" + TWO_FACTOR_SCRIPT + ")")


def browserless_function(version="v2"):
    return ("module.exports = " if version == "v1" else "export default ") + FUNCTION_BODY + ";"


def browser_proxy(proxy):
    if not proxy:
        return None
    parsed = urlsplit(proxy)
    result = {"server": f"{parsed.scheme}://{parsed.hostname}:{parsed.port}"}
    if parsed.username:
        from urllib.parse import unquote
        result.update(username=unquote(parsed.username), password=unquote(parsed.password or ""))
    return result


def _setting(name, default=None):
    for module in ("app.sdk.config", "app.core.config"):
        try:
            return getattr(importlib.import_module(module).settings, name, default)
        except ImportError:
            continue
    return default


def _cookie_list(cookies, url):
    return [{"name": name.strip(), "value": value.strip(), "url": url}
            for part in (cookies or "").split(";") if "=" in part
            for name, value in [part.split("=", 1)] if name.strip()]


def _flaresolverr_page(url, cookies, proxy, timeout, service_call, render=False):
    started = time.monotonic()
    base = str(_setting("FLARESOLVERR_URL", "") or "").rstrip("/")
    if not base or service_call is None:
        raise BrowserRecoveryError("MOVIEPILOT_FLARESOLVERR_UNAVAILABLE")
    parsed = urlsplit(base)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise BrowserRecoveryError("MOVIEPILOT_FLARESOLVERR_URL_INVALID")
    endpoint = base if base.endswith("/v1") else base + "/v1"
    payload = {"cmd": "request.get", "url": url, "maxTimeout": int(timeout) * 1000,
               "cookies": [{"name": cookie["name"], "value": cookie["value"], "path": "/",
                            "secure": urlsplit(url).scheme == "https" or cookie["name"].startswith(("__Secure-", "__Host-"))}
                           for cookie in _cookie_list(cookies, url)]}
    if render:
        payload["waitInSeconds"] = max(0, min(10, int(timeout) - 2))
    session_id = None
    try:
        config = browser_proxy(proxy)
        if config:
            fs_proxy = {"url": config["server"]}
            if config.get("username"):
                fs_proxy.update(username=config["username"], password=config["password"])
                session_id = str(uuid.uuid4())
                created = service_call(endpoint, {"cmd": "sessions.create", "session": session_id, "proxy": fs_proxy})
                if created.get("status") != "ok":
                    raise BrowserRecoveryError("MOVIEPILOT_FLARESOLVERR_SESSION_FAILED")
                payload["session"] = session_id
            else:
                payload["proxy"] = fs_proxy
        data = service_call(endpoint, payload)
        solution = data.get("solution") or {}
        if data.get("status") != "ok":
            raise BrowserRecoveryError("MOVIEPILOT_FLARESOLVERR_FAILED")
        result = {"body": solution.get("response"), "status": solution.get("status", 200), "url": solution.get("url") or url,
                  "cookies": solution.get("cookies") or [], "ua": solution.get("userAgent") or "",
                  "status_source": "flaresolverr_reported"}
        if render:
            shell = inspect_html(result.get("body") or "", result["url"])["kind"] == "dynamic_shell"
            result["diagnostics"] = {"engine": "flaresolverr", "wait_state": "shell_after_service_wait" if shell else "service_wait",
                                     "requested_wait_ms": payload["waitInSeconds"] * 1000,
                                     "elapsed_ms": int((time.monotonic() - started) * 1000),
                                     "input_cookie_count": len(payload["cookies"]),
                                     "returned_cookie_count": len(result["cookies"])}
        return result
    finally:
        if session_id:
            try:
                service_call(endpoint, {"cmd": "sessions.destroy", "session": session_id}, cleanup=True)
            except Exception:
                pass


def moviepilot_page(url, cookies, ua, proxy, timeout, *, token=None, kind=None, service_call=None, markers=(), resp_key=None, render=False, referer=""):
    if not token and str(_setting("BROWSER_EMULATION", "cloakbrowser")).lower() == "flaresolverr":
        result = _flaresolverr_page(url, cookies, proxy, timeout, service_call, render=render)
        if render:
            # The official API declares custom headers deprecated and unused.
            result.setdefault("diagnostics", {})["referer_state"] = "unsupported" if referer else "absent"
        return result
    launcher = None
    for module, attribute in (("app.sdk.browser", "launch_browser_context"),
                              ("app.helper.browser", "launch_browser_context"), ("cloakbrowser", "launch_context")):
        try:
            launcher = getattr(importlib.import_module(module), attribute)
            break
        except (ImportError, AttributeError):
            continue
    if launcher is None:
        raise BrowserRecoveryError("MOVIEPILOT_BROWSER_UNAVAILABLE")
    deadline = time.monotonic() + timeout
    context = page = None
    try:
        context = launcher(headless=True, user_agent=ua or None, proxy=browser_proxy(proxy),
                           humanize=_setting("CLOAKBROWSER_HUMANIZE", True),
                           human_preset=_setting("CLOAKBROWSER_HUMAN_PRESET", "default"))
        # Domain-scoped cookies, not a global Cookie header on third-party resources.
        if cookies:
            context.add_cookies(_cookie_list(cookies, url))
        page = context.new_page()
        navigations = []
        diagnostics = {"engine": "moviepilot_browser", "launcher": module, "page_errors": 0, "asset_failures": [],
                       "referer_state": "applied" if referer else "absent"}
        if render:
            def document_response(event):
                if event.request.is_navigation_request() and event.frame == page.main_frame:
                    navigations[:] = [event]
                if event.status >= 400 and event.request.resource_type in ("document", "script", "stylesheet", "xhr", "fetch") and len(diagnostics["asset_failures"]) < 8:
                    diagnostics["asset_failures"].append({"kind": event.request.resource_type, "url": event.url, "status": event.status})
            def failed_request(request):
                if request.resource_type in ("document", "script", "stylesheet", "xhr", "fetch") and len(diagnostics["asset_failures"]) < 8:
                    match = re.search(r"net::ERR_[A-Z0-9_]+", str(request.failure or ""))
                    diagnostics["asset_failures"].append({"kind": request.resource_type, "url": request.url, "error": match.group(0) if match else "request_failed"})
            def page_error(_error):
                diagnostics["page_errors"] += 1
            page.on("response", document_response)
            page.on("requestfailed", failed_request)
            page.on("pageerror", page_error)
        navigation_options = {"wait_until": "domcontentloaded", "timeout": int(timeout * 1000)}
        if referer:
            navigation_options["referer"] = referer
        navigation = page.goto(url, **navigation_options)
        if token:
            applied = False
            application_deadline = min(deadline, time.monotonic() + 3)
            while time.monotonic() < application_deadline and not applied:
                applied = page.evaluate(TOKEN_SCRIPT, {"token": token, "kind": kind, "respKey": resp_key})
                if not applied:
                    time.sleep(min(0.2, max(0, application_deadline - time.monotonic())))
            if not applied:
                return {"error": "TOKEN_APPLICATION_UNSUPPORTED"}
        if token:
            time.sleep(min(1, max(0, deadline - time.monotonic())))
        html = None
        import requests
        while time.monotonic() < deadline:
            try:
                html = page.content()
            except Exception:
                time.sleep(min(0.2, max(0, deadline - time.monotonic())))
                continue
            response = requests.Response()
            response.status_code = 200
            response.url = str(page.url)
            response._content = html.encode("utf-8")
            response.encoding = "utf-8"
            if token or not challenge_info(response, markers):
                break
            time.sleep(min(1, max(0, deadline - time.monotonic())))
        if html is None:
            return {"error": "MOVIEPILOT_BROWSER_NAVIGATION_TIMEOUT"}
        if not token and challenge_info(response, markers):
            return {"body": html, "status": 403, "url": str(page.url), "cookies": context.cookies(), "ua": page.evaluate("() => navigator.userAgent")}
        if render:
            html = _rendered_dom(page, deadline, diagnostics)
            status = getattr(navigations[-1] if navigations else navigation, "status", 200)
            return {"body": html, "status": status if isinstance(status, int) else 200,
                    "url": str(page.url), "contentType": "text/html; charset=utf-8",
                    "cookies": context.cookies(), "ua": page.evaluate("() => navigator.userAgent"),
                    "diagnostics": safe_browser_diagnostics(diagnostics)}
        fetched = page.evaluate("""async ({url,timeout}) => {const controller=new AbortController();const timer=setTimeout(()=>controller.abort(),timeout);try {const r=await fetch(url,{credentials:'include',signal:controller.signal});return {body:await r.text(),status:r.status,url:r.url,contentType:r.headers.get('content-type')};}finally{clearTimeout(timer)}}""",
                                {"url": url, "timeout": max(1, int((deadline - time.monotonic()) * 1000))})
        if isinstance(fetched, dict) and isinstance(fetched.get("body"), str):
            if token or fetched.get("status", 0) >= 400 or "json" in (fetched.get("contentType") or "").lower():
                html = fetched["body"]
            return {**fetched, "body": html, "cookies": context.cookies(), "ua": page.evaluate("() => navigator.userAgent")}
        return {"body": html, "status": 200, "url": str(page.url), "contentType": "text/html; charset=utf-8", "cookies": context.cookies(), "ua": page.evaluate("() => navigator.userAgent")}

    finally:
        try:
            if page is not None:
                page.close()
        except Exception:
            pass
        finally:
            if context is not None:
                try:
                    context.close()
                except Exception:
                    pass


def browserless_request(base_url, token, request, version, proxy):
    """Build the documented Function API call, including original login cookies."""
    parsed = urlsplit(str(base_url).strip())
    if parsed.scheme not in ("http", "https", "ws", "wss") or not parsed.hostname or parsed.username or parsed.password or parsed.fragment:
        raise BrowserRecoveryError("BROWSERLESS_URL_INVALID")
    if parsed.hostname.lower() in ("browserless.io", "www.browserless.io", "account.browserless.io", "docs.browserless.io"):
        raise BrowserRecoveryError("BROWSERLESS_USE_SERVICE_ENDPOINT_NOT_WEBSITE")
    path = parsed.path.rstrip("/")
    # Users may paste the same browser connection address used by MP. Function
    # calls need HTTP(S); V2 /chromium and /chrome CDP routes map to /function.
    if version == "v2" and path in ("/chromium", "/chrome", "/chromium/function", "/chrome/function"):
        path = ""
    if not path.endswith("/function"):
        path += "/function"
    query = dict(parse_qsl(parsed.query, keep_blank_values=True))
    if token:
        query["token"] = token
    context = dict(request)
    if proxy:
        config = browser_proxy(proxy)
        launch = json.loads(query.get("launch", "{}"))
        launch.setdefault("args", []).append("--proxy-server=" + config["server"])
        query["launch"] = json.dumps(launch, separators=(",", ":"))
        if config.get("username"):
            context["proxyAuth"] = {"username": config["username"], "password": config["password"]}
    scheme = {"ws": "http", "wss": "https"}.get(parsed.scheme, parsed.scheme)
    endpoint = urlunsplit((scheme, parsed.netloc, path, urlencode(query), ""))
    return endpoint, {"code": browserless_function(version), "context": context}
