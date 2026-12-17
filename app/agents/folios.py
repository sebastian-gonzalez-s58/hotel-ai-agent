"""Guest-visible operation numbers and previously issued references."""
import re

REFERENCE = re.compile(r'(?<![\w-])(?:REQ-[A-Z0-9-]+|[1-9][0-9]{5,7})(?![\w-])', re.I)


def codes(operation):
    return {value.casefold() for value in
            (operation.referenceCode, getattr(operation, 'legacyReferenceCode', None)) if value}


def matches(operation, text):
    known = codes(operation)
    explicit = {m[0].casefold() for m in REFERENCE.finditer(text)}
    if explicit:
        return explicit <= known
    return any(re.search(r'(?<![\w-])' + re.escape(code) + r'(?![\w-])', text, re.I) for code in known)


def header(reference, spanish):
    if not reference:
        return ''
    return ('Folio: ' if spanish else 'Reference: ') + str(reference) + '\n\n'
