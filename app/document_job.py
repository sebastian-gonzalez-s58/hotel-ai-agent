"""One-shot knowledge ingestion. A job receives only its opaque UUID."""
from pathlib import Path
import signal
import sys
from tempfile import TemporaryDirectory
import time
from urllib.parse import parse_qs
from uuid import UUID

import httpx

from app.core.config import settings
from app.services.catalog_urls import PublicConnection, public_parts, tls
from app.services.document_ingestion import DocumentError, ingest


MAX_BYTES = 50 * 1024 * 1024


def _download(url, target):
    """Fetch only a signed object URL from the authenticated claim, without redirects."""
    try:
        host, parts = public_parts(url)
    except (ValueError, TypeError) as exc:
        raise DocumentError("La dirección del documento no es válida.") from exc
    query = parse_qs(parts.query)
    if not host.endswith(".wasabisys.com") or parts.fragment or not query.get("X-Amz-Signature"):
        raise DocumentError("El documento necesita una descarga privada de Wasabi.")
    conn = PublicConnection(host, timeout=18, context=tls())
    end = time.monotonic() + 105
    try:
        conn.request("GET", parts.path + "?" + parts.query, headers={"Accept-Encoding": "identity"})
        with conn.getresponse() as response:
            if response.status != 200:
                raise DocumentError("No se pudo descargar el documento privado. Reintenta la lectura.")
            size = response.length
            if size is not None and not 0 < size <= MAX_BYTES:
                raise DocumentError("El archivo está vacío o supera el límite de 50 MB.")
            total = 0
            with target.open("xb") as out:
                while data := response.read(128 * 1024):
                    total += len(data)
                    if total > MAX_BYTES or time.monotonic() > end:
                        raise DocumentError("El archivo supera los 50 MB o se agotó el tiempo de descarga.")
                    out.write(data)
            if not total or (size is not None and total != size):
                raise DocumentError("No se recibió el archivo completo. Inténtalo otra vez.")
    finally:
        conn.close()


def _kind(source, name):
    with source.open("rb") as handle:
        prefix = handle.read(1024)
    if b"%PDF-" in prefix:
        return "pdf"
    if prefix.startswith(b"PK\x03\x04"):
        return "docx"
    if str(name).lower().endswith((".txt", ".md")):
        return "txt"
    raise DocumentError("No se reconoció el formato. Usa un PDF, DOCX o TXT.")


def _process(claim, progress):
    with TemporaryDirectory(prefix="document-") as scratch:
        directory = Path(scratch)
        path = directory / "source"
        _download(claim["downloadUrl"], path)
        progress(5)
        return ingest(directory, _kind(path, claim["name"]), claim, time.monotonic() + 705, progress)


def run(ticket: UUID) -> str:
    base = (settings.chatbotinn_api_base_url or "").rstrip("/")
    if not settings.is_chatbotinn_api_configured or not base.startswith("https://"):
        raise RuntimeError("Missing secure callback configuration")
    endpoint = f"{base}/api/agent/document-jobs/{ticket}"
    headers = {"Authorization": f"Bearer {settings.chatbotinn_api_internal_token.strip()}"}
    with httpx.Client(headers=headers, timeout=18, follow_redirects=False) as client:
        response = client.post(endpoint + "/claim")
        response.raise_for_status()
        latest = -10

        def progress(value):
            nonlocal latest
            if value - latest < 10 and value < 99:
                return
            latest = value
            try:
                update = client.post(endpoint + "/progress", json={"progress": value}, timeout=3)
                if update.status_code in (409, 410):
                    raise DocumentError("La solicitud de procesamiento ya no está activa.")
            except httpx.TransportError:
                pass  # An optional progress report never invalidates the document.

        try:
            result = _process(response.json(), progress)
        except DocumentError as exc:
            result = {"error": str(exc)[:240]}
        except Exception as exc:
            print(f"Document extraction failed ({type(exc).__name__})", file=sys.stderr)
            result = {"error": "No se pudo procesar el documento. Reintenta la lectura o usa un archivo más pequeño."}
        for attempt in range(3):
            try:
                reply = client.post(endpoint + "/result", json=result, timeout=25)
                if reply.status_code >= 500 and attempt < 2:
                    time.sleep(1 + attempt)
                    continue
                reply.raise_for_status()
                break
            except httpx.TransportError:
                if attempt == 2:
                    raise
        return "error" if "error" in result else "review"


if __name__ == "__main__":
    if hasattr(signal, "alarm"):
        signal.alarm(895)
    try:
        status = run(UUID(sys.argv[1]))
    except Exception as exc:
        print(f"Document job failed ({type(exc).__name__})", file=sys.stderr)
        sys.exit(1)
    print(f"Document job delivered ({status})")
