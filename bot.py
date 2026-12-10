"""Телеграм-бот: слежение за ценами акций Мосбиржи.

Запуск:
    export BOT_TOKEN="123456:ABC..."   (или положить в .env)
    python bot.py
"""
from __future__ import annotations

import asyncio
from typing import Optional
import logging
import gzip
import json
import os
import time
from datetime import datetime, timedelta, timezone
import re
import sys

import aiohttp
from aiohttp import ClientTimeout
from aiogram import Bot, Dispatcher, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import Command, CommandStart
from aiogram.types import (BotCommand, BotCommandScopeAllPrivateChats,
                           BotCommandScopeDefault, BufferedInputFile,
                           CallbackQuery, InputMediaPhoto, KeyboardButton, Message,
                           ReplyKeyboardMarkup, InlineKeyboardMarkup, InlineKeyboardButton, WebAppInfo)

import charts
import bounce as bnc
import cleaner
import screener as scrmod
from market_idea_scan import MARKET_MAX_DAILY_ALERTS, MARKET_MIN_CONFIDENCE, MARKET_SCAN_INTERVAL
import clusters as clu
import cscalp
import events as evmod
import market
import moex
import edge_research
import ssl_diagnostics
import performance as perf
import tape
import tinkoff
from flow import FlowMonitor
from ml_lab import analyze_file
from journal import Journal
from ideas import (COMMISSION_PCT_PER_SIDE, MAX_IDEAS_PER_DAY, IdeaJournal,
                   SETUP_NAMES, card, position_size, outcome_metrics)
from news import NewsMonitor, NEWS_CHANNEL
from keyboards import (book_kb, chart_kb, cluster_kb, report_kb, tape_kb, screener_kb,
                       scr_pick_kb, idea_kb)
from config import (BOT_TOKEN, CHECK_INTERVAL_SEC, DATA_FILE,
                    DEFAULT_REPORT_MIN, DEFAULT_THRESHOLD_PCT)
from formatting import cur_symbol, esc, fmt_pct, fmt_price
from monitor import Monitor
from store import Store

log = logging.getLogger(__name__)

BUILD_VERSION = "4.6.0-managed-exits-2026-11-20"

router = Router(name="stockbot")

# ------------------------------------------------------------ приватность
# Бот личный: отвечает только Telegram-ID из OWNER_ID (через запятую можно
# несколько). Если переменная не задана — бот открыт для всех (как раньше).
_ALLOWED = {int(x) for x in os.getenv("OWNER_ID", "").replace(";", ",").split(",")
            if x.strip().lstrip("-").isdigit()}
_denied_logged: set[int] = set()


@router.message.outer_middleware()
@router.callback_query.outer_middleware()
async def _private_guard(handler, event, data):
    if not _ALLOWED:
        return await handler(event, data)
    user = getattr(event, "from_user", None)
    if user and user.id in _ALLOWED:
        return await handler(event, data)
    uid = user.id if user else 0
    if uid not in _denied_logged:
        _denied_logged.add(uid)
        log.warning("доступ запрещён: id=%s @%s", uid, getattr(user, "username", None))
    try:
        if isinstance(event, CallbackQuery):
            await event.answer("Бот приватный.", show_alert=True)
        else:
            await event.answer("🔒 Это личный бот, доступ закрыт.")
    except Exception:
        pass
    return None

TICKER_RE = re.compile(r"^[A-Z][A-Z0-9]{0,9}$")

HELP = (
    f"📈 Я слежу за акциями Мосбиржи и присылаю изменения цен.\n"
    f"<i>Сборка {BUILD_VERSION}</i>\n\n"
    "<b>Команды</b>\n"
    "/watch TICKER [TICKER …] — добавить акции, напр. /watch SBER GAZP\n"
    "/unwatch TICKER — убрать из списка\n"
    "/screener [15m|30m|1h|4h|1d|vol] — скринер: топ-10 роста/падения; vol — всплески объёма\n"
    "/market — рынок сейчас: IMOEX, RTS, юань, доллар, Brent\n"
    "/calendar [дней] — дивиденды, заседания ЦБ, отчётности по списку; /event add|del — свои события\n"
    "/list — список с текущими ценами\n"
    "/alert N — алерт после реального сдвига на N п.п. от прошлого алерта (0.1–50)\n"
    "/quiet N — мин. пауза между повторными алертами, мин\n"
    "/report N — сводка каждые N минут, 0 — выключить\n"
    "/chart TICKER [1m|5m|15m|30m|1h|4h|1d] — свечной график\n"
    "/book TICKER — стакан, /tape TICKER — лента сделок\n"
    "/ideas [30] [SBER] — активные идеи и статистика цель/стоп/отмена\n"
    "/bounce [on|off] — бумажные входы на подтверждённый отскок от локального минимума\n"
    "/bouncestats [30] [SBER] — отдельная статистика отскоков в процентах\n"
    "/risk 1000 — риск на одну идею в рублях (для расчёта лотов)\n"
    "/performance [30] [SBER] — реальные закрытые сделки из T‑Invest\n"
    "/riskboard — позиции, дневной P/L и контроль лимитов\n"
    "/limits — лимиты потери, позиций и концентрации\n"
    "/why [SBER] — почему есть идея или чего не хватает\n"
    "/plan [SBER] — план входа только по активной идее\n"
    "/dayresult — итог дня: сделки, позиции и идеи\n"
    "/paperstats [30] [SBER] — виртуальные сделки, где нажато «Взял»\n"
    "/diag — версия и состояние источников данных\n"
    "/edge 180 — независимый аудит торговых идей и издержек\n"
    "/sslcheck — проверка TLS-цепочки Мосбиржи (только владелец)\n"
    "/flow on|off — торговые идеи; /flow raw on — диагностические события ленты\n"
    "/stats [7] [TICKER] — точность сигналов за N дней\n"
    "/backtest TICKER — прогнать детекторы по ленте за час\n"
    "/news — статус парсера новостей и последние релевантные\n"
    "/quiethours 23 9 — тихие часы (МСК), off — выключить\n"
    "/clusters SBER [5m|15m|30m|1h|4h|1d] — кластеры: объём по ценам и времени, перевес покупок/продаж\n"
    "/clear — удалить сообщения бота в этом чате сейчас; /autoclear 3|off — ежедневная очистка в N часов МСК\n"
    "/cscalp SBER — открыть бумагу в CScalp на вашем ПК (нужен мостик, см. README)\n"
    "\n"
    "Просто напиши тикер сообщением — добавлю в список.\n"
    "Цены — из официального ISS API Мосбиржи, обновление каждую минуту."
)


def _help_text(store: Store, user_id: int) -> str:
    p = store.get(user_id)
    return (
        HELP
        + f"\n\n<b>Твои настройки</b>\n"
        f"Список: {', '.join(p.watchlist) or '—'}\n"
        f"Интервал алерта: {p.threshold_pct:g} п.п. от прошлого\n"
        f"Пауза между алертами: {p.cooldown_min:g} мин\n"
        f"Сводка: "
        + (f"каждые {p.report_min:g} мин" if p.report_min > 0 else "выключена")
        + "\nСигналы ленты/стакана: "
        + ("нет T-Invest токена" if not tinkoff.enabled()
           else "включены" if p.flow_alerts else "выключены")
        + f"\nТорговые идеи: {'включены' if p.idea_alerts else 'выключены'}"
        + f" · мин. оценка {p.idea_min_conf}/100 · риск {p.risk_rub:g} ₽"
        + f"\nФокус идей: до {MAX_IDEAS_PER_DAY}/день · комиссия "
        + f"{COMMISSION_PCT_PER_SIDE:g}% на входе и выходе"
        + f"\nОтскоки от минимума: {'включены' if p.bounce_alerts else 'выключены'}"
        + f" · до {bnc.BOUNCE_DAILY_LIMIT}/день · только бумажная симуляция"
        + f"\nЛимит дня: {p.daily_loss_limit_rub:g} ₽ · "
        + f"позиций {p.max_positions or '∞'} · сектор {f'{p.max_sector_pct:g}%' if p.max_sector_pct else 'без лимита'}"
        + f"\nСырые события ленты: {'включены' if p.raw_flow_alerts else 'выключены'}"
        + "\nТихие часы: "
        + (f"{p.quiet_from:02d}:00–{p.quiet_to:02d}:00 МСК" if p.quiet_from >= 0 else "нет")
        + "\nАвтоочистка чата: "
        + (f"ежедневно в {p.clear_hour:02d}:00 МСК" if p.clear_hour >= 0 else "выключена")
    )


async def _watch(m: Message, store: Store, sess: aiohttp.ClientSession,
                 tickers: list[str]) -> str:
    uid = m.from_user.id
    prof = store.get(uid)
    lines = []
    for raw in tickers:
        t = raw.upper().strip()
        if not TICKER_RE.match(t):
            lines.append(f"❓ «{esc(raw)}» — похоже, это не тикер (латиница, до 10 символов)")
            continue
        try:
            info = await moex.get_security_info(sess, t)
        except Exception:
            log.exception("ошибка проверки тикера %s", t)
            info = None
        if info is None:
            lines.append(f"❌ <b>{esc(t)}</b> — не найден на Мосбирже")
            continue
        if t not in prof.watchlist:
            prof.watchlist.append(t)
        lines.append(f"✅ <b>{t}</b> — {esc(info.name)}")
    store.save()
    lines.append(f"\nСледим за: {', '.join(prof.watchlist) or '—'}")
    return "\n".join(lines)


async def _list(m, store: Store, sess: aiohttp.ClientSession, tk=None) -> str:
    prof = store.get(m.from_user.id)
    if not prof.watchlist:
        return "Список пуст. Добавь: /watch SBER GAZP"
    lines = [f"📋 <b>Твои акции</b> · {moex.now_msk().strftime('%d.%m %H:%M')} МСК"]
    infos = {}
    for t in prof.watchlist:
        try:
            info = await moex.get_security_info(sess, t)
        except Exception:
            info = None
        if info:
            infos[t] = info
    quotes = await moex.fetch_quotes(sess, infos, {}, tk if tinkoff.enabled() else None)
    for t in prof.watchlist:
        q = quotes.get(t)
        if q is None:
            lines.append(f"⚪ <b>{esc(t)}</b> — нет данных")
        else:
            cur = cur_symbol(q.info.currency)
            arrow = ("⬆️" if q.change_pct > 0.005
                     else "⬇️" if q.change_pct < -0.005 else "⚪")
            lines.append(
                f"{arrow} <b>{t}</b> · {fmt_price(q.price, q.info.decimals)} {cur} · "
                f"{fmt_pct(q.change_pct)}"
            )
    return "\n".join(lines)


# id единственного сообщения-графика в каждом чате: chat_id -> message_id
_chart_msg: dict[int, int] = {}


async def show_chart(bot: Bot, chat_id: int, sess: aiohttp.ClientSession,
                     store: Store, t: str, period: str,
                     current: Message | None = None, tk=None,
                     reply_to: int | None = None, flow: "FlowMonitor | None" = None) -> str | None:
    """Показать график, не плодя сообщений.

    Если `current` — уже сообщение с графиком, картинка заменяется на месте.
    Иначе предыдущее сообщение-график в чате удаляется и присылается новое.
    Возвращает текст ошибки или None.
    """
    if period not in charts.PERIODS:
        period = charts.DEFAULT_PERIOD
    info = await moex.get_security_info(sess, t)
    if info is None:
        return f"❌ <b>{esc(t)}</b> — не найден на Мосбирже"
    day_change_pct = None
    try:
        quote = (await moex.fetch_quotes(
            sess, {t: info}, {}, tk if tinkoff.enabled() else None)).get(t)
        if quote is not None:
            day_change_pct = quote.change_pct
    except Exception:
        # График остаётся доступен: charts.render восстановит дневной процент
        # от предыдущего закрытия MOEX, если точная котировка временно недоступна.
        log.exception("chart daily change %s", t)
    vol_levels = None
    if flow is not None and tinkoff.enabled():
        try:
            price = flow._last_price.get(t) or info.prev_close
            vol_levels = [(l.price, l.vol, l.buy_pct, sum(1 for x in l.tests if x.held is True))
                          for l in flow.levels(t, price, info.decimals)]
        except Exception:
            log.exception("chart levels %s", t)
    png = await charts.build_chart(sess, info, period,
                                   tk if tinkoff.enabled() else None,
                                   vol_levels=vol_levels,
                                   day_change_pct=day_change_pct,
                                   trade_ideas=(flow.chart_trades(t, 8)
                                                if flow else None))
    if png is None:
        return f"Нет данных для графика {esc(t)}."
    file = BufferedInputFile(png, f"{t}_{period}.png")
    kb = chart_kb(t, period, store.get(chat_id).watchlist)

    if current is not None and current.photo:
        try:
            await current.edit_media(InputMediaPhoto(media=file), reply_markup=kb)
            _chart_msg[chat_id] = current.message_id
            return None
        except TelegramBadRequest as e:
            if "not modified" in str(e):
                return None
            log.warning("edit_media %s: %s — шлю новое сообщение", t, e)
        except Exception:
            log.exception("edit_media %s", t)

    if reply_to is not None:
        # график в ответ на новость/сигнал: цитатой, старые не трогаем
        await bot.send_photo(chat_id, file, reply_markup=kb,
                             reply_to_message_id=reply_to)
        return None
    old = _chart_msg.get(chat_id)
    if old is not None:
        try:
            await bot.delete_message(chat_id, old)
        except Exception:
            pass  # уже удалено / старше 48 ч
    msg = await bot.send_photo(chat_id, file, reply_markup=kb)
    _chart_msg[chat_id] = msg.message_id
    return None


# ------------------------------------------------------------------ команды

@router.message(CommandStart())
async def cmd_start(m: Message, store: Store) -> None:
    store.get(m.from_user.id)
    store.save()
    await m.answer(
        f"Привет! Я слежу за ценами акций на Мосбирже 📈\n"
        f"<i>Сборка {BUILD_VERSION}</i>\n\n"
        "Добавь тикеры: /watch SBER GAZP\n"
        "Или просто напиши тикер обычным сообщением.\n\n"
        "Вся информация — /help. Кнопки внизу — частые действия, "
        "полный список команд — в кнопке «Меню» слева от поля ввода.",
        reply_markup=main_kb(store.get(m.from_user.id).watchlist),
    )


@router.message(Command("help"))
async def cmd_help(m: Message, store: Store) -> None:
    await m.answer(_help_text(store, m.from_user.id),
                   reply_markup=main_kb(store.get(m.from_user.id).watchlist))


@router.message(Command("terminal"))
async def cmd_terminal(m: Message) -> None:
    """Open read-only Telegram Mini App when an HTTPS URL is configured."""
    url = os.getenv("MINIAPP_URL", "").strip()
    if not url.startswith("https://") or not re.fullmatch(r"https://[^\s]+", url):
        await m.answer("Терминал пока не опубликован. Нужен HTTPS-адрес MINIAPP_URL.")
        return
    keyboard = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="📊 Открыть StockBot Terminal", web_app=WebAppInfo(url=url))
    ]])
    await m.answer("📊 <b>StockBot Terminal</b> · рынок, идеи и аналитика. Только чтение.",
                   reply_markup=keyboard)


@router.message(Command("version"))
async def cmd_version(m: Message) -> None:
    await m.answer(f"🧱 <b>StockBot {BUILD_VERSION}</b>\n"
                   "Решения: /ideas · /why · /plan · /riskboard · /performance")


@router.message(Command("diag"))
async def cmd_diag(m: Message, store: Store, flow: FlowMonitor,
                   scr: scrmod.Screener) -> None:
    """Короткая самодиагностика без раскрытия токенов и OWNER_ID."""
    prof = store.get(m.from_user.id)
    data_dir = os.path.dirname(DATA_FILE) or "."
    stream = flow.stream
    stream_state = ("работает" if stream.healthy() else
                    "доступен, ждёт данные" if stream.available else
                    "REST-режим")
    updated = scr.updated.strftime("%d.%m %H:%M:%S МСК") if scr.updated else "ещё нет"
    lines = [
        f"🧱 <b>StockBot {BUILD_VERSION}</b>",
        f"Команд в меню: <b>{len(BOT_COMMANDS)}</b>",
        f"Бумаги: <b>{', '.join(prof.watchlist) or 'список пуст'}</b>",
        f"T‑Invest: <b>{'подключён' if tinkoff.enabled() else 'нет токена'}</b>",
        f"Поток: <b>{stream_state}</b>",
        f"Скринер: <b>{len(scr.secs)} бумаг</b> · обновление {updated}",
        f"Расширенный поиск: проверено <b>{flow.market_scan.checked}</b> инструментов после запуска "
        f"· последние: {', '.join(flow.market_scan.last_batch) or '—'}",
        f"Хранилище: <b>{'доступно' if os.access(data_dir, os.W_OK) else 'нет записи'}</b>",
    ]
    if scr.error:
        lines.append(f"Ошибка скринера: <code>{esc(scr.error[:300])}</code>")
    if stream.last_error:
        lines.append(f"Ошибка потока: <code>{esc(stream.last_error[:300])}</code>")
    await m.answer("\n".join(lines))


@router.message(Command("sslcheck"))
async def cmd_sslcheck(m: Message) -> None:
    """Read-only certificate diagnostics, available only when OWNER_ID is set."""
    if not _ALLOWED or not m.from_user or m.from_user.id not in _ALLOWED:
        await m.answer("🔒 /sslcheck доступен только владельцу. Укажите OWNER_ID в Bothost.")
        return
    await m.answer("🔍 Проверяю публичные сертификаты iss.moex.com (до 60 секунд)…")
    try:
        ssl_context = moex._moex_ssl_context()
        report = await asyncio.wait_for(
            ssl_diagnostics.collect_ssl_diagnostics(ssl_context), timeout=55,
        )
    except (asyncio.TimeoutError, OSError, ValueError) as exc:
        report = f"⚠️ Диагностика не завершена: <code>{esc(type(exc).__name__)}</code>"
    await m.answer(report)


@router.message(Command("watch"))
async def cmd_watch(m: Message, store: Store, sess: aiohttp.ClientSession) -> None:
    args = (m.text or "").split()[1:]
    if not args:
        await m.answer("Использование: /watch SBER GAZP\nПросто напиши тикер — тоже сработает.")
        return
    await m.answer(await _watch(m, store, sess, args))


@router.message(Command("unwatch"))
async def cmd_unwatch(m: Message, store: Store) -> None:
    args = (m.text or "").split()[1:]
    if not args:
        await m.answer("Использование: /unwatch SBER")
        return
    prof = store.get(m.from_user.id)
    lines = []
    for raw in args:
        t = raw.upper().strip()
        if t in prof.watchlist:
            prof.watchlist.remove(t)
            lines.append(f"🗑 <b>{t}</b> — убран")
        else:
            lines.append(f"❓ <b>{esc(t)}</b> — не в списке")
    store.save()
    lines.append(f"\nСледим за: {', '.join(prof.watchlist) or '—'}")
    await m.answer("\n".join(lines))


@router.message(Command("list"))
async def cmd_list(m: Message, store: Store, sess: aiohttp.ClientSession,
                   tk: tinkoff.TinkoffClient) -> None:
    prof = store.get(m.from_user.id)
    await m.answer(await _list(m, store, sess, tk),
                   reply_markup=report_kb(prof.watchlist) if prof.watchlist else None)


@router.message(Command("chart"))
async def cmd_chart(m: Message, store: Store, sess: aiohttp.ClientSession,
                    tk: tinkoff.TinkoffClient, flow: FlowMonitor) -> None:
    args = (m.text or "").split()[1:]
    if not args:
        await m.answer("Использование: /chart SBER [1m|5m|15m|30m|1h|4h|1d]")
        return
    t = args[0].upper()
    period = args[1].lower() if len(args) > 1 else charts.DEFAULT_PERIOD
    if not TICKER_RE.match(t):
        await m.answer("Не похоже на тикер.")
        return
    try:
        err = await show_chart(m.bot, m.chat.id, sess, store, t, period, tk=tk, flow=flow)
    except Exception as e:
        log.exception("chart %s", t)
        err = f"⚠️ Не удалось построить график {esc(t)}:\n<code>{esc(e)}</code>"
    if err:
        await m.answer(err)


@router.message(Command("alert"))
async def cmd_alert(m: Message, store: Store) -> None:
    args = (m.text or "").split()[1:]
    if not args:
        p = store.get(m.from_user.id)
        await m.answer(
            f"Сейчас интервал: {p.threshold_pct:g} п.п.\n"
            "Установить: /alert 0.5 — следующий алерт только после сдвига на 0.5 п.п. от прошлого."
        )
        return
    try:
        v = float(args[0].replace(",", "."))
    except ValueError:
        await m.answer("Нужно число, например: /alert 5 или /alert 2.5")
        return
    if not (0.1 <= v <= 50):
        await m.answer("Допустимый диапазон: 0.1–50.")
        return
    p = store.get(m.from_user.id)
    p.threshold_pct = v
    store.save()
    await m.answer(f"🔔 Реальный интервал алерта: {v:g} п.п. от прошлого сообщения.")


@router.message(Command("quiet"))
async def cmd_quiet(m: Message, store: Store) -> None:
    args = (m.text or "").split()[1:]
    if not args:
        p = store.get(m.from_user.id)
        await m.answer(f"Сейчас пауза между повторными алертами: {p.cooldown_min:g} мин.\nУстановить: /quiet 30")
        return
    try:
        v = float(args[0].replace(",", "."))
    except ValueError:
        await m.answer("Нужно число минут, например: /quiet 30")
        return
    if not (5 <= v <= 1440):
        await m.answer("Допустимый диапазон: 5–1440 минут.")
        return
    p = store.get(m.from_user.id)
    p.cooldown_min = v
    store.save()
    await m.answer(f"⏸ Пауза между повторными алертами: {v:g} мин.")


@router.message(Command("report"))
async def cmd_report(m: Message, store: Store) -> None:
    args = (m.text or "").split()[1:]
    if not args:
        p = store.get(m.from_user.id)
        state = f"каждые {p.report_min:g} мин" if p.report_min > 0 else "выключена"
        await m.answer(f"Сейчас сводка: {state}.\nУстановить: /report 60 (или /report 0 — выключить)")
        return
    try:
        v = float(args[0].replace(",", "."))
    except ValueError:
        await m.answer("Нужно число минут, например: /report 60")
        return
    if not (0 <= v <= 1440):
        await m.answer("Допустимый диапазон: 0–1440 минут (0 — выключить).")
        return
    p = store.get(m.from_user.id)
    p.report_min = v
    store.save()
    await m.answer(
        f"📊 Сводка: {'выключена' if v == 0 else f'каждые {v:g} мин'}."
    )


@router.message(Command("settings"))
async def cmd_settings(m: Message, store: Store) -> None:
    await m.answer(_help_text(store, m.from_user.id))


# ------------------------------------------------------ стакан / лента

async def _book_text(sess, tk: tinkoff.TinkoffClient, t: str) -> str:
    try:
        inst = await tk.instrument(t)
    except Exception as e:
        return f"⚠️ T-Invest API недоступен: {esc(e)}"
    if inst is None:
        return f"❌ <b>{esc(t)}</b> — нет такого тикера на TQBR (Т-Банк)"
    info = await moex.get_security_info(sess, t)
    dec = info.decimals if info else 2
    ob = await tk.order_book(inst, depth=20)
    if ob is None:
        return f"📚 <b>{t}</b> — стакан пуст (торгов нет)"
    return tape.book_text(t, inst.name, ob, inst.lot, dec)


async def _tape_text(sess, tk: tinkoff.TinkoffClient, t: str) -> str:
    try:
        inst = await tk.instrument(t)
    except Exception as e:
        return f"⚠️ T-Invest API недоступен: {esc(e)}"
    if inst is None:
        return f"❌ <b>{esc(t)}</b> — нет такого тикера на TQBR (Т-Банк)"
    info = await moex.get_security_info(sess, t)
    dec = info.decimals if info else 2
    trades = await tk.last_trades(inst, minutes=15)
    text = tape.tape_text(t, trades, inst.lot, dec)
    sigs = tape.analyze_trades(t, trades, inst.lot, dec)
    if sigs:
        text += "\n\n<b>Сигналы:</b>\n" + "\n".join(s.text.split("\n")[0] for s in sigs)
    return text


NO_TK = ("Стакан и лента доступны через T-Invest API. "
         "Задай переменную окружения TINKOFF_TOKEN (токен «только чтение»).")


@router.message(Command("book"))
async def cmd_book(m: Message, sess: aiohttp.ClientSession, tk: tinkoff.TinkoffClient) -> None:
    args = (m.text or "").split()[1:]
    if not tinkoff.enabled():
        await m.answer(NO_TK); return
    if not args:
        await m.answer("Использование: /book SBER"); return
    t = args[0].upper()
    try:
        text = await _book_text(sess, tk, t)
    except Exception as e:
        log.exception("book %s", t); text = f"⚠️ Не удалось получить стакан {t}: {esc(e)}"
    await m.answer(text, reply_markup=book_kb(t))


@router.message(Command("tape"))
async def cmd_tape(m: Message, sess: aiohttp.ClientSession, tk: tinkoff.TinkoffClient) -> None:
    args = (m.text or "").split()[1:]
    if not tinkoff.enabled():
        await m.answer(NO_TK); return
    if not args:
        await m.answer("Использование: /tape SBER"); return
    t = args[0].upper()
    try:
        text = await _tape_text(sess, tk, t)
    except Exception as e:
        log.exception("tape %s", t); text = f"⚠️ Не удалось получить ленту {t}: {esc(e)}"
    await m.answer(text, reply_markup=tape_kb(t))


# ------------------------------------------------------------- кластеры

async def _cluster_view(sess, tk: tinkoff.TinkoffClient, cstore: clu.ClusterStore,
                        t: str, window: str) -> tuple[str, bytes | None]:
    """Текст + PNG кластерного анализа. Перед расчётом подтягивает свежую ленту."""
    if window not in clu.WINDOWS:
        window = clu.DEFAULT_WINDOW
    try:
        inst = await tk.instrument(t)
    except Exception as e:
        return f"⚠️ T-Invest API недоступен: {esc(e)}", None
    if inst is None:
        return f"❌ <b>{esc(t)}</b> — нет такого тикера на TQBR (Т-Банк)", None
    info = await moex.get_security_info(sess, t)
    dec = info.decimals if info else 2
    name = info.name if info else inst.name
    try:
        trades = await tk.last_trades(inst, minutes=60)
        cstore.ingest(t, trades)
    except Exception as e:
        log.warning("clusters: лента %s: %s", t, e)
    minutes = clu.WINDOWS[window][1]
    an = clu.analyze(t, window, cstore.window(t, minutes), inst.lot, dec)
    text = clu.cluster_text(an, t, window, name, cstore.coverage(t), cstore.started_at)
    png = None
    if an is not None and an.n >= 3:
        try:
            png = await asyncio.to_thread(clu.render, an, name)
        except Exception:
            log.exception("clusters: render %s", t)
    return text, png


async def _send_clusters(bot: Bot, chat_id: int, sess, tk, cstore, t: str, window: str,
                         reply_to: int | None = None, current: Message | None = None) -> None:
    text, png = await _cluster_view(sess, tk, cstore, t, window)
    kb = cluster_kb(t, window)
    if png:
        # Telegram ограничивает caption 1024 символами. Не режем HTML
        # посередине <pre>: таблицы уже есть на самой картинке.
        caption = text.split("\n<b>Крупнейшие кластеры</b>", 1)[0]
        media = InputMediaPhoto(media=BufferedInputFile(png, f"{t}_clusters_{window}.png"),
                                caption=caption[:1024])
        if current is not None and current.photo:
            try:
                await current.edit_media(media, reply_markup=kb); return
            except TelegramBadRequest as e:
                if "not modified" in str(e): return
                log.warning("clusters edit_media %s: %s", t, e)
        if current is not None:
            try:
                await current.delete()
            except Exception:
                pass
        await bot.send_photo(chat_id, media.media, caption=caption[:1024], reply_markup=kb,
                             reply_to_message_id=reply_to)
        return
    if current is not None and not current.photo:
        try:
            await current.edit_text(text, reply_markup=kb); return
        except TelegramBadRequest as e:
            if "not modified" in str(e): return
    if current is not None:
        try:
            await current.delete()
        except Exception:
            pass
    await bot.send_message(chat_id, text, reply_markup=kb, reply_to_message_id=reply_to)


@router.message(Command("clusters"))
async def cmd_clusters(m: Message, store: Store, sess: aiohttp.ClientSession,
                       tk: tinkoff.TinkoffClient, cstore: clu.ClusterStore) -> None:
    if not tinkoff.enabled():
        await m.answer(NO_TK); return
    args = (m.text or "").split()[1:]
    if not args:
        wl = store.get(m.from_user.id).watchlist
        if len(wl) == 1:
            args = [wl[0]]
        else:
            await m.answer("Использование: /clusters SBER [5m|15m|30m|1h|4h|1d]"
                           + (f"\nТвой список: {', '.join(wl)}" if wl else ""))
            return
    t = args[0].upper()
    window = args[1].lower() if len(args) > 1 else clu.DEFAULT_WINDOW
    window = {"5м": "5m", "15м": "15m", "30м": "30m", "1ч": "1h", "4ч": "4h", "1д": "1d",
              "day": "1d", "d": "1d", "день": "1d"}.get(window, window)
    if window not in clu.WINDOWS:
        await m.answer("Окно: 5m, 15m, 30m, 1h, 4h или 1d"); return
    await _send_clusters(m.bot, m.chat.id, sess, tk, cstore, t, window)


@router.callback_query(F.data.startswith("clu:"))
async def cb_clusters(c: CallbackQuery, sess: aiohttp.ClientSession,
                      tk: tinkoff.TinkoffClient, cstore: clu.ClusterStore) -> None:
    parts = c.data.split(":")
    t, window = parts[1], (parts[2] if len(parts) > 2 else clu.DEFAULT_WINDOW)
    await c.answer("Считаю кластеры…")
    if not tinkoff.enabled():
        await c.bot.send_message(c.from_user.id, NO_TK); return
    # кнопка под самими кластерами (подпись начинается с 🧮) — обновляем на месте
    cap = (c.message.caption or c.message.text or "") if c.message else ""
    own = cap.startswith("🧮")
    if own:
        chat_id, reply_to, current = c.message.chat.id, None, c.message
    else:
        chat_id, reply_to = _reply_ctx(c)
        current = None
    try:
        await _send_clusters(c.bot, chat_id, sess, tk, cstore, t, window,
                             reply_to=reply_to, current=current)
    except Exception as e:
        log.exception("clusters %s", t)
        try:
            await c.bot.send_message(chat_id, f"⚠️ Не удалось посчитать кластеры {esc(t)}:\n<code>{esc(e)}</code>",
                                     reply_to_message_id=reply_to)
        except Exception:
            pass


# ---------------------------------------------------------------- CScalp

def _cscalp_allowed(uid: int) -> bool:
    return cscalp.enabled() and (not cscalp.OWNER_ID or uid == cscalp.OWNER_ID)


async def _cscalp_send(sess, csq: cscalp.CScalpQueue, t: str) -> tuple[str, Optional[str]]:
    """Отправить тикер мостику. Возвращает (текст для мгновенного ответа, id команды
    для фонового ожидания подтверждения или None)."""
    if cscalp.HTTP_MODE:
        csq.push(t)
        return (f"⚡ {t} → CScalp" if csq.online else
                f"{t} поставлен в очередь, но мостик не на связи (ПК выключен или скрипт не запущен)"), None
    cid, err = await csq.relay_push(sess, t)
    if err:
        return f"⚠️ {t}: {err}", None
    return f"⚡ {t} → CScalp", cid


async def _cscalp_confirm(bot: Bot, chat_id: int, sess, csq: cscalp.CScalpQueue, t: str, cid: str) -> None:
    """Фон: ждём подтверждение мостика до 20 с; беспокоим пользователя только при проблеме."""
    res = await csq.relay_wait_ack(sess, cid, timeout=20.0)
    if res is None:
        txt = f"⚠️ {t}: мостик CScalp не ответил за 20 с (ПК выключен или скрипт не запущен)"
    elif res != "ok":
        txt = f"⚠️ {t}: {res}"
    else:
        return
    try:
        m = await bot.send_message(chat_id, esc(txt))
        await asyncio.sleep(15)
        await m.delete()
    except Exception:
        pass


@router.message(Command("cscalp"))
async def cmd_cscalp(m: Message, csq: cscalp.CScalpQueue, sess) -> None:
    if not cscalp.enabled():
        await m.answer("Мостик CScalp не настроен: задай CSCALP_KEY (и OWNER_ID) у бота, "
                       "запусти cscalp_bridge.py на ПК с CScalp."); return
    if not _cscalp_allowed(m.from_user.id):
        await m.answer("Кнопка CScalp доступна только владельцу бота."); return
    args = (m.text or "").split()[1:]
    if not args:
        await m.answer(f"Использование: /cscalp SBER\nСтатус: {esc(csq.status_text())}"); return
    t = args[0].upper()
    txt, cid = await _cscalp_send(sess, csq, t)
    await m.answer(esc(txt))
    if cid:
        asyncio.create_task(_cscalp_confirm(m.bot, m.chat.id, sess, csq, t, cid))


@router.callback_query(F.data.startswith("cscalp:"))
async def cb_cscalp(c: CallbackQuery, csq: cscalp.CScalpQueue, sess) -> None:
    t = c.data.split(":")[1]
    if not _cscalp_allowed(c.from_user.id):
        await c.answer("Только для владельца бота", show_alert=True); return
    txt, cid = await _cscalp_send(sess, csq, t)
    await c.answer(txt, show_alert=not txt.startswith("⚡"))
    if cid and c.message:
        asyncio.create_task(_cscalp_confirm(c.bot, c.message.chat.id, sess, csq, t, cid))


# --------------------------------------------------------------- скринер

_scr_msg: dict[int, int] = {}   # chat_id -> message_id открытого скринера (одно на чат)


async def show_screener(bot: Bot, chat_id: int, scr: scrmod.Screener, win: str,
                        current: Optional[Message] = None, mine: bool = False,
                        watchlist: Optional[list[str]] = None) -> None:
    """Одно сообщение скринера на чат: картинка-таблица; переключение окна
    редактирует его на месте (как график); новая команда удаляет старое.
    mine — только бумаги из списка пользователя."""
    if win not in scrmod.WINDOWS and win != scrmod.VOL_WIN:
        win = scrmod.DEFAULT_WINDOW
    only = set(watchlist or []) if mine else None
    ups, downs, n = scr.rows(win, only)
    # кнопки лидеров: топ-3 роста + топ-3 падения (или топ-6 по объёму)
    leaders = [r.ticker for r in ups[:3]] + [r.ticker for r in downs[:3]] if win != scrmod.VOL_WIN \
        else [r.ticker for r in ups[:6]]
    kb = screener_kb(win, mine, leaders)
    if not scr.secs or n == 0 or (win == scrmod.VOL_WIN and not ups):
        # данных нет — короткий текст вместо пустой картинки
        text = scrmod.format_screener(scr, win, esc, only)
        if win == scrmod.VOL_WIN and not ups and n:
            text = (f"🔎 <b>Скринер MOEX — {esc(scrmod.WINDOW_TITLES[win])}</b>\n\n"
                    f"Сейчас нет бумаг с оборотом за 15 мин выше ×{scrmod.VOL_MIN_RATIO:g} от обычного "
                    f"для этого часа (в расчёте {n}).")
        if current is not None and not current.photo:
            try:
                await current.edit_text(text, reply_markup=kb); return
            except TelegramBadRequest as e:
                if "not modified" in str(e):
                    return
        old = _scr_msg.pop(chat_id, None)
        if old and (current is None or old != current.message_id):
            try:
                await bot.delete_message(chat_id, old)
            except Exception:
                pass
        if current is not None:
            try:
                await current.delete()
            except Exception:
                pass
        m = await bot.send_message(chat_id, text, reply_markup=kb)
        _scr_msg[chat_id] = m.message_id
        return
    try:
        png = await asyncio.to_thread(scrmod.render_png, scr, win, only)
    except Exception as e:
        log.exception("screener render")
        text = (scrmod.format_screener(scr, win, esc, only) +
                f"\n<i>(картинка недоступна: {esc(e)})</i>")
        if current is not None and not current.photo:
            try:
                await current.edit_text(text, reply_markup=kb); return
            except TelegramBadRequest:
                pass
        old = _scr_msg.pop(chat_id, None)
        if old and (current is None or old != current.message_id):
            try:
                await bot.delete_message(chat_id, old)
            except Exception:
                pass
        if current is not None:
            try:
                await current.delete()
            except Exception:
                pass
        m = await bot.send_message(chat_id, text, reply_markup=kb)
        _scr_msg[chat_id] = m.message_id
        return
    file = BufferedInputFile(png, f"screener_{win}.png")
    caption = f"🔎 Скринер MOEX — {scrmod.WINDOW_TITLES[win]}" + (" · мои бумаги" if mine else "")
    if current is not None and current.photo:
        try:
            await current.edit_media(InputMediaPhoto(media=file, caption=caption), reply_markup=kb)
            return
        except TelegramBadRequest as e:
            if "not modified" in str(e):
                return
            log.warning("screener edit_media: %s", e)
    old = _scr_msg.pop(chat_id, None)
    if old and (current is None or old != current.message_id):
        try:
            await bot.delete_message(chat_id, old)
        except Exception:
            pass
    if current is not None:
        try:
            await current.delete()
        except Exception:
            pass
    m = await bot.send_photo(chat_id, file, caption=caption, reply_markup=kb)
    _scr_msg[chat_id] = m.message_id


@router.message(Command("screener"))
async def cmd_screener(m: Message, scr: scrmod.Screener, store: Store) -> None:
    args = (m.text or "").split()[1:]
    win = args[0].lower() if args else scrmod.DEFAULT_WINDOW
    if win not in scrmod.WINDOWS and win != scrmod.VOL_WIN:
        await m.answer("Использование: /screener [15m|30m|1h|4h|1d|vol]"); return
    await show_screener(m.bot, m.chat.id, scr, win, watchlist=store.get(m.from_user.id).watchlist)


@router.callback_query(F.data == "scr:close")
async def cb_scr_close(c: CallbackQuery) -> None:
    await c.answer()
    _scr_msg.pop(c.message.chat.id, None)
    try:
        await c.message.delete()
    except Exception:
        pass


@router.callback_query(F.data.startswith("scr:pick:"))
async def cb_scr_pick(c: CallbackQuery, store: Store, scr: scrmod.Screener) -> None:
    t = c.data.split(":")[2]
    await c.answer()
    prof = store.get(c.from_user.id)
    s = scr.secs.get(t)
    head = f"<b>{esc(t)}</b>" + (f" — {esc(s.name)}" if s else "")
    if s and s.last:
        ch = s.change("1d")
        head += f"\n{esc(scrmod._fmt_price(s.last, s.decimals))} ₽"
        if ch is not None:
            head += f"  ({ch:+.2f}% за день)".replace(".", ",")
        chs = []
        for w in ("15m", "1h"):
            v = s.change(w)
            if v is not None:
                chs.append(f"{scrmod.WINDOW_SHORT[w]} {v:+.2f}%".replace(".", ","))
        r = s.vol_ratio()
        if r:
            chs.append(f"объём ×{r:.1f}")
        if chs:
            head += "\n" + " · ".join(chs)
    await c.message.answer(head, reply_markup=scr_pick_kb(t, t in prof.watchlist))


@router.callback_query(F.data.startswith("watch:"))
async def cb_watch(c: CallbackQuery, store: Store, sess: aiohttp.ClientSession) -> None:
    t = c.data.split(":")[1]
    await c.answer()
    m = c.message.model_copy(update={"from_user": c.from_user})
    await c.message.answer(await _watch(m, store, sess, [t]))


@router.callback_query(F.data == "noop")
async def cb_noop(c: CallbackQuery) -> None:
    await c.answer()


@router.callback_query(F.data.startswith("scr:"))
async def cb_scr(c: CallbackQuery, scr: scrmod.Screener, store: Store) -> None:
    parts = c.data.split(":")
    win = parts[1]
    flags = set(parts[2:])
    await c.answer("Обновляю…" if "r" in flags else None)
    try:
        await show_screener(c.bot, c.message.chat.id, scr, win, current=c.message,
                            mine="my" in flags, watchlist=store.get(c.from_user.id).watchlist)
    except Exception as e:
        log.exception("screener button %s", win)
        await c.bot.send_message(c.message.chat.id,
                                 f"⚠️ Не удалось обновить скринер: <code>{esc(e)}</code>")


# ------------------------------------------------------------ рынок/календарь

@router.message(Command("market"))
async def cmd_market(m: Message, sess: aiohttp.ClientSession, store: Store,
                     scr: scrmod.Screener) -> None:
    snap = await market.snapshot(sess, force=True)
    rows = []
    for t in store.get(m.from_user.id).watchlist:
        s = scr.secs.get(t)
        if s is None or not s.last:
            rows.append((t, None, None))
        else:
            rows.append((t, s.change("15m"), s.change("1d")))
    await m.answer(market.text(snap) + market.rs_text(snap, rows))


@router.message(Command("calendar"))
async def cmd_calendar(m: Message, store: Store, cal: evmod.Calendar) -> None:
    args = (m.text or "").split()[1:]
    days = int(args[0]) if args and args[0].isdigit() else evmod.HORIZON_DAYS
    days = max(1, min(days, 90))
    wl = store.get(m.from_user.id).watchlist
    evs = await cal.upcoming(wl, days=days)
    await m.answer(cal.text(evs, wl, esc, days=days))


@router.message(Command("event"))
async def cmd_event(m: Message, store: Store, cal: evmod.Calendar) -> None:
    usage = ("Использование:\n"
             "/event add SBER 2026-11-05 МСФО 3 кв.\n"
             "/event add - 2026-10-23 Заседание ЦБ   (— без бумаги)\n"
             "/event del 3   (номер из /calendar)\n"
             "/event list")
    args = (m.text or "").split(maxsplit=4)[1:]
    if not args:
        await m.answer(usage); return
    op = args[0].lower()
    if op == "add" and len(args) >= 4:
        t = "" if args[1] in ("-", "—") else args[1].upper()
        dt = args[2]
        try:
            datetime.strptime(dt, "%Y-%m-%d")
        except ValueError:
            await m.answer("Дата в формате ГГГГ-ММ-ДД, например 2026-11-05"); return
        e = cal.add(dt, t, args[3])
        await m.answer(f"📌 Добавлено #{e.id}: {esc(dt)} {esc(t)} {esc(e.text)}"); return
    if op == "del" and len(args) >= 2 and args[1].isdigit():
        ok = cal.remove(int(args[1]))
        await m.answer("🗑 Удалено" if ok else "Нет события с таким номером"); return
    if op == "list":
        if not cal.manual:
            await m.answer("Ручных событий нет."); return
        lines = [f"#{e.id} {e.date} {e.ticker or '—'} {esc(e.text)}" for e in sorted(cal.manual, key=lambda e: e.date)]
        await m.answer("📌 <b>Ручные события</b>\n" + "\n".join(lines)); return
    await m.answer(usage)


# --------------------------------------------------------------- очистка

@router.message(Command("clear"))
async def cmd_clear(m: Message, sent: cleaner.SentLog) -> None:
    args = (m.text or "").split()[1:]
    hours = 0.0
    if args and args[0].replace(".", "", 1).isdigit():
        hours = float(args[0])
    n = await cleaner.clear_chat(m.bot, sent, m.chat.id, hours * 3600)
    note = await m.answer(f"🧹 Удалено {n} сообщений бота" + (f" старше {hours:g} ч" if hours else "")
                          + ".\nСвои сообщения (команды) Telegram удалять боту не даёт.")
    await asyncio.sleep(5)
    try:
        await note.delete()
        sent.take(m.chat.id, keep=None)  # note уже учтён и удалён
    except Exception:
        pass


@router.message(Command("autoclear"))
async def cmd_autoclear(m: Message, store: Store) -> None:
    prof = store.get(m.from_user.id)
    args = (m.text or "").split()[1:]
    if not args:
        cur = f"каждый день в {prof.clear_hour:02d}:00 МСК" if prof.clear_hour >= 0 else "выключена"
        await m.answer(f"Автоочистка: {cur}.\n/autoclear 3 — час МСК, /autoclear off — выключить.")
        return
    if args[0].lower() in ("off", "выкл", "0ff"):
        prof.clear_hour = -1
        store.save()
        await m.answer("Автоочистка выключена."); return
    if not args[0].isdigit() or not 0 <= int(args[0]) <= 23:
        await m.answer("Укажи час 0–23 МСК или off."); return
    prof.clear_hour = int(args[0])
    store.save()
    await m.answer(f"🧹 Буду чистить чат ежедневно в {prof.clear_hour:02d}:00 МСК "
                   f"(удаляются только сообщения бота, не старше 48 ч).")


@router.message(Command("flow"))
async def cmd_flow(m: Message, store: Store) -> None:
    args = (m.text or "").split()[1:]
    p = store.get(m.from_user.id)
    if not tinkoff.enabled():
        await m.answer(NO_TK); return
    if len(args) >= 2 and args[0].lower() == "raw" and args[1].lower() in ("on", "off"):
        p.raw_flow_alerts = args[1].lower() == "on"
        store.save()
    elif args and args[0].lower() in ("on", "off"):
        enabled_ = args[0].lower() == "on"
        p.flow_alerts = enabled_
        p.idea_alerts = enabled_
        store.save()
    await m.answer(
        f"💡 Торговые идеи: <b>{'включены' if p.idea_alerts else 'выключены'}</b>\n"
        f"🧪 Сырые события ленты: <b>{'включены' if p.raw_flow_alerts else 'выключены'}</b>\n\n"
        "По умолчанию киты, ритм, стены и всплески не шлются отдельно: они лишь контекст идеи.\n"
        "/flow on|off · /flow raw on|off")


@router.message(Command("marketideas"))
async def cmd_marketideas(m: Message, store: Store, flow: FlowMonitor) -> None:
    """Conservative opt-in to additional *paper* trading ideas from the screener."""
    profile = store.get(m.from_user.id)
    args = (m.text or "").split()[1:]
    if args and args[0].lower() in ("on", "off"):
        requested = args[0].lower() == "on"
        if requested and not profile.idea_market_alerts:
            profile.idea_market_started_ts = time.time()
        profile.idea_market_alerts = requested
        store.save()
    mode = "ВКЛЮЧЁН" if profile.idea_market_alerts else "ВЫКЛЮЧЕН"
    await m.answer(
        f"🌐 <b>Торговые идеи всего скринера: {mode}</b>\n"
        "Избранные акции продолжают работать по-старому.\n"
        f"Дополнительная нагрузка: небольшими партиями, не чаще одного запуска каждые {MARKET_SCAN_INTERVAL} сек.\n"
        f"Минимальная уверенность для рынка: {MARKET_MIN_CONFIDENCE}/100.\n"
        f"Не более {MARKET_MAX_DAILY_ALERTS} рыночных уведомлений в день.\n"
        f"Проверено за текущий запуск: {flow.market_scan.checked}.\n\n"
        "Включить: /marketideas on\n"
        "Вернуть только избранное: /marketideas off\n\n"
        "Это виртуальные идеи, без заявок брокеру. "
        "Исследовательская статистика новой выборки не равна подтверждённой прибыльности."
    )


@router.message(Command("marketstats"))
async def cmd_marketstats(m: Message, idea_journal: IdeaJournal, store: Store,
                          flow: FlowMonitor) -> None:
    """Independent paper pilot metrics; not merged into a claim of profitability."""
    profile = store.get(m.from_user.id)
    start = profile.idea_market_started_ts
    if not start:
        await m.answer("🌐 Пилот ещё не запускался. Включение: /marketideas on")
        return
    ideas = [idea for idea in idea_journal.ideas
             if getattr(idea, "scan_source", "watchlist") == "market"
             and idea.created_ts >= start
             and any(d.uid == m.from_user.id and getattr(d, "market", False)
                     for d in idea.deliveries)]
    stats = outcome_metrics(ideas)
    dt = datetime.fromtimestamp(start, timezone(timedelta(hours=3)))
    finished = stats["completed"]
    market_count = len(ideas)
    await m.answer(
        f"🌐 <b>Независимый пилот · весь скринер</b>\n"
        f"Старт: {dt:%d.%m.%Y %H:%M} МСК\n"
        f"Идей доставлено: <b>{market_count}</b> · завершённых входов: <b>{finished}</b>\n"
        f"Плюс/минус: {stats['wins']}/{stats['losses']}\n"
        f"Средний результат: <b>{stats['avg_r']:+.3f}R</b> · сумма <b>{stats['total_r']:+.2f}R</b>\n"
        f"PF: <b>{stats['profit_factor']}</b> · win rate {stats['win_rate']:.0f}%\n"
        f"Сканировано после старта процесса: {flow.market_scan.checked}\n\n"
        "Результаты — виртуальные, после расчётной комиссии и без фактического "
        "проскальзывания. Для реальной торговли выборка пока недостаточна."
    )


@router.message(Command("mlstats"))
async def cmd_mlstats(m: Message, flow: FlowMonitor) -> None:
    """Collector progress: observations are not evidence of profitable ML."""
    collector = flow.ml_collector
    if collector is None:
        await m.answer("🧠 ML-коллектор недоступен. Проверь логи /diag.")
        return
    try:
        s = collector.summary()
    except Exception:
        log.exception("ml collector: summary failed")
        await m.answer("🧠 ML-статистика временно недоступна.")
        return
    await m.answer(
        "🧠 <b>StockBot ML · сбор обучающей выборки</b>\n"
        f"Кандидатов зафиксировано: <b>{s['total']}</b>\n"
        f"Сохранено в виртуальный журнал: <b>{s['queued']}</b>\n"
        f"Отклонённых кандидатов: <b>{s['rejected']}</b>\n"
        f"С завершённым виртуальным результатом R: <b>{s['labelled']}</b>\n\n"
        "Отклонённые сигналы не считаются убытками. "
        "Пока ML ничего не прогнозирует и на сигналы не влияет."
    )


def _lab_stat_line(title: str, metrics: dict) -> str:
    pf = "н/д" if metrics["profit_factor"] is None else str(metrics["profit_factor"])
    avg = "н/д" if metrics["avg_r"] is None else f"{metrics['avg_r']:+.3f}R"
    return (f"{title}: <b>{metrics['trades']}</b> сделок, "
            f"{metrics['sum_r']:+.2f}R, среднее {avg}, PF {pf}")


@router.message(Command("mllab"))
async def cmd_mllab(m: Message, flow: FlowMonitor) -> None:
    """Owner-only, paper-only training and frozen chronological comparison."""
    if not _ALLOWED or not m.from_user or m.from_user.id not in _ALLOWED:
        await m.answer("🔒 Лаборатория доступна только владельцу через OWNER_ID.")
        return
    collector = flow.ml_collector
    if collector is None:
        await m.answer("🧠 ML-база не подключена. Проверь /mlstats.")
        return
    arg = (m.text or "").split()[1:]
    scope = arg[0].lower() if arg else "all"
    if scope not in ("all", "market", "watchlist"):
        await m.answer("Использование: /mllab [all|market|watchlist]")
        return
    try:
        # Keep SQLite snapshot reads and matrix fitting off the polling loop.
        report = await asyncio.to_thread(analyze_file, collector.path, scope)
    except Exception:
        log.exception("ml lab: experiment failed")
        await m.answer("⚠️ Лаборатория не смогла прочитать выборку. См. логи.")
        return
    header = (f"🧠 <b>StockBot ML · лаборатория ({scope})</b>\n"
              f"Завершённых размеченных виртуальных сделок: <b>{report['labelled']}</b>\n"
              f"Разных торговых дат: <b>{report['labelled_days']}</b>\n")
    if report["status"] != "research_only":
        await m.answer(
            header + "\n" +
            f"{esc(report['message'])}\n"
            f"Для первого эксперимента нужно минимум {report['min_labelled']} "
            f"исходов за {report['min_days']} разных дат.\n\n"
            "Отклонённые, открытые и неактивированные сигналы — не убытки. "
            "Модель пока не обучена."
        )
        return
    valid, test = report["validation"], report["holdout"]
    stress = test["stress"]["0.05"]
    await m.answer(
        header +
        f"Обучение: {report['train']} · проверка: {report['validation_count']} "
        f"· независимый отрезок: {report['holdout_count']}\n"
        f"Последний отрезок с {report['holdout_from']} (МСК).\n"
        f"Из обучения исключено {report['train_labels_excluded_as_future']} "
        "сделок, закрывшихся после начала проверки.\n\n"
        "<b>Отложенная проверка (без настройки порога)</b>\n" +
        _lab_stat_line("Обычный StockBot", test["baseline"]) + "\n" +
        _lab_stat_line("StockBot + ML", test["ml"]) + "\n"
        f"ML пропустила {test['skipped']} сделок, из них "
        f"{test['skipped_winners']} прибыльных.\n\n"
        "<b>Стресс: +0,05% проскальзывания на сторону</b>\n" +
        _lab_stat_line("Обычный StockBot", stress["baseline"]) + "\n" +
        _lab_stat_line("StockBot + ML", stress["ml"]) + "\n\n"
        "⚠️ Только виртуальные исследования. Модель не управляет сигналами "
        "и не отправляет брокерские заявки."
    )


@router.message(Command("mlexport"))
async def cmd_mlexport(m: Message, flow: FlowMonitor) -> None:
    """Owner-only private research dataset download (never includes accounts/tokens)."""
    if not _ALLOWED or not m.from_user or m.from_user.id not in _ALLOWED:
        await m.answer("🔒 Экспорт доступен только владельцу с заданным OWNER_ID.")
        return
    collector = flow.ml_collector
    if collector is None:
        await m.answer("🧠 Коллектор недоступен.")
        return
    try:
        rows = collector.export_rows(limit=10000)
        if not rows:
            await m.answer("🧠 База пока пустая. После появления кандидатов повтори /mlexport.")
            return
        data = "\n".join(json.dumps(row, ensure_ascii=False, allow_nan=False)
                          for row in rows).encode("utf-8")
        payload = gzip.compress(data, compresslevel=6)
        await m.answer_document(
            BufferedInputFile(payload, "stockbot_ml_candidates.jsonl.gz"),
            caption=(f"🧠 ML dataset: {len(rows)} кандидатов. "
                     "Снимки до принятия решения, итоги отдельно. "
                     "Не использовать отклонённые записи как отрицательные метки."),
        )
    except Exception:
        log.exception("ml collector: export failed")
        await m.answer("⚠️ Не получилось экспортировать ML-базу. Проверь логи.")


@router.message(Command("ideas"))
async def cmd_ideas(m: Message, idea_journal: IdeaJournal, store: Store) -> None:
    args = (m.text or "").split()[1:]
    p = store.get(m.from_user.id)
    if args and args[0].lower() in ("on", "off"):
        p.idea_alerts = args[0].lower() == "on"
        store.save()
        await m.answer(f"💡 Идеи: {'включены' if p.idea_alerts else 'выключены'}.")
        return
    days, ticker = 30, ""
    for a in args:
        if a.isdigit():
            days = max(1, min(int(a), 180))
        elif TICKER_RE.match(a.upper()):
            ticker = a.upper()
    active = [x for x in idea_journal.active(ticker or None)
              if x.delivery(m.from_user.id)]
    if active:
        await m.answer("💡 <b>Активные идеи</b>\n" + "\n".join(
            f"• {x.ticker} {x.side} · {x.status} · триггер {x.trigger:g}" for x in active))
    await m.answer(idea_journal.stats(m.from_user.id, days, ticker))


@router.message(Command("edge"))
async def cmd_edge(m: Message, idea_journal: IdeaJournal) -> None:
    """Read-only forward trading research; does not execute broker trades."""
    days = 180
    args = (m.text or "").split()[1:]
    if args and args[0].isdigit():
        days = max(1, min(int(args[0]), 180))
    try:
        data_dir = os.path.dirname(DATA_FILE) or "."
        report = edge_research.report(idea_journal.ideas, m.from_user.id, data_dir, days=days)
        for chunk in _split_html(report):
            await m.answer(chunk)
    except (OSError, ValueError, TypeError) as exc:
        log.exception("edge research failed")
        await m.answer(f"⚠️ Отчёт недоступен: <code>{esc(type(exc).__name__)}</code>")


@router.message(Command("paperstats"))
async def cmd_paperstats(m: Message, idea_journal: IdeaJournal) -> None:
    days, ticker = 30, ""
    for arg in (m.text or "").split()[1:]:
        if arg.isdigit():
            days = max(1, min(int(arg), 180))
        elif TICKER_RE.match(arg.upper()):
            ticker = arg.upper()
    await m.answer(idea_journal.paper_stats(m.from_user.id, days, ticker))


@router.message(Command("bounce"))
async def cmd_bounce(m: Message, bounce_journal: bnc.BounceJournal,
                     store: Store) -> None:
    """Control and inspect the independent paper bounce strategy."""
    args = (m.text or "").split()[1:]
    p = store.get(m.from_user.id)
    if args and args[0].lower() in ("on", "off"):
        p.bounce_alerts = args[0].lower() == "on"
        store.save()
        await m.answer(
            f"🌱 Отскоки от локального минимума: "
            f"<b>{'включены' if p.bounce_alerts else 'выключены'}</b>.\n"
            "Это бумажная симуляция: заявки брокеру не отправляются.")
        return
    active = [x for x in bounce_journal.active()
              if x.delivery(m.from_user.id) is not None]
    lines = ["🌱 <b>Отскок от локального минимума</b>",
             f"Статус: <b>{'включен' if p.bounce_alerts else 'выключен'}</b>",
             f"Лимит: до <b>{bnc.BOUNCE_DAILY_LIMIT}</b> активированных входов за день по всем бумагам.",
             "Модели: ложный вынос минимума с возвратом; отскок от VWAP/уровня в восходящем тренде.",
             f"Комиссия: {COMMISSION_PCT_PER_SIDE:g}% на входе и выходе."]
    if active:
        lines += ["", "<b>Сейчас сопровождаются:</b>"]
        lines += [f"• {x.ticker} · {bnc.BOUNCE_SETUP_NAMES.get(x.setup, x.setup)} · {x.status}"
                  for x in active]
    lines += ["", "/bounce on|off · /bouncestats 30 [TICKER]",
              "<i>Бот ждёт подтверждения отскока, а не ловит падающую цену.</i>"]
    await m.answer("\n".join(lines))


@router.message(Command("bouncestats"))
async def cmd_bouncestats(m: Message, bounce_journal: bnc.BounceJournal) -> None:
    days, ticker = 30, ""
    for arg in (m.text or "").split()[1:]:
        if arg.isdigit():
            days = max(1, min(int(arg), 180))
        elif TICKER_RE.match(arg.upper()):
            ticker = arg.upper()
    await m.answer(bounce_journal.stats(m.from_user.id, days, ticker))


def _user_active_idea(journal: IdeaJournal, uid: int, ticker: str = ""):
    rows = [x for x in journal.active(ticker or None) if x.delivery(uid)]
    return max(rows, key=lambda x: x.created_ts) if rows else None


@router.message(Command("why"))
async def cmd_why(m: Message, idea_journal: IdeaJournal, flow: FlowMonitor,
                  sess: aiohttp.ClientSession) -> None:
    args = (m.text or "").split()[1:]
    ticker = args[0].upper() if args and TICKER_RE.match(args[0].upper()) else ""
    idea = _user_active_idea(idea_journal, m.from_user.id, ticker)
    if idea:
        lines = [f"🧠 <b>Почему {idea.ticker} {idea.side}</b>",
                 f"Тип идеи: <b>{SETUP_NAMES.get(idea.setup, idea.setup)}</b> · оценка {idea.confidence}/100"]
        if idea.market_regime:
            lines.append(f"Режим: {idea.market_regime} · согласование TF {idea.timeframe_score:+d}/3")
        lines += [""] + [f"• {esc(x)}" for x in idea.reasons]
        if idea.cautions:
            lines += ["", "⚠️ " + "; ".join(esc(x) for x in idea.cautions)]
        if idea.status == "prepared":
            lines += ["", f"Идея не активна, пока цена не достигла <b>{idea.trigger:g} ₽</b>.",
                      f"Слом до входа: {idea.stop:g} ₽."]
        else:
            lines += ["", f"Идея активна · стоп {idea.stop:g} ₽ · цель {idea.target1:g} ₽."]
        await m.answer("\n".join(lines))
        return
    if not ticker:
        await m.answer("Активных идей сейчас нет. Для разбора бумаги: /why SBER")
        return
    try:
        im = await flow.imoex(sess)
        ctx = flow._idea_context(ticker, im)
    except Exception:
        log.exception("why context %s", ticker)
        ctx = None
    if ctx is None:
        await m.answer(f"🧠 <b>{ticker}</b>: нет свежей цены/ленты. "
                       "Бот не строит идею по устаревшим данным.")
        return
    regime, _ = flow.idea_engine.regime(ctx)
    long_tf, available = flow.idea_engine.timeframe_alignment(ctx, 1)
    blockers = []
    if ctx.spread_pct is None:
        blockers.append("нет свежего стакана/спреда")
    elif ctx.spread_pct > .20:
        blockers.append(f"спред {ctx.spread_pct:.2f}% слишком широкий")
    if ctx.turnover_rub_min is None:
        blockers.append("ещё нет 10 минут свежей истории оборота")
    elif ctx.turnover_rub_min < 100_000:
        blockers.append("низкий минутный оборот")
    if available < 2:
        blockers.append("не набрана история для 5/15/60 минут")
    if ctx.buy_pct5 is None or 43 < ctx.buy_pct5 < 57:
        blockers.append("нет выраженного агрессивного потока")
    nearest = ctx.nearest()
    if not nearest or nearest[2] > .28:
        blockers.append("цена не у ключевого уровня")
    lines = [f"🧠 <b>{ticker}: почему нет идеи</b>",
             f"Режим: <b>{regime}</b>",
             f"TF 5/15/60: лонг {long_tf:+d}/{available} · шорт {-long_tf:+d}/{available}",
             f"Поток 5м: {ctx.buy_pct5:.0f}% покупок" if ctx.buy_pct5 is not None else "Поток 5м: нет данных",
             f"Спред: {ctx.spread_pct:.2f}%" if ctx.spread_pct is not None else "Спред: нет данных"]
    if ctx.turnover_rub_min is not None:
        lines.append(f"Оборот: ≈{ctx.turnover_rub_min / 1_000_000:.2f} млн ₽/мин")
    lines += ["", "<b>Не хватает:</b>"] + [f"• {x}" for x in blockers or ["цельного сетапа: факторы пока не сложились"]]
    await m.answer("\n".join(lines))


@router.message(Command("plan"))
async def cmd_plan(m: Message, idea_journal: IdeaJournal, store: Store) -> None:
    args = (m.text or "").split()[1:]
    ticker = args[0].upper() if args and TICKER_RE.match(args[0].upper()) else ""
    idea = _user_active_idea(idea_journal, m.from_user.id, ticker)
    if not idea:
        suffix = f" по {ticker}" if ticker else ""
        await m.answer(f"📝 Активного торгового плана{suffix} нет. "
                       "Бот не придумывает вход без сетапа. Контекст: /why SBER")
        return
    p = store.get(m.from_user.id)
    lots, estimated = position_size(idea, p.risk_rub)
    state = (f"ждать касания {idea.trigger:g} ₽; раньше не входить"
             if idea.status == "prepared" else f"триггер {idea.trigger:g} ₽ уже достигнут")
    lines = [f"📝 <b>План · {idea.ticker} {idea.side}</b>",
             f"Статус: {state}",
             f"Зона входа: <b>{idea.entry_lo:g}–{idea.entry_hi:g} ₽</b>",
             f"Стоп/слом: <b>{idea.stop:g} ₽</b>",
             f"Цель 1: {idea.target1:g} ₽ (1,5R) · цель 2: {idea.target2:g} ₽ (2,5R)"]
    if lots:
        lines.append(f"Размер: до <b>{lots} лот.</b> · риск с издержками ≈{_rub0(estimated)}")
    else:
        lines.append("Размер не рассчитан. Задай риск: /risk 1000")
    lines += [f"Отмена плана: {idea.close_reason or 'цена до входа ломает стоп‑уровень'}",
              "<i>Бот не выставляет заявки; план — контроль риска, а не гарантия результата.</i>"]
    await m.answer("\n".join(lines))


@router.message(Command("dayresult"))
async def cmd_dayresult(m: Message, tk: tinkoff.TinkoffClient,
                        idea_journal: IdeaJournal) -> None:
    if not tinkoff.enabled():
        await m.answer("T‑Invest API не подключён.")
        return
    fills_result, portfolio_result = await asyncio.gather(
        tk.operations_by_cursor(None), tk.portfolio_snapshot(), return_exceptions=True)
    start_msk = datetime.now(moex.MSK).replace(hour=0, minute=0, second=0, microsecond=0)
    start_utc = start_msk.astimezone(timezone.utc)
    if isinstance(fills_result, BaseException):
        closed = []
    else:
        closed = [x for x in perf.fifo_closed_trades(fills_result) if x.exit_ts >= start_utc]
    report = perf.summarize(closed)
    uid = m.from_user.id
    day_ideas = [x for x in idea_journal.ideas
                 if x.created_ts >= start_msk.timestamp() and x.delivery(uid)]
    targets = sum(x.status == "target" for x in day_ideas)
    stops = sum(x.status == "stop" for x in day_ideas)
    protected = sum(x.status == "protected" for x in day_ideas)
    cancelled = sum(x.status in ("cancelled", "expired") for x in day_ideas)
    live = sum(x.status in ("prepared", "active") for x in day_ideas)
    lines = [f"📊 <b>Итог дня · {start_msk:%d.%m}</b>"]
    if isinstance(fills_result, BaseException):
        lines.append("Закрытые сделки: история операций временно недоступна")
    else:
        lines += [f"Закрыто реальных сделок: <b>{len(report.trades)}</b>",
                  f"FIFO‑результат после комиссий: <b>{_rub0(report.net_pnl, True)}</b>"]
    if isinstance(portfolio_result, BaseException):
        lines.append("Открытые позиции: дневной P/L временно недоступен")
    else:
        lines.append(f"Текущие позиции: <b>{_rub0(portfolio_result.daily_pnl, True)}</b> за день")
    lines += ["", f"💡 Идеи: {len(day_ideas)} · цель {targets} · стоп {stops} · "
              f"фиксация {protected} · отмена/время {cancelled} · активны {live}",
              "<i>Закрытые сделки и дневной P/L открытых позиций показаны раздельно, чтобы не смешивать разные базы расчёта.</i>"]
    await m.answer("\n".join(lines))


@router.message(Command("risk"))
async def cmd_risk(m: Message, store: Store) -> None:
    args = (m.text or "").split()[1:]
    p = store.get(m.from_user.id)
    if not args:
        await m.answer(f"Риск на идею: {p.risk_rub:g} ₽.\nЗадать: /risk 1000 · убрать расчёт: /risk 0")
        return
    try:
        value = float(args[0].replace(",", "."))
    except ValueError:
        await m.answer("Нужна сумма в рублях, например /risk 1000")
        return
    if not 0 <= value <= 10_000_000:
        await m.answer("Допустимо: 0–10 000 000 ₽.")
        return
    p.risk_rub = value
    store.save()
    await m.answer(f"💰 Риск на одну идею: <b>{value:g} ₽</b>. В карточке появится расчёт лотов "
                   f"с комиссией {COMMISSION_PCT_PER_SIDE:g}% на входе и выходе.")


def _rub0(value: float, signed: bool = False) -> str:
    pattern = "+,.0f" if signed else ",.0f"
    return format(value, pattern).replace(",", " ") + " ₽"


def _limits_text(p) -> str:
    return (
        "🛡 <b>Лимиты риска</b>\n"
        f"На идею: <b>{_rub0(p.risk_rub) if p.risk_rub else 'нет'}</b>\n"
        f"Потеря за день: <b>{_rub0(p.daily_loss_limit_rub) if p.daily_loss_limit_rub else 'нет'}</b>\n"
        f"Открытых позиций: <b>{p.max_positions or 'нет'}</b>\n"
        f"Один сектор: <b>{f'{p.max_sector_pct:g}%' if p.max_sector_pct else 'нет'}</b>\n\n"
        "Задать: /limits day 3000 · trade 1000 · positions 3 · sector 60\n"
        "0 отключает отдельный лимит; /limits off — все.")


@router.message(Command("limits"))
async def cmd_limits(m: Message, store: Store) -> None:
    args = (m.text or "").split()[1:]
    p = store.get(m.from_user.id)
    if not args:
        await m.answer(_limits_text(p))
        return
    if args[0].lower() == "off":
        p.risk_rub = p.daily_loss_limit_rub = p.max_sector_pct = 0.0
        p.max_positions = 0
        store.save()
        await m.answer("🛡 Все лимиты риска выключены.")
        return
    if len(args) != 2:
        await m.answer(_limits_text(p))
        return
    name = args[0].lower()
    try:
        value = float(args[1].replace(",", "."))
    except ValueError:
        await m.answer("После названия лимита нужно число.")
        return
    valid = True
    if name == "day" and 0 <= value <= 10_000_000:
        p.daily_loss_limit_rub = value
    elif name == "trade" and 0 <= value <= 10_000_000:
        p.risk_rub = value
    elif name == "positions" and value.is_integer() and 0 <= value <= 100:
        p.max_positions = int(value)
    elif name == "sector" and (value == 0 or 10 <= value <= 100):
        p.max_sector_pct = value
    else:
        valid = False
    if not valid:
        await m.answer("Неверный лимит. Примеры: /limits day 3000 · "
                       "trade 1000 · positions 3 · sector 60")
        return
    store.save()
    await m.answer(_limits_text(p))


@router.message(Command("performance"))
async def cmd_performance(m: Message, tk: tinkoff.TinkoffClient,
                          idea_journal: IdeaJournal) -> None:
    if not tinkoff.enabled():
        await m.answer("T‑Invest API не подключён.")
        return
    days, ticker = 30, ""
    for arg in (m.text or "").split()[1:]:
        if arg.isdigit():
            days = max(1, min(int(arg), 365))
        elif TICKER_RE.match(arg.upper()):
            ticker = arg.upper()
    try:
        fills = await tk.operations_by_cursor(None)
        closed = perf.closed_for_period(fills, days, ticker)
        report = perf.summarize(closed)
        matched, actual_r = perf.idea_matches(
            closed, idea_journal.ideas, m.from_user.id)
        await m.answer(perf.format_performance(
            report, days, ticker, matched, actual_r))
    except Exception as exc:
        log.exception("не удалось построить отчёт сделок")
        await m.answer("⚠️ Не удалось получить исполнения T‑Invest. "
                       f"Повтори позже. <code>{esc(str(exc)[:160])}</code>")


@router.message(Command("riskboard"))
async def cmd_riskboard(m: Message, store: Store, tk: tinkoff.TinkoffClient,
                        idea_journal: IdeaJournal) -> None:
    if not tinkoff.enabled():
        await m.answer("T‑Invest API не подключён.")
        return
    p = store.get(m.from_user.id)
    try:
        snap = await tk.portfolio_snapshot()
    except Exception as exc:
        log.exception("не удалось получить портфель")
        await m.answer("⚠️ Портфель T‑Invest сейчас недоступен. "
                       f"<code>{esc(str(exc)[:160])}</code>")
        return
    if not snap.positions:
        await m.answer("🛡 <b>Риск‑панель</b>\nОткрытых позиций нет.")
        return
    warnings: list[str] = []
    sectors: dict[str, float] = {}
    known_risk = 0.0
    position_lines = []
    for pos in snap.positions:
        sector = pos.sector or "без сектора"
        sectors[sector] = sectors.get(sector, 0.0) + abs(pos.market_value)
        direction = 1 if pos.quantity > 0 else -1
        candidates = [x for x in idea_journal.active(pos.ticker)
                      if x.direction == direction]
        idea = max(candidates, key=lambda x: x.created_ts) if candidates else None
        idea_risk = (abs(idea.trigger - idea.stop) * abs(pos.quantity)) if idea else 0.0
        if idea_risk:
            known_risk += idea_risk
            risk_text = f"риск по идее {_rub0(idea_risk)}"
        else:
            risk_text = "нет активной идеи/стопа"
            warnings.append(f"{pos.ticker}: риск не оценён")
        side = "L" if pos.quantity > 0 else "S"
        position_lines.append(
            f"• <b>{pos.ticker}</b> {side} {abs(pos.quantity):g} шт. · "
            f"{_rub0(abs(pos.market_value))} · день {_rub0(pos.daily_pnl, True)} · {risk_text}")
    if p.daily_loss_limit_rub and snap.daily_pnl <= -p.daily_loss_limit_rub:
        warnings.insert(0, f"дневной лимит потери превышен: {_rub0(snap.daily_pnl, True)}")
    if p.max_positions and len(snap.positions) > p.max_positions:
        warnings.insert(0, f"позиций {len(snap.positions)}, лимит {p.max_positions}")
    sector_rows = []
    for sector, value in sorted(sectors.items(), key=lambda x: -x[1]):
        share = value / snap.gross_exposure * 100 if snap.gross_exposure else 0.0
        sector_rows.append(f"{esc(sector)} {share:.0f}%")
        if p.max_sector_pct and share > p.max_sector_pct:
            warnings.insert(0, f"сектор {esc(sector)}: {share:.0f}%, лимит {p.max_sector_pct:g}%")
    lines = ["🛡 <b>Риск‑панель</b>",
             f"Портфель: <b>{_rub0(snap.total_value)}</b> · позиции {_rub0(snap.gross_exposure)}",
             f"За день: <b>{_rub0(snap.daily_pnl, True)}</b>",
             f"Оценённый риск по идеям: <b>{_rub0(known_risk)}</b>",
             f"Секторы: {' · '.join(sector_rows[:5])}", ""]
    if warnings:
        lines += ["⚠️ <b>Внимание</b>"] + [f"• {x}" for x in warnings[:8]] + [""]
    lines += ["<b>Позиции</b>"] + position_lines[:10]
    lines += ["", "<i>Стоп здесь — уровень активной идеи бота, а не биржевая стоп‑заявка.</i>"]
    await m.answer("\n".join(lines))


@router.message(Command("quiethours"))
async def cmd_quiethours(m: Message, store: Store) -> None:
    args = (m.text or "").split()[1:]
    p = store.get(m.from_user.id)
    if args and args[0].lower() == "off":
        p.quiet_from = p.quiet_to = -1
        store.save()
        await m.answer("🔔 Тихие часы выключены.")
        return
    if len(args) == 2 and args[0].isdigit() and args[1].isdigit():
        a, b_ = int(args[0]), int(args[1])
        if 0 <= a <= 23 and 0 <= b_ <= 23:
            p.quiet_from, p.quiet_to = a, b_
            store.save()
            await m.answer(f"🌙 Тихие часы: с {a:02d}:00 до {b_:02d}:00 МСК — "
                           "ни алертов, ни сигналов, ни сводок.")
            return
    state = (f"с {p.quiet_from:02d}:00 до {p.quiet_to:02d}:00 МСК"
             if p.quiet_from >= 0 else "выключены")
    await m.answer(f"Тихие часы сейчас: {state}.\n"
                   "Задать: /quiethours 23 9 · выключить: /quiethours off")


@router.message(Command("backtest"))
async def cmd_backtest(m: Message, sess: aiohttp.ClientSession,
                       tk: tinkoff.TinkoffClient) -> None:
    """Прогнать детекторы ленты по последнему часу (всё, что отдаёт T-Invest)."""
    args = (m.text or "").split()[1:]
    if not tinkoff.enabled():
        await m.answer(NO_TK); return
    if not args:
        await m.answer("Использование: /backtest SBER — прогон детекторов по ленте за последний час"); return
    t = args[0].upper()
    try:
        inst = await tk.instrument(t)
        if inst is None:
            await m.answer(f"❌ {esc(t)} — нет на TQBR"); return
        info = await moex.get_security_info(sess, t)
        dec = info.decimals if info else 2
        trades = await tk.last_trades(inst, minutes=60)
    except Exception as e:
        await m.answer(f"⚠️ {esc(e)}"); return
    if len(trades) < 20:
        await m.answer(f"🧪 {t}: за последний час всего {len(trades)} сделок — торгов нет."); return
    # скользящее окно 10 мин с шагом 1 мин, как это делает монитор
    from datetime import timedelta as _td
    base = tape.Baseline()
    found: dict[str, tape.Signal] = {}
    t0, t1 = trades[0].ts, trades[-1].ts
    cur = t0 + _td(minutes=10)
    while cur <= t1:
        win = [x for x in trades if cur - _td(minutes=10) <= x.ts <= cur]
        base.update(win, inst.lot)
        for s in tape.analyze_trades(t, win, inst.lot, dec, base):
            found.setdefault(s.key, s)
        cur += _td(minutes=1)
    if not found:
        await m.answer(f"🧪 <b>{t}</b>: {len(trades)} сделок за {(t1 - t0).seconds // 60} мин — "
                       "ни один детектор не сработал. Пороги для этой бумаги, возможно, высоки."); return
    from collections import Counter
    cnt = Counter(s.kind for s in found.values())
    from journal import KIND_EMOJI, KIND_NAME
    summary = " · ".join(f"{KIND_EMOJI.get(k, '')} {KIND_NAME.get(k, k)} ×{v}" for k, v in cnt.most_common())
    lines = [f"🧪 <b>Бэктест {t}</b> · {len(trades)} сделок за {(t1 - t0).seconds // 60} мин\n{summary}\n"]
    for s in list(found.values())[:6]:
        lines.append(s.text)
    if len(found) > 6:
        lines.append(f"… и ещё {len(found) - 6}")
    await m.answer("\n\n".join(lines))


@router.message(Command("news"))
async def cmd_news(m: Message, sess: aiohttp.ClientSession, newsmon: NewsMonitor) -> None:
    """Статус парсера + последние релевантные новости прямо сейчас (в личку)."""
    args = (m.text or "").split()[1:]
    if not NEWS_CHANNEL:
        await m.answer("Канал новостей не настроен: задай переменную NEWS_CHANNEL "
                       "(@username канала или его id вида -100…), бот должен быть админом.")
        return
    from news import classify, format_item, is_relevant, SOURCES
    from keyboards import news_kb
    items = await newsmon.fetch_all(sess)
    watch = newsmon.watch_dict()
    rel = []
    for it in items:
        classify(it, watch)
        if is_relevant(it, "all" if args and args[0] == "all" else newsmon.mode):
            rel.append(it)
    ok = len({i.source_id for i in items})
    head = (f"📰 Источники: {ok}/{len(SOURCES)} отвечают · всего {len(items)} новостей · "
            f"релевантных {len(rel)} · канал {esc(NEWS_CHANNEL)}")
    await m.answer(head)
    for it in rel[-3:]:
        await m.answer(format_item(it), reply_markup=news_kb(it.tickers),
                       disable_web_page_preview=True)


@router.message(Command("stats"))
async def cmd_stats(m: Message, journal: Journal) -> None:
    args = (m.text or "").split()[1:]
    days, ticker = 7, None
    for a in args:
        if a.isdigit():
            days = max(1, min(int(a), 14))
        elif TICKER_RE.match(a.upper()):
            ticker = a.upper()
    try:
        text = journal.stats(m.from_user.id, days, ticker)
    except Exception as e:
        log.exception("stats")
        await m.answer(f"⚠️ Не удалось собрать статистику: <code>{esc(e)}</code>"); return
    for chunk in _split_html(text):
        await m.answer(chunk)


def _split_html(text: str, limit: int = 3900) -> list[str]:
    """Разбить длинный ответ по строкам, не ломая блоки <pre>."""
    if len(text) <= limit:
        return [text]
    out, cur, in_pre = [], "", False
    for line in text.split("\n"):
        if len(cur) + len(line) + 1 + (6 if in_pre else 0) > limit:
            out.append(cur + ("</pre>" if in_pre else ""))
            cur = ("<pre>" if in_pre else "")
        cur += ("\n" if cur and not cur.endswith("<pre>") else "") + line
        if "<pre>" in line:
            in_pre = True
        if "</pre>" in line:
            in_pre = False
    if cur:
        out.append(cur)
    return out


@router.message(Command("mutes"))
async def cmd_mutes(m: Message, journal: Journal, store: Store) -> None:
    """Какие пары «бумага × тип сигнала» сейчас отключены авто-фильтром."""
    prof = store.get(m.from_user.id)
    await m.answer(journal.mutes_text(prof.watchlist))


@router.callback_query(F.data.startswith("book:"))
async def cb_book(c: CallbackQuery, sess: aiohttp.ClientSession, tk: tinkoff.TinkoffClient) -> None:
    parts = c.data.split(":")
    t = parts[1]
    await c.answer("Загружаю стакан…")
    if not tinkoff.enabled():
        await c.message.answer(NO_TK); return
    try:
        text = await _book_text(sess, tk, t)
    except Exception as e:
        log.exception("book %s", t); text = f"Не удалось получить стакан {t}: {esc(e)}"
    chat_id, reply_to = _reply_ctx(c)
    if len(parts) > 2 and parts[2] == "r":
        try:
            await c.message.edit_text(text, reply_markup=book_kb(t)); return
        except TelegramBadRequest as e:
            if "not modified" in str(e): return
    await c.bot.send_message(chat_id, text, reply_markup=book_kb(t),
                             reply_to_message_id=reply_to)


@router.callback_query(F.data.startswith("tape:"))
async def cb_tape(c: CallbackQuery, sess: aiohttp.ClientSession, tk: tinkoff.TinkoffClient) -> None:
    parts = c.data.split(":")
    t = parts[1]
    await c.answer("Загружаю ленту…")
    if not tinkoff.enabled():
        await c.message.answer(NO_TK); return
    try:
        text = await _tape_text(sess, tk, t)
    except Exception as e:
        log.exception("tape %s", t); text = f"Не удалось получить ленту {t}: {esc(e)}"
    chat_id, reply_to = _reply_ctx(c)
    if len(parts) > 2 and parts[2] == "r":
        try:
            await c.message.edit_text(text, reply_markup=tape_kb(t)); return
        except TelegramBadRequest as e:
            if "not modified" in str(e): return
    await c.bot.send_message(chat_id, text, reply_markup=tape_kb(t),
                             reply_to_message_id=reply_to)


@router.callback_query(F.data == "flow:off")
async def cb_flow_off(c: CallbackQuery, store: Store) -> None:
    p = store.get(c.from_user.id)
    p.flow_alerts = False
    store.save()
    await c.answer("Сигналы ленты выключены")
    await c.message.answer("🔕 Сигналы ленты/стакана выключены. Включить: /flow on")


@router.callback_query(F.data.startswith("idea:"))
async def cb_idea(c: CallbackQuery, idea_journal: IdeaJournal, store: Store) -> None:
    _, action, idea_id = c.data.split(":", 2)
    idea = idea_journal.find(idea_id)
    delivery = idea.delivery(c.from_user.id) if idea else None
    if idea is None or delivery is None:
        await c.answer("Идея не найдена", show_alert=True)
        return
    if action in ("take", "skip"):
        idea_journal.set_decision(idea_id, c.from_user.id,
                                  "taken" if action == "take" else "skipped")
        await c.answer("Бумажная сделка записана · /paperstats"
                       if action == "take" else "Отмечено: пропустил")
        return
    if action == "cancel":
        if idea.status not in ("prepared", "active"):
            await c.answer("Идея уже закрыта", show_alert=True)
            return
        idea.status = "cancelled"
        idea.closed_ts = datetime.now().timestamp()
        idea.close_reason = "отменена вручную"
        idea_journal.save()
        await c.answer("Идея отменена")
        try:
            await c.message.edit_text(card(idea, store.get(c.from_user.id).risk_rub),
                                      reply_markup=idea_kb(idea.id, idea.ticker, idea.status))
        except TelegramBadRequest:
            pass


# ------------------------------------------------------------- callbacks

@router.callback_query(F.data == "chart:close")
async def cb_chart_close(c: CallbackQuery) -> None:
    await c.answer()
    _chart_msg.pop(c.message.chat.id, None)
    try:
        await c.message.delete()
    except Exception:
        pass


@router.callback_query(F.data == "msg:close")
async def cb_msg_close(c: CallbackQuery) -> None:
    await c.answer()
    try:
        await c.message.delete()
    except Exception:
        pass


def _reply_ctx(c: CallbackQuery) -> tuple[int, int | None]:
    """Куда отвечать на нажатие: (chat_id, reply_to_message_id).

    Если кнопка под новостью (есть #ТИКЕР в тексте) или пост в канале —
    отвечаем цитатой на это сообщение, чтобы ответ был привязан к новости.
    Под графиком/стаканом в личке — обычное поведение (без цитаты).
    """
    m = c.message
    if m is None:
        return c.from_user.id, None
    is_news = bool(m.text and "#" in m.text and "Источник" in m.text)
    if m.chat.type != "private" or is_news:
        return m.chat.id, m.message_id
    return m.chat.id, None


@router.callback_query(F.data.startswith("chart:"))
async def cb_chart(c: CallbackQuery, store: Store, sess: aiohttp.ClientSession,
                   tk: tinkoff.TinkoffClient, flow: FlowMonitor) -> None:
    parts = c.data.split(":")
    t, period = parts[1], (parts[2] if len(parts) > 2 else charts.DEFAULT_PERIOD)
    if c.message and c.message.photo:
        # кнопка под самим графиком: заменяем картинку на месте
        chat_id, reply_to, current = c.message.chat.id, None, c.message
    else:
        chat_id, reply_to = _reply_ctx(c)
        current = None
    await c.answer("Строю график…")
    try:
        err = await show_chart(c.bot, chat_id, sess, store, t, period,
                               current=current, tk=tk, reply_to=reply_to, flow=flow)
    except Exception as e:
        log.exception("график %s", t)
        err = f"⚠️ Не удалось построить график {esc(t)}:\n<code>{esc(e)}</code>"
    if err:
        try:
            await c.bot.send_message(chat_id, err, reply_to_message_id=reply_to)
        except Exception:
            log.exception("chart error notify")


@router.callback_query(F.data == "refresh")
async def cb_refresh(c: CallbackQuery, store: Store, sess: aiohttp.ClientSession,
                     tk: tinkoff.TinkoffClient) -> None:
    await c.answer("Обновляю…")
    prof = store.get(c.from_user.id)
    text = await _list(c, store, sess, tk)
    try:
        await c.message.edit_text(text, reply_markup=report_kb(prof.watchlist))
    except TelegramBadRequest as e:
        if "not modified" not in str(e):
            await c.message.answer(text, reply_markup=report_kb(prof.watchlist))


@router.callback_query(F.data == "settings")
async def cb_settings(c: CallbackQuery, store: Store) -> None:
    await c.answer()
    await c.message.answer(_help_text(store, c.from_user.id))


@router.callback_query(F.data.startswith("unwatch:"))
async def cb_unwatch(c: CallbackQuery, store: Store) -> None:
    t = c.data.split(":", 1)[1]
    prof = store.get(c.from_user.id)
    if t in prof.watchlist:
        prof.watchlist.remove(t)
        store.save()
        await c.answer(f"{t} убран из списка")
        await c.message.answer(f"🗑 <b>{t}</b> — больше не слежу.\n"
                               f"Следим за: {', '.join(prof.watchlist) or '—'}")
    else:
        await c.answer(f"{t} уже не в списке")
    try:
        await c.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass


# ----------------------------------------------------------------- канал

@router.channel_post()
async def on_channel_post(m: Message) -> None:
    """Помогает узнать id канала: бот пишет его в лог при любом посте."""
    log.info("канал: id=%s title=%r — используй NEWS_CHANNEL=%s",
             m.chat.id, m.chat.title, m.chat.id)


@router.my_chat_member()
async def on_added(ev) -> None:
    log.info("бота добавили/изменили в чате id=%s (%s) статус=%s",
             ev.chat.id, ev.chat.title or ev.chat.type, ev.new_chat_member.status)


# ----------------------------------------------------------------- fallback

# -------------------------------------------------------------------- меню

BOT_COMMANDS = [
    ("version", "Номер запущенной сборки"),
    ("diag", "Диагностика версии и источников"),
    ("edge", "Проверка торгового преимущества — /edge 180"),
    ("terminal", "Открыть StockBot Terminal (Mini App)"),
    ("sslcheck", "Проверка TLS Мосбиржи (OWNER_ID)"),
    ("list", "Мои бумаги и цены"),
    ("screener", "Скринер: что двигается — /screener 15m|vol"),
    ("market", "Рынок сейчас: IMOEX, RTS, валюта, Brent"),
    ("calendar", "Календарь: дивиденды, ЦБ, отчётности — /calendar 14"),
    ("event", "Добавить/удалить событие — /event add SBER 2026-11-05 МСФО"),
    ("ideas", "Торговые идеи и их статистика — /ideas 30"),
    ("marketideas", "Идеи всего скринера — /marketideas on|off"),
    ("marketstats", "Статистика отдельного рыночного пилота"),
    ("mlstats", "ML-коллектор: сколько обучающих примеров"),
    ("mllab", "ML-лаборатория: алгоритм против обученной модели"),
    ("mlexport", "Экспорт датасета ML (только владелец)"),
    ("bounce", "Бумажные отскоки от локального минимума"),
    ("bouncestats", "Статистика отскоков в % — /bouncestats 30"),
    ("paperstats", "Бумажные сделки по кнопке «Взял»"),
    ("risk", "Риск на идею и расчёт лотов — /risk 1000"),
    ("performance", "Реальные закрытые сделки — /performance 30"),
    ("riskboard", "Позиции, P/L и лимиты риска"),
    ("limits", "Задать торговые лимиты"),
    ("why", "Почему есть/нет идеи — /why SBER"),
    ("plan", "План по активной идее — /plan SBER"),
    ("dayresult", "Сделки, P/L и идеи за сегодня"),
    ("clusters", "Кластеры объёма — /clusters SBER 1h"),
    ("chart", "Свечной график — /chart SBER 5m"),
    ("book", "Стакан — /book SBER"),
    ("tape", "Лента сделок — /tape SBER"),
    ("watch", "Добавить бумаги — /watch SBER GAZP"),
    ("unwatch", "Убрать бумагу"),
    ("stats", "Точность сигналов — /stats 7"),
    ("mutes", "Авто-фильтр: какие сигналы отключены"),
    ("news", "Новости: статус и последние"),
    ("flow", "Сигналы роботов вкл/выкл — /flow on|off"),
    ("alert", "Реальный интервал от прошлого алерта — /alert 0.5"),
    ("report", "Сводка каждые N мин — /report 60"),
    ("quiethours", "Тихие часы — /quiethours 23 9"),
    ("backtest", "Прогнать детекторы за час — /backtest SBER"),
    ("clear", "Удалить сообщения бота в чате"),
    ("autoclear", "Ежедневная очистка — /autoclear 3|off"),
    ("cscalp", "Открыть в CScalp (мостик)"),
    ("settings", "Мои настройки"),
    ("help", "Справка по всем командам"),
]


async def setup_menu(bot: Bot) -> bool:
    """Синяя кнопка «Меню» слева от поля ввода: список команд с подсказками.
    Задаётся через API, BotFather не нужен."""
    try:
        commands = [BotCommand(command=c, description=d[:256]) for c, d in BOT_COMMANDS]
        # Telegram может хранить отдельные списки для языка и приватных чатов.
        # Обновляем все варианты, которые видит личный бот, чтобы старое меню
        # BotFather не перекрывало актуальные команды приложения.
        scopes = (BotCommandScopeDefault(), BotCommandScopeAllPrivateChats())
        for scope in scopes:
            for language_code in (None, "ru"):
                await bot.set_my_commands(commands, scope=scope,
                                          language_code=language_code)
        log.info("меню команд обновлено (%d команд, default/private, default/ru)",
                 len(BOT_COMMANDS))
        return True
    except Exception:
        log.exception("не удалось задать меню команд")
        return False


async def keep_menu_current(bot: Bot, initial_ok: bool) -> None:
    """Повторить установку меню после временного сбоя Telegram API."""
    delay = 6 * 60 * 60 if initial_ok else 30
    while True:
        await asyncio.sleep(delay)
        delay = 6 * 60 * 60 if await setup_menu(bot) else 60


def main_kb(watchlist: list[str]) -> ReplyKeyboardMarkup:
    """Постоянная клавиатура под полем ввода: частые действия одним нажатием."""
    rows = [[KeyboardButton(text="📋 Список"), KeyboardButton(text="🧠 Почему?"),
             KeyboardButton(text="🧮 Кластеры")],
            [KeyboardButton(text="📈 График"), KeyboardButton(text="📚 Стакан"),
             KeyboardButton(text="🧾 Лента")],
            [KeyboardButton(text="🔎 Скринер"), KeyboardButton(text="💡 Идеи"),
             KeyboardButton(text="🌱 Отскоки")],
            [KeyboardButton(text="📊 Статистика"),
             KeyboardButton(text="📰 Новости"), KeyboardButton(text="⚙️ Настройки")]]
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True,
                               input_field_placeholder="Тикер или команда…")


# кнопка → команда; для команд с тикером бот спросит бумагу, если в списке их больше одной
MENU_MAP = {
    "📋 Список": "list", "🧠 Почему?": "why", "🧮 Кластеры": "clusters",
    "📈 График": "chart", "📚 Стакан": "book", "🧾 Лента": "tape",
    "📊 Статистика": "stats", "📰 Новости": "news", "⚙️ Настройки": "settings",
    "🔎 Скринер": "screener", "💡 Идеи": "ideas", "🌱 Отскоки": "bounce",
}
NEEDS_TICKER = {"why", "clusters", "chart", "book", "tape"}


@router.message(F.text == "🎯 Сетап")
async def legacy_setup_button(m: Message, store: Store) -> None:
    """Replace Telegram's cached old reply keyboard after the upgrade."""
    await m.answer("Ручной «Сетап» убран. Контекст идеи: /why SBER · план: /plan SBER",
                   reply_markup=main_kb(store.get(m.from_user.id).watchlist))


def ticker_pick_kb(cmd: str, tickers: list[str]):
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
    rows, row = [], []
    for t in tickers:
        row.append(InlineKeyboardButton(text=t, callback_data=f"pick:{cmd}:{t}"))
        if len(row) == 4:
            rows.append(row); row = []
    if row:
        rows.append(row)
    return InlineKeyboardMarkup(inline_keyboard=rows)


@router.message(F.text.in_(MENU_MAP.keys()))
async def menu_button(m: Message, store: Store, **kw) -> None:
    cmd = MENU_MAP[m.text]
    prof = store.get(m.from_user.id)
    if cmd in NEEDS_TICKER:
        wl = prof.watchlist
        if not wl:
            await m.answer("Список пуст — добавь бумаги: /watch SBER GAZP"); return
        if len(wl) > 1:
            await m.answer(f"Какую бумагу? (/{cmd})", reply_markup=ticker_pick_kb(cmd, wl)); return
        m = m.model_copy(update={"text": f"/{cmd} {wl[0]}"})
    else:
        m = m.model_copy(update={"text": f"/{cmd}"})
    await _dispatch(m, store=store, **kw)


@router.callback_query(F.data.startswith("pick:"))
async def cb_pick(c: CallbackQuery, store: Store, **kw) -> None:
    _, cmd, t = c.data.split(":")
    await c.answer()
    try:
        await c.message.delete()
    except Exception:
        pass
    m = c.message.model_copy(update={"text": f"/{cmd} {t}", "from_user": c.from_user})
    await _dispatch(m, store=store, **kw)


async def _dispatch(m: Message, **kw) -> None:
    """Вызвать обработчик команды напрямую (кнопка меню / выбор тикера)."""
    handlers = {
        "list": cmd_list, "clusters": cmd_clusters, "chart": cmd_chart,
        "book": cmd_book, "tape": cmd_tape, "stats": cmd_stats, "mutes": cmd_mutes, "news": cmd_news,
        "settings": cmd_settings, "screener": cmd_screener, "ideas": cmd_ideas,
        "why": cmd_why,
    }
    cmd = m.text.split()[0].lstrip("/")
    fn = handlers.get(cmd)
    if fn is None:
        log.error("_dispatch: нет обработчика для %r", cmd)
        await m.answer(f"⚠️ Кнопка «{esc(cmd)}» пока не подключена.")
        return
    import inspect
    params = inspect.signature(fn).parameters
    args = {k: v for k, v in kw.items() if k in params}
    await fn(m, **args)


@router.message()
async def fallback(m: Message, store: Store, sess: aiohttp.ClientSession) -> None:
    """Обычный текст: если похоже на тикер — добавляем в список."""
    if m.text and TICKER_RE.match(m.text.strip().upper()):
        await m.answer(await _watch(m, store, sess, [m.text.strip()]))
        return
    await m.answer("Не понял 🙂 По командам — /help")


# -------------------------------------------------------------------- main

async def health_check(bot: Bot) -> None:
    """Контроль связи с Telegram API.

    В нестабильных сетях (песочницы, VPN) long polling может «зависнуть»:
    соединение молча умирает, и бот перестаёт отвечать на несколько минут.
    Раз в 45 c проверяем API; два последовательных сбоя — роняем процесс,
    watchdog (run.sh) поднимет его заново за пару секунд.
    """
    await asyncio.sleep(30)
    fails = 0
    while True:
        try:
            await asyncio.wait_for(bot.get_me(), timeout=20)
            fails = 0
        except Exception:
            fails += 1
            log.warning("health check: Telegram API недоступен (сбой %s/2)", fails)
            if fails >= 2:
                log.error("health check: связь с Telegram потеряна — рестарт процесса")
                os._exit(3)
        await asyncio.sleep(45)


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    )
    if not BOT_TOKEN:
        sys.exit(
            "BOT_TOKEN не задан. Получи токен у @BotFather и передай так:\n"
            "  export BOT_TOKEN='123456:ABC...'\n"
            "или положи в файл .env:  BOT_TOKEN=123456:ABC..."
        )
    log.info("StockBot build %s starting", BUILD_VERSION)

    bot = Bot(token=BOT_TOKEN,
              default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    sent = cleaner.SentLog(os.path.join(os.path.dirname(DATA_FILE) or ".", "sent.json"))
    bot.session.middleware(cleaner.TrackOutgoing(sent))
    dp = Dispatcher()
    dp.include_router(router)
    store = Store(DATA_FILE)
    tk = tinkoff.TinkoffClient()
    monitor = Monitor(bot, store, tk if tinkoff.enabled() else None)
    journal = Journal(os.path.join(os.path.dirname(DATA_FILE) or ".", "signals.json"))
    idea_journal = IdeaJournal(os.path.join(os.path.dirname(DATA_FILE) or ".", "ideas.json"))
    bounce_journal = bnc.BounceJournal(
        os.path.join(os.path.dirname(DATA_FILE) or ".", "bounce_ideas.json"))
    cstore = clu.ClusterStore(os.path.join(os.path.dirname(DATA_FILE) or ".", "clusters.json"))
    flow = FlowMonitor(bot, store, tk, journal, cstore, idea_journal, bounce_journal)
    newsmon = NewsMonitor(bot, store,
                          os.path.join(os.path.dirname(DATA_FILE) or ".", "news_seen.json"),
                          mode=os.getenv("NEWS_MODE", "stocks"))
    scr = scrmod.Screener(tk, os.path.dirname(DATA_FILE) or ".")
    cal = evmod.Calendar(os.path.join(os.path.dirname(DATA_FILE) or ".", "events.json"),
                         tk if tinkoff.enabled() else None)
    flow.screener, flow.newsmon, flow.calendar = scr, newsmon, cal

    async def amain() -> None:
        session = aiohttp.ClientSession(
            headers={"User-Agent": "moex-stockbot/1.0"},
            timeout=ClientTimeout(total=20),
        )
        # Сначала публикуем команды. Тяжёлый прогрев скринера и рыночного
        # потока не должен отнимать соединения в момент запуска бота.
        menu_ok = await setup_menu(bot)
        menu_task = asyncio.create_task(keep_menu_current(bot, menu_ok))
        monitor_task = asyncio.create_task(monitor.run(session))
        flow_task = asyncio.create_task(flow.run(session))
        news_task = asyncio.create_task(newsmon.run(session))
        health_task = asyncio.create_task(health_check(bot))
        clean_task = asyncio.create_task(cleaner.run_daily(bot, sent, store, moex.now_msk))
        scr_task = asyncio.create_task(scr.run(session)) if tinkoff.enabled() else None
        market.set_client(tk if tinkoff.enabled() else None)
        cal_task = asyncio.create_task(cal.run_reminders(bot, store, esc))
        csq = cscalp.CScalpQueue()
        runner = await csq.start() if (cscalp.enabled() and cscalp.HTTP_MODE) else None
        web_runner = None
        try:
            # One Telegram polling process + optional HTTP server in the same event loop.
            # Bothost reverse proxy uses PORT; MINIAPP_ENABLE defaults to OFF.
            if os.getenv("MINIAPP_ENABLE", "").strip() == "1":
                from aiohttp import web
                from miniapp.server import create_app
                miniapp = create_app(
                    bot_token=BOT_TOKEN,
                    journal_path=os.path.join(os.path.dirname(DATA_FILE) or ".", "ideas.json"),
                    screener=scr,
                )
                web_runner = web.AppRunner(miniapp, access_log=None)
                await web_runner.setup()
                site = web.TCPSite(web_runner, host="0.0.0.0",
                                   port=int(os.getenv("PORT", "3000")))
                await site.start()
                log.info("StockBot Terminal HTTP listening on port %s", os.getenv("PORT", "3000"))
            await dp.start_polling(bot, store=store, sess=session, tk=tk,
                                   journal=journal, newsmon=newsmon, cstore=cstore, flow=flow,
                                   idea_journal=idea_journal, bounce_journal=bounce_journal,
                                   csq=csq, sent=sent, scr=scr, cal=cal)
        finally:
            if web_runner is not None:
                await web_runner.cleanup()
            menu_task.cancel()
            cal_task.cancel()
            cstore.save(force=True)
            clean_task.cancel()
            if scr_task:
                scr_task.cancel()
            sent.save()
            if runner is not None:
                await runner.cleanup()
            monitor_task.cancel()
            flow_task.cancel()
            flow.close()
            news_task.cancel()
            health_task.cancel()
            await tk.close()
            await session.close()
            await bot.session.close()

    try:
        asyncio.run(amain())
    except (KeyboardInterrupt, SystemExit):
        print("Остановлено.")


if __name__ == "__main__":
    main()
