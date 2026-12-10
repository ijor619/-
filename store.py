"""Хранилище настроек пользователей (JSON-файл, синхронно — данные крохотные)."""
from __future__ import annotations

import json
import os
from typing import Dict, Iterator


class UserProfile:
    __slots__ = ("watchlist", "threshold_pct", "cooldown_min",
                 "report_min", "last_report_ts", "flow_alerts", "quiet_from", "quiet_to",
                 "clear_hour", "idea_alerts", "raw_flow_alerts", "risk_rub",
                 "idea_min_conf", "daily_loss_limit_rub", "max_positions",
                 "max_sector_pct", "bounce_alerts", "idea_market_alerts", "idea_market_started_ts")

    def __init__(self) -> None:
        self.watchlist: list[str] = []      # тикеры в верхнем регистре
        self.threshold_pct: float = 5.0     # сдвиг дневного % от прошлого алерта
        self.cooldown_min: float = 30.0     # пауза между повторными алертами, мин
        self.report_min: float = 60.0       # период сводки, мин (0 = выкл)
        self.last_report_ts: float = 0.0    # unix-время последней сводки
        self.flow_alerts: bool = True       # сигналы по ленте/стакану (роботы)
        self.idea_alerts: bool = True       # торговые идеи со входом/стопом/целью
        self.idea_market_alerts: bool = False  # opt-in: идеи вне watchlist
        self.idea_market_started_ts: float = 0.0  # independent prospective market sample
        self.bounce_alerts: bool = True     # отдельные бумажные отскоки от локального минимума
        self.raw_flow_alerts: bool = False  # сырые киты/стены — по умолчанию только контекст
        self.risk_rub: float = 0.0          # риск на идею, ₽; 0 = не считать размер
        self.idea_min_conf: int = 65        # минимальная оценка идеи
        self.daily_loss_limit_rub: float = 0.0  # 0 = лимит выключен
        self.max_positions: int = 0             # 0 = лимит выключен
        self.max_sector_pct: float = 0.0        # 0 = лимит выключен
        self.quiet_from: int = -1           # тихие часы, час МСК начала (-1 = выкл)
        self.quiet_to: int = -1             # час МСК окончания
        self.clear_hour: int = 3            # автоочистка чата, час МСК (-1 = выкл)

    def to_dict(self) -> dict:
        return {
            "watchlist": self.watchlist,
            "threshold_pct": self.threshold_pct,
            "cooldown_min": self.cooldown_min,
            "report_min": self.report_min,
            "last_report_ts": self.last_report_ts,
            "flow_alerts": self.flow_alerts,
            "idea_alerts": self.idea_alerts,
            "idea_market_alerts": self.idea_market_alerts,
            "idea_market_started_ts": self.idea_market_started_ts,
            "bounce_alerts": self.bounce_alerts,
            "raw_flow_alerts": self.raw_flow_alerts,
            "risk_rub": self.risk_rub,
            "idea_min_conf": self.idea_min_conf,
            "daily_loss_limit_rub": self.daily_loss_limit_rub,
            "max_positions": self.max_positions,
            "max_sector_pct": self.max_sector_pct,
            "quiet_from": self.quiet_from,
            "quiet_to": self.quiet_to,
            "clear_hour": self.clear_hour,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "UserProfile":
        p = cls()
        p.watchlist = [str(t).upper() for t in d.get("watchlist", [])]
        p.threshold_pct = float(d.get("threshold_pct", p.threshold_pct))
        p.cooldown_min = float(d.get("cooldown_min", p.cooldown_min))
        p.report_min = float(d.get("report_min", p.report_min))
        p.last_report_ts = float(d.get("last_report_ts", 0.0))
        p.flow_alerts = bool(d.get("flow_alerts", True))
        p.idea_alerts = bool(d.get("idea_alerts", True))
        p.idea_market_alerts = d.get("idea_market_alerts") is True
        p.idea_market_started_ts = max(0.0, float(d.get("idea_market_started_ts", 0.0)))
        p.bounce_alerts = bool(d.get("bounce_alerts", True))
        p.raw_flow_alerts = bool(d.get("raw_flow_alerts", False))
        p.risk_rub = max(0.0, float(d.get("risk_rub", 0.0)))
        p.idea_min_conf = max(40, min(90, int(d.get("idea_min_conf", 65))))
        p.daily_loss_limit_rub = max(
            0.0, min(10_000_000.0, float(d.get("daily_loss_limit_rub", 0.0))))
        p.max_positions = max(0, min(100, int(d.get("max_positions", 0))))
        p.max_sector_pct = max(
            0.0, min(100.0, float(d.get("max_sector_pct", 0.0))))
        p.quiet_from = int(d.get("quiet_from", -1))
        p.quiet_to = int(d.get("quiet_to", -1))
        p.clear_hour = int(d.get("clear_hour", 3))
        return p

    def is_quiet(self, hour_msk: int) -> bool:
        """Попадает ли час в тихий интервал (поддерживает переход через полночь)."""
        a, b = self.quiet_from, self.quiet_to
        if a < 0 or b < 0 or a == b:
            return False
        return a <= hour_msk < b if a < b else (hour_msk >= a or hour_msk < b)


class Store:
    def __init__(self, path: str) -> None:
        self.path = path
        self._users: Dict[int, UserProfile] = {}
        self.load()

    def load(self) -> None:
        source = self.path
        # Совместимость со старыми деплоями, где users.json лежал в корне.
        # После первого сохранения данные окажутся в новом data/users.json.
        if not os.path.exists(source) and source != "users.json" and os.path.exists("users.json"):
            source = "users.json"
        try:
            with open(source, encoding="utf-8") as f:
                raw = json.load(f)
        except (FileNotFoundError, json.JSONDecodeError):
            return
        for uid, d in raw.items():
            try:
                self._users[int(uid)] = UserProfile.from_dict(d)
            except (TypeError, ValueError):
                continue
        if source != self.path and self._users:
            self.save()

    def save(self) -> None:
        d = os.path.dirname(self.path)
        if d:
            os.makedirs(d, exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({str(k): v.to_dict() for k, v in self._users.items()},
                      f, ensure_ascii=False, indent=2)
        os.replace(tmp, self.path)

    def get(self, user_id: int) -> UserProfile:
        if user_id not in self._users:
            self._users[user_id] = UserProfile()
        return self._users[user_id]

    def all(self) -> Iterator[tuple[int, UserProfile]]:
        return list(self._users.items())
