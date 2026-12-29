"""Read-only, bounded public catalog sources. Do not forward app credentials or cookies."""
import base64
import http.client
from functools import lru_cache
import ipaddress
import json
import re
import socket
import ssl
import subprocess
import sys
import os
import signal
import tempfile
import time
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import parse_qs, quote, urljoin, urlsplit

MAX_BYTES = 3 * 1024 * 1024
MAX_TEXT = 45000
TYPES = {
    "text/csv": "csv", "text/tab-separated-values": "tsv", "application/json": "json",
    "application/pdf": "pdf", "text/html": "html", "application/xhtml+xml": "html",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "xlsx",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
}


def public_parts(url):
    if not url or len(url) > 2048 or re.search(r"[\s\\\x00-\x1f\x7f]", url):
        raise ValueError("Revisa el enlace. No puede contener espacios.")
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").encode("idna").decode("ascii").lower()
        valid = (parts.scheme == "https" and parts.port in (None, 443)
                 and parts.username is None and "%" not in host and "." in host
                 and all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                         for label in host.split(".")))
    except (ValueError, UnicodeError):
        valid = False
    if not valid or host.endswith((".local", ".internal", ".localhost", ".home.arpa")):
        raise ValueError("Usa una URL HTTPS pública sin usuario, contraseña ni puertos especiales.")
    return host, parts


GOOGLE_SOURCES = {"docs.google.com", "drive.google.com", "drive.usercontent.google.com"}
GOOGLE_ACCESS = "Google solicita acceso. Adjunta el archivo aquí o usa un enlace que abra sin iniciar sesión."
GOOGLE_PREVIEW = ("Google devolvió una vista previa. Pega el enlace directo de Google Docs o Sheets "
                  "o descarga el archivo y adjúntalo aquí.")


def google_download_host(host):
    return host in GOOGLE_SOURCES or host.endswith(".googleusercontent.com")


def sheet_export(url):
    """Resolve public Google share links without replaying browser/session parameters."""
    host, parts = public_parts(url)
    if host not in GOOGLE_SOURCES:
        return url
    query = parse_qs(parts.query)
    resource = query.get("resourcekey", [""])[0]
    if resource and not re.fullmatch(r"[A-Za-z0-9_-]{1,256}", resource):
        raise ValueError("Revisa el enlace compartido de Google.")
    suffix = "&resourcekey=" + resource if resource else ""
    if host != "docs.google.com":
        if re.search(r"/(?:folders|folderview)(?:/|$)", parts.path):
            raise ValueError("Es un enlace a una carpeta de Drive. Comparte el enlace de cada archivo o adjúntalos aquí.")
        match = re.fullmatch(r"/file/(?:u/[0-9]+/)?d/([A-Za-z0-9_-]+)(?:/[^/]*)?/?", parts.path)
        if match:
            file_id = match[1]
        elif re.fullmatch(r"/(?:open|uc|download)/?", parts.path):
            file_id = query.get("id", [""])[0]
        else:
            file_id = ""
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,256}", file_id):
            raise ValueError("Pega el enlace de un archivo de Google Drive o adjúntalo aquí.")
        return "https://drive.google.com/uc?export=download&id=" + file_id + suffix
    match = re.fullmatch(r"/(spreadsheets|document)/(?:u/[0-9]+/)?d/(e/)?([A-Za-z0-9_-]+)(?:/[^/]*)?/?", parts.path)
    if not match:
        raise ValueError("Usa un enlace de Google Docs o Google Sheets o adjunta el archivo.")
    kind, published, file_id = match.groups()
    if kind == "document":
        if published:
            raise ValueError("Pega el enlace de Compartir de Google Docs o adjunta el documento en formato DOCX.")
        return f"https://docs.google.com/document/d/{file_id}/export?format=docx" + suffix
    gid = query.get("gid", parse_qs(parts.fragment).get("gid", [""]))[0]
    if gid and not re.fullmatch(r"[0-9]{1,12}", gid):
        raise ValueError("Revisa la pestaña de Google Sheets.")
    path = f"/e/{file_id}/pub?output=csv&single=true" if published else f"/{file_id}/export?format=csv"
    return "https://docs.google.com/spreadsheets/d" + path + ("&gid=" + gid if gid else "") + suffix


def public_addresses(host):
    addresses = []
    for family, _, _, _, sockaddr in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM):
        addr = ipaddress.ip_address(sockaddr[0])
        if (not addr.is_global or addr.is_multicast or addr.is_reserved or addr.is_loopback
                or addr.is_link_local or addr.is_unspecified or getattr(addr, 'ipv4_mapped', None)
                or (addr.version == 6 and (addr.sixtofour or addr.teredo or
                    addr in ipaddress.ip_network("64:ff9b::/96") or addr in ipaddress.ip_network("64:ff9b:1::/48")))):
            raise ValueError("Solo se admiten destinos públicos.")
        addresses.append((family, sockaddr))
    if not addresses:
        raise ValueError("No se encontró el dominio del enlace.")
    return sorted(addresses, key=lambda pair: pair[0] != socket.AF_INET)


class PublicConnection(http.client.HTTPSConnection):
    def connect(self):
        # Connect to the validated numeric address. TLS still authenticates the URL's hostname.
        for family, address in public_addresses(self.host)[:3]:
            raw = socket.socket(family, socket.SOCK_STREAM)
            raw.settimeout(self.timeout)
            try:
                raw.connect(address)
            except OSError:
                raw.close()
                continue
            self.sock = self._context.wrap_socket(raw, server_hostname=self.host)
            return
        raise ValueError("No fue posible conectar con el sitio.")


class VisibleText(HTMLParser):
    hidden = {"script", "style", "head", "noscript", "template", "svg", "nav", "footer", "iframe", "form"}
    void = {"input", "br", "meta", "img", "source", "link", "hr", "area", "col", "base", "wbr", "track", "embed", "param"}

    def __init__(self):
        super().__init__()
        self.skip = []
        self.lines = []
        self.photos = []
        self.locked = False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "input" and attrs.get("type") == "password":
            self.locked = True
        if tag not in self.void and (tag in self.hidden or "hidden" in attrs or attrs.get("aria-hidden") == "true"):
            self.skip.append(tag)
        if not self.skip and tag in {"p", "br", "div", "li", "tr", "section", "article", "h1", "h2", "h3", "h4"}:
            self.lines.append("\n")
        if tag == "img" and not self.skip and len(self.photos) < 500:
            alt = attrs.get("alt")
            src = attrs.get("data-src") or attrs.get("src")
            if alt and len(alt) <= 200 and src and len(src) <= 2048:
                self.photos.append((alt, src))

    def handle_endtag(self, tag):
        if self.skip and tag == self.skip[-1]:
            self.skip.pop()

    def handle_data(self, data):
        if not self.skip and data.strip():
            self.lines.append(" ".join(data.split()) + " ")


def extract_html(data, charset, photos=None):
    reader = VisibleText()
    reader.feed(data.decode(charset if charset in ("utf-8", "windows-1252", "iso-8859-1") else "utf-8", "replace"))
    reader.close()
    text = "\n".join(line.strip() for line in "".join(reader.lines).splitlines() if line.strip())
    if reader.locked or len(text) < 12 or re.search(r"(enable javascript|habilita javascript|just a moment\.\.\.|verify you are human)", text, re.I):
        raise ValueError("No hay contenido público legible. Si requiere iniciar sesión o JavaScript, sube el archivo o pega el texto.")
    if len(text) > MAX_TEXT:
        raise ValueError("Página demasiado larga. Pega solo la sección del catálogo.")
    if photos is not None:
        photos.extend(reader.photos)
    return text.encode()


@lru_cache(maxsize=1)
def tls():
    return ssl.create_default_context()


def public_get(url, remaining, *, allowed=None, validate_url=None):
    for _ in range(4):
        host, parts = public_parts(url)
        if validate_url is not None and not validate_url(url):
            raise ValueError("El enlace no es una imagen pública.")
        if host == "accounts.google.com":
            raise ValueError(GOOGLE_ACCESS)
        if allowed and not allowed(host):
            raise ValueError("El recurso está fuera del sitio público.")
        target = quote(parts.path or "/", safe="/:@%+!$&'()*,-.;=_~")
        if parts.query:
            target += "?" + quote(parts.query, safe="/?:@%+!$&'()*,-.;=_~")
        conn = PublicConnection(host, timeout=5, context=tls())
        try:
            conn.request("GET", target, headers={"User-Agent":"ChatbotInn-CatalogImport/1.0","Accept-Encoding":"identity"})
            with conn.getresponse() as response:
                if response.status in (301, 302, 303, 307, 308):
                    location = response.getheader("Location")
                    if not location:
                        raise ValueError("La redirección no tiene destino.")
                    url = urljoin(url, location)
                    continue
                if response.status != 200:
                    if google_download_host(host):
                        if response.status in (401, 403):
                            raise ValueError(GOOGLE_ACCESS)
                        if response.status == 404:
                            raise ValueError("Google no encontró el archivo o restringió el acceso. Revisa el enlace o adjunta el archivo.")
                    raise ValueError(f"El sitio respondió HTTP {response.status}. Comprueba que sea público.")
                if response.getheader("Content-Encoding", "identity").lower() != "identity":
                    raise ValueError("Descarga el documento y súbelo como archivo.")
                if response.length is not None and response.length > remaining:
                    raise ValueError("Los documentos superan los 3 MB.")
                data = response.read(remaining+1)
                if len(data)>remaining or not data:
                    raise ValueError("El documento está vacío o supera el límite de 3 MB.")
                mime = response.headers.get_content_type()
                return url, data, response.headers
        finally:
            conn.close()
    raise ValueError("Demasiadas redirecciones. Pega el enlace final.")


def fetch(url, remaining):
    source = sheet_export(url)
    google = urlsplit(source).hostname in GOOGLE_SOURCES
    if google:
        url, data, headers = public_get(source, remaining, allowed=google_download_host)
    else:
        url, data, headers = public_get(source, remaining)
    host, parts = public_parts(url)
    mime = headers.get_content_type()
    ext = TYPES.get(mime)
    if google or host in GOOGLE_SOURCES:
        # Viewers, consent pages and authentication forms are not catalog content.
        if ext == "html" or re.match(rb"(?:\xef\xbb\xbf)?\s*<(?:!doctype html|html|head|form|script)\b", data, re.I):
            if re.search(rb"""type\s*=\s*["']?password|id=["'](?:identifierId|gaia_loginform)|accounts\.google\.com/ServiceLogin""", data, re.I):
                raise ValueError(GOOGLE_ACCESS)
            raise ValueError(GOOGLE_PREVIEW)
        if mime in ("application/octet-stream", "text/plain", "application/vnd.ms-excel"):
            if source.startswith("https://docs.google.com/spreadsheets/"):
                ext = "csv"
            elif source.startswith("https://docs.google.com/document/") and data.startswith(b"PK\x03\x04"):
                ext = "docx"
            elif data.startswith(b"%PDF-"):
                ext = "pdf"
    if not ext and mime in ("application/octet-stream", "text/plain", "application/vnd.ms-excel"):
        ext = (headers.get_filename() or parts.path).rsplit(".",1)[-1].lower()
        if ext not in ("csv","tsv","json","txt","xlsx","docx","pdf"):
            ext = "txt" if mime=="text/plain" else None
    if ext == "html":
        photos = []
        try:
            text = extract_html(data, headers.get_content_charset(), photos)
        except ValueError:
            if b"<script" not in data.lower() or re.search(rb"(?i)type=[\"']?password|verify you are human|just a moment\.\.\.",data):
                raise
            text=b""
        if re.search(rb"<script\b",data,re.I):
            return "browser",url.encode(),len(data)
        if photos:
            section = dict(text=text.decode(), photos=photos, url=url)
            return "html-photos",json.dumps(section,ensure_ascii=False).encode(),len(data)
        return "txt",text,len(data)
    if not ext:
        if google:
            raise ValueError("Formato de Google Drive no compatible. Adjunta un PDF con texto, DOCX, XLSX, CSV, TXT o JSON.")
        raise ValueError("Formato no compatible. Usa una página web, un PDF con texto o una tabla.")
    return ext,data,len(data)


def read_pdf(data):
    from io import BytesIO
    from pypdf import PdfReader
    reader = PdfReader(BytesIO(data))
    if reader.is_encrypted or not 1 <= len(reader.pages) <= 30:
        raise ValueError("Usa un PDF sin contraseña de hasta 30 páginas.")
    text = ""
    for page in reader.pages:
        text += page.extract_text() + "\n"
        if len(text)>MAX_TEXT:
            raise ValueError("Divide el PDF en secciones más cortas.")
    if not text.strip():
        raise ValueError("El PDF no tiene texto seleccionable. Sube una tabla o pega el contenido.")
    return text.encode()


def render_source(url, timeout):
    """No application environment or persistent browser state in the renderer."""
    if timeout <= 0:
        raise ValueError("La página tardó demasiado. Importa una sección a la vez.")
    worker=Path(__file__).resolve().with_name("catalog_browser.py")
    linux=sys.platform.startswith("linux")
    with worker.open("rb") as lock, tempfile.TemporaryDirectory(prefix="catalog-") as work:
        env={k:os.environ[k] for k in ("PATH","SystemRoot","WINDIR","PLAYWRIGHT_BROWSERS_PATH","LANG") if k in os.environ}
        env.update(HOME=work,TMPDIR=work,TEMP=work,TMP=work,MALLOC_ARENA_MAX="2",
                   NODE_OPTIONS="--max-old-space-size=64")
        launch={}
        if linux:
            import fcntl
            import pwd
            try:
                fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError:
                raise ValueError("Otra página está en análisis. Inténtalo de nuevo en un minuto.") from None
            if os.getuid()==0:
                account=pwd.getpwnam("catalogreader")
                os.chown(work,account.pw_uid,account.pw_gid)
                launch.update(user=account.pw_uid,group=account.pw_gid,extra_groups=[])
        with subprocess.Popen([sys.executable,"-I",str(worker)],env=env,cwd=work,
                stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                start_new_session=linux,**launch) as process:
            try:
                payload=json.dumps({"url":url}).encode()
                deadline=time.monotonic()+timeout
                while True:
                    try:
                        result,_=process.communicate(payload,timeout=.08)
                        break
                    except subprocess.TimeoutExpired:
                        payload=None
                        if time.monotonic()>deadline:
                            raise ValueError("La página tardó demasiado. Prueba el enlace de una sola sección.")
                        if linux and memory_pressure(process.pid):
                            raise ValueError("Memoria insuficiente. Importa una sección a la vez.")
            finally:
                if linux:
                    try:
                        os.killpg(process.pid,signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                elif process.poll() is None:
                    process.kill()
            if process.returncode or not result or len(result)>MAX_BYTES:
                raise ValueError("No se pudo leer el menú interactivo. Prueba una sección o un archivo.")
            parsed=json.loads(result)
            if isinstance(parsed,dict) or not parsed:
                raise ValueError(parsed.get("error","No hay secciones.") if parsed else "No hay secciones.")
            return parsed


def memory_pressure(group):
    root=Path("/sys/fs/cgroup")
    try:
        limit=int((root/"memory.max").read_text())
        stats=dict(line.split() for line in (root/"memory.stat").read_text().splitlines())
        if int(stats["anon"])+int(stats.get("shmem","0")) > limit-160*1024*1024:
            return True
    except (OSError,ValueError,KeyError):
        pass
    # Some containers expose the host cgroup rather than the instance limit.
    # Bound the reader process group separately even in those containers.
    used = 0
    for proc in Path("/proc").glob("[0-9]*"):
        try:
            if os.getpgid(int(proc.name)) == group:
                for line in (proc/"status").read_text().splitlines():
                    if line.startswith(("RssAnon:", "RssShmem:")):
                        used += int(line.split()[1])
        except (OSError, ValueError, IndexError):
            continue
    return used > 1050*1024


def load_source(*, url=None, pdf=None, remaining=MAX_BYTES, timeout=12):
    # Bound DNS, network, parsing time and memory independently of the chat worker.
    try:
        result = subprocess.run([sys.executable, "-I", str(Path(__file__).resolve())],
            input=json.dumps({"url":url,"pdf":pdf,"remaining":remaining}).encode(),
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=max(.1, timeout), check=True)
        out = json.loads(result.stdout)
    except (subprocess.SubprocessError, OSError, ValueError):
        raise ValueError("No se pudo leer la fuente a tiempo. Sube el archivo o pega su contenido.") from None
    if "error" in out:
        raise ValueError(out["error"])
    return out["ext"],out["content"],out["size"]


if __name__ == "__main__":
    try:
        if sys.platform.startswith("linux"):
            import resource
            resource.setrlimit(resource.RLIMIT_AS, (256*1024*1024,)*2)
            resource.setrlimit(resource.RLIMIT_CPU, (6,7))
        args=json.load(sys.stdin)
        if args["url"] is not None:
            ext,data,size=fetch(args["url"],args["remaining"])
        else:
            data=base64.b64decode(args["pdf"],validate=True)
            ext,size="pdf",len(data)
        if ext=="pdf":
            data=read_pdf(data)
            ext="txt"
        print(json.dumps(dict(ext=ext,content=base64.b64encode(data).decode(),size=size)))
    except ValueError as exc:
        print(json.dumps({"error":str(exc)[:180]}))
    except Exception:
        print(json.dumps({"error":"No se pudo leer la fuente. Comprueba que sea pública y tenga un formato válido."}))
