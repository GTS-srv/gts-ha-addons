import os, json, re

def make_slug(text):
    pl_map = str.maketrans("ąćęłńóśźżĄĆĘŁŃÓŚŹŻ ", "acelnoszzacelnoszz_")
    s = text.translate(pl_map).lower()
    return re.sub(r"[^a-z0-9_]", "", s) or "pokoj"

def get_room_icon(name):
    n = name.lower()
    if "salon" in n or "dzienny" in n: return "🛋️"
    if "kuchn" in n or "jadaln" in n: return "🍳"
    if "łazien" in n or "lazien" in n or "wc" in n or "toalet" in n: return "🚿"
    if "sypial" in n or "pokój" in n or "pokoj" in n or "dziec" in n: return "🛏️"
    if "garaż" in n or "garaz" in n or "warsztat" in n: return "🚗"
    if "ogród" in n or "ogrod" in n or "taras" in n or "zewn" in n or "bram" in n: return "🌳"
    if "korytarz" in n or "wiatrołap" in n or "hol" in n or "schod" in n: return "🚪"
    if "biur" in n or "gabinet" in n: return "💻"
    if "kotłow" in n or "kotlow" in n or "rozdziel" in n or "praln" in n: return "⚡"
    return "🏠"

async def build_dashboard(ws, title="GTS Smart Home", hidden_uids=None):
    if hidden_uids is None:
        hidden_uids = set()

    await ws.send(json.dumps({"id": 1, "type": "config/area_registry/list"}))
    areas = json.loads(await ws.recv()).get("result", list())
    await ws.send(json.dumps({"id": 2, "type": "config/entity_registry/list"}))
    entities = json.loads(await ws.recv()).get("result", list())

    mqtt_ents = list()
    switchable = list()
    diag_ents = list()

    for e in entities:
        if (
            e.get("platform") == "mqtt"
            and not e.get("disabled_by")
            and not e.get("hidden_by")
            and e.get("unique_id") not in hidden_uids
        ):
            mqtt_ents.append(e)
            eid = e.get("entity_id", "")
            if eid.startswith(("light.", "switch.")):
                switchable.append(eid)
            elif eid.startswith(("sensor.", "button.", "binary_sensor.")):
                diag_ents.append(eid)

    if not mqtt_ents:
        return {"status": "empty", "sections": 0, "entities": 0}

    has_logo = os.path.exists("/config/www/gts_logo.png")
    logo_md = "![Logo](/local/gts_logo.png)\n\n" if has_logo else ""

    home_cards = list()
    home_cards.append({
        "type": "markdown",
        "content": logo_md + "## " + ("" if has_logo else "⚡ ") + title + "\nSystem automatyki budynkowej • Aktywne obwody w budynku: **{{ states.light | selectattr('state','eq','on') | list | count + states.switch | selectattr('state','eq','on') | list | count }}**"
    })

    room_nav_cards = list()
    sub_views = list()
    placed = set()

    for area in areas:
        aid, aname = area.get("area_id"), area.get("name")
        room_ents = list()
        room_lights = list()
        for e in mqtt_ents:
            if e.get("area_id") == aid:
                eid = e.get("entity_id", "")
                if eid.startswith(("light.", "switch.", "climate.")):
                    room_ents.append(eid)
                    placed.add(eid)
                    if eid.startswith(("light.", "switch.")):
                        room_lights.append(eid)

        if room_ents:
            slug = make_slug(aname)
            nav_path = "/gts-control/" + slug
            r_icon = get_room_icon(aname)
            count_tpl = " + ".join(["(1 if is_state('" + x + "','on') else 0)" for x in room_lights]) if room_lights else "0"
            room_nav_cards.append({
                "type": "markdown",
                "content": "### " + r_icon + " [" + aname + "](" + nav_path + ")\nWłączone obwody: **{{ " + count_tpl + " }}** / " + str(len(room_lights))
            })

            sub_cards = list()
            sub_cards.append({
                "type": "button",
                "name": "⬅️ Wróć do ekranu głównego",
                "icon": "mdi:arrow-left",
                "show_state": False,
                "tap_action": {"action": "navigate", "navigation_path": "/gts-control/home"}
            })

            btn_cards = list()
            for eid in room_ents:
                if eid.startswith("climate."):
                    sub_cards.append({"type": "thermostat", "entity": eid})
                else:
                    btn_cards.append({
                        "type": "button",
                        "entity": eid,
                        "show_name": True,
                        "show_icon": True,
                        "tap_action": {"action": "toggle"}
                    })
            if btn_cards:
                sub_cards.append({"type": "grid", "title": r_icon + " " + aname, "columns": 3, "square": False, "cards": btn_cards})

            sub_views.append({
                "title": aname,
                "path": slug,
                "subview": True,
                "cards": sub_cards
            })

    if diag_ents:
        room_nav_cards.append({
            "type": "markdown",
            "content": "### 🛠️ [Diagnostyka](/gts-control/diagnostyka)\nParametry modułów i restart: **" + str(len(diag_ents)) + "** encji"
        })
        diag_cards = list([
            {
                "type": "button",
                "name": "⬅️ Wróć do ekranu głównego",
                "icon": "mdi:arrow-left",
                "show_state": False,
                "tap_action": {"action": "navigate", "navigation_path": "/gts-control/home"}
            },
            {
                "type": "entities",
                "title": "🛠️ Diagnostyka i serwis modułów GTS",
                "entities": diag_ents
            }
        ])
        sub_views.append({
            "title": "Diagnostyka",
            "path": "diagnostyka",
            "subview": True,
            "cards": diag_cards
        })

    if room_nav_cards:
        home_cards.append({"type": "grid", "title": "Pomieszczenia", "columns": 2, "square": False, "cards": room_nav_cards})

    rest_ents = list([e.get("entity_id") for e in mqtt_ents if e.get("entity_id") not in placed and e.get("entity_id", "").startswith(("light.", "switch.", "climate."))])
    if rest_ents:
        btn_cards = list([{"type": "thermostat", "entity": eid} if eid.startswith("climate.") else {"type": "button", "entity": eid, "show_name": True, "show_icon": True, "tap_action": {"action": "toggle"}} for eid in rest_ents])
        home_cards.append({"type": "grid", "title": "Pozostałe obwody", "columns": 3, "square": False, "cards": btn_cards})

    all_views = list([{"title": "Główna", "path": "home", "cards": home_cards}]) + sub_views
    dash = {"views": all_views}

    await ws.send(json.dumps({"id": 29, "type": "lovelace/dashboards/list"}))
    d_list = json.loads(await ws.recv()).get("result", list())
    for d in d_list:
        if d.get("url_path") == "gts-control":
            await ws.send(json.dumps({"id": 30, "type": "lovelace/dashboards/delete", "dashboard_id": d.get("id")}))
            await ws.recv()

    await ws.send(json.dumps({"id": 31, "type": "lovelace/dashboards/create", "url_path": "gts-control", "title": title, "icon": "mdi:home-automation", "show_in_sidebar": True}))
    await ws.recv()
    await ws.send(json.dumps({"id": 32, "type": "lovelace/config/save", "url_path": "gts-control", "config": dash}))
    res = json.loads(await ws.recv())
    return {"status": "ok" if res.get("success") else "err", "sections": len(sub_views), "entities": len(switchable)}

