#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
PluginSync — gestionnaire de plug-ins audio (AU / VST3 / VST / CLAP / AAX)
synchronisé entre plusieurs Mac via un dossier cloud (iCloud Drive par défaut).

Principe
--------
* Chaque Mac scanne ses plug-ins et publie son inventaire dans le dossier
  synchronisé : machines/<nom>-<id>.json. Un Mac n'écrit QUE ses propres
  fichiers -> pas de conflit iCloud, même si les deux Mac tournent en même temps.
* Les demandes (« installer X sur l'autre Mac », « désinstaller Y là-bas »,
  « ignorer Z », URL de téléchargement…) sont des événements ajoutés au journal
  du Mac qui les émet : journal/<id>.jsonl. L'état est recalculé en relisant
  tous les journaux. Le Mac cible exécute les demandes à sa prochaine ouverture
  et les marque « faites » dans son propre journal.
* Les deux Mac n'ont jamais besoin d'être allumés en même temps.
* Une désinstallation envoie les bundles à la Corbeille via le Finder
  (réversible ; le Finder demande le mot de passe admin pour /Library).
* Optionnel : « partager le bundle » zippe un plug-in dans le dossier synchronisé
  pour l'installer en un clic sur l'autre Mac (pratique pour les plug-ins
  gratuits ou sans activation ; les plug-ins sous licence passent en général
  par l'installeur de l'éditeur -> PluginSync garde alors l'URL de la source).

Aucune dépendance : Python 3.9+ (bibliothèque standard uniquement).

Usage rapide
------------
    python3 pluginsync.py setup        # 1re fois, sur le 1er Mac
    python3 pluginsync.py ui           # interface dans le navigateur
    python3 pluginsync.py status       # résumé dans le terminal
Sur le 2e Mac : double-clic sur « PluginSync.command » dans iCloud Drive/PluginSync.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import plistlib
import re
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
import uuid
import webbrowser
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

VERSION = "1.4.0"
IS_MAC = sys.platform == "darwin"
HOME = Path.home()

# extension du bundle -> (format, sous-dossier de .../Audio/Plug-Ins)
FORMATS = {
    ".component": ("AU", "Components"),
    ".vst3": ("VST3", "VST3"),
    ".vst": ("VST", "VST"),
    ".clap": ("CLAP", "CLAP"),
    ".aaxplugin": ("AAX", None),
}
FORMAT_SUBDIR = {fmt: sub for fmt, sub in FORMATS.values()}
FORMAT_ORDER = ["AU", "VST3", "VST", "CLAP", "AAX"]

ICLOUD_ROOT = HOME / "Library" / "Mobile Documents" / "com~apple~CloudDocs"
DEFAULT_SYNC_DIR = ICLOUD_ROOT / "PluginSync"


class PluginSyncError(Exception):
    """Erreur « attendue », affichée telle quelle à l'utilisateur."""


# ----------------------------------------------------------------------------
# Utilitaires
# ----------------------------------------------------------------------------

def now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="microseconds")


def read_json(path: Path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def write_json(path: Path, data) -> None:
    """Écriture atomique (fichier temporaire + rename)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name("." + path.name + ".tmp-" + uuid.uuid4().hex[:6])
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1, sort_keys=True)
    os.replace(tmp, path)


def slug(s: str) -> str:
    s = re.sub(r"[^A-Za-z0-9]+", "-", s).strip("-")
    return s[:40] or "mac"


def norm_key(name: str) -> str:
    """Clé d'un plug-in, commune à ses formats (« FabFilter Pro-Q 3 » -> fabfilterproq3)."""
    return re.sub(r"[^a-z0-9]+", "", name.lower())


def vkey(v: str):
    return tuple(int(x) for x in re.findall(r"\d+", v or "")[:6])


def norm_version(v: str) -> str:
    parts = list(vkey(v))
    while len(parts) > 1 and parts[-1] == 0:
        parts.pop()
    return ".".join(str(p) for p in parts) if parts else (v or "").strip()


LEGAL_SUFFIXES = {"llc", "inc", "ltd", "limited", "gmbh", "ag", "sas", "sarl", "srl", "bv",
                  "ab", "oy", "co", "corp", "corporation", "plc", "pty", "kg", "sa"}


def vendor_key(vendor: str) -> str:
    """« Valhalla DSP, LLC », « valhalladsp », « native-instruments » -> clé commune."""
    words = re.findall(r"[a-z0-9]+", (vendor or "").lower())
    while len(words) > 1 and words[-1] in LEGAL_SUFFIXES:
        words.pop()
    return "".join(words)


def vendor_label(vendor: str) -> str:
    """Nom d'éditeur présentable : sans forme juridique, capitalisé s'il vient d'un bundle id."""
    v = re.sub(r"[\s,]+(" + "|".join(LEGAL_SUFFIXES) + r")\.?$", "", (vendor or "").strip(), flags=re.I)
    if v and v == v.lower():
        v = " ".join(w.capitalize() for w in re.split(r"[-_\s]+", v) if w)
    return v


def computer_name() -> str:
    if IS_MAC:
        try:
            out = subprocess.run(["scutil", "--get", "ComputerName"],
                                 capture_output=True, text=True, timeout=5)
            if out.returncode == 0 and out.stdout.strip():
                return out.stdout.strip()
        except (OSError, subprocess.SubprocessError):
            pass
    return socket.gethostname().split(".")[0] or "Mac"


def local_config_dir() -> Path:
    env = os.environ.get("PLUGINSYNC_HOME")
    if env:
        return Path(env)
    if IS_MAC:
        return HOME / "Library" / "Application Support" / "PluginSync"
    return Path(os.environ.get("XDG_CONFIG_HOME", str(HOME / ".config"))) / "pluginsync"


def default_scan_roots():
    roots = []
    for base in (Path("/Library/Audio/Plug-Ins"), HOME / "Library" / "Audio" / "Plug-Ins"):
        for sub in ("Components", "VST3", "VST", "CLAP"):
            roots.append(base / sub)
    roots.append(Path("/Library/Application Support/Avid/Audio/Plug-Ins"))
    return roots


# ----------------------------------------------------------------------------
# Contexte (quel Mac, quel dossier synchronisé, où scanner)
# ----------------------------------------------------------------------------

class Ctx:
    def __init__(self, sync_dir, machine_id, machine_name, scan_roots=None,
                 user_plugin_dir=None, trash_dir=None):
        self.sync_dir = Path(sync_dir)
        self.machine_id = machine_id
        self.machine_name = machine_name
        self.scan_roots = [Path(p) for p in (scan_roots or default_scan_roots())]
        self.user_plugin_dir = Path(user_plugin_dir or HOME / "Library" / "Audio" / "Plug-Ins")
        # Uniquement pour les tests / hors macOS : dossier « corbeille » simple.
        self.trash_dir = Path(trash_dir) if trash_dir else None


def load_ctx(sync_dir=None, name=None) -> Ctx:
    cfg_path = local_config_dir() / "config.json"
    cfg = read_json(cfg_path) or {}
    changed = False

    sd = sync_dir or os.environ.get("PLUGINSYNC_DIR") or cfg.get("sync_dir")
    if not sd:
        here = Path(__file__).resolve().parent
        if (here / "machines").is_dir():
            sd = here
        elif ICLOUD_ROOT.is_dir():
            sd = DEFAULT_SYNC_DIR
        else:
            raise PluginSyncError(
                "Dossier de synchronisation inconnu. Lance :\n"
                "  python3 pluginsync.py setup --sync-dir \"/chemin/vers/Dropbox/PluginSync\"")
    sd = str(Path(sd).expanduser().resolve())
    if sd != cfg.get("sync_dir"):
        cfg["sync_dir"] = sd
        changed = True
    if not cfg.get("machine_id"):
        cfg["machine_id"] = uuid.uuid4().hex[:12]
        changed = True
    if name and name != cfg.get("machine_name"):
        cfg["machine_name"] = name
        changed = True
    if not cfg.get("machine_name"):
        cfg["machine_name"] = computer_name()
        changed = True
    if changed:
        write_json(cfg_path, cfg)

    env_roots = os.environ.get("PLUGINSYNC_SCAN_ROOTS")
    return Ctx(
        sync_dir=sd,
        machine_id=cfg["machine_id"],
        machine_name=cfg["machine_name"],
        scan_roots=env_roots.split(os.pathsep) if env_roots else None,
        user_plugin_dir=os.environ.get("PLUGINSYNC_USER_PLUGINS"),
        trash_dir=os.environ.get("PLUGINSYNC_TRASH"),
    )


# ----------------------------------------------------------------------------
# Scan des plug-ins installés
# ----------------------------------------------------------------------------

def iter_bundles(root, depth=0):
    try:
        entries = list(os.scandir(root))
    except OSError:
        return
    for e in entries:
        if e.name.startswith("."):
            continue
        try:
            if not e.is_dir(follow_symlinks=True):
                continue
        except OSError:
            continue
        ext = os.path.splitext(e.name)[1].lower()
        if ext in FORMATS:
            yield Path(e.path), FORMATS[ext][0]
        elif depth < 3:  # sous-dossiers d'éditeur (ex. VST3/Native Instruments/…)
            yield from iter_bundles(e.path, depth + 1)


def read_bundle(path: Path) -> dict:
    info = {}
    try:
        with open(path / "Contents" / "Info.plist", "rb") as f:
            info = plistlib.load(f)
    except Exception:
        info = {}
    if not isinstance(info, dict):
        info = {}
    stem = path.name[: -len(path.suffix)] if path.suffix else path.name
    vendor, strength = "", 0
    comps = info.get("AudioComponents")
    if isinstance(comps, list) and comps and isinstance(comps[0], dict):
        full = str(comps[0].get("name", ""))
        if ":" in full:
            vendor, strength = full.split(":", 1)[0].strip(), 2
    bid = str(info.get("CFBundleIdentifier", "") or "")
    if not vendor and bid.count(".") >= 2:
        vendor, strength = bid.split(".")[1], 1
    version = str(info.get("CFBundleShortVersionString") or info.get("CFBundleVersion") or "")
    return {"name": stem, "vendor": vendor, "vendor_strength": strength,
            "bundle_id": bid, "version": version}


def scan(roots) -> dict:
    plugins = {}
    seen = set()
    strength = {}
    for root in roots:
        for path, fmt in iter_bundles(root):
            rp = str(path)
            if rp in seen:
                continue
            seen.add(rp)
            meta = read_bundle(path)
            key = norm_key(meta["name"]) or norm_key(path.name)
            p = plugins.setdefault(key, {"name": meta["name"], "vendor": "", "formats": {}})
            if meta["vendor_strength"] > strength.get(key, 0):
                p["vendor"] = meta["vendor"]
                strength[key] = meta["vendor_strength"]
            f = p["formats"].setdefault(
                fmt, {"version": meta["version"], "bundle_id": meta["bundle_id"], "paths": []})
            f["paths"].append(rp)
            if vkey(meta["version"]) > vkey(f["version"]):
                f["version"] = meta["version"]
    for p in plugins.values():
        p["version"] = max((f["version"] for f in p["formats"].values()), key=vkey, default="")
    return plugins


# ----------------------------------------------------------------------------
# Dossier synchronisé
# ----------------------------------------------------------------------------

class Store:
    def __init__(self, root):
        self.root = Path(root)
        self.machines = self.root / "machines"
        self.journal = self.root / "journal"
        self.bundles = self.root / "bundles"

    def init(self):
        for d in (self.machines, self.journal, self.bundles):
            d.mkdir(parents=True, exist_ok=True)

    # iCloud peut « évincer » des fichiers (remplacés par .nom.icloud) : on les rapatrie.
    def materialize(self, d: Path, timeout=15.0):
        if not IS_MAC or not d.is_dir():
            return
        stubs = [p for p in d.glob(".*.icloud")]
        if not stubs:
            return
        for s in stubs:
            real = s.with_name(s.name[1:-len(".icloud")])
            subprocess.run(["brctl", "download", str(real)], capture_output=True)
        deadline = time.time() + timeout
        while time.time() < deadline and any(s.exists() for s in stubs):
            time.sleep(0.3)

    # -- inventaires ---------------------------------------------------------
    def inventory_path(self, ctx: Ctx) -> Path:
        return self.machines / f"{slug(ctx.machine_name)}-{ctx.machine_id}.json"

    def write_inventory(self, ctx: Ctx, inv: dict):
        target = self.inventory_path(ctx)
        write_json(target, inv)
        # Nettoie un ancien fichier du même Mac (s'il a été renommé).
        for f in self.machines.glob(f"*-{ctx.machine_id}.json"):
            if f != target:
                try:
                    f.unlink()
                except OSError:
                    pass

    def load_inventories(self) -> dict:
        self.materialize(self.machines)
        out = {}
        for f in sorted(self.machines.glob("*.json")):
            inv = read_json(f)
            if not isinstance(inv, dict) or "machine_id" not in inv:
                continue
            cur = out.get(inv["machine_id"])
            if cur is None or inv.get("scanned_at", "") > cur.get("scanned_at", ""):
                out[inv["machine_id"]] = inv
        return out

    # -- journal d'événements -------------------------------------------------
    def append_event(self, ctx: Ctx, event: dict) -> dict:
        self.journal.mkdir(parents=True, exist_ok=True)
        e = dict(event)
        e.setdefault("ts", now_iso())
        e.setdefault("id", uuid.uuid4().hex)
        e["author"] = ctx.machine_id
        e["author_name"] = ctx.machine_name
        with open(self.journal / f"{ctx.machine_id}.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(e, ensure_ascii=False) + "\n")
        return e

    def load_events(self) -> list:
        self.materialize(self.journal)
        events, ids = [], set()
        for f in sorted(self.journal.glob("*.jsonl")):
            try:
                lines = f.read_text(encoding="utf-8").splitlines()
            except OSError:
                continue
            for line in lines:
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if isinstance(e, dict) and e.get("id") and e["id"] not in ids:
                    ids.add(e["id"])
                    events.append(e)
        events.sort(key=lambda e: (e.get("ts", ""), e["id"]))
        return events

    # -- bundles partagés -----------------------------------------------------
    def list_shared(self) -> dict:
        out = {}
        if not self.bundles.is_dir():
            return out
        for d in self.bundles.iterdir():
            meta = read_json(d / "meta.json")
            if isinstance(meta, dict):
                out[d.name] = meta
        return out


def resolve(events):
    """Relit le journal -> (demandes actives, ignorés, sources, noms connus, Mac maître)."""
    wants, fwants, done, ignore, source, names = {}, {}, set(), {}, {}, {}
    master, unwanted = "", []
    for e in events:
        if e.get("type") == "role":  # le dernier choix l'emporte, quel que soit le Mac qui l'a fait
            master = e.get("master") or ""
            continue
        if e.get("type") == "format_policy":  # formats à retirer partout (ex. VST, AAX)
            unwanted = [f for f in e.get("unwanted") or [] if f in FORMAT_ORDER]
            continue
        p = e.get("plugin")
        if not p:
            continue
        if e.get("name"):
            names[p] = (e["name"], e.get("vendor", ""))
        t = e.get("type")
        if t == "want" and e.get("format"):  # retirer un seul format sur un Mac
            fwants[(p, e.get("target"), e["format"])] = e
        elif t == "want":
            wants[(p, e.get("target"))] = e
        elif t == "done":
            done.add(e.get("ref"))
        elif t == "ignore":
            ignore[p] = bool(e.get("value"))
        elif t == "source":
            source[p] = e.get("url") or ""
    active = {k: e for k, e in wants.items()
              if e.get("state") in ("present", "absent") and e["id"] not in done}
    active_f = {k: e for k, e in fwants.items() if e.get("state") == "absent" and e["id"] not in done}
    return active, ignore, source, names, master, active_f, unwanted


# ----------------------------------------------------------------------------
# Opérations
# ----------------------------------------------------------------------------

def sync(ctx: Ctx, store: Store) -> dict:
    """Scanne ce Mac, publie l'inventaire, clôt les demandes déjà satisfaites."""
    store.init()
    plugins = scan(ctx.scan_roots)
    inv = {
        "machine_id": ctx.machine_id,
        "machine_name": ctx.machine_name,
        "host": socket.gethostname(),
        "scanned_at": now_iso(),
        "tool_version": VERSION,
        "plugins": plugins,
    }
    store.write_inventory(ctx, inv)
    r = resolve(store.load_events())
    active, active_f = r[0], r[5]
    for (p, target), e in active.items():
        if target == ctx.machine_id and (e["state"] == "present") == (p in plugins):
            store.append_event(ctx, {"type": "done", "plugin": p, "target": target, "ref": e["id"]})
    for (p, target, fmt), e in active_f.items():
        if target == ctx.machine_id and (p not in plugins or fmt not in plugins[p]["formats"]):
            store.append_event(ctx, {"type": "done", "plugin": p, "target": target, "ref": e["id"]})
    return inv


def build_state(ctx: Ctx, store: Store) -> dict:
    invs = store.load_inventories()
    active, ignore, source, names, master, active_f, unwanted = resolve(store.load_events())
    shared = store.list_shared()
    if master not in invs:
        master = ""  # Mac maître inconnu (ancien Mac oublié…) : pas de maître
    machines = sorted(invs.values(), key=lambda i: (i["machine_id"] != ctx.machine_id,
                                                    i.get("machine_name", "").lower()))
    mids = [m["machine_id"] for m in machines]

    keys = set(shared) | {p for (p, _) in active} | {p for p, v in ignore.items() if v}
    for inv in machines:
        keys |= set(inv.get("plugins", {}))

    plugins = []
    for k in keys:
        on, meta = {}, None
        for inv in machines:
            pl = inv.get("plugins", {}).get(k)
            mid = inv["machine_id"]
            if not pl:
                on[mid] = None
                continue
            meta = meta or pl
            entry = {"version": pl.get("version", ""),
                     "formats": sorted(pl.get("formats", {}), key=FORMAT_ORDER.index)}
            if mid == ctx.machine_id:
                entry["paths"] = [p for f in pl["formats"].values() for p in f.get("paths", [])]
            on[mid] = entry
        if meta:
            name, vendor = meta.get("name", k), meta.get("vendor", "")
        elif k in shared:
            name, vendor = shared[k].get("name", k), shared[k].get("vendor", "")
        else:
            name, vendor = names.get(k, (k, ""))

        wants, pending = {}, {}
        for mid in mids:
            e = active.get((k, mid))
            if not e:
                continue
            wants[mid] = e["state"]
            present = on.get(mid) is not None
            if e["state"] == "present" and not present:
                pending[mid] = "install"
            elif e["state"] == "absent" and present:
                pending[mid] = "remove"

        present_on = [m for m in mids if on.get(m)]
        if len(present_on) < len(mids):
            status = "partial"
        elif len({norm_version(on[m]["version"]) for m in present_on}) > 1:
            status = "version"
        elif len({tuple(f for f in on[m]["formats"] if f not in unwanted) for m in present_on}) > 1:
            status = "formats"
        else:
            status = "same"

        # Mode maître : ce que chaque autre Mac doit faire pour copier le maître.
        # Une demande explicite (pending) ou un plug-in ignoré passent avant.
        align = {}
        if master and not ignore.get(k, False):
            ref = on.get(master)
            for mid in mids:
                if mid == master or (k, mid) in active:
                    continue
                mine = on.get(mid)
                if ref and not mine:
                    align[mid] = "install"
                elif mine and not ref:
                    align[mid] = "remove"
                elif ref and mine and vkey(ref["version"]) > vkey(mine["version"]):
                    align[mid] = "update"

        # Formats à retirer, par Mac : règle commune (formats inutiles) + demandes ponctuelles.
        # Jamais le dernier format d'un plug-in : on garde alors le premier dans l'ordre
        # AU > VST3 > VST > CLAP > AAX, et on le signale.
        drop, fpending = {}, {}
        for mid in mids:
            o = on.get(mid)
            if not o:
                continue
            fm = o["formats"]
            req = [f for f in fm if (k, mid, f) in active_f]
            if req:
                fpending[mid] = req
            pol = [] if ignore.get(k, False) else [f for f in fm if f in unwanted]
            d = [f for f in fm if f in req or f in pol]
            if d and len(d) == len(fm):
                d = d[1:]
                o["kept_unwanted"] = fm[0]
            if d:
                drop[mid] = d

        sh = shared.get(k)
        plugins.append({
            "key": k, "name": name, "vendor": vendor, "status": status,
            "on": on, "wants": wants, "pending": pending, "align": align,
            "drop": drop, "fpending": fpending,
            "ignored": ignore.get(k, False), "source": source.get(k, ""),
            "shared": ({"version": sh.get("version", ""),
                        "formats": sorted(sh.get("formats", {}), key=FORMAT_ORDER.index),
                        "shared_by": sh.get("shared_by_name", ""),
                        "shared_at": sh.get("shared_at", "")} if sh else None),
        })
    # Un seul nom par éditeur : « fabfilter » (bundle id) et « FabFilter » (Audio Unit)
    # sont regroupés sous le nom le plus soigné (avec majuscules, le plus fréquent).
    candidates = {}
    for p in plugins:
        k = vendor_key(p["vendor"])
        p["vendor_key"] = k
        if p["vendor"]:
            c = candidates.setdefault(k, {})
            c[p["vendor"]] = c.get(p["vendor"], 0) + 1
    best = {k: max(c, key=lambda v: (v != v.lower(), c[v], len(v))) for k, c in candidates.items()}
    for p in plugins:
        p["vendor"] = vendor_label(best.get(p["vendor_key"], p["vendor"]))
    plugins.sort(key=lambda p: (p["vendor"].lower(), p["name"].lower()))
    return {
        "version": VERSION,
        "me": ctx.machine_id,
        "master": master,
        "unwanted_formats": unwanted,
        "sync_dir": str(ctx.sync_dir),
        "machines": [{"machine_id": m["machine_id"], "machine_name": m.get("machine_name", "?"),
                      "scanned_at": m.get("scanned_at", ""), "count": len(m.get("plugins", {}))}
                     for m in machines],
        "plugins": plugins,
    }


def _check_removable(ctx: Ctx, path: str):
    """Garde-fou : on ne supprime qu'un bundle de plug-in situé dans un dossier scanné."""
    p = Path(path)
    if p.suffix.lower() not in FORMATS:
        raise PluginSyncError(f"Refusé : {path} n'est pas un bundle de plug-in.")
    rp = p.resolve()
    for root in ctx.scan_roots:
        try:
            rp.relative_to(Path(root).resolve())
            return
        except ValueError:
            continue
    raise PluginSyncError(f"Refusé : {path} est hors des dossiers de plug-ins.")


JXA_TRASH = """
ObjC.import('Foundation');
function run(argv) {
  var fm = $.NSFileManager.defaultManager;
  for (var i = 0; i < argv.length; i++) {
    fm.trashItemAtURLResultingItemURLError($.NSURL.fileURLWithPath(argv[i]), null, null);
  }
  return '';
}
"""


def move_to_trash(ctx: Ctx, paths):
    for p in paths:
        _check_removable(ctx, p)
    if ctx.trash_dir:
        ctx.trash_dir.mkdir(parents=True, exist_ok=True)
        for p in paths:
            dest = ctx.trash_dir / Path(p).name
            n = 1
            while dest.exists():
                n += 1
                dest = ctx.trash_dir / f"{Path(p).stem} {n}{Path(p).suffix}"
            shutil.move(p, str(dest))
        return
    if not IS_MAC:
        raise PluginSyncError("Corbeille indisponible hors macOS (définis PLUGINSYNC_TRASH).")
    # 1) Corbeille native (NSFileManager) : aucune autorisation demandée, suffit pour
    #    ~/Library et pour /Library quand l'utilisateur est admin du Mac.
    subprocess.run(["osascript", "-l", "JavaScript", "-e", JXA_TRASH] + list(paths),
                   capture_output=True, text=True)
    paths = [p for p in paths if os.path.lexists(p)]
    if not paths:
        return
    # 2) Sinon, via le Finder, qui demande le mot de passe administrateur si besoin.
    script = [
        "on run argv",
        "repeat with p in argv",
        "set f to (POSIX file (contents of p)) as alias",
        'tell application "Finder" to delete f',
        "end repeat",
        "end run",
    ]
    cmd = ["osascript"]
    for line in script:
        cmd += ["-e", line]
    r = subprocess.run(cmd + list(paths), capture_output=True, text=True)
    if r.returncode != 0:
        raise PluginSyncError("Le Finder n'a pas pu mettre à la Corbeille : "
                              + (r.stderr.strip() or "annulé"))


def _local_plugin(ctx: Ctx, key: str) -> dict:
    pl = scan(ctx.scan_roots).get(key)
    if not pl:
        raise PluginSyncError("Ce plug-in n'est pas (ou plus) installé sur ce Mac.")
    return pl


def uninstall_local(ctx: Ctx, store: Store, key: str, formats=None) -> list:
    pl = _local_plugin(ctx, key)
    paths = [p for fmt, f in pl["formats"].items()
             if not formats or fmt in formats for p in f["paths"]]
    if not paths:
        raise PluginSyncError("Aucun bundle correspondant à ces formats.")
    move_to_trash(ctx, paths)
    sync(ctx, store)
    return paths


def _make_zip(src: Path, dst: Path):
    dst.parent.mkdir(parents=True, exist_ok=True)
    if IS_MAC:
        r = subprocess.run(["ditto", "-c", "-k", "--sequesterRsrc", "--keepParent",
                            str(src), str(dst)], capture_output=True, text=True)
        if r.returncode != 0:
            raise PluginSyncError("Échec de la compression : " + r.stderr.strip())
        return
    with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as z:
        for dirpath, _, files in os.walk(src):
            for fn in files:
                full = Path(dirpath) / fn
                z.write(full, str(full.relative_to(src.parent)))


def _extract_zip(zp: Path, dest_dir: Path):
    dest_dir.mkdir(parents=True, exist_ok=True)
    if IS_MAC:
        r = subprocess.run(["ditto", "-x", "-k", str(zp), str(dest_dir)],
                           capture_output=True, text=True)
        if r.returncode != 0:
            raise PluginSyncError("Échec de la décompression : " + r.stderr.strip())
        return
    with zipfile.ZipFile(zp) as z:
        z.extractall(dest_dir)


def share_bundle(ctx: Ctx, store: Store, key: str) -> dict:
    pl = _local_plugin(ctx, key)
    store.init()
    dest = store.bundles / key
    tmp = store.bundles / f".{key}.tmp-{uuid.uuid4().hex[:6]}"
    meta = {"name": pl["name"], "vendor": pl["vendor"], "version": pl["version"],
            "shared_by": ctx.machine_id, "shared_by_name": ctx.machine_name,
            "shared_at": now_iso(), "formats": {}}
    try:
        for fmt, f in pl["formats"].items():
            if fmt == "AAX":  # nécessite les droits admin + iLok : on ne le copie pas
                continue
            src = Path(f["paths"][0])
            zp = tmp / fmt / (src.name + ".zip")
            _make_zip(src, zp)
            meta["formats"][fmt] = {"file": f"{fmt}/{zp.name}", "bundle": src.name,
                                    "version": f["version"], "size": zp.stat().st_size}
        if not meta["formats"]:
            raise PluginSyncError("Rien à partager (seul le format AAX est présent).")
        write_json(tmp / "meta.json", meta)
        if dest.exists():
            shutil.rmtree(dest)
        os.replace(tmp, dest)
    finally:
        if tmp.exists():
            shutil.rmtree(tmp, ignore_errors=True)
    return meta


def install_shared(ctx: Ctx, store: Store, key: str) -> list:
    meta = store.list_shared().get(key)
    if not meta:
        raise PluginSyncError("Aucun bundle partagé pour ce plug-in.")
    local = scan(ctx.scan_roots).get(key)
    have = set(local["formats"]) if local else set()
    installed = []
    for fmt, info in meta.get("formats", {}).items():
        if fmt in have or not FORMAT_SUBDIR.get(fmt):
            continue
        target_dir = ctx.user_plugin_dir / FORMAT_SUBDIR[fmt]
        if (target_dir / info["bundle"]).exists():
            continue
        _extract_zip(store.bundles / key / info["file"], target_dir)
        installed.append(str(target_dir / info["bundle"]))
    if not installed:
        raise PluginSyncError("Déjà installé dans tous les formats partagés.")
    sync(ctx, store)
    return installed


def apply_pending(ctx: Ctx, store: Store, keys=None) -> dict:
    """Exécute ce que les autres Mac (ou toi) ont demandé pour CE Mac."""
    sync(ctx, store)
    state = build_state(ctx, store)
    report = {"removed": [], "installed": [], "manual": [], "errors": []}
    for p in state["plugins"]:
        action = p["pending"].get(ctx.machine_id)
        if not action or (keys and p["key"] not in keys):
            continue
        try:
            if action == "remove":
                uninstall_local(ctx, store, p["key"])
                report["removed"].append(p["name"])
            elif p["shared"]:
                install_shared(ctx, store, p["key"])
                report["installed"].append(p["name"])
            else:
                report["manual"].append({"key": p["key"], "name": p["name"], "source": p["source"]})
        except PluginSyncError as e:
            report["errors"].append(f"{p['name']} : {e}")
    sync(ctx, store)
    return report


def set_master(ctx: Ctx, store: Store, machine_id):
    """Choisit le Mac maître (référence) ; None/"" = pas de maître (Macs égaux)."""
    if machine_id and machine_id not in store.load_inventories():
        raise PluginSyncError("Mac inconnu.")
    return store.append_event(ctx, {"type": "role", "master": machine_id or ""})


def set_format_policy(ctx: Ctx, store: Store, unwanted) -> dict:
    """Formats à retirer sur tous les Macs (ex. ["VST", "AAX"]) ; [] = tout garder."""
    unwanted = [f for f in FORMAT_ORDER if f in set(unwanted or [])]
    if len(unwanted) == len(FORMAT_ORDER):
        raise PluginSyncError("Garde au moins un format.")
    return store.append_event(ctx, {"type": "format_policy", "unwanted": unwanted})


def drop_formats_local(ctx: Ctx, store: Store, keys=None) -> dict:
    """Met à la Corbeille, sur CE Mac, les bundles des formats à retirer (en une seule fois)."""
    sync(ctx, store)
    state = build_state(ctx, store)
    local = scan(ctx.scan_roots)
    paths, removed = [], []
    for p in state["plugins"]:
        fmts = p["drop"].get(ctx.machine_id)
        if not fmts or (keys is not None and p["key"] not in keys):
            continue
        pl = local.get(p["key"])
        if not pl or not set(pl["formats"]) - set(fmts):  # garde-fou : jamais le dernier format
            continue
        for f in fmts:
            paths += pl["formats"].get(f, {}).get("paths", [])
        removed.append(f"{p['name']} ({', '.join(fmts)})")
    if paths:
        move_to_trash(ctx, paths)
    sync(ctx, store)
    return {"removed": removed, "count": len(paths)}


def align_local(ctx: Ctx, store: Store, keys=None) -> dict:
    """Aligne CE Mac sur le maître : installe ce qui manque, retire ce qui est en trop.

    keys : limite aux plug-ins cochés. Les mises à jour de version restent manuelles
    (installeur de l'éditeur) sauf si un bundle partagé plus récent existe.
    """
    sync(ctx, store)
    state = build_state(ctx, store)
    master = state["master"]
    if not master:
        raise PluginSyncError("Aucun Mac maître n'est défini.")
    if master == ctx.machine_id:
        raise PluginSyncError("Ce Mac est le maître : c'est l'autre Mac qui s'aligne sur lui.")
    minfo = next(m for m in state["machines"] if m["machine_id"] == master)
    if minfo["count"] == 0:
        raise PluginSyncError(f"L'inventaire de {minfo['machine_name']} est vide : alignement refusé "
                              "par sécurité (ouvre PluginSync sur le maître pour le rescanner).")
    report = {"removed": [], "installed": [], "manual": [], "errors": []}
    for p in state["plugins"]:
        action = p["align"].get(ctx.machine_id)
        if not action or (keys is not None and p["key"] not in keys):
            continue
        try:
            if action == "remove":
                uninstall_local(ctx, store, p["key"])
                report["removed"].append(p["name"])
            elif action == "install" and p["shared"]:
                install_shared(ctx, store, p["key"])
                report["installed"].append(p["name"])
            else:
                report["manual"].append({"key": p["key"], "name": p["name"], "source": p["source"],
                                         "update": action == "update",
                                         "version": p["on"][master]["version"]})
        except PluginSyncError as e:
            report["errors"].append(f"{p['name']} : {e}")
    sync(ctx, store)
    return report


def request(ctx: Ctx, store: Store, key: str, target: str, state, name="", vendor="", fmt=None):
    if state not in ("present", "absent", None):
        raise PluginSyncError("État demandé invalide.")
    if target not in store.load_inventories():
        raise PluginSyncError("Mac inconnu.")
    e = {"type": "want", "plugin": key, "target": target, "state": state, "name": name, "vendor": vendor}
    if fmt:
        if fmt not in FORMAT_ORDER or state == "present":
            raise PluginSyncError("Seul le retrait d'un format peut être demandé.")
        e["format"] = fmt
    return store.append_event(ctx, e)


def open_target(target: str, reveal=False):
    if IS_MAC:
        subprocess.run(["open", "-R", target] if reveal else ["open", target])
    elif not reveal:
        webbrowser.open(target)


def reset_au_cache():
    if IS_MAC:
        subprocess.run(["killall", "-9", "AudioComponentRegistrar"], capture_output=True)


# ----------------------------------------------------------------------------
# Interface web locale
# ----------------------------------------------------------------------------

def make_server(ctx: Ctx, store: Store, port=0):
    token = secrets.token_urlsafe(24)
    lock = threading.Lock()

    def find(state, key):
        for p in state["plugins"]:
            if p["key"] == key:
                return p
        raise PluginSyncError("Plug-in inconnu.")

    def a_scan(b):
        sync(ctx, store)

    def a_want(b):
        st = build_state(ctx, store)
        p = find(st, b.get("plugin"))
        return request(ctx, store, p["key"], b.get("target"), b.get("state"), p["name"], p["vendor"],
                       b.get("format"))

    def a_ignore(b):
        return store.append_event(ctx, {"type": "ignore", "plugin": b["plugin"],
                                        "value": bool(b.get("value"))})

    def a_source(b):
        url = (b.get("url") or "").strip()
        if url and not re.match(r"^https?://", url):
            raise PluginSyncError("L'URL doit commencer par http:// ou https://")
        return store.append_event(ctx, {"type": "source", "plugin": b["plugin"], "url": url})

    def a_uninstall(b):
        return {"paths": uninstall_local(ctx, store, b["plugin"], b.get("formats"))}

    def a_install(b):
        return {"paths": install_shared(ctx, store, b["plugin"])}

    def a_share(b):
        return share_bundle(ctx, store, b["plugin"])

    def a_unshare(b):
        d = store.bundles / b["plugin"]
        if d.is_dir() and d.parent == store.bundles:
            shutil.rmtree(d)

    def a_formats(b):
        return set_format_policy(ctx, store, b.get("unwanted"))

    def a_drop_formats(b):
        keys = b.get("plugins")
        return drop_formats_local(ctx, store, set(keys) if isinstance(keys, list) else None)

    def a_master(b):
        return set_master(ctx, store, b.get("machine"))

    def a_align(b):
        keys = b.get("plugins")
        return align_local(ctx, store, set(keys) if isinstance(keys, list) else None)

    def a_apply(b):
        return apply_pending(ctx, store, b.get("plugins"))

    def a_open_source(b):
        st = build_state(ctx, store)
        p = find(st, b["plugin"])
        if not p["source"]:
            raise PluginSyncError("Aucune source enregistrée.")
        open_target(p["source"])

    def a_reveal(b):
        st = build_state(ctx, store)
        mine = find(st, b["plugin"])["on"].get(ctx.machine_id)
        if not mine:
            raise PluginSyncError("Pas installé sur ce Mac.")
        open_target(mine["paths"][0], reveal=True)

    def a_reset_au(b):
        reset_au_cache()

    actions = {
        "scan": a_scan, "want": a_want, "ignore": a_ignore, "source": a_source,
        "uninstall": a_uninstall, "install": a_install, "share": a_share,
        "unshare": a_unshare, "apply": a_apply, "master": a_master, "align": a_align,
        "formats": a_formats, "drop_formats": a_drop_formats, "open_source": a_open_source,
        "reveal": a_reveal, "reset_au": a_reset_au,
    }

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _send(self, code, payload, ctype="application/json; charset=utf-8"):
            data = payload.encode("utf-8") if isinstance(payload, str) else \
                json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def _host_ok(self):
            port_ = self.server.server_address[1]
            return self.headers.get("Host", "") in (f"127.0.0.1:{port_}", f"localhost:{port_}")

        def _token_ok(self):
            return secrets.compare_digest(self.headers.get("X-PluginSync-Token", ""), token)

        def do_GET(self):
            if not self._host_ok():
                return self._send(403, {"error": "Hôte refusé"})
            if self.path.split("?", 1)[0] in ("/", "/index.html"):
                return self._send(200, UI_HTML.replace("__TOKEN__", token), "text/html; charset=utf-8")
            if self.path == "/api/state":
                if not self._token_ok():
                    return self._send(403, {"error": "Jeton invalide"})
                with lock:
                    return self._send(200, build_state(ctx, store))
            return self._send(404, {"error": "Introuvable"})

        def do_POST(self):
            if not self._host_ok() or not self._token_ok():
                return self._send(403, {"error": "Refusé"})
            name = self.path[len("/api/"):] if self.path.startswith("/api/") else ""
            if name == "quit":
                self._send(200, {"ok": True})
                threading.Thread(target=self.server.shutdown, daemon=True).start()
                return
            fn = actions.get(name)
            if not fn:
                return self._send(404, {"error": "Action inconnue"})
            try:
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n) or b"{}")
                if not isinstance(body, dict):
                    raise ValueError
            except ValueError:
                return self._send(400, {"error": "Requête invalide"})
            try:
                with lock:
                    result = fn(body)
                    state = build_state(ctx, store)
            except PluginSyncError as e:
                return self._send(400, {"error": str(e)})
            except (KeyError, TypeError) as e:
                return self._send(400, {"error": f"Paramètre manquant : {e}"})
            except Exception as e:  # pragma: no cover
                return self._send(500, {"error": f"{type(e).__name__}: {e}"})
            return self._send(200, {"ok": True, "result": result, "state": state})

    httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    httpd.daemon_threads = True
    return httpd, token


def _exit_with_parent():
    """Lancé par PluginSync.app : s'arrête si l'app disparaît (même en cas de plantage)."""
    ppid = os.getppid()

    def watch():
        while True:
            time.sleep(2)
            if os.getppid() != ppid:
                os._exit(0)
    threading.Thread(target=watch, daemon=True).start()


def serve(ctx: Ctx, store: Store, port=0, open_browser=True, exit_with_parent=False):
    if exit_with_parent:
        _exit_with_parent()
    sync(ctx, store)
    httpd, _ = make_server(ctx, store, port)
    url = f"http://127.0.0.1:{httpd.server_address[1]}/"
    # Ligne lue par PluginSync.app pour savoir quoi afficher.
    print(f"PLUGINSYNC_READY {url}", flush=True)
    print(f"PluginSync {VERSION} — {ctx.machine_name}")
    print(f"Interface : {url}")
    print("Laisse cette fenêtre ouverte ; ferme-la (ou bouton « Quitter ») pour arrêter.", flush=True)
    if open_browser:
        threading.Timer(0.4, lambda: open_target(url) if IS_MAC else webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


# ----------------------------------------------------------------------------
# Ligne de commande
# ----------------------------------------------------------------------------

COMMAND_FILE = """#!/bin/bash
# Double-clic : ouvre PluginSync sur ce Mac (le dossier synchronisé est celui-ci).
cd "$(dirname "$0")"
exec /usr/bin/env python3 "./pluginsync.py" --sync-dir "$(pwd)" ui
"""


def cmd_setup(ctx: Ctx, store: Store, args):
    store.init()
    here = Path(__file__).resolve()
    dest = store.root / "pluginsync.py"
    if here != dest.resolve():
        shutil.copy2(here, dest)
    cmd = store.root / "PluginSync.command"
    cmd.write_text(COMMAND_FILE, encoding="utf-8")
    cmd.chmod(0o755)
    inv = sync(ctx, store)
    print(f"✓ Ce Mac : {ctx.machine_name}  ({len(inv['plugins'])} plug-ins trouvés)")
    print(f"✓ Dossier synchronisé : {store.root}")
    print("Sur l'autre Mac : ouvre ce dossier dans le Finder et double-clique sur « PluginSync.command ».")


def _find_key(ctx, store, query):
    state = build_state(ctx, store)
    q = query.lower()
    exact = [p for p in state["plugins"] if p["key"] == norm_key(query) or p["name"].lower() == q]
    hits = exact or [p for p in state["plugins"] if q in p["name"].lower()]
    if not hits:
        raise PluginSyncError(f"Aucun plug-in ne correspond à « {query} ».")
    if len(hits) > 1:
        raise PluginSyncError("Plusieurs correspondances : " + ", ".join(p["name"] for p in hits[:10]))
    return hits[0]


STATUS_LABEL = {"same": "identique", "version": "versions différentes",
                "formats": "formats différents", "partial": "manquant"}


def cmd_status(ctx: Ctx, store: Store, args):
    sync(ctx, store)
    st = build_state(ctx, store)
    names = {m["machine_id"]: m["machine_name"] for m in st["machines"]}
    for m in st["machines"]:
        me = "  ← ce Mac" if m["machine_id"] == ctx.machine_id else ""
        print(f"• {m['machine_name']} : {m['count']} plug-ins, scanné {m['scanned_at'][:16].replace('T', ' ')} UTC{me}")
    print()
    shown = 0
    vk = vendor_key(args.vendor) if getattr(args, "vendor", None) else None
    for p in st["plugins"]:
        if vk is not None and p["vendor_key"] != vk:
            continue
        if not args.all and (p["status"] == "same" or p["ignored"]) and not p["pending"]:
            continue
        shown += 1
        cols = []
        for mid, o in p["on"].items():
            cols.append(f"{names[mid]}: " + (f"{o['version'] or '?'} [{'/'.join(o['formats'])}]" if o else "—"))
        extra = "".join(f"  ⇒ {'installer' if a == 'install' else 'désinstaller'} sur {names[m]}"
                        for m, a in p["pending"].items())
        flag = " (ignoré)" if p["ignored"] else ""
        print(f"{p['name']} — {p['vendor']}{flag} — {STATUS_LABEL[p['status']]}\n    " + " | ".join(cols) + extra)
    if not shown:
        print("Aucune différence entre tes Mac." if len(st["machines"]) > 1 else
              "Un seul Mac connu pour l'instant : lance PluginSync sur l'autre.")


def cmd_uninstall(ctx: Ctx, store: Store, args):
    sync(ctx, store)
    p = _find_key(ctx, store, args.name)
    mine = p["on"].get(ctx.machine_id)
    if not mine:
        raise PluginSyncError(f"{p['name']} n'est pas installé sur ce Mac.")
    pl = _local_plugin(ctx, p["key"])
    paths = [x for fmt, f in pl["formats"].items() if not args.format or fmt in args.format for x in f["paths"]]
    if not paths:
        raise PluginSyncError("Aucun bundle dans ce(s) format(s).")
    print(f"{p['name']} ({p['vendor']}) — à mettre à la Corbeille :")
    for path in paths:
        print("   " + path)
    if not args.yes and input("Confirmer ? [o/N] ").strip().lower() not in ("o", "oui", "y", "yes"):
        print("Annulé.")
        return
    uninstall_local(ctx, store, p["key"], args.format)
    print("✓ Désinstallé (dans la Corbeille). Relance ton DAW pour qu'il rescanne.")


def cmd_apply(ctx: Ctx, store: Store, args):
    sync(ctx, store)
    st = build_state(ctx, store)
    todo = [p for p in st["plugins"] if ctx.machine_id in p["pending"]]
    if not todo:
        print("Rien à faire sur ce Mac.")
        return
    for p in todo:
        print(f"  {'+' if p['pending'][ctx.machine_id] == 'install' else '−'} {p['name']}")
    if not args.yes and input("Appliquer ? [o/N] ").strip().lower() not in ("o", "oui", "y", "yes"):
        print("Annulé.")
        return
    rep = apply_pending(ctx, store)
    for n in rep["removed"]:
        print(f"✓ désinstallé : {n}")
    for n in rep["installed"]:
        print(f"✓ installé : {n}")
    for m in rep["manual"]:
        print(f"→ à installer à la main : {m['name']}" + (f"  ({m['source']})" if m["source"] else ""))
    for e in rep["errors"]:
        print(f"✗ {e}")


def _machine_by_name(store: Store, name: str) -> str:
    invs = store.load_inventories()
    hits = [i["machine_id"] for i in invs.values()
            if i.get("machine_name", "").lower() == name.lower() or i["machine_id"] == name]
    if not hits:
        names = ", ".join(i.get("machine_name", "?") for i in invs.values())
        raise PluginSyncError(f"Mac « {name} » inconnu. Macs connus : {names}")
    return hits[0]


def cmd_master(ctx: Ctx, store: Store, args):
    sync(ctx, store)
    if args.machine is None:
        st = build_state(ctx, store)
        names = {m["machine_id"]: m["machine_name"] for m in st["machines"]}
        print(f"Maître : {names[st['master']]}" if st["master"] else "Aucun maître (Macs égaux).")
        return
    if args.machine.lower() in ("aucun", "none", "-"):
        set_master(ctx, store, None)
        print("✓ Plus de maître : les Macs sont égaux.")
        return
    mid = "" if args.machine == "" else (ctx.machine_id if args.machine.lower() in ("moi", "me", "ici")
                                         else _machine_by_name(store, args.machine))
    set_master(ctx, store, mid)
    print("✓ Maître défini. Les autres Macs pourront s'aligner dessus (pluginsync align).")


def cmd_align(ctx: Ctx, store: Store, args):
    sync(ctx, store)
    st = build_state(ctx, store)
    todo = [p for p in st["plugins"] if ctx.machine_id in p["align"]]
    if not todo:
        print("Ce Mac est déjà aligné sur le maître." if st["master"] and st["master"] != ctx.machine_id
              else "Rien à aligner (pas de maître, ou ce Mac est le maître).")
        return
    sign = {"install": "+", "remove": "−", "update": "↑"}
    for p in todo:
        print(f"  {sign[p['align'][ctx.machine_id]]} {p['name']}")
    if not args.yes and input("Aligner ce Mac ? [o/N] ").strip().lower() not in ("o", "oui", "y", "yes"):
        print("Annulé.")
        return
    rep = align_local(ctx, store)
    for n in rep["removed"]:
        print(f"✓ désinstallé : {n}")
    for n in rep["installed"]:
        print(f"✓ installé : {n}")
    for m in rep["manual"]:
        what = f"mettre à jour en {m['version']}" if m["update"] else "installer"
        print(f"→ à {what} à la main : {m['name']}" + (f"  ({m['source']})" if m["source"] else ""))
    for e in rep["errors"]:
        print(f"✗ {e}")


def cmd_formats(ctx: Ctx, store: Store, args):
    sync(ctx, store)
    if args.none:
        set_format_policy(ctx, store, [])
    elif args.unwanted:
        set_format_policy(ctx, store, args.unwanted)
    st = build_state(ctx, store)
    uw = st["unwanted_formats"]
    print("Formats à retirer partout : " + (", ".join(uw) if uw else "aucun (tout est gardé)"))
    todo = [(p, p["drop"][ctx.machine_id]) for p in st["plugins"] if ctx.machine_id in p["drop"]]
    kept = [p for p in st["plugins"] if (p["on"].get(ctx.machine_id) or {}).get("kept_unwanted")]
    for p, f in todo:
        print(f"  − {p['name']} : {', '.join(f)}")
    for p in kept:
        print(f"  = {p['name']} : seul format disponible ({p['on'][ctx.machine_id]['kept_unwanted']}), conservé")
    if not todo:
        print("Rien à retirer sur ce Mac.")
        return
    if not args.apply:
        print("Pour les mettre à la Corbeille : pluginsync.py formats --apply")
        return
    if not args.yes and input(f"Retirer {len(todo)} format(s) de ce Mac ? [o/N] ").strip().lower() not in ("o", "oui", "y", "yes"):
        print("Annulé.")
        return
    rep = drop_formats_local(ctx, store)
    print(f"✓ {rep['count']} bundle(s) à la Corbeille.")


def cmd_share(ctx: Ctx, store: Store, args):
    sync(ctx, store)
    p = _find_key(ctx, store, args.name)
    meta = share_bundle(ctx, store, p["key"])
    size = sum(f["size"] for f in meta["formats"].values()) / 1e6
    print(f"✓ {p['name']} partagé ({', '.join(meta['formats'])}, {size:.1f} Mo).")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="pluginsync", description="Synchronise tes plug-ins audio entre tes Mac.")
    ap.add_argument("--sync-dir", help="dossier synchronisé (défaut : iCloud Drive/PluginSync)")
    ap.add_argument("--name", help="nom de ce Mac (défaut : nom de l'ordinateur)")
    ap.add_argument("--version", action="version", version=VERSION)
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("setup", help="initialise le dossier synchronisé sur ce Mac")
    sub.add_parser("scan", help="scanne ce Mac et publie son inventaire")
    s = sub.add_parser("status", help="affiche les différences entre tes Mac")
    s.add_argument("--all", action="store_true", help="tout afficher, y compris l'identique")
    s.add_argument("--vendor", help="seulement les plug-ins de cet éditeur (ex. FabFilter)")
    u = sub.add_parser("uninstall", help="désinstalle un plug-in de ce Mac (Corbeille)")
    u.add_argument("name")
    u.add_argument("--format", action="append", choices=FORMAT_ORDER, help="seulement ce(s) format(s)")
    u.add_argument("--yes", "-y", action="store_true")
    a = sub.add_parser("apply", help="exécute les demandes en attente pour ce Mac")
    a.add_argument("--yes", "-y", action="store_true")
    fo = sub.add_parser("formats", help="formats à retirer partout (ex. VST AAX) et retrait sur ce Mac")
    fo.add_argument("--unwanted", nargs="+", choices=FORMAT_ORDER, help="formats à retirer sur tous les Macs")
    fo.add_argument("--none", action="store_true", help="tout garder")
    fo.add_argument("--apply", action="store_true", help="retire maintenant ces formats de ce Mac")
    fo.add_argument("--yes", "-y", action="store_true")
    ms = sub.add_parser("master", help="affiche ou choisit le Mac maître (référence)")
    ms.add_argument("machine", nargs="?", help="nom du Mac, « moi », ou « aucun »")
    al = sub.add_parser("align", help="aligne ce Mac sur le Mac maître")
    al.add_argument("--yes", "-y", action="store_true")
    sh = sub.add_parser("share", help="partage le bundle d'un plug-in via le dossier synchronisé")
    sh.add_argument("name")
    ui = sub.add_parser("ui", help="ouvre l'interface dans le navigateur (défaut)")
    ui.add_argument("--port", type=int, default=0)
    ui.add_argument("--no-browser", action="store_true")
    ui.add_argument("--exit-with-parent", action="store_true", help=argparse.SUPPRESS)
    args = ap.parse_args(argv)

    try:
        ctx = load_ctx(args.sync_dir, args.name)
        store = Store(ctx.sync_dir)
        cmd = args.cmd or "ui"
        if cmd == "setup":
            cmd_setup(ctx, store, args)
        elif cmd == "scan":
            inv = sync(ctx, store)
            print(f"✓ {len(inv['plugins'])} plug-ins publiés pour {ctx.machine_name}.")
        elif cmd == "status":
            cmd_status(ctx, store, args)
        elif cmd == "uninstall":
            cmd_uninstall(ctx, store, args)
        elif cmd == "apply":
            cmd_apply(ctx, store, args)
        elif cmd == "formats":
            cmd_formats(ctx, store, args)
        elif cmd == "master":
            cmd_master(ctx, store, args)
        elif cmd == "align":
            cmd_align(ctx, store, args)
        elif cmd == "share":
            cmd_share(ctx, store, args)
        else:
            serve(ctx, store, getattr(args, "port", 0), not getattr(args, "no_browser", False),
                  getattr(args, "exit_with_parent", False))
    except PluginSyncError as e:
        print(f"✗ {e}", file=sys.stderr)
        return 1
    return 0


# ----------------------------------------------------------------------------
# Page HTML (servie en local uniquement)
# ----------------------------------------------------------------------------

UI_HTML = r"""<!doctype html>
<html lang="fr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>PluginSync</title>
<style>
:root{--bg:#f5f5f3;--card:#fff;--fg:#1d1d1f;--muted:#6e6e73;--line:#e4e4e0;--accent:#2f6fde;
--ok:#2e7d4f;--warn:#a8670f;--bad:#c0392b;--chip:#efefeb;--hl:#fff8e6}
@media (prefers-color-scheme:dark){:root{--bg:#161617;--card:#1f1f21;--fg:#f2f2f2;--muted:#9a9aa0;
--line:#303033;--accent:#6b9bf2;--ok:#5cba84;--warn:#e0a84a;--bad:#e46a5e;--chip:#2b2b2e;--hl:#2a2617}}
*{box-sizing:border-box}
body{margin:0;font:14px/1.45 -apple-system,BlinkMacSystemFont,"Helvetica Neue",Arial,sans-serif;background:var(--bg);color:var(--fg)}
header{position:sticky;top:0;z-index:5;background:var(--bg);border-bottom:1px solid var(--line);padding:16px 28px 12px}
h1{font-size:19px;margin:0 0 12px;display:flex;align-items:center;gap:10px}
h1 small{font-weight:400;color:var(--muted);font-size:12px}
.row{display:flex;gap:10px;flex-wrap:wrap;align-items:center}
.spacer{flex:1}
.mcard{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:8px 12px;min-width:180px}
.mcard.me{border-color:var(--accent)}
.mcard.hint{color:var(--muted);max-width:420px;font-size:12.5px}
.mcard.master{box-shadow:inset 0 0 0 1px var(--warn)}
.tag.master{color:var(--warn);border-color:var(--warn)}.tag.slave{color:var(--muted);border-color:var(--line)}
.mrole{margin-top:3px}
.pend.update{background:rgba(168,103,15,.14);color:var(--warn)}
.pend.align{font-weight:500}
.banner.info{background:var(--card);border-color:var(--line)}
.checks{list-style:none;padding-left:2px!important}.checks li{margin:3px 0}.checks label{cursor:pointer}
.checks input{margin-right:6px;vertical-align:-1px}
.fmt.drop{text-decoration:line-through;color:var(--bad);background:rgba(192,57,43,.12)}
.fx{border:none;background:none;padding:0 0 0 3px;margin:0;font-size:11px;line-height:1;color:var(--muted);cursor:pointer;border-radius:0}
.fx:hover{color:var(--bad)}
.fopt{display:block;margin:9px 0;cursor:pointer}.fopt input{margin-right:7px}
details summary{cursor:pointer;color:var(--accent);font-size:12.5px;margin:6px 0}
.mname{font-weight:600}.msub{color:var(--muted);font-size:12px}
.tag{font-size:10.5px;font-weight:600;color:var(--accent);border:1px solid var(--accent);border-radius:20px;padding:0 6px;margin-left:4px;vertical-align:1px}
button{font:inherit;font-size:12.5px;border:1px solid var(--line);background:var(--card);color:var(--fg);border-radius:7px;padding:4px 10px;cursor:pointer}
button:hover{border-color:var(--accent)}
button.primary{background:var(--accent);border-color:var(--accent);color:#fff}
button.danger{color:var(--bad)}
button.link{border:none;background:none;color:var(--accent);padding:0 2px;font-size:12px}
button:disabled{opacity:.5;cursor:default}
.toolbar{margin-top:12px}
.chips button{border-radius:20px}
.chips button.on{background:var(--fg);color:var(--bg);border-color:var(--fg)}
input[type=search]{font:inherit;padding:5px 10px;border-radius:7px;border:1px solid var(--line);background:var(--card);color:var(--fg);width:240px}
main{padding:16px 28px 60px}
.banner{background:var(--hl);border:1px solid var(--warn);border-radius:10px;padding:10px 14px;margin-bottom:14px}
.banner ul{margin:6px 0 8px;padding-left:20px}
table{width:100%;border-collapse:collapse;background:var(--card);border:1px solid var(--line);border-radius:10px;overflow:hidden}
th,td{text-align:left;padding:8px 12px;border-bottom:1px solid var(--line);vertical-align:top}
th{font-size:11.5px;text-transform:uppercase;letter-spacing:.04em;color:var(--muted);font-weight:600;background:var(--card)}
tr:last-child td{border-bottom:none}
tr.ignored td{opacity:.55}
.pname{font-weight:600}.vendor{color:var(--muted);font-size:12px;cursor:pointer}.vendor:hover{color:var(--accent);text-decoration:underline}
select{font:inherit;font-size:13px;padding:5px 8px;border-radius:7px;border:1px solid var(--line);background:var(--card);color:var(--fg);max-width:240px}
select.on{border-color:var(--accent);color:var(--accent);font-weight:600}
.ver{font-variant-numeric:tabular-nums}
.fmt{display:inline-block;font-size:10.5px;background:var(--chip);border-radius:4px;padding:0 5px;margin:2px 3px 0 0}
.absent{color:var(--muted)}
.status{font-size:12px;white-space:nowrap}
.s-same{color:var(--ok)}.s-version,.s-formats{color:var(--warn)}.s-partial{color:var(--bad)}
.pend{display:inline-block;margin-top:4px;font-size:11.5px;font-weight:600;border-radius:5px;padding:1px 6px}
.pend.install{background:rgba(47,111,222,.12);color:var(--accent)}
.pend.remove{background:rgba(192,57,43,.12);color:var(--bad)}
.cellbtns{margin-top:5px;display:flex;gap:5px;flex-wrap:wrap}
.acts{display:flex;gap:4px;flex-wrap:wrap}
.acts button{font-size:11.5px;padding:2px 7px}
.meta{font-size:11.5px;color:var(--muted);margin-top:3px}
.meta a{color:var(--accent)}
.empty{padding:40px;text-align:center;color:var(--muted)}
#toast{position:fixed;bottom:18px;left:50%;transform:translateX(-50%);background:var(--fg);color:var(--bg);padding:9px 16px;border-radius:9px;font-size:13px;opacity:0;transition:opacity .2s;pointer-events:none;max-width:80vw}
#toast.show{opacity:1}#toast.err{background:var(--bad);color:#fff}
#busy{position:fixed;inset:0;background:rgba(0,0,0,.08);display:none;cursor:progress}
dialog{border:1px solid var(--line);border-radius:12px;background:var(--card);color:var(--fg);max-width:560px}
dialog h3{margin-top:0}
</style></head>
<body>
<header>
  <h1>PluginSync <small id="sub"></small></h1>
  <div class="row" id="machines"></div>
  <div class="row toolbar">
    <div class="row chips" id="chips"></div>
    <input type="search" id="q" placeholder="Rechercher un plug-in ou un éditeur…">
    <select id="vendor" title="Filtrer par éditeur"></select>
    <div class="spacer"></div>
    <button id="b-formats" title="Formats de plug-ins à garder sur tous tes Macs">Formats…</button>
    <button id="b-scan">Rescanner</button>
    <button id="b-au" title="Force macOS/Logic à revalider les Audio Units">Vider le cache AU</button>
    <button id="b-quit">Quitter</button>
  </div>
</header>
<main>
  <div id="banner"></div>
  <div id="list"></div>
</main>
<div id="toast"></div><div id="busy"></div>
<dialog id="dlg"><div id="dlg-body"></div><div class="row" style="justify-content:flex-end;margin-top:14px"><button onclick="dlg.close()">Fermer</button></div></dialog>
<script>
const TOKEN="__TOKEN__";
const IN_APP=new URLSearchParams(location.search).has("app");
let S=null, filter="diff", query="", vendor="", fdetails=false;
const unchecked=new Set();  // écarts décochés dans la bannière d'alignement
const $=s=>document.querySelector(s);
const esc=s=>String(s??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const dlg=$("#dlg");

async function api(path, body){
  const opt={headers:{"X-PluginSync-Token":TOKEN}};
  if(body!==undefined){opt.method="POST";opt.headers["Content-Type"]="application/json";opt.body=JSON.stringify(body)}
  const r=await fetch(path,opt); const j=await r.json().catch(()=>({}));
  if(!r.ok) throw new Error(j.error||r.statusText);
  return j;
}
async function act(name, body={}, okMsg){
  $("#busy").style.display="block";
  try{ const j=await api("/api/"+name, body); if(j.state){S=j.state;render()} if(okMsg) toast(okMsg); return j.result; }
  catch(e){ toast(e.message,true); }
  finally{ $("#busy").style.display="none"; }
}
function toast(msg, err){ const t=$("#toast"); t.textContent=msg; t.className="show"+(err?" err":""); clearTimeout(t._h); t._h=setTimeout(()=>t.className="",err?6000:2600); }
function ago(iso){ if(!iso) return "jamais"; const s=(Date.now()-new Date(iso))/1000;
  if(s<90) return "à l'instant"; if(s<3600) return "il y a "+Math.round(s/60)+" min";
  if(s<86400) return "il y a "+Math.round(s/3600)+" h"; return "il y a "+Math.round(s/86400)+" j"; }
const mname=id=>(S.machines.find(m=>m.machine_id===id)||{}).machine_name||"?";

function groups(byVendor=true){
  const P=byVendor&&vendor?S.plugins.filter(p=>p.vendor_key===vendor):S.plugins;
  return {
    diff:{label:"Différences", items:P.filter(p=>!p.ignored && (p.status!=="same"||Object.keys(p.pending).length))},
    todo:{label:"Demandes en cours", items:P.filter(p=>Object.keys(p.pending).length)},
    all:{label:"Tout", items:P},
    ignored:{label:"Ignorés", items:P.filter(p=>p.ignored)},
  };
}
function statusText(p){
  if(p.status==="same") return "✓ Identique";
  if(p.status==="version") return "≠ Versions";
  if(p.status==="formats") return "≈ Formats différents";
  const miss=S.machines.filter(m=>!p.on[m.machine_id]).map(m=>m.machine_name);
  return "Manque sur "+miss.join(", ");
}
function B(act,label,p,m,cls=""){return `<button class="${cls}" data-act="${act}" data-p="${esc(p)}" data-m="${esc(m||"")}">${label}</button>`}

// Badges de formats : barrés = à retirer ; × = retirer ce format (ici : tout de suite,
// sur l'autre Mac : demande) ; ↺ = annuler une demande de retrait.
function fmtBadges(p,id,o){
  const drop=p.drop[id]||[], req=p.fpending[id]||[], me=id===S.me;
  const attrs=f=>`data-p="${esc(p.key)}" data-m="${esc(id)}" data-f="${f}"`;
  return `<div>${o.formats.map(f=>{
    const d=drop.includes(f), r=req.includes(f);
    const x = r ? `<button class="fx" data-act="fmt-cancel" ${attrs(f)} title="Annuler la demande de retrait">↺</button>`
      : (o.formats.length>1 && (me||!d)) ? `<button class="fx" data-act="fmt-drop" ${attrs(f)} title="${me?"Retirer ce format de ce Mac":"Demander le retrait de ce format sur ce Mac"}">×</button>` : "";
    return `<span class="fmt${d?" drop":""}" title="${d?(r?"Retrait demandé":"Format inutile : à retirer"):""}">${FL(f)}${x}</span>`;
  }).join("")}</div>${o.kept_unwanted?`<div class="meta">seul format disponible (${FL(o.kept_unwanted)}) : gardé</div>`:""}`;
}

function cell(p,m){
  const id=m.machine_id, me=id===S.me, o=p.on[id], pend=p.pending[id];
  let h = o ? `<div class="ver">${esc(o.version||"?")}</div>${fmtBadges(p,id,o)}`
            : `<div class="absent">—</div>`;
  let btns="";
  if(pend){
    h+=`<div><span class="pend ${pend}">${pend==="install"?"À installer":"À désinstaller"}</span> ${B("cancel","annuler",p.key,id,"link")}</div>`;
    if(me && pend==="remove") btns+=B("uninstall","Désinstaller maintenant",p.key,id,"danger");
    if(me && pend==="install"){ if(p.shared) btns+=B("install","Installer le bundle",p.key,id,"primary"); if(p.source) btns+=B("open_source","Télécharger ↗",p.key,id); }
  } else if(p.align[id]){
    const a=p.align[id], ref=p.on[S.master];
    h+=`<div><span class="pend align ${a}" title="Pour copier le Mac maître">${a==="install"?"Manque (maître)":a==="remove"?"En trop (maître)":"À mettre à jour → "+esc(ref.version)}</span></div>`;
    if(o) btns+= me ? B("uninstall","Désinstaller",p.key,id,"danger") : B("want-absent","Désinstaller là-bas",p.key,id,"danger");
    else if(me && p.shared) btns+=B("install","Installer le bundle",p.key,id,"primary");
    if(me && a!=="remove" && p.source) btns+=B("open_source","Télécharger ↗",p.key,id);
  } else if(o){
    btns+= me ? B("uninstall","Désinstaller",p.key,id,"danger") : B("want-absent","Désinstaller là-bas",p.key,id,"danger");
  } else {
    if(me){ if(p.shared) btns+=B("install","Installer le bundle",p.key,id,"primary"); else btns+=B("want-present","À installer ici",p.key,id); if(p.source) btns+=B("open_source","Télécharger ↗",p.key,id); }
    else btns+=B("want-present","Installer là-bas",p.key,id);
  }
  return h+(btns?`<div class="cellbtns">${btns}</div>`:"");
}

// Menu des éditeurs : compte les plug-ins de l'onglet courant (Différences, Tout…).
function renderVendors(){
  const pool=groups(false)[filter].items, all=new Map();
  for(const p of S.plugins) if(!all.has(p.vendor_key)) all.set(p.vendor_key,p.vendor||"Éditeur inconnu");
  const n=new Map(); for(const p of pool) n.set(p.vendor_key,(n.get(p.vendor_key)||0)+1);
  const keys=[...all.keys()].filter(k=>n.get(k)||k===vendor).sort((a,b)=>all.get(a).localeCompare(all.get(b),"fr",{sensitivity:"base"}));
  const sel=$("#vendor");
  sel.innerHTML=`<option value="">Tous les éditeurs (${keys.length})</option>`+
    keys.map(k=>`<option value="${esc(k)}"${k===vendor?" selected":""}>${esc(all.get(k))} · ${n.get(k)||0}</option>`).join("");
  sel.className=vendor?"on":"";
}
function setVendor(k){ vendor=(k===vendor)?"":k; render(); window.scrollTo(0,0); }

const FL=f=>f==="VST"?"VST2":f;  // affichage : « VST2 » pour ne pas confondre avec le VST3
const dropCount=id=>S.plugins.reduce((a,p)=>a+((p.drop[id]||[]).length),0);
const FMT_EXT={AU:".component",VST3:".vst3",VST:".vst",CLAP:".clap",AAX:".aaxplugin"};
const FMT_INFO={AU:"Logic Pro, GarageBand, MainStage",VST3:"Ableton Live, Cubase, Reaper, FL Studio, Studio One…",
  VST:"VST2 : ancien format, remplacé par le VST3",CLAP:"Bitwig, Reaper…",AAX:"Pro Tools uniquement"};

// Bannière des formats à retirer de CE Mac (règle commune + demandes ponctuelles).
function formatsBanner(){
  const items=S.plugins.filter(p=>p.drop[S.me]);
  if(!items.length) return "";
  const per={}; items.forEach(p=>p.drop[S.me].forEach(f=>{per[f]=(per[f]||0)+1}));
  return `<div class="banner"><b>Formats à retirer de ce Mac</b>
    <span class="meta">${Object.entries(per).map(([f,c])=>`${FL(f)} : ${c}`).join(" · ")}${S.unwanted_formats.length?` — règle : retirer ${S.unwanted_formats.map(FL).join(", ")}`:""}</span>
    <details ${fdetails?"open":""} id="fdetails"><summary>Voir le détail (${items.length} plug-in${items.length>1?"s":""})</summary>
    <ul class="checks">${items.map(p=>`<li><label><input type="checkbox" data-fdrop="${esc(p.key)}" ${unchecked.has("f:"+p.key)?"":"checked"}>
      <b>${esc(p.name)}</b> <span class="meta">${esc(p.vendor)} · ${p.drop[S.me].map(FL).join(", ")}${(p.fpending[S.me]||[]).length?" · demandé":""}</span></label></li>`).join("")}</ul></details>
    <button class="primary" id="b-drop"></button>
    <span class="meta">Direction la Corbeille. Le dernier format d'un plug-in n'est jamais retiré.</span></div>`;
}
function dropSelection(){ return S.plugins.filter(p=>p.drop[S.me] && !unchecked.has("f:"+p.key)); }
function updateDropBtn(){
  const b=$("#b-drop"); if(!b) return;
  const n=dropSelection().reduce((a,p)=>a+p.drop[S.me].length,0);
  b.textContent=`Retirer (${n} format${n>1?"s":""})`; b.disabled=!n;
}

// Bannière du mode maître : sur l'esclave, la liste des écarts à corriger (cases à cocher) ;
// sur le maître, un simple rappel de ce que l'autre Mac aura à faire.
function alignBanner(){
  if(!S.master) return "";
  const master=S.machines.find(m=>m.machine_id===S.master);
  if(S.master===S.me){
    const lines=S.machines.filter(m=>m.machine_id!==S.me).map(m=>{
      const n=S.plugins.filter(p=>p.align[m.machine_id]).length;
      return n?`« ${esc(m.machine_name)} » a ${n} écart${n>1?"s":""} avec ce Mac : ils lui seront proposés à la prochaine ouverture de PluginSync.`
              :`« ${esc(m.machine_name)} » est aligné sur ce Mac. ✓`;
    });
    return `<div class="banner info"><b>Ce Mac est le maître.</b> ${lines.join(" ")}</div>`;
  }
  const items=S.plugins.filter(p=>p.align[S.me]);
  if(!items.length) return `<div class="banner info">✓ Ce Mac est aligné sur le maître « ${esc(master.machine_name)} ».</div>`;
  const verb={install:"Installer",remove:"Désinstaller",update:"Mettre à jour"};
  const old=(Date.now()-new Date(master.scanned_at))/86400000>7;
  const n=items.filter(p=>!unchecked.has(p.key)).length;
  return `<div class="banner"><b>Aligner ce Mac sur le maître « ${esc(master.machine_name)} »</b>
    <span class="meta">— maître scanné ${ago(master.scanned_at)}${old?" : ouvre PluginSync dessus pour un inventaire à jour":""}</span>
    <ul class="checks">${items.map(p=>{const a=p.align[S.me];return `<li><label><input type="checkbox" data-align="${esc(p.key)}" ${unchecked.has(p.key)?"":"checked"}>
      ${verb[a]} <b>${esc(p.name)}</b> <span class="meta">${esc(p.vendor)}${a==="update"?` · ${esc(p.on[S.me].version)} → ${esc(p.on[S.master].version)}`:""}${a!=="remove"&&!(a==="install"&&p.shared)?" · installeur de l'éditeur":""}</span></label></li>`}).join("")}</ul>
    <button class="primary" id="b-align" ${n?"":"disabled"}>Aligner (${n})</button>
    <span class="meta">Décoche un écart pour le laisser tel quel cette fois-ci, ou « Ignorer » le plug-in pour l'exclure durablement.</span></div>`;
}

function render(){
  const ms=S.machines;
  $("#sub").textContent="v"+S.version+" · dossier : "+S.sync_dir;
  const role=m=>S.master===m.machine_id?'<span class="tag master">MAÎTRE</span>':S.master?'<span class="tag slave">SUIT LE MAÎTRE</span>':"";
  const roleBtn=m=>ms.length<2?"":S.master===m.machine_id?`<button class="link" data-role="">Retirer le rôle de maître</button>`:`<button class="link" data-role="${esc(m.machine_id)}">Définir comme maître</button>`;
  $("#machines").innerHTML=ms.map(m=>`<div class="mcard ${m.machine_id===S.me?"me":""} ${S.master===m.machine_id?"master":""}"><div class="mname">${esc(m.machine_name)}${m.machine_id===S.me?'<span class="tag">CE MAC</span>':""}${role(m)}</div><div class="msub">${m.count} plug-ins · scanné ${ago(m.scanned_at)}${dropCount(m.machine_id)?` · <span style="color:var(--bad)">${dropCount(m.machine_id)} format${dropCount(m.machine_id)>1?"s":""} en trop</span>`:""}</div><div class="mrole">${roleBtn(m)}</div></div>`).join("")
    +(ms.length<2?`<div class="mcard hint">Un seul Mac pour l'instant. Installe l'app <b>PluginSync</b> sur ton autre Mac et ouvre-la : il apparaîtra ici.</div>`:"");

  const G=groups();
  $("#chips").innerHTML=Object.entries(G).map(([k,g])=>`<button class="${k===filter?"on":""}" data-filter="${k}">${g.label} · ${g.items.length}</button>`).join("");
  renderVendors();

  const mine=S.plugins.filter(p=>p.pending[S.me]);
  $("#banner").innerHTML = alignBanner() + formatsBanner() + (mine.length ? `<div class="banner"><b>${mine.length} demande${mine.length>1?"s":""} pour ce Mac</b>
    <ul>${mine.map(p=>`<li>${p.pending[S.me]==="install"?"Installer":"Désinstaller"} <b>${esc(p.name)}</b>${p.pending[S.me]==="install"&&!p.shared?" <span class='meta'>(installation manuelle"+(p.source?"":", aucune source enregistrée")+")</span>":""}</li>`).join("")}</ul>
    <button class="primary" id="b-apply">Appliquer</button></div>` : "");
  updateDropBtn();
  const fd=$("#fdetails"); if(fd) fd.addEventListener("toggle",()=>{fdetails=fd.open});

  const q=query.trim().toLowerCase();
  const items=G[filter].items.filter(p=>!q||p.name.toLowerCase().includes(q)||p.vendor.toLowerCase().includes(q));
  if(!items.length){
    const vname=vendor?$("#vendor").selectedOptions[0].text.split(" · ")[0]:"";
    $("#list").innerHTML=`<div class="empty">${vendor&&!q?(filter==="diff"?`Aucune différence pour ${esc(vname)} : tes Mac sont à jour. 🎉`:`Aucun plug-in ${esc(vname)} ici.`):filter==="diff"&&!q?(ms.length>1?"Aucune différence : tes Mac ont les mêmes plug-ins. 🎉":"Rien à comparer tant que l'autre Mac n'a pas été scanné."):"Aucun plug-in."}</div>`;
    return;
  }
  $("#list").innerHTML=`<table><thead><tr><th>Plug-in</th>${ms.map(m=>`<th>${esc(m.machine_name)}${m.machine_id===S.me?" (ce Mac)":""}</th>`).join("")}<th>État</th><th>Options</th></tr></thead><tbody>`+
   items.map(p=>{
     const onMe=!!p.on[S.me];
     const meta=[];
     if(p.source) meta.push(`<a href="#" data-act="open_source" data-p="${esc(p.key)}">source ↗</a>`);
     if(p.shared) meta.push(`bundle partagé v${esc(p.shared.version)} (${p.shared.formats.join("/")}) par ${esc(p.shared.shared_by)}`);
     return `<tr class="${p.ignored?"ignored":""}">
      <td><div class="pname">${esc(p.name)}</div><div class="vendor" data-vendor="${esc(p.vendor_key)}" title="Voir tous les plug-ins de cet éditeur">${esc(p.vendor||"Éditeur inconnu")}</div>${meta.length?`<div class="meta">${meta.join(" · ")}</div>`:""}</td>
      ${ms.map(m=>`<td>${cell(p,m)}</td>`).join("")}
      <td class="status s-${p.status}">${p.ignored?"Ignoré":statusText(p)}</td>
      <td><div class="acts">
        ${B(p.ignored?"unignore":"ignore",p.ignored?"Ne plus ignorer":"Ignorer",p.key,"")}
        ${B("source",p.source?"Modifier la source":"Source…",p.key,"")}
        ${onMe?B("share",p.shared?"Re-partager":"Partager le bundle",p.key,""):""}
        ${p.shared?B("unshare","Retirer le bundle",p.key,""):""}
        ${onMe?B("reveal","Finder",p.key,""):""}
      </div></td></tr>`;
   }).join("")+`</tbody></table>`;
}

document.addEventListener("click", async ev=>{
  const f=ev.target.closest("[data-filter]"); if(f){filter=f.dataset.filter;render();return;}
  const v=ev.target.closest("[data-vendor]"); if(v){setVendor(v.dataset.vendor);return;}
  if(ev.target.id==="b-apply") return applyPending();
  if(ev.target.id==="b-align") return alignNow();
  if(ev.target.id==="b-drop") return dropNow();
  if(ev.target.id==="b-formats") return openFormats();
  if(ev.target.id==="b-fsave") return saveFormats();
  const r=ev.target.closest("[data-role]"); if(r) return setMaster(r.dataset.role);
  const b=ev.target.closest("[data-act]"); if(!b) return;
  ev.preventDefault();
  const key=b.dataset.p, m=b.dataset.m, p=S.plugins.find(x=>x.key===key);
  switch(b.dataset.act){
    case "uninstall":{
      const paths=(p.on[S.me]||{}).paths||[];
      if(!confirm(`Désinstaller ${p.name} de ce Mac ?\n\nCes éléments iront à la Corbeille :\n${paths.join("\n")}`)) return;
      const others=S.machines.filter(x=>x.machine_id!==S.me && p.on[x.machine_id]);
      await act("uninstall",{plugin:key},`${p.name} est dans la Corbeille. Relance ton DAW.`);
      for(const o of others){ if(confirm(`${p.name} est aussi sur « ${o.machine_name} ». Le désinstaller là-bas aussi (à la prochaine ouverture de PluginSync sur ce Mac) ?`)) await act("want",{plugin:key,target:o.machine_id,state:"absent"},"Demande enregistrée."); }
      break;}
    case "want-absent":
      if(confirm(`Demander la désinstallation de ${p.name} sur « ${mname(m)} » ?\nElle sera proposée la prochaine fois que tu ouvriras PluginSync sur ce Mac.`))
        await act("want",{plugin:key,target:m,state:"absent"},"Demande enregistrée.");
      break;
    case "want-present":
      await act("want",{plugin:key,target:m,state:"present"}, m===S.me?"Ajouté à ta liste « à installer ».":`Demande enregistrée pour « ${mname(m)} ».`);
      if(!p.source && !p.shared && confirm("Ajouter l'URL de téléchargement (page de l'éditeur) pour la retrouver facilement sur l'autre Mac ?")) await setSource(p);
      break;
    case "cancel": await act("want",{plugin:key,target:m,state:null},"Demande annulée."); break;
    case "fmt-drop":{
      const f=b.dataset.f, label=f==="VST"?"VST2":f;
      if(m===S.me){
        const paths=((p.on[S.me]||{}).paths||[]).filter(x=>x.toLowerCase().endsWith(FMT_EXT[f]));
        if(!confirm(`Retirer le format ${label} de ${p.name} sur ce Mac ?\n\nÀ la Corbeille :\n${paths.join("\n")}`)) return;
        await act("uninstall",{plugin:key,formats:[f]},`${label} retiré de ${p.name}.`);
      } else {
        await act("want",{plugin:key,target:m,state:"absent",format:f},`Retrait du ${label} demandé sur « ${mname(m)} ».`);
      }
      break;}
    case "fmt-cancel": await act("want",{plugin:key,target:m,state:null,format:b.dataset.f},"Demande annulée."); break;
    case "install": await act("install",{plugin:key},`${p.name} installé dans ~/Library/Audio/Plug-Ins.`); break;
    case "open_source": await act("open_source",{plugin:key}); break;
    case "ignore": await act("ignore",{plugin:key,value:true},`${p.name} ignoré.`); break;
    case "unignore": await act("ignore",{plugin:key,value:false}); break;
    case "source": await setSource(p); break;
    case "share":
      if(confirm(`Copier ${p.name} (zippé) dans le dossier synchronisé pour pouvoir l'installer en un clic sur l'autre Mac ?\n\nÀ réserver aux plug-ins gratuits ou sans activation : les plug-ins sous licence (iLok, compte éditeur…) passent par leur installeur.`))
        await act("share",{plugin:key},"Bundle partagé.");
      break;
    case "unshare": if(confirm("Supprimer le bundle partagé du dossier synchronisé ?")) await act("unshare",{plugin:key},"Bundle retiré."); break;
    case "reveal": await act("reveal",{plugin:key}); break;
  }
});
document.addEventListener("change", ev=>{
  const fc=ev.target.closest("[data-fdrop]");
  if(fc){ if(fc.checked) unchecked.delete("f:"+fc.dataset.fdrop); else unchecked.add("f:"+fc.dataset.fdrop); updateDropBtn(); return; }
  const c=ev.target.closest("[data-align]"); if(!c) return;
  if(c.checked) unchecked.delete(c.dataset.align); else unchecked.add(c.dataset.align);
  render();
});
async function setMaster(id){
  if(id){
    const name=mname(id), other=S.machines.filter(m=>m.machine_id!==id).map(m=>`« ${m.machine_name} »`).join(", ");
    if(!confirm(`Faire de « ${name} » le Mac maître ?\n\n${other} devra avoir exactement les mêmes plug-ins : PluginSync y proposera d'installer ce qui manque et de désinstaller ce qui est en trop. Rien n'est fait sans ta confirmation, et les plug-ins « ignorés » ne sont jamais touchés.`)) return;
    await act("master",{machine:id},`« ${name} » est le maître.`);
  } else {
    if(!confirm("Retirer le rôle de maître ?\n\nLes Macs redeviennent égaux : plus d'alignement proposé.")) return;
    await act("master",{machine:null},"Plus de maître : les Macs sont égaux.");
  }
}
function openFormats(){
  const cnt={}; S.plugins.forEach(p=>{const o=p.on[S.me]; if(o) o.formats.forEach(f=>cnt[f]=(cnt[f]||0)+1)});
  $("#dlg-body").innerHTML=`<h3>Formats à garder</h3>
    <p class="meta">Règle commune à tous tes Macs. Décoche un format pour le retirer partout : chaque Mac te proposera de mettre ces bundles à la Corbeille. Le dernier format d'un plug-in n'est jamais retiré.</p>
    ${["AU","VST3","VST","CLAP","AAX"].map(f=>`<label class="fopt"><input type="checkbox" data-keep="${f}" ${S.unwanted_formats.includes(f)?"":"checked"}>
      <b>${f==="VST"?"VST2":f}</b> <span class="meta">${FMT_INFO[f]} · ${cnt[f]||0} sur ce Mac</span></label>`).join("")}
    <div class="row" style="margin-top:12px"><button class="primary" id="b-fsave">Enregistrer</button></div>`;
  dlg.showModal();
}
async function saveFormats(){
  const unwanted=[...document.querySelectorAll("[data-keep]")].filter(c=>!c.checked).map(c=>c.dataset.keep);
  if(unwanted.length===5){ toast("Garde au moins un format.",true); return; }
  if(unwanted.includes("AU") && !confirm("Retirer l'AU ?\n\nLogic Pro, GarageBand et MainStage n'utilisent QUE le format AU : ces plug-ins disparaîtraient de Logic.")) return;
  dlg.close();
  await act("formats",{unwanted}, unwanted.length?`Formats à retirer : ${unwanted.map(f=>f==="VST"?"VST2":f).join(", ")}.`:"Tous les formats sont gardés.");
}
async function dropNow(){
  const items=dropSelection(); const n=items.reduce((a,p)=>a+p.drop[S.me].length,0);
  if(!confirm(`Mettre à la Corbeille ${n} bundle${n>1?"s":""} de formats inutiles sur ce Mac ?\n\n${items.slice(0,12).map(p=>`${p.name} : ${p.drop[S.me].map(FL).join(", ")}`).join("\n")}${items.length>12?`\n… et ${items.length-12} autres`:""}`)) return;
  const r=await act("drop_formats",{plugins:items.map(p=>p.key)}); if(!r) return;
  items.forEach(p=>unchecked.delete("f:"+p.key));
  $("#dlg-body").innerHTML=`<h3>Formats retirés</h3><p>✓ ${r.count} bundle${r.count>1?"s":""} à la Corbeille.</p><ul>${r.removed.map(x=>`<li>${esc(x)}</li>`).join("")}</ul><p class="meta">Relance ton DAW pour qu'il rescanne ses plug-ins.</p>`;
  dlg.showModal();
}
async function alignNow(){
  const items=S.plugins.filter(p=>p.align[S.me] && !unchecked.has(p.key));
  const c={install:0,remove:0,update:0}; items.forEach(p=>c[p.align[S.me]]++);
  const parts=[]; if(c.install) parts.push(`${c.install} à installer`); if(c.remove) parts.push(`${c.remove} à désinstaller (Corbeille)`); if(c.update) parts.push(`${c.update} à mettre à jour`);
  if(!confirm(`Aligner ce Mac sur « ${mname(S.master)} » ?\n\n${parts.join(", ")}.\nLes installations sans bundle partagé et les mises à jour te seront listées avec leur lien de téléchargement.`)) return;
  const r=await act("align",{plugins:items.map(p=>p.key)}); if(!r) return;
  items.forEach(p=>unchecked.delete(p.key));
  showReport(r,"Alignement terminé");
}
async function setSource(p){
  const url=prompt(`URL de téléchargement de ${p.name} :`, p.source||"https://");
  if(url===null) return;
  await act("source",{plugin:p.key,url:url==="https://"?"":url},"Source enregistrée.");
}
async function applyPending(){
  const r=await act("apply",{}); if(r) showReport(r,"Demandes appliquées");
}
function showReport(r,title){
  let h=`<h3>${title}</h3>`;
  if(r.removed.length) h+=`<p>✓ Désinstallés (Corbeille) : ${r.removed.map(esc).join(", ")}</p>`;
  if(r.installed.length) h+=`<p>✓ Installés : ${r.installed.map(esc).join(", ")}</p>`;
  if(r.manual.length) h+=`<p>À faire avec l'installeur de l'éditeur :</p><ul>${r.manual.map(m=>`<li>${m.update?"Mettre à jour":"Installer"} ${esc(m.name)}${m.update&&m.version?" en "+esc(m.version):""} ${m.source?`— <a href="#" data-act="open_source" data-p="${esc(m.key)}">télécharger ↗</a>`:"(aucune source enregistrée)"}</li>`).join("")}</ul><p class="meta">Ces lignes disparaîtront toutes seules dès que le plug-in sera détecté.</p>`;
  if(r.errors.length) h+=`<p style="color:var(--bad)">${r.errors.map(esc).join("<br>")}</p>`;
  if(r.removed.length||r.installed.length) h+=`<p class="meta">Relance ton DAW (ou « Vider le cache AU ») pour qu'il voie les changements.</p>`;
  $("#dlg-body").innerHTML=h; dlg.showModal();
}
$("#q").addEventListener("input",e=>{query=e.target.value;render()});
$("#vendor").addEventListener("change",e=>{vendor=e.target.value;render()});
$("#b-scan").onclick=()=>act("scan",{},"Scan terminé.");
$("#b-au").onclick=()=>act("reset_au",{},"Cache AU vidé : relance Logic pour revalider les plug-ins.");
if(IN_APP) $("#b-quit").remove();  // dans l'app : ⌘Q
else $("#b-quit").onclick=async()=>{await api("/api/quit",{}).catch(()=>{});document.body.innerHTML='<div class="empty">PluginSync est arrêté. Tu peux fermer cet onglet.</div>'};
api("/api/state").then(s=>{S=s;if(!groups().diff.items.length)filter="all";render()}).catch(e=>toast(e.message,true));
</script>
</body></html>
"""


if __name__ == "__main__":
    sys.exit(main())
