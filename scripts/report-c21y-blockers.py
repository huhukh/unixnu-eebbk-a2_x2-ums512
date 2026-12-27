"""Summarize the original candidate audit without transferring qualification to a patched payload."""
import csv
import hashlib
import json
import sys
from collections import Counter
from pathlib import Path

report, payload_kernel, output = map(Path, sys.argv[1:])
data = json.loads(report.read_bytes())
q = data["c21y_validation"]
if q["candidate_sha256"] != data["candidate_sha256"]:
    raise SystemExit("Inconsistent report hashes")
actual = hashlib.sha256(payload_kernel.read_bytes()).hexdigest()
rows = []
counts = Counter()
for s in data["c21y_indirect_sites"]:
    op, evidence = s["op"], s["evidence"]
    if evidence in ("component", "identical_leaf", "table"):
        continue
    pc = s["pc"]
    path = s.get("saved_path", {})
    circular = any(edge[0] == pc for edge in path.get("edges", []))
    rows.append((s["module"], hex(pc), op, evidence, s.get("source", ""), path.get("stop", ""), circular))
    counts[op, evidence] += 1
if (sum(v for (op, _), v in counts.items() if op == "blr") != q["indirect_abi_pending"]
        or counts["br","unknown"] != q["indirect_branches_pending"]
        or counts["br","kernel"] != q["br_kernel_targets_abi_pending"]):
    raise SystemExit("Incomplete site coverage")
with output.open("w", newline="", encoding="utf-8") as f:
    writer = csv.writer(f)
    writer.writerow(("module", "candidate_pc", "operation", "evidence", "source", "trace_stop", "self_dependency"))
    writer.writerows(sorted(rows))
print("candidate:", q["candidate_sha256"], "payload:", actual)
print("pending:", counts, "self dependencies:", sum(r[-1] for r in rows))
print("Most affected:", Counter(r[0] for r in rows).most_common(4))
if actual != q["candidate_sha256"]:
    raise SystemExit("Payload differs. This inventory only describes the pre-patch candidate.")
