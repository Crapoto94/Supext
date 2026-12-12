"""Historique des KPI : base locale SQLite de taille fixe (type « tampon circulaire »).

Chaque série (un KPI, ou un chiffre de son détail) est stockée à trois résolutions.
Une mesure tombe dans un « seau » de temps ; son emplacement (slot) est le numéro du
seau modulo la capacité du niveau. Un nouveau seau écrase donc le plus ancien du même
emplacement : le nombre de lignes ne dépasse jamais séries × somme des capacités, et la
taille du fichier est bornée (plafond de pages SQLite en plus). Rien à purger.

    niveau  seau    capacité   profondeur
    fin     10 min  1008       7 jours
    moyen   2 h     840        70 jours
    long    1 jour  400        13 mois
"""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Iterable

log = logging.getLogger("supext.kpi_history")

# (nom, durée d'un seau en secondes, nombre de seaux)
LEVELS: tuple[tuple[str, int, int], ...] = (("fin", 600, 1008), ("moyen", 7200, 840), ("long", 86400, 400))
# Période demandée -> (niveau, durée affichée en secondes)
RANGES: dict[str, tuple[int, int]] = {"4h": (0, 4 * 3600), "24h": (0, 86400), "7j": (0, 7 * 86400), "30j": (1, 30 * 86400),
                                      "90j": (1, 70 * 86400), "1an": (2, 365 * 86400)}
MAX_SERIES = 400
MAX_BYTES = 96 * 1024 * 1024  # plafond dur du fichier

_SCHEMA = """
CREATE TABLE IF NOT EXISTS series (
  id INTEGER PRIMARY KEY, source TEXT NOT NULL, key TEXT NOT NULL, metric TEXT NOT NULL,
  UNIQUE (source, key, metric));
CREATE TABLE IF NOT EXISTS pt (
  sid INTEGER NOT NULL, lvl INTEGER NOT NULL, slot INTEGER NOT NULL, bucket INTEGER NOT NULL,
  sev INTEGER NOT NULL, last REAL, vmin REAL, vmax REAL, n INTEGER NOT NULL, total REAL,
  PRIMARY KEY (sid, lvl, slot)) WITHOUT ROWID;
"""

_UPSERT = """
INSERT INTO pt (sid, lvl, slot, bucket, sev, last, vmin, vmax, n, total)
VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
ON CONFLICT (sid, lvl, slot) DO UPDATE SET
  sev   = CASE WHEN pt.bucket = excluded.bucket THEN max(pt.sev, excluded.sev) ELSE excluded.sev END,
  vmin  = CASE WHEN pt.bucket = excluded.bucket THEN coalesce(min(pt.vmin, excluded.vmin), excluded.vmin, pt.vmin)
               ELSE excluded.vmin END,
  vmax  = CASE WHEN pt.bucket = excluded.bucket THEN coalesce(max(pt.vmax, excluded.vmax), excluded.vmax, pt.vmax)
               ELSE excluded.vmax END,
  n     = CASE WHEN pt.bucket = excluded.bucket THEN pt.n + 1 ELSE 1 END,
  last  = excluded.last,
  total = excluded.total,
  bucket = excluded.bucket
"""


def _num(v: Any) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return float(v)


def samples(details: dict[str, Any], value: float | None) -> list[tuple[str, float | None, float | None]]:
    """Mesures chiffrées d'un contrôle : (métrique, valeur, total). La métrique « » = le KPI lui-même."""
    out: list[tuple[str, float | None, float | None]] = []
    cpt = details.get("_compteur")
    if isinstance(cpt, dict) and _num(cpt.get("ok")) is not None:
        out.append(("", _num(cpt["ok"]), _num(cpt.get("total"))))
    else:
        out.append(("", value, None))
    for k, v in details.items():
        if k.startswith("_"):
            continue
        n = _num(v)
        if n is not None:
            out.append((k, n, None))
    return out


class KpiHistory:
    def __init__(self, path: str | Path, max_series: int = MAX_SERIES) -> None:
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.max_series = max_series
        self._lock = threading.Lock()
        self._db = sqlite3.connect(self.path, check_same_thread=False, timeout=30)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=NORMAL")
        page = self._db.execute("PRAGMA page_size").fetchone()[0]
        self._db.execute(f"PRAGMA max_page_count={max(MAX_BYTES // page, 1)}")
        self._db.executescript(_SCHEMA)
        self._ids: dict[tuple[str, str, str], int] = {
            (s, k, m): i for i, s, k, m in self._db.execute("SELECT id, source, key, metric FROM series")}

    # -- écriture -----------------------------------------------------------

    def _sid(self, source: str, key: str, metric: str) -> int | None:
        sid = self._ids.get((source, key, metric))
        if sid is None:
            if len(self._ids) >= self.max_series:
                return None  # plafond : la taille reste fixe, on n'ajoute plus de série
            cur = self._db.execute("INSERT INTO series (source, key, metric) VALUES (?, ?, ?)", (source, key, metric))
            sid = cur.lastrowid
            self._ids[(source, key, metric)] = sid
        return sid

    def record(self, source: str, key: str, severity: int, details: dict[str, Any], value: float | None,
               now: float | None = None) -> None:
        """Enregistre une mesure de ce contrôle (appelé à chaque envoi du Core)."""
        self.record_many([(source, key, severity, details, value)], now)

    def record_many(self, items: Iterable[tuple[str, str, int, dict[str, Any], float | None]],
                    now: float | None = None) -> None:
        ts = int(now if now is not None else time.time())
        try:
            with self._lock, self._db:
                for source, key, severity, details, value in items:
                    for metric, val, total in samples(details or {}, value):
                        sid = self._sid(source, key, metric)
                        if sid is None:
                            continue
                        for lvl, (_, step, cap) in enumerate(LEVELS):
                            bucket = ts // step
                            self._db.execute(_UPSERT, (sid, lvl, bucket % cap, bucket, int(severity), val, val, val, total))
        except sqlite3.Error:
            log.exception("Écriture de l'historique des KPI impossible")

    # -- lecture ------------------------------------------------------------

    def metrics(self, source: str, key: str) -> list[str]:
        with self._lock:
            rows = self._db.execute("SELECT metric FROM series WHERE source=? AND key=? ORDER BY metric",
                                    (source, key)).fetchall()
        return [r[0] for r in rows]

    def history(self, source: str, key: str, metric: str, rng: str, now: float | None = None) -> list[dict[str, Any]]:
        lvl, span = RANGES.get(rng, RANGES["24h"])
        _, step, cap = LEVELS[lvl]
        ts = int(now if now is not None else time.time())
        first = (ts - span) // step + 1
        with self._lock:
            row = self._db.execute("SELECT id FROM series WHERE source=? AND key=? AND metric=?",
                                   (source, key, metric)).fetchone()
            if not row:
                return []
            rows = self._db.execute(
                "SELECT bucket, sev, last, vmin, vmax, total FROM pt WHERE sid=? AND lvl=? AND bucket>=? AND bucket<=? "
                "ORDER BY bucket", (row[0], lvl, max(first, ts // step - cap + 1), ts // step)).fetchall()
        return [{"t": b * step, "sev": sev, "v": last, "min": vmin, "max": vmax, "total": total}
                for b, sev, last, vmin, vmax, total in rows]

    def stats(self) -> dict[str, Any]:
        with self._lock:
            rows = self._db.execute("SELECT count(*) FROM pt").fetchone()[0]
            series = self._db.execute("SELECT count(*) FROM series").fetchone()[0]
        size = Path(self.path).stat().st_size if self.path != ":memory:" and Path(self.path).exists() else 0
        return {"series": series, "points": rows, "bytes": size}

    def close(self) -> None:
        with self._lock:
            self._db.close()
