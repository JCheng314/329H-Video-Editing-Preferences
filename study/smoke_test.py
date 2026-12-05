"""Isolated checks for acquisition math, protocol, and actual labeling routes."""

import json
import tempfile
import threading
import unittest
from collections import Counter
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from unittest.mock import patch

import numpy as np

import analysis
import judgments
import label_app
import main_offline
import pilot_offline
import protocol


class ModelTests(unittest.TestCase):
    """Check optimization, acquisition, and protocol invariants on small synthetic inputs."""
    def test_acquisition_matches_precision_determinants(self):
        """Compare the analytic gradient and acquisition scores with independent calculations."""
        x = np.array([[2.0, 0, -2], [-2, 2, 0], [2, 0, 0]])
        y = np.array([1, 1, 0])
        weight, hessian = analysis.fit(x, y, 1)
        loss, gradient, _ = analysis.model_terms(x, y, 1)
        epsilon = 1e-5
        for basis, derivative in zip(np.eye(3), gradient(weight)):
            estimate = (loss(weight + epsilon * basis) - loss(weight - epsilon * basis)) / (2 * epsilon)
            self.assertAlmostEqual(estimate, derivative, places=6)
        expected = []
        for row in x:
            q = analysis.expit(row @ weight)
            matrix = hessian + q * (1 - q) * np.outer(row, row)
            expected.append(np.linalg.slogdet(matrix)[1] - np.linalg.slogdet(hessian)[1])
        np.testing.assert_allclose(analysis.acquisition(x, weight, hessian), expected, atol=1e-13)

    def test_manifest_balance_and_seed(self):
        """Check balanced variant exposure, disjoint splits, and reproducible shared starts."""
        self.assertEqual(Counter(item for pair in protocol.PAIRS for item in pair), dict.fromkeys(range(8), 3))
        designs, _, _, _ = analysis.synthetic_example()
        pool = [row for row in designs["trials"] if row["split"] == "pool"]
        test = [row for row in designs["trials"] if row["split"] == "test"]
        self.assertEqual((len(pool), len(test), len(designs["repeats"])), (96, 48, 12))
        self.assertFalse({item["scene"] for item in pool} & {item["scene"] for item in test})
        features = analysis.trial_features(pool)
        starts = analysis.shared_starts(features, 1)
        self.assertEqual(starts, analysis.shared_starts(features, 1))
        self.assertEqual(np.argmax(np.abs(features[starts]), axis=1).tolist(), [0, 1, 2])


class LabelingRoutes(unittest.TestCase):
    """Exercise local collection requests against a temporary protocol and response store."""
    def test_offline_imports_preserve_historical_and_measured_choices(self):
        """Replay legacy and timed backups in isolated split stores and check rollback."""
        pool = {"id": "p", "split": "pool", "left_is_a": False}
        test = {"id": "t", "split": "test", "left_is_a": True}
        design = {"design_id": "fixture", "trials": [pool, test], "repeats": []}
        base = {"side": "left", "low_confidence": False, "recorded_at": "2000-01-01T12:00:00Z"}
        playback = {"left": 12200, "right": 12040}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "response.json"
            with (patch.object(protocol, "load_protocol", return_value=design),
                  patch.object(label_app, "repeat_delay_seconds", return_value=0),
                  patch.object(judgments, "LABEL_DIR", Path(directory) / "db")):
                backup = {"design": "fixture", "choices": [{**base, "id": "p"},
                          {**base, "id": "t", "playback_ms": playback}], "issues": []}
                path.write_text(json.dumps(backup), encoding="utf-8")
                self.assertEqual(main_offline.import_main(path), 2)
                self.assertEqual(main_offline.import_main(path), 2)
                self.assertEqual(judgments.choices("pool", "fixture")["p"]["choice_a"], 0)
                has_table = "SELECT name FROM sqlite_master WHERE type='table' AND name='playback'"
                self.assertFalse(judgments.read_rows("pool", has_table, ()))
                clocks = "SELECT left_ms, right_ms FROM playback"
                expected = [{"left_ms": 12200, "right_ms": 12040}]
                self.assertEqual(judgments.read_rows("test", clocks, ()), expected)
                backup["choices"][0]["playback_ms"] = playback
                backup["choices"][1]["playback_ms"] = {"left": 14000, "right": 13000}
                path.write_text(json.dumps(backup), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "conflict"):
                    main_offline.import_main(path)
                self.assertFalse(judgments.read_rows("pool", has_table, ()))
                self.assertEqual(judgments.read_rows("test", clocks, ()), expected)
                del backup["choices"][1]["playback_ms"]
                backup["feedback"] = {"recorded_at": base["recorded_at"],
                                      "checks": dict.fromkeys(label_app.PILOT_CHECKS, True), "note": ""}
                path.write_text(json.dumps(backup), encoding="utf-8")
                self.assertEqual(pilot_offline.import_export(path), 2)
                self.assertEqual(judgments.read_rows("pilot", clocks, ()), expected)

    def test_pilot_routing_storage_and_main_release_gate(self):
        """Test playback validation, pilot approval, split routing, and delayed repeats."""
        with tempfile.TemporaryDirectory() as workspace:
            base = Path(workspace)
            config = base / "media_sources.json"
            prot = base / "protocol"
            clip = base / "clip.mp4"
            clip.write_bytes(bytes(range(128)))
            shots = [{"file": "clip.mp4", "start": 0}, {"file": "clip.mp4", "start": 6}]
            scenes = [{"id": f"scene-{i:02}", "pilot": i >= 12, "group": f"g-{i:02}", "shots": shots}
                      for i in range(14)]
            media = {"scenes": scenes, "music": {"file": "clip.mp4", "start": 2}}
            config.write_text(json.dumps(media), encoding="utf-8")
            with (patch.object(protocol, "ROOT", base), patch.object(protocol, "SOURCE_MANIFEST", config),
                  patch.object(protocol, "PROTOCOL_DIR", prot), patch.object(protocol, "rendered_path", return_value=clip),
                  patch.object(judgments, "LABEL_DIR", base / "judgments"),
                  patch.object(label_app, "READY_FILE", prot / "main-ready.json")):
                pilot = protocol.prepare_pilot()
                with self.assertRaisesRegex(ValueError, "approve the pilot"):
                    label_app.pilot_clearance()
                with label_app.ThreadingHTTPServer(("127.0.0.1", 0), label_app.App) as server:
                    worker = threading.Thread(target=server.serve_forever, daemon=True)
                    worker.start()
                    host = f"http://127.0.0.1:{server.server_port}"

                    def request(route, payload=None):
                        """Send a local fixture request and decode its JSON response."""
                        if payload is None:
                            req = host + route
                        else:
                            req = Request(host + route, json.dumps(payload).encode(),
                                          {"Content-Type": "application/json"})
                        with urlopen(req, timeout=4) as response:
                            return json.load(response)

                    try:
                        first = request("/api/state")
                        self.assertEqual((first["total"], first["done"]), (6, 0))
                        with urlopen(Request(host + first["trial"]["left"], headers={"Range": "bytes=3-7"})) as response:
                            self.assertEqual(response.status, 206)
                            self.assertEqual(response.read(), bytes(range(3, 8)))
                        body = {"design": first["design"], "trial_id": first["trial"]["id"],
                                "side": "left", "watched": False, "low_confidence": False}
                        with self.assertRaises(HTTPError):
                            request("/api/choice", body)
                        for incomplete in ({}, {"left": 14000, "right": 8500}):
                            with self.assertRaises(HTTPError):
                                request("/api/choice", {**body, "watched": True, "playback_ms": incomplete})
                        timing = {"left": 12000, "right": 24000}
                        next_trial = request("/api/issue", {**body, "detail": "test only"})
                        self.assertNotEqual(first["trial"]["id"], next_trial["trial"]["id"])
                        while next_trial["stage"] == "trial":
                            current_id = next_trial["trial"]["id"]
                            next_trial = request("/api/choice", {**body, "trial_id": current_id,
                                                               "watched": True, "low_confidence": True,
                                                               "playback_ms": timing})
                        self.assertEqual(next_trial["stage"], "pilot_feedback")
                        saved = judgments.choices("pilot", pilot["design_id"])
                        self.assertEqual(len(saved), 6)
                        times = judgments.read_rows("pilot", "SELECT left_ms, right_ms FROM playback", ())
                        self.assertEqual(times, [{"left_ms": 12000, "right_ms": 24000}] * 6)
                        for trial in pilot["trials"]:
                            self.assertEqual(saved[trial["id"]]["choice_a"], int(trial["left_is_a"]))
                        self.assertFalse(judgments.database_path("test").exists())
                        checks = dict.fromkeys(label_app.PILOT_CHECKS, True)
                        self.assertEqual(request("/api/pilot-feedback", {"design": pilot["design_id"],
                                                                        "checks": checks})["stage"], "waiting")
                        main = protocol.freeze_study(label_app.pilot_clearance()["design_id"])
                        protocol.write_json(label_app.READY_FILE, {"design_id": main["design_id"]})
                        state = request("/api/state")
                        self.assertEqual(state["total"], 144)
                        by_id = {row["id"]: row for row in main["trials"]}
                        main_body = {"design": main["design_id"], "side": "right",
                                     "watched": True, "low_confidence": False, "playback_ms": timing}
                        while state["phase"] == "main":
                            row = by_id[state["trial"]["id"]]
                            self.assertNotIn("split", state["trial"])
                            state = request("/api/choice", {**main_body, "trial_id": row["id"]})
                            if row["split"] == "test":
                                break
                        test_rows = judgments.choices("test", main["design_id"])
                        self.assertEqual(len(test_rows), 1)
                        self.assertEqual(test_rows[row["id"]]["choice_a"], int(not row["left_is_a"]))
                        self.assertNotIn(row["id"], judgments.choices("pool", main["design_id"]))
                        for pending in main["trials"]:
                            judgments.record_choice(main["design_id"], pending, "right", False)
                        state = request("/api/state")
                        self.assertEqual(state["title"], "First pass complete")
                        self.assertIn("ready_at", state)
                    finally:
                        server.shutdown()
                        worker.join(timeout=5)


if __name__ == "__main__":
    unittest.main()
