import json
from http.server import ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from claimtether.corpus import Corpus
from claimtether.discovery import LocalAdapter, Suggestion
from claimtether.manuscript import Span
from claimtether.publication import export_review, verify_citation
from claimtether.review import Conflict, Workspace
from claimtether.web import handler_for


SOURCE = "成人步道的遮阴使午间路表至少降温 2°C。学校步道的遮阴使午间路表至少降温 2°C。"
SCOPE = {"population": "adult", "intervention": "canopy", "comparator": "open",
         "outcome": "surface-cooling", "method": "paired-field", "unit": "c", "threshold": "2"}
AMBIGUOUS_SOURCE = "广场遮阴路段的地面湿润率降低了 4%。"
AMBIGUOUS_SCOPE = {"population": "plaza", "intervention": "canopy", "comparator": "open",
                   "outcome": "dampness", "method": "paired-field", "unit": "pp", "threshold": "4"}


class ConfusedAdapter(LocalAdapter):
    def decompose(self, source):
        return [*super().decompose(source), Span(0, 1, "假")]

    def suggest(self, claim, candidates):
        return [
            Suggestion("stonewalk/preprint/adult", 0, 1, "旧资料"),
            Suggestion("stonewalk/journal/adult", 0, 1, "伪造引文"),
            *[item for item in super().suggest(claim, candidates)
              if item.key == "stonewalk/journal/school"],
        ]


class Workflows(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "review.sqlite3"
        fixture = Path(__file__).resolve().parents[1] / "fixtures" / "studies.json"
        self.corpus = Corpus.load(fixture)
        self.workspace = Workspace(self.db, self.corpus, LocalAdapter())

    def configured(self, workspace, scope=None):
        doc = workspace.create(SOURCE)
        self.assertEqual(2, len(doc["claims"]))
        self.assertEqual(doc["claims"][1]["text"], SOURCE[doc["claims"][1]["start"]:doc["claims"][1]["end"]])
        return workspace.configure(doc["id"], "c1", 0, scope or SCOPE)

    def review(self, doc, verdict, citations):
        run = doc["claims"][0]["run"]
        return self.workspace.decide(doc["id"], "c1", doc["revision"], {
            "verdict": verdict, "citations": citations, "run_id": run["id"], "reason": "核对了效应及适用人群",
        })

    def test_latest_material_and_old_audit(self):
        doc = self.configured(self.workspace)
        latest = self.workspace.check(doc["id"], "c1", doc["revision"], {})
        run = latest["claims"][0]["run"]
        self.assertEqual("refuted", run["recommendation"])
        self.assertEqual("journal", run["editions"]["stonewalk"])
        self.assertEqual("context", next(row["relation"] for row in run["candidates"]
                                        if row["key"] == "towpath/journal/adult"))
        saved = self.review(latest, "refuted", ["stonewalk/journal/adult"])
        exported = export_review(self.workspace, saved["review_id"])
        picked = exported["selected"][0]["citation"]
        self.assertEqual("0.8", picked["effect"])
        self.assertTrue(verify_citation(picked))
        self.assertFalse(verify_citation({**picked, "start": 0}))
        new = self.workspace.check(doc["id"], "c1", saved["manuscript"]["revision"], {"stonewalk": "preprint"})
        self.assertEqual("supported", new["claims"][0]["run"]["recommendation"])
        reopened = Workspace(self.db, self.corpus, LocalAdapter())
        self.assertEqual(exported, export_review(reopened, saved["review_id"]))

    def test_subgroup_and_dimension_gate(self):
        school = self.configured(self.workspace, {**SCOPE, "population": "school"})
        checked = self.workspace.check(school["id"], "c1", school["revision"], {})
        run = checked["claims"][0]["run"]
        self.assertEqual("supported", run["recommendation"])
        self.assertEqual("support", next(row["relation"] for row in run["candidates"]
                                        if row["key"] == "northcourt/journal/school"))
        changed = self.workspace.configure(school["id"], "c1", checked["revision"],
                                           {**SCOPE, "unit": "pp"})
        self.assertNotIn("run", changed["claims"][0])
        checked = self.workspace.check(school["id"], "c1", changed["revision"], {})
        self.assertEqual("unsupported", checked["claims"][0]["run"]["recommendation"])

    def test_adapter_cannot_supply_edition_or_subgroup_authority(self):
        self.workspace = Workspace(self.db, self.corpus, ConfusedAdapter())
        doc = self.configured(self.workspace)
        checked = self.workspace.check(doc["id"], "c1", doc["revision"], {})
        run = checked["claims"][0]["run"]
        self.assertEqual("unsupported", run["recommendation"])
        self.assertEqual(["outside_current_retrieval", "unverified_quote"], [row["reason"] for row in run["rejected"]])
        self.assertEqual(["population_mismatch"], run["candidates"][0]["reasons"])
        with self.assertRaises(ValueError):
            self.review(checked, "supported", ["stonewalk/journal/school"])
        saved = self.review(checked, "unsupported", ["stonewalk/journal/school"])
        exported = export_review(self.workspace, saved["review_id"])
        self.assertEqual("unsupported", exported["verdict"])
        self.assertEqual("stonewalk/journal/school", exported["selected"][0]["citation"]["key"])

    def test_stale_revision_and_run_cannot_be_reviewed(self):
        doc = self.configured(self.workspace)
        first = self.workspace.check(doc["id"], "c1", doc["revision"], {})
        second = self.workspace.check(doc["id"], "c1", first["revision"], {})
        with self.assertRaises(Conflict):
            self.review(first, "unsupported", [])
        with self.assertRaises(Conflict):
            self.workspace.decide(doc["id"], "c1", second["revision"], {
                "run_id": first["claims"][0]["run"]["id"], "verdict": "unsupported", "reason": "旧运行", "citations": [],
            })
        self.assertEqual(second, self.workspace.get(doc["id"]))

    def test_http_workbench_and_export(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler_for(self.workspace))
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        root = f"http://127.0.0.1:{server.server_port}"

        def post(path, data):
            req = Request(root + path, json.dumps(data).encode(), {"Content-Type": "application/json"})
            with urlopen(req, timeout=5) as response:
                return json.load(response)

        with urlopen(root, timeout=5) as response:
            self.assertIn("研究证据审阅", response.read().decode())
        doc = post("/api/manuscripts", {"source": SOURCE})
        path = f"/api/manuscripts/{doc['id']}/claims/c1"
        doc = post(path + "/scope", {**SCOPE, "revision": doc["revision"]})
        with self.assertRaises(HTTPError) as caught:
            post(path + "/check", {"pins": {}, "revision": 0})
        self.assertEqual(409, caught.exception.code)
        caught.exception.close()
        doc = post(path + "/check", {"pins": {"stonewalk": "preprint"}, "revision": doc["revision"]})
        review = post(path + "/review", {"revision": doc["revision"], "run_id": doc["claims"][0]["run"]["id"],
                                        "citations": ["stonewalk/preprint/adult"], "verdict": "supported", "reason": "旧版复核"})
        with urlopen(root + f"/api/reviews/{review['review_id']}/export", timeout=5) as response:
            self.assertIn("attachment", response.headers["Content-Disposition"])
            payload = json.load(response)
            self.assertEqual("preprint", payload["selected"][0]["citation"]["edition"])


class ClarificationWorkflows(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "review.sqlite3"
        fixture = Path(__file__).resolve().parents[1] / "fixtures" / "studies.json"
        self.corpus = Corpus.load(fixture)
        self.workspace = Workspace(self.db, self.corpus, LocalAdapter())

    def open_ambiguity(self):
        doc = self.workspace.create(AMBIGUOUS_SOURCE)
        return self.workspace.configure(doc["id"], "c1", 0, AMBIGUOUS_SCOPE)

    def decide(self, doc, run_id, verdict, citations, reason="核对了效应口径"):
        return self.workspace.decide(doc["id"], "c1", doc["revision"], {
            "run_id": run_id, "verdict": verdict, "reason": reason, "citations": citations,
        })

    def test_ambiguous_scope_offers_interpretations_before_conclusions(self):
        doc = self.open_ambiguity()
        claim = doc["claims"][0]
        self.assertIsNone(claim["scope"])
        interpretations = claim["ambiguity"]["interpretations"]
        self.assertEqual(["pp", "percent"], [item["scope"]["unit"] for item in interpretations])
        self.assertEqual(["i1", "i2"], [item["key"] for item in interpretations])
        again = self.workspace.configure(doc["id"], "c1", doc["revision"], AMBIGUOUS_SCOPE)
        self.assertEqual(doc["revision"], again["revision"])
        with self.assertRaises(ValueError):
            self.workspace.check(doc["id"], "c1", doc["revision"], {})
        with self.assertRaises(ValueError):
            self.decide(doc, "any-run", "unsupported", [])

    def test_qualified_percentage_skips_clarification(self):
        doc = self.workspace.create("广场遮阴与开放路段的地面湿润率差为 4 个百分点。")
        doc = self.workspace.configure(doc["id"], "c1", 0, AMBIGUOUS_SCOPE)
        claim = doc["claims"][0]
        self.assertNotIn("ambiguity", claim)
        self.assertEqual("pp", claim["scope"]["unit"])

    def test_conflicting_clarifications_accept_only_one(self):
        doc = self.open_ambiguity()
        revision = doc["revision"]
        adopted = self.workspace.clarify(doc["id"], "c1", revision,
                                         {"interpretation": "i1", "reason": "文稿此处指百分点"})
        with self.assertRaises(Conflict):
            self.workspace.clarify(doc["id"], "c1", revision,
                                   {"interpretation": "i2", "reason": "应理解为相对变化"})
        claim = adopted["claims"][0]
        self.assertEqual("pp", claim["scope"]["unit"])
        self.assertNotIn("ambiguity", claim)
        self.assertNotIn("previews", claim)
        self.assertEqual([("i1", "文稿此处指百分点")],
                         [(row["interpretation"], row["reason"]) for row in claim["clarifications"]])

    def test_old_preview_cannot_sign_after_other_caliber_adopted(self):
        doc = self.open_ambiguity()
        doc = self.workspace.preview(doc["id"], "c1", doc["revision"], "i1", {})
        doc = self.workspace.preview(doc["id"], "c1", doc["revision"], "i2", {})
        previews = doc["claims"][0]["previews"]
        self.assertEqual("supported", previews["i1"]["recommendation"])
        self.assertEqual("unsupported", previews["i2"]["recommendation"])
        with self.assertRaises(ValueError):
            self.decide(doc, previews["i1"]["id"], "supported", ["towpath/journal/plaza"])
        doc = self.workspace.clarify(doc["id"], "c1", doc["revision"],
                                     {"interpretation": "i1", "reason": "文稿此处指百分点"})
        stale_preview = previews["i2"]
        with self.assertRaises(Conflict):
            self.decide(doc, stale_preview["id"], "unsupported", ["towpath/journal/relative"])
        doc = self.workspace.check(doc["id"], "c1", doc["revision"], {})
        run = doc["claims"][0]["run"]
        self.assertEqual("supported", run["recommendation"])
        relative = next(row for row in run["candidates"] if row["key"] == "towpath/journal/relative")
        self.assertEqual("context", relative["relation"])
        self.assertIn("dimension_mismatch", relative["reasons"])
        with self.assertRaises(ValueError):
            self.decide(doc, run["id"], "supported", ["towpath/journal/relative"])
        saved = self.decide(doc, run["id"], "supported", ["towpath/journal/plaza"])
        exported = export_review(self.workspace, saved["review_id"])
        self.assertEqual("pp", exported["claim"]["scope"]["unit"])
        self.assertEqual("towpath/journal/plaza", exported["selected"][0]["citation"]["key"])

    def test_clarification_history_keeps_original_and_adjustment(self):
        doc = self.open_ambiguity()
        doc = self.workspace.clarify(doc["id"], "c1", doc["revision"],
                                     {"interpretation": "i1", "reason": "文稿此处指百分点"})
        doc = self.workspace.configure(doc["id"], "c1", doc["revision"],
                                       {**AMBIGUOUS_SCOPE, "unit": "percent"})
        self.assertIsNone(doc["claims"][0]["scope"])
        doc = self.workspace.clarify(doc["id"], "c1", doc["revision"],
                                     {"interpretation": "i2", "reason": "复核后调整为相对变化"})
        records = doc["claims"][0]["clarifications"]
        self.assertEqual(["pp", "percent"], [row["scope"]["unit"] for row in records])
        self.assertEqual(["文稿此处指百分点", "复核后调整为相对变化"],
                         [row["reason"] for row in records])
        reopened = Workspace(self.db, self.corpus, LocalAdapter())
        self.assertEqual(records, reopened.get(doc["id"])["claims"][0]["clarifications"])
        checked = self.workspace.check(doc["id"], "c1", doc["revision"], {})
        self.assertEqual("unsupported", checked["claims"][0]["run"]["recommendation"])

    def test_http_preview_and_clarify_routes(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler_for(self.workspace))
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        root = f"http://127.0.0.1:{server.server_port}"

        def post(path, data):
            req = Request(root + path, json.dumps(data).encode(), {"Content-Type": "application/json"})
            with urlopen(req, timeout=5) as response:
                return json.load(response)

        doc = post("/api/manuscripts", {"source": AMBIGUOUS_SOURCE})
        path = f"/api/manuscripts/{doc['id']}/claims/c1"
        doc = post(path + "/scope", {**AMBIGUOUS_SCOPE, "revision": doc["revision"]})
        self.assertIn("ambiguity", doc["claims"][0])
        with self.assertRaises(HTTPError) as caught:
            post(path + "/check", {"pins": {}, "revision": doc["revision"]})
        self.assertEqual(400, caught.exception.code)
        caught.exception.close()
        doc = post(path + "/preview", {"interpretation": "i2", "pins": {}, "revision": doc["revision"]})
        self.assertIn("i2", doc["claims"][0]["previews"])
        doc = post(path + "/clarify", {"interpretation": "i1", "reason": "文稿此处指百分点",
                                       "revision": doc["revision"]})
        self.assertEqual("pp", doc["claims"][0]["scope"]["unit"])
        doc = post(path + "/check", {"pins": {}, "revision": doc["revision"]})
        self.assertEqual("supported", doc["claims"][0]["run"]["recommendation"])
