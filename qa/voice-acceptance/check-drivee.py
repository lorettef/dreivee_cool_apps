"""Verify the integrated Drivee evaluator against its fixture and the captured QA journal."""
import json
import sys
from pathlib import Path

scoring = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path("/tmp/scoring")
sys.path.insert(0, str(scoring))
from evaluator import digest, evaluate


fixture = scoring / "fixtures"
log = fixture / "log.csv"
manifest = json.loads((fixture / "run-manifest.json").read_text(encoding="utf-8-sig"))
manifest["log_sha256"] = digest(log)
files = {"labels": "labels.csv", "commands": "command-observations.jsonl",
         "timing": "timing.csv", "lifecycle": "order-lifecycle.csv"}
known = evaluate(log, manifest, {name: fixture / file for name, file in files.items()})
journal = Path(sys.argv[2]) if len(sys.argv) > 2 else Path(__file__).with_name("mock-native-log.csv")
observed_manifest = {"origin": "internal", "labels_complete": False, "log_sha256": digest(journal)}
observed = evaluate(journal, observed_manifest, {})

if known["validation"] == "ERROR" or observed["validation"] == "ERROR":
    raise SystemExit(json.dumps({"fixture_issues": known["issues"], "journal_issues": observed["issues"]}, ensure_ascii=False))

assert observed["total"] is None
print(json.dumps({
    "fixture": {"total": known["total"], "criteria": known["criteria"], "validation": known["validation"]},
    "mock_native": {"total": observed["total"], "criteria": observed["criteria"], "validation": observed["validation"],
                    "rows": observed["rows"], "sha256": observed_manifest["log_sha256"]},
}, ensure_ascii=False, indent=2))
