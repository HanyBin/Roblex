# RobloxPriceWatch — Заметки канала

## Канал
- **Название:** @RobloxPriceWatch
- **Платформа:** YouTube Shorts
- **Тема:** Roblox trading — limiteds, цены, драма, смешные моменты

---

## Пайплайн
- **Главный файл:** `roblox_pipeline.py`
- **Конфиг:** `config.json` (ElevenLabs API, YouTube API, пути)
- **Формула сценариев:** `script_formula.md`
- **История использованных тем:** `scripts_history.md`

### Форматы видео:
1. **Top Mover** — айтем вырос/упал в цене
2. **Then vs Now** — цена тогда и сейчас
3. **Millionaire** — богатый игрок и его коллекция
4. **Steal or Deal** — стоит ли покупать
5. **Missed Fortune** — золотая схема
6. **Roblox Drama** — скандалы
7. **Funny Moment** — смешные клипы с текстом поверх

---

## Технические улучшения (сделано)

### Funny Moment видео:
- Шрифт: добавлен **Anton** (Google Fonts, скачивается автоматически в `assets/roblox/fonts/`)
- Музыка громче: `volume=0.55` (было 0.30) в funny видео; `-12 dB` (было -18 dB) в основных
- **Blurred background:** горизонтальный клип + размытый фон на весь 1080×1920
  - `gblur=sigma=30` для фона, основной клип по центру
- ~~Интро-карточка~~ — **убрана**, убивала досмотры
- yt-dlp формат: `18/22/best[ext=mp4]/best` (совместим с `--download-sections`)
- Таймаут скачивания: 90 секунд

### Общие:
- Язык видео: **английский**
- Длина скрипта: 70–80 слов
- Watermark: `@RobloxPriceWatch` (top-right)

---

## Опубликованные видео

| Дата | Название | Просмотры | Формат |
|------|----------|-----------|--------|
| 10 июн 2026 | When your 1 Robux item is worth more than your friend's entire inventory | 92 | Funny Moment | 100% |
| 10 июн 2026 | SonOfSevenless owns the rarest items in Roblox | 904 | Millionaire | 85.7% |
| 10 июн 2026 | Defaultio built Lumber Tycoon 2. Then turned it into 60,000,000 R$ | 430 | Millionaire | 100% |
| 11 июн 2026 | This 12 Robux April Fools hat is now worth 1,300,000 R$ (Dark Assassin) | 772 | Then vs Now | 100% |
| 12 июн 2026 | Roblox players who deleted their 2013 hats are NOT okay right now | 1,333 | Funny Moment | 81.8% |

---

## Использованные темы (не повторять)

### Millionaire игроки:
Simoon68, Linkmon99, Merely, Stickmasterluke, chillthrill709, Shedletsky, asimo3089, loleris, SonOfSevenless

### Then vs Now айтемы:
Domino Crown, Peach Thug Shades, Clockwork's Shades, Dominus Empyreus, Sparkle Time Fedora, Valkyrie Helm, Dark Assassin

### Top Mover айтемы:
Redspybot, New Years Crown 2012, Hooded Firelord, Neon Green Crazy Crown, Wings of Liberty, Bharama Guardian, Crimson Thug Shades, Bling Boy's Raiment, Bluesteel Bling $$ Necklace, Crazy Glasses, CW Ultimate: Emerald Entropy

### Roblox Drama темы:
- Украинские хакеры — 610,000 аккаунтов

### Funny Moment captions:
- "When your 1 Robux item is worth more than your friend's entire inventory"

---

## Шаблон описания для видео

```
[описание 1-2 предложения]

Follow for daily Roblox trading updates 📈
@RobloxPriceWatch

#roblox #robloxtrading #robux #robloxlimiteds #robloxfunny #fyp #shorts
```

---

## Статистика и проблемы

### Текущая ситуация (11 день канала, июнь 2026):
- Первые 8 дней: 700-1к просмотров в среднем
- Последние 3 дня: резкое падение
- Средний досмотр: **30%** (норма для роста — 70%+)
- Причина: клипы неинтересные, зрители уходят на 7-8 секунде

### Решения:
- Снизить количество до **1 видео в день** (было 2-3)
- Фокус на **Millionaire формат** — лучший результат (904 просмотра, 85.7% досмотр)
- Funny Moment: искать только **Shorts** (`#shorts` в запросе)
- Funny Moment: длина клипа `12-18 сек` (было 20-35)
- Funny Moment: `start_sec` из диапазона `5-45` (было 10-120)

---

## Заметки по алгоритму
- **1 видео в день** — качество важнее количества
- Первые 48 часов самые важные — досмотры решают
- Хук должен быть в **первую секунду**
- Then vs Now и Top Mover держат лучше — зритель хочет узнать цифру в конце
