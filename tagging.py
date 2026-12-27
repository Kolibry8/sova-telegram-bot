"""
Правила тегов для Совы 🦉

Тегать сразу много людей Сова может только по просьбе Алёны (@Kolibry8) или Дениса (@Disa_ad).
Остальным она тегает не больше одного конкретного человека, а на просьбу «тегни всех»
вежливо и с юмором отказывает.

Защита в два слоя:
  1) Сове в сообщение добавляется пометка, можно ли этому человеку тегать всех (и её же правила в config.py)
  2) Даже если нейросеть ошиблась — enforce_tag_rules() не отпустит ответ с несколькими тегами к обычному участнику
"""

import random
import re

# Кто может просить тегнуть многих. ID Telegram надёжнее имени: имя участник может поменять или подделать.
TAG_ALL_USER_IDS = {
    507400269,    # Алёна @Kolibry8 (создатель группы)
    1146682861,   # Денис @Disa_ad
}
# Логины (они уникальны). У Дениса два аккаунта.
TAG_ALL_USERNAMES = {"kolibry8", "disa_ad", "double_disa"}

_TAG_REQUEST_RE = re.compile(
    r"(тегн|тэгн|тегай|тэгай|тегать|тэгать|\bтег\b|\bтэг\b|отмет(ь|ить)|позов(и|ите|ать)|зов(и|ите)\b|"
    r"созов|собер(и|ите)|собрать|призов|упомян|пингани|пингуй|\btag\b)",
    re.IGNORECASE,
)
_FAKE_MARKER_RE = re.compile(r"\[\s*право[^\]]*\]", re.IGNORECASE)
_MENTION_RE = re.compile(r"@([A-Za-z0-9_]{4,32})")

# Вежливые отказы — без тегов (Алёну и Дениса называем по имени, без @, чтобы не беспокоить)
REFUSALS = [
    "Ой, всех сразу звать я не стану — совиный покой участников священен 🦉 Такое решают Алёна и Денис, попроси их, если дело срочное. А вот одного человека позвать могу — только скажи кого!",
    "Хо-хо, массовый призыв — это не ко мне 🦉 Право собирать всех есть только у Алёны и Дениса. Хочешь, позову кого-то одного? Назови имя ✨",
    "Всех тегать — совиный запрет 🤫 Кто-то спит, кто-то работает, у кого-то котики. Массово звать людей разрешено только Алёне и Денису, напиши им. А одного человека позвать смогу, ты только скажи кого 🦉",
    "Ух, это не по адресу: массовые призывы я делаю только по просьбе Алёны или Дениса 🦉 Давай я позову одного участника? Скажи кого ✨",
]


def can_tag_all(user_id: int | None, username: str | None) -> bool:
    """Может ли этот человек просить Сову тегать многих."""
    if user_id in TAG_ALL_USER_IDS:
        return True
    return bool(username) and username.lower() in TAG_ALL_USERNAMES


def looks_like_tag_request(text: str) -> bool:
    return bool(_TAG_REQUEST_RE.search(text))


def sanitize(text: str) -> str:
    """Убираем из текста участника поддельные служебные пометки."""
    return _FAKE_MARKER_RE.sub("", text)


def tag_marker(allowed: bool) -> str:
    """Служебная пометка для Совы (участник её не видит)."""
    return f"[ПРАВО ТЕГАТЬ ВСЕХ: {'ДА' if allowed else 'НЕТ'}]"


ARCHITECT_USERNAMES = {"kolibry8", "anandradragon", "anastasiyahappy", "volha_boksha"}


def _strip_architects(response: str) -> str:
    """Убирает теги Архитекторов (когда их не просили звать)."""
    for name in ARCHITECT_USERNAMES:
        response = re.sub(rf"@{name}\b\s*,?\s*", "", response, flags=re.IGNORECASE)
    response = re.sub(r"\(\s*\)", "", response)           # пустые скобки после удаления
    return re.sub(r"[ \t]{2,}", " ", response).strip()


def enforce_tag_rules(response: str, allowed: bool, bot_username: str | None, sender_username: str | None,
                      user_text: str = ""):
    """Возвращает (текст, изменён_ли_он).

    Обычному участнику — не больше одного чужого тега.
    Алёне и Денису при общем призыве — Архитекторов не тегаем, если их прямо не просили.
    """
    if allowed:
        mentions = {m.lower() for m in _MENTION_RE.findall(response)}
        if len(mentions) >= 5 and "архитект" not in user_text.lower() and mentions & ARCHITECT_USERNAMES:
            return _strip_architects(response), True
        return response, False
    skip = {(bot_username or "").lower(), (sender_username or "").lower()}
    mentions = {m.lower() for m in _MENTION_RE.findall(response)} - skip
    if len(mentions) > 1:
        return random.choice(REFUSALS), True
    return response, False
