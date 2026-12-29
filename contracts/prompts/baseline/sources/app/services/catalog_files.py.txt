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
from app.services.catalog_images import item_photos

MAX_ROWS = 500
# Keep sale data separate from the catalog price. A percentage, an amount
# deducted from the price and a final sale price are not interchangeable.
OFFER_FIELDS = {
    "offer": "oferta|ofertamx|ofertamxn|promocion|offer|promo|promotion|offre|ofertaespecial|offervalue|promotionvalue|valoroferta|valorpromocion",
    "offerPrice": "preciopromocional|preciopromocion|preciooferta|preciodeoferta|precioespecial|preciocondescuento|precorebaixado|specialprice|saleprice|offerprice|discountedprice|promoprice|promotionprice|promotionalprice|prixpromo|prixreduit",
    "offerPercent": "descuentoporcentaje|porcentajedescuento|descuentoporcentual|discountpercent|percentdiscount|discountpct|discountpercentage|percentageoff|percentoff|offerpercent|promotionpercent|porcentajedeoferta",
    "offerAmount": "descuentofijo|montodescuento|importedescuento|discountamount|amountoff|fixeddiscount|offerdiscountamount|offeramount",
    "offerDiscount": "descuento|discount|reduction|desconto|rabatt",
    "offerType": "tipopromocion|tipooferta|tipodescuento|offertype|promotiontype|discounttype",
    "offerName": "nombrepromocion|nombreoferta|offername|promoname|promotionname",
    "offerCurrency": "monedaoferta|monedapromocion|offercurrency|promotioncurrency",
    "offerStartDate": "iniciooferta|iniciopromocion|fechainiciopromocion|fechainiciooferta|offerstartdate|promotionstartdate|salestartdate|offerfrom",
    "offerEndDate": "finoferta|finpromocion|fechafinpromocion|fechafinoferta|offerenddate|promotionenddate|saleenddate|offeruntil",
    "offerSchedule": "horariooferta|horariopromocion|offerschedule|promotionschedule|offerhours|promohours",
    "offerDays": "diasoferta|diaspromocion|offerdays|promotiondays|offerdaysofweek",
    "offerStartTime": "horainiciooferta|horainiciopromocion|offerstarttime|promotionstarttime",
    "offerEndTime": "horafinoferta|horafinpromocion|offerendtime|promotionendtime",
}
FIELDS = {
    "itemType": "tipo|type|tipodearticulo|tipodeproducto|tipodeelemento|itemtype|producttype|listingtype",
    "code": "codigo|id|sku|clave|code|externalid|codigoproducto",
    "name": "nombre|name|producto|articulo|platillo|servicio|tratamiento|pregunta|question|titulo",
    "category": "categoria|category|familia|grupo|seccion",
    "description": "descripcion|description|detalle|respuesta|answer",
    "price": "preciomx|preciomxn|precio|price|preciobase|preciofinal|importe|costo|baseprice|preciooriginal|precionormal|precioregular|regularprice|originalprice|listprice",
    "currency": "moneda|currency|divisa",
    **OFFER_FIELDS,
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


_OFFER_ALIASES = {tag:k for k,names in OFFER_FIELDS.items() for tag in names.split('|')}
_PRICE_ALIASES = set(FIELDS['price'].split('|'))
_ORIGINAL = {'preciooriginal','precionormal','precioregular','regularprice','originalprice','listprice'}
_MINOR = ('cents','centavos','centimes','centimos','minorunits','minor','pennies')


def money_column(column):
    key = norm(column)
    for suffix in _MINOR:
        if key.endswith(suffix):
            return key[:-len(suffix)], True
    return key, False


def offer_field(column, base=''):
    """Also match a sale column in the same channel as the mapped price."""
    key = money_column(column)[0]
    key = re.sub(r'de(?:la)?(promocion|oferta|descuento)$',r'\1',key)
    key = re.sub(r'^(fecha|hora)de(inicio|fin)',r'\1\2',key)
    stem = re.sub(r'(price|precio|prix|preis|preco)$', '', money_column(base)[0])
    role = _OFFER_ALIASES.get(key)
    if not role and stem and key.startswith(stem):
        role = _OFFER_ALIASES.get(key[len(stem):])
    if role == 'offerDiscount' and '%' in str(column):
        return 'offerPercent'
    return role


def bind_offers(columns, fields):
    # Re-apply the semantic guard even when reusing a previously approved map.
    # Do not promote a sale amount to the ordinary price.
    base = fields.get('price', '')
    original = [c for c in columns if money_column(c)[0] in _ORIGINAL]
    pairs = [c for c in columns if not offer_field(c)
             and money_column(c)[0].endswith(('price','precio','prix','preis','preco'))]
    if base and (any(offer_field(base,c) for c in [*pairs,'']) or base in (fields.get(k) for k in OFFER_FIELDS)):
        fields.pop('price', None)
        normal = [c for c in columns if money_column(c)[0] in _PRICE_ALIASES or
                  c in pairs and offer_field(base,c)]
        if len(normal) == 1:
            fields['price'] = normal[0]
    if not fields.get('price') and len(pairs)==1 and any(offer_field(c,pairs[0]) for c in columns):
        fields['price'] = pairs[0]
    if len(original) == 1 and base and norm(base) in {'price','precio','preciofinal'}:
        fields['price'] = original[0]
        fields.setdefault('offerPrice', base)
    for k in OFFER_FIELDS:
        col = fields.get(k)
        if not col:
            continue
        if col == fields.get('price') or (
                not offer_field(col,fields.get('price')) and any(offer_field(col,p) for p in pairs)):
            # Mapped to the same field as the normal price, or another channel.
            del fields[k]
    for col in sorted(columns):
        role = offer_field(col, fields.get('price'))
        if not role:
            continue
        for k in OFFER_FIELDS:
            if fields.get(k) == col and k != role:
                del fields[k]
        fields.setdefault(role, col)
    return fields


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
        pct_styles = set()
        if 'xl/styles.xml' in z.namelist():
            styles = xml(z, 'xl/styles.xml')
            pct_formats = {'9', '10'} | {n.get('numFmtId') for n in styles.findall('.//{*}numFmts/{*}numFmt')
                                        if re.fullmatch(r'[0#.,]+%', n.get('formatCode','').strip())}
            pct_styles = {str(i) for i,f in enumerate(styles.findall('.//{*}cellXfs/{*}xf'))
                          if f.get('numFmtId') in pct_formats}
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
                    if c.get('t','n') == 'n' and c.get('s') in pct_styles and re.fullmatch(r'\d{1,3}(?:\.\d{1,12})?',value):
                        value = format((Decimal(value)*100).normalize(),'f')+'%'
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


def table(rows, file, sheet, mapping=None, *, base_url=""):
    choices = {tag:k for k,aliases in FIELDS.items() for tag in aliases.split('|')}
    for i,(_,headers) in enumerate(rows[:10]):
        cols={idx:choices[norm(h)] for idx,h in enumerate(headers) if norm(h) in choices}
        kinds = [idx for idx,key in cols.items() if key == 'itemType']
        if len(kinds)>1:
            # Optional type evidence must not turn a previously valid file into an ambiguous schema.
            for idx in kinds:
                del cols[idx]
        if 'name' in cols.values() or {'option','code'}<=set(cols.values()):
            break
    else:
        if not mapping:
            return None
        i, headers = 0, rows[0][1]
        cols={idx:mapping[h] for idx,h in enumerate(headers) if h in mapping and mapping[h] in FIELDS}
        if 'name' not in cols.values():
            raise ValueError("Falta la columna de nombre o pregunta")
    if len([c for c in cols.values() if c == 'price']) == 2:
        regular = [k for k,v in cols.items() if v == 'price' and norm(headers[k]) in _ORIGINAL]
        other = [k for k,v in cols.items() if v == 'price' and norm(headers[k]) in {'precio','price','preciofinal'}]
        if len(regular) == len(other) == 1:
            cols[other[0]] = 'offerPrice'
    if len(set(cols.values())) != len(cols):
        raise ValueError("Hay varias columnas para el mismo dato. Revisa los encabezados.")
    mapped = bind_offers([h for h in headers if isinstance(h,str)], {v:headers[i] for i,v in cols.items()})
    cols = {headers.index(c):field for field,c in mapped.items()}
    records=[]
    for row,values in rows[i+1:]:
        item={field:values[idx] for idx,field in cols.items()
              if idx<len(values) and values[idx] is not None and str(values[idx]).strip()}
        if not item:
            continue
        photos = item_photos(dict(zip(headers, values)), base_url)
        if photos:
            item["_photos"] = photos
        if 'currency' not in item and 'price' in cols.values():
            h=str(headers[next(k for k,v in cols.items() if v=='price')]).upper()
            if 'MX' in h:
                item['currency']='MXN'
            elif 'USD' in h:
                item['currency']='USD'
        item['source']={'file':file,'sheet':sheet,'row':row}
        records.append(item)
    return records
