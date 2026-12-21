"""Bounded reads of catalog documents. Never evaluate formulas or resolve linked content."""
import base64
import csv
import io
import json
import posixpath
import re
import unicodedata
import zipfile
from decimal import Decimal, InvalidOperation
from xml.etree import ElementTree as ET

MAX_ROWS = 500
FIELDS = {
    "code": "codigo|id|sku|clave|code|externalid|codigoproducto",
    "name": "nombre|name|producto|articulo|platillo|servicio|tratamiento|pregunta|question|titulo",
    "category": "categoria|category|familia|grupo|seccion",
    "description": "descripcion|description|detalle|respuesta|answer",
    "price": "preciomx|preciomxn|precio|price|preciobase|preciofinal|importe|costo",
    "currency": "moneda|currency|divisa",
    "offer": "oferta|ofertamx|ofertamxn|preciopromocional",
    "status": "estado|status|disponible|available|activo",
    "variants": "variantes|variants|opciones|options",
    "duration": "duracion|duracionmin|durationminutes|duracionminutos|minutos|duration",
    "schedule": "horario|horarios|horariosemanal|horariodeatencion|horariodereserva|horariodereservas|schedule|hours|openinghours|weeklyhours",
    "bufferBeforeMinutes": "minutosantes|preparacionminutos|bufferbeforeminutes",
    "bufferAfterMinutes": "minutosdespues|limpiezaminutos|bufferafterminutes",
    "alcohol": "alcohol|contienealcohol|containsalcohol",
    "group": "grupoopciones|grupodeopciones|optiongroup",
    "option": "opcion|variante|option|variant",
    "extra": "extra|ajuste|sobrecosto|priceadjustment|recargo",
}


def norm(x):
    return re.sub('[^a-z0-9]', '', unicodedata.normalize('NFD', str(x).lower()))


def xml(z, name):
    b = z.read(name)
    if b'<!' in b.replace(b'\x00', b''):
        raise ValueError("XML no admitido")
    return ET.fromstring(b)


def document(data, word):
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        files = z.infolist()
        if len(files) > 400 or sum(f.file_size for f in files) > 12_000_000 or any(
                f.filename.lower().endswith('vbaproject.bin') or f.flag_bits & 1 for f in files):
            raise ValueError("Documento protegido, con macros o demasiado grande")
        if word:
            return '\n'.join(''.join(t.text or '' for t in p.findall('.//{*}t'))
                             for p in xml(z, 'word/document.xml').iterfind('.//{*}p'))
        rels = {n.get('Id'): n.get('Target') for n in xml(z, 'xl/_rels/workbook.xml.rels')
                if n.get('TargetMode') != 'External'}
        strings = []
        if 'xl/sharedStrings.xml' in z.namelist():
            strings = [''.join(t.text or '' for t in s.findall('.//{*}t')) for s in xml(z, 'xl/sharedStrings.xml')]
        sheets = []
        for sh in xml(z, 'xl/workbook.xml').findall('.//{*}sheet'):
            if sh.get('state', 'visible') != 'visible':
                continue
            rid = next(v for k, v in sh.attrib.items() if k.endswith('}id'))
            path = posixpath.normpath(posixpath.join('xl', rels[rid])).lstrip('/')
            if not path.startswith('xl/worksheets/'):
                raise ValueError("Tipo de hoja no admitido")
            rows = []
            for row in xml(z, path).findall('.//{*}sheetData/{*}row'):
                cells = []
                for c in row.findall('{*}c'):
                    col = 0
                    for ch in re.match('[A-Z]*', c.get('r',''))[0]:
                        col = col * 26 + ord(ch) - 64
                    col = col or len(cells)+1
                    if col > 128:
                        raise ValueError("Máximo 128 columnas")
                    if c.find('{*}f') is not None:
                        raise ValueError("Hay fórmulas. Exporta una copia con solo valores.")
                    value = c.findtext('{*}v', '')
                    if c.get('t') == 's':
                        value = strings[int(value)]
                    if c.get('t') == 'inlineStr':
                        value = ''.join(t.text or '' for t in c.findall('.//{*}t'))
                    cells.extend([''] * (col-len(cells)))
                    cells[col-1] = value
                if any(cells):
                    rows.append((int(row.get('r',len(rows)+1)),cells))
                if len(rows) > MAX_ROWS + 12:
                    raise ValueError("Demasiadas filas")
            if rows:
                sheets.append((sh.get('name'),rows))
        return sheets


def unpack(upload):
    ext = upload.name.lower().rsplit('.',1)[-1]
    data = base64.b64decode(upload.content,validate=True)
    if ext in ('xlsx','docx'):
        return document(data,ext=='docx')
    text = data.decode('utf-8-sig')
    if ext == 'json':
        items = json.loads(text, parse_float=str)
        if isinstance(items,dict):
            items = items.get('items', items.get('productos',[items]))
        if not isinstance(items,list) or not items or not all(isinstance(x,dict) for x in items):
            raise ValueError("Se esperaba una lista de artículos")
        keys = list(dict.fromkeys(k for item in items for k in item))
        if len(keys)>128 or len(items)>MAX_ROWS:
            raise ValueError("JSON demasiado grande")
        return [('JSON',[(0,keys)]+[(i,[item.get(k) for k in keys]) for i,item in enumerate(items,1)])]
    if ext in ('csv','tsv'):
        delim = max(',;\t',key=text.splitlines()[0].count)
        return [('CSV',[(i,r) for i,r in enumerate(csv.reader(io.StringIO(text),delimiter=delim),1) if any(r)])]
    if ext=='txt':
        return text
    raise ValueError("Formato no compatible")


def number(value):
    if value is None or str(value).strip()=='':
        return None
    text = re.sub(r'^(MXN|MX|USD)?\s*\$?\s*','',str(value).strip().upper())
    if re.fullmatch(r'\d{1,3}(,\d{3})+(\.\d{1,2})?',text):
        text=text.replace(',','')
    elif re.fullmatch(r'\d+,\d{1,2}',text):
        text=text.replace(',','.')
    try:
        n = Decimal(text)
    except InvalidOperation:
        return None
    if not n.is_finite() or not 0<=n<=99999999 or n.as_tuple().exponent < -2:
        return None
    return str(n)


def table(rows, file, sheet, mapping=None):
    choices = {tag:k for k,aliases in FIELDS.items() for tag in aliases.split('|')}
    for i,(_,headers) in enumerate(rows[:10]):
        cols={idx:choices[norm(h)] for idx,h in enumerate(headers) if norm(h) in choices}
        if 'name' in cols.values() or {'option','code'}<=set(cols.values()):
            break
    else:
        if not mapping:
            return None
        i, headers = 0, rows[0][1]
        cols={idx:mapping[h] for idx,h in enumerate(headers) if h in mapping and mapping[h] in FIELDS}
        if 'name' not in cols.values():
            raise ValueError("Falta la columna de nombre o pregunta")
    if len(set(cols.values())) != len(cols):
        raise ValueError("Hay varias columnas para el mismo dato. Revisa los encabezados.")
    records=[]
    for row,values in rows[i+1:]:
        item={field:values[idx] for idx,field in cols.items()
              if idx<len(values) and values[idx] is not None and str(values[idx]).strip()}
        if not item:
            continue
        if 'currency' not in item and 'price' in cols.values():
            h=str(headers[next(k for k,v in cols.items() if v=='price')]).upper()
            if 'MX' in h:
                item['currency']='MXN'
            elif 'USD' in h:
                item['currency']='USD'
        item['source']={'file':file,'sheet':sheet,'row':row}
        records.append(item)
    return records
