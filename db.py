import sqlite3
import json
import os
from pathlib import Path
from typing import Optional, Dict, Any, List, Tuple

from config import ADMIN_ID

# БД в /data; локально — в папке скрипта (один путь для main и admin)
if os.path.exists("/data"):
    DB_NAME = "/data"
else:
    DB_NAME = str(Path(__file__).resolve().parent / "shop.db")

try:
    ADMIN_ID_INT = int(ADMIN_ID)
except Exception:
    ADMIN_ID_INT = 0


def get_db():
    conn = sqlite3.connect(DB_NAME)
    conn.row_factory = sqlite3.Row  # Позволяет обращаться к полям по имени
    return conn


def init_db():
    conn = get_db()
    c = conn.cursor()

    # Таблица товаров
    c.execute("""
        CREATE TABLE IF NOT EXISTS products (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT,
            brand TEXT,
            category TEXT,
            description TEXT,
            volume TEXT,
            price REAL,
            photo TEXT,
            photo2 TEXT,
            notes_json TEXT, -- Храним ноты как JSON строку
            details_json TEXT -- Остальные поля (inci, composition и т.д.)
        )
    """)

    # Таблица пользователей (клиентов)
    c.execute("""
        CREATE TABLE IF NOT EXISTS users (
            tg_id INTEGER PRIMARY KEY,
            username TEXT,
            join_date TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            referrer_tag TEXT -- метка партнера (short_code)
        )
    """)

    # На случай старых БД без referrer_tag
    try:
        c.execute("ALTER TABLE users ADD COLUMN referrer_tag TEXT")
    except sqlite3.OperationalError:
        pass

    # Таблица партнеров
    c.execute("""
        CREATE TABLE IF NOT EXISTS partners (
            tg_id INTEGER PRIMARY KEY,
            username TEXT,
            tag TEXT UNIQUE,
            short_code TEXT UNIQUE
        )
    """)

    # На случай уже существующей таблицы partners без short_code
    try:
        c.execute("ALTER TABLE partners ADD COLUMN short_code TEXT UNIQUE")
    except sqlite3.OperationalError:
        pass

    # Таблица отложенных приглашений партнеров
    c.execute("""
        CREATE TABLE IF NOT EXISTS pending_partners (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            payload TEXT UNIQUE,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

    # Таблица избранного
    c.execute("""
        CREATE TABLE IF NOT EXISTS favorites (
            user_id INTEGER,
            product_id INTEGER,
            PRIMARY KEY (user_id, product_id)
        )
    """)

    # Таблица событий (статистика: start, order_click)
    c.execute("""
        CREATE TABLE IF NOT EXISTS events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            event_type TEXT, -- 'start', 'order_click'
            timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

    conn.commit()
    conn.close()


# --- ФУНКЦИИ ДЛЯ ПАРТНЕРСКОЙ ПРОГРАММЫ ---

def _resolve_partner_by_tag(conn: sqlite3.Connection, tag: Optional[str]) -> Optional[sqlite3.Row]:
    """
    Ищет партнера по short_code или старому текстовому тегу.
    """
    if not tag:
        return None
    cur = conn.execute(
        "SELECT * FROM partners WHERE short_code = ? OR tag = ?",
        (tag, tag)
    )
    return cur.fetchone()


def register_client(tg_id: int, username: Optional[str], tag: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """
    Регистрирует клиента в каталоге.

    Ограничения:
    - НЕ регистрирует админа и партнеров как клиентов.
    - "First Click": referrer_tag клиента никогда не меняется, если он уже есть в БД.

    Возвращает:
        {
            "is_new": bool,              # Новый клиент или нет
            "user": dict,                # Данные пользователя из таблицы users
            "partner_tg_id": Optional[int]  # tg_id партнера, если он найден по тегу/short_code
        }
        или None, если регистрация не произведена (админ/партнер).
    """
    conn = get_db()

    try:
        # Админа не регистрируем как клиента
        if tg_id == ADMIN_ID_INT and ADMIN_ID_INT:
            return None

        # Партнеров тоже не регистрируем как клиентов
        partner_row = conn.execute(
            "SELECT tg_id FROM partners WHERE tg_id = ?",
            (tg_id,)
        ).fetchone()
        if partner_row is not None:
            return None

        # Аккуратный username для статистики
        safe_username = username if username else f"ID_{tg_id}"

        # Проверяем, есть ли уже клиент
        existing = conn.execute(
            "SELECT tg_id, username, referrer_tag, join_date FROM users WHERE tg_id = ?",
            (tg_id,)
        ).fetchone()

        partner_for_ref: Optional[sqlite3.Row] = _resolve_partner_by_tag(conn, tag)
        partner_tg_id: Optional[int] = partner_for_ref["tg_id"] if partner_for_ref and "tg_id" in partner_for_ref.keys() else None

        if existing:
            # First Click: referrer_tag НЕ меняем никогда
            if existing["username"] != safe_username:
                conn.execute(
                    "UPDATE users SET username = ? WHERE tg_id = ?",
                    (safe_username, tg_id)
                )
                conn.commit()

            return {
                "is_new": False,
                "user": dict(existing),
                "partner_tg_id": None,  # Привязка уже была ранее
            }

        # Новый клиент
        referrer_to_save: Optional[str] = None
        if partner_for_ref is not None:
            # Пишем short_code партнера, если он есть
            referrer_to_save = partner_for_ref["short_code"] or tag

        conn.execute(
            "INSERT INTO users (tg_id, username, referrer_tag) VALUES (?, ?, ?)",
            (tg_id, safe_username, referrer_to_save)
        )
        conn.commit()

        created = conn.execute(
            "SELECT tg_id, username, referrer_tag, join_date FROM users WHERE tg_id = ?",
            (tg_id,)
        ).fetchone()

        return {
            "is_new": True,
            "user": dict(created),
            "partner_tg_id": partner_tg_id,
        }
    finally:
        conn.close()


def get_admin_report() -> List[sqlite3.Row]:
    """
    Возвращает общую статистику для админа:
    - username партнера
    - количество клиентов
    - перечисление usernames клиентов
    """
    conn = get_db()
    try:
        report = conn.execute("""
            SELECT 
                COALESCE(p.username, u.referrer_tag) AS partner_name,
                COUNT(u.tg_id) AS client_count,
                GROUP_CONCAT(u.username) AS clients
            FROM users u
            LEFT JOIN partners p ON u.referrer_tag = p.short_code
            WHERE u.referrer_tag IS NOT NULL
            GROUP BY u.referrer_tag
        """).fetchall()
        return report
    finally:
        conn.close()


def get_partner_stats(ref_tag: str) -> Tuple[int, List[str]]:
    """
    Возвращает количество клиентов и список их usernames
    для конкретного партнера по его referrer_tag (short_code).
    """
    conn = get_db()
    try:
        rows = conn.execute(
            "SELECT username FROM users WHERE referrer_tag = ?",
            (ref_tag,)
        ).fetchall()
        usernames = [r["username"] for r in rows]
        return len(usernames), usernames
    finally:
        conn.close()


# --- ФУНКЦИИ КАТАЛОГА (ТОВАРЫ, ИЗБРАННОЕ, СОБЫТИЯ) ---

def get_all_products():
    """Загружает все товары из базы и парсит JSON поля"""
    conn = get_db()
    products = conn.execute("SELECT * FROM products").fetchall()
    conn.close()
    result = []
    for p in products:
        d = dict(p)
        if d['notes_json']: 
            try: d['notes'] = json.loads(d['notes_json'])
            except: d['notes'] = []
        if d['details_json']: 
            try: d.update(json.loads(d['details_json']))
            except: pass
        result.append(d)
    return result


def add_event(user_id, event_type):
    """Логирует действия пользователя (start, order_click)"""
    conn = get_db()
    conn.execute("INSERT INTO events (user_id, event_type) VALUES (?, ?)", (user_id, event_type))
    conn.commit()
    conn.close()


def toggle_favorite(user_id, product_id):
    """Добавляет или удаляет товар из избранного"""
    conn = get_db()
    exists = conn.execute("SELECT 1 FROM favorites WHERE user_id = ? AND product_id = ?",
                          (user_id, product_id)).fetchone()
    if exists:
        conn.execute("DELETE FROM favorites WHERE user_id = ? AND product_id = ?", (user_id, product_id))
        res = False
    else:
        conn.execute("INSERT INTO favorites (user_id, product_id) VALUES (?, ?)", (user_id, product_id))
        res = True
    conn.commit()
    conn.close()
    return res


def get_user_favorites(user_id):
    """Возвращает список ID товаров в избранном у пользователя"""
    conn = get_db()
    favorites = conn.execute("SELECT product_id FROM favorites WHERE user_id = ?", (user_id,)).fetchall()
    conn.close()
    return {row[0] for row in favorites}


def is_favorite(user_id, product_id):
    """Проверяет, находится ли товар в избранном у пользователя"""
    conn = get_db()
    exists = conn.execute("SELECT 1 FROM favorites WHERE user_id = ? AND product_id = ?",
                          (user_id, product_id)).fetchone()
    conn.close()
    return exists is not None


def get_user_stats(user_id):
    """Возвращает сводную статистику действий пользователя"""
    conn = get_db()
    fav_count = conn.execute("SELECT COUNT(*) FROM favorites WHERE user_id = ?", (user_id,)).fetchone()[0]
    
    order_clicks = conn.execute(
        "SELECT COUNT(*) FROM events WHERE user_id = ? AND event_type = 'order_click'", 
        (user_id,)
    ).fetchone()[0]
    
    start_count = conn.execute(
        "SELECT COUNT(*) FROM events WHERE user_id = ? AND event_type = 'start'", 
        (user_id,)
    ).fetchone()[0]
    
    conn.close()
    return {"favorites": fav_count, "orders": order_clicks, "starts": start_count}


if __name__ == "__main__":
    init_db()
    print("База данных инициализирована.")