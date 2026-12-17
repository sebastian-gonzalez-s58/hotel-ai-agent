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
    if origin == "menudigitalonline.com" or origin.endswith(".menudigitalonline.com"):
        return host == "menudigitalonline.com" or host.endswith(".menudigitalonline.com")
    return host == origin or host.endswith("." + origin) or "www."+host == origin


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
            if not self.allowed(host) or (kind=="document" and
                    (request.frame.parent_frame or request.url != urldefrag(self.url).url)):
                return route.abort()
            if request.url not in self.cache:
                self.left -= 1
                final,data,headers = public_get(request.url, min(3*1024*1024,self.budget),allowed=self.allowed)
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
                output["content-security-policy"]=(
                    "default-src 'none'; script-src https: 'unsafe-inline'; style-src https: 'unsafe-inline'; "
                    "connect-src https:; base-uri 'none'; object-src 'none'; frame-src 'none'; "
                    "worker-src 'none'; form-action 'none'; img-src data:; font-src 'none'")
            if headers.get("Access-Control-Allow-Origin"):
                output["access-control-allow-origin"]=headers.get("Access-Control-Allow-Origin")
            if kind in ("xhr","fetch") and "json" in mime:
                origin=urlsplit(self.url)
                if (host==origin.hostname or output.get('access-control-allow-origin') in
                        ("*", "https://"+origin.netloc)):
                    self.responses[parts.path]=data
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
                "dom.ipc.processCount.webIsolated":1,"browser.cache.disk.enable":False,
                "browser.cache.memory.enable":False,"browser.sessionhistory.max_total_viewers":0,
                "javascript.options.mem.max":64,"image.animation_mode":"none","webgl.disabled":True})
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
        page.goto(self.url,wait_until="domcontentloaded",timeout=25000)
        # Do not use networkidle: some public storefronts poll or use analytics.
        start=time.monotonic()
        last=""
        while time.monotonic()-start<7:
            page.wait_for_timeout(240)
            if any("/all-items/" in k for k in self.responses) and any("/all-aggregates/" in k for k in self.responses):
                return
            text=page.locator("body").evaluate("el=>el.innerText.slice(0,45001)")
            if len(text)>MAX_TEXT:
                raise ValueError("Menú demasiado largo. Importa sus secciones por separado.")
            if len(text)>35 and last==text and time.monotonic()-start>1.3:
                break
            last=text

    def section(self,page,title):
        # Only read the public product data already requested by this menu.
        if self.host=="menudigitalonline.com" or self.host.endswith(".menudigitalonline.com"):
            for path,data in self.responses.items():
                if "/all-items/" in path:
                    supplements=self.responses.get(path.replace("/all-items/","/all-aggregates/"),b"[]")
                    rows=menu_rows(json.loads(data),json.loads(supplements))
                    if rows:
                        return {"title":title,"rows":rows}
        text=page.locator("body").evaluate("el=>el.innerText.slice(0,45001)").strip()
        if (len(text)<12 or len(text)>MAX_TEXT or page.locator('input[type=password]').count()
                or re.search(r"enable javascript|verify you are human|just a moment\.\.\.",text,re.I)):
            raise ValueError("No se pudo leer "+title+". Sube el archivo de esa sección.")
        return {"title":title,"text":text}

    def visit(self,page):
        self.navigate(page,self.url)
        anchors=page.locator("a[href]").evaluate_all("""nodes=>nodes.slice(0,150).map(a=>
            [a.href.slice(0,2049),(a.querySelector('h1,h2,h3,h4')?.innerText||'').slice(0,80),a.innerText.slice(0,500)])""")
        links={}
        for link,name,label in anchors:
            if not re.search(r"ver men[uú]|show menu|view menu|ver carta|see menu",label,re.I):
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
            if not item.get('active'):
                continue
            variants=[v for v in item.get('variations',[]) if v.get('active')]
            base=min(money(v['price']) for v in variants) if variants else money(item['local_price'])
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
                             price=str(base),status="disponible",variants=len(options),options=options,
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
