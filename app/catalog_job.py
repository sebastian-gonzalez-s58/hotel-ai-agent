"""Run once from the agent image. Only an opaque ID travels in the job command."""
import sys
from uuid import UUID

import httpx
from pydantic import ValidationError

from app.core.config import settings
from app.services import catalog_browser
from app.services.catalog_urls import GOOGLE_ACCESS, GOOGLE_PREVIEW
from app.services.catalog_import import ImportRequest, analyze


def outcome(result):
    """Describe the result without logging a URL, user text or document content."""
    error = result.get("error")
    if not error:
        return "analyzed"
    for text, tag in ((catalog_browser.UNAVAILABLE, "browser_unavailable"),
                      (catalog_browser.PAGE_FAILED, "page_failed"),
                      (catalog_browser.PAGE_TIMEOUT, "page_timeout"),
                      (catalog_browser.ACCESS_REQUIRED, "access_required"),
                      (GOOGLE_ACCESS, "access_required"),
                      (GOOGLE_PREVIEW, "google_preview")):
        if text in error:
            return tag
    return "source_error"


def run(ticket: UUID) -> str:
    base = (settings.chatbotinn_api_base_url or "").rstrip("/")
    if not settings.is_chatbotinn_api_configured or not base.startswith("https://"):
        raise RuntimeError("Missing secure callback configuration")
    endpoint = f"{base}/api/agent/catalog-jobs/{ticket}"
    headers = {"Authorization": f"Bearer {settings.chatbotinn_api_internal_token.strip()}"}
    with httpx.Client(headers=headers, timeout=12, follow_redirects=False) as client:
        response = client.post(endpoint + "/claim")
        response.raise_for_status()
        try:
            request = ImportRequest.model_validate(response.json())
            if request.requestId != ticket or not request.urls:
                raise ValueError("La solicitud de importación no es válida.")
            result = analyze(request, one_off=True)
        except ValidationError:
            result = {"error": "Revisa el formato y el tamaño de los enlaces y archivos."}
        except ValueError as error:
            result = {"error": str(error)[:240]}
        except Exception:
            result = {"error": "No se pudo analizar el enlace. Inténtalo de nuevo."}
        # The backend accepts duplicate delivery of this same ticket, never a second analysis.
        for attempt in range(2):
            try:
                client.post(endpoint + "/result", json=result).raise_for_status()
                break
            except httpx.TransportError:
                if attempt:
                    raise
        return outcome(result)


if __name__ == "__main__":
    try:
        status = run(UUID(sys.argv[1]))
    except Exception as error:
        print(f"Catalog job failed ({type(error).__name__})", file=sys.stderr)
        sys.exit(1)
    print(f"Catalog job delivered ({status})")
