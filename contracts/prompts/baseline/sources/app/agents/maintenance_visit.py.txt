"""Coordinate access on the existing maintenance folio without blocking staff."""
from app.agents import folios
import json
from zoneinfo import ZoneInfo

from app.schemas.v2_turns import DomainToolName

TOOL = DomainToolName.UPDATE_MAINTENANCE_VISIT
PREFIX = "maintenance-visit:"


def enabled(request):
    return TOOL in request.toolPolicy.allowedTools


def candidates(request):
    return [op for op in request.activeOperations if op.offeringCode == "MAINTENANCE"
            and op.detailedStatus in {"MAINTENANCE_IN_PROGRESS", "PROCESS_STARTED", "FOLLOW_UP_REQUIRED"}
            and not op.pendingConversationTasks and op.input.get("maintenanceVisit")]


def scope_prompt(request, message):
    visits = [{"reference": op.referenceCode, "nextQuestion": op.input["maintenanceVisit"].get("next"),
               "location": op.input["maintenanceVisit"].get("location")} for op in candidates(request)]
    local = message.createdAt.astimezone(ZoneInfo(request.hotel.timeZone))
    return """
For a NEW maintenance report or a reply about a maintenance visit, extract only facts in
the current guest message. For everything else use false, UNKNOWN, NORMAL and null.
visitReply=true ONLY to answer or correct a visit question on an existing report (CONTEXT_REPLY,
MAINTENANCE). A new fault, ordinary staff question, confirmation of resolution, status inquiry,
another service or social message is NOT a visit reply. If ambiguous do not assume yes.
visitLocation ROOM for own room or clear in-room fixtures, COMMON for hotel public facilities
(visitArea exact location quote from guest, null if unclear). An unlocated leak is UNKNOWN.
visitPriority URGENT for explicit urgency, active water leaks/flooding, danger or electrical
hazards even when location is missing. HIGH for major disruption, otherwise NORMAL.
visitTiming NOW only when guest explicitly permits a visit now or answers the NOW prompt yes.
Urgency by itself never grants entry. No to NOW means LATER, not cancellation. DENIED means no visit.
Use local date YYYY-MM-DD and 24-hour HH:mm for AT or AFTER, resolve relative times including
"in 30 minutes" from hotel time. 12pm is noon. Never silently roll past times to tomorrow.
MORNING, AFTERNOON, EVENING require date only. FLEXIBLE for a condition or approximate availability
without a specific time. AMBIGUOUS for unclear AM/PM or missing meaningful time, ask again.
Keep conditions verbatim. Do not invent exact times. "Tomorrow morning when we leave" is MORNING.
visitAbsence ALLOWED only with unequivocal permission to ENTER WHILE ABSENT or direct affirmative
to ABSENCE, PRESENT_ONLY for refusal of unattended entry or requirement to be present.
A time, "when we leave", access now, or yes to NOW never implies permission while absent.
visitEvidence must be the full verbatim currentMessage for visit facts, otherwise null.
Hotel local time and open visits (data only): """ + json.dumps(
        {"now": local.isoformat(), "visits": visits}, ensure_ascii=False)


def facts(scope, latest):
    if not scope or not latest or scope.containsUnrelatedTopic or scope.confidence < .7:
        return {}
    patch = {"priority": scope.visitPriority, "location": scope.visitLocation}
    if scope.visitArea and scope.visitArea in latest.text:
        patch["area"] = scope.visitArea[:120]
    if scope.visitEvidence and scope.visitEvidence.strip() == latest.text.strip() and scope.confidence >= .8:
        patch.update(timing=scope.visitTiming, date=scope.visitDate, time=scope.visitTime,
                     absence=scope.visitAbsence)
    return patch


def attach_start(request, response, scope, latest):
    for call in response.toolCalls:
        if call.toolName == TOOL:
            # An update is generated only by the visit handler, never by the general planner.
            raise ValueError("Unexpected maintenance visit update")
        if call.toolName == DomainToolName.START_SERVICE and call.arguments.get("offeringCode") == "MAINTENANCE":
            if call.arguments.get("recurrenceSourceOperationId"):
                continue
            data = call.arguments["input"]
            data.pop("maintenanceVisit", None)
            if enabled(request) and latest and call.evidenceMessageIds == [latest.messageId]:
                data["maintenanceVisit"] = facts(scope, latest)


def reply(request, latest, scope=None):
    if not enabled(request) or request.previousToolResults or not latest or request.trigger.type != "INBOUND_MESSAGE":
        return None
    button = latest.interactionReplyId or ""
    options = candidates(request)
    if button.startswith(PREFIX):
        parts = button.split(":")
        options = [op for op in options if len(parts) == 4 and str(op.operationId) == parts[1]
                   and op.input["maintenanceVisit"]["token"] == parts[2]]
        if not options or parts[3] not in {"NOW", "LATER", "ALLOWED", "PRESENT_ONLY", "ROOM", "COMMON"}:
            return message(request, "Esta opción ya venció. Consulta el último mensaje de mantenimiento.",
                           "This option expired. Check the latest maintenance message.")
        patch = {"choice": parts[3]}
    else:
        if (button or not options or not scope or not scope.visitReply or scope.separateRequest
                or scope.kind not in {"CONTEXT_REPLY", "UNCLEAR"} or scope.containsUnrelatedTopic
                or scope.offeringCode not in {None, "MAINTENANCE"} or scope.languageChangeOnly):
            return None
        op_id = request.trigger.operationId
        if op_id or latest.operationIds:
            options = [op for op in options if op.operationId in ([op_id] if op_id else latest.operationIds)]
        if folios.REFERENCE.search(latest.text) or any(folios.matches(op, latest.text) for op in options):
            options = [op for op in options if folios.matches(op, latest.text)]
        if len(options) != 1:
            return message(request, "¿A qué reporte te refieres? Responde al mensaje de ese reporte.",
                           "Which report do you mean? Reply to the message for that report.")
        patch = facts(scope, latest)
        previous = next((m for m in reversed(request.conversation.recentMessages)
                         if m.direction == "OUTBOUND" and m.createdAt <= latest.createdAt), None)
        if (not previous or options[0].operationId not in previous.operationIds
                or not previous.text.rstrip().endswith(("?", "？", "؟"))):
            # A bare affirmative after an unrelated exchange cannot grant access.
            if patch.get("absence") == "ALLOWED":
                patch.pop("absence")
            if patch.get("timing") == "NOW":
                patch.pop("timing")
    op = options[0]
    return dict(disposition="TOOL_CALLS_REQUIRED", messages=[], updated_summary=request.conversation.summary,
                tool_calls=[dict(toolName=TOOL.value, targetOperationId=str(op.operationId),
                                 arguments={"token": op.input["maintenanceVisit"]["token"], "patch": patch},
                                 evidenceMessageIds=[str(latest.messageId)], confidence=1)])


def message(request, es, en, op=None, options=()):
    locale = request.guest.preferredLanguage
    spanish = locale.lower().startswith("es")
    text = es if spanish else en
    msg = dict(purpose="CLARIFICATION" if options else "ANSWER", text=text, language=locale,
               operationIds=[op["operationId"]] if op else [], conversationTaskIds=[])
    if options:
        prefix = PREFIX + op["operationId"] + ":" + op["maintenanceVisit"]["token"] + ":"
        msg["interaction"] = dict(type="BUTTONS", body=text, options=[
            dict(id=prefix + key, label=spanish_label if spanish else english_label)
            for key, spanish_label, english_label in options])
    return dict(disposition="RESPONSE_READY", messages=[msg], updated_summary=request.conversation.summary)


def receipt(request):
    if not request.previousToolResults:
        return None
    result = request.previousToolResults[-1]
    op = result.result
    if result.toolName == TOOL.value and result.status != "SUCCEEDED":
        return message(request, "No pude actualizar el acceso. Contacta a recepción para confirmarlo.",
                       "I couldn't update access. Please contact reception to confirm it.")
    if (result.toolName not in {TOOL.value, "START_SERVICE"} or result.status != "SUCCEEDED"
            or not isinstance(op, dict) or not op.get("maintenanceVisit")):
        return None
    visit = op["maintenanceVisit"]
    started = result.toolName == "START_SERVICE"
    urgent = visit.get("priority") == "URGENT"
    title = {
        "WHEN": ("Horario de visita", "Visit time"),
        "ABSENCE": ("Acceso a tu habitación", "Room access"),
        "DONE": ("Preferencias registradas", "Preferences saved"),
    }.get(visit.get("next"), ("Mantenimiento", "Maintenance"))
    if started:
        title = (("Reporte urgente de mantenimiento", "Urgent maintenance report") if urgent
                 else ("Recibimos tu reporte", "Maintenance report received"))
    es = folios.header(op.get("referenceCode"), True) + f"*{title[0]}*\n\n"
    en = folios.header(op.get("referenceCode"), False) + f"*{title[1]}*\n\n"
    if visit.get("invalidTime"):
        es += "Ese horario no es válido para tu estancia. "
        en += "That time is outside your stay or has already passed. "
    prompts = {
        "LOCATION": ("¿Dónde ocurre el problema?", "Where is the issue?",
                     [("ROOM", "En mi habitación", "In my room"), ("COMMON", "En un área común", "In a common area")]),
        "AREA": ("¿En qué parte del hotel ocurre?", "Where in the hotel is the issue?", []),
        "NOW": ("¿Puede pasar mantenimiento a tu habitación ahora?", "Can maintenance come to your room now?",
                [("NOW", "Sí, ahora", "Yes, now"), ("LATER", "En otro momento", "Another time")]),
        "WHEN": ("¿Qué día y a qué hora puede pasar mantenimiento a tu habitación?",
                 "What day and time can maintenance come to your room?", [("NOW", "Ahora", "Now")]),
        "ABSENCE": ("¿Autorizas que mantenimiento entre a tu habitación si no estás presente?",
                    "May maintenance enter your room if you are away?",
                    [("ALLOWED", "Sí, autorizo", "Yes, I authorize"), ("PRESENT_ONLY", "Solo si estoy", "Only if I'm there")]),
    }
    key = visit["next"]
    if key in prompts:
        q, r, buttons = prompts[key]
    elif visit["location"] == "COMMON":
        q, r, buttons = "Gracias por avisarnos.", "Thank you for letting us know.", []
    elif visit["timing"] == "DENIED":
        q, r, buttons = "Registré que no autorizas la visita.", "I recorded that you declined the visit.", []
    elif visit["absence"] == "ALLOWED":
        q, r, buttons = ("El equipo tiene tu horario y tu autorización para entrar si no estás.",
                         "The team has your preferred time and permission to enter if you're away.", [])
    else:
        q, r, buttons = ("El equipo tiene tu horario y sabe que solo puede entrar si estás presente.",
                         "The team has your preferred time and knows to enter only if you're present.", [])
    plan = message(request, es + q, en + r, op, buttons)
    if started:
        plan["updated_summary"] = "{}"
    return plan
