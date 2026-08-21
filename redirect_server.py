import os
import subprocess
import sys

# Автоустановка Flask при отсутствии (обход проблем с pip)
try:
    from flask import Flask, redirect
except ImportError:
    subprocess.check_call([sys.executable, "-m", "pip", "install", "--quiet", "Flask", "Werkzeug"])
    from flask import Flask, redirect

import sqlite3

# Путь к основной БД 
DB_PATH = "/data"

# Юзернейм бота-каталога, к которому будешь редиректить
BOT_USERNAME = ""

# Публичная ссылка группы (общий чат, если нет персональной ссылки партнёра)
GROUP_PUBLIC_LINK = "https://t.me/"


def get_partner_by_slug(slug: str):
    """
    Ищет партнера в БД по slug (username / tag / short_code).
    Возвращает row с short_code, chat_invite_link и др. или None.
    """
    slug_norm = slug.strip().lower()
    if not slug_norm:
        return None

    if not os.path.exists(DB_PATH):
        return None

    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        row = conn.execute(
            """
            SELECT short_code, username, tag, chat_invite_link
            FROM partners
            WHERE LOWER(COALESCE(username, '')) = ?
               OR LOWER(COALESCE(tag, '')) = ?
               OR LOWER(COALESCE(short_code, '')) = ?
            """,
            (slug_norm, slug_norm, slug_norm),
        ).fetchone()
        return row
    finally:
        conn.close()


def get_partner_short_code(slug: str):
    """Возвращает short_code партнера по slug или None."""
    row = get_partner_by_slug(slug)
    if not row:
        return None
    return row["short_code"] or row["tag"]


app = Flask(__name__)


@app.route("/")
def index():
    """
    Корень домена: перенаправляем на главную бота-каталога.
    """
    return redirect(f"https://t.me/{BOT_USERNAME}", code=302)


@app.route("/chat/<slug>")
def redirect_chat(slug: str):
    """
    /chat/<slug>: редирект на сохранённую ссылку вступления в чат партнёра.
    Если ссылки нет — на главную бота-каталога.
    """
    row = get_partner_by_slug(slug)
    if row and row["chat_invite_link"]:
        # Персональная ссылка-приглашение в группу, созданная ботом
        target = row["chat_invite_link"]
    else:
        # Фолбэк — общая ссылка на группу
        target = GROUP_PUBLIC_LINK
    return redirect(target, code=302)


@app.route("/<slug>")
def redirect_slug(slug: str):
    """
    /<slug>:
    - Ищем партнера по username/tag/short_code.
    - Если нашли — редирект на t.me/BOT_USERNAME?start=<short_code>.
    - Если нет — редирект на главную бота-каталога.
    """
    short_code = get_partner_short_code(slug)
    if short_code:
        target = f"https://t.me/{BOT_USERNAME}?start={short_code}"
    else:
        target = f"https://t.me/{BOT_USERNAME}"
    return redirect(target, code=302)


if __name__ == "__main__":
    
    port = int(os.environ.get("PORT", "8000"))
    app.run(host="0.0.0.0", port=port)

