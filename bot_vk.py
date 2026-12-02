import json
import os
import re
from uuid import uuid4
from datetime import datetime
from itertools import islice
from pathlib import Path
from typing import Any, Dict, Optional

import vk_api
from vk_api.bot_longpoll import VkBotEventType, VkBotLongPoll
from vk_api.utils import get_random_id

# ========= НАСТРОЙКИ =========

BASE_DIR = Path(__file__).resolve().parent


def load_env_file(path: Path) -> None:
    """Минимальная загрузка .env без отдельной зависимости."""
    if not path.exists():
        return

    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()

        if not line or line.startswith("#") or "=" not in line:
            continue

        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")

        os.environ.setdefault(key, value)


load_env_file(BASE_DIR / ".env")

VK_GROUP_TOKEN = os.getenv("VK_GROUP_TOKEN", "").strip()
VK_GROUP_ID = int(os.getenv("VK_GROUP_ID", "0") or 0)


def parse_int_list(value: str) -> list[int]:
    result: list[int] = []

    for item in re.split(r"[\s,;]+", value.strip()):
        if item and item.lstrip("-").isdigit():
            result.append(int(item))

    return result


# ВАЖНО: сюда нужны именно VK ID администраторов, а не Telegram ID.
ADMIN_IDS = parse_int_list(os.getenv("VK_ADMIN_IDS", ""))

DATA_FILE = BASE_DIR / os.getenv("DATA_FILE", "data_december.json")

DATES = ["2 декабря", "3 декабря", "4 декабря"]
CURRENT_YEAR = int(os.getenv("CURRENT_YEAR", "2026") or 2026)

SERVICES = {
    "gto": "ГТО-М",
    "neuro": "Нейро-Оптиму",
    "vr": "VR",
}
TIMES_BY_SERVICE = {
    "gto": {
        "2 декабря": ["8:00", "8:30", "9:00", "9:30", "10:00", "10:30", "11:00", "11:30", "12:00", "13:30", "14:00", "14:30", "15:00", 
                      "15:30", "16:00", "17:00", "17:30", "18:00", "18:30"],
        "3 декабря": ["9:00", "9:30", "10:00", "10:30", "11:00", "11:30", "12:00", "13:30", "14:00", "14:30", "15:00", 
                      "15:30", "16:00", "16:30", "17:00", "17:30"],
        "4 декабря": ["9:00", "9:30", "10:00", "10:30", "11:00", "11:30", "12:00", "13:30", "14:00", "14:30", "15:00", 
                      "15:30", "16:00", "16:30", "17:00", "17:30"],
    },
    "neuro": {
        "2 декабря": ["10:00", "10:30", "11:00", "11:30"],
        "3 декабря": ["10:00", "10:30", "11:00", "11:30"],
        "4 декабря": ["10:00", "10:30", "11:00", "11:30"],
    },
    "vr": {
        "2 декабря": ["10:00", "10:30", "11:00", "11:30", "13:30", "14:00", "14:30", "15:00", "15:30", "16:00", "16:30"],
        "3 декабря": ["10:00", "10:30", "11:00", "11:30", "13:00", "13:30", "14:00", "14:30", "15:00", "15:30", "16:00", "16:30"],
        "4 декабря": ["10:00", "10:30", "11:00", "11:30", "13:00", "13:30", "14:00", "14:30", "15:00", "15:30", "16:00", "16:30"],
    },
}

# Для закрытия дня укажите пустой список: [].

def get_scheduled_times(service: str, date: str) -> list[str]:
    return TIMES_BY_SERVICE.get(service, {}).get(date, [])

# Вместимость каждого слота, отдельно для каждого направления.
MAX_PEOPLE = {"gto": 20, "neuro": 1, "vr": 1}
MAX_VK_MESSAGE = 4000

# Лимиты клавиатуры VK: держим inline-клавиатуру маленькой.
# На практике VK может отклонять inline-клавиатуру, если в ней слишком много кнопок,
# поэтому показываем по 5 времён на страницу + кнопки навигации.
TIME_BUTTONS_PER_ROW = 3
TIME_PAGE_SIZE = 5

# Простая память состояний.
# После перезапуска бот не помнит незавершённые диалоги,
# но сохранённые записи остаются в data.json.
sessions: Dict[int, Dict[str, Any]] = {}

vk = None

# ========= ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ =========

MONTHS = {
    "января": 1,
    "февраля": 2,
    "марта": 3,
    "апреля": 4,
    "мая": 5,
    "июня": 6,
    "июля": 7,
    "августа": 8,
    "сентября": 9,
    "октября": 10,
    "ноября": 11,
    "декабря": 12,
}


def parse_slot_datetime(date_str: str, time_str: str = "00:00") -> datetime:
    """Преобразует строки вроде '9 июля' и '8:30' в datetime."""
    parts = date_str.strip().lower().split()

    if len(parts) < 2:
        raise ValueError(f"Некорректная дата: {date_str}")

    day = int(parts[0])
    month = MONTHS[parts[1]]
    time_obj = datetime.strptime(time_str, "%H:%M").time()

    return datetime.combine(datetime(CURRENT_YEAR, month, day).date(), time_obj)


def is_time_passed(date_str: str, time_str: str) -> bool:
    """Проверяет, прошло ли уже время слота."""
    try:
        return datetime.now() > parse_slot_datetime(date_str, time_str)
    except Exception:
        return False


def save_json(path: Path, data: dict) -> None:
    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def load_json(path: Path) -> dict:
    """Загружаем данные и сразу чистим прошедшие слоты."""
    if not path.exists():
        return {}

    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        data = {}

    cleaned_data = {}

    for key, info in data.items():
        date = info.get("date")
        time = info.get("time")
        service = info.get("service", "gto")
        event_id = str(info.get("event_id", key))
        if (service in SERVICES and date in DATES
                and isinstance(time, str) and time and not is_time_passed(date, time)):
            cleaned_data[f"{service}:{event_id}"] = {
                **info, "service": service, "event_id": event_id,
            }

    if cleaned_data != data:
        save_json(path, cleaned_data)

    return cleaned_data


def load_data() -> dict:
    return load_json(DATA_FILE)


def save_data(data: dict) -> None:
    save_json(DATA_FILE, data)


def get_free_times(date: str, data: dict, service: str) -> list[str]:
    result = []

    for time_value in get_scheduled_times(service, date):
        if is_time_passed(date, time_value):
            continue

        count = sum(
            1
            for value in data.values()
            if value["service"] == service and value["date"] == date and value["time"] == time_value
        )

        if count < MAX_PEOPLE[service]:
            result.append(time_value)

    return result


def chunked(values: list[str], size: int):
    iterator = iter(values)
    return iter(lambda: list(islice(iterator, size)), [])


def payload_json(payload: dict) -> str:
    return json.dumps(payload, ensure_ascii=False)


def callback_button(label: str, payload: dict, color: str = "secondary") -> dict:
    return {
        "action": {
            "type": "callback",
            "label": label,
            "payload": payload_json(payload),
        },
        "color": color,
    }


def text_button(label: str, color: str = "secondary") -> dict:
    return {
        "action": {
            "type": "text",
            "label": label,
            "payload": payload_json({"cmd": label}),
        },
        "color": color,
    }


def keyboard_json(
    buttons: list[list[dict]],
    inline: bool = True,
    one_time: bool = False,
) -> str:
    return json.dumps(
        {
            "one_time": one_time,
            "inline": inline,
            "buttons": buttons,
        },
        ensure_ascii=False,
    )


def empty_keyboard() -> str:
    return keyboard_json([], inline=True)


def main_keyboard() -> str:
    return keyboard_json(
        [
            [text_button("Запись на ГТО-М", "primary")],
            [text_button("Запись на Нейро-Оптиму", "primary")],
            [text_button("Запись на VR", "primary")],
            [text_button("Удалить запись", "negative")],
            [text_button("Админка", "secondary")],
        ],
        inline=False,
    )


def slot_view(session: dict, data: dict) -> tuple[str, str]:
    service = session["service"]
    date = DATES[session["date_index"]]
    free = get_free_times(date, data, service)
    max_page = max(0, (len(free) - 1) // TIME_PAGE_SIZE)
    page = min(max(0, session.get("time_page", 0)), max_page)
    session["time_page"] = page
    def btn(label, cmd, color="secondary", **kwargs):
        return callback_button(label, {"cmd": cmd, "sid": session["sid"], **kwargs}, color)
    rows = [[btn(d, "date", "primary" if i == session["date_index"] else "secondary", index=i)
             for i, d in enumerate(DATES)]]
    for row in chunked(free[page * TIME_PAGE_SIZE:(page + 1) * TIME_PAGE_SIZE], 3):
        rows.append([btn(t, "slot", "positive", date=date, time=t) for t in row])
    nav = []
    if page > 0:
        nav.append(btn("◀️ время", "page", page=page - 1))
    if page < max_page:
        nav.append(btn("ещё время ▶️", "page", page=page + 1))
    if nav:
        rows.append(nav)
    text = f"Запись на {SERVICES[service]}\nДата: {date}\nВыберите время:"
    if not free:
        text += "\nСвободных слотов нет. Выберите другую дату."
    elif max_page:
        text += f"\nСтраница {page + 1}/{max_page + 1}"
    return text, keyboard_json(rows)


def get_current_date_index() -> int:
    """Определяет индекс текущей даты или ближайшей следующей."""
    try:
        current_date = datetime.now().date()

        for i, date_str in enumerate(DATES):
            date_obj = parse_slot_datetime(date_str).date()

            if date_obj >= current_date:
                return i

        return len(DATES) - 1

    except Exception:
        return 0


def get_field(obj: Any, key: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(key, default)

    return getattr(obj, key, default)


def parse_payload(payload: Any) -> dict:
    if isinstance(payload, dict):
        return payload

    if isinstance(payload, str):
        try:
            loaded = json.loads(payload)
            return loaded if isinstance(loaded, dict) else {}
        except json.JSONDecodeError:
            return {}

    return {}


def send_message(
    peer_id: int,
    text: str,
    keyboard: Optional[str] = None,
) -> None:
    params = {
        "peer_id": peer_id,
        "message": text,
        "random_id": get_random_id(),
    }

    if keyboard is not None:
        params["keyboard"] = keyboard

    vk.messages.send(**params)


def edit_or_send(
    peer_id: int,
    conversation_message_id: Optional[int],
    text: str,
    keyboard: Optional[str] = None,
) -> None:
    if conversation_message_id:
        try:
            params = {
                "peer_id": peer_id,
                "conversation_message_id": conversation_message_id,
                "message": text,
                "keyboard": keyboard if keyboard is not None else empty_keyboard(),
            }

            vk.messages.edit(**params)
            return

        except Exception:
            pass

    send_message(peer_id, text, keyboard)


def send_event_answer(
    event_id: Optional[str],
    user_id: int,
    peer_id: int,
    text: str,
) -> None:
    if not event_id:
        return

    try:
        vk.messages.sendMessageEventAnswer(
            event_id=event_id,
            user_id=user_id,
            peer_id=peer_id,
            event_data=json.dumps(
                {
                    "type": "show_snackbar",
                    "text": text,
                },
                ensure_ascii=False,
            ),
        )

    except Exception:
        pass


def send_long_message(peer_id: int, text: str) -> None:
    if not text:
        return

    lines = text.split("\n")
    chunk = ""

    for line in lines:
        if len(chunk) + len(line) + 1 > MAX_VK_MESSAGE:
            send_message(peer_id, chunk)
            chunk = line
        else:
            chunk = f"{chunk}\n{line}" if chunk else line

    if chunk:
        send_message(peer_id, chunk)


def clear_session(user_id: int) -> None:
    sessions.pop(user_id, None)


def set_session(user_id: int, state: str, **data: Any) -> None:
    sessions[user_id] = {
        "state": state,
        **data,
    }


def get_session(user_id: int) -> dict:
    return sessions.get(user_id, {})


def normalize_command(text: str) -> str:
    return text.strip().lower()


# ========= ЛОГИКА КОМАНД =========

def cmd_start(peer_id, user_id):
    clear_session(user_id)
    send_message(peer_id, "Выберите направление или удалите запись.", main_keyboard())


def cmd_admin(peer_id, user_id):
    if user_id not in ADMIN_IDS:
        send_message(peer_id, "У вас нет доступа.")
        return
    data = load_data()
    for service, name in SERVICES.items():
        lines = [f"Записи на {name}:"]
        total = 0
        for date in DATES:
            # Сохраняем видимость ранее сделанных записей даже после изменения расписания.
            scheduled = get_scheduled_times(service, date)
            booked = {v["time"] for v in data.values()
                      if v["service"] == service and v["date"] == date}
            for t in sorted(set(scheduled) | booked, key=lambda x: datetime.strptime(x, "%H:%M")):
                ids = [v["event_id"] for v in data.values() if v["service"] == service
                       and v["date"] == date and v["time"] == t]
                if ids:
                    total += len(ids)
                    lines.append(f"\n{date}, {t} — {len(ids)}/{MAX_PEOPLE[service]}"
                                 + (" (слот убран из расписания)" if t not in scheduled else ""))
                    lines.extend(f"• {uid}" for uid in ids)
        lines.append(f"\nВсего записей: {total}")
        send_long_message(peer_id, "\n".join(lines))


def delete_view(session, data):
    rows = []
    lines = [f"Записи для ID {session['event_id']}. Выберите, какую удалить:"]
    for service, name in SERVICES.items():
        record = data.get(f"{service}:{session['event_id']}")
        if record:
            lines.append(f"{name}: {record['date']} в {record['time']}")
            rows.append([callback_button(f"Удалить: {name}", {"cmd": "delete", "sid": session["sid"], "service": service}, "negative")])
    if not rows:
        return "Активных записей для этого ID нет.", empty_keyboard()
    rows.append([callback_button("Отмена", {"cmd": "cancel", "sid": session["sid"]})])
    return "\n".join(lines), keyboard_json(rows)


def handle_message(peer_id, user_id, text):
    text = text.strip()
    cmd = text.lower()
    if not cmd:
        return
    if cmd in {"/start", "начать", "старт"}:
        cmd_start(peer_id, user_id)
        return
    if cmd in {"/admin", "админка"}:
        clear_session(user_id)
        cmd_admin(peer_id, user_id)
        return
    commands = {f"запись на {name.lower()}": service for service, name in SERVICES.items()}
    commands.update({"/record": "gto", "запись": "gto"})
    if cmd in commands:
        set_session(user_id, "booking_waiting_for_id", service=commands[cmd], sid=uuid4().hex)
        send_message(peer_id, "Введите ваш ID на мероприятии:")
        return
    if cmd in {"/del_record", "удалить запись", "удаление записи"}:
        set_session(user_id, "delete_waiting_for_id", sid=uuid4().hex)
        send_message(peer_id, "Введите ваш ID на мероприятии:")
        return
    session = get_session(user_id)
    state = session.get("state")
    if state not in {"booking_waiting_for_id", "delete_waiting_for_id"}:
        send_message(peer_id, "Используйте кнопки меню.", main_keyboard())
        return
    if not re.fullmatch(r"[0-9]+", text):
        send_message(peer_id, "ID должен состоять только из цифр.")
        return
    data = load_data()
    session["event_id"] = text
    if state == "delete_waiting_for_id":
        session["state"] = "deleting"
        message, keyboard = delete_view(session, data)
    else:
        service = session["service"]
        record = data.get(f"{service}:{text}")
        if record:
            send_message(peer_id, f"Вы уже записаны на {SERVICES[service]}: {record['date']} в {record['time']}.")
            clear_session(user_id)
            return
        session.update(state="booking_choosing_slot", date_index=get_current_date_index(), time_page=0)
        message, keyboard = slot_view(session, data)
    send_message(peer_id, message, keyboard)


def handle_callback(obj):
    user_id = int(get_field(obj, "user_id", 0) or 0)
    peer_id = int(get_field(obj, "peer_id", user_id) or user_id)
    mid = get_field(obj, "conversation_message_id")
    eid = get_field(obj, "event_id")
    payload = parse_payload(get_field(obj, "payload", {}))
    session = get_session(user_id)
    cmd = payload.get("cmd")
    def answer(text):
        send_event_answer(eid, user_id, peer_id, text)
    def show(text, keyboard=None):
        edit_or_send(peer_id, mid, text, keyboard)
    if not session or payload.get("sid") != session.get("sid"):
        answer("Кнопка устарела. Начните заново через меню.")
        return
    data = load_data()
    if cmd == "cancel":
        clear_session(user_id)
        show("Действие отменено.")
        return
    if session.get("state") == "deleting" and cmd == "delete":
        service = payload.get("service")
        key = f"{service}:{session['event_id']}"
        if service not in SERVICES or key not in data:
            answer("Запись уже отсутствует.")
            return
        del data[key]
        save_data(data)
        message, keyboard = delete_view(session, data)
        show(f"Запись на {SERVICES[service]} удалена.\n\n{message}", keyboard)
        return
    if session.get("state") != "booking_choosing_slot":
        answer("Выберите действие в меню.")
        return
    service = session["service"]
    if cmd == "date":
        index = payload.get("index")
        if type(index) is not int or not 0 <= index < len(DATES):
            return
        session.update(date_index=index, time_page=0)
    elif cmd == "page":
        page = payload.get("page")
        if type(page) is not int:
            return
        session["time_page"] = page
    elif cmd == "slot":
        date, t = payload.get("date"), payload.get("time")
        if date != DATES[session["date_index"]] or t not in get_free_times(date, data, service):
            answer("Слот недоступен. Выберите другое время.")
        else:
            uid = session["event_id"]
            key = f"{service}:{uid}"
            if key in data:
                clear_session(user_id)
                show("Этот ID уже записан на данное направление.")
                return
            data[key] = {"event_id": uid, "service": service, "date": date, "time": t}
            save_data(data)
            clear_session(user_id)
            show(f"Вы успешно записались на {SERVICES[service]}!\nДата: {date}\nВремя: {t}\nID: {uid}")
            return
    else:
        answer("Неизвестная кнопка.")
        return
    show(*slot_view(session, data))


# ========= MAIN =========

def main() -> None:
    global vk

    if not VK_GROUP_TOKEN:
        raise RuntimeError(
            "Не задан VK_GROUP_TOKEN. Создайте .env по примеру .env.example"
        )

    if not VK_GROUP_ID:
        raise RuntimeError(
            "Не задан VK_GROUP_ID. Создайте .env по примеру .env.example"
        )

    vk_session = vk_api.VkApi(token=VK_GROUP_TOKEN)
    vk = vk_session.get_api()
    longpoll = VkBotLongPoll(vk_session, VK_GROUP_ID)

    print("VK bot started")

    for event in longpoll.listen():
        try:
            obj = getattr(event, "object", None) or getattr(event, "obj", None)

            if event.type == VkBotEventType.MESSAGE_NEW:
                message = get_field(obj, "message", obj)
                text = get_field(message, "text", "") or ""

                user_id = int(get_field(message, "from_id", 0) or 0)
                peer_id = int(get_field(message, "peer_id", user_id) or user_id)

                # Сообщения от групп и системные события игнорируем.
                if user_id <= 0:
                    continue

                handle_message(peer_id, user_id, text)

            elif event.type == VkBotEventType.MESSAGE_EVENT:
                handle_callback(obj)

        except Exception as exc:
            print(f"Ошибка обработки события: {exc}")


if __name__ == "__main__":
    main()
