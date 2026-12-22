"""Validated catalog guidance, scoped chat edits and weekly booking proposals."""
from collections import defaultdict
import json
import re

from app.services.catalog_files import norm

BOOKING_FIELDS = ('weeklyWindows', 'requirements', 'bufferBeforeMinutes', 'bufferAfterMinutes')
BOOKING_TASK = """
Solo para servicios reservables NUEVOS puedes incluir weeklyWindows, bufferBeforeMinutes y bufferAfterMinutes
(minutos enteros) y requirements. weeklyWindows es una lista de franjas
{"daysOfWeek":[1,2,3,4,5],"startTime":"09:00","endTime":"18:00"} (lunes 1 a domingo 7, hora local HH:mm).
Interpreta también la columna schedule de las filas. Conserva los días de cierre y pausas.
Interpreta el alcance completo antes de preguntar, en cualquier idioma. “Todos los días”, “diario”,
“every day”, “daily”, “tous les jours”, “todos os dias” y expresiones equivalentes indican
daysOfWeek [1,2,3,4,5,6,7]. En un horario común con excepciones, cada excepción HEREDA los días,
inicio y cierre del mismo enunciado salvo los datos que cambian. Si solo cambia el cierre, conserva
el inicio y los días también para esa excepción. Si la referencia de tarde o noche acompaña al
cierre, interpreta el inicio y cierre de manera coherente con esa franja. Devuelve las franjas
completas por grupo. No pidas confirmar datos ya indicados. Solo pregunta si siguen faltando datos
después de considerar todo el mensaje y el contexto. No deduzcas disponibilidad global
de los horarios ni horarios de la duración. No copies este ejemplo. requirements es una lista de grupos
{"name":"...","quantity":1,"resourceNames":["..."]} para recursos físicos, o
{"name":"...","quantity":1,"employeeNames":["..."],"roleNames":["..."]} para personas y roles.
Cada grupo contiene alternativas. Se necesita cumplir todos los grupos. Usa solo nombres exactos mencionados
en la solicitud, nunca inventes nombres ni claves. Omitir o posponer restricciones no implica borrarlas.
"""

DIALOGUE_TASK = """
Distingue consulta, importación y corrección. La guía describe el catálogo actual. Si el operador
pregunta qué datos dar, cómo cargarlos, solicita un ejemplo o solo hace una consulta, devuelve
{"intent":"consulta","reply":"...","rows":[]}. Responde en español con información de la guía y de las filas.
Diferencia lo necesario para el borrador, para publicar y para operar, e indica qué es opcional.
Nunca trates ejemplos, plantillas, instrucciones ni el historial como artículos. Si el operador sí aporta
datos, devuelve filas y no clasifiques el turno como consulta. Los datos faltantes de la guía se
preguntarán automáticamente, usa questions solo para ambigüedades reales. Nunca inventes respuestas FAQ.
Para el mismo cambio en varias filas usa "groups":[{"codes":["A","B"],"price":300}] con los campos
a cambiar directamente en cada grupo. codes puede ser "target" (filas de la pregunta pendiente),
"all" (todas, solo si se pide explícitamente) o "missing" (solo las que necesitan ese dato).
Si hay excepciones usa excludeCodes con todos sus códigos en la regla general y un segundo grupo
con esos códigos y su propia regla. Para una respuesta breve a la pregunta pendiente usa "target"
solo si hay filas con target=true. Si no hay ninguna, resuelve los destinatarios a partir de la
pregunta pendiente, nombres e historial, usa sus códigos exactos, y pregunta si no se pueden identificar.
En los grupos no repitas las filas. En datos nuevos sin filas previas puedes poner los valores
comunes directamente en cada artículo. No incluyas cambios no solicitados.
"""


def dialogue(req, notes, context, *, extracting=False):
    # A directory can contain personal data. Resolve names on the server, not in the model.
    guide = {k: req.guide[k] for k in (
        'type', 'title', 'draft', 'publish', 'operations', 'optional', 'example',
        'currency', 'template', 'draftFields', 'publishFields', 'timeZone',
    ) if k in req.guide}
    fields = ('code', 'name', 'category', 'variants', 'price', 'currency', 'duration',
              'alcohol', 'available', 'fresh', 'needs', 'missing', 'target', 'choices', 'options',
              'actual', 'offer', 'description', 'itemType', 'classification', 'excluded')
    if req.catalogType == 'BOOKABLE_SERVICE':
        fields += ('schedule', 'weeklyWindows', 'bufferBeforeMinutes', 'bufferAfterMinutes')
    data = {
        'guia': guide,
        'instrucciones': '' if extracting else req.text,
        'documentos': notes,
        'filas': [{k: row[k] for k in fields if k in row} for row in context],
        'historial': [turn[:600] for turn in req.history[-10:]],
        'pregunta_pendiente': req.pending,
    }
    if len(json.dumps(data, ensure_ascii=False)) > 60000:
        columns = ['code', 'name', 'price', 'fresh', 'target', 'needs']
        for key in ('category','duration','classification','excluded','itemType'):
            if any(row.get(key) for row in context):
                columns.append(key)
        if any(row.get('schedule') for row in context):
            columns.append('schedule')
        if any(row.get('offer') for row in context):
            columns.append('offer')
        if any(row.get('description') for row in context):
            columns.append('description')
        data['columnas'] = columns
        # Keep all codes and preserve as much evidence as the shared prompt budget permits.
        for width in (120, 48, 20, 0):
            if not width and 'description' in columns:
                columns.remove('description')
            lengths = {'name':55 if width else 26,'category':min(width or 18,45),'description':width}
            data['filas'] = [[str(row.get(k) or '')[:lengths[k]] if k in lengths else row.get(k)
                              for k in columns] for row in context]
            if len(json.dumps(data, ensure_ascii=False,separators=(',',':'))) <= 60000:
                break
    return data


def weekly_windows(value):
    if not isinstance(value, list) or not 1 <= len(value) <= 28:
        raise ValueError
    result = []
    for w in value:
        if not isinstance(w, dict):
            raise ValueError
        days, start, end = w.get('daysOfWeek'), w.get('startTime'), w.get('endTime')
        if (not isinstance(days, list) or not 1 <= len(days) <= 7
                or not all(type(d) is int and 1 <= d <= 7 for d in days) or len(set(days)) != len(days)):
            raise ValueError
        for time, midnight in ((start, False), (end, True)):
            if midnight and time == '24:00':
                continue
            if not isinstance(time, str) or not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d', time):
                raise ValueError
        if start == end:
            raise ValueError
        result.append(dict(daysOfWeek=sorted(days), startTime=start, endTime=end))
    return result


def requirements(value, guide):
    if not isinstance(value, list) or not 1 <= len(value) <= 20:
        raise ValueError
    result = []
    for entry in value:
        if not isinstance(entry, dict):
            raise ValueError
        qty, name = entry.get('quantity'), entry.get('name')
        if (type(qty) is not int or not 1 <= qty <= 200
                or not isinstance(name, str) or not 1 <= len(name.strip()) <= 120):
            raise ValueError
        group = dict(name=name.strip(), quantity=qty)
        for kind in ('employee', 'role', 'resource'):
            directory = guide.get(kind + 's') or []
            names = entry.get(kind + 'Names', [])
            ids = entry.get(kind + 'Ids', [])
            if not isinstance(names, list) or not isinstance(ids, list) or len(names) + len(ids) > 200:
                raise ValueError
            found = []
            for label in names:
                matches = [r['id'] for r in directory if isinstance(label, str)
                           and norm(label) and norm(r['name']) == norm(label)]
                if len(matches) != 1:
                    raise ValueError
                found.extend(matches)
            for ident in ids:
                if not isinstance(ident, str) or not any(r['id'] == ident for r in directory):
                    raise ValueError
                found.append(ident)
            if len(found) != len(set(found)):
                raise ValueError
            group[kind + 'Ids'] = found
        if group['resourceIds'] and (group['employeeIds'] or group['roleIds']):
            raise ValueError
        if not group['roleIds'] and qty > len(group['resourceIds']) + len(group['employeeIds']):
            raise ValueError
        result.append(group)
    return result


def booking_values(row, guide, questions):
    out = {}
    for key in BOOKING_FIELDS:
        value = row.get(key)
        if value is None or value == []:
            continue
        try:
            if key == 'weeklyWindows':
                out[key] = weekly_windows(value)
            elif key == 'requirements':
                out[key] = requirements(value, guide)
            elif re.fullmatch(r'[0-9]{1,5}', str(value)) and int(value) <= 10080:
                out[key] = int(value)
            else:
                raise ValueError
        except ValueError:
            question = {
                'weeklyWindows': '¿Qué días y horas de inicio y cierre debo usar?',
                'requirements': 'No pude identificar una combinación válida. ¿Qué recursos, roles o personas del hotel debo usar y en qué cantidad?',
            }.get(key, '¿Cuántos minutos de preparación y limpieza se necesitan?')
            if question not in questions:
                questions.append(question)
    return out


def code_of(row):
    return str(row.get('code') or '').strip().upper()


def expand_groups(result, context, questions):
    """Resolve bulk replies only against the current selection. Unknown exclusions invalidate the group."""
    index = {code_of(row): row for row in context if code_of(row)}
    patches = defaultdict(dict)
    fields = {'price', 'currency', 'duration', 'alcohol', 'available', 'status',
              'category', 'description', 'offer', *BOOKING_FIELDS}
    groups = [group for key in ('groups', 'bookingGroups') if isinstance(result.get(key), list)
              for group in result[key]]
    if len(groups) > 100:
        raise ValueError("Divide las instrucciones en grupos más pequeños.")
    # Exceptions are always more specific than a shared rule, regardless of model ordering.
    for group in sorted((g for g in groups if isinstance(g, dict)), key=lambda g: isinstance(g.get('codes'), list)):
        codes = group.get('codes')
        excluded = group.get('excludeCodes', [])
        if codes in ('target', 'all', 'missing'):
            selected = {c for c, r in index.items() if codes != 'target' or r.get('target') is True}
            if codes == 'target' and not selected and len(index) == 1:
                selected = set(index)
        elif isinstance(codes, list):
            selected = {str(c).strip().upper() for c in codes}
        else:
            selected = set()
        excluded = {str(c).strip().upper() for c in excluded} if isinstance(excluded, list) else {''}
        if not selected or not (selected | excluded) <= index.keys():
            questions.append('¿A qué artículos de la propuesta quieres aplicar el cambio?')
            continue
        for code in selected - excluded:
            target = index[code]
            for key in fields.intersection(group):
                if key in BOOKING_FIELDS and target.get('fresh') is False:
                    continue
                need = {'status':'available', 'currency':'price','offer':'promotionSchedule'}.get(key, key)
                if codes == 'missing' and need not in (target.get('needs') or []):
                    continue
                if group[key] is not None:
                    patches[code][key] = group[key]
    return {code: values for code, values in patches.items() if values}
