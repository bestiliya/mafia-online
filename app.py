import os
import random
import string
from collections import Counter
from flask import Flask, render_template, request
from flask_socketio import SocketIO, emit, join_room

app = Flask(__name__)
app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY", "change-this-secret")
socketio = SocketIO(app, cors_allowed_origins="*", async_mode="threading")

# نسخه آغازین: اتاق‌ها فقط تا وقتی سرور روشن است در حافظه نگهداری می‌شوند.
rooms = {}
sid_to_player = {}

ROLE_POOL = (
    ["شهروند"] * 3
    + ["مافیا"] * 2
    + ["دکتر", "کارآگاه", "تک‌تیرانداز"]
)

def new_code():
    alphabet = string.ascii_uppercase + string.digits
    while True:
        code = "".join(random.choice(alphabet) for _ in range(5))
        if code not in rooms:
            return code

def room_of(sid):
    info = sid_to_player.get(sid)
    return rooms.get(info["code"]) if info else None

def player_of(sid):
    room = room_of(sid)
    info = sid_to_player.get(sid)
    if not room or not info:
        return None
    return next((p for p in room["players"] if p["id"] == info["pid"]), None)

def public_state(room):
    return {
        "code": room["code"],
        "phase": room["phase"],
        "players": [
            {
                "id": p["id"],
                "name": p["name"],
                "alive": p["alive"],
                "is_host": p["is_host"]
            }
            for p in room["players"]
        ],
        "message": room.get("message", ""),
        "winner": room.get("winner")
    }

def send_state(code):
    room = rooms.get(code)
    if room:
        socketio.emit("state", public_state(room), to=code)

def host_emit(room, event, data):
    host = next((p for p in room["players"] if p["is_host"]), None)
    if host:
        socketio.emit(event, data, to=host["id"])

def alive_players(room):
    return [p for p in room["players"] if p["alive"]]

def find_player(room, pid):
    return next((p for p in room["players"] if p["id"] == pid), None)

def check_winner(room):
    alive = alive_players(room)
    mafia = sum(p["role"] == "مافیا" for p in alive)
    town = len(alive) - mafia
    if mafia == 0:
        room["phase"] = "finished"
        room["winner"] = "شهروندان"
        room["message"] = "همه مافیاها از بازی خارج شدند؛ شهروندان برنده شدند!"
        return True
    if mafia >= town:
        room["phase"] = "finished"
        room["winner"] = "مافیا"
        room["message"] = "تعداد مافیاها به شهروندانِ باقی‌مانده رسید؛ مافیا برنده شد!"
        return True
    return False

def begin_night(room):
    room["phase"] = "night"
    room["night"] = {"mafia": None, "doctor": None, "investigator": None, "sniper": None}
    room["sniper_used"] = room.get("sniper_used", False)
    room["message"] = "شب شروع شد. بازیکنان طبق نوبت نقش خود اقدام کنند."
    send_state(room["code"])
    prompt_role(room, "مافیا", "مافیا: یک بازیکن زنده را انتخاب کنید.")

def prompt_role(room, role, prompt):
    targets = [{"id": p["id"], "name": p["name"]} for p in alive_players(room)]
    for p in alive_players(room):
        if p["role"] == role:
            socketio.emit("private_action", {
                "role": role, "prompt": prompt, "targets": targets,
                "can_skip": role == "تک‌تیرانداز"
            }, to=p["id"])

def resolve_night(room):
    night = room["night"]
    target_id = night.get("mafia")
    saved_id = night.get("doctor")
    shot_id = night.get("sniper")

    eliminated = None
    if target_id and target_id != saved_id:
        eliminated = find_player(room, target_id)
        if eliminated and eliminated["alive"]:
            eliminated["alive"] = False

    if shot_id:
        shot = find_player(room, shot_id)
        if shot and shot["alive"]:
            shot["alive"] = False

    if eliminated and shot_id == eliminated["id"]:
        pass

    results = []
    if eliminated:
        results.append(eliminated["name"] + " در شب از بازی خارج شد.")
    else:
        results.append("در حمله مافیا کسی از بازی خارج نشد.")
    shot = find_player(room, shot_id) if shot_id else None
    if shot:
        results.append("تک‌تیرانداز یک شلیک انجام داد؛ " + shot["name"] + " از بازی خارج شد.")

    room["message"] = " ".join(results)
    if check_winner(room):
        send_state(room["code"])
        host_emit(room, "host_notice", {"message": room["message"]})
        return
    room["phase"] = "day"
    send_state(room["code"])
    socketio.emit("day_result", {"message": room["message"]}, to=room["code"])

@app.route("/")
def index():
    return render_template("index.html")

@socketio.on("create_room")
def create_room(data):
    name = (data.get("name") or "").strip()[:20]
    if not name:
        emit("error_message", {"message": "نام گرداننده را وارد کنید."})
        return
    code = new_code()
    room = {
        "code": code, "players": [], "phase": "lobby",
        "message": "اتاق ساخته شد.", "winner": None,
        "night": {}, "votes": {}, "sniper_used": False
    }
    pid = request.sid
    player = {"id": pid, "name": name, "is_host": True, "role": None, "alive": True}
    room["players"].append(player)
    rooms[code] = room
    sid_to_player[request.sid] = {"code": code, "pid": pid}
    join_room(code)
    emit("joined", {"code": code, "is_host": True, "name": name})
    send_state(code)

@socketio.on("join_room")
def join_game(data):
    code = (data.get("code") or "").strip().upper()
    name = (data.get("name") or "").strip()[:20]
    room = rooms.get(code)
    if not name or not room:
        emit("error_message", {"message": "کد اتاق یا نام معتبر نیست."})
        return
    if room["phase"] != "lobby":
        emit("error_message", {"message": "بازی شروع شده و ورود بازیکن جدید بسته است."})
        return
    if len(room["players"]) >= 8:
        emit("error_message", {"message": "ظرفیت این اتاق ۸ نفر است."})
        return
    if any(p["name"].casefold() == name.casefold() for p in room["players"]):
        emit("error_message", {"message": "این نام قبلاً در اتاق استفاده شده است."})
        return
    pid = request.sid
    room["players"].append({"id": pid, "name": name, "is_host": False,
                            "role": None, "alive": True})
    sid_to_player[request.sid] = {"code": code, "pid": pid}
    join_room(code)
    emit("joined", {"code": code, "is_host": False, "name": name})
    send_state(code)

@socketio.on("start_game")
def start_game():
    room = room_of(request.sid)
    host = player_of(request.sid)
    if not room or not host or not host["is_host"]:
        emit("error_message", {"message": "فقط گرداننده می‌تواند بازی را شروع کند."})
        return
    if len(room["players"]) != 8:
        emit("error_message", {"message": "برای این ترکیب نقش، دقیقاً ۸ بازیکن لازم است."})
        return
    roles = ROLE_POOL.copy()
    random.shuffle(roles)
    for player, role in zip(room["players"], roles):
        player["role"] = role
        player["alive"] = True
        socketio.emit("your_role", {"role": role}, to=player["id"])
    room["phase"] = "roles"
    room["message"] = "نقش‌ها به‌صورت خصوصی برای بازیکنان ارسال شد."
    send_state(room["code"])
    host_emit(room, "host_roles", {"players": [
        {"name": p["name"], "role": p["role"]} for p in room["players"]
    ]})

@socketio.on("start_night")
def start_night_event():
    room = room_of(request.sid)
    host = player_of(request.sid)
    if not room or not host or not host["is_host"] or room["phase"] not in ("roles", "day"):
        emit("error_message", {"message": "اکنون امکان شروع شب وجود ندارد."})
        return
    begin_night(room)

@socketio.on("night_action")
def night_action(data):
    room = room_of(request.sid)
    player = player_of(request.sid)
    if not room or not player or room["phase"] != "night" or not player["alive"]:
        emit("error_message", {"message": "این اقدام در حال حاضر مجاز نیست."})
        return
    role = player["role"]
    action = data.get("action")
    target_id = data.get("target")
    if action == "skip" and role == "تک‌تیرانداز":
        if room["sniper_used"]:
            emit("error_message", {"message": "تیر تک‌تیرانداز قبلاً استفاده شده است."})
            return
        room["night"]["sniper"] = None
        prompt_role(room, "تک‌تیرانداز", "تیراندازی را رد کنید یا هدف انتخاب کنید.")
        # رد کردن، اقدام را تمام می‌کند؛ مرحله بعد با دکمه گرداننده ادامه می‌یابد.
        emit("action_done", {"message": "از شلیک صرف‌نظر کردید."})
        return
    target = find_player(room, target_id)
    if not target or not target["alive"] or target["id"] == player["id"]:
        emit("error_message", {"message": "هدف انتخاب‌شده معتبر نیست."})
        return
    if role == "مافیا":
        room["night"]["mafia"] = target_id
        emit("action_done", {"message": "انتخاب مافیا ثبت شد."})
        host_emit(room, "host_notice", {"message": "انتخاب مافیا ثبت شد. گرداننده می‌تواند مرحله بعد را اجرا کند."})
    elif role == "دکتر":
        room["night"]["doctor"] = target_id
        emit("action_done", {"message": "انتخاب دکتر ثبت شد."})
    elif role == "کارآگاه":
        emit("investigation_result", {
            "name": target["name"],
            "result": "مافیا است" if target["role"] == "مافیا" else "مافیا نیست"
        })
        room["night"]["investigator"] = target_id
    elif role == "تک‌تیرانداز":
        if room["sniper_used"]:
            emit("error_message", {"message": "تیر تک‌تیرانداز قبلاً استفاده شده است."})
            return
        room["night"]["sniper"] = target_id
        room["sniper_used"] = True
        emit("action_done", {"message": "شلیک ثبت شد."})
    else:
        emit("error_message", {"message": "نقش شما اقدام شبانه ندارد."})

@socketio.on("resolve_night")
def resolve_night_event():
    room = room_of(request.sid)
    player = player_of(request.sid)
    if not room or not player or not player["is_host"] or room["phase"] != "night":
        emit("error_message", {"message": "فقط گرداننده می‌تواند شب را به پایان برساند."})
        return
    resolve_night(room)

@socketio.on("vote")
def vote(data):
    room = room_of(request.sid)
    player = player_of(request.sid)
    if not room or not player or room["phase"] != "day" or not player["alive"]:
        emit("error_message", {"message": "اکنون امکان رأی دادن ندارید."})
        return
    target = find_player(room, data.get("target"))
    if not target or not target["alive"] or target["id"] == player["id"]:
        emit("error_message", {"message": "هدف رأی معتبر نیست."})
        return
    room["votes"][player["id"]] = target["id"]
    emit("action_done", {"message": "رأی شما ثبت شد."})
    host_emit(room, "host_notice", {"message": f"رأی ثبت شد؛ {len(room['votes'])} از {len(alive_players(room))} رأی."})

@socketio.on("resolve_vote")
def resolve_vote():
    room = room_of(request.sid)
    player = player_of(request.sid)
    if not room or not player or not player["is_host"] or room["phase"] != "day":
        emit("error_message", {"message": "فقط گرداننده می‌تواند رأی‌گیری را ببندد."})
        return
    counts = Counter(room["votes"].values())
    if not counts:
        room["message"] = "رأی‌ای ثبت نشد."
    else:
        top = counts.most_common()
        if len(top) > 1 and top[0][1] == top[1][1]:
            room["message"] = "رأی‌گیری مساوی شد؛ کسی حذف نشد."
        else:
            eliminated = find_player(room, top[0][0])
            if eliminated and eliminated["alive"]:
                eliminated["alive"] = False
                room["message"] = eliminated["name"] + " با رأی‌گیری از بازی خارج شد."
    room["votes"] = {}
    if not check_winner(room):
        room["phase"] = "day"
    send_state(room["code"])
    socketio.emit("day_result", {"message": room["message"]}, to=room["code"])

@socketio.on("disconnect")
def disconnect():
    info = sid_to_player.pop(request.sid, None)
    if not info:
        return
    room = rooms.get(info["code"])
    if not room:
        return
    # بازیکن قطع‌شده از فهرست حذف نمی‌شود تا اتصال مجدد در نسخه بعدی اضافه شود.
    room["message"] = "اتصال یکی از بازیکنان قطع شد؛ وضعیت او در اتاق حفظ شد."
    send_state(room["code"])

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    socketio.run(app, host="0.0.0.0", port=port, debug=False)
