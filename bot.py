import os
import time
import threading
import requests
import json
import pickle
from flask import Flask, request, jsonify
from datetime import datetime, timedelta
import logging
from collections import deque

# ========== НАСТРОЙКА ЛОГИРОВАНИЯ ==========
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

# ========== КОНФИГУРАЦИЯ ==========
TOKEN = "8977186531:AAFwl7w9GWT7zDPBWHmTF4KQzD6npHQ8i5U"
CHANNEL_ID = "@SnapSell350"
BASE_URL = f"https://api.telegram.org/bot{TOKEN}"
PUBLISH_COOLDOWN_SECONDS = 300  # 5 минут КД между публикациями

# ========== АДМИНИСТРАТОРЫ ==========
ALLOWED_USERS = [
    1524345644,  # @piggass - ГЛАВНЫЙ АДМИНИСТРАТОР
    6086269866,
]

# Файл для хранения данных
DATA_FILE = "bot_data.pkl"

app = Flask(__name__)

# Хранилище данных
user_data = {}
user_states = {}

# Очередь публикаций
publish_queue = deque()
queue_lock = threading.Lock()
last_publish_time = 0
queue_notified_users = {}  # Для отслеживания уведомлений о публикации

# ========== ШАБЛОН ДЛЯ ЗАМЕНЫ ==========
REPLACEMENT_TEMPLATE = """🔒Задание закончилось!
Дождитесь нового поста, чтобы откликнуться 

Не успеваете брать задания? Включите уведомления и получайте их первыми!"""

# ========== РАБОТА С ДАННЫМИ ==========
def save_data():
    """Сохранение данных в файл"""
    try:
        data_to_save = {
            "user_data": user_data,
            "user_states": user_states,
            "allowed_users": ALLOWED_USERS
        }
        with open(DATA_FILE, "wb") as f:
            pickle.dump(data_to_save, f)
        logger.info("💾 Данные сохранены")
    except Exception as e:
        logger.error(f"❌ Ошибка сохранения данных: {e}")

def load_data():
    """Загрузка данных из файла"""
    global user_data, user_states, ALLOWED_USERS
    try:
        if os.path.exists(DATA_FILE):
            with open(DATA_FILE, "rb") as f:
                data = pickle.load(f)
                user_data = data.get("user_data", {})
                user_states = data.get("user_states", {})
                ALLOWED_USERS = data.get("allowed_users", ALLOWED_USERS)
            logger.info(f"📂 Данные загружены: {len(user_data)} пользователей")
            logger.info(f"👥 Разрешено пользователей: {len(ALLOWED_USERS)}")
            
            restore_timers()
            restore_auto_unpin_timers()
            return True
    except Exception as e:
        logger.error(f"❌ Ошибка загрузки данных: {e}")
    return False

def restore_timers():
    """Восстановление таймеров после перезагрузки"""
    restored_count = 0
    for chat_id, data in user_data.items():
        # Восстанавливаем автопубликации
        for pub in data.get("auto_publications", []):
            if pub.get("active", False):
                schedule_auto_publication(chat_id, pub)
                restored_count += 1
                logger.info(f"🔄 Восстановлена автопубликация {pub['id']}")
        
        # Восстанавливаем обычные публикации
        for pub in data.get("publications", []):
            if datetime.now() < pub["replace_at"]:
                schedule_replacement(chat_id, pub)
                restored_count += 1
                logger.info(f"🔄 Восстановлен таймер для поста {pub['message_id']}")
            else:
                logger.info(f"⏰ Пост {pub['message_id']} просрочен, заменяем")
                replace_post_immediately(chat_id, pub)
    
    if restored_count > 0:
        logger.info(f"🔄 Восстановлено {restored_count} задач")

def restore_auto_unpin_timers():
    """Восстановление таймеров открепления"""
    for chat_id, data in user_data.items():
        for pub in data.get("auto_publications", []):
            if pub.get("should_pin", False) and pub.get("current_pinned_id"):
                unpin_at = pub.get("unpin_at")
                if unpin_at and datetime.now() < datetime.fromisoformat(unpin_at):
                    schedule_auto_unpin(chat_id, pub)
                    logger.info(f"🔄 Восстановлен таймер открепления для {pub['id']}")

def replace_post_immediately(chat_id, publication):
    """Немедленная замена поста"""
    try:
        template = publication["template"]
        result = edit_message(CHANNEL_ID, publication["message_id"], template)
        
        if result.get("ok"):
            logger.info(f"✅ Пост {publication['message_id']} заменён")
        else:
            logger.error(f"❌ Ошибка замены: {result}")
        
        if chat_id in user_data:
            user_data[chat_id]["publications"] = [
                pub for pub in user_data[chat_id]["publications"]
                if pub["message_id"] != publication["message_id"]
            ]
            save_data()
    except Exception as e:
        logger.error(f"❌ Ошибка немедленной замены: {e}")

# ========== ПРОВЕРКА ДОСТУПА ==========
def is_allowed_user(chat_id):
    """Проверка, имеет ли пользователь доступ"""
    return chat_id in ALLOWED_USERS

# ========== ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ ==========
def send_message(chat_id, text, reply_markup=None, parse_mode="Markdown"):
    """Отправка сообщения"""
    url = f"{BASE_URL}/sendMessage"
    payload = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": parse_mode
    }
    if reply_markup:
        payload["reply_markup"] = json.dumps(reply_markup)
    
    try:
        response = requests.post(url, json=payload, timeout=30)
        return response.json()
    except Exception as e:
        logger.error(f"Ошибка отправки сообщения: {e}")
        return {"ok": False, "error": str(e)}

def send_photo(chat_id, photo_url, caption=None, reply_markup=None, parse_mode="HTML"):
    """Отправка фото с подписью"""
    url = f"{BASE_URL}/sendPhoto"
    payload = {
        "chat_id": chat_id,
        "photo": photo_url,
        "parse_mode": parse_mode
    }
    if caption:
        payload["caption"] = caption
    if reply_markup:
        payload["reply_markup"] = json.dumps(reply_markup)
    
    try:
        response = requests.post(url, json=payload, timeout=30)
        return response.json()
    except Exception as e:
        logger.error(f"Ошибка отправки фото: {e}")
        return {"ok": False, "error": str(e)}

def edit_message(chat_id, message_id, text, parse_mode="HTML"):
    """Редактирование сообщения"""
    url = f"{BASE_URL}/editMessageText"
    payload = {
        "chat_id": chat_id,
        "message_id": message_id,
        "text": text,
        "parse_mode": parse_mode
    }
    try:
        response = requests.post(url, json=payload, timeout=30)
        return response.json()
    except Exception as e:
        logger.error(f"Ошибка редактирования сообщения: {e}")
        return {"ok": False, "error": str(e)}

def delete_message(chat_id, message_id):
    """Удаление сообщения"""
    url = f"{BASE_URL}/deleteMessage"
    payload = {
        "chat_id": chat_id,
        "message_id": message_id
    }
    try:
        response = requests.post(url, json=payload, timeout=30)
        return response.json()
    except Exception as e:
        logger.error(f"Ошибка удаления сообщения: {e}")
        return {"ok": False, "error": str(e)}

def promote_chat_member(chat_id, user_id, can_promote=False, can_change_info=False, 
                        can_post_messages=True, can_edit_messages=True, 
                        can_delete_messages=True, can_invite_users=True, 
                        can_restrict_members=True, can_pin_messages=True, 
                        can_manage_chat=True):
    """Назначение администратора"""
    url = f"{BASE_URL}/promoteChatMember"
    payload = {
        "chat_id": chat_id,
        "user_id": user_id,
        "can_promote": can_promote,
        "can_change_info": can_change_info,
        "can_post_messages": can_post_messages,
        "can_edit_messages": can_edit_messages,
        "can_delete_messages": can_delete_messages,
        "can_invite_users": can_invite_users,
        "can_restrict_members": can_restrict_members,
        "can_pin_messages": can_pin_messages,
        "can_manage_chat": can_manage_chat
    }
    try:
        response = requests.post(url, json=payload, timeout=30)
        result = response.json()
        if result.get("ok"):
            logger.info(f"✅ Пользователь {user_id} назначен администратором")
        else:
            logger.error(f"❌ Ошибка назначения администратора: {result}")
        return result
    except Exception as e:
        logger.error(f"❌ Ошибка назначения администратора: {e}")
        return {"ok": False, "error": str(e)}

def get_chat_member(chat_id, user_id):
    """Получение информации об участнике"""
    url = f"{BASE_URL}/getChatMember"
    payload = {
        "chat_id": chat_id,
        "user_id": user_id
    }
    try:
        response = requests.post(url, json=payload, timeout=30)
        return response.json()
    except Exception as e:
        logger.error(f"Ошибка получения участника: {e}")
        return {"ok": False, "error": str(e)}

def get_user_id_by_username(username):
    """Получение ID пользователя по username"""
    # Убираем @ если есть
    if username.startswith("@"):
        username = username[1:]
    
    # Используем getChatMember для получения ID
    # Но для этого пользователь должен быть в канале
    # Поэтому сначала проверяем через getChatMember
    
    # Альтернативный метод - через forwardMessage
    # Но проще использовать getChatMember после того как пользователь есть в канале
    
    # Возвращаем None, так как прямого способа получить ID по username нет
    # Пользователь должен быть в канале или ввести ID
    return None

def format_time(seconds):
    """Форматирование времени"""
    minutes = int(seconds // 60)
    seconds = int(seconds % 60)
    if minutes > 0:
        return f"{minutes} мин {seconds} сек"
    return f"{seconds} сек"

def send_to_channel_with_queue(chat_id, text=None, photo_url=None, is_auto=False, auto_pub_id=None, notify_user=True):
    """Отправка в канал с очередью"""
    global last_publish_time, queue_notified_users
    
    with queue_lock:
        current_time = time.time()
        time_since_last = current_time - last_publish_time
        
        if time_since_last < PUBLISH_COOLDOWN_SECONDS:
            wait_time = PUBLISH_COOLDOWN_SECONDS - time_since_last
            
            # Уведомляем пользователя о КД
            if notify_user:
                notify_text = (
                    f"⏳ *Публикация поставлена в очередь!*\n\n"
                    f"В данный момент действует *кулдаун {PUBLISH_COOLDOWN_SECONDS//60} минут* между публикациями.\n"
                    f"Ваша публикация будет опубликована через *{format_time(wait_time)}*.\n\n"
                    f"✅ Вы получите уведомление, когда публикация будет отправлена."
                )
                send_message(chat_id, notify_text)
            
            # Добавляем в очередь
            publish_queue.append({
                "chat_id": chat_id,
                "text": text,
                "photo_url": photo_url,
                "is_auto": is_auto,
                "auto_pub_id": auto_pub_id,
                "timestamp": current_time,
                "notify_user": notify_user
            })
            
            # Запускаем обработку очереди, если не запущена
            if not hasattr(publish_queue, '_processing'):
                publish_queue._processing = True
                threading.Thread(target=process_queue, daemon=True).start()
            
            return {"ok": True, "queued": True, "wait_time": wait_time}
        else:
            # Отправляем сразу
            result = send_to_channel(chat_id, text, photo_url, is_auto, auto_pub_id)
            return result

def process_queue():
    """Обработка очереди публикаций"""
    global last_publish_time
    
    while publish_queue:
        with queue_lock:
            if not publish_queue:
                break
            
            current_time = time.time()
            time_since_last = current_time - last_publish_time
            
            if time_since_last < PUBLISH_COOLDOWN_SECONDS:
                wait_time = PUBLISH_COOLDOWN_SECONDS - time_since_last
                logger.info(f"⏳ Ожидание КД: {wait_time:.0f} секунд")
                time.sleep(wait_time + 1)
                continue
            
            item = publish_queue.popleft()
        
        # Отправляем из очереди
        result = send_to_channel(
            item["chat_id"],
            item["text"],
            item.get("photo_url"),
            item.get("is_auto", False),
            item.get("auto_pub_id")
        )
        
        # Уведомляем пользователя об отправке
        if item.get("notify_user", True) and not item.get("is_auto", False):
            if result.get("ok"):
                send_message(
                    item["chat_id"],
                    "✅ *Ваша публикация успешно отправлена в канал!*"
                )
            else:
                send_message(
                    item["chat_id"],
                    f"❌ *Ошибка при отправке публикации!*\n\nПричина: {result.get('description', 'Неизвестная ошибка')}"
                )
        
        # Если это авто-публикация, обновляем счетчик
        if item.get("is_auto", False) and item.get("auto_pub_id"):
            for chat_id, data in user_data.items():
                for pub in data.get("auto_publications", []):
                    if pub["id"] == item["auto_pub_id"]:
                        pub["published_count"] += 1
                        save_data()
                        break
    
    publish_queue._processing = False

def send_to_channel(chat_id, text=None, photo_url=None, is_auto=False, auto_pub_id=None):
    """Отправка сообщения или фото в канал"""
    global last_publish_time
    
    url = f"{BASE_URL}/sendMessage"
    payload = {
        "chat_id": CHANNEL_ID,
        "parse_mode": "HTML"
    }
    
    try:
        if photo_url:
            # Отправляем фото
            result = send_photo(CHANNEL_ID, photo_url, text)
        else:
            # Отправляем текст
            payload["text"] = text
            response = requests.post(url, json=payload, timeout=30)
            result = response.json()
        
        if result.get("ok"):
            last_publish_time = time.time()
            logger.info(f"✅ Сообщение отправлено в канал")
        else:
            logger.error(f"❌ Ошибка отправки в канал: {result}")
        
        return result
    except Exception as e:
        logger.error(f"❌ Ошибка отправки в канал: {e}")
        return {"ok": False, "error": str(e)}

def pin_message(chat_id, message_id):
    """Закрепление сообщения"""
    url = f"{BASE_URL}/pinChatMessage"
    payload = {
        "chat_id": chat_id,
        "message_id": message_id
    }
    try:
        response = requests.post(url, json=payload, timeout=30)
        result = response.json()
        if result.get("ok"):
            logger.info(f"✅ Сообщение {message_id} закреплено")
        else:
            logger.error(f"❌ Ошибка закрепления: {result}")
        return result
    except Exception as e:
        logger.error(f"❌ Ошибка закрепления: {e}")
        return {"ok": False, "error": str(e)}

def unpin_message(chat_id, message_id):
    """Открепление сообщения"""
    url = f"{BASE_URL}/unpinChatMessage"
    payload = {
        "chat_id": chat_id,
        "message_id": message_id
    }
    try:
        response = requests.post(url, json=payload, timeout=30)
        result = response.json()
        if result.get("ok"):
            logger.info(f"✅ Сообщение {message_id} откреплено")
        else:
            logger.error(f"❌ Ошибка открепления: {result}")
        return result
    except Exception as e:
        logger.error(f"❌ Ошибка открепления: {e}")
        return {"ok": False, "error": str(e)}

def schedule_auto_unpin(chat_id, auto_pub):
    """Планирование автоматического открепления"""
    def auto_unpin():
        unpin_at = datetime.fromisoformat(auto_pub["unpin_at"])
        wait_seconds = (unpin_at - datetime.now()).total_seconds()
        if wait_seconds > 0:
            time.sleep(wait_seconds)
        
        if auto_pub.get("current_pinned_id"):
            unpin_message(CHANNEL_ID, auto_pub["current_pinned_id"])
            auto_pub["current_pinned_id"] = None
            save_data()
            logger.info(f"✅ Авто-открепление для {auto_pub['id']} выполнено")
    
    thread = threading.Thread(target=auto_unpin, daemon=False)
    thread.start()
    logger.info(f"⏱️ Запланировано открепление для {auto_pub['id']}")

# ========== ФУНКЦИЯ ДОБАВЛЕНИЯ АДМИНИСТРАТОРА ==========
def handle_add_admin(chat_id, user_input):
    """Обработка добавления администратора"""
    try:
        # Пробуем определить, что ввел пользователь - ID или username
        user_input = user_input.strip()
        
        # Если это username (начинается с @)
        if user_input.startswith("@"):
            username = user_input[1:]
            
            # Пытаемся получить информацию о пользователе
            # Используем getChatMember с @username (работает только если пользователь в канале)
            try:
                # Сначала проверяем, есть ли пользователь в канале
                member_url = f"{BASE_URL}/getChatMember"
                member_response = requests.post(
                    member_url,
                    json={"chat_id": CHANNEL_ID, "user_id": user_input},
                    timeout=30
                )
                member_result = member_response.json()
                
                if member_result.get("ok"):
                    user_id = member_result["result"]["user"]["id"]
                    user_info = member_result["result"]["user"]
                    full_name = user_info.get("first_name", "")
                    if user_info.get("last_name"):
                        full_name += f" {user_info['last_name']}"
                    
                    # Назначаем администратором
                    result = promote_chat_member(CHANNEL_ID, user_id)
                    
                    if result.get("ok"):
                        send_message(
                            chat_id,
                            f"✅ *Пользователь успешно назначен администратором!*\n\n"
                            f"👤 Имя: {full_name}\n"
                            f"🆔 ID: `{user_id}`\n"
                            f"📱 Username: @{username}\n\n"
                            f"Пользователь теперь может управлять каналом."
                        )
                        logger.info(f"✅ Администратор {user_id} назначен в {CHANNEL_ID}")
                    else:
                        error = result.get("description", "Неизвестная ошибка")
                        send_message(
                            chat_id,
                            f"❌ *Ошибка назначения администратора!*\n\n"
                            f"Причина: {error}\n\n"
                            f"Убедитесь, что бот имеет право назначать администраторов."
                        )
                else:
                    # Пользователь не в канале, предлагаем ввести ID
                    send_message(
                        chat_id,
                        f"❌ *Пользователь @{username} не найден в канале!*\n\n"
                        f"Пожалуйста, убедитесь, что:\n"
                        f"1. Пользователь подписан на канал\n"
                        f"2. Username введен правильно\n\n"
                        f"Или отправьте числовой *ID* пользователя."
                    )
            except Exception as e:
                logger.error(f"Ошибка при проверке пользователя: {e}")
                send_message(
                    chat_id,
                    f"❌ *Ошибка при проверке пользователя!*\n\n"
                    f"Пожалуйста, отправьте числовой *ID* пользователя."
                )
        
        # Если это числовой ID
        else:
            try:
                user_id = int(user_input)
                
                # Проверяем, есть ли пользователь в канале
                member_result = get_chat_member(CHANNEL_ID, user_id)
                
                if member_result.get("ok"):
                    user_info = member_result["result"]["user"]
                    full_name = user_info.get("first_name", "")
                    if user_info.get("last_name"):
                        full_name += f" {user_info['last_name']}"
                    username = user_info.get("username", "нет username")
                    
                    # Назначаем администратором
                    result = promote_chat_member(CHANNEL_ID, user_id)
                    
                    if result.get("ok"):
                        send_message(
                            chat_id,
                            f"✅ *Пользователь успешно назначен администратором!*\n\n"
                            f"👤 Имя: {full_name}\n"
                            f"🆔 ID: `{user_id}`\n"
                            f"📱 Username: @{username}\n\n"
                            f"Пользователь теперь может управлять каналом."
                        )
                        logger.info(f"✅ Администратор {user_id} назначен в {CHANNEL_ID}")
                    else:
                        error = result.get("description", "Неизвестная ошибка")
                        send_message(
                            chat_id,
                            f"❌ *Ошибка назначения администратора!*\n\n"
                            f"Причина: {error}\n\n"
                            f"Убедитесь, что бот имеет право назначать администраторов."
                        )
                else:
                    error = member_result.get("description", "Пользователь не найден")
                    send_message(
                        chat_id,
                        f"❌ *Пользователь с ID `{user_id}` не найден в канале!*\n\n"
                        f"Причина: {error}\n\n"
                        f"Пожалуйста, убедитесь, что пользователь подписан на канал."
                    )
            except ValueError:
                send_message(
                    chat_id,
                    f"❌ *Неверный формат!*\n\n"
                    f"Отправьте либо:\n"
                    f"• `@username` - если пользователь есть в канале\n"
                    f"• `123456789` - числовой ID пользователя"
                )
    
    except Exception as e:
        logger.error(f"Ошибка добавления администратора: {e}")
        send_message(chat_id, f"❌ *Ошибка:* {str(e)}")

def get_main_keyboard():
    """Главное меню"""
    return {
        "inline_keyboard": [
            [{"text": "📤 Выложить публикацию", "callback_data": "publish"}],
            [{"text": "🔄 Автопубликации", "callback_data": "auto_publish"}],
            [{"text": "👑 Добавить администратора", "callback_data": "add_admin"}]
        ]
    }

def get_auto_publish_keyboard():
    """Меню автопубликаций"""
    return {
        "inline_keyboard": [
            [{"text": "📝 Создать автопубликацию", "callback_data": "create_auto"}],
            [{"text": "📋 Список автопубликаций", "callback_data": "list_auto"}],
            [{"text": "🔙 Назад", "callback_data": "back_to_menu"}]
        ]
    }

def get_back_keyboard():
    """Клавиатура с кнопкой Назад"""
    return {
        "inline_keyboard": [
            [{"text": "🔙 Назад", "callback_data": "back_to_auto_menu"}]
        ]
    }

def get_back_to_menu_keyboard():
    """Клавиатура с кнопкой Назад в главное меню"""
    return {
        "inline_keyboard": [
            [{"text": "🔙 Назад в меню", "callback_data": "back_to_menu"}]
        ]
    }

def get_pin_keyboard():
    """Клавиатура для выбора закрепления"""
    return {
        "inline_keyboard": [
            [{"text": "✅ Да, закреплять", "callback_data": "pin_yes"}],
            [{"text": "❌ Нет, не закреплять", "callback_data": "pin_no"}],
            [{"text": "🔙 Назад", "callback_data": "back_to_auto_menu"}]
        ]
    }

def get_delete_confirm_keyboard(pub_index):
    """Клавиатура для подтверждения удаления"""
    return {
        "inline_keyboard": [
            [{"text": "✅ Да, удалить", "callback_data": f"delete_confirm_{pub_index}"}],
            [{"text": "❌ Нет", "callback_data": "list_auto"}]
        ]
    }

def get_auto_list_keyboard(publications):
    """Клавиатура для списка автопубликаций"""
    keyboard = []
    for i, pub in enumerate(publications, 1):
        if pub.get("active", False):
            status = "🟢 Активна"
        else:
            status = "🔴 Завершена"
        keyboard.append([{"text": f"{i}. {status}", "callback_data": f"select_auto_{i}"}])
    
    keyboard.append([{"text": "🔙 Назад", "callback_data": "back_to_auto_menu"}])
    return {"inline_keyboard": keyboard}

# ========== ОБРАБОТЧИКИ КОМАНД ==========
def handle_start(chat_id):
    """Команда /start с проверкой доступа"""
    if not is_allowed_user(chat_id):
        send_message(
            chat_id,
            "🚫 *У вас нет панели администратора для пользования данным ботом*\n\n"
            "Доступ разрешен только администраторам."
        )
        logger.warning(f"⚠️ Неавторизованный доступ: {chat_id}")
        return
    
    if chat_id not in user_data:
        user_data[chat_id] = {
            "publications": [],
            "auto_publications": []
        }
        save_data()
        logger.info(f"👤 Новый администратор: {chat_id}")
    
    text = (
        "👋 *Добро пожаловать в бота управления публикациями!*\n\n"
        "Здесь вы можете:\n"
        "• *Выложить публикацию* в канал с автоматической заменой\n"
        "• *Настроить автопубликации* - периодическая публикация постов\n"
        "• *Добавить администратора* в канал\n\n"
        f"⏱ *Кулдаун между публикациями: {PUBLISH_COOLDOWN_SECONDS//60} минут*\n\n"
        "Выберите действие ниже 👇"
    )
    send_message(chat_id, text, reply_markup=get_main_keyboard())

def handle_publish_callback(chat_id):
    """Начало публикации"""
    if not is_allowed_user(chat_id):
        send_message(chat_id, "🚫 У вас нет доступа к этому боту.")
        return
    
    if chat_id not in user_data:
        user_data[chat_id] = {
            "publications": [],
            "auto_publications": []
        }
        save_data()
    
    user_states[chat_id] = "waiting_for_publication"
    send_message(
        chat_id,
        "📝 *Отправьте текст публикации* или *фото* с подписью, которые вы хотите выложить в канал.\n\n"
        "Если отправляете фото, добавьте к нему подпись в виде текста.\n\n"
        f"⏱ *Важно:* При действующем кулдауне публикация будет поставлена в очередь и вы получите уведомление.",
        reply_markup=get_back_keyboard()
    )

def handle_auto_publish_callback(chat_id):
    """Меню автопубликаций"""
    if not is_allowed_user(chat_id):
        send_message(chat_id, "🚫 У вас нет доступа к этому боту.")
        return
    
    if chat_id not in user_data:
        user_data[chat_id] = {
            "publications": [],
            "auto_publications": []
        }
        save_data()
    
    send_message(
        chat_id,
        "🔄 *Меню автопубликаций*\n\n"
        "Выберите действие:",
        reply_markup=get_auto_publish_keyboard()
    )

def handle_create_auto_callback(chat_id):
    """Создание новой автопубликации"""
    user_states[chat_id] = "waiting_for_auto_publication"
    send_message(
        chat_id,
        "📝 *Отправьте текст публикации* или *фото* с подписью для автопубликации.\n\n"
        "Если отправляете фото, добавьте к нему подпись в виде текста.\n\n"
        f"⏱ *Важно:* Автопубликации также подчиняются общему кулдауну.",
        reply_markup=get_back_keyboard()
    )

def handle_list_auto_callback(chat_id):
    """Показать список автопубликаций"""
    if chat_id not in user_data:
        user_data[chat_id] = {
            "publications": [],
            "auto_publications": []
        }
        save_data()
    
    publications = user_data[chat_id].get("auto_publications", [])
    
    if not publications:
        send_message(
            chat_id,
            "📋 *Список автопубликаций*\n\n"
            "У вас пока нет автопубликаций.",
            reply_markup=get_auto_publish_keyboard()
        )
        return
    
    text = "📋 *Список ваших автопубликаций:*\n\n"
    for i, pub in enumerate(publications, 1):
        status = "🟢 Активна" if pub.get("active", False) else "🔴 Завершена"
        pin_status = "📌 Закреплять" if pub.get("should_pin", False) else "❌ Не закреплять"
        text += f"*{i}.* Состояние: {status}\n"
        text += f"   📝 Текст: `{pub['text'][:30]}{'...' if len(pub['text']) > 30 else ''}`\n"
        text += f"   ⏱ Интервал: {pub['interval_minutes']} мин\n"
        text += f"   🔢 Опубликовано: {pub.get('published_count', 0)}/{pub.get('total_count', 0)}\n"
        text += f"   {pin_status}\n\n"
    
    text += "ℹ️ Отправьте *номер публикации*, чтобы удалить её."
    
    send_message(
        chat_id,
        text,
        reply_markup=get_auto_list_keyboard(publications)
    )
    
    user_states[chat_id] = "waiting_for_auto_delete"

def handle_add_admin_callback(chat_id):
    """Обработка кнопки добавления администратора"""
    if not is_allowed_user(chat_id):
        send_message(chat_id, "🚫 У вас нет доступа к этому боту.")
        return
    
    # Проверяем, является ли бот администратором
    try:
        admins_url = f"{BASE_URL}/getChatAdministrators"
        admins_response = requests.post(admins_url, json={"chat_id": CHANNEL_ID}, timeout=30)
        
        if not admins_response.json().get("ok"):
            send_message(
                chat_id,
                "❌ *Бот не является администратором канала!*\n\n"
                "Для добавления администраторов бот должен быть администратором с правом назначать администраторов."
            )
            return
        
        admins = admins_response.json().get("result", [])
        bot_info = requests.get(f"{BASE_URL}/getMe", timeout=30).json()
        bot_id = bot_info["result"]["id"]
        
        is_admin = any(admin["user"]["id"] == bot_id for admin in admins)
        
        if not is_admin:
            send_message(
                chat_id,
                "❌ *Бот не является администратором канала!*\n\n"
                "Добавьте бота в администраторы канала для использования этой функции."
            )
            return
        
        # Проверяем права на назначение администраторов
        bot_admin = next((a for a in admins if a["user"]["id"] == bot_id), None)
        if bot_admin and not bot_admin.get("can_promote_members", False):
            send_message(
                chat_id,
                "❌ *У бота нет права назначать администраторов!*\n\n"
                "Дайте боту право 'Назначать администраторов' в настройках."
            )
            return
        
    except Exception as e:
        logger.error(f"Ошибка проверки прав: {e}")
        send_message(chat_id, f"❌ *Ошибка проверки прав:* {str(e)}")
        return
    
    # Устанавливаем состояние ожидания ввода
    user_states[chat_id] = "waiting_for_admin_input"
    send_message(
        chat_id,
        "👑 *Добавление администратора*\n\n"
        "Отправьте *username* или *ID* пользователя, которого хотите назначить администратором.\n\n"
        "• `@username` - если пользователь есть в канале\n"
        "• `123456789` - числовой ID пользователя\n\n"
        "Пользователь должен быть подписан на канал.",
        reply_markup=get_back_to_menu_keyboard()
    )

def handle_back_to_menu(chat_id):
    """Возврат в главное меню"""
    if chat_id not in user_data:
        user_data[chat_id] = {
            "publications": [],
            "auto_publications": []
        }
        save_data()
    
    user_states.pop(chat_id, None)
    send_message(
        chat_id,
        "🔙 *Возврат в главное меню*\n\nВыберите действие:",
        reply_markup=get_main_keyboard()
    )

def handle_back_to_auto_menu(chat_id):
    """Возврат в меню автопубликаций"""
    user_states.pop(chat_id, None)
    send_message(
        chat_id,
        "🔙 *Меню автопубликаций*\n\nВыберите действие:",
        reply_markup=get_auto_publish_keyboard()
    )

def handle_text_message(chat_id, text):
    """Обработка текстовых сообщений"""
    if not is_allowed_user(chat_id):
        send_message(chat_id, "🚫 У вас нет доступа к этому боту.")
        return
    
    state = user_states.get(chat_id)
    
    if state == "waiting_for_publication":
        handle_publish_text(chat_id, text, None)
    elif state == "waiting_for_time":
        handle_publish_time(chat_id, text)
    elif state == "waiting_for_auto_publication":
        handle_auto_text(chat_id, text, None)
    elif state == "waiting_for_auto_interval":
        handle_auto_interval(chat_id, text)
    elif state == "waiting_for_auto_count":
        handle_auto_count(chat_id, text)
    elif state == "waiting_for_auto_delete":
        handle_auto_delete(chat_id, text)
    elif state == "waiting_for_pin_days":
        handle_pin_days(chat_id, text)
    elif state == "waiting_for_admin_input":
        handle_add_admin(chat_id, text)

def handle_photo_message(chat_id, photo, caption):
    """Обработка фото сообщений"""
    if not is_allowed_user(chat_id):
        send_message(chat_id, "🚫 У вас нет доступа к этому боту.")
        return
    
    state = user_states.get(chat_id)
    
    # Получаем file_id самого большого фото
    photo_file_id = photo[-1]["file_id"] if isinstance(photo, list) else photo
    
    if state == "waiting_for_publication":
        handle_publish_text(chat_id, caption, photo_file_id)
    elif state == "waiting_for_auto_publication":
        handle_auto_text(chat_id, caption, photo_file_id)

# ========== ОБЫЧНЫЕ ПУБЛИКАЦИИ ==========
def handle_publish_text(chat_id, text, photo_id):
    """Обработка текста/фото публикации"""
    if chat_id not in user_data:
        user_data[chat_id] = {
            "publications": [],
            "auto_publications": []
        }
        save_data()
    
    user_data[chat_id]["publish_text"] = text
    user_data[chat_id]["publish_photo"] = photo_id
    user_states[chat_id] = "waiting_for_time"
    
    send_message(
        chat_id,
        "⏱ *Укажите время в минутах*, через которое публикация заменится на шаблон.\n\n"
        "Пример: `120` — замена через 2 часа.\n"
        "Отправьте *только число*.",
        reply_markup=get_back_keyboard()
    )

def handle_publish_time(chat_id, text):
    """Обработка времени публикации"""
    try:
        delay_minutes = int(text.strip())
        if delay_minutes <= 0:
            raise ValueError("Время должно быть положительным")
    except ValueError:
        send_message(chat_id, "❌ Пожалуйста, отправьте *положительное целое число* (количество минут).")
        return
    
    publish_text = user_data.get(chat_id, {}).get("publish_text")
    publish_photo = user_data.get(chat_id, {}).get("publish_photo")
    
    if not publish_text and not publish_photo:
        send_message(chat_id, "❌ Ошибка: текст публикации не найден. Начните заново /start")
        user_states.pop(chat_id, None)
        return
    
    try:
        # Отправляем с уведомлением о КД
        result = send_to_channel_with_queue(chat_id, publish_text, publish_photo, notify_user=True)
        
        if result.get("queued"):
            # Публикация в очереди, уведомление уже отправлено
            user_states.pop(chat_id, None)
            user_data[chat_id].pop("publish_text", None)
            user_data[chat_id].pop("publish_photo", None)
            return
        
        if result.get("ok"):
            message_id = result["result"]["message_id"]
            current_template = REPLACEMENT_TEMPLATE
            
            publication = {
                "message_id": message_id,
                "replace_at": datetime.now() + timedelta(minutes=delay_minutes),
                "template": current_template,
                "chat_id": CHANNEL_ID,
                "created_at": datetime.now().isoformat(),
                "has_photo": bool(publish_photo)
            }
            
            if "publications" not in user_data[chat_id]:
                user_data[chat_id]["publications"] = []
            
            user_data[chat_id]["publications"].append(publication)
            save_data()
            
            schedule_replacement(chat_id, publication)
            
            send_message(
                chat_id,
                f"✅ *Публикация успешно выложена!*\n\n"
                f"🔹 Публикация отправлена в канал.\n"
                f"🔹 Замена произойдет через *{delay_minutes} минут*.\n\n"
                f"⏳ Таймер запущен!",
                reply_markup=get_main_keyboard()
            )
            
            user_states.pop(chat_id, None)
            user_data[chat_id].pop("publish_text", None)
            user_data[chat_id].pop("publish_photo", None)
        else:
            error_msg = result.get('description', 'Неизвестная ошибка')
            send_message(
                chat_id,
                f"❌ *Ошибка при публикации!*\n\n"
                f"Причина: {error_msg}\n\n"
                f"Проверьте, что бот является администратором канала.",
                reply_markup=get_main_keyboard()
            )
    except Exception as e:
        logger.error(f"Ошибка публикации: {e}")
        send_message(chat_id, f"❌ Ошибка: {str(e)}", reply_markup=get_main_keyboard())

# ========== АВТОПУБЛИКАЦИИ ==========
def handle_auto_text(chat_id, text, photo_id):
    """Обработка текста/фото автопубликации"""
    if chat_id not in user_data:
        user_data[chat_id] = {
            "publications": [],
            "auto_publications": []
        }
        save_data()
    
    user_data[chat_id]["auto_text"] = text
    user_data[chat_id]["auto_photo"] = photo_id
    user_states[chat_id] = "waiting_for_auto_interval"
    
    send_message(
        chat_id,
        "⏱ *Укажите интервал в минутах* между публикациями.\n\n"
        "Пример: `60` — публикация каждый час.\n"
        "Отправьте *только число*.",
        reply_markup=get_back_keyboard()
    )

def handle_auto_interval(chat_id, text):
    """Обработка интервала автопубликации"""
    try:
        interval_minutes = int(text.strip())
        if interval_minutes <= 0:
            raise ValueError("Интервал должен быть положительным")
    except ValueError:
        send_message(chat_id, "❌ Пожалуйста, отправьте *положительное целое число* (количество минут).")
        return
    
    user_data[chat_id]["auto_interval"] = interval_minutes
    user_states[chat_id] = "waiting_for_auto_count"
    
    send_message(
        chat_id,
        f"🔢 *Укажите количество публикаций*\n\n"
        f"Сколько раз должен опубликоваться пост?\n"
        f"Интервал: *{interval_minutes} минут*\n\n"
        f"Пример: `5` — опубликуется 5 раз.",
        reply_markup=get_back_keyboard()
    )

def handle_auto_count(chat_id, text):
    """Обработка количества автопубликаций"""
    try:
        count = int(text.strip())
        if count <= 0:
            raise ValueError("Количество должно быть положительным")
    except ValueError:
        send_message(chat_id, "❌ Пожалуйста, отправьте *положительное целое число*.")
        return
    
    user_data[chat_id]["auto_count"] = count
    user_states[chat_id] = "waiting_for_pin"
    
    auto_text = user_data[chat_id].get("auto_text", "")
    send_message(
        chat_id,
        f"📌 *Закреплять ли публикации?*\n\n"
        f"Текст: `{auto_text[:50]}{'...' if len(auto_text) > 50 else ''}`\n"
        f"Интервал: *{user_data[chat_id]['auto_interval']} минут*\n"
        f"Количество: *{count} раз*\n\n"
        f"Выберите опцию:",
        reply_markup=get_pin_keyboard()
    )

def handle_pin_choice(chat_id, choice):
    """Обработка выбора закрепления"""
    if choice == "pin_no":
        # Без закрепления
        auto_text = user_data[chat_id].get("auto_text")
        auto_photo = user_data[chat_id].get("auto_photo")
        interval = user_data[chat_id].get("auto_interval")
        count = user_data[chat_id].get("auto_count")
        
        if not auto_text and not auto_photo or not interval or not count:
            send_message(chat_id, "❌ Ошибка: данные не найдены. Начните заново /start")
            user_states.pop(chat_id, None)
            return
        
        auto_pub = {
            "id": int(time.time()),
            "text": auto_text,
            "photo": auto_photo,
            "interval_minutes": interval,
            "total_count": count,
            "published_count": 0,
            "active": True,
            "should_pin": False,
            "current_pinned_id": None,
            "unpin_days": 0,
            "created_at": datetime.now().isoformat()
        }
        
        if "auto_publications" not in user_data[chat_id]:
            user_data[chat_id]["auto_publications"] = []
        
        user_data[chat_id]["auto_publications"].append(auto_pub)
        save_data()
        
        schedule_auto_publication(chat_id, auto_pub)
        
        send_message(
            chat_id,
            f"✅ *Автопубликация настроена!*\n\n"
            f"📝 Текст: `{auto_text[:50]}{'...' if len(auto_text) > 50 else ''}`\n"
            f"⏱ Интервал: *{interval} минут*\n"
            f"🔢 Количество: *{count} раз*\n"
            f"📌 Закрепление: *без закрепления*\n\n"
            f"🔄 Первая публикация будет отправлена сейчас!",
            reply_markup=get_auto_publish_keyboard()
        )
        
        user_states.pop(chat_id, None)
        user_data[chat_id].pop("auto_text", None)
        user_data[chat_id].pop("auto_photo", None)
        user_data[chat_id].pop("auto_interval", None)
        user_data[chat_id].pop("auto_count", None)
        
        send_auto_publication(chat_id, auto_pub)
    
    elif choice == "pin_yes":
        user_states[chat_id] = "waiting_for_pin_days"
        send_message(
            chat_id,
            "📌 *На сколько дней закрепить публикации?*\n\n"
            "Отправьте *число* (количество дней).\n"
            "Пример: `3` — закрепить на 3 дня.",
            reply_markup=get_back_keyboard()
        )

def handle_pin_days(chat_id, text):
    """Обработка количества дней закрепления"""
    try:
        days = int(text.strip())
        if days <= 0:
            raise ValueError("Количество дней должно быть положительным")
    except ValueError:
        send_message(chat_id, "❌ Пожалуйста, отправьте *положительное целое число* (количество дней).")
        return
    
    auto_text = user_data[chat_id].get("auto_text")
    auto_photo = user_data[chat_id].get("auto_photo")
    interval = user_data[chat_id].get("auto_interval")
    count = user_data[chat_id].get("auto_count")
    
    if not auto_text and not auto_photo or not interval or not count:
        send_message(chat_id, "❌ Ошибка: данные не найдены. Начните заново /start")
        user_states.pop(chat_id, None)
        return
    
    auto_pub = {
        "id": int(time.time()),
        "text": auto_text,
        "photo": auto_photo,
        "interval_minutes": interval,
        "total_count": count,
        "published_count": 0,
        "active": True,
        "should_pin": True,
        "current_pinned_id": None,
        "unpin_days": days,
        "unpin_at": None,
        "created_at": datetime.now().isoformat()
    }
    
    if "auto_publications" not in user_data[chat_id]:
        user_data[chat_id]["auto_publications"] = []
    
    user_data[chat_id]["auto_publications"].append(auto_pub)
    save_data()
    
    schedule_auto_publication(chat_id, auto_pub)
    
    send_message(
        chat_id,
        f"✅ *Автопубликация настроена!*\n\n"
        f"📝 Текст: `{auto_text[:50]}{'...' if len(auto_text) > 50 else ''}`\n"
        f"⏱ Интервал: *{interval} минут*\n"
        f"🔢 Количество: *{count} раз*\n"
        f"📌 Закрепление: *на {days} дней*\n\n"
        f"🔄 Первая публикация будет отправлена сейчас!",
        reply_markup=get_auto_publish_keyboard()
    )
    
    user_states.pop(chat_id, None)
    user_data[chat_id].pop("auto_text", None)
    user_data[chat_id].pop("auto_photo", None)
    user_data[chat_id].pop("auto_interval", None)
    user_data[chat_id].pop("auto_count", None)
    
    send_auto_publication(chat_id, auto_pub)

def send_auto_publication(chat_id, auto_pub):
    """Отправка одной автопубликации"""
    try:
        # Автопубликации не уведомляют пользователя о КД
        result = send_to_channel_with_queue(
            chat_id, 
            auto_pub["text"], 
            auto_pub.get("photo"),
            is_auto=True,
            auto_pub_id=auto_pub["id"],
            notify_user=False  # Не уведомляем о КД для авто-публикаций
        )
        
        if result.get("ok") or result.get("queued"):
            if result.get("ok"):
                message_id = result["result"]["message_id"]
                auto_pub["published_count"] += 1
                
                if auto_pub.get("should_pin", False):
                    if auto_pub.get("current_pinned_id"):
                        unpin_message(CHANNEL_ID, auto_pub["current_pinned_id"])
                    
                    pin_message(CHANNEL_ID, message_id)
                    auto_pub["current_pinned_id"] = message_id
                    
                    # Планируем открепление
                    unpin_at = datetime.now() + timedelta(days=auto_pub["unpin_days"])
                    auto_pub["unpin_at"] = unpin_at.isoformat()
                    schedule_auto_unpin(chat_id, auto_pub)
                
                logger.info(f"✅ Автопубликация {auto_pub['id']} отправлена ({auto_pub['published_count']}/{auto_pub['total_count']})")
                save_data()
                
                if auto_pub["published_count"] <= auto_pub["total_count"]:
                    current_template = REPLACEMENT_TEMPLATE
                    
                    publication = {
                        "message_id": message_id,
                        "replace_at": datetime.now() + timedelta(minutes=auto_pub["interval_minutes"]),
                        "template": current_template,
                        "chat_id": CHANNEL_ID,
                        "is_auto": True,
                        "auto_id": auto_pub["id"],
                        "has_photo": bool(auto_pub.get("photo"))
                    }
                    
                    if "publications" not in user_data[chat_id]:
                        user_data[chat_id]["publications"] = []
                    
                    user_data[chat_id]["publications"].append(publication)
                    save_data()
                    
                    schedule_replacement(chat_id, publication)
                
                if auto_pub["published_count"] >= auto_pub["total_count"]:
                    auto_pub["active"] = False
                    save_data()
                    logger.info(f"✅ Автопубликация {auto_pub['id']} завершена")
                    
                    if auto_pub.get("should_pin", False) and auto_pub.get("current_pinned_id"):
                        unpin_message(CHANNEL_ID, auto_pub["current_pinned_id"])
                        auto_pub["current_pinned_id"] = None
                        save_data()
                    
                    send_message(
                        chat_id,
                        f"✅ *Автопубликация завершена!*\n\n"
                        f"Все *{auto_pub['total_count']}* публикаций отправлены.\n"
                        f"📝 Текст: `{auto_pub['text'][:50]}{'...' if len(auto_pub['text']) > 50 else ''}`",
                        reply_markup=get_auto_publish_keyboard()
                    )
        else:
            logger.error(f"❌ Ошибка автопубликации: {result}")
    except Exception as e:
        logger.error(f"❌ Ошибка при автопубликации: {e}")

def schedule_auto_publication(chat_id, auto_pub):
    """Планирование следующей автопубликации"""
    def auto_publish_loop():
        while auto_pub.get("active", False) and auto_pub["published_count"] < auto_pub["total_count"]:
            time.sleep(auto_pub["interval_minutes"] * 60)
            
            if not auto_pub.get("active", False):
                break
            
            send_auto_publication(chat_id, auto_pub)
    
    thread = threading.Thread(target=auto_publish_loop, daemon=False)
    thread.start()
    logger.info(f"🔄 Запущена автопубликация {auto_pub['id']}")

# ========== УДАЛЕНИЕ АВТОПУБЛИКАЦИЙ ==========
def handle_auto_delete(chat_id, text):
    """Обработка удаления автопубликации по номеру"""
    try:
        index = int(text.strip()) - 1
    except ValueError:
        send_message(
            chat_id,
            "❌ Пожалуйста, отправьте *номер* публикации из списка.",
            reply_markup=get_auto_publish_keyboard()
        )
        return
    
    publications = user_data.get(chat_id, {}).get("auto_publications", [])
    
    if index < 0 or index >= len(publications):
        send_message(
            chat_id,
            "❌ Публикация с таким номером не найдена.",
            reply_markup=get_auto_publish_keyboard()
        )
        return
    
    pub = publications[index]
    status = "активна" if pub.get("active", False) else "завершена"
    
    # Спрашиваем подтверждение
    text_msg = (
        f"⚠️ *Вы уверены, что хотите удалить эту автопубликацию?*\n\n"
        f"📝 Текст: `{pub['text'][:50]}{'...' if len(pub['text']) > 50 else ''}`\n"
        f"📌 Статус: *{status}*\n"
        f"⏱ Интервал: *{pub['interval_minutes']} минут*\n"
        f"🔢 Опубликовано: {pub.get('published_count', 0)}/{pub.get('total_count', 0)}\n\n"
        f"Это действие нельзя отменить!"
    )
    
    send_message(
        chat_id,
        text_msg,
        reply_markup=get_delete_confirm_keyboard(index)
    )
    
    user_states[chat_id] = "waiting_for_delete_confirm"

def handle_delete_confirm(chat_id, index):
    """Подтверждение удаления автопубликации"""
    publications = user_data.get(chat_id, {}).get("auto_publications", [])
    
    if index < 0 or index >= len(publications):
        send_message(
            chat_id,
            "❌ Публикация уже была удалена.",
            reply_markup=get_auto_publish_keyboard()
        )
        user_states.pop(chat_id, None)
        return
    
    pub = publications[index]
    
    # Отключаем активность
    pub["active"] = False
    
    # Открепляем если было закреплено
    if pub.get("should_pin", False) and pub.get("current_pinned_id"):
        unpin_message(CHANNEL_ID, pub["current_pinned_id"])
        pub["current_pinned_id"] = None
    
    save_data()
    
    send_message(
        chat_id,
        f"✅ *Автопубликация успешно удалена!*\n\n"
        f"📝 Текст: `{pub['text'][:50]}{'...' if len(pub['text']) > 50 else ''}`",
        reply_markup=get_auto_publish_keyboard()
    )
    
    user_states.pop(chat_id, None)

# ========== ФОНОВЫЕ ЗАДАЧИ ==========
def schedule_replacement(chat_id, publication):
    """Планирование замены конкретной публикации"""
    def replace_post():
        wait_seconds = (publication["replace_at"] - datetime.now()).total_seconds()
        if wait_seconds > 0:
            while wait_seconds > 0:
                time.sleep(min(60, wait_seconds))
                wait_seconds -= 60
                if chat_id in user_data:
                    found = any(
                        pub["message_id"] == publication["message_id"]
                        for pub in user_data[chat_id].get("publications", [])
                    )
                    if not found:
                        logger.info(f"⏹️ Пост {publication['message_id']} отменён")
                        return
        
        try:
            if chat_id not in user_data:
                return
            
            publications = user_data[chat_id].get("publications", [])
            found_pub = None
            for pub in publications:
                if pub["message_id"] == publication["message_id"]:
                    found_pub = pub
                    break
            
            if not found_pub:
                return
            
            template = found_pub["template"]
            
            if found_pub.get("is_auto", False):
                auto_id = found_pub.get("auto_id")
                if auto_id:
                    for auto_pub in user_data[chat_id].get("auto_publications", []):
                        if auto_pub["id"] == auto_id:
                            if auto_pub.get("should_pin", False) and auto_pub.get("current_pinned_id") == publication["message_id"]:
                                unpin_message(CHANNEL_ID, publication["message_id"])
                                auto_pub["current_pinned_id"] = None
                                save_data()
                            break
            
            result = edit_message(CHANNEL_ID, publication["message_id"], template)
            
            if result.get("ok"):
                logger.info(f"✅ Пост {publication['message_id']} заменён на шаблон")
            else:
                logger.error(f"❌ Ошибка замены поста: {result}")
            
            user_data[chat_id]["publications"] = [
                pub for pub in publications 
                if pub["message_id"] != publication["message_id"]
            ]
            save_data()
            
        except Exception as e:
            logger.error(f"❌ Ошибка замены поста {publication['message_id']}: {e}")
    
    thread = threading.Thread(target=replace_post, daemon=False)
    thread.start()
    logger.info(f"⏱️ Запланирована замена поста {publication['message_id']}")

# ========== ФУНКЦИЯ ПИНГА ==========
def ping_bot():
    """Функция для пинга бота (не отправляет сообщения)"""
    def ping_loop():
        while True:
            try:
                url = f"{BASE_URL}/getMe"
                response = requests.get(url, timeout=10)
                if response.status_code == 200:
                    logger.info(f"🔄 Пинг бота выполнен в {datetime.now()}")
            except Exception as e:
                logger.error(f"❌ Ошибка при пинге бота: {e}")
            time.sleep(300)
    
    ping_thread = threading.Thread(target=ping_loop, daemon=True)
    ping_thread.start()
    logger.info("🔄 Запущен автоматический пинг бота (каждые 5 минут)")

# ========== ВЕБХУК ==========
@app.route("/", methods=["GET", "HEAD", "POST"])
def webhook():
    if request.method == "HEAD":
        return "", 200
    
    if request.method == "GET":
        return "Bot is running!"
    
    try:
        if request.headers.get('Content-Type') != 'application/json':
            return jsonify({"status": "ok"}), 200
        
        update = request.get_json()
        if not update:
            return jsonify({"status": "ok"}), 200
        
        if "message" in update:
            message = update["message"]
            chat_id = message["chat"]["id"]
            
            if "text" in message:
                text = message["text"]
                if text.startswith("/start"):
                    handle_start(chat_id)
                else:
                    handle_text_message(chat_id, text)
            
            elif "photo" in message:
                photo = message["photo"]
                caption = message.get("caption", "")
                handle_photo_message(chat_id, photo, caption)
        
        elif "callback_query" in update:
            callback = update["callback_query"]
            chat_id = callback["message"]["chat"]["id"]
            data = callback["data"]
            
            url = f"{BASE_URL}/answerCallbackQuery"
            requests.post(url, json={"callback_query_id": callback["id"]})
            
            delete_message(chat_id, callback["message"]["message_id"])
            
            if data == "publish":
                handle_publish_callback(chat_id)
            elif data == "auto_publish":
                handle_auto_publish_callback(chat_id)
            elif data == "create_auto":
                handle_create_auto_callback(chat_id)
            elif data == "list_auto":
                handle_list_auto_callback(chat_id)
            elif data == "add_admin":
                handle_add_admin_callback(chat_id)
            elif data == "back_to_menu":
                handle_back_to_menu(chat_id)
            elif data == "back_to_auto_menu":
                handle_back_to_auto_menu(chat_id)
            elif data == "pin_yes":
                handle_pin_choice(chat_id, data)
            elif data == "pin_no":
                handle_pin_choice(chat_id, data)
            elif data.startswith("delete_confirm_"):
                index = int(data.split("_")[2])
                handle_delete_confirm(chat_id, index)
        
        return jsonify({"status": "ok"})
    except Exception as e:
        logger.error(f"❌ Ошибка в webhook: {e}")
        return jsonify({"status": "error", "message": str(e)}), 500

# ========== ЗАПУСК ==========
if __name__ == "__main__":
    # Загружаем сохраненные данные
    load_data()
    
    # Устанавливаем вебхук
    webhook_url = os.getenv("RENDER_EXTERNAL_URL", "http://localhost:5000")
    set_webhook_url = f"{BASE_URL}/setWebhook?url={webhook_url}"
    try:
        response = requests.get(set_webhook_url)
        if response.status_code == 200:
            logger.info(f"✅ Вебхук установлен: {webhook_url}")
            logger.info(f"📊 Ответ: {response.json()}")
        else:
            logger.error(f"❌ Ошибка установки вебхука: {response.status_code}")
            logger.error(f"Текст ошибки: {response.text}")
    except Exception as e:
        logger.error(f"❌ Ошибка при установке вебхука: {e}")
    
    # Запускаем пинг бота
    ping_bot()
    
    logger.info(f"🚀 Бот запущен! Разрешено пользователей: {len(ALLOWED_USERS)}")
    logger.info(f"👥 ID администраторов: {ALLOWED_USERS}")
    logger.info(f"📢 Канал: {CHANNEL_ID}")
    logger.info(f"⏱ КД между публикациями: {PUBLISH_COOLDOWN_SECONDS} секунд ({PUBLISH_COOLDOWN_SECONDS//60} минут)")
    
    # Запускаем Flask приложение
    port = int(os.getenv("PORT", 5000))
    app.run(host="0.0.0.0", port=port)
