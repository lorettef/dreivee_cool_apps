"""Prepare blinded review records and calculate agreement only for submitted judgements."""
import argparse
import csv
import json
from itertools import combinations
from pathlib import Path

from timeline import rows

HERE = Path(__file__).resolve().parent
REVIEW_COLUMNS = ("case", "candidate", "expert_id", "judgement", "reason")
VALID = {"useful", "not_useful", "ambiguous", "insufficient"}


def build():
    source = HERE.parent / "order-scoring/blind-review.csv"
    fields = ("case", "candidate", "fare", "pickup_m", "trip_duration_s", "feed", "notice", "useful", "reason")
    destination = HERE / "expert"
    destination.mkdir(exist_ok=True)
    identities = []
    with (destination / "candidates.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow((*fields[:7], "source", "recorded_availability", "driver_state", "preferences"))
        for _, row in rows(source, fields):
            if row["useful"] or row["reason"]:
                raise ValueError("the blinded input must not include judgements")
            feed, notice = row["feed"] == "1", row["notice"] == "1"
            if row["feed"] not in {"0", "1"} or row["notice"] not in {"0", "1"}:
                raise ValueError("unexpected source flag")
            source_type = "feed+notice" if feed and notice else "feed" if feed else "notice" if notice else "unknown"
            writer.writerow([row[field] for field in fields[:7]] + [
                source_type, "visible" if feed or notice else "unverified", "unavailable", "unavailable",
            ])
            identities.append((row["case"], row["candidate"]))
    if len(identities) != len(set(identities)):
        raise ValueError("duplicate candidate in blinded input")
    with (destination / "review-template.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(REVIEW_COLUMNS)
        writer.writerows((case, candidate, "", "", "") for case, candidate in identities)
    return {"cases": len({case for case, _ in identities}), "candidates": len(identities)}


def agreement(path):
    candidates = HERE / "expert/candidates.csv"
    eligible = {(row["case"], row["candidate"]) for _, row in rows(candidates, ("case", "candidate"))}
    reviewers = {}
    for line, row in rows(path, REVIEW_COLUMNS):
        expert, judgement = row["expert_id"], row["judgement"]
        key = row["case"], row["candidate"]
        if not expert or judgement not in VALID or not row["reason"].strip() or key not in eligible:
            raise ValueError(f"{path}:{line}: incomplete or invalid expert judgement")
        known = reviewers.setdefault(expert, {})
        if key in known:
            raise ValueError(f"{path}:{line}: duplicate judgement")
        known[key] = judgement
    pairwise = []
    for first, second in combinations(sorted(reviewers), 2):
        a, b = reviewers[first], reviewers[second]
        shared = a.keys() & b.keys()
        binary = [key for key in shared if a[key] in {"useful", "not_useful"} and b[key] in {"useful", "not_useful"}]
        count = len(binary)
        observed = sum(a[key] == b[key] for key in binary) / count if count else None
        pa = sum(a[key] == "useful" for key in binary) / count if count else None
        pb = sum(b[key] == "useful" for key in binary) / count if count else None
        expected = pa * pb + (1 - pa) * (1 - pb) if count else None
        pairwise.append({"experts": [first, second], "shared": len(shared), "binary": count,
                         "excluded": len(shared) - count, "agreement": observed,
                         "cohen_kappa": (observed - expected) / (1 - expected) if count and expected < 1 else None})
    return {"experts": len(reviewers), "pairwise": pairwise}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reviews", type=Path)
    args = parser.parse_args()
    print(json.dumps(agreement(args.reviews) if args.reviews else build(), ensure_ascii=False))
