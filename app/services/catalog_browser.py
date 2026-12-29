"""Single-use catalog reader. No user session, browser network or app credentials."""
import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit, urldefrag

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from catalog_urls import public_get, public_parts, MAX_TEXT
else:
    from .catalog_urls import public_get, public_parts, MAX_TEXT


def allowed_host(origin, host):
    return (host == origin or host.endswith("."+origin)
            or (origin.endswith("."+host) and "." in host))


UNAVAILABLE = ("El navegador del importador no está disponible. "
               "Sube el archivo directamente o avisa a soporte.")
PAGE_FAILED = ("La página no se pudo cargar en el navegador. "
               "Comprueba que abra sin iniciar sesión o sube el archivo.")
PAGE_TIMEOUT = "La página tardó demasiado en abrir. Prueba una sección o sube el archivo."
ACCESS_REQUIRED = ("El sitio pide autorización. Usa un enlace que se pueda abrir "
                   "sin iniciar sesión o sube el archivo.")


class Reader:
    def __init__(self, url, debug=False):
        self.host = public_parts(url)[0]
        self.url = url
        self.cache = {}
        self.budget = 12*1024*1024
        self.left = 110
        self.responses = {}
        self.document_error = None
        self.ready = False
        self.debug = debug

    def allowed(self, host):
        return allowed_host(self.host, host)

    def serve(self, route):
        request = route.request
        kind = request.resource_type
        try:
            if (request.method != "GET" or kind not in {"document", "script", "xhr", "fetch", "stylesheet"}
                    or self.left<=0 or self.budget<=0):
                return route.abort()
            host, parts = public_parts(request.url)
            if (kind=="document" and
                    (request.frame.parent_frame or request.url != urldefrag(self.url).url)):
                return route.abort()
            if request.url not in self.cache:
                self.left -= 1
                final,data,headers = public_get(request.url, min(3*1024*1024,self.budget))
                self.budget -= len(data)
                if final!=request.url:
                    raise ValueError("Redirección de recurso")
                self.cache[request.url]=(data,headers)
            data,headers=self.cache[request.url]
            mime=headers.get_content_type()
            if self.debug:
                print(kind, parts.path[:90],mime,len(data),file=sys.stderr)
            output={"content-type":headers.get("Content-Type","text/plain"),"cache-control":"no-store"}
            if kind=="document":
                if mime not in ("text/html","application/xhtml+xml"):
                    return route.abort()
                # Preserve the site's own policy. The additional policy limits
                # network destinations without breaking runtime JS templates.
                origin_policy = headers.get("Content-Security-Policy")
                output["content-security-policy"]=(origin_policy+", " if origin_policy else "") + (
                    "default-src 'none'; script-src https: 'unsafe-inline' 'unsafe-eval'; style-src https: 'unsafe-inline'; "
                    "connect-src https:; base-uri 'none'; object-src 'none'; frame-src 'none'; "
                    "worker-src 'none'; form-action 'none'; img-src data:; font-src 'none'")
            if headers.get("Access-Control-Allow-Origin"):
                output["access-control-allow-origin"]=headers.get("Access-Control-Allow-Origin")
            if kind in ("xhr","fetch") and "json" in mime:
                origin=urlsplit(self.url)
                if (host==origin.hostname or output.get('access-control-allow-origin') in
                        ("*", "https://"+origin.netloc)):
                    self.responses[request.url]=data
            return route.fulfill(status=200,headers=output,body=data)
        except Exception as exc:
            # A failed script, stylesheet or analytics request must not hide a usable menu.
            if kind == "document" and request.url == urldefrag(self.url).url:
                if isinstance(exc, ValueError) and re.search(r"HTTP (401|403)\b", str(exc)):
                    self.document_error = ACCESS_REQUIRED
                elif isinstance(exc, TimeoutError):
                    self.document_error = PAGE_TIMEOUT
            if self.debug:
                print(kind,"blocked",type(exc).__name__,file=sys.stderr)
            return route.abort()

    def read(self, *, check=False):
        try:
            return self._read(check)
        except Exception as exc:
            # Browser exceptions can include signed URLs, cookies or parts of the page.
            if not self.ready:
                raise ValueError(UNAVAILABLE) from None
            if self.document_error:
                raise ValueError(self.document_error) from None
            if isinstance(exc, ValueError):
                raise
            if type(exc).__name__ == "TimeoutError":
                raise ValueError(PAGE_TIMEOUT) from None
            raise ValueError(PAGE_FAILED) from None

    def _read(self, check):
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            browser=pw.firefox.launch(headless=True,timeout=10000,
                proxy={"server":"http://127.0.0.1:1"},firefox_user_prefs={
                "network.proxy.allow_hijacking_localhost":True,"network.dns.disablePrefetch":True,
                "network.prefetch-next":False,"network.trr.mode":5,"media.peerconnection.enabled":False,
                "network.http.speculative-parallel-limit":0,"dom.ipc.processCount":1,
                "dom.ipc.processCount.webIsolated":1,"dom.ipc.processPrelaunch.enabled":False,
                "gfx.webrender.all":False,"browser.sessionhistory.max_entries":2,
                "browser.cache.disk.enable":False,
                "browser.cache.memory.enable":False,"browser.sessionhistory.max_total_viewers":0,
                "javascript.options.mem.max":192,"image.animation_mode":"none","webgl.disabled":True})
            try:
                ctx=browser.new_context(service_workers="block",accept_downloads=False,locale="es-MX")
                ctx.route("**/*",self.serve)
                ctx.route_web_socket("**/*",lambda ws:ws.close())
                page=ctx.new_page()
                ctx.on("page",lambda other:other.close() if other!=page else None)
                page.set_default_timeout(12000)
                page.on("dialog",lambda dlg:dlg.dismiss())
                if check:
                    if page.evaluate("() => 6 * 7") != 42:
                        raise RuntimeError("Browser startup check failed")
                    return
                self.ready = True
                return self.visit(page)
            finally:
                browser.close()

    def navigate(self,page,url):
        self.document_error = None
        parts=urlsplit(url)
        self.url=parts._replace(path=parts.path or "/",netloc=parts.hostname).geturl()
        self.responses={}
        self.cache={u:r for u,r in self.cache.items() if r[1].get_content_type() in ("application/javascript","text/javascript","text/css")}
        page.goto(self.url,wait_until="domcontentloaded",timeout=25000)
        # Allow hydration and lazy-loaded products without waiting for analytics.
        start = time.monotonic()
        last = None
        stable = 0
        while time.monotonic()-start < 8:
            page.wait_for_timeout(300)
            text, bottom = page.evaluate("""() => {
                const el = document.scrollingElement || document.documentElement;
                const end = el.scrollTop + innerHeight >= el.scrollHeight - 2;
                if (!end) window.scrollBy(0, innerHeight * 0.9);
                return [document.body?.innerText.slice(0,45001) || '',end];
            }""")
            if len(text) > MAX_TEXT:
                raise ValueError("Men\u00fa demasiado largo. Importa sus secciones por separado.")
            current = (text,len(self.responses))
            stable = stable+1 if current == last else 0
            if len(text) >= 12 and stable >= 2:
                if bottom and time.monotonic()-start > (1 if self.responses else 2):
                    return
            last = current

    def section(self,page,title):
        text=page.locator("body").evaluate("el=>el.innerText.slice(0,45001)").strip()
        if page.locator('input[type=password]').count():
            raise ValueError(ACCESS_REQUIRED)
        if re.search(r"verify you are human|just a moment\.\.\.",text,re.I):
            raise ValueError("La página exige una verificación manual. Sube el archivo directamente.")
        if len(text)<12 or len(text)>MAX_TEXT or re.search(r"enable javascript",text,re.I):
            raise ValueError("No se pudo leer "+title+". Sube el archivo de esa secci\u00f3n.")
        embedded = page.locator('script[type="application/ld+json"],script[type="application/json"]').evaluate_all(
            "nodes=>nodes.slice(0,12).map(n=>n.textContent).filter(s=>s && s.length<=250000)")
        documents = []
        for payload in [*self.responses.values(), *embedded]:
            try:
                value = json.loads(payload, parse_float=str)
            except (ValueError, RecursionError, UnicodeError):
                continue
            if isinstance(value,(dict,list)) and value:
                documents.append(value)
        # Read only the references. Network requests for images stay blocked in Playwright.
        photos = page.locator("img").evaluate_all("""nodes => nodes.slice(0,500).flatMap(img => {
            const src = img.dataset.src || img.getAttribute('src');
            if (!src || src.length > 2048 || src.startsWith('data:')) return [];
            const card = img.closest('article,li,[itemtype*="Product"]');
            const heads = card?.querySelectorAll('h1,h2,h3,h4,[itemprop=name]');
            const heading = card?.querySelectorAll('img').length === 1 && heads?.length === 1
                ? heads[0].innerText : '';
            const label = heading || img.alt;
            return label && label.length <= 200 ? [[label,src]] : [];
        })""")
        return {"title":title,"text":text,"documents":documents,"url":self.url,"photos":photos}

    def visit(self,page):
        self.navigate(page,self.url)
        anchors=page.locator("a[href]").evaluate_all("""nodes=>nodes.slice(0,150).map(a=>
            [a.href.slice(0,2049),(a.querySelector('h1,h2,h3,h4')?.innerText||'').slice(0,80),a.innerText.slice(0,500)])""")
        links={}
        for link,name,label in anchors:
            if not re.search(r"\b(?:ver|abrir|consultar|explorar|show|view|open|see|browse|voir|afficher)\s+(?:(?:el|la|the|le|les)\s+)?(?:men[u\u00fas]+|carta|cat[a\u00e1]log(?:ue|o)?|productos|products|tratamientos|treatments|servicios|services|angebote|carte)\b",label,re.I):
                continue
            try:
                host,_=public_parts(link)
            except ValueError:
                continue
            if self.allowed(host) and urldefrag(link).url!=urldefrag(self.url).url:
                links[link]=name.split(' / ')[0].strip() or "Menú "+str(len(links)+1)
        if not links:
            return [self.section(page,"Página")]
        if len(links)>8:
            raise ValueError("Hay más de 8 secciones. Importa los enlaces por separado.")
        sections=[]
        for link,title in links.items():
            self.navigate(page,link)
            sections.append(self.section(page,title))
        return sections


if __name__=="__main__":
    if sys.argv[1:] == ["--check"]:
        # Run as the same low-privilege account and with the same isolated HOME as a job.
        with tempfile.TemporaryDirectory(prefix="catalog-check-") as home:
            os.environ["HOME"] = home
            Reader("https://check.example/").read(check=True)
        sys.exit(0)
    try:
        data=json.dumps(Reader(json.load(sys.stdin)["url"]).read(),ensure_ascii=False).encode()
        if len(data)>3*1024*1024:
            raise ValueError("Documento demasiado grande.")
        sys.stdout.buffer.write(data)
    except ValueError as exc:
        print(json.dumps({"error":str(exc)[:200]}))
    except Exception:
        print(json.dumps({"error":PAGE_FAILED}))
