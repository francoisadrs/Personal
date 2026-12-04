"""Tests de bout en bout : deux « Mac » simulés partageant un dossier synchronisé.

Lancer :  python3 -m unittest discover -s tools/pluginsync/tests -v
"""
import importlib.util
import json
import plistlib
import shutil
import tempfile
import unittest
import urllib.error
import urllib.request
import threading
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("pluginsync", HERE.parent / "pluginsync.py")
ps = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ps)


def make_bundle(root: Path, fmt_dir: str, filename: str, version: str, bid: str, au_name=None):
    b = root / fmt_dir / filename
    (b / "Contents" / "MacOS").mkdir(parents=True)
    (b / "Contents" / "MacOS" / "bin").write_bytes(b"\0" * 64)
    info = {"CFBundleIdentifier": bid, "CFBundleShortVersionString": version}
    if au_name:
        info["AudioComponents"] = [{"name": au_name}]
    with open(b / "Contents" / "Info.plist", "wb") as f:
        plistlib.dump(info, f)
    return b


class Mac:
    """Un Mac simulé : ses propres dossiers de plug-ins + le dossier synchronisé commun."""

    def __init__(self, tmp: Path, name: str, sync_dir: Path):
        self.base = tmp / name
        self.system = self.base / "Library" / "Audio" / "Plug-Ins"
        self.user = self.base / "home" / "Library" / "Audio" / "Plug-Ins"
        roots = [self.system / s for s in ("Components", "VST3", "VST", "CLAP")] + \
                [self.user / s for s in ("Components", "VST3", "VST", "CLAP")]
        self.ctx = ps.Ctx(sync_dir, "id" + name.lower(), name, scan_roots=roots,
                          user_plugin_dir=self.user, trash_dir=self.base / "Trash")
        self.store = ps.Store(sync_dir)

    def state(self):
        return ps.build_state(self.ctx, self.store)

    def plugin(self, key):
        return next(p for p in self.state()["plugins"] if p["key"] == key)


class TwoMacs(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        sync = self.tmp / "iCloud" / "PluginSync"
        self.a = Mac(self.tmp, "Studio", sync)
        self.b = Mac(self.tmp, "MacBook", sync)
        # Studio : Pro-Q 3 (AU+VST3), Valhalla (AU), Serum 1.36 (AU, dans un sous-dossier éditeur)
        make_bundle(self.a.system, "Components", "FabFilter Pro-Q 3.component", "3.21",
                    "com.fabfilter.Pro-Q.AU.3", "FabFilter: Pro-Q 3")
        make_bundle(self.a.system, "VST3", "FabFilter Pro-Q 3.vst3", "3.21", "com.fabfilter.Pro-Q.vst3.3")
        make_bundle(self.a.system, "Components", "ValhallaSupermassive.component", "2.0.0",
                    "com.valhalladsp.Supermassive", "Valhalla DSP, LLC: ValhallaSupermassive")
        make_bundle(self.a.system, "Components/Xfer", "Serum.component", "1.36", "com.xferrecords.Serum",
                    "Xfer Records: Serum")
        # MacBook : Pro-Q 3 (AU seulement), Serum 1.35, Vital (VST3, absent du Studio)
        make_bundle(self.b.system, "Components", "FabFilter Pro-Q 3.component", "3.21.0",
                    "com.fabfilter.Pro-Q.AU.3", "FabFilter: Pro-Q 3")
        make_bundle(self.b.system, "Components", "Serum.component", "1.35", "com.xferrecords.Serum",
                    "Xfer Records: Serum")
        make_bundle(self.b.user, "VST3", "Vital.vst3", "1.5.5", "audio.vital.synth")
        ps.sync(self.a.ctx, self.a.store)
        ps.sync(self.b.ctx, self.b.store)

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_scan_groups_formats_and_vendor(self):
        pl = ps.scan(self.a.ctx.scan_roots)
        self.assertEqual(sorted(pl), ["fabfilterproq3", "serum", "valhallasupermassive"])
        self.assertEqual(sorted(pl["fabfilterproq3"]["formats"]), ["AU", "VST3"])
        self.assertEqual(pl["fabfilterproq3"]["vendor"], "FabFilter")  # AU prioritaire sur bundle id
        self.assertEqual(pl["valhallasupermassive"]["vendor"], "Valhalla DSP, LLC")
        self.assertEqual(ps.scan(self.b.ctx.scan_roots)["vital"]["vendor"], "vital")

    def test_diff_statuses(self):
        st = self.a.state()
        self.assertEqual([m["machine_name"] for m in st["machines"]], ["Studio", "MacBook"])  # ce Mac d'abord
        status = {p["key"]: p["status"] for p in st["plugins"]}
        self.assertEqual(status["fabfilterproq3"], "formats")  # 3.21 == 3.21.0, AU+VST3 vs AU
        self.assertEqual(status["serum"], "version")
        self.assertEqual(status["valhallasupermassive"], "partial")
        self.assertEqual(status["vital"], "partial")
        # les chemins locaux ne sont exposés que pour ce Mac
        p = self.a.plugin("serum")
        self.assertIn("paths", p["on"]["idstudio"])
        self.assertNotIn("paths", p["on"]["idmacbook"])

    def test_remote_uninstall_request_applied_later(self):
        # Depuis le Studio, on demande de retirer Vital du MacBook (éteint).
        ps.request(self.a.ctx, self.a.store, "vital", "idmacbook", "absent", "Vital")
        self.assertEqual(self.a.plugin("vital")["pending"], {"idmacbook": "remove"})
        # Plus tard, le MacBook ouvre PluginSync et applique.
        rep = ps.apply_pending(self.b.ctx, self.b.store)
        self.assertEqual(rep["removed"], ["Vital"])
        self.assertTrue((self.b.base / "Trash" / "Vital.vst3").is_dir())
        self.assertFalse((self.b.user / "VST3" / "Vital.vst3").exists())
        # Demande close : vu de n'importe quel Mac, plus rien en attente.
        self.assertFalse(any(p["pending"] for p in self.a.state()["plugins"]))
        # Une réinstallation manuelle ultérieure n'est PAS re-supprimée (demande close, pas d'état fantôme).
        make_bundle(self.b.user, "VST3", "Vital.vst3", "1.5.5", "audio.vital.synth")
        ps.sync(self.b.ctx, self.b.store)
        self.assertEqual(self.a.plugin("vital")["pending"], {})

    def test_share_bundle_and_install_on_other_mac(self):
        ps.share_bundle(self.a.ctx, self.a.store, "valhallasupermassive")
        ps.request(self.a.ctx, self.a.store, "valhallasupermassive", "idmacbook", "present")
        rep = ps.apply_pending(self.b.ctx, self.b.store)
        self.assertEqual(rep["installed"], ["ValhallaSupermassive"])
        installed = self.b.user / "Components" / "ValhallaSupermassive.component"
        self.assertTrue((installed / "Contents" / "Info.plist").is_file())
        p = self.a.plugin("valhallasupermassive")
        self.assertEqual(p["status"], "same")
        self.assertEqual(p["pending"], {})

    def test_install_request_without_bundle_is_manual_with_source(self):
        ps.request(self.b.ctx, self.b.store, "valhallasupermassive", "idmacbook", "present")
        self.b.store.append_event(self.b.ctx, {"type": "source", "plugin": "valhallasupermassive",
                                               "url": "https://valhalladsp.com/shop/"})
        rep = ps.apply_pending(self.b.ctx, self.b.store)
        self.assertEqual(rep["manual"][0]["source"], "https://valhalladsp.com/shop/")
        self.assertEqual(self.a.plugin("valhallasupermassive")["pending"], {"idmacbook": "install"})
        # L'utilisateur lance l'installeur de l'éditeur -> la demande se clôt au scan suivant.
        make_bundle(self.b.system, "Components", "ValhallaSupermassive.component", "2.0.0",
                    "com.valhalladsp.Supermassive", "Valhalla DSP, LLC: ValhallaSupermassive")
        ps.sync(self.b.ctx, self.b.store)
        self.assertEqual(self.a.plugin("valhallasupermassive")["pending"], {})

    def test_cancel_and_ignore(self):
        ps.request(self.a.ctx, self.a.store, "vital", "idmacbook", "absent")
        ps.request(self.a.ctx, self.a.store, "vital", "idmacbook", None)
        self.assertEqual(self.a.plugin("vital")["pending"], {})
        self.b.store.append_event(self.b.ctx, {"type": "ignore", "plugin": "vital", "value": True})
        self.assertTrue(self.a.plugin("vital")["ignored"])

    def test_master_alignment(self):
        # Pas de maître : aucun alignement proposé.
        self.assertFalse(any(p["align"] for p in self.a.state()["plugins"]))
        # Le MacBook choisit le Studio comme maître (le choix est partagé via iCloud).
        ps.set_master(self.b.ctx, self.b.store, "idstudio")
        st = self.a.state()
        self.assertEqual(st["master"], "idstudio")
        align = {p["key"]: p["align"] for p in st["plugins"]}
        self.assertEqual(align["valhallasupermassive"], {"idmacbook": "install"})
        self.assertEqual(align["vital"], {"idmacbook": "remove"})
        self.assertEqual(align["serum"], {"idmacbook": "update"})       # 1.35 < 1.36
        self.assertEqual(align["fabfilterproq3"], {})                   # formats seuls : pas d'action
        # Le maître ne s'aligne jamais sur l'esclave.
        with self.assertRaises(ps.PluginSyncError):
            ps.align_local(self.a.ctx, self.a.store)
        # Ignorer exclut de l'alignement ; une demande explicite passe avant.
        self.a.store.append_event(self.a.ctx, {"type": "ignore", "plugin": "vital", "value": True})
        self.assertEqual(self.a.plugin("vital")["align"], {})
        # Alignement partiel (case décochée : Serum) avec bundle partagé pour Valhalla.
        ps.share_bundle(self.a.ctx, self.a.store, "valhallasupermassive")
        rep = ps.align_local(self.b.ctx, self.b.store, {"valhallasupermassive"})
        self.assertEqual(rep["installed"], ["ValhallaSupermassive"])
        self.assertEqual(self.b.plugin("serum")["align"], {"idmacbook": "update"})
        # Le maître désinstalle quelque chose -> l'esclave se le voit proposer automatiquement.
        ps.uninstall_local(self.a.ctx, self.a.store, "serum")
        self.assertEqual(self.b.plugin("serum")["align"], {"idmacbook": "remove"})
        rep = ps.align_local(self.b.ctx, self.b.store)
        self.assertEqual(rep["removed"], ["Serum"])
        self.assertFalse(any(p["align"] for p in self.b.state()["plugins"]))
        # Retirer le maître : retour au mode égalitaire.
        ps.set_master(self.a.ctx, self.a.store, None)
        self.assertEqual(self.b.state()["master"], "")

    def test_master_with_empty_inventory_is_refused(self):
        inv_path = self.a.store.inventory_path(self.a.ctx)
        inv = json.loads(inv_path.read_text())
        inv["plugins"] = {}
        inv_path.write_text(json.dumps(inv))
        ps.set_master(self.b.ctx, self.b.store, "idstudio")
        before = sorted(ps.scan(self.b.ctx.scan_roots))
        # align_local rescanne CE Mac (le MacBook) mais lit l'inventaire publié du maître : vide -> refus.
        with self.assertRaises(ps.PluginSyncError):
            ps.align_local(self.b.ctx, self.b.store)
        self.assertEqual(sorted(ps.scan(self.b.ctx.scan_roots)), before)

    def test_format_policy_and_drop(self):
        # Studio : Pro-Q 3 en AU + VST3 + VST2 + AAX ; « Old Synth » n'existe qu'en VST2.
        make_bundle(self.a.system, "VST", "FabFilter Pro-Q 3.vst", "3.21", "com.fabfilter.Pro-Q.vst.3")
        aax_root = self.a.base / "Avid"
        self.a.ctx.scan_roots.append(aax_root)
        make_bundle(aax_root, "", "FabFilter Pro-Q 3.aaxplugin", "3.21", "com.fabfilter.Pro-Q.aax.3")
        make_bundle(self.a.system, "VST", "Old Synth.vst", "1.0", "com.oldco.synth")
        ps.sync(self.a.ctx, self.a.store)
        self.assertEqual(self.a.plugin("fabfilterproq3")["on"]["idstudio"]["formats"], ["AU", "VST3", "VST", "AAX"])
        self.assertEqual(self.a.plugin("fabfilterproq3")["drop"], {})
        # Règle commune posée depuis le MacBook : plus de VST2 ni d'AAX.
        ps.set_format_policy(self.b.ctx, self.b.store, ["AAX", "VST"])
        st = self.a.state()
        self.assertEqual(st["unwanted_formats"], ["VST", "AAX"])
        q = self.a.plugin("fabfilterproq3")
        self.assertEqual(q["drop"], {"idstudio": ["VST", "AAX"]})
        self.assertEqual(q["status"], "formats")  # AU+VST3 vs AU (les formats inutiles ne comptent pas)
        old = self.a.plugin("oldsynth")
        self.assertEqual(old["drop"], {})  # dernier format : jamais retiré
        self.assertEqual(old["on"]["idstudio"]["kept_unwanted"], "VST")
        rep = ps.drop_formats_local(self.a.ctx, self.a.store)
        self.assertEqual(rep["count"], 2)
        self.assertEqual(self.a.plugin("fabfilterproq3")["on"]["idstudio"]["formats"], ["AU", "VST3"])
        self.assertIn("oldsynth", ps.scan(self.a.ctx.scan_roots))
        with self.assertRaises(ps.PluginSyncError):
            ps.set_format_policy(self.a.ctx, self.a.store, ps.FORMAT_ORDER)

    def test_remote_single_format_request(self):
        # Depuis le MacBook : « retire le VST3 de Pro-Q 3 sur le Studio ».
        ps.request(self.b.ctx, self.b.store, "fabfilterproq3", "idstudio", "absent", fmt="VST3")
        p = self.a.plugin("fabfilterproq3")
        self.assertEqual(p["fpending"], {"idstudio": ["VST3"]})
        self.assertEqual(p["drop"], {"idstudio": ["VST3"]})
        self.assertEqual(p["pending"], {})  # ce n'est PAS une désinstallation complète
        with self.assertRaises(ps.PluginSyncError):
            ps.request(self.b.ctx, self.b.store, "fabfilterproq3", "idstudio", "present", fmt="VST3")
        ps.drop_formats_local(self.a.ctx, self.a.store)
        p = self.a.plugin("fabfilterproq3")
        self.assertEqual(p["on"]["idstudio"]["formats"], ["AU"])
        self.assertEqual((p["fpending"], p["drop"]), ({}, {}))  # demande close
        # Réinstaller le VST3 plus tard ne le fait pas re-supprimer.
        make_bundle(self.a.system, "VST3", "FabFilter Pro-Q 3.vst3", "3.21", "com.fabfilter.Pro-Q.vst3.3")
        ps.sync(self.a.ctx, self.a.store)
        self.assertEqual(self.a.plugin("fabfilterproq3")["drop"], {})

    def test_local_uninstall_single_format(self):
        ps.uninstall_local(self.a.ctx, self.a.store, "fabfilterproq3", ["VST3"])
        self.assertEqual(self.a.plugin("fabfilterproq3")["on"]["idstudio"]["formats"], ["AU"])
        self.assertEqual(self.a.plugin("fabfilterproq3")["status"], "same")

    def test_refuses_to_trash_outside_plugin_folders(self):
        evil = self.tmp / "Documents" / "Projet.component"
        evil.mkdir(parents=True)
        with self.assertRaises(ps.PluginSyncError):
            ps.move_to_trash(self.a.ctx, [str(evil)])
        with self.assertRaises(ps.PluginSyncError):
            ps.move_to_trash(self.a.ctx, [str(self.a.system / "Components")])
        self.assertTrue(evil.exists())

    def test_journals_are_single_writer(self):
        ps.request(self.a.ctx, self.a.store, "vital", "idmacbook", "absent")
        ps.apply_pending(self.b.ctx, self.b.store)
        files = sorted(f.name for f in (self.a.store.root / "journal").iterdir())
        self.assertEqual(files, ["idmacbook.jsonl", "idstudio.jsonl"])
        for f in (self.a.store.root / "journal").iterdir():
            authors = {json.loads(l)["author"] for l in f.read_text().splitlines()}
            self.assertEqual(authors, {f.stem})

    def test_icloud_duplicate_inventory_keeps_latest(self):
        inv_path = self.a.store.inventory_path(self.a.ctx)
        old = json.loads(inv_path.read_text())
        old["scanned_at"] = "2000-01-01T00:00:00+00:00"
        old["plugins"] = {}
        (inv_path.parent / (inv_path.stem + " 2.json")).write_text(json.dumps(old))
        self.assertEqual(len(self.a.state()["machines"]), 2)
        self.assertEqual(self.a.state()["machines"][0]["count"], 3)

    def test_http_api_requires_token(self):
        httpd, token = ps.make_server(self.a.ctx, self.a.store)
        port = httpd.server_address[1]
        t = threading.Thread(target=httpd.serve_forever, daemon=True)
        t.start()
        try:
            base = f"http://127.0.0.1:{port}"
            html = urllib.request.urlopen(base + "/").read().decode()
            self.assertIn(token, html)
            with self.assertRaises(urllib.error.HTTPError) as cm:
                urllib.request.urlopen(urllib.request.Request(base + "/api/scan", data=b"{}", method="POST"))
            self.assertEqual(cm.exception.code, 403)
            req = urllib.request.Request(base + "/api/want", method="POST",
                                         data=json.dumps({"plugin": "serum", "target": "idmacbook",
                                                          "state": "present"}).encode(),
                                         headers={"X-PluginSync-Token": token,
                                                  "Content-Type": "application/json"})
            out = json.loads(urllib.request.urlopen(req).read())
            self.assertTrue(out["ok"])
            req = urllib.request.Request(base + "/api/state", headers={"X-PluginSync-Token": token})
            self.assertEqual(len(json.loads(urllib.request.urlopen(req).read())["machines"]), 2)
        finally:
            httpd.shutdown()
            httpd.server_close()


class Vendors(unittest.TestCase):
    def test_vendor_key_and_label(self):
        self.assertEqual(ps.vendor_key("Valhalla DSP, LLC"), ps.vendor_key("valhalladsp"))
        self.assertEqual(ps.vendor_key("native-instruments"), ps.vendor_key("Native Instruments GmbH"))
        self.assertNotEqual(ps.vendor_key("Soundlab"), ps.vendor_key("Soundl"))  # pas de suffixe collé
        self.assertEqual(ps.vendor_label("Valhalla DSP, LLC"), "Valhalla DSP")
        self.assertEqual(ps.vendor_label("native-instruments"), "Native Instruments")
        self.assertEqual(ps.vendor_label("FabFilter"), "FabFilter")

    def test_state_groups_vendors_under_best_name(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            mac = Mac(tmp, "Studio", tmp / "sync")
            make_bundle(mac.system, "Components", "FabFilter Pro-Q 3.component", "3.2",
                        "com.fabfilter.Pro-Q.AU.3", "FabFilter: Pro-Q 3")
            # Pro-C 2 seulement en VST3 : l'éditeur ne vient que du bundle id (« fabfilter »).
            make_bundle(mac.system, "VST3", "FabFilter Pro-C 2.vst3", "2.1", "com.fabfilter.Pro-C.vst3.2")
            make_bundle(mac.system, "VST3", "Kontakt 7.vst3", "7.10", "com.native-instruments.Kontakt7")
            make_bundle(mac.system, "VST3", "Mystery.vst3", "1.0", "")
            ps.sync(mac.ctx, mac.store)
            by_name = {p["name"]: p for p in mac.state()["plugins"]}
            self.assertEqual(by_name["FabFilter Pro-C 2"]["vendor"], "FabFilter")
            self.assertEqual(by_name["FabFilter Pro-C 2"]["vendor_key"],
                             by_name["FabFilter Pro-Q 3"]["vendor_key"])
            self.assertEqual(by_name["Kontakt 7"]["vendor"], "Native Instruments")
            self.assertEqual(by_name["Mystery"]["vendor_key"], "")
        finally:
            shutil.rmtree(tmp)


class AppLaunchContract(unittest.TestCase):
    """Ce que PluginSync.app attend du moteur : ligne READY, page servie avec ?app=1."""

    def test_ui_prints_ready_line_and_serves_app_page(self):
        import os
        import subprocess
        import sys
        tmp = Path(tempfile.mkdtemp())
        try:
            env = dict(os.environ, PLUGINSYNC_HOME=str(tmp / "cfg"), PLUGINSYNC_DIR=str(tmp / "sync"),
                       PLUGINSYNC_SCAN_ROOTS=str(tmp / "none"), PYTHONUTF8="1")
            proc = subprocess.Popen([sys.executable, "-u", str(HERE.parent / "pluginsync.py"), "ui",
                                     "--no-browser", "--exit-with-parent"],
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env, text=True)
            try:
                line = proc.stdout.readline().strip()
                self.assertTrue(line.startswith("PLUGINSYNC_READY http://127.0.0.1:"), line)
                url = line.split(" ", 1)[1]
                html = urllib.request.urlopen(url + "?app=1").read().decode()
                self.assertIn("IN_APP", html)
            finally:
                proc.terminate()
                proc.wait(5)
                proc.stdout.close()
        finally:
            shutil.rmtree(tmp)


if __name__ == "__main__":
    unittest.main()
