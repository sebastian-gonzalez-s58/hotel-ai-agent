"""Read-only offer proposals for catalog review. Never replace an item's normal price."""
from datetime import date
from decimal import Decimal
import json
import re

from app.services.catalog_dialogue import weekly_windows
from app.services.catalog_files import OFFER_FIELDS, norm, number, offer_field


PRICED = {'FOOD_AND_BEVERAGE', 'BOOKABLE_SERVICE', 'PRODUCT', 'RENTAL_EQUIPMENT'}

OFFER_TASK = """
Para promociones explícitas usa offer en las filas o grupos. price es siempre el precio
habitual, nunca el de oferta. Si solo se aporta la oferta, omite price. No conviertas una
actualización del precio habitual en una promoción. offer acepta type (PERCENT para porcentaje,
AMOUNT para importe descontado, SPECIAL_PRICE para precio final), value (número positivo
sin signos), name, currency, startDate y endDate (AAAA-MM-DD), windows (lista de franjas
con daysOfWeek [1=lunes a 7=domingo], startTime y endTime HH:mm locales del hotel).
Solo si el usuario indica TODO EL DÍA todos los días usa windows:[]; si no se especifica horario
omite windows. No inventes vigencia ni confundas los horarios del servicio con los de la oferta.
En una respuesta de seguimiento conserva los otros datos de la oferta y solo cambia los campos
solicitados; para el horario de las ofertas puedes enviar un grupo con codes:"target" y offer
con solo windows y/o fechas. Para una oferta dudosa, condicional o 2x1 usa offer con raw (texto
breve de la oferta) e issue (duda), sin inventar un precio. El panel revisa las ofertas por separado,
no bloquees la importación con questions sobre promociones.
"""


def approved_schema(shape, approved, signature):
    """A previously empty field may now appear. Only accept an exact, unique
    approved fingerprint after removing optional sale fields, never base fields."""
    channels = {}
    for spec in shape.values():
        columns = [c.removeprefix('../') for c in spec['columns']]
        prices = [c for c in columns if norm(c).endswith(('price','precio','prix','preis','preco'))]
        for col in columns:
            if offer_field(col):
                channels.setdefault('',set()).add(col)
            else:
                for price in prices:
                    if offer_field(col,price):
                        channels.setdefault(price,set()).add(col)
    if not channels:
        return None
    candidates = [set.union(*channels.values())]
    if 1 < len(channels) <= 12:
        candidates.extend(channels.values())
    matches = set()
    for skip in candidates:
        reduced = {tid:dict(spec, columns=[c for c in spec['columns'] if c.removeprefix('../') not in skip])
                   for tid,spec in shape.items()}
        key = signature('json',reduced)
        if key in approved:
            matches.add(key)
    return approved[matches.pop()] if len(matches) == 1 else None


def _raw(value):
    return str(value).strip()[:180]


def _unsure(value, issue):
    return dict(type=None, value=None, raw=_raw(value), issue=issue)


def _kind(value):
    name = norm(value)
    if name in ('percent','porcentaje','porcentual','percentage','discountpercent','percentoff') or value == '%':
        return 'PERCENT'
    if name in ('amount','descuentofijo','fijo','importe','fixed','discountamount','amountoff'):
        return 'AMOUNT'
    if name in ('specialprice','price','saleprice','precioespecial','preciofinal','oferta','preciooferta'):
        return 'SPECIAL_PRICE'


def _parse_value(key, value, hint):
    text = str(value).strip()
    pct = re.fullmatch(r'[-−]?\s*(\d+(?:[.,]\d{1,2})?)\s*%(?:\s*(?:off|(?:de )?descuento))?', text, re.I)
    kind = {'offerPercent':'PERCENT', 'offerAmount':'AMOUNT', 'offerPrice':'SPECIAL_PRICE'}.get(key)
    if hint and (not _kind(hint) or kind and _kind(hint) != kind):
        return None, None
    kind = kind or _kind(hint)
    if pct:
        if kind and kind != 'PERCENT':
            return None, None
        kind, text = 'PERCENT', pct.group(1)
    if not kind:
        if key == 'offerDiscount':
            kind = 'AMOUNT' if '$' in text or re.match(r'[A-Z]{3}\s*\d',text) else None
        else:
            kind = 'SPECIAL_PRICE'
    if kind in ('AMOUNT','PERCENT'):
        text = text.lstrip('-−').strip()
    amount = number(text)
    if not kind or amount is None or not re.fullmatch(r'(?:(?:MXN|USD|MX)\s*)?\$?\s*\d[\d,.]*',text,re.I):
        return None,None
    return kind,Decimal(amount)


def _schedule(fields, obj):
    if obj.get('windows') is not None:
        if obj['windows'] == []:
            return []
        return _validate_windows(obj['windows'])
    schedule = fields.get('offerSchedule')
    if schedule:
        if norm(schedule) in ('todoeldia','allday','24horas','247','24hours'):
            return []
        raise ValueError
    if not any(fields.get(k) for k in ('offerDays','offerStartTime','offerEndTime')):
        return None
    days = fields.get('offerDays')
    if norm(days) in ('todoslosdias','daily','everyday','diario'):
        days = list(range(1,8))
    elif re.fullmatch(r'[1-7](?:[,; ]+[1-7])*',str(days)):
        days = [int(d) for d in re.split(r'[,; ]+',str(days))]
    return _validate_windows([dict(daysOfWeek=days, startTime=fields.get('offerStartTime'),
                                   endTime=fields.get('offerEndTime'))])


def _validate_windows(value):
    result = weekly_windows(value)
    for w in result:
        if w['endTime'] == '24:00':
            if w['startTime'] == '00:00':
                raise ValueError
            w['endTime'] = '00:00'
    return sorted(result,key=lambda w:(w['daysOfWeek'],w['startTime'],w['endTime']))


def propose(row, previous=None):
    """Omitted means no offer. A nonempty but uncertain value must never look like a removal."""
    fields = {k:row[k] for k in OFFER_FIELDS if row.get(k) is not None and str(row[k]).strip()}
    if not fields:
        return None
    obj = fields.get('offer')
    if isinstance(obj,dict):
        fields.pop('offer')
        prior = {k:v for k,v in previous.items() if k not in {'issue','raw'}} if isinstance(previous,dict) else {}
        obj = {**prior, **obj}
        for key, val in obj.items():
            role = offer_field('offer'+key)
            if role and val is not None and str(val).strip():
                fields[role] = val
        if obj.get('issue'):
            return _unsure(obj.get('raw') or fields.get('offer') or '',_raw(obj['issue']))
        if obj.get('value') is not None and not obj.get('type') and not str(obj['value']).endswith('%'):
            return _unsure(obj['value'],'Indica el tipo de promoción.')
    else:
        obj = {}
    if 'offerWindows' in row:
        obj['windows'] = row['offerWindows']
    values = {k:v for k,v in fields.items() if k in ('offer','offerPercent','offerAmount','offerPrice','offerDiscount')
              and v is not False and norm(v) not in ('none','null','sinoferta','sinpromocion','false','no','na')}
    if not values:
        if not any(fields.get(k) for k in ('offerName','offerSchedule','offerType')) and not obj:
            return None
        return _unsure(obj.get('raw') or fields.get('offerName') or fields.get('offerSchedule') or '',
                       'Falta indicar el beneficio de esta promoción.')
    parsed = {_parse_value(key,v,fields.get('offerType')) for key,v in values.items()}
    text = ' / '.join(_raw(v) for v in values.values())
    if len(parsed) != 1 or (None,None) in parsed:
        return _unsure(text,'Aclara si es un precio especial, un porcentaje o un importe de descuento.')
    kind,value = parsed.pop()
    if not value:
        return None
    base = number(row.get('price'))
    if (kind == 'PERCENT' and value>100 or base is not None and
            (kind=='AMOUNT' and value>Decimal(base) or kind=='SPECIAL_PRICE' and value>=Decimal(base))):
        return _unsure(text,'Revisa el beneficio y el precio habitual del artículo.')
    result = dict(type=kind, value=float(value))
    if fields.get('offerName'):
        result['name'] = _raw(fields['offerName'])[:120]
    units = set(re.findall(r'\b(?:USD|MXN)\b',text.upper()))
    if fields.get('offerCurrency'):
        units.add(_raw(fields['offerCurrency']).upper())
    if units:
        if len(units)!=1 or not re.fullmatch('[A-Z]{3}',next(iter(units))) or (
                row.get('currency') and str(row['currency']).strip().upper() not in units and kind != 'PERCENT'):
            return _unsure(text,'La moneda de la oferta no coincide con la del artículo.')
        result['currency'] = units.pop()
    try:
        for attr,field in [('startDate','offerStartDate'),('endDate','offerEndDate')]:
            if fields.get(field):
                val = str(fields[field])
                if not re.fullmatch(r'\d{4}-\d\d-\d\d',val):
                    raise ValueError
                result[attr] = date.fromisoformat(val).isoformat()
        if result.get('startDate','') > result.get('endDate','9999-12-31'):
            raise ValueError
        windows = _schedule(fields,obj)
        if windows is not None:
            result['windows'] = windows
    except ValueError:
        result.update(issue='Confirma las fechas y el horario de la promoción.',
                      raw=_raw({k:v for k,v in fields.items() if k not in values}))
    return result


def merge_offers(entries):
    """A shared SKU may have an offer in only one section. Never choose by file order."""
    if all(other == entries[0] for other in entries):
        return entries[0]
    labels = {(o.get('raw') or json.dumps(o,sort_keys=True,ensure_ascii=False)) if o else 'Sin oferta'
              for o in entries}
    return _unsure(' / '.join(sorted(labels)),
                   'Las fuentes no coinciden en la promoción de este artículo. Revisa las condiciones.')
