"""Discover columns in source data. The model chooses columns, never values or executable code."""
from dataclasses import dataclass, field
from decimal import Decimal
import re
from app.services.catalog_files import FIELDS, MAX_ROWS, OFFER_FIELDS, bind_offers, money_column, number, norm
from app.services.catalog_images import item_photos

_PRIVATE = re.compile(r"password|authorization|credential|token|email|phone|cookie|secret|session|api.?key", re.I)
MAX_RECORDS = 6000


class MappingError(ValueError):
    """An ungrounded or ambiguous mapping must not silently produce a partial menu."""


class UnrelatedData(MappingError):
    """The captured payload does not correspond to the visible catalog."""


@dataclass(eq=False)
class Record:
    values: dict
    parent: object = None
    offer_windows: object = None
    photos: list = field(default_factory=list)


@dataclass
class Table:
    path: str
    parent: str
    columns: set = field(default_factory=set)
    parts: dict = field(default_factory=dict)


def _flatten(obj, prefix="", depth=0):
    if depth > 10:
        raise MappingError("El JSON tiene demasiados niveles.")
    fields, children = {}, {}
    for key, value in obj.items():
        if not key or len(key)>100 or _PRIVATE.search(key):
            continue
        col = prefix + key.replace("~","~0").replace(".","~1")
        if isinstance(value, dict):
            nested, lists = _flatten(value, col+".", depth+1)
            fields.update(nested)
            children.update(lists)
        elif isinstance(value,list) and (norm(col) in ('offerwindows','promotionwindows','promowindows')
                                       or any(isinstance(x,(dict,list)) for x in value)):
            children[col] = value
        elif value is not None and (not isinstance(value,list) or value):
            fields[col] = value
    return fields, children


def _visible(value, text):
    return isinstance(value,str) and len(value.strip())>=2 and " ".join(value.casefold().split()) in text


def _example(value):
    if isinstance(value,list):
        return [_example(x) for x in value[:6]]
    if isinstance(value,str):
        if re.search(r"https?://|[\w.-]+@[\w.-]+|Bearer\s",value,re.I):
            return "[omitido]"
        return value[:90]
    return value


class Collections:
    def __init__(self):
        self.tables = {}
        self.count = 0
        self.text = {}

    def add(self, source, documents, text=None, *, base_url=""):
        if text is not None:
            self.text[source] = " ".join(text.casefold().split())
        for document in documents:
            self._add(source, document if isinstance(document,list) else [document], "$", "", None, 0, base_url)

    def _add(self, source, items, path, parent_table, parent, depth, base_url):
        if depth>10:
            raise MappingError("Demasiados niveles en el catálogo.")
        objects = [item for item in items if isinstance(item,dict)]
        rows = [_flatten(item) for item in objects]
        if not rows:
            return
        self.count += len(rows)
        if self.count > MAX_RECORDS:
            raise MappingError("Hay demasiados registros. Importa una sección a la vez.")
        keys = set().union(*(values.keys() for values,_ in rows))
        if len(keys)>160:
            raise MappingError("La colección tiene demasiadas columnas.")
        # Combine repeated collections across sections, retaining the source of each row.
        for table_id, table in self.tables.items():
            if table.path==path and table.parent==parent_table and (
                not (keys or table.columns) or len(keys & table.columns)*3 >= 2*len(keys | table.columns)
            ):
                break
        else:
            if len(self.tables)>=60:
                raise MappingError("Demasiadas estructuras distintas. Separa las fuentes.")
            table_id = "T"+str(len(self.tables)+1)
            table = self.tables[table_id] = Table(path,parent_table)
        table.columns.update(keys)
        for obj,(values,children) in zip(objects,rows):
            row = Record(values,parent,photos=item_photos(obj, base_url))
            table.parts.setdefault(source,[]).append(row)
            for name,children_rows in children.items():
                if norm(name) in ('offerwindows','promotionwindows','promowindows'):
                    # These are validated directly as weekly windows, not as a
                    # separate product collection or references to add-ons.
                    row.offer_windows = children_rows
                    continue
                self._add(source,children_rows,path+"."+name,table_id,row,depth+1,base_url)

    def references(self,tid):
        """Discover array-to-key joins by matching values only within the same source."""
        table=self.tables[tid]
        arrays={}
        for src,rows in table.parts.items():
            for row in rows:
                for col,val in row.values.items():
                    if isinstance(val,list) and val:
                        arrays.setdefault(col,set()).update((src,str(x)) for x in val)
        links=[]
        for col,refs in arrays.items():
            for other_id,other in self.tables.items():
                if other is table or not all(src in other.parts for src,_ in refs):
                    continue
                for field_name in sorted(other.columns):
                    ids=[(src,str(r.values[field_name])) for src,rows in other.parts.items() for r in rows
                         if field_name in r.values and not isinstance(r.values[field_name],list)]
                    if len(ids)==len(set(ids)) and refs.issubset(ids):
                        links.append(dict(table=other_id, **{"from":col,"to":field_name}))
        return links

    def sample(self):
        samples = {}
        for tid,table in self.tables.items():
            if not table.columns:
                continue
            rows = [r.values for part in table.parts.values() for r in part]
            # Prefer records with nonempty arrays to reveal links to option or lookup tables.
            examples = sorted(rows,key=lambda r:(sum(isinstance(x,list) for x in r.values()),len(r)),reverse=True)
            hits = set()
            for src,part in table.parts.items():
                if src in self.text:
                    hits.update(k for r in part for k,v in r.values.items() if _visible(v,self.text[src]))
            parent = self.tables.get(table.parent)
            inherited = ["../"+k for k in sorted(parent.columns)] if parent else []
            samples[tid] = dict(path=table.path,parent=table.parent if inherited else "",
                                columns=sorted(table.columns)+inherited,
                                visible=sorted(hits),count=len(rows),links=self.references(tid),
                                examples=[{k:_example(v) for k,v in x.items()} for x in examples[:2]])
        # Exclude unrelated web responses (telemetry, application settings).
        # Keep related child and lookup tables even when option names only appear in dialogs.
        include = {tid for tid, sample in samples.items()
                   if sample["visible"] or any(src not in self.text for src in self.tables[tid].parts)}
        while True:
            before = len(include)
            for tid, sample in samples.items():
                if tid in include:
                    include.update(link["table"] for link in sample["links"])
                if sample["parent"] in include:
                    include.add(tid)
            if len(include)==before:
                break
        return {tid:sample for tid,sample in samples.items() if tid in include}

    def bind_options(self,specs):
        # Only infer optional add-ons when a unique, source-local key relation
        # and the meaning of the fields agree. Never promote a lookup to an item.
        children=set()
        for spec in specs:
            if not isinstance(spec,dict) or not isinstance(spec.get("fields"),dict):
                raise MappingError("Faltan los campos de una tabla.")
            parent=self.table(spec)
            options=spec.setdefault("options",[])
            if not isinstance(options,list) or not all(isinstance(o,dict) for o in options):
                raise MappingError("Revisa las opciones del artículo.")
            refs=self.references(spec["table"])
            for link in refs:
                child=self.tables[link["table"]]
                words=norm(child.path.split(".")[-1])+norm(link["from"])
                # Some sources call a list of separately priced add-ons "aggregates".
                # Require an actual ID array and matching item columns in the lookup.
                # An aggregate of sales or other statistics is not a product option.
                priced_additions = (
                    norm(link["from"]) in {"agregados","agregadas","aggregates","additions"}
                    and child.parent != spec["table"]
                    and all(isinstance(spec["fields"].get(k),str) and
                            spec["fields"][k] in child.columns for k in ("name","price"))
                    and spec["fields"]["name"] != spec["fields"]["price"]
                )
                if not priced_additions and not re.search("extra|complement|addon|supplement|topping|adicional|zusatz|garniture",words):
                    continue
                if sum(r["from"]==link["from"] for r in refs)!=1:
                    raise MappingError("Hay varias relaciones posibles para los complementos.")
                mapped=[o for o in options if o.get("table")==link["table"]]
                if len(mapped)>1:
                    raise MappingError("Hay varias interpretaciones para los complementos.")
                option=mapped[0] if mapped else {}
                fields=option.setdefault("fields",{})
                if not isinstance(fields,dict):
                    raise MappingError("No se identificaron los campos del complemento.")
                for attr,aliases in (("name",{"name","label","nombre","nom","title","titulo","bezeichnung"}),
                                     ("price",{"amount","price","precio","prix","cost","costo","preis","delta","surcharge","recargo","extra"})):
                    if fields.get(attr) in child.columns:
                        continue
                    column=spec["fields"].get(attr)
                    matches=[c for c in child.columns if norm(c) in aliases]
                    if column in child.columns:
                        fields[attr]=column
                    elif len(matches)==1:
                        fields[attr]=matches[0]
                    else:
                        raise MappingError("Identifica nombre y recargo de la tabla "+link["table"])
                option.update(link,kind="extra",mode="delta")
                if not mapped:
                    options.append(option)
            for option in options:
                table=self.table(option)
                children.add(option["table"])
                fields=option.get("fields")
                if not isinstance(fields,dict):
                    raise MappingError("Faltan las columnas de una opción.")
                # A nested option already belongs to a single record. Joining by
                # IDs suggested for an independent table would mix different items.
                if table.parent == spec["table"]:
                    option.pop("from", None)
                    option.pop("to", None)
                    if norm(table.path.split(".")[-1]) in {"variants","variations","variantes","variaciones"}:
                        option["kind"] = "variant"
                for col in sorted(table.columns):
                    if norm(col) in {"active","isactive","activo","activa","enabled","isenabled","actif","aktiv"}:
                        fields["active"]=col
                        break
            # A priced child array cannot silently disappear from the proposal.
            for tid,t in self.tables.items():
                if t.parent==spec["table"] and re.search(r"varian|variacion|variation|option|opcion",norm(t.path.split(".")[-1])):
                    if any(norm(c) in {"price","precio","amount","prix","cost","delta","preis"} for c in t.columns) and not any(o.get("table")==tid for o in options):
                        raise MappingError("Incluye las opciones anidadas de "+tid+" en la tabla "+spec["table"])
        specs[:]=[s for s in specs if s["table"] not in children]
        if children and not specs:
            raise MappingError("Las tablas tienen referencias circulares.")

    def apply(self, response):
        specs = response.get("maps")
        if not isinstance(specs,list) or len(specs)>12:
            raise MappingError("No se pudo confirmar la estructura del catálogo.")
        if not specs and any(src not in self.text for t in self.tables.values() for src in t.parts):
            raise MappingError("Falta el mapa principal del JSON. Identifica la tabla de artículos aunque esté anidada.")
        self.bind_options(specs)
        result, seen = {}, set()
        for spec in specs:
            table = self.table(spec)
            if spec["table"] in seen:
                raise MappingError("Hay más de una interpretación para la misma tabla.")
            seen.add(spec["table"])
            fields = self.fields(table,spec,{"name","code","category","description","price","currency",
                                              "duration","active","available","alcohol","itemType",*OFFER_FIELDS,
                                              "schedule","bufferBeforeMinutes","bufferAfterMinutes"})
            if "name" not in fields:
                raise MappingError("No se identificó el nombre.")
            # Selling/delivery flags are not interchangeable with an item's lifecycle.
            aliases = {"active","isactive","activo","activa","habilitado","enabled","isenabled",
                       "available","isavailable","disponible","availability","verfugbar","disponiblealaventa",
                       "instock","enstock","disponibilite","actif","aktiv","disponibilidad","status","estado"}
            for attr in ("active","available"):
                if attr in fields and norm(fields[attr].split(".")[-1]) not in aliases:
                    del fields[attr]
            for col in sorted(table.columns):
                k=norm(col)
                if k in {"active","isactive","activo","activa","enabled","isenabled","actif","aktiv"}:
                    fields.setdefault("active",col)
                elif k in {"available","isavailable","disponible","instock","verfugbar"}:
                    fields.setdefault("available",col)
                elif k in FIELDS['itemType'].split('|'):
                    fields.setdefault("itemType",col)
            spec["fields"]=bind_offers(table.columns, fields)
            options = spec.get("options") or []
            if not isinstance(options,list) or len(options)>12:
                raise MappingError("Revisa las opciones del catálogo.")
            links = [self.link(table,opt) for opt in options]
            refs=self.references(spec["table"])
            missing={x["from"] for x in refs} - {o.get("from") for o in options}
            if missing:
                raise MappingError("Hay referencias sin interpretar. Usa los enlaces verificados en links para las opciones.")
            if len({opt["table"] for opt in options}) != len(options):
                raise MappingError("Verifica si hay opciones duplicadas.")
            lookup=spec.get("categoryLookup")
            categories=self.lookup(table,lookup) if lookup else None
            for src, records in table.parts.items():
                if src in self.text:
                    matches = sum(_visible(get(r,fields["name"]),self.text[src]) for r in records)
                    if matches < min(3,len(records)):
                        raise UnrelatedData("Los nombres detectados no coinciden con la página.")
                for record in records:
                    row = project(record,fields,links,src)
                    warnings=row.setdefault("sourceWarnings",[])
                    if categories is not None:
                        cat_key=record.values.get(lookup["from"])
                        if cat_key is not None:
                            row["category"]=categories.get((src,str(cat_key)))
                            if not row["category"]:
                                warnings.append("No se encontró la categoría vinculada.")
                    if "price" in fields and row.get("price") in (None,""):
                        warnings.append("Falta el precio de este artículo.")
                    result.setdefault(src,[]).append(row)
                    if len(result[src])>MAX_ROWS:
                        raise MappingError("Máximo 500 artículos.")
        return result

    def table(self, spec):
        if not isinstance(spec,dict) or not isinstance(spec.get("table"),str) or spec["table"] not in self.tables:
            raise MappingError("La tabla indicada no existe.")
        return self.tables[spec["table"]]

    def fields(self, table, spec, allowed):
        fields = spec.get("fields")
        if not isinstance(fields,dict):
            raise MappingError("Falta el mapeo de columnas.")
        known = set(table.columns)
        if table.parent:
            known.update("../"+k for k in self.tables[table.parent].columns)
        out = {}
        for key,column in fields.items():
            if key not in allowed or column is None or column=="":
                continue
            if not isinstance(column,str) or column not in known:
                raise MappingError("El mapeo contiene una columna desconocida.")
            out[key]=column
        return out

    def lookup(self,table,spec):
        related=self.table(spec)
        left,right,label=spec.get("from"),spec.get("to"),spec.get("label")
        if not all(isinstance(k,str) for k in (left,right,label)) or left not in table.columns or not {right,label}<=related.columns:
            raise MappingError("Revisa el vínculo de categorías.")
        labels={}
        for src,records in related.parts.items():
            for row in records:
                key=(src,str(row.values.get(right)))
                if key in labels or not isinstance(row.values.get(label),str):
                    raise MappingError("La categoría es ambigua.")
                labels[key]=row.values[label]
        return labels

    def link(self, table, spec):
        related = self.table(spec)
        fields = self.fields(related,spec,{"name","group","price","active"})
        kind, mode = spec.get("kind"),spec.get("mode")
        if "name" not in fields or kind not in ("variant","extra") or mode not in ("total","delta"):
            raise MappingError("No se identificó el tipo o el precio de las opciones.")
        left,right = spec.get("from"),spec.get("to")
        index = {}
        if left is not None or right is not None:
            if (not isinstance(left,str) or left not in table.columns
                    or not isinstance(right,str) or right not in related.columns):
                raise MappingError("El vínculo entre tablas no existe.")
            for src,records in related.parts.items():
                for r in records:
                    if r.values.get(right) is not None:
                        index.setdefault((src,str(r.values[right])),[]).append(r)
        else:
            ancestor = related
            while ancestor is not table and ancestor.parent:
                ancestor = self.tables[ancestor.parent]
            if ancestor is not table or related is table:
                raise MappingError("Falta indicar cómo unir las opciones.")
            for records in related.parts.values():
                for r in records:
                    node, owner = related,r
                    while node is not table:
                        node,owner = self.tables[node.parent],owner.parent
                    index.setdefault(owner,[]).append(r)
        return fields,kind,mode,left,index,minor_units(fields)


def get(record, column):
    if not column:
        return None
    if column.startswith("../"):
        return record.parent.values.get(column[3:]) if record.parent else None
    return record.values.get(column)


def inactive(value):
    return str(value).strip().casefold() in ("0","false","no","inactive","inactivo","disabled")


def minor_units(fields):
    # Never let a model guess a scale from the magnitude of an amount.
    return money_column(fields.get("price",""))[1]


def amount(value, minor):
    parsed = number(value)
    if parsed is None or (minor and Decimal(parsed)%1):
        raise MappingError("Hay un importe ambiguo. Revisa los precios o las unidades.")
    return Decimal(parsed)/100 if minor else Decimal(parsed)


def project(record,fields,links,src):
    row = {k:get(record,col) for k,col in fields.items() if get(record,col) is not None}
    if (not isinstance(row.get("name"),str) or not row["name"].strip()
            or any(isinstance(v,(list,dict)) for v in row.values())):
        raise MappingError("Un artículo tiene datos incompletos o no escalares.")
    if record.offer_windows is not None:
        row['offerWindows'] = record.offer_windows
    if record.photos:
        row['_photos'] = record.photos
    if type(row.get("code")) is int:
        row["code"]="I"+str(row["code"])
    if "currency" in row:
        symbol=str(row["currency"]).strip().upper()
        row["currency"]={"MX$":"MXN","US$":"USD","€":"EUR","£":"GBP","R$":"BRL","CA$":"CAD","AU$":"AUD"}.get(symbol,symbol)
    status = row.pop("available",None)
    active = row.pop("active",None)
    if status is None or inactive(active):
        status = active
    if status is not None:
        row["status"]=status
    minor=minor_units(fields)
    base=amount(row["price"],minor) if row.get("price") not in (None,"") else None
    for key in ("offer", "offerAmount", "offerPrice"):
        if key in row and money_column(fields[key])[1] and number(row[key]) is not None:
            row[key] = str(amount(row[key],True))
    options=[]
    for mapping,kind,mode,left,index,cents in links:
        if left:
            keys=record.values.get(left,[])
            candidates=[]
            for key in keys if isinstance(keys,list) else [keys]:
                if key is None:
                    continue
                matches=index.get((src,str(key)),[])
                if isinstance(keys,list) and len(matches)!=1:
                    raise MappingError("Hay referencias a opciones ausentes o duplicadas.")
                candidates.extend(matches)
        else:
            candidates=index.get(record,[])
        for choice in candidates:
            if inactive(get(choice,mapping.get("active"))):
                continue
            name=get(choice,mapping["name"])
            group=get(choice,mapping.get("group")) or ("Extras" if kind=="extra" else "Variante")
            if type(name) in (int,float):
                name=str(name)
            if type(group) in (int,float):
                group=str(group)
            if not isinstance(name,str) or not name.strip() or not isinstance(group,str):
                raise MappingError("Falta el nombre de una opción.")
            price=get(choice,mapping.get("price"))
            if price is None and (mode=="total" or "price" in mapping):
                raise MappingError("No se pudo establecer el precio de una opción.")
            options.append((kind,mode,group,name,amount(price if price is not None else 0,cents)))
            if len(options)>150:
                raise MappingError("Demasiadas opciones en un artículo.")
    totals=[p for kind,mode,_,_,p in options if kind=="variant" and mode=="total"]
    warnings=[]
    if totals:
        if len({group for kind,mode,group,_,_ in options if kind=="variant" and mode=="total"})>1:
            warnings.append("Verifica los precios de las distintas combinaciones.")
        base=min(totals)
    if links:
        row["optionsProvided"]=True
    row["sourceWarnings"]=warnings
    if base is not None:
        row["price"]=str(base)
    row["options"]=[]
    for kind,mode,group,name,price in options:
        if mode=="total":
            if base is None or price<base:
                raise MappingError("Confirma los precios de las opciones.")
            price-=base
        row["options"].append(dict(kind=kind,group=group,name=name,extra=str(price)))
    row["variants"]=len(options)
    return row


TASK = """Convierte estas muestras de cualquier idioma a un mapa de columnas JSON. No extraigas los valores, no generes código.
Cada tabla con ejemplos puede ser la tabla principal salvo si es destino de links de otra tabla (tabla auxiliar, enlazar en options y nunca en maps), incluso si su ID no es T1, tiene un solo registro o viene de un objeto anidado. parent vacío solo indica que no hay más atributos heredados.
El ÚNICO campo necesario es name. Asigna todo lo que puedas reconocer por el significado de los campos y ejemplos, aunque no haya categoría, identificador, moneda, opciones o precio. No solicites atributos opcionales faltantes. Usa las columnas ../ del padre para la categoría cuando corresponda.
En FAQ, cualquier tabla de pares pregunta/respuesta es una tabla principal, asigna name a la pregunta y description a la respuesta. En reservas identifica el título del servicio, los minutos y la tarifa incluso en centavos.
Ejemplo de formato (las columnas reales pueden ser totalmente distintas):
{"maps":[{"table":"T1","fields":{"code":"id","name":"label","category":"../title","price":"cost","currency":"unit"},
"options":[{"table":"T2","kind":"variant","mode":"total","fields":{"name":"label","group":"sizeGroup","price":"value"}},
{"table":"T3","kind":"extra","mode":"delta","from":"refs","to":"id","fields":{"name":"label","price":"cost"}}]}],"questions":[]}
Para una categoría en otra tabla puedes añadir "categoryLookup":{"table":"T4","from":"categoryId","to":"id","label":"title"} al mapa principal únicamente si el nombre de la categoría no está disponible en la propia fila ni en su padre.
Usa active y available solo para estado y disponibilidad global, nunca entrega, visibilidad de imágenes o recomendaciones. Para opciones anidadas sin referencias usa la relación padre sin from ni to. No propongas un vínculo si no existe.
Usa los IDs y nombres de columnas EXACTOS de la muestra. Un mapa por tabla de artículos principales, sin categorías, imágenes, anuncios, opciones ni recomendaciones como artículos.
fields puede incluir SOLO name, code, itemType (naturaleza del artículo), category, description, price, currency, duration (minutos), active, available, alcohol, schedule (texto de horarios semanales), bufferBeforeMinutes, bufferAfterMinutes y estos campos opcionales de promoción: offerPrice (precio final), offerPercent (porcentaje), offerAmount (importe a descontar), offerDiscount (descuento de unidad incierta), offer (oferta), offerType, offerName, offerCurrency, offerStartDate, offerEndDate, offerSchedule, offerDays, offerStartTime, offerEndTime. Para FAQ name=pregunta, description=respuesta.
Prefiere el nombre visible, identificador propio estable, descripción completa y precio normal del servicio en el establecimiento. No uses ofertas como precio base.
Distingue precio original de precio en oferta y solo usa ofertas del MISMO canal que el precio base. No trates una diferencia de precio entre dos secciones como una oferta. La falta de horarios o vigencia de una oferta no requiere una pregunta en este paso.
En fields usa ../campo para el padre inmediato o la clave plana exacta para un atributo anidado. No hagas cálculos. Mapea la columna de precio original independiente de su escala.
links contiene uniones por IDs ya verificadas en todas las secciones. Si apuntan a complementos, usa literalmente table/from/to de cada link al definir la opción. No conviertas etiquetas, imágenes ni categorías en extras.
Incluye TODAS las variantes obligatorias (kind variant) y complementos opcionales (kind extra) con fields name, price, group (solo si nombra un grupo real), active si existen. mode total para precio completo por variante, delta para recargo. Para opciones descendientes omite from/to; para tablas independientes relaciona por from (campo de ID o lista de IDs del artículo) y to (columna de la otra tabla).
Omite campos inexistentes, no supongas precios ni moneda. Si hay ambigüedad pregunta en questions. Sin catálogo claro devuelve maps vacía."""
