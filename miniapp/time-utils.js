/* StockBot diary time conversion: exact Moscow wall-clock time, independent of browser timezone. */
(function(root) {
  "use strict";
  const MSK_OFFSET_MS = 3 * 60 * 60 * 1000;
  const pad = number => String(number).padStart(2, "0");

  function toMskParts(epochSeconds) {
    if (epochSeconds == null || epochSeconds === "") return null;
    const value = Number(epochSeconds);
    if (!Number.isFinite(value) || value <= 0) return null;
    const d = new Date(value * 1000 + MSK_OFFSET_MS);
    if (Number.isNaN(d.getTime())) return null;
    return {
      date: d.getUTCFullYear() + "-" + pad(d.getUTCMonth() + 1) + "-" + pad(d.getUTCDate()),
      hour: pad(d.getUTCHours()),
      minute: pad(d.getUTCMinutes()),
    };
  }

  function fromMskParts(date, hour, minute) {
    const d = String(date || "");
    const h = String(hour ?? "");
    const m = String(minute ?? "");
    if (!d && !h && !m) return null;
    if (!d) throw new Error("Сначала выбери дату.");
    if (!h || !m) throw new Error("Выбери часы и минуты.");
    const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(d);
    if (!match || !/^\d{2}$/.test(h) || !/^\d{2}$/.test(m)) {
      throw new Error("Проверь дату и время.");
    }
    const year = +match[1], month = +match[2], day = +match[3], hours = +h, minutes = +m;
    if (month < 1 || month > 12 || day < 1 || day > 31 || hours > 23 || minutes > 59) {
      throw new Error("Проверь дату и время.");
    }
    const utc = Date.UTC(year, month - 1, day, hours - 3, minutes, 0, 0);
    const parts = toMskParts(utc / 1000);
    if (!parts || parts.date !== d || parts.hour !== h || parts.minute !== m) {
      throw new Error("Такой даты или времени не существует.");
    }
    return Math.floor(utc / 1000);
  }

  function shiftMinutes(date, hour, minute, delta) {
    const epoch = fromMskParts(date, hour, minute);
    if (epoch === null) return null;
    if (!Number.isInteger(delta)) throw new Error("Неверное изменение времени.");
    return toMskParts(epoch + delta * 60);
  }

  const api = { toMskParts, fromMskParts, shiftMinutes };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  if (root) root.StockBotTime = api;
})(typeof window !== "undefined" ? window : null);
