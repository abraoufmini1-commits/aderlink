"""Module Tickets : lots de comptes hotspot MikroTik, suivi et validité.

- Création d'un lot : génération de codes, ajout dans /ip/hotspot/user du routeur.
- Suivi : la collecte signale les tickets vus connectés (1re utilisation).
- Validité après 1re connexion : à l'échéance, le ticket est désactivé sur le
  routeur et la session en cours est coupée.
"""
import random
import secrets
import sqlite3
import threading
import time

from .routeros import RouterOS, RouterOSError

MAX_PER_BATCH = 1000


def router_duration(seconds):
    """Secondes -> format RouterOS (ex. 1d2h30m)."""
    seconds = int(seconds)
    if seconds <= 0:
        return ""
    parts = []
    for unit, size in (("w", 604800), ("d", 86400), ("h", 3600), ("m", 60), ("s", 1)):
        n, seconds = divmod(seconds, size)
        if n:
            parts.append(f"{n}{unit}")
    return "".join(parts)


def comment_for(batch_id):
    return f"ADERLINK-{batch_id}"


def open_router(zone, timeout=8):
    r = zone["router"]
    return RouterOS(r["host"], r["username"], r["password"],
                    port=r.get("port", 8729 if r.get("ssl") else 8728),
                    use_ssl=r.get("ssl", False), timeout=timeout)


# Détail du temps passé par la dernière action de ce fil (affiché dans « Pages lentes »)
timing = threading.local()

# Connexions aux routeurs gardées 90 s après une action : créer plusieurs lots à la suite sur le même
# routeur ne refait pas à chaque fois la connexion et l'identification (souvent 0,5 à 1,5 s par le tunnel).
_POOL, _POOL_LOCK, POOL_IDLE_S = {}, threading.Lock(), 90


class _router_session:
    def __init__(self, zone, timeout=8):
        self.zone, self.timeout = zone, timeout
        r = zone["router"]
        self.key = (r["host"], r.get("port"), r["username"], r["password"], bool(r.get("ssl")))
        self.api, self.reused = None, False

    def __enter__(self):
        now = time.time()
        with _POOL_LOCK:
            ent = _POOL.pop(self.key, None)
            old = [k for k, (_, t) in _POOL.items() if now - t > POOL_IDLE_S]
            stale = [_POOL.pop(k)[0] for k in old]
        for a in stale:
            a.close()
        if ent and now - ent[1] <= POOL_IDLE_S:
            try:
                ent[0]._talk(["/system/identity/print"])  # toujours vivante ? (un seul aller-retour)
                self.api, self.reused = ent[0], True
            except Exception:
                ent[0].close()
        elif ent:
            ent[0].close()
        if self.api is None:
            self.api = open_router(self.zone, self.timeout)
            self.api.connect()
        return self.api

    def __exit__(self, exc_type, *rest):
        if exc_type is None:
            with _POOL_LOCK:
                if self.key not in _POOL:
                    _POOL[self.key] = (self.api, time.time())
                    return False
        self.api.close()
        return False


def router_session(zone, timeout=8):
    """Comme open_router, mais réutilise la connexion d'une action récente sur ce routeur."""
    return _router_session(zone, timeout)


class TicketError(Exception):
    pass


OFFLINE = "Routeur hors ligne"  # début du message : l'application propose alors de créer le lot quand même


class Tickets:
    def __init__(self, config, store, demo=False, maintenance=True):
        """maintenance=False : programmes séparés (relevés, Roaming). Le ménage de démarrage n'est fait que
        par le programme principal : avant, les 3 le faisaient en même temps, la base était occupée et le
        programme des relevés s'arrêtait (« database is locked »)."""
        self.config = config
        # entretien des routeurs à côté du relevé (programmes réels) ; dans les tests : tout de suite, en ligne
        from concurrent.futures import ThreadPoolExecutor
        self.background = False
        self._maint_pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="entretien")
        self._maint_lock, self._maint_running = threading.Lock(), set()
        self.store = store
        self.demo = demo
        self.roaming = None  # ADER Roaming, branché au démarrage
        self._purged_at = {}   # zone_id -> heure du dernier nettoyage des anciens tickets
        self._recovered_at = {}  # zone_id -> heure du dernier rattrapage des tickets utilisés non comptés
        self._imported_at = {}   # zone_id -> heure de la dernière lecture des tickets de l'ancien système
        self._seen_used = {}   # zone_id -> codes déjà marqués « utilisés » (pour ne pas les réécrire)
        self._sync_times = []  # quand les dernières mises à jour de scripts ont commencé
        self._synced = {}  # routeurs dont les scripts ont été mis à jour depuis le démarrage
        with store.lock:
            store.db.executescript(
                """
                CREATE TABLE IF NOT EXISTS batches (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    zone_id TEXT, created_at INTEGER, count INTEGER,
                    profile TEXT, price INTEGER, uptime_s INTEGER,
                    data_mb INTEGER, validity_s INTEGER, note TEXT,
                    removed INTEGER DEFAULT 0);
                CREATE TABLE IF NOT EXISTS tickets (
                    code TEXT, zone_id TEXT, batch_id INTEGER,
                    first_used INTEGER, expired_at INTEGER, removed INTEGER DEFAULT 0,
                    PRIMARY KEY (zone_id, code));
                CREATE INDEX IF NOT EXISTS idx_tickets_batch ON tickets(batch_id);
                CREATE INDEX IF NOT EXISTS idx_tickets_code ON tickets(code);
                CREATE INDEX IF NOT EXISTS idx_tickets_used ON tickets(first_used);
                CREATE TABLE IF NOT EXISTS old_skip (zone_id TEXT, code TEXT, PRIMARY KEY (zone_id, code));
                CREATE TABLE IF NOT EXISTS forfaits (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    zone_id TEXT, name TEXT, router_profile TEXT, price INTEGER,
                    uptime_s INTEGER, data_mb INTEGER, validity_s INTEGER,
                    down_mbps REAL, up_mbps REAL, shared_users INTEGER,
                    created_at INTEGER, archived INTEGER DEFAULT 0);
                """
            )
            store.db.commit()
        if maintenance:
            try:
                with store.lock:
                    for table, col in (("batches", "forfait_id INTEGER"), ("batches", "pos_id INTEGER"),
                                       ("forfaits", "color TEXT"), ("batches", "created_by TEXT"),
                                       ("batches", "roaming_id INTEGER"), ("tickets", "bytes_used INTEGER DEFAULT 0"),
                                       ("tickets", "uptime_used INTEGER DEFAULT 0"),
                                       ("tickets", "purged_at INTEGER"), ("batches", "zone_seq INTEGER"),
                                       ("forfaits", "reseller TEXT"),
                                       # lot créé routeur hors ligne : envoyé au routeur à son retour
                                       ("batches", "pending INTEGER DEFAULT 0"), ("batches", "push_empty INTEGER DEFAULT 0")):
                        try:
                            store.db.execute(f"ALTER TABLE {table} ADD COLUMN {col}")
                        except Exception:
                            pass
                    # lots vidés avant cette version (tous supprimés, aucun vendu) : on les retire de la liste
                    empty = "SELECT b.id FROM batches b WHERE NOT EXISTS (SELECT 1 FROM tickets t WHERE t.batch_id = b.id " \
                            "AND (t.removed = 0 OR t.first_used IS NOT NULL))"
                    store.db.execute(f"DELETE FROM tickets WHERE batch_id IN ({empty})")
                    store.db.execute(f"DELETE FROM batches WHERE id IN ({empty})")
                    # numéro du lot sur son routeur (1, 2, 3… pour chaque routeur) : donné aux lots existants, dans l'ordre
                    store.db.execute("UPDATE batches SET zone_seq = (SELECT COUNT(*) FROM batches b2 WHERE b2.zone_id = batches.zone_id "
                                     "AND b2.id <= batches.id) WHERE zone_seq IS NULL")
                    store.db.commit()
            except sqlite3.OperationalError as e:  # base occupée : le ménage sera fait au prochain démarrage
                print(f"[tickets] ménage de démarrage reporté ({e})", flush=True)

    # --- outils ---------------------------------------------------------------
    def zone(self, zone_id):
        z = next((z for z in self.config.get("zones", []) if z["id"] == zone_id), None)
        if not z:
            raise TicketError("Zone inconnue")
        return z

    def _q(self, sql, params=(), commit=False):
        if not commit and sql.lstrip()[:6].upper() == "SELECT":  # lecture : sans attendre le collecteur
            return self.store.read(sql, params), None
        with self.store.lock:
            cur = self.store.db.execute(sql, params)
            rows = cur.fetchall()
            # toujours enregistrer une écriture : une écriture laissée ouverte bloquait les lectures et le journal
            self.store.db.commit()
            return rows, cur.lastrowid

    def profiles(self, zone_id):
        zone = self.zone(zone_id)
        if self.demo:
            return ["default", "1-heure", "journee", "semaine"]
        try:
            with open_router(zone) as api:
                return [p.get("name") for p in api.query("/ip/hotspot/user/profile/print")]
        except RouterOSError as e:
            raise TicketError(str(e)) from e

    # --- forfaits (profils) -------------------------------------------------------
    FORFAIT_COLS = ("id", "zone_id", "name", "router_profile", "price", "uptime_s", "data_mb",
                    "validity_s", "down_mbps", "up_mbps", "shared_users", "created_at", "archived", "color", "reseller")
    COLORS = ("bleu", "orange", "vert", "rouge", "violet", "cyan", "rose", "marron", "nuit")

    def _forfait(self, row):
        f = dict(zip(self.FORFAIT_COLS, row))
        f["color"] = f.get("color") or "bleu"
        rows, _ = self._q("SELECT COUNT(*) FROM tickets t JOIN batches b ON b.id = t.batch_id "
                          "WHERE b.forfait_id = ? AND t.removed = 0 AND t.first_used IS NULL", (f["id"],))
        f["stock"] = rows[0][0]
        return f

    def list_forfaits(self, zone_id, reseller=None):
        """reseller : un client ne voit que les profils du routeur et les siens (pas ceux des autres clients)."""
        self.zone(zone_id)
        rows, _ = self._q("SELECT * FROM forfaits WHERE zone_id = ? AND archived = 0 ORDER BY price, id", (zone_id,))
        out = [self._forfait(r) for r in rows]
        if reseller:
            out = [dict(f, mine=f.get("reseller") == reseller) for f in out if not f.get("reseller") or f["reseller"] == reseller]
        return out

    def get_forfait(self, forfait_id):
        rows, _ = self._q("SELECT * FROM forfaits WHERE id = ?", (forfait_id,))
        return self._forfait(rows[0]) if rows else None

    def profile_specs(self, zone_id):
        """Profils à créer sur le routeur par le script d'installation."""
        return [{"profile": f["router_profile"], "shared": f["shared_users"] or 1,
                 "rate": self._rate(f["down_mbps"], f["up_mbps"]), "validity_s": f["validity_s"] or 0}
                for f in self.list_forfaits(zone_id)]

    @staticmethod
    def _rate(down, up):
        if not down and not up:
            return ""
        fmt = lambda v: (f"{int(v)}M" if float(v).is_integer() else f"{int(float(v) * 1000)}k") if v else "0"
        return f"{fmt(up)}/{fmt(down)}"  # MikroTik : réception (envoi du client) / émission (réception du client)

    def _forfait_values(self, data):
        name = " ".join(str(data.get("name") or "").split())[:40]
        if not name:
            raise TicketError("Donnez un nom au profil")
        try:
            v = {"name": name,
                 "price": max(0, int(data.get("price", 0))),
                 "uptime_s": max(0, int(data.get("uptime_s", 0))),
                 "data_mb": max(0, int(data.get("data_mb", 0))),
                 "validity_s": max(0, int(data.get("validity_s", 0))),
                 "down_mbps": max(0.0, float(data.get("down_mbps", 0) or 0)),
                 "up_mbps": max(0.0, float(data.get("up_mbps", 0) or 0)),
                 "shared_users": int(data.get("shared_users", 1) or 1)}
        except (TypeError, ValueError):
            raise TicketError("Valeurs invalides")
        if not 1 <= v["shared_users"] <= 10:
            raise TicketError("Appareils simultanés : entre 1 et 10")
        v["color"] = data.get("color") if data.get("color") in self.COLORS else "bleu"
        return v

    def _push_profile(self, zone, router_profile, v):
        """Crée ou met à jour le profil hotspot sur le routeur (vitesse, appareils, validité)."""
        if self.demo:
            return
        from .mikrotik import ON_LOGOUT, on_login
        try:
            with open_router(zone) as api:
                args = [f"=shared-users={v['shared_users']}", f"=rate-limit={self._rate(v['down_mbps'], v['up_mbps'])}",
                        f"=on-login={on_login(v['validity_s'])}", f"=on-logout={ON_LOGOUT}"]
                found = api.query("/ip/hotspot/user/profile/print", f"?name={router_profile}")
                if found:
                    api.query("/ip/hotspot/user/profile/set", f"=.id={found[0]['.id']}", *args)
                else:
                    api.query("/ip/hotspot/user/profile/add", f"=name={router_profile}", *args)
        except RouterOSError as e:
            msg = str(e)
            if "permission" in msg.lower() or "not enough" in msg.lower():
                msg += " — le compte « aderlink » du routeur doit avoir le droit write"
            raise TicketError(f"Le routeur a refusé : {msg}") from e

    def _name_taken(self, zone_id, name, exclude=None):
        rows, _ = self._q("SELECT id FROM forfaits WHERE zone_id = ? AND archived = 0 AND lower(name) = lower(?) AND id != ?",
                          (zone_id, name, exclude or 0))
        return bool(rows)

    def create_forfait(self, data, reseller=None):
        zone = self.zone(str(data.get("zone_id", "")))
        v = self._forfait_values(data)
        if self._name_taken(zone["id"], v["name"]):
            raise TicketError("Un profil porte déjà ce nom sur ce routeur")
        slug = "".join(c if c.isalnum() else "-" for c in v["name"].lower())
        slug = "-".join(x for x in slug.split("-") if x)[:28] or "profil"
        router_profile = f"AL-{slug}"
        self._push_profile(zone, router_profile, v)
        _, fid = self._q(
            "INSERT INTO forfaits (zone_id, name, router_profile, price, uptime_s, data_mb, validity_s, "
            "down_mbps, up_mbps, shared_users, created_at, color, reseller) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (zone["id"], v["name"], router_profile, v["price"], v["uptime_s"], v["data_mb"], v["validity_s"],
             v["down_mbps"], v["up_mbps"], v["shared_users"], int(time.time()), v["color"], reseller), commit=True)
        return self.get_forfait(fid)

    def update_forfait(self, forfait_id, data):
        """Modifie un profil. Vitesse, appareils et validité changent aussi pour les tickets déjà créés
        (ils sont portés par le profil du routeur) ; prix, données et durée valent pour les prochains lots."""
        f = self.get_forfait(forfait_id)
        if not f or f["archived"]:
            raise TicketError("Profil introuvable")
        zone = self.zone(f["zone_id"])
        v = self._forfait_values(data)
        if self._name_taken(zone["id"], v["name"], forfait_id):
            raise TicketError("Un profil porte déjà ce nom sur ce routeur")
        self._push_profile(zone, f["router_profile"], v)  # le nom sur le routeur ne change pas
        self._q("UPDATE forfaits SET name=?, price=?, uptime_s=?, data_mb=?, validity_s=?, down_mbps=?, up_mbps=?, "
                "shared_users=?, color=? WHERE id = ?",
                (v["name"], v["price"], v["uptime_s"], v["data_mb"], v["validity_s"], v["down_mbps"], v["up_mbps"],
                 v["shared_users"], v["color"], forfait_id), commit=True)
        return self.get_forfait(forfait_id)

    def archive_forfait(self, forfait_id):
        if not self.get_forfait(forfait_id):
            raise TicketError("Profil introuvable")
        # Le profil reste sur le routeur : les tickets déjà vendus continuent de fonctionner.
        self._q("UPDATE forfaits SET archived = 1 WHERE id = ?", (forfait_id,), commit=True)
        return {"ok": True}

    # --- création --------------------------------------------------------------
    def create_batch(self, data, created_by=None):
        forfait = None
        if data.get("forfait_id"):
            try:
                forfait = self.get_forfait(int(data["forfait_id"]))
            except (TypeError, ValueError):
                forfait = None
            if not forfait or forfait["archived"]:
                raise TicketError("Profil introuvable")
            data = dict(data, zone_id=forfait["zone_id"], profile=forfait["router_profile"],
                        price=forfait["price"], uptime_s=forfait["uptime_s"], data_mb=forfait["data_mb"],
                        validity_s=forfait["validity_s"], note=data.get("note") or forfait["name"])
        zone = self.zone(str(data.get("zone_id", "")))
        try:
            pos_id = int(data["pos_id"]) if data.get("pos_id") else None
        except (TypeError, ValueError):
            pos_id = None
        try:
            count = int(data.get("count", 0))
            code_len = int(data.get("code_length") or zone.get("code_length", 8))
            price = max(0, int(data.get("price", 0)))
            uptime_s = max(0, int(data.get("uptime_s", 0)))
            data_mb = max(0, int(data.get("data_mb", 0)))
            validity_s = max(0, int(data.get("validity_s", 0)))
        except (TypeError, ValueError):
            raise TicketError("Valeurs invalides")
        if not 1 <= count <= MAX_PER_BATCH:
            raise TicketError(f"Quantité entre 1 et {MAX_PER_BATCH}")
        if not 4 <= code_len <= 12:
            raise TicketError("Longueur du code entre 4 et 12 chiffres")
        same_password = data.get("password_mode", "same") != "empty"
        profile = str(data.get("profile") or "default")[:64]
        note = str(data.get("note") or "")[:80]
        group = None
        if data.get("roaming"):
            group = self.roaming.group_of_zone(zone["id"]) if self.roaming else None
            if not group:
                raise TicketError("Ce routeur ne fait partie d'aucun réseau ADER Roaming")

        _, batch_id = self._q(
            "INSERT INTO batches (zone_id, created_at, count, profile, price, uptime_s, data_mb, validity_s, note, "
            "forfait_id, pos_id, created_by, roaming_id, zone_seq) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,"
            "(SELECT COALESCE(MAX(zone_seq), 0) + 1 FROM batches WHERE zone_id = ?))",
            (zone["id"], int(time.time()), 0, profile, price, uptime_s, data_mb, validity_s, note,
             forfait["id"] if forfait else None, pos_id, created_by, group["id"] if group else None, zone["id"]), commit=True)

        zone_ids = [zone["id"]] + ([z["id"] for z in group["zones"]] if group else [])
        for z in zone_ids:  # nouveaux codes : la mémoire « déjà utilisé » de ces routeurs repart à zéro
            self._seen_used.pop(z, None)
        rows, _ = self._q("SELECT code FROM tickets WHERE zone_id IN (%s)" % ",".join("?" * len(zone_ids)), zone_ids)
        taken = {r[0] for r in rows}
        added, error = [], None

        def new_code():
            while True:
                c = "".join(secrets.choice("0123456789") for _ in range(code_len))
                if c not in taken and c[0] != "0":
                    taken.add(c)
                    return c

        args_common = [f"=profile={profile}", f"=comment={comment_for(batch_id)}"]
        if uptime_s:
            args_common.append(f"=limit-uptime={router_duration(uptime_s)}")
        if data_mb:
            args_common.append(f"=limit-bytes-total={data_mb * 1024 * 1024}")

        connected, pending = False, False
        try:
            if self.demo or group:  # Roaming : rien sur les routeurs, ADER LINK vérifie les codes
                added = [new_code() for _ in range(count)]
            else:
                t_conn = time.time()
                sess = router_session(zone)
                with sess as api:
                    connected = True
                    t_conn = time.time() - t_conn
                    t_send = time.time()
                    # tout est envoyé d'un coup (rapide même par le tunnel), puis on refait les rares doublons
                    for _ in range(5):
                        need = count - len(added)
                        if need <= 0:
                            break
                        codes = [new_code() for _ in range(need)]
                        res = api.pipeline([("/ip/hotspot/user/add", f"=name={c}",
                                             f"=password={c if same_password else ''}", *args_common) for c in codes])
                        fatal = None
                        for c, err in zip(codes, res):
                            if err is None:
                                added.append(c)
                            elif "already" not in err.lower():
                                fatal = fatal or err
                        if fatal:
                            raise RouterOSError(fatal)
                    t_send = time.time() - t_send
                timing.detail = ("connexion déjà ouverte" if sess.reused else f"connexion {t_conn:.1f} s".replace(".", ",")) + \
                    f" · {len(added)} tickets ajoutés par le routeur en {t_send:.1f} s".replace(".", ",") + \
                    (f" ({t_send / max(1, len(added)) * 1000:.0f} ms par ticket)" if added else "")
        except RouterOSError as e:
            error = str(e)
            if not connected and not added:  # le routeur ne répond pas du tout
                if data.get("queue_if_offline"):
                    # créé maintenant, envoyé au routeur dès son retour (voir push_pending)
                    added, pending, error = [new_code() for _ in range(count)], True, None
                else:
                    self._q("DELETE FROM batches WHERE id = ?", (batch_id,), commit=True)
                    raise TicketError(f"{OFFLINE} : {zone.get('name', '')} ne répond pas ({error})")

        with self.store.lock:
            self.store.db.executemany(
                "INSERT INTO tickets (code, zone_id, batch_id) VALUES (?,?,?)",
                [(c, zone["id"], batch_id) for c in added])
            self.store.db.execute("UPDATE batches SET count = ? WHERE id = ?", (len(added), batch_id))
            if pending:
                self.store.db.execute("UPDATE batches SET pending = 1, push_empty = ? WHERE id = ?",
                                      (0 if same_password else 1, batch_id))
            self.store.db.commit()
        if pending:
            self._pending_seen = 0  # à vérifier au prochain relevé

        if error and not added:
            self._q("DELETE FROM batches WHERE id = ?", (batch_id,), commit=True)
            raise TicketError(f"Le routeur a refusé : {error}")
        num = self._q("SELECT zone_seq FROM batches WHERE id = ?", (batch_id,))[0]
        return {"id": batch_id, "number": (num[0][0] if num and num[0][0] else batch_id), "created": len(added), "requested": count, "error": error,
                "roaming": bool(group), "pending": pending}

    # --- lots créés routeur hors ligne ------------------------------------------------
    def _pending_zones(self, now):
        """Routeurs qui ont des lots en attente d'envoi (relu dans la base au plus toutes les 30 s)."""
        if now - getattr(self, "_pending_seen", 0) > 30:
            try:
                rows = self.store.read("SELECT DISTINCT zone_id FROM batches WHERE pending = 1")
                self._pending_set = {r[0] for r in rows}
            except Exception:  # colonne pas encore là (base d'une version précédente)
                self._pending_set = set()
            self._pending_seen = now
        return getattr(self, "_pending_set", set())

    def push_pending(self, zone, api, now=None):
        """Le routeur est revenu : ses lots créés pendant qu'il était hors ligne lui sont envoyés."""
        now = now or int(time.time())
        zid = zone["id"]
        rows = self.store.read("SELECT id, profile, uptime_s, data_mb, push_empty, zone_seq FROM batches "
                               "WHERE zone_id = ? AND pending = 1 ORDER BY id", (zid,))
        for bid, profile, uptime_s, data_mb, empty, seq in rows:
            codes = [r[0] for r in self.store.read(
                "SELECT code FROM tickets WHERE batch_id = ? AND removed = 0 AND first_used IS NULL", (bid,))]
            args = [f"=profile={profile}", f"=comment={comment_for(bid)}"]
            if uptime_s:
                args.append(f"=limit-uptime={router_duration(uptime_s)}")
            if data_mb:
                args.append(f"=limit-bytes-total={data_mb * 1024 * 1024}")
            res = api.pipeline([("/ip/hotspot/user/add", f"=name={c}", f"=password={'' if empty else c}", *args)
                                for c in codes]) if codes else []
            bad = [err for err in res if err and "already" not in err.lower()]
            if bad:
                self.store.add_event(now, zid, "offline",
                                     f"Lot n° {seq or bid} : envoi au routeur incomplet ({len(bad)} tickets) : {bad[0]}")
                continue  # on réessaiera au prochain relevé
            self._q("UPDATE batches SET pending = 0 WHERE id = ?", (bid,), commit=True)
            self.store.add_event(now, zid, "info", f"Lot n° {seq or bid} envoyé au routeur ({len(codes)} tickets)")
        self._pending_seen = 0

    # --- lecture ------------------------------------------------------------------
    def _batch_dict(self, row, stats=None, names=None):
        (bid, zone_id, created, count, profile, price, uptime_s, data_mb, validity_s, note, removed) = row[:11]
        zone = next((z for z in self.config.get("zones", []) if z["id"] == zone_id), {})
        if stats is None:
            stats = {bid: self._q(
                "SELECT SUM(first_used IS NOT NULL), SUM(expired_at IS NOT NULL), SUM(removed) "
                "FROM tickets WHERE batch_id = ?", (bid,))[0][0]}
        used, expired, rem = stats.get(bid) or (0, 0, 0)
        n = names or {}
        pos = row[12] if len(row) > 12 else None
        fid = row[11] if len(row) > 11 else None
        rid = row[14] if len(row) > 14 else None
        return {
            "id": bid, "zone_id": zone_id, "zone_name": zone.get("name", zone_id),
            "ssid": zone.get("ssid") or zone.get("name", ""), "currency": zone.get("currency") or "FCFA",
            "created_at": created, "count": count, "profile": profile, "price": price,
            "uptime_s": uptime_s, "data_mb": data_mb, "validity_s": validity_s, "note": note,
            "used": used or 0, "expired": expired or 0, "removed": rem or 0,
            "forfait_id": fid,
            "pos_id": pos,
            "pos_name": (n["pos"].get(pos) if "pos" in n else self._pos_name(pos)) if pos else None,
            "color": ((n["color"].get(fid) if "color" in n else self._forfait_color(fid)) or "bleu") if fid else "bleu",
            "created_by": row[13] if len(row) > 13 else None,
            "roaming_id": rid,
            "roaming_name": ((n["roam"].get(rid) if "roam" in n else self._roaming_name(rid)) or "ADER Roaming") if rid else None,
            "number": (row[15] if len(row) > 15 and row[15] else bid),  # numéro du lot sur ce routeur
            "pending": bool(row[16]) if len(row) > 16 else False,  # créé routeur hors ligne, pas encore envoyé
        }

    def _roaming_name(self, gid):
        rows, _ = self._q("SELECT name FROM roaming_groups WHERE id = ?", (gid,))
        return rows[0][0] if rows else "ADER Roaming"

    def _forfait_color(self, forfait_id):
        rows, _ = self._q("SELECT color FROM forfaits WHERE id = ?", (forfait_id,))
        return (rows[0][0] if rows else None) or "bleu"

    def _pos_name(self, pos_id):
        try:
            rows, _ = self._q("SELECT name FROM points_vente WHERE id = ?", (pos_id,))
            return rows[0][0] if rows else None
        except Exception:
            return None

    def list_batches(self, limit=100, zone_id=None):
        """Liste des lots en quelques requêtes seulement (avant : 4 requêtes par lot, très lent avec 300 lots)."""
        R = self.store.read
        if zone_id:
            rows = R("SELECT * FROM batches WHERE zone_id = ? ORDER BY id DESC LIMIT ?", (zone_id, limit))
        else:
            rows = R("SELECT * FROM batches ORDER BY id DESC LIMIT ?", (limit,))
        if not rows:
            return []
        # seulement les lots affichés (avant : tous les lots de tous les routeurs créés depuis le plus ancien
        # lot affiché, soit 40 fois trop de tickets comptés, 3 s d'attente sur la page Lots)
        ids = [r[0] for r in rows]
        stats = {}
        for i in range(0, len(ids), 500):
            part = ids[i:i + 500]
            for b, u, e, rm in R(
                    "SELECT batch_id, SUM(first_used IS NOT NULL), SUM(expired_at IS NOT NULL), SUM(removed) "
                    f"FROM tickets WHERE batch_id IN ({','.join('?' * len(part))}) GROUP BY batch_id", part):
                stats[b] = (u, e, rm)
        def table(sql):
            try:
                return dict(R(sql))
            except Exception:
                return {}
        names = {"color": table("SELECT id, color FROM forfaits"), "pos": table("SELECT id, name FROM points_vente"),
                 "roam": table("SELECT id, name FROM roaming_groups")}
        return [self._batch_dict(r, stats, names) for r in rows]

    def batch_summary(self, zone_ids=None, created_by=None):
        """Page Lots : pour chaque routeur, combien de lots et de tickets (restants, utilisés, vendus)."""
        sc, sp = self._scope(zone_ids, created_by)
        lots = dict(self.store.read("SELECT b.zone_id, COUNT(*) FROM batches b WHERE 1=1" + sc + " GROUP BY b.zone_id", sp))
        rows = self.store.read(
            "SELECT b.zone_id, COUNT(*), SUM(t.first_used IS NOT NULL), SUM(t.removed = 1 AND t.first_used IS NULL), "
            "COALESCE(SUM(CASE WHEN t.first_used IS NOT NULL THEN b.price END), 0), "
            "COALESCE(SUM(CASE WHEN t.first_used IS NULL AND t.removed = 0 THEN b.price END), 0), MAX(b.created_at) "
            "FROM tickets t JOIN batches b ON b.id = t.batch_id WHERE 1=1" + sc + " GROUP BY b.zone_id", sp)
        out = {}
        for zid, n, used, removed, sold, left_value, last in rows:
            out[zid] = {"lots": lots.get(zid, 0), "tickets": n, "used": used or 0, "left": n - (used or 0) - (removed or 0),
                        "sold": sold, "left_value": left_value, "last": last}
        for zid, n in lots.items():
            out.setdefault(zid, {"lots": n, "tickets": 0, "used": 0, "left": 0, "sold": 0, "left_value": 0, "last": None})
        return out

    def get_batch(self, batch_id):
        rows, _ = self._q("SELECT * FROM batches WHERE id = ?", (batch_id,))
        if not rows:
            return None
        b = self._batch_dict(rows[0])
        trows, _ = self._q(
            "SELECT code, first_used, expired_at, removed FROM tickets WHERE batch_id = ? ORDER BY rowid",
            (batch_id,))
        b["tickets"] = [{"code": c, "first_used": f, "expired_at": e, "removed": bool(r)} for c, f, e, r in trows]
        return b

    def find(self, code):
        rows, _ = self._q(
            "SELECT batch_id, zone_id, first_used, expired_at, removed FROM tickets WHERE code = ?", (code,))
        out = []
        for batch_id, zone_id, first, expired, removed in rows:
            b = self.get_batch(batch_id)
            ends = first + b["validity_s"] if first and b["validity_s"] else None
            out.append({"code": code, "batch": {k: b[k] for k in b if k != "tickets"},
                        "first_used": first, "expired_at": expired, "removed": bool(removed),
                        "ends_at": ends})
        return out

    def status(self, results):
        """État en direct de chaque ticket trouvé : Go et temps restants, connecté ou non, fini et pourquoi."""
        from .collector import parse_duration
        from .mikrotik import KEEP_DAYS
        now = int(time.time())
        for t in results:
            b = t["batch"]
            code, zid = t["code"], b["zone_id"]
            live = {"bytes": 0, "uptime": 0, "online": [], "disabled": False, "source": "app"}
            row, _ = self._q("SELECT bytes_used, uptime_used, purged_at FROM tickets WHERE zone_id = ? AND code = ?", (zid, code))
            bytes_used, uptime_used, purged = row[0] if row else (0, 0, None)
            if b.get("roaming_id"):
                live.update(bytes=bytes_used or 0, uptime=uptime_used or 0, source="roaming")
                try:
                    from .roaming import ACTIVE_S
                    on, _ = self._q("SELECT DISTINCT nas_zone FROM roaming_sessions WHERE home_zone = ? AND code = ? "
                                    "AND active = 1 AND updated >= ?", (zid, code, now - ACTIVE_S))
                    names = {z["id"]: z["name"] for z in self.config.get("zones", [])}
                    live["online"] = [{"zone": names.get(r[0], r[0])} for r in on]
                except Exception:
                    pass
            elif t["first_used"] and not t["removed"] and not purged and not self.demo:
                try:
                    with open_router(self.zone(zid), timeout=4) as api:  # État du ticket : réponse rapide même si le routeur traîne
                        users = api.query("/ip/hotspot/user/print", f"?name={code}")
                        if users:
                            u = users[0]
                            live.update(bytes=int(u.get("bytes-in") or 0) + int(u.get("bytes-out") or 0),
                                        uptime=parse_duration(u.get("uptime")), disabled=u.get("disabled") == "true"
                                        or u.get("disabled") == "yes", source="router")
                        else:
                            live["source"] = "gone"
                        for a in api.query("/ip/hotspot/active/print", f"?user={code}"):
                            live["online"].append({"zone": b["zone_name"], "ip": a.get("address", ""),
                                                   "mac": a.get("mac-address", "")})
                except (RouterOSError, TicketError, OSError):
                    live["source"] = "offline"
            elif self.demo and t["first_used"]:
                live.update(bytes=int((b["data_mb"] or 500) * 1024 * 1024 * 0.37), uptime=1800, source="router")
            limit_b = (b["data_mb"] or 0) * 1024 * 1024
            limit_u = b["uptime_s"] or 0
            live["data_left"] = max(0, limit_b - live["bytes"]) if limit_b else None
            live["uptime_left"] = max(0, limit_u - live["uptime"]) if limit_u else None
            reason = None
            if t["removed"]:
                reason = "removed"
            elif purged or live["source"] == "gone":
                reason = "purged"
            elif limit_b and live["bytes"] >= limit_b:
                reason = "data"
            elif limit_u and live["uptime"] >= limit_u:
                reason = "uptime"
            elif t["expired_at"] or (t["ends_at"] and t["ends_at"] <= now):
                reason = "validity"
            elif live["disabled"]:
                reason = "disabled"
            live["finished"] = reason
            end = t["expired_at"] or (t["ends_at"] if reason == "validity" else None)
            live["delete_at"] = end + KEEP_DAYS * 86400 if end and reason == "validity" and not b.get("roaming_id") else None
            t["live"] = live
        return results

    # --- suppression des tickets non utilisés ---------------------------------------------
    def remove_unused(self, batch_id):
        b = self.get_batch(batch_id)
        if not b:
            raise TicketError("Lot introuvable")
        unused = [t["code"] for t in b["tickets"] if not t["first_used"] and not t["removed"]]
        if not unused:
            return {"removed": 0}
        removed = []
        if self.demo or b.get("roaming_id") or b.get("pending"):
            removed = unused
        else:
            zone = self.zone(b["zone_id"])
            want = set(unused)
            try:
                with router_session(zone) as api:
                    # tous les tickets du routeur (pas seulement ceux qui ont le commentaire du lot :
                    # un commentaire changé ailleurs, ou l'ancien système, ne doit pas bloquer la suppression)
                    on_router = {u.get("name"): u for u in api.query("/ip/hotspot/user/print", "=.proplist=.id,name,uptime")
                                 if u.get("name") in want}
                    drop = []
                    for name, u in on_router.items():
                        if u.get("uptime") not in (None, "", "0s"):
                            # utilisé entre deux relevés : on le garde
                            self._mark_used(b["zone_id"], name)
                            continue
                        drop.append(name)
                    # envoyés d'un coup (1000 suppressions en quelques secondes, au lieu d'une à une)
                    errs = api.pipeline([["/ip/hotspot/user/remove", f"=.id={on_router[n]['.id']}"] for n in drop])
                    removed = [n for n, err in zip(drop, errs) if not err or "no such item" in str(err)]
                    # absents du routeur (déjà effacés là-bas, routeur remis à zéro…) : rien à effacer, on les retire aussi
                    removed += [n for n in unused if n not in on_router]
            except RouterOSError as e:
                raise TicketError(str(e)) from e
        with self.store.lock:
            self.store.db.executemany(
                "UPDATE tickets SET removed = 1 WHERE zone_id = ? AND code = ?",
                [(b["zone_id"], c) for c in removed])
            # plus aucun ticket : ni vendu, ni à vendre -> le lot disparaît complètement de la liste
            left = self.store.db.execute(
                "SELECT COUNT(*) FROM tickets WHERE batch_id = ? AND (removed = 0 OR first_used IS NOT NULL)",
                (batch_id,)).fetchone()[0]
            gone = not left
            if gone:
                self.store.db.execute("DELETE FROM tickets WHERE batch_id = ?", (batch_id,))
                self.store.db.execute("DELETE FROM batches WHERE id = ?", (batch_id,))
            self.store.db.commit()
        return {"removed": len(removed), "deleted": gone}

    # --- suivi pendant la collecte ----------------------------------------------------------
    def _mark_used(self, zone_id, code, ts=None):
        self._q("UPDATE tickets SET first_used = ? WHERE zone_id = ? AND code = ? AND first_used IS NULL",
                (ts or int(time.time()), zone_id, code), commit=True)

    def on_poll(self, zone, api, sessions):
        """Appelé à chaque relevé d'une zone en ligne (api = connexion ouverte, ou None en démo)."""
        now = int(time.time())
        zid = zone["id"]
        users = [s.get("user") for s in sessions if s.get("user")]
        if self.demo and api is None:
            # démo : quelques tickets « vendus » au fil des relevés
            rows, _ = self._q("SELECT code FROM tickets WHERE zone_id = ? AND first_used IS NULL "
                              "AND removed = 0 ORDER BY RANDOM() LIMIT 1", (zid,)) if random.random() < 0.25 else ([], None)
            users = [r[0] for r in rows]
        # seulement les tickets pas encore vus : avant, chaque relevé réécrivait tous les connectés (base bloquée ~1 s)
        seen = self._seen_used.setdefault(zid, set())
        fresh = [u for u in users if u not in seen]
        if fresh:
            with self.store.lock:
                self.store.db.executemany(
                    "UPDATE tickets SET first_used = ? WHERE zone_id = ? AND code = ? AND first_used IS NULL "
                    "AND batch_id NOT IN (SELECT id FROM batches WHERE roaming_id IS NOT NULL)",  # Roaming : compté par les données
                    [(now, zid, u) for u in fresh])
                self.store.db.commit()
            seen.update(fresh)
            if len(seen) > 20000:  # mémoire bornée
                seen.clear()
        due, _ = self._q(
            "SELECT t.code FROM tickets t JOIN batches b ON b.id = t.batch_id "
            "WHERE t.zone_id = ? AND b.validity_s > 0 AND t.first_used IS NOT NULL "
            "AND t.expired_at IS NULL AND t.removed = 0 AND t.first_used + b.validity_s <= ?",
            (zid, now))
        for (code,) in due:
            if api is not None:
                try:
                    for u in api.query("/ip/hotspot/user/print", f"?name={code}"):
                        api.query("/ip/hotspot/user/set", f"=.id={u['.id']}", "=disabled=yes")
                    for s in api.query("/ip/hotspot/active/print", f"?user={code}"):
                        api.query("/ip/hotspot/active/remove", f"=.id={s['.id']}")
                except RouterOSError as e:
                    self.store.add_event(now, zid, "offline", f"Ticket {code} non désactivé : {e}")
                    continue
            self._q("UPDATE tickets SET expired_at = ? WHERE zone_id = ? AND code = ?", (now, zid, code), commit=True)
        if api is None:
            return
        if self.background and not self.demo:
            self._maintain_later(zone, now)  # à côté : le relevé des routeurs n'attend jamais ce travail
        else:
            self._maintain(zone, api, now)

    def _maintain_later(self, zone, now):
        """Entretien d'un routeur (scripts, ménage des vieux tickets, réglage ADER Roaming) fait par un fil à part,
        avec sa propre connexion. Avant, le relevé des 78 routeurs attendait la fin de cet entretien :
        un seul routeur lent pendant un ménage bloquait tout (« aucun relevé depuis 6 minutes »)."""
        zid = zone["id"]
        if not self._maintenance_due(zone, now):
            return
        with self._maint_lock:
            if zid in self._maint_running:
                return
            self._maint_running.add(zid)

        def job():
            try:
                with open_router(zone, timeout=10) as api:
                    self._maintain(zone, api, int(time.time()))
            except Exception as e:
                self.store.add_event(int(time.time()), zid, "offline", f"Ticket : entretien du routeur impossible : {e}")
            finally:
                with self._maint_lock:
                    self._maint_running.discard(zid)
        self._maint_pool.submit(job)

    def _maintenance_due(self, zone, now):
        zid = zone["id"]
        if not self.demo and zid in self._pending_zones(now):
            return True
        if self._recover_due(zid, now):
            return True
        if self._import_due(zone, now):
            return True
        last = self._synced.get(zid)
        if not self.demo and last != "ok" and now - (last or 0) > 3600:
            return True
        if self._purge_due(zid, now):
            return True
        return bool(self.roaming and not self.demo and self.roaming.needs_ensure(zone))

    def _maintain(self, zone, api, now):
        zid = zone["id"]
        if not self.demo and zid in self._pending_zones(now):
            try:
                self.push_pending(zone, api, now)  # en premier : ces tickets sont peut-être déjà vendus
            except Exception as e:
                self.store.add_event(now, zid, "offline", f"Lots en attente : envoi au routeur impossible : {e}")
        last = self._synced.get(zid)
        # après un redémarrage : 3 routeurs au plus par minute (sinon tous en même temps chargent le serveur)
        recent = [t for t in self._sync_times if now - t < 60]
        self._sync_times[:] = recent
        if not self.demo and last != "ok" and now - (last or 0) > 3600 and len(recent) < 3:
            self._sync_times.append(now)
            try:
                self.sync_router(api)
                self._synced[zid] = "ok"  # fait une fois par démarrage d'ADER LINK
            except RouterOSError as e:
                self._synced[zid] = now  # on réessaiera dans 1 heure
                self.store.add_event(now, zid, "offline", f"Ticket : mise à jour des scripts du routeur impossible : {e}")
        self._purge(zid, api, now)
        try:
            if self._import_due(zone, now):
                self.import_old(zone, api, now)
        except Exception as e:  # ne doit jamais gêner l'entretien
            self.store.add_event(now, zid, "offline", f"Anciens tickets : lecture impossible : {e}")
        try:
            self.recover_used(zone, api, now)
        except Exception as e:  # ne doit jamais gêner l'entretien
            self.store.add_event(now, zid, "offline", f"Rattrapage des ventes impossible : {e}")
        if not self.demo and self.roaming:
            try:
                self.roaming.ensure(zone, api)  # ADER Roaming réglé tout seul sur ce routeur
            except Exception as e:  # ne doit jamais bloquer le relevé
                self.store.add_event(now, zid, "offline", f"Ticket : réglage ADER Roaming impossible : {e}")

    @staticmethod
    def sync_router(api):
        """Met à jour, à distance, les scripts ADER LINK d'un routeur déjà installé
        (pas besoin de recoller la ligne d'installation) :
        scripts aderlink-start / -end / -logout, « on-logout » des profils AL-…,
        et les comptes à rebours déjà lancés passent à la règle « désactivé puis supprimé après 7 jours »."""
        from .mikrotik import END_SOURCE, LOGIN_SOURCE, LOGOUT_SOURCE, ON_LOGOUT
        for name, src, comment in (
                ("aderlink-start", LOGIN_SOURCE, "ADER LINK : expiration des tickets"),
                ("aderlink-end", END_SOURCE, "ADER LINK : ticket fini = desactive, supprime apres 7 jours"),
                ("aderlink-logout", LOGOUT_SOURCE, "ADER LINK : Go ou temps consommes = ticket fini")):
            found = api.query("/system/script/print", f"?name={name}")
            if found:
                if found[0].get("source") != src:
                    api.query("/system/script/set", f"=.id={found[0]['.id']}", f"=source={src}")
            else:
                api.query("/system/script/add", f"=name={name}", f"=source={src}", f"=comment={comment}",
                          "=policy=read,write", "=dont-require-permissions=yes")
        for p in api.query("/ip/hotspot/user/profile/print"):
            if not (p.get("name") or "").startswith("AL-"):
                continue
            words = []
            if p.get("on-logout") != ON_LOGOUT:
                words.append(f"=on-logout={ON_LOGOUT}")
            login = p.get("on-login") or ""
            if 'name="aderlink-login"' in login:  # ancien nom du script
                words.append("=on-login=" + login.replace('name="aderlink-login"', 'name="aderlink-start"'))
            if words:
                api.query("/ip/hotspot/user/profile/set", f"=.id={p['.id']}", *words)
        cmds = []
        for t in api.query("/system/scheduler/print", "?comment=ADER LINK : fin du ticket"):
            code = (t.get("name") or "")[len("AL-EXP-"):]
            ev = (':local f [:parse [/system script get [find name="aderlink-end"] source]]; '
                  f'$f u="{code}"')
            if t.get("name", "").startswith("AL-EXP-") and code and "aderlink-end" not in (t.get("on-event") or ""):
                cmds.append(["/system/scheduler/set", f"=.id={t['.id']}", f"=on-event={ev}"])
        if cmds:
            api.pipeline(cmds)

    PURGE_EVERY = 6 * 3600  # toutes les 6 heures par routeur (liste complète des tickets du routeur : lourd)

    IMPORT_EVERY = 15 * 60

    def _import_due(self, zone, now):
        priced = [1 for v in (zone.get("old_profiles") or {}).values() if (v or {}).get("price")]
        return bool(priced) and now - self._imported_at.get(zone["id"], 0) >= self.IMPORT_EVERY

    def import_old(self, zone, api, now=None, only=None):
        """Tickets créés avec l'ANCIEN système (Mikhmon, Winbox) sur un ancien profil où un prix est mis :
        enregistrés dans ADER LINK pour les rapports (lot « Anciens tickets … » du jour).
        - jamais utilisé : enregistré, compté vendu à sa 1re connexion (comme les autres) ;
        - déjà utilisé AVANT que ce profil soit géré par ADER LINK : déjà vendu par l'ancien système,
          noté pour ne jamais être compté (sinon la vente compterait deux fois) ;
        - créé et utilisé APRÈS (tâche AL-EXP plus récente) : enregistré, compté à sa 1re connexion.
        Le script de validité est remis s'il a été effacé (l'ancien système peut réécrire le profil)."""
        from .mikrotik import ON_LOGOUT, on_login
        now = now or int(time.time())
        zid = zone["id"]
        self._imported_at[zid] = now
        conf = {k: v for k, v in (zone.get("old_profiles") or {}).items() if (v or {}).get("price") and (not only or k == only)}
        if not conf:
            return 0
        rows, _ = self._q("SELECT code FROM tickets WHERE zone_id = ?", (zid,))
        known = {r[0] for r in rows}
        rows, _ = self._q("SELECT code FROM old_skip WHERE zone_id = ?", (zid,))
        known |= {r[0] for r in rows}
        clock = (api.query("/system/clock/print") or [{}])[0]
        router_now = _router_time(clock.get("date"), clock.get("time"))
        offset = round(((router_now or now) - now) / 900) * 900
        starts = {}
        for j in api.query("/system/scheduler/print", "=.proplist=name,start-date,start-time"):
            if str(j.get("name", "")).startswith("AL-EXP-"):
                t = _router_time(j.get("start-date"), j.get("start-time"))
                if t is not None:
                    starts[j["name"][7:]] = t - offset
        added = 0
        for name, c in conf.items():
            prof = api.query("/ip/hotspot/user/profile/print", f"?name={name}", "=.proplist=.id,on-login")
            if prof and "aderlink-start" not in (prof[0].get("on-login") or "") and c.get("validity_s"):
                api.query("/ip/hotspot/user/profile/set", f"=.id={prof[0]['.id']}",
                          f"=on-login={on_login(int(c['validity_s']))}", f"=on-logout={ON_LOGOUT}")
            enabled = int(c.get("enabled_at") or now)
            fresh, skip = [], []
            for u in api.query("/ip/hotspot/user/print", f"?profile={name}", "=.proplist=name,uptime,bytes-in,bytes-out"):
                code = str(u.get("name", ""))
                if not code or code in known or code.startswith("T-") or ":" in code:
                    continue
                used = str(u.get("uptime", "0s")) not in ("", "0s") or int(u.get("bytes-in") or 0) + int(u.get("bytes-out") or 0) > 0
                if not used or starts.get(code, 0) >= enabled - 60:
                    fresh.append(code)   # neuf, ou vendu depuis qu'ADER LINK gère ce profil
                else:
                    skip.append(code)    # déjà vendu avant par l'ancien système
            with self.store.lock:
                if skip:
                    self.store.db.executemany("INSERT OR IGNORE INTO old_skip (zone_id, code) VALUES (?, ?)",
                                              [(zid, x) for x in skip])
                if fresh:
                    day = time.strftime("%d/%m", time.gmtime(now + 3600))
                    note = f"Anciens tickets {name} ({day})"[:80]
                    row = self.store.db.execute("SELECT id FROM batches WHERE zone_id = ? AND note = ? AND removed = 0",
                                                (zid, note)).fetchone()
                    if row:
                        bid = row[0]
                    else:
                        bid = self.store.db.execute(
                            "INSERT INTO batches (zone_id, created_at, count, profile, price, uptime_s, data_mb, validity_s, note, "
                            "pos_id, created_by, zone_seq) VALUES (?,?,?,?,?,?,?,?,?,?,?,"
                            "(SELECT COALESCE(MAX(zone_seq), 0) + 1 FROM batches WHERE zone_id = ?))",
                            (zid, now, 0, name, int(c["price"]), 0, 0, int(c.get("validity_s") or 0), note,
                             c.get("pos_id"), "ancien système", zid)).lastrowid
                    self.store.db.executemany("INSERT OR IGNORE INTO tickets (code, zone_id, batch_id, removed) VALUES (?, ?, ?, 0)",
                                              [(x, zid, bid) for x in fresh])
                    self.store.db.execute("UPDATE batches SET count = (SELECT COUNT(*) FROM tickets WHERE batch_id = ?) WHERE id = ?",
                                          (bid, bid))
                self.store.db.commit()
            known |= set(fresh) | set(skip)
            added += len(fresh)
        if added:
            self._recovered_at[zid] = 0  # ceux déjà utilisés : comptés à leur vraie heure au prochain rattrapage
            self._seen_used.pop(zid, None)
        return added

    RECOVER_EVERY = 30 * 60

    def _recover_due(self, zid, now):
        if zid not in self._recovered_at:  # après un démarrage : dans les 5 minutes, routeurs étalés
            import random
            self._recovered_at[zid] = now - self.RECOVER_EVERY + random.randint(30, 300)
        return now - self._recovered_at[zid] >= self.RECOVER_EVERY

    def recover_used(self, zone, api, now=None):
        """Rattrapage des ventes : un ticket de routeur simple est compté vendu quand ADER LINK le voit connecté.
        S'il a servi pendant une panne d'ADER LINK puis s'est déconnecté, il n'était jamais compté.
        Ici : le routeur garde, pour chaque ticket utilisé, la tâche « AL-EXP-code » créée à sa 1re connexion
        (date et heure exactes). Le ticket est compté vendu CE jour-là (pas aujourd'hui)."""
        now = now or int(time.time())
        zid = zone["id"]
        if not self._recover_due(zid, now):
            return 0
        self._recovered_at[zid] = now
        rows, _ = self._q(
            "SELECT t.code, b.validity_s, CASE WHEN b.created_by = 'ancien système' THEN 0 ELSE b.created_at END "
            "FROM tickets t JOIN batches b ON b.id = t.batch_id "
            "WHERE t.zone_id = ? AND t.first_used IS NULL AND t.removed = 0 AND b.removed = 0 "
            "AND b.roaming_id IS NULL LIMIT 20000", (zid,))  # ancien système : le ticket existait avant son lot
        if not rows:
            return 0
        waiting = {c: (v or 0, ca or 0) for c, v, ca in rows}
        clock = (api.query("/system/clock/print") or [{}])[0]
        router_now = _router_time(clock.get("date"), clock.get("time"))
        if router_now is None:
            return 0
        offset = round((router_now - now) / 900) * 900  # fuseau du routeur, au quart d'heure près
        found = {}
        for j in api.query("/system/scheduler/print", "=.proplist=name,start-date,start-time,comment"):
            name = str(j.get("name", ""))
            if not name.startswith("AL-EXP-"):
                continue
            code = name[7:]
            if code not in waiting:
                continue
            start = _router_time(j.get("start-date"), j.get("start-time"))
            if start is None:
                continue
            start -= offset
            validity, created = waiting[code]
            if "supprimer" in str(j.get("comment", "")):  # tâche reprogrammée à la fin : début = fin - validité
                start -= validity
            found[code] = max(created, min(start, now))
        if not found:
            return 0
        with self.store.lock:
            for code, fu in found.items():
                validity = waiting[code][0]
                ended = fu + validity if validity and fu + validity <= now else None  # déjà fini sur le routeur
                self.store.db.execute("UPDATE tickets SET first_used = ?, expired_at = COALESCE(expired_at, ?) "
                                      "WHERE zone_id = ? AND code = ? AND first_used IS NULL", (fu, ended, zid, code))
            self.store.db.commit()
        self.store.add_event(now, zid, "info", f"Rattrapage : {len(found)} ticket(s) utilisés comptés comme vendus")
        return len(found)

    def _purge_due(self, zid, now):
        if zid not in self._purged_at:
            # 1re fois depuis le démarrage : pas tous les routeurs d'un coup. Chaque routeur reçoit une heure
            # au hasard dans les 30 prochaines minutes.
            import random
            self._purged_at[zid] = now - self.PURGE_EVERY + random.randint(60, 1800)
        return now - self._purged_at[zid] >= self.PURGE_EVERY

    def _purge(self, zid, api, now):
        """Filet de sécurité : un ticket fini depuis 7 jours est supprimé du routeur
        (le routeur le fait lui-même ; ceci rattrape un routeur resté éteint ce jour-là).
        Toutes les 6 heures par routeur, et en 2 demandes au routeur (avant : 2 à 4 demandes PAR ticket,
        jusqu'à 200 tickets à chaque relevé — le relevé des routeurs prenait plus de 2 minutes)."""
        from .mikrotik import KEEP_DAYS
        if not self._purge_due(zid, now):
            return
        self._purged_at[zid] = now
        old, _ = self._q(
            "SELECT t.code FROM tickets t JOIN batches b ON b.id = t.batch_id WHERE t.zone_id = ? "
            "AND b.roaming_id IS NULL AND t.expired_at IS NOT NULL AND t.expired_at <= ? "
            "AND t.purged_at IS NULL AND t.removed = 0 LIMIT 2000", (zid, now - KEEP_DAYS * 86400))
        if not old:
            return
        codes = {c for (c,) in old}
        try:
            users = {u.get("name"): u.get(".id") for u in api.query("/ip/hotspot/user/print", "=.proplist=.id,name")}
            jobs = {t.get("name"): t.get(".id") for t in api.query("/system/scheduler/print", "=.proplist=.id,name")}
        except RouterOSError as e:
            self.store.add_event(now, zid, "offline", f"Nettoyage des anciens tickets impossible : {e}")
            return
        done = []
        for code in codes:
            try:
                if code in users:
                    api.query("/ip/hotspot/user/remove", f"=.id={users[code]}")
                if f"AL-EXP-{code}" in jobs:
                    api.query("/system/scheduler/remove", f"=.id={jobs[f'AL-EXP-{code}']}")
            except RouterOSError:
                continue  # déjà parti : on le marque quand même au prochain passage
            done.append(code)
        if done:
            with self.store.lock:
                self.store.db.executemany("UPDATE tickets SET purged_at = ? WHERE zone_id = ? AND code = ?",
                                          [(now, zid, c) for c in done])
                self.store.db.commit()

    # --- ventes ---------------------------------------------------------------------------
    @staticmethod
    def _scope(zone_ids, created_by):
        sql, params = "", []
        if zone_ids is not None:
            sql += " AND b.zone_id IN (%s)" % (",".join("?" * len(zone_ids)) or "NULL")
            params += list(zone_ids)
        if created_by:
            sql += " AND b.created_by = ?"
            params.append(created_by)
        return sql, params

    def sales_history(self, days, utc_offset_s=3600, zone_ids=None, created_by=None):
        """Ventes par jour (heure locale) sur `days` jours + totaux depuis le début."""
        now = int(time.time())
        today = (now + utc_offset_s) // 86400
        first = today - days + 1
        sc, sp = self._scope(zone_ids, created_by)
        rows, _ = self._q(
            "SELECT (t.first_used + ?) / 86400 AS d, COUNT(*), SUM(b.price) FROM tickets t "
            "JOIN batches b ON b.id = t.batch_id WHERE t.first_used IS NOT NULL "
            "AND (t.first_used + ?) / 86400 >= ?" + sc + " GROUP BY d", [utc_offset_s, utc_offset_s, first] + sp)
        by_day = {d: (n, a or 0) for d, n, a in rows}
        series = [{"day": d * 86400 - utc_offset_s, "tickets": by_day.get(d, (0, 0))[0],
                   "amount": by_day.get(d, (0, 0))[1]} for d in range(first, today + 1)]
        tot, _ = self._q("SELECT COUNT(*), SUM(b.price) FROM tickets t JOIN batches b ON b.id = t.batch_id "
                         "WHERE t.first_used IS NOT NULL" + sc, sp)
        gen, _ = self._q("SELECT COUNT(*) FROM tickets t JOIN batches b ON b.id = t.batch_id WHERE 1=1" + sc, sp)
        return {"series": series,
                "period": {"tickets": sum(x["tickets"] for x in series), "amount": sum(x["amount"] for x in series)},
                "all_time": {"tickets": tot[0][0], "amount": tot[0][1] or 0, "generated": gen[0][0]}}

    def report(self, start, end, utc_offset_s=3600, zone_ids=None, created_by=None, names=None):
        """Rapport des ventes entre start et end (horodatages, end exclu).

        Un ticket est « vendu » au moment de sa première connexion, au prix de son forfait.
        """
        sc, sp = self._scope(zone_ids, created_by)
        base = ("FROM tickets t JOIN batches b ON b.id = t.batch_id "
                "LEFT JOIN forfaits f ON f.id = b.forfait_id LEFT JOIN points_vente pv ON pv.id = b.pos_id "
                "WHERE t.first_used >= ? AND t.first_used < ?" + sc)
        params = [start, end] + sp

        def group(key):
            rows, _ = self._q(f"SELECT {key} AS k, COUNT(*), COALESCE(SUM(b.price), 0) {base} GROUP BY k "
                              "ORDER BY 3 DESC, 2 DESC", params)
            return rows

        zones = {z["id"]: z["name"] for z in self.config.get("zones", [])}
        names = names or {}
        tot, _ = self._q(f"SELECT COUNT(*), COALESCE(SUM(b.price), 0) {base}", params)
        prev, _ = self._q(f"SELECT COUNT(*), COALESCE(SUM(b.price), 0) {base}", [2 * start - end, start] + sp)
        gen, _ = self._q("SELECT COUNT(*), COALESCE(SUM(b.price), 0) FROM tickets t JOIN batches b ON b.id = t.batch_id "
                         "WHERE b.created_at >= ? AND b.created_at < ?" + sc, params)
        stock, _ = self._q("SELECT COUNT(*) FROM tickets t JOIN batches b ON b.id = t.batch_id "
                           "WHERE t.first_used IS NULL AND t.removed = 0" + sc, sp)
        first_day, last_day = (start + utc_offset_s) // 86400, (end - 1 + utc_offset_s) // 86400
        days = {d: (n, a) for d, n, a in group(f"(t.first_used + {int(utc_offset_s)}) / 86400")}
        line = lambda label, n, a: {"label": label, "tickets": n, "amount": a}
        return {
            "start": start, "end": end,
            "totals": {"tickets": tot[0][0], "amount": tot[0][1], "generated": gen[0][0],
                       "generated_value": gen[0][1], "stock": stock[0][0]},
            "previous": {"tickets": prev[0][0], "amount": prev[0][1]},
            "by_day": [dict(line("", *days.get(d, (0, 0))), day=d * 86400 - utc_offset_s,
                            date=time.strftime("%Y-%m-%d", time.gmtime(d * 86400)))
                       for d in range(first_day, last_day + 1)],
            "by_zone": [line(zones.get(k, k), n, a) for k, n, a in group("b.zone_id")],
            "by_forfait": [line(k or "–", n, a) for k, n, a in group("COALESCE(f.name, b.profile)")],
            "by_pos": [line(k or "Sans point de vente", n, a) for k, n, a in group("pv.name")],
            "by_seller": [line(names.get(k, k) if k else "Administrateur", n, a) for k, n, a in group("b.created_by")],
            "by_zone_price": self._zone_price(base, params, zones),
            "by_roaming": self._roaming_sales(base, params, zones),
        }

    def sales_by_pos(self, start, end, month_start):
        """Résumé de minuit : pour chaque point de vente, les tickets vendus par forfait dans la journée,
        le total du jour et le total du mois (du 1er du mois jusqu'à la fin de la journée)."""
        zones = {z["id"]: z["name"] for z in self.config.get("zones", [])}
        rows, _ = self._q(
            "SELECT b.zone_id, b.pos_id, pv.name, b.roaming_id, COALESCE(f.name, b.profile), b.price, "
            "SUM(t.first_used >= ?), COALESCE(SUM(CASE WHEN t.first_used >= ? THEN b.price END), 0), "
            "COUNT(*), COALESCE(SUM(b.price), 0) "
            "FROM tickets t JOIN batches b ON b.id = t.batch_id "
            "LEFT JOIN forfaits f ON f.id = b.forfait_id LEFT JOIN points_vente pv ON pv.id = b.pos_id "
            "WHERE t.first_used >= ? AND t.first_used < ? "
            "GROUP BY b.zone_id, b.pos_id, b.roaming_id, COALESCE(f.name, b.profile), b.price",
            (start, start, month_start, end))
        try:
            roams = dict(self._q("SELECT id, name FROM roaming_groups")[0])
        except Exception:
            roams = {}
        out = {}
        for zid, pos, pv, rid, label, price, n_day, a_day, n_month, a_month in rows:
            router = zones.get(zid, zid)
            # « Profil principal » (point de vente créé tout seul) : on montre le nom du routeur
            short = router if not pv or pv == "Profil principal" else pv
            name = router if not pv or pv == "Profil principal" else f"{pv} · {router}"
            if rid:
                name += f" · Roaming {roams.get(rid, '')}".rstrip()
            p = out.setdefault((zid, pos, rid), {"name": name, "short": short, "lines": [], "day": [0, 0], "month": [0, 0],
                                                 "roaming": (roams.get(rid) or "ADER Roaming") if rid else None})
            if n_day:
                p["lines"].append({"label": label or "–", "price": price or 0, "tickets": n_day, "amount": a_day})
            p["day"][0] += n_day or 0
            p["day"][1] += a_day or 0
            p["month"][0] += n_month or 0
            p["month"][1] += a_month or 0
        for p in out.values():
            p["lines"].sort(key=lambda l: (l["price"], l["label"]))
        return sorted(out.values(), key=lambda p: (-p["day"][1], -p["month"][1], p["name"]))

    def _zone_price(self, base, params, zones):
        """Pour chaque routeur : combien de tickets de 100 F, 200 F, 500 F… vendus, et le montant,
        et le même détail pour chaque point de vente du routeur (qui a vendu quoi)."""
        rows, _ = self._q(f"SELECT b.zone_id, b.pos_id, pv.name, b.price, COALESCE(f.name, b.profile), COUNT(*), "
                          f"COALESCE(SUM(b.price), 0) {base} AND b.roaming_id IS NULL "
                          "GROUP BY b.zone_id, b.pos_id, b.price, COALESCE(f.name, b.profile) ORDER BY b.zone_id, b.price", params)
        out = {}
        for zid, pos, pv, price, name, n, amount in rows:
            z = out.setdefault(zid, {"zone": zones.get(zid, zid), "tickets": 0, "amount": 0, "lines": [], "pos": {}})
            key = (price, name or "–")
            line = next((l for l in z["lines"] if (l["price"], l["label"]) == key), None)
            if not line:
                line = {"price": price, "label": name or "–", "tickets": 0, "amount": 0}
                z["lines"].append(line)
            line["tickets"] += n
            line["amount"] += amount
            z["tickets"] += n
            z["amount"] += amount
            p = z["pos"].setdefault(pos, {"name": pv or "Sans point de vente", "tickets": 0, "amount": 0, "lines": []})
            p["lines"].append({"price": price, "label": name or "–", "tickets": n, "amount": amount})
            p["tickets"] += n
            p["amount"] += amount
        for z in out.values():
            z["pos"] = sorted(z["pos"].values(), key=lambda p: -p["amount"])
        return sorted(out.values(), key=lambda z: -z["amount"])

    def _roaming_sales(self, base, params, zones):
        """Ventes ADER Roaming : pour chaque réseau, les tickets vendus par prix,
        et le même détail pour chaque point de vente (qui a vendu quoi)."""
        try:
            rows, _ = self._q(f"SELECT b.roaming_id, b.zone_id, b.pos_id, pv.name, b.price, COALESCE(f.name, b.profile), "
                              f"COUNT(*), COALESCE(SUM(b.price), 0) {base} AND b.roaming_id IS NOT NULL "
                              "GROUP BY b.roaming_id, b.zone_id, b.pos_id, b.price, COALESCE(f.name, b.profile)", params)
            names = dict(self._q("SELECT id, name FROM roaming_groups")[0])
        except Exception:  # ADER Roaming pas encore utilisé sur cette installation
            return []
        out = {}
        for gid, zid, pos, pv, price, label, n, amount in rows:
            g = out.setdefault(gid, {"id": gid, "name": names.get(gid, "Réseau supprimé"), "tickets": 0, "amount": 0,
                                     "lines": {}, "pos": {}})
            g["tickets"] += n
            g["amount"] += amount
            ln = g["lines"].setdefault((price, label or "–"), {"price": price, "label": label or "–", "tickets": 0, "amount": 0})
            ln["tickets"] += n
            ln["amount"] += amount
            router = zones.get(zid, zid)
            pname = router if not pv or pv == "Profil principal" else pv
            p = g["pos"].setdefault((zid, pos), {"name": pname, "tickets": 0, "amount": 0, "lines": []})
            p["lines"].append({"price": price, "label": label or "–", "tickets": n, "amount": amount})
            p["tickets"] += n
            p["amount"] += amount
        res = []
        for g in out.values():
            g["lines"] = sorted(g["lines"].values(), key=lambda x: (x["price"], x["label"]))
            g["pos"] = sorted(g["pos"].values(), key=lambda x: -x["amount"])
            for p in g["pos"]:
                p["lines"].sort(key=lambda x: (x["price"], x["label"]))
            res.append(g)
        return sorted(res, key=lambda g: -g["amount"])

    def sales(self, since, zone_ids=None, created_by=None):
        sc, sp = self._scope(zone_ids, created_by)
        rows, _ = self._q(
            "SELECT b.zone_id, COUNT(*), SUM(b.price) FROM tickets t JOIN batches b ON b.id = t.batch_id "
            "WHERE t.first_used >= ?" + sc + " GROUP BY b.zone_id", [since] + sp)
        return [{"zone_id": z, "tickets": n, "amount": a or 0} for z, n, a in rows]


_MONTHS = {m: i for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1)}


def _router_time(date, clock):
    """Date et heure d'un MikroTik (« 2026-11-12 » ou « nov/12/2026 », « 10:15:03 ») en secondes (heure du routeur)."""
    import calendar
    try:
        date, clock = str(date or "").strip(), str(clock or "").strip()
        if "/" in date:
            mon, day, year = date.split("/")
            y, m, d = int(year), _MONTHS[mon.lower()[:3]], int(day)
        else:
            y, m, d = (int(x) for x in date.split("-"))
        hh, mm, ss = (int(x) for x in clock.split(":")[:3])
        return calendar.timegm((y, m, d, hh, mm, ss, 0, 0, 0))
    except (ValueError, KeyError, TypeError):
        return None
