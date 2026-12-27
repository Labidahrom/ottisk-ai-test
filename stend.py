"""Стенд: чат с нейросетью, которая отвечает по базе знаний типографии.

Запуск:  python stend.py  и открыть http://127.0.0.1:8010
Нужен Python 3.9 или новее, дополнительных библиотек нет. Ключ хранится в .env и в браузер не передается.
"""
import json
import os
import pathlib
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PAPKA = pathlib.Path(__file__).resolve().parent
PORT = int(os.environ.get("PORT", "8010"))

# ---------- Настройки и база знаний ----------


def nastroyki():
    """Читает .env и переменные среды (они главнее). Возвращает ключ, адрес API, модель и предел длины ответа."""
    znacheniya = {}
    fayl = PAPKA / ".env"
    if fayl.exists():
        # utf-8-sig: Блокнот в Windows может добавить в начало файла невидимую метку
        for stroka in fayl.read_text("utf-8-sig").splitlines():
            if "=" in stroka and not stroka.lstrip().startswith("#"):
                imya, znachenie = stroka.split("=", 1)
                znacheniya[imya.strip()] = znachenie.strip().strip('"')

    def vzyat(imya, zapas=""):
        """Значение настройки или запасное, если она не задана."""
        return os.environ.get(imya) or znacheniya.get(imya) or zapas

    return {
        "klyuch": vzyat("API_KEY"),
        "adres": vzyat("API_URL", "https://openrouter.ai/api/v1/chat/completions"),
        "model": vzyat("MODEL", "deepseek/deepseek-v4.1-flash"),
        # Размышления модели тоже входят в этот предел: при 60000 GLM на промптах 4 и 5 не успевала написать ответ
        "max_tokenov": int(vzyat("MAX_TOKENS", "120000")),
    }


def dokumenty():
    """Возвращает документы из папки baza по порядку: [{'zagolovok', 'tekst'}]."""
    spisok = []
    for fayl in sorted((PAPKA / "baza").glob("*.md")):
        zagolovok, _, tekst = fayl.read_text("utf-8").partition("\n")
        spisok.append({"zagolovok": zagolovok.lstrip("# ").strip(), "tekst": tekst.strip()})
    return spisok


def sistemnoe_soobshchenie():
    """Склеивает инструкцию и все документы. Модель получает это перед перепиской при каждом запросе."""
    chasti = [(PAPKA / "instrukciya.md").read_text("utf-8").strip()]
    chasti += [f"{d['zagolovok']}\n\n{d['tekst']}" for d in dokumenty()]
    return "\n\n".join(chasti)


# ---------- Запрос к модели ----------


def sprosit(istoriya, model):
    """Отправляет модели базу и переписку.

    istoriya: [{'role': 'user' или 'assistant', 'content': текст}].
    Возвращает {'tekst', 'tokeny', 'stoimost', 'oborvan'}. При сбое поднимает RuntimeError с понятным текстом.
    """
    n = nastroyki()
    if not n["klyuch"]:
        raise RuntimeError("Нет ключа. Скопируйте .env.example в .env и впишите API_KEY.")
    telo = {
        "model": model or n["model"],
        "messages": [{"role": "system", "content": sistemnoe_soobshchenie()}] + istoriya,
        "max_tokens": n["max_tokenov"],
    }
    if "openrouter.ai" in n["adres"]:
        telo["usage"] = {"include": True}  # OpenRouter вернет стоимость; другие сервисы могут не знать это поле
    zapros = urllib.request.Request(
        n["adres"],
        json.dumps(telo).encode("utf-8"),
        {"Authorization": "Bearer " + n["klyuch"], "Content-Type": "application/json"},
    )
    try:
        # 15 минут: модели с размышлениями могут долго считать сложный заказ
        with urllib.request.urlopen(zapros, timeout=900) as otvet:
            dannye = json.load(otvet)
        vybor = dannye["choices"][0]
        tekst = vybor["message"].get("content") or ""
    except urllib.error.HTTPError as oshibka:
        raise RuntimeError(f"Сервис ответил ошибкой {oshibka.code}: {oshibka.read().decode('utf-8', 'replace')[:300]}")
    except (OSError, ValueError, KeyError, IndexError, TypeError) as oshibka:
        raise RuntimeError(f"Не удалось получить ответ модели: {oshibka}")
    rashod = dannye.get("usage") or {}
    return {"tekst": tekst, "tokeny": rashod.get("total_tokens"), "stoimost": rashod.get("cost"),
            "oborvan": vybor.get("finish_reason") == "length"}


# ---------- Страница ----------


class Stend(BaseHTTPRequestHandler):
    """Отдает страницу и документы, пересылает переписку модели."""

    def otdat(self, kod, telo, tip="application/json; charset=utf-8"):
        """Отправляет браузеру ответ: байты как есть, остальное в JSON."""
        if not isinstance(telo, bytes):
            telo = json.dumps(telo, ensure_ascii=False).encode("utf-8")
        self.send_response(kod)
        self.send_header("Content-Type", tip)
        self.send_header("Content-Length", str(len(telo)))
        self.end_headers()
        self.wfile.write(telo)

    def do_GET(self):
        """Страница и данные для нее."""
        if self.path == "/":
            self.otdat(200, (PAPKA / "index.html").read_bytes(), "text/html; charset=utf-8")
        elif self.path == "/api/dannye":
            n = nastroyki()
            self.otdat(200, {"dokumenty": dokumenty(), "model": n["model"], "est_klyuch": bool(n["klyuch"])})
        else:
            self.otdat(404, {"oshibka": "Нет такой страницы"})

    def do_POST(self):
        """Принимает переписку, возвращает ответ модели."""
        # Только JSON: чужой сайт, открытый в том же браузере, такой запрос без разрешения отправить не сможет
        if self.path != "/api/otvet" or not self.headers.get("Content-Type", "").startswith("application/json"):
            return self.otdat(404, {"oshibka": "Нет такого запроса"})
        try:
            zapros = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
            self.otdat(200, sprosit(zapros["istoriya"], zapros.get("model")))
        except RuntimeError as oshibka:
            self.otdat(502, {"oshibka": str(oshibka)})
        except (ValueError, KeyError, TypeError):
            self.otdat(400, {"oshibka": "Неверный запрос"})

    def log_message(self, *_):
        """Не засоряет окно строкой на каждый запрос."""


if __name__ == "__main__":
    print(f"Стенд открыт: http://127.0.0.1:{PORT}  Остановить: Ctrl+C", flush=True)
    # 127.0.0.1: стенд виден только на этом компьютере, чужие не потратят ваш ключ
    ThreadingHTTPServer(("127.0.0.1", PORT), Stend).serve_forever()
