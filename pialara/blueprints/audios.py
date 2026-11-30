import random
import re
from datetime import datetime, timedelta
from typing import cast

from bson import ObjectId  # Asegúrate de importar ObjectId desde bson
from flask import (
    Blueprint,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from flask_login import current_user as flask_current_user
from flask_login import login_required

from pialara.blueprints.syllabus import _get_frase_sugerida, _get_momento_dia
from pialara.models.Audios import Audios
from pialara.models.Clicks import Clicks
from pialara.models.Frases import Frases
from pialara.models.Syllabus import Syllabus
from pialara.models.User import User
from pialara.models.Usuario import Usuario

current_user: User = cast(User, flask_current_user)

bp = Blueprint("audios", __name__, url_prefix="/audios")
BADGES_THRESHOLDS = [
    {"limit": 10, "name": "Principiante", "image": "badge_10.png"},
    {"limit": 25, "name": "Avanzado", "image": "badge_25.png"},
    {"limit": 50, "name": "Especialista", "image": "badge_50.png"},
    {"limit": 100, "name": "Profesional", "image": "badge_100.png"},
    {"limit": 200, "name": "Experto", "image": "badge_200.png"},
    {"limit": 500, "name": "Leyenda", "image": "badge_500.png"},
]


@bp.app_context_processor
def inject_badges():
    if not current_user.is_authenticated or current_user.rol != "cliente":
        return dict(current_badge=None, total_count=0)

    audio = Audios()
    total_pipeline = [{"$match": {"usuario.id": current_user.id}}, {"$count": "total"}]
    total_result = list(audio.aggregate(total_pipeline))
    total_count = total_result[0]["total"] if total_result else 0

    current_badge = None

    # Si el usuario tiene una insignia seleccionada, intentamos usar esa
    selected_badge = current_user.selected_badge

    if selected_badge:
        for b in BADGES_THRESHOLDS:
            if b["image"] == selected_badge:
                current_badge = b
                break

    # Si no hay seleccionada o la seleccionada no es válida (ej. nivel superior),
    # mostramos la mejor disponible
    if not current_badge:
        for b in reversed(BADGES_THRESHOLDS):
            if not isinstance(b["limit"], int):
                continue  # Saltar si el límite no es un número válido
            if total_count >= b["limit"]:
                current_badge = b
                break

    # Si sigue sin haber insignia (0 audios), o la cuenta es nueva, mostramos la por defecto
    if not current_badge:
        current_badge = {"limit": 0, "name": "Novato", "image": "default.png"}

    return dict(current_badge=current_badge, total_count=total_count)


def _parse_tag_metadata(tag):
    """
    Parsea una etiqueta (ej. 101FA1) y extrae sus metadatos.
    Lógica extraída de los templates para mejorar el mantenimiento.
    """
    if not tag or not isinstance(tag, str):
        return {"raw": tag, "valido": False, "descripcion": str(tag)}

    patron = re.compile(r"^(\d{1,3})([A-Za-z]{1,2})(\d)$")
    match = patron.match(tag)

    if not match:
        return {"raw": tag, "valido": False, "descripcion": tag.upper()}

    base_digits, fonema, last_char = match.groups()
    tipo_frase = "frase larga" if int(base_digits) > 100 else "frase corta"
    posiciones = {"1": "abajo", "2": "medio", "3": "arriba"}
    posicion_lengua = posiciones.get(last_char, "desconocida")

    return {
        "raw": tag,
        "valido": True,
        "descripcion": f"{tipo_frase}, fonema {fonema}, lengua {posicion_lengua}",
    }


def _get_next_syllabus_item(syllabus, syllabus_items, tag_name):
    """
    Gestiona la lógica de sesión e iteración para las frases del syllabus.
    """
    tag_name_ent = session.get("tag_name_ent")

    if tag_name_ent != tag_name:
        session.pop("next_syllabus_item_ent", None)
        session["tag_name_ent"] = tag_name

    current_item_id = session.get("next_syllabus_item_ent")
    next_item = None

    if current_item_id:
        current_item = syllabus.find_one({"_id": ObjectId(current_item_id)})
        if current_item and current_item.get("iterable"):
            iterable = current_item["iterable"]
            if iterable.get("num") == 1 or iterable.get("siguiente"):
                next_item = syllabus.find_one({"_id": ObjectId(iterable.get("siguiente"))})

    if not next_item:
        # Si no hay siguiente o no es iterable, seleccionamos aleatoria
        valid_items = [
            item
            for item in syllabus_items
            if not item.get("iterable") or item["iterable"].get("num") == 1
        ]
        next_item = (
            random.choice(valid_items)
            if valid_items
            else (random.choice(syllabus_items) if syllabus_items else None)
        )

    if next_item:
        session["next_syllabus_item_ent"] = str(next_item["_id"])

    return next_item


@bp.route("/cliente-tag")
@login_required
def client_tag():
    audio = Audios()

    match_base = {"texto.tipo": "syllabus", "usuario.mail": current_user.email}

    pipeline = [
        {"$match": match_base},
        {
            "$facet": {
                # Cantidad total de audios
                "total_audios": [{"$count": "total"}],
                "totales_por_etiqueta": [
                    {"$group": {"_id": "$texto.tag", "total": {"$sum": 1}}},
                    {"$sort": {"total": -1}},
                    {"$project": {"_id": 0, "tag": "$_id", "total": 1}},
                ],
                # Últimas 5 etiquetas grabadas
                "ultimas_etiquetas": [
                    {"$sort": {"fecha": -1}},
                    {"$limit": 5},
                    {"$project": {"_id": 0, "tag": "$texto.tag", "fecha": 1}},
                ],
                # Cantidad total de fonemas distintos
                "total_fonemas": [
                    {"$match": {"metadata.fonema": {"$exists": True}}},
                    {"$group": {"_id": "$metadata.fonema"}},
                    {"$count": "total"},
                ],
                # Últimos 5 fonemas grabados
                "ultimos_fonemas": [
                    {"$match": {"metadata.fonema": {"$exists": True}}},
                    {"$sort": {"fecha": -1}},
                    {
                        "$group": {
                            "_id": "$metadata.fonema",
                            "last_time": {"$first": "$fecha"},
                        }
                    },
                    {"$sort": {"last_time": -1}},
                    {"$limit": 5},
                    {"$project": {"_id": 0, "fonema": "$_id", "fecha": "$last_time"}},
                ],
                # 5 fonemas más grabados
                "top_fonemas": [
                    {"$match": {"metadata.fonema": {"$exists": True}}},
                    {"$group": {"_id": "$metadata.fonema", "total": {"$sum": 1}}},
                    {"$sort": {"total": -1}},
                    {"$limit": 5},
                    {"$project": {"_id": 0, "fonema": "$_id", "total": 1}},
                ],
                # 5 fonemas menos grabados
                "bottom_fonemas": [
                    {"$match": {"metadata.fonema": {"$exists": True}}},
                    {"$group": {"_id": "$metadata.fonema", "total": {"$sum": 1}}},
                    {"$sort": {"total": 1}},
                    {"$limit": 5},
                    {"$project": {"_id": 0, "fonema": "$_id", "total": 1}},
                ],
            }
        },
    ]
    aggregation_result = list(audio.aggregate(pipeline))
    if not aggregation_result:
        # Fallback para usuarios sin audios
        result = {
            "total_audios": [],
            "totales_por_etiqueta": [],
            "ultimas_etiquetas": [],
            "total_fonemas": [],
            "ultimos_fonemas": [],
            "top_fonemas": [],
            "bottom_fonemas": [],
        }
    else:
        result = aggregation_result[0]

    # Como ya tenemos los totales de cada etiqueta grabada,
    # mediante Python me quedo con las 5 de arriba (las de abajo se calculan más adelante)
    totales =result.get("totales_por_etiqueta", [])  # ya ordenado de mayor a menor
    # Recorremos ultimas_etiquetas y le añadimos el total
    totales_map = {item["tag"]: item["total"] for item in totales}
    for tag in result.get("ultimas_etiquetas", []):
        tag["total"] = totales_map.get(tag["tag"], 0)

    syllabus = Syllabus()

    # 5 etiquetas menos grabadas: hay que partir de TODAS las etiquetas del syllabus,
    # no solo de las que el usuario ya ha grabado, para que las de 0 audios aparezcan.
    # Se barajan antes de ordenar (orden estable) para que, en caso de empate
    # (p.ej. muchas a 0), no salgan siempre las mismas.
    todas_etiquetas = [t for t in syllabus.distinct("tags", {}) if t]
    random.shuffle(todas_etiquetas)
    bottom_etiquetas = sorted(
        ({"tag": t, "total": totales_map.get(t, 0)} for t in todas_etiquetas),
        key=lambda x: x["total"],
    )[:5]
    pipeline = [
        {"$unwind": {"path": "$tags"}},
        {"$group": {"_id": "$tags", "fecha": {"$last": "$fecha_creacion"}}},
        {"$sample": {"size": 1}},
    ]
    tags_suerte = syllabus.aggregate(pipeline)

    # Últimas etiquetas grabadas
    pipeline_ultimas = [
        {"$match": {"usuario.mail": current_user.email, "texto.tipo": "syllabus"}},
        {"$sort": {"fecha": -1}},
        {
            "$group": {
                "_id": "$texto.tag",
                "count": {"$sum": 1},
                "last_time": {"$first": "$fecha"},
            }
        },
        {"$sort": {"last_time": -1}},
        {"$limit": 5},
    ]

    # Procesar las etiquetas para el template
    tags_ultimas_docs = list(audio.aggregate(pipeline_ultimas))

    tags_ultimas = [
        {"id": doc["_id"], "count": doc["count"]} for doc in tags_ultimas_docs if doc["_id"]
    ]

    # objetivo diario
    today = datetime.now()
    start_of_day = datetime(today.year, today.month, today.day)
    end_of_day = start_of_day + timedelta(days=1)

    pipeline_today = [
        {
            "$match": {
                "usuario.mail": current_user.email,
                "fecha": {"$gte": start_of_day, "$lt": end_of_day},
            }
        },
        {"$count": "total"},
    ]

    count_result = list(audio.aggregate(pipeline_today))
    audios_today = count_result[0]["total"] if count_result else 0
    daily_goal = 5

    # Frase sugerida para clientes
    ubicacion = request.args.get("location") or "general"
    frase_sugerida = _get_frase_sugerida(syllabus, ubicacion)
    momento_dia = _get_momento_dia()

    # Los datos de insignias ahora vienen vía app_context_processor
    # para estar disponibles en el sidebar de layout.html

    return render_template(
        "audios/client_tag.html",
        tags_suerte=tags_suerte,
        total_audios=result.get("total_audios", [{}]),
        ultimas_etiquetas=result.get("ultimas_etiquetas", []),
        top_etiquetas=totales[:5],
        bottom_etiquetas=bottom_etiquetas,
        total_fonemas=result.get("total_fonemas", [{}]),
        ultimos_fonemas=result.get("ultimos_fonemas", []),
        top_fonemas=result.get("top_fonemas", []),
        bottom_fonemas=result.get("bottom_fonemas", []),
        tags_ultimas=tags_ultimas,
        audios_today=audios_today,
        daily_goal=daily_goal,
        frase_sugerida=frase_sugerida,
        momento_dia=momento_dia,
        ubicacion=ubicacion,
    )


@bp.route("/client-record/<string:tag_name>")
@login_required
def client_record(tag_name):

    syllabus = Syllabus()
    pipeline = [
        {"$unwind": {"path": "$tags"}},
        {"$match": {"tags": {"$regex": tag_name, "$options": "i"}}},
    ]

    # Guardamos el click
    clicks = Clicks()
    click_doc = {
        "class": "audios",
        "method": "client_record",
        "tag": tag_name,
        "usuario": current_user.email,
        "timestamp": datetime.now(),
    }
    clicks.insert_one(click_doc)

    # Obtenemos las frases que coinciden con la etiqueta
    syllabus_items = list(syllabus.aggregate(pipeline))
    if not syllabus_items:
        flash(f"No se han encontrado frases con la etiqueta '{tag_name}'", "danger")
        return redirect(url_for("audios.client_tag"))

    next_syllabus_item = _get_next_syllabus_item(syllabus, syllabus_items, tag_name)

    return render_template("audios/client_record.html", tag=tag_name, syllabus=next_syllabus_item)


# Función para seleccionar una frase aleatoria que no tenga 'iterable' o tenga 'iterable.num = 1'
def select_random_item(syllabus_items):
    # Filtramos las frases que no tienen 'iterable' o tienen 'iterable.num == 1'
    valid_items = [
        item
        for item in syllabus_items
        if not item.get("iterable") or item["iterable"].get("num") == 1
    ]
    if valid_items:
        return random.choice(valid_items)


@bp.route("/client-text")
@login_required
def client_text():
    return render_template("audios/client_text.html")


@bp.route("/save-record", methods=["POST"])
@login_required
def save_record():
    # file = request.files["file"]
    duration = request.form.get("duration") or "0"

    # print(duration)
    # # Hemos pensado en guardar timestamp + id de usuario.
    # Ver si se guarda en mp3 o wav
    timestamp = int(round(datetime.now().timestamp()))
    filename = str(current_user.id) + "_" + str(timestamp) + ".wav"

    # # Guardado en S3

    text_id = request.form.get("text_id")
    text_text = request.form.get("text_text")
    text_tag = request.form.get("text_tag")
    text_type = request.form.get("text_type")

    metadataOb = {}
    if text_id:
        # es un texto que proviene de una etiqueta
        regex = re.compile(r"^(\d{1,3})([a-zA-Z]+)([1-3])$")
        if text_tag:
            match = regex.match(text_tag)
            if match:
                num1, fonema, pos = match.groups()

                metadataOb = {  # guardamos metadatos del tag para facilitar entrenamiento
                    "tipo_frase": "frase larga" if int(num1) > 100 else "frase corta",
                    "fonema": fonema.upper(),
                    "posicion_lengua": {"1": "abajo", "2": "medio", "3": "arriba"}[pos],
                }
    else:
        # si no tiene text_id, es un texto grabado por el usuario
        # primero, guardamos el nuevo texto y obtenemos un id
        fraseOb = {
            "texto": text_text,
            "tag": text_tag,
            "creador": {
                "id": current_user.id,
                "mail": current_user.email,
                "nombre": current_user.nombre,
            },
        }

        frase = Frases()
        result = frase.insert_one(fraseOb)

        text_id = result.inserted_id

    textoOb = {
        "id": ObjectId(text_id),
        "texto": text_text,
        "tag": text_tag,
        "tipo": text_type,
    }
    usuarioOb = {
        "id": current_user.id,
        "mail": current_user.email,
        "nombre": current_user.nombre,
        "parent": current_user.parent,
    }
    newAudio = {
        "aws_object_id": filename,
        "usuario": usuarioOb,
        "fecha": datetime.now(),
        "texto": textoOb,
        "metadata": metadataOb,
        "schema_version": 2,  # anyadimos los metadata en la v2
        "duracion": int(duration),
    }
    audio = Audios()
    # resultAudio = audio.insert_one(newAudio)
    audio.insert_one(newAudio)

    # Incrementamos en 1 la cantidad de audios grabados
    usuario = Usuario()
    # resultUsuario = usuario.update_one(
    #     {"mail": current_user.email}, {"$inc": {"cant_audios": 1}}
    # )
    usuario.update_one({"mail": current_user.email}, {"$inc": {"cant_audios": 1}})

    # Comprobar objetivo diario
    today = datetime.now()
    start_of_day = datetime(today.year, today.month, today.day)
    end_of_day = start_of_day + timedelta(days=1)

    pipeline_today = [
        {
            "$match": {
                "usuario.id": current_user.id,
                "fecha": {"$gte": start_of_day, "$lt": end_of_day},
            }
        },
        {"$count": "total"},
    ]

    count_result = list(audio.aggregate(pipeline_today))
    audios_today = count_result[0]["total"] if count_result else 0
    daily_goal = 5
    goal_reached = audios_today == daily_goal  # Solo notificar cuando llega EXACTAMENTE al objetivo

    # Comprobar si ha ganado una nueva insignia
    new_badge = None
    # Usamos el total_audios_count de la base de datos para mayor precisión
    total_pipeline = [{"$match": {"usuario.id": current_user.id}}, {"$count": "total"}]
    total_result = list(audio.aggregate(total_pipeline))
    total_audios_count = total_result[0]["total"] if total_result else 0

    for b in BADGES_THRESHOLDS:
        if total_audios_count == b["limit"]:
            new_badge = b
            break

    data = {
        "status": "ok",
        "message": "El audio ha sido almacenado correctamente.",
        "daily_goal_reached": goal_reached,
        "daily_progress": f"{audios_today}/{daily_goal}",
        "new_badge": new_badge,
    }
    return jsonify(data)


@bp.route("/select-badge", methods=["POST"])
@login_required
def select_badge():
    if request.json is None:
        return jsonify({"status": "error", "message": "Cuerpo JSON inválido"}), 400
    badge_image = request.json.get("badge_image")
    if not badge_image:
        return jsonify({"status": "error", "message": "Falta la imagen de la insignia"}), 400

    # Verificar que el usuario realmente tiene desbloqueada esa insignia
    audio = Audios()
    total_pipeline = [
        {"$match": {"usuario.mail": current_user.email}},
        {"$count": "total"},
    ]
    total_result = list(audio.aggregate(total_pipeline))
    total_count = total_result[0]["total"] if total_result else 0

    is_unlocked = False
    for b in BADGES_THRESHOLDS:
        if not isinstance(b["limit"], int):
            continue  # Saltar si el límite no es un número válido
        if b["image"] == badge_image and total_count >= b["limit"]:
            is_unlocked = True
            break

    if not is_unlocked:
        return jsonify({"status": "error", "message": "Insignia no desbloqueada"}), 403

    usuario_model = Usuario()
    usuario_model.update_one(
        {"mail": current_user.email}, {"$set": {"selected_badge": badge_image}}
    )

    return jsonify({"status": "ok", "message": "Insignia seleccionada con éxito"})


@bp.route("/client-tag", methods=["POST"])
@login_required
def tag_search():
    tag_name = request.form.get("tagName")
    syllabus = Syllabus()

    if tag_name == "" or tag_name is None:
        return redirect(url_for("audios.client_tag"))

    pipeline = [
        {"$unwind": {"path": "$tags"}},
        {
            "$match": {
                "$or": [
                    {"tags": {"$regex": tag_name, "$options": "i"}},
                    {"texto": {"$regex": tag_name, "$options": "i"}},
                ]
            }
        },
        {"$group": {"_id": "$tags"}},
    ]

    tags = syllabus.aggregate(pipeline)

    if not tags.alive:
        flash(
            "No se han encontrado resultados de la etiqueta '" + tag_name + "'",
            "danger",
        )

    # Contar audios de hoy para el objetivo diario
    audio = Audios()
    today = datetime.now()
    start_of_day = datetime(today.year, today.month, today.day)
    end_of_day = start_of_day + timedelta(days=1)

    pipeline_today = [
        {
            "$match": {
                "usuario.mail": current_user.email,
                "fecha": {"$gte": start_of_day, "$lt": end_of_day},
            }
        },
        {"$count": "total"},
    ]

    count_result = list(audio.aggregate(pipeline_today))
    audios_today = count_result[0]["total"] if count_result else 0
    daily_goal = 5

    return render_template(
        "audios/client_tag.html",
        tags=tags,
        tag_name=tag_name,
        audios_today=audios_today,
        daily_goal=daily_goal,
    )


@bp.route("/client-report", methods=["GET"])
@bp.route("/client-report/<id>", methods=["GET"])
@login_required
def client_report(id=None):
    total_audios = 0
    audios_por_categoria = {}
    ultimas_tags_grabadas = []
    mas_grabadas = []
    menos_grabadas = []
    ultimos_fonemas = []
    fonemas_mas_grabados = []
    fonemas_menos_grabados = []
    total_fonemas_unicos = 0
    logged_rol = current_user.rol
    url = "audios/client_report.html"
    cliente_nombre = "N/A"

    PATRON_REGEX = r"^(\d+)([a-zA-ZñÑ]+)([1-3])$"

    audios_model = Audios()
    usuario_model = Usuario()

    if id or logged_rol == "cliente":
        # Cliente: un solo usuario (el propio o el indicado por parámetro)
        user_id = ObjectId(id) if id else current_user.id
        match_filter = {"usuario.id": user_id}

        cliente = usuario_model.find_one({"_id": user_id})
        cliente_nombre = cliente.get("nombre", "Desconocido") if cliente else "Desconocido"
    elif logged_rol == "tecnico":
        # Técnico: todos los clientes cuyo parent es el técnico de la sesión
        tecnico_email = current_user.email
        clientes = usuario_model.find({"parent": tecnico_email})
        cliente_ids = [c["_id"] for c in clientes]

        match_filter = {"usuario.id": {"$in": cliente_ids}}
        cliente_nombre = "los usuarios supervisados"
    elif logged_rol == "admin":
        # Admin: no filtro por usuario → ve todos los audios
        match_filter = {}
        cliente_nombre = "Todos los usuarios"

    # ─────────────────────────────────────────────────────────────
    # 2. Pipeline único con $facet (independiente del rol)
    # ─────────────────────────────────────────────────────────────
    # Extracción del fonema reutilizada en varios puntos del pipeline
    _extract_fonema = {
        "$arrayElemAt": [
            {
                "$getField": {
                    "field": "captures",
                    "input": {"$regexFind": {"input": "$texto.tag", "regex": PATRON_REGEX}},
                }
            },
            1,  # capture group 1 → la parte alfabética del tag
        ]
    }

    pipeline = [
        {
            "$match": match_filter  # Primero filtramos por usuario (TODA la actividad)
        },
        {
            "$facet": {
                # ── CONTEO TOTAL REAL (Para insignias) ────────────────
                "total_temp": [{"$count": "valor"}],
                # ── ESTADÍSTICAS BASADAS EN TAGS CIENTÍFICOS ──────────
                "tags": [
                    {"$match": {"texto.tag": {"$regex": PATRON_REGEX}}},
                    {"$group": {"_id": "$texto.tag", "cantidad": {"$sum": 1}}},
                ],
                "ultimas_grabadas": [
                    {"$match": {"texto.tag": {"$regex": PATRON_REGEX}}},
                    {"$sort": {"fecha": -1}},
                    {"$limit": 5},
                    {"$project": {"_id": 0, "tag": "$texto.tag"}},
                ],
                "ultimos_fonemas": [
                    {"$match": {"texto.tag": {"$regex": PATRON_REGEX}}},
                    {"$sort": {"fecha": -1}},
                    {"$limit": 5},
                    {"$project": {"_id": 0, "fonema": _extract_fonema}},
                ],
                "mas_grabadas": [
                    {"$match": {"texto.tag": {"$regex": PATRON_REGEX}}},
                    {"$group": {"_id": "$texto.tag", "cantidad": {"$sum": 1}}},
                    {"$sort": {"cantidad": -1}},
                    {"$limit": 5},
                ],
                "menos_grabadas": [
                    {"$match": {"texto.tag": {"$regex": PATRON_REGEX}}},
                    {"$group": {"_id": "$texto.tag", "cantidad": {"$sum": 1}}},
                    {"$sort": {"cantidad": 1}},
                    {"$limit": 5},
                ],
                "fonemas_mas_grabados": [
                    {"$match": {"texto.tag": {"$regex": PATRON_REGEX}}},
                    {"$group": {"_id": _extract_fonema, "cantidad": {"$sum": 1}}},
                    {"$sort": {"cantidad": -1}},
                    {"$limit": 5},
                ],
                "fonemas_menos_grabados": [
                    {"$match": {"texto.tag": {"$regex": PATRON_REGEX}}},
                    {"$group": {"_id": _extract_fonema, "cantidad": {"$sum": 1}}},
                    {"$sort": {"cantidad": 1}},
                    {"$limit": 5},
                ],
                "conteo_fonemas_unicos": [
                    {"$match": {"texto.tag": {"$regex": PATRON_REGEX}}},
                    {"$group": {"_id": _extract_fonema}},
                    {"$count": "total"},
                ],
            }
        },
        {
            "$project": {
                "tags": 1,
                "ultimas_grabadas": 1,
                "mas_grabadas": 1,
                "menos_grabadas": 1,
                "ultimos_fonemas": 1,
                "fonemas_mas_grabados": 1,
                "fonemas_menos_grabados": 1,
                "total": {"$ifNull": [{"$arrayElemAt": ["$total_temp.valor", 0]}, 0]},
                "total_fonemas_unicos": {
                    "$ifNull": [
                        {"$arrayElemAt": ["$conteo_fonemas_unicos.total", 0]},
                        0,
                    ]
                },
            }
        },
    ]

    resultado = list(audios_model.aggregate(pipeline))
    datos = resultado[0] if resultado else {}

    total_audios = datos.get("total", 0)
    audios_por_categoria = datos.get("tags", [])
    ultimas_tags_grabadas = datos.get("ultimas_grabadas", [])
    mas_grabadas = datos.get("mas_grabadas", [])
    menos_grabadas = datos.get("menos_grabadas", [])
    ultimos_fonemas = datos.get("ultimos_fonemas", [])
    fonemas_mas_grabados = datos.get("fonemas_mas_grabados", [])
    fonemas_menos_grabados = datos.get("fonemas_menos_grabados", [])
    total_fonemas_unicos = datos.get("total_fonemas_unicos", 0)

    # Ordenar categorías por cantidad descendente (para el template)
    temp_dict = {item["_id"]: item["cantidad"] for item in audios_por_categoria}
    audios_por_categoria = dict(sorted(temp_dict.items(), key=lambda x: x[1], reverse=True))

    # Insignias para el informe
    badges_info = []
    next_badge = None
    for b in BADGES_THRESHOLDS:
        unlocked = total_audios >= b["limit"]
        badges_info.append(
            {
                "name": b["name"],
                "limit": b["limit"],
                "image": b["image"],
                "unlocked": unlocked,
                "is_selected": getattr(current_user, "selected_badge", None) == b["image"],
            }
        )
        if not unlocked and not next_badge:
            next_badge = b

    return render_template(
        url,
        total_audios=total_audios,
        audios_por_categoria=audios_por_categoria,
        usuario_id=id,
        cliente_nombre=cliente_nombre,
        rol=logged_rol,
        ultimas_tags_grabadas=ultimas_tags_grabadas,
        mas_grabadas=mas_grabadas,
        menos_grabadas=menos_grabadas,
        ultimos_fonemas=ultimos_fonemas,
        fonemas_mas_grabados=fonemas_mas_grabados,
        fonemas_menos_grabados=fonemas_menos_grabados,
        total_fonemas_unicos=total_fonemas_unicos,
        badges_info=badges_info,
        next_badge=next_badge,
    )
