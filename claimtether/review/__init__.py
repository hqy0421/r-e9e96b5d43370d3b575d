"""Transactional review workspace and immutable review history."""

from contextlib import closing
import json
from pathlib import Path
import sqlite3
from uuid import uuid4

from claimtether.assessment import result
from claimtether.discovery import discover
from claimtether.manuscript import caliber_interpretations, grounded_claims, scope_from


class Missing(LookupError):
    pass


class Conflict(RuntimeError):
    pass


class Workspace:
    def __init__(self, path, corpus, adapter):
        self.path = Path(path)
        self.corpus = corpus
        self.adapter = adapter
        with closing(self.connect()) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS manuscripts (
                    id TEXT PRIMARY KEY,
                    revision INTEGER NOT NULL,
                    body TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS reviews (
                    id TEXT PRIMARY KEY,
                    body TEXT NOT NULL
                );
            """)

    def connect(self):
        return sqlite3.connect(self.path)

    def create(self, source):
        if not isinstance(source, str) or not source.strip() or len(source) > 12000:
            raise ValueError("enter 1 to 12000 characters")
        claims = grounded_claims(source, self.adapter.decompose(source))
        if not claims:
            raise ValueError("no grounded claims")
        doc = {"id": uuid4().hex, "revision": 0, "source": source, "claims": claims}
        with closing(self.connect()) as db, db:
            db.execute("INSERT INTO manuscripts VALUES (?, ?, ?)", (doc["id"], 0, json.dumps(doc)))
        return doc

    def _record(self, table, key):
        sql = {
            "manuscripts": "SELECT body FROM manuscripts WHERE id=?",
            "reviews": "SELECT body FROM reviews WHERE id=?",
        }[table]
        with closing(self.connect()) as db:
            row = db.execute(sql, (key,)).fetchone()
        if row is None:
            raise Missing(f"unknown {table} id")
        return json.loads(row[0])

    def get(self, key):
        return self._record("manuscripts", key)

    def get_review(self, key):
        return self._record("reviews", key)

    def _claim_at(self, key, claim_key, expected):
        if type(expected) is not int or expected < 0:
            raise ValueError("revision must be a nonnegative integer")
        doc = self.get(key)
        if doc["revision"] != expected:
            raise Conflict("manuscript revision has changed")
        for claim in doc["claims"]:
            if claim["key"] == claim_key:
                return doc, claim
        raise Missing("unknown claim")

    def _save(self, doc, review=None):
        previous = doc["revision"]
        doc["revision"] += 1
        with closing(self.connect()) as db, db:
            changed = db.execute("UPDATE manuscripts SET revision=?, body=? WHERE id=? AND revision=?",
                                 (doc["revision"], json.dumps(doc), doc["id"], previous))
            if changed.rowcount != 1:
                raise Conflict("manuscript revision has changed")
            if review is not None:
                db.execute("INSERT INTO reviews VALUES (?, ?)", (review["id"], json.dumps(review)))
        return doc

    def configure(self, key, claim_key, expected, data):
        doc, claim = self._claim_at(key, claim_key, expected)
        scope = scope_from(data)
        interpretations = caliber_interpretations(claim["text"], scope)
        if interpretations is not None:
            current = (claim.get("ambiguity") or {}).get("interpretations")
            if current == interpretations and claim["scope"] is None:
                return doc
            claim["scope"] = None
            claim["ambiguity"] = {"interpretations": interpretations}
        else:
            if claim["scope"] == scope and "ambiguity" not in claim:
                return doc
            claim["scope"] = scope
            claim.pop("ambiguity", None)
        for field in ("run", "review_id", "previews"):
            claim.pop(field, None)
        return self._save(doc)

    def _interpretations(self, claim):
        ambiguity = claim.get("ambiguity")
        if ambiguity is None:
            raise ValueError("no pending clarification for this claim")
        return {item["key"]: item["scope"] for item in ambiguity["interpretations"]}

    def preview(self, key, claim_key, expected, interpretation, pins):
        doc, claim = self._claim_at(key, claim_key, expected)
        options = self._interpretations(claim)
        if interpretation not in options:
            raise ValueError("unknown interpretation")
        if not isinstance(pins, dict) or any(not isinstance(v, str) for v in pins.values()):
            raise ValueError("pins must map study ids to edition ids")
        scope = options[interpretation]
        editions, observations, rejected = discover({**claim, "scope": scope}, self.corpus, pins, self.adapter)
        run = result(scope, observations, rejected)
        claim.setdefault("previews", {})[interpretation] = {
            "id": uuid4().hex, "interpretation": interpretation, "editions": editions, **run}
        return self._save(doc)

    def clarify(self, key, claim_key, expected, data):
        doc, claim = self._claim_at(key, claim_key, expected)
        options = self._interpretations(claim)
        interpretation = data.get("interpretation")
        if interpretation not in options:
            raise ValueError("unknown interpretation")
        reason = data.get("reason")
        if not isinstance(reason, str) or not reason.strip() or len(reason) > 3000:
            raise ValueError("enter a clarification reason up to 3000 characters")
        scope = options[interpretation]
        claim["scope"] = scope
        claim.pop("ambiguity", None)
        for field in ("run", "review_id", "previews"):
            claim.pop(field, None)
        claim.setdefault("clarifications", []).append(
            {"interpretation": interpretation, "scope": scope, "reason": reason.strip()})
        return self._save(doc)

    def check(self, key, claim_key, expected, pins):
        doc, claim = self._claim_at(key, claim_key, expected)
        if "ambiguity" in claim:
            raise ValueError("clarify the claim before checking evidence")
        if claim["scope"] is None:
            raise ValueError("configure claim scope first")
        if not isinstance(pins, dict) or any(not isinstance(v, str) for v in pins.values()):
            raise ValueError("pins must map study ids to edition ids")
        editions, observations, rejected = discover(claim, self.corpus, pins, self.adapter)
        run = result(claim["scope"], observations, rejected)
        claim["run"] = {"id": uuid4().hex, "editions": editions, **run}
        claim.pop("review_id", None)
        return self._save(doc)

    def decide(self, key, claim_key, expected, data):
        doc, claim = self._claim_at(key, claim_key, expected)
        if "ambiguity" in claim:
            raise ValueError("clarify the claim before signing a review")
        run = claim.get("run")
        if run is None or data.get("run_id") != run["id"]:
            raise Conflict("review requires the current evidence run")
        verdict = data.get("verdict")
        if verdict not in ("supported", "refuted", "conflicting", "unsupported"):
            raise ValueError("unknown verdict")
        reason = data.get("reason")
        if not isinstance(reason, str) or not reason.strip() or len(reason) > 3000:
            raise ValueError("enter a review reason up to 3000 characters")
        keys = data.get("citations")
        if not isinstance(keys, list) or any(not isinstance(item, str) for item in keys):
            raise ValueError("citations must be a list of observation keys")
        if len(keys) != len(set(keys)):
            raise ValueError("duplicate citation")
        by_key = {candidate["key"]: candidate for candidate in run["candidates"]}
        if any(item not in by_key for item in keys):
            raise ValueError("citation not present in current evidence run")
        selected = [by_key[item] for item in keys]
        present = {item["relation"] for item in selected}
        required = {"supported": {"support"}, "refuted": {"refute"},
                    "conflicting": {"support", "refute"}, "unsupported": set()}[verdict]
        if not required <= present:
            raise ValueError("selected citations do not justify verdict")
        if verdict != "unsupported" and verdict != run["recommendation"]:
            raise ValueError("verdict must account for conflicting or ineligible evidence")
        review = {
            "id": uuid4().hex, "manuscript_id": doc["id"], "source": doc["source"],
            "claim": {field: claim[field] for field in ("key", "start", "end", "text", "scope")},
            "run": run, "verdict": verdict, "reason": reason.strip(), "selected": selected,
        }
        claim["review_id"] = review["id"]
        self._save(doc, review)
        return {"manuscript": doc, "review_id": review["id"]}
