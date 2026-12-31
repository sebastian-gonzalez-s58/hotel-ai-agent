"""Unprivileged document reader, invoked with -I and a scrubbed environment.

Only this child parses uploaded files. No model credentials, callback token,
network clients, temporary URLs or mutable application state are passed in.
"""
import base64
import io
import json
from pathlib import Path
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
import zipfile


MAX_PAGES = 80
MAX_TEXT = 700_000
BATCH = 3


class Unsupported(Exception):
    pass


def _word(path):
    with zipfile.ZipFile(path) as doc:
        entries = doc.infolist()
        if (len(entries) > 1500 or sum(f.file_size for f in entries) > 64_000_000
                or any(f.flag_bits & 1 or f.filename.lower().endswith("vbaproject.bin") for f in entries)
                or doc.getinfo("word/document.xml").file_size > 6_000_000):
            raise Unsupported("El documento Word está protegido, tiene macros o es demasiado grande.")
        xml = doc.read("word/document.xml")
        if b"<!" in xml.replace(b"\0", b""):
            raise Unsupported("El documento Word contiene XML no compatible.")
        # Preserve rows, cell boundaries and explicit page breaks. DOCX has
        # no fixed pagination, so these references are logical sections.
        parts = []
        for _, node in ET.iterparse(io.BytesIO(xml), events=("end",)):
            tag = node.tag.split("}")[-1]
            if tag == "t" and node.text:
                parts.append(node.text)
            if tag == "br":
                parts.append("\f" if "page" in node.attrib.values() else "\n")
            if tag in {"tab", "tc"}:
                parts.append("\t")
            if tag in {"p", "tr"}:
                parts.append("\n")
            node.clear()
        return "".join(parts).replace("\n\t", " | ").replace(" | \n", "\n")


def _plain(path, kind):
    if kind == "docx":
        text = _word(path)
    else:
        if path.stat().st_size > MAX_TEXT * 4:
            raise Unsupported("Divide el texto en archivos más pequeños.")
        text = path.read_text(encoding="utf-8-sig")
        if "\0" in text:
            raise Unsupported("Usa un archivo de texto en formato UTF-8.")
    if len(text) > MAX_TEXT:
        raise Unsupported("El documento contiene demasiado texto. Divide el archivo.")
    sections = text.split("\f")
    if not 1 <= len(sections) <= MAX_PAGES:
        raise Unsupported("Divide el archivo en documentos de hasta 80 secciones.")
    return {"pages": len(sections), "items": [{"page": n, "text": value}
                                             for n, value in enumerate(sections, 1)]}


def _image(page, scale, bottom=0):
    bitmap = page.render(scale=scale, crop=(0, bottom, 0, 0))
    try:
        with bitmap.to_pil().convert("RGB") as image:
            jpeg = io.BytesIO()
            image.save(jpeg, "JPEG", quality=94 if bottom else 90)
            return base64.b64encode(jpeg.getvalue()).decode("ascii")
    finally:
        bitmap.close()


def _pdf(path, first):
    import pypdfium2 as pdf

    with pdf.PdfDocument(path) as doc:
        if not 1 <= len(doc) <= MAX_PAGES:
            raise Unsupported("Usa un PDF de 1 a 80 páginas.")
        items = []
        for idx in range(first - 1, min(len(doc), first - 1 + BATCH)):
            page = doc[idx]
            width, height = page.get_size()
            if not (1 <= width <= 40000 and 1 <= height <= 40000):
                raise Unsupported("El tamaño de página del PDF no es compatible.")
            textpage = page.get_textpage()
            if textpage.count_chars() > MAX_TEXT:
                raise Unsupported("Hay demasiado texto en una página del PDF.")
            text = textpage.get_text_bounded().strip()
            textpage.close()
            area = 0
            for obj in page.get_objects(filter=[pdf.raw.FPDF_PAGEOBJ_IMAGE]):
                left, bottom, right, top = obj.get_bounds()
                area += abs((right-left) * (top-bottom))
            record = {"page": idx + 1, "text": text}
            # Read the visual layout on scans, posters and complex tables.
            # Embedded text layers can themselves be outdated or poor OCR.
            if (len(text) < 60 or area > width * height * .30 or text.count("\ufffd") > 2
                    or len(re.findall(r"\d[\d,.]*\s{2,}\S", text)) >= 3):
                scale = min(4, 1650 / max(width, height))
                record["image"] = _image(page, scale)
                # A scan may contain a stylized heading that is easy to misread
                # on a downsampled page. Bound the extra view to 1800 x 440 px.
                detail = min(6, 1800 / width, 440 / (height * .20))
                if not text and detail > scale and height * detail >= 10:
                    record["header"] = _image(page, detail, height * .80)
            items.append(record)
            page.close()
        return {"pages": len(doc), "items": items}


def _ocr(language):
    # Offline fallback. Its output is always flagged for manual review.
    languages = {"es": "spa", "en": "eng", "fr": "fra", "pt": "por", "de": "deu"}
    primary = languages.get(language[:2].lower())
    lang = primary + "+eng" if primary and primary != "eng" else "eng+spa"
    result = subprocess.run(
        ["tesseract", "stdin", "stdout", "-l", lang, "--psm", "3"],
        input=sys.stdin.buffer.read(8_000_000), capture_output=True, check=True, timeout=13,
    )
    return {"text": result.stdout.decode("utf-8", "replace")[:35_000].strip()}


def main():
    if sys.platform.startswith("linux"):
        import resource
        # Memory and CPU are bounded per parsing batch; parent has its own
        # wall clock budget. Do not allow core dumps of document contents.
        for key, limit in ((resource.RLIMIT_CORE, 0), (resource.RLIMIT_AS, 640 * 1024 * 1024),
                           (resource.RLIMIT_CPU, 24), (resource.RLIMIT_NOFILE, 96)):
            resource.setrlimit(key, (limit, limit))
    mode, arg = sys.argv[1:]
    path = Path("source")
    if mode == "ocr":
        return _ocr(arg)
    if mode == "pdf":
        return _pdf(path, int(arg))
    if mode in ("txt", "docx"):
        return _plain(path, mode)
    raise Unsupported("Usa un PDF, DOCX o TXT.")


if __name__ == "__main__":
    try:
        output = main()
    except Unsupported as error:
        output = {"error": str(error)}
    except Exception:
        output = {"error": "No se pudo leer el archivo. Revisa el formato, el tamaño y la contraseña."}
    print(json.dumps(output, ensure_ascii=True))
