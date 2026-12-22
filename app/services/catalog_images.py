"""Associate public photos with the *source* item and safely prepare an approved photo."""
import ipaddress
import os
import re
import subprocess
import sys
import threading
import unicodedata
from collections import defaultdict
from pathlib import Path
from urllib.parse import parse_qsl, urldefrag, urljoin

if __name__ == "__main__":
    # The isolated image worker runs without the package or application settings.
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from catalog_urls import public_get, public_parts
else:
    from .catalog_urls import public_get, public_parts

MAX_IMAGE = 8 * 1024 * 1024
MAX_PIXELS = 12 * 1024 * 1024
MAX_SIDE = 1280
_worker = threading.BoundedSemaphore(1)
_PRIVATE = re.compile(r"token|signat|secret|credential|session|passw|authorization|cookie|jwt|accesskey|api.?key|^key$|^sig$|^auth$|^policy$|^x-(?:amz|goog)-", re.I)
IMAGE_COLUMNS = (
    "primaryimage", "mainimage", "featuredimage", "coverimage", "imagenprincipal", "fotoprincipal",
    "imageurl", "urlimage", "image", "photo", "photourl", "urlphoto", "picture", "pictureurl",
    "imagepath", "imagesrc", "img", "imgurl", "foto", "fotourl", "urlfoto", "urldefoto",
    "imagen", "imagenurl", "urlimagen", "urldeimagen", "urldelaimagen", "urldelafoto", "imagem",
    "imagemurl", "urlimagem", "bild", "bildurl", "fotografia", "productimage", "itemimage",
    "images", "photos", "imagenes", "fotos", "pictures", "gallery", "galeria", "thumbnail", "thumbnailurl",
)
_URL_KEYS = ("contenturl", "secureurl", "url", "src", "path", "href", "original", "large")


def image_url(value, base=""):
    """Keep only credential-free HTTPS URLs. Actual DNS is pinned at download time."""
    if not isinstance(value, str) or len(value) > 2048:
        return None
    value = value.strip()
    if not value or value.startswith(("?", "#")) or "\\" in value or any(ord(c) < 32 for c in value):
        return None
    try:
        if value.startswith("//"):
            value = "https:" + value
        elif not value.lower().startswith("https://"):
            if not base or ("/" not in value and "." not in value):
                return None
            value = urljoin(base, value)
        url = urldefrag(value).url
        host, parts = public_parts(url)
        if re.fullmatch(r"[0-9.]+", host) and not ipaddress.ip_address(host).is_global:
            return None
        if any(_PRIVATE.search(key) for key, _ in parse_qsl(parts.query, keep_blank_values=True, max_num_fields=32)):
            return None
        if parts.path.lower().endswith((".svg", ".svgz")):
            return None
        return url
    except (ValueError, UnicodeError):
        return None


def _key(text):
    return re.sub("[^a-z0-9]", "", unicodedata.normalize("NFD", str(text).lower()))


def item_photos(record, base=""):
    """Never take a category image or guess from an arbitrary link on the page."""
    attrs = {_key(k): v for k, v in record.items()}
    photos = []
    for key in IMAGE_COLUMNS:
        if key not in attrs:
            continue
        if photos and key not in ("images", "photos", "imagenes", "fotos", "pictures", "gallery", "galeria"):
            continue
        values = attrs[key]
        values = values[:24] if isinstance(values, list) else [values]
        links = []
        for entry in values:
            if isinstance(entry, dict):
                entry = {_key(k): v for k, v in entry.items()}
                url = next((u for tag in _URL_KEYS if (u := image_url(entry.get(tag), base))), None)
                if url and any(entry.get(k) is True for k in ("main", "primary", "isprimary", "ismain")):
                    links.insert(0, url)
                    continue
            else:
                url = image_url(entry, base)
            if url:
                links.append(url)
        photos.extend(links)
    return list(dict.fromkeys(photos))[:8]


def photo_index(section):
    """Only unambiguous exact card titles or image alt text may supplement structured data."""
    candidates = defaultdict(set)
    for label, src in section.get("photos", []):
        name = " ".join(label.casefold().split())
        url = image_url(src, section.get("url", ""))
        if name and url:
            candidates[name].add(url)
    return {name: next(iter(urls)) for name, urls in candidates.items() if len(urls) == 1}


def optimize(data):
    from io import BytesIO
    from PIL import Image, ImageOps

    if not 0 < len(data) <= MAX_IMAGE:
        raise ValueError("Tamaño de imagen inválido.")
    with Image.open(BytesIO(data), formats=("JPEG", "PNG", "WEBP")) as image:
        if image.width * image.height > MAX_PIXELS or getattr(image, "is_animated", False):
            raise ValueError("Usa una imagen estática de hasta 12 megapíxeles.")
        image.thumbnail((MAX_SIDE, MAX_SIDE), Image.Resampling.LANCZOS)
        ImageOps.exif_transpose(image, in_place=True)
        if image.mode == "P" and "transparency" in image.info:
            image = image.convert("RGBA")
        image.info.clear()
        out = BytesIO()
        image.save(out, "WEBP", quality=84, method=4)
        return out.getvalue()


def download_image(url):
    if not image_url(url):
        raise ValueError("Usa la URL HTTPS de una imagen pública.")
    if not _worker.acquire(timeout=2):
        raise BlockingIOError()
    try:
        # Isolate image parsing and DNS with an absolute deadline. No credentials or app environment.
        env = {k: os.environ[k] for k in ("PATH", "SystemRoot", "WINDIR", "LANG") if k in os.environ}
        try:
            proc = subprocess.run([sys.executable, "-I", str(Path(__file__).resolve())],
                                  input=url.encode(), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                  timeout=10, check=True, env=env)
        except (OSError, subprocess.SubprocessError):
            raise ValueError("No se pudo importar la imagen.") from None
        if not 12 <= len(proc.stdout) <= MAX_IMAGE or proc.stdout[8:12] != b"WEBP":
            raise ValueError("No se pudo optimizar la imagen.")
        return proc.stdout
    finally:
        _worker.release()


if __name__ == "__main__":
    if sys.platform.startswith("linux"):
        import resource
        resource.setrlimit(resource.RLIMIT_AS, (172 * 1024 * 1024,) * 2)
        resource.setrlimit(resource.RLIMIT_CPU, (5, 6))
        if os.getuid() == 0:
            import pwd
            account = pwd.getpwnam("catalogreader")
            os.setgroups([])
            os.setgid(account.pw_gid)
            os.setuid(account.pw_uid)
    requested = sys.stdin.buffer.read(8193).decode()
    _, payload, _ = public_get(requested, MAX_IMAGE, validate_url=image_url)
    sys.stdout.buffer.write(optimize(payload))
