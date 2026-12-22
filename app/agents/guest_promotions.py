"""Guest-facing promotions. The server owns eligibility, amounts and local time."""
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field, ValidationError

from app.schemas.v2_turns import DomainToolName
from app.services.chatbotinn_client import get_guest_promotions


class _Window(BaseModel):
    startTime: str = Field(pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    endTime: str = Field(pattern=r"^(?:(?:[01]\d|2[0-3]):[0-5]\d|24:00)$")


class _Promotion(BaseModel):
    name: str = Field(min_length=1)
    description: str | None = None
    type: Literal["PERCENT", "AMOUNT", "SPECIAL_PRICE"]
    value: Decimal = Field(gt=0, max_digits=14, decimal_places=2)
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    includeExtras: bool
    scope: Literal["ALL", "SERVICE", "CATALOG", "CATEGORY", "ITEM"]
    offeringCodes: list[str] = Field(min_length=1)
    targets: list[str]
    exclusions: list[str]
    windows: list[_Window]
    activeNow: bool


def _label(text: str) -> str:
    return " ".join(text.split()).replace("*", "")


def _list(names: list[str], en: bool) -> str:
    if len(names) > 3:
        return _list(names[:3], en) + (" and others" if en else " y otros")
    return ", ".join(_label(name)[:58] for name in names)


def _card(offer: _Promotion, services, en: bool) -> str:
    value = format(offer.value, "f")
    if "." in value:
        value = value.rstrip("0").rstrip(".")
    if offer.type == "PERCENT":
        benefit = value + ("% off" if en else "% de descuento")
    elif offer.type == "AMOUNT":
        benefit = f"{value} {offer.currency}" + (" off" if en else " de descuento")
    else:
        benefit = ("Special price " if en else "Precio especial ") + f"{value} {offer.currency}"
    lines = [f"*{_label(offer.name)[:100]}* · {benefit}"]
    if offer.scope in {"ALL", "SERVICE"}:
        lines.append(_list([service.name for service in services], en))
    else:
        lines.append(_list(offer.targets, en))
    if offer.exclusions:
        lines.append(("Excludes " if en else "Excepto ") + _list(offer.exclusions, en))
    hours = ", ".join(f"{window.startTime}–{window.endTime}" for window in offer.windows)
    hours = hours or ("All day" if en else "Todo el día")
    if all(service.guestExperience == "WEB_BOOKING" for service in services):
        hours = ("Appointments starting " if en else "Inicio de la cita · ") + hours
    lines.append(hours)
    if not offer.includeExtras:
        lines.append("Extras charged separately" if en else "Extras por separado")
    return "\n".join(lines)


def _buttons(services, body, allowed_tools, en):
    options = []
    types = [s.guestExperience for s in services.values()]
    actions = {"WEB_ORDER": "Open menu" if en else "Ver menú",
               "WEB_BOOKING": "Open calendar" if en else "Ver calendario"}
    for service in services.values():
        tool = {"WEB_ORDER": DomainToolName.OPEN_GUEST_ORDER_SESSION,
                "WEB_BOOKING": DomainToolName.OPEN_GUEST_BOOKING_SESSION}.get(service.guestExperience)
        if tool and tool in allowed_tools:
            label = (actions[service.guestExperience] if types.count(service.guestExperience) == 1
                     else _label(service.name)[:20])
            options.append({"id": "offering:" + service.offeringCode, "label": label})
    if 0 < len(options) <= 3 and len(body) <= 1024 and len({o["label"] for o in options}) == len(options):
        return {"type": "BUTTONS", "body": body, "options": options}
    return None


def promotion_message(request, scope) -> dict:
    """Respond to a scoped information request without opening or changing a folio."""
    locale = request.guest.preferredLanguage
    en = not locale.lower().startswith("es")

    def message(text, services=None):
        return {"purpose": "ANSWER", "language": locale, "text": text,
                "interaction": _buttons(services or {}, text, request.toolPolicy.allowedTools, en)}

    available = {o.offeringCode: o for o in request.availableOfferings
                 if o.executionMode != "KNOWLEDGE" and scope.offeringCode in (None, "FAQ", o.offeringCode)}
    if scope.promotionQuery == "OTHER_DATE":
        return message("I can only check today's offers. For a future appointment, check the price in the calendar."
                       if en else "Solo puedo consultar las promociones de hoy. Para una cita en otra fecha, revisa el precio en el calendario.",
                       available)
    failed = ("I couldn't check the offers just now. Please try again in a moment." if en else
              "No pude consultar las promociones. Inténtalo de nuevo en un momento.")
    data = get_guest_promotions()
    if data is None:
        return message(failed)
    try:
        offers = [_Promotion.model_validate(row) for row in data["promotions"]]
    except ValidationError:
        return message(failed)
    now = scope.promotionQuery == "NOW"
    cards, services = [], {}
    for offer in sorted(offers, key=lambda o: not o.activeNow):
        eligible = [available[code] for code in offer.offeringCodes if code in available]
        if not eligible or (now and not offer.activeNow):
            continue
        if offer.scope not in {"ALL", "SERVICE"} and not offer.targets:
            return message(failed)
        cards.append(_card(offer, eligible, en))
        services.update({o.offeringCode: o for o in eligible})
    if not cards:
        if now:
            return message("There are no active offers right now." if en else "Por ahora no hay promociones activas.")
        return message("No offers are listed for today." if en else "No hay promociones publicadas para hoy.")
    title = ("*Current offers*" if en else "*Promociones de este momento*") if now else (
        "*Today's offers*" if en else "*Promociones de hoy*")
    footer = ("Hotel time. Offers cannot be combined. Check availability and the final price before confirming." if en else
              "Hora del hotel. Las promociones no se acumulan. Revisa la disponibilidad y el precio final antes de confirmar.")
    text = title
    for i, card in enumerate(cards):
        if i >= 5 or len(text) + len(card) > 3000:
            text += ("\n\nMore offers in the menu or calendar." if en else
                     "\n\nConsulta más promociones en el menú o el calendario.")
            break
        text += "\n\n" + card
    return message(text + "\n\n" + footer, services)
