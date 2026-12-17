"""Single-use catalog reader. No user session, browser network or app credentials."""
import json
import re
import sys
import time
from decimal import Decimal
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


class Reader:
    def __init__(self, url, debug=False):
        self.host = public_parts(url)[0]
        self.url = url
        self.cache = {}
        self.budget = 12*1024*1024
        self.left = 110
        self.responses = {}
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
            if self.debug:
                print(kind,"blocked",type(exc).__name__,file=sys.stderr)
            return route.abort()

    def read(self):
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
                return self.visit(page)
            finally:
                browser.close()

    def navigate(self,page,url):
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
                if self.responses and stable >= 4 and structured_rows(self.responses.values(),text):
                    return
            last = current

    def section(self,page,title):
        text=page.locator("body").evaluate("el=>el.innerText.slice(0,45001)").strip()
        if (len(text)<12 or len(text)>MAX_TEXT or page.locator('input[type=password]').count()
                or re.search(r"enable javascript|verify you are human|just a moment\.\.\.",text,re.I)):
            raise ValueError("No se pudo leer "+title+". Sube el archivo de esa secci\u00f3n.")
        rows = structured_rows(self.responses.values(), text)
        if rows:
            return {"title":title,"rows":rows}
        return {"title":title,"text":text}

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


def structured_rows(payloads, text):
    """Prefer an unambiguous product list returned to the page. Unknown shapes use visible text."""
    groups, extras, by_id, refs = [], [], {}, set()
    visible = " ".join(text.casefold().split())
    for data in payloads:
        try:
            collection = json.loads(data)
        except (ValueError, RecursionError, UnicodeError):
            continue
        if isinstance(collection, dict):
            collection = next((collection[k] for k in ("categories","products","items","data")
                               if isinstance(collection.get(k), list)), [])
        if not isinstance(collection,list) or not collection or not all(isinstance(x,dict) for x in collection):
            continue
        if all("name" in c and isinstance(c.get("items",c.get("products")),list) for c in collection):
            groups.extend({"name": c["name"], "items": c.get("items",c.get("products"))} for c in collection)
        elif all("id" in x and "name" in x and ("price" in x or "local_price" in x) for x in collection):
            extras.extend(collection)
    if not groups:
        return []
    for group in groups:
        for item in group["items"]:
            if not isinstance(item,dict) or not {"name","id"} <= item.keys():
                return []
            if not item.get("active",True):
                continue
            if not ("price" in item or "local_price" in item) or not re.fullmatch(r"[\w.-]{1,99}",str(item["id"])):
                return []
            if any(item.get(k) for k in ("modifiers","options","optionGroups","sizes")):
                return []
            if str(item["id"]) in by_id or len(by_id)>=500:
                return []
            by_id[str(item["id"])] = " ".join(str(item["name"]).casefold().split())
            if isinstance(item.get("aggregates"),list):
                refs.update(str(r) for r in item["aggregates"])
    # A page can fetch recommendations or unrelated inventories. Only trust
    # a collection corroborated by the rendered product names.
    if not by_id or sum(bool(name) and name in visible for name in by_id.values()) < min(len(by_id), 3):
        return []
    related=[x for x in extras if str(x["id"]) in refs]
    if len(related)!=len(refs):
        raise ValueError("Faltan detalles de los extras. Prueba el enlace de la secci\u00f3n.")
    try:
        return menu_rows(groups, related)
    except (KeyError, TypeError, ArithmeticError):
        return []


def money(value):
    amount=Decimal(str(value))
    if not amount.is_finite() or not 0<=amount<100000000 or amount.as_tuple().exponent < -2:
        raise ValueError("Revisa el precio del menú de origen.")
    return amount


def menu_rows(categories, supplements):
    extras={str(x['id']):x for x in supplements}
    rows=[]
    for category in categories:
        for item in category['items']:
            if not item.get('active', True):
                continue
            variants=[v for v in item.get('variations',item.get('variants',[])) if v.get('active',True)]
            base=min(money(v['price']) for v in variants) if variants else money(item.get('local_price',item.get('price')))
            warnings=[]
            options=[]
            if len({v.get('type') for v in variants})>1:
                warnings.append("Verifica los grupos y recargos de las variantes.")
            for v in variants:
                options.append(dict(group=v.get('type') or "Variante",name=v['name'],
                                    extra=str(money(v['price'])-base),kind="variant"))
            for ref in item.get("aggregates",[]):
                extra=extras.get(str(ref))
                if not extra or extra.get("type")!="standard":
                    raise ValueError("No se obtuvieron todos los extras de "+item['name'][:80]+". Revisa el enlace.")
                options.append(dict(group="Extras",name=extra['name'],extra=str(money(extra['local_price'])),kind="extra"))
            if item.get('local_offer'):
                warnings.append("Oferta sin aplicar: "+str(item['local_offer'])[:40])
            currency=item.get("currency","")
            rows.append(dict(code="I"+str(item['id']),name=item["name"],category=category["name"],
                             description=item.get('description') or item.get('short_description') or "",
                             currency="MXN" if currency in ("MX$","MXN") else currency,
                             price=str(base),status="disponible" if item.get("active") else "",variants=len(options),options=options,
                             sourceWarnings=warnings))
            if len(rows)>500:
                raise ValueError("Máximo 500 filas por importación.")
    return rows


if __name__=="__main__":
    try:
        data=json.dumps(Reader(json.load(sys.stdin)["url"]).read(),ensure_ascii=False).encode()
        if len(data)>3*1024*1024:
            raise ValueError("Documento demasiado grande.")
        sys.stdout.buffer.write(data)
    except ValueError as exc:
        print(json.dumps({"error":str(exc)[:200]}))
    except Exception:
        print(json.dumps({"error":"No se pudo abrir la página interactiva. Prueba el enlace directo de una sección."}))
