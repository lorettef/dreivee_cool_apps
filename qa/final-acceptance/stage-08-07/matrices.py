"""Build acceptance inventories from the current run instead of copying prior verdicts."""
import csv
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
PREVIOUS = ROOT / "qa/release-integration/stage-06-02-01"
RUN = HERE / "run"
exits = dict(line.strip().split("=", 1) for line in (HERE / "exits.txt").read_text(
    encoding="utf-8-sig").splitlines() if "=" in line)
summary = json.loads((RUN / "summary.json").read_text()) if (RUN / "summary.json").exists() else {}


def gate(*keys):
    if any(key in exits and exits[key] != "0" for key in keys):
        return "FAIL"
    return "PASS" if all(exits.get(key) == "0" for key in keys) else "NOT_RUN"


def check(test):
    return "PASS" if test else "FAIL" if summary else "NOT_RUN"


def file_ok(filename):
    return "PASS" if (HERE / filename).exists() else "NOT_RUN"


def write(filename, rows, columns):
    with (HERE / filename).open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)


def prior(filename):
    with (PREVIOUS / filename).open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


evaluation = check(summary.get("evaluator_validation") == "PASS")
proactivity = check(summary.get("recommendations", 0) > 0 and not summary.get("missing_windows"))
stale = check(summary.get("stale_recommendations") == 0)
not_repeated = check(summary.get("unchanged_repeats") == [])
wall = check(600000 <= summary.get("ended_at_ms", 0) <= 603000)
ten_commands = check(summary.get("commands_pass") == 10 and (summary.get("minimum_command_interval_ms") or 0) >= 30000)
command_rows = (json.loads((RUN / "commands-audit.json").read_text())
                if (RUN / "commands-audit.json").exists() else [])
command_status = {item["number"]: item["status"] for item in command_rows}
api = gate("score8-api", "life8-api")
owner = gate("quota", "reconnect")
rar = gate("rag-local", "redis-pipeline")
regression = gate("django","frontend","browser","voice","evaluator","build","data8","prefix","archive-validation","quota","typescript","openapi")
throttle = "FAIL" if summary.get("http_429") else gate("two-tabs") if summary else "NOT_RUN"

items = [
    ("01",file_ok("candidate-freeze.txt"),"candidate-freeze.txt; installed-source-hash.txt; migrations-plan.txt"),
    ("02",gate("data8","data8-browser"),"data8.tap; data8-browser.tap; fixture-freeze.json"),
    ("03",gate("data8"),"data8.tap 32 importer cases"),
    ("04",gate("prefix","django"),"prefix.log directed distances; django.log session-local geography"),
    ("05",gate("prefix"),"prefix.log separate complete, prefix and appended outcome fixtures"),
    ("06",gate("archive-metadata","archive-decoding"),"archive-metadata.log; archive-decoding.log"),
    ("07",gate("archive-validation"),"archive-validation.log 1155 notifications"),
    ("08",wall,"run/diagnostics.json server_start; snapshot offsets; end_ms; browser.tap"),
    ("09",wall if evaluation == "PASS" else evaluation,"run/evaluator.json; run/diagnostics.json; frontend.tap"),
    ("10",stale if api == "PASS" else api,"run/evaluator.json; score8-api.log; life8-api.log"),
    ("11",api,"life8-api.log two competing requests and same receipt; voice.tap"),
    ("12",gate("life8-api","lifecycle-browser"),"life8-api.log; lifecycle-browser.tap"),
    ("13",gate("life8-api","lifecycle-browser"),"life8-api.log; browser-state.json single entry"),
    ("14",gate("score8-api","scoring-perf"),"score8-api.log thresholds; scoring-perf.log"),
    ("15",gate("score8-api","django"),"score8-api.log; django.log independent metres/minutes and zones"),
    ("16",proactivity,"run/summary.json first six windows; score8-api.log"),
    ("17",not_repeated if gate("reconnect")=="PASS" else gate("reconnect"),
     "run/summary.json; reconnect.tap; score8-api.log allowed material changes"),
    ("18",gate("voice","reconnect") if command_status.get(6)=="PASS" else command_status.get(6,"NOT_RUN"),
     "run/commands-audit.json bid uses heard order; voice.tap"),
    ("19",evaluation,"run/LEDOROOB_log.csv; run/run-manifest.json"),
    ("20",command_status.get(6,"NOT_RUN"),"run/commands-audit.json and LEDOROOB_log.csv spoken amount"),
    ("21",gate("between-segments"),"between-segments.tap; tts-failure.json; REG-25 blocked separately"),
    ("22",gate("offline-fault","log8"),"offline-fault.tap; offline-fault/evidence.json; log8-quota.log"),
    ("23",owner,"ownership-budget-rag.log; reconnect.tap; lifecycle-browser.tap"),
    ("24",gate("quota"),"ownership-budget-rag.log 18 targeted cases including RAG"),
    ("25",rar,"rag-local.log; redis-pipeline.log; service-faults.log"),
    ("26",throttle,"run/http.json and two-tabs.json; distinct throttled paths"),
    ("27",ten_commands,"run/commands-audit.json on one unaccelerated rehearsal"),
    ("28",evaluation if gate("evaluator")=="PASS" else gate("evaluator"),
     "run/evaluator.json; evaluator-tests.log; run/run-manifest.json"),
    ("29",gate("http-limited","scoring-perf","redis-pipeline"),"http-limited.json; scoring-perf.log; redis-pipeline.log; containers-final.json"),
    ("30",regression,"exits.txt; django.log; frontend.tap; voice.tap; browser.tap; evaluator-tests.log"),
]
write("FINAL8.csv", [dict(id="FINAL8-"+number,status=status,evidence=evidence) for number,status,evidence in items],
      ["id","status","evidence"])
defects = [
    ("01",gate("data8","data8-browser"),"Четыре файла и матрица", "data8.tap; data8-browser.tap"),
    ("02",evaluation,"real_ts до миллисекунд", "run/evaluator.json; run/LEDOROOB_log.csv"),
    ("03",command_status.get(6,"NOT_RUN"),"Ставка только в относимой реплике", "run/commands-audit.json"),
    ("04",evaluation,"Имя конкурсного журнала", "rehearsal.tap; run/LEDOROOB_log.csv"),
    ("05",proactivity,"Инициатива и восстановление резерва", "run/summary.json; reconnect.tap"),
    ("06",not_repeated,"Повтор при изменении или новом появлении", "run/summary.json; score8-api.log"),
    ("07","BLOCKED","Объединение с актуальным master", "final-git-refs.txt; проверка и слияние в 8.8"),
    ("08",api,"Актуальность ставок и следующий заказ", "life8-api.log; score8-api.log"),
]
write("DEF.csv",[dict(id="DEF-"+number,status=status,criterion=label,evidence=evidence)
                 for number,status,label,evidence in defects],["id","status","criterion","evidence"])

reg_map = {
    1:(gate("data8-browser"),"data8-browser.tap"),
    2:(gate("data8"),"data8.tap"), 3:(gate("django","prefix"),"django.log; prefix.log"),
    4:(gate("django","score8-api"),"django.log numeric zones; score8-api.log"),
    5:(gate("prefix"),"prefix.log repeated recorded frames"),6:(gate("prefix","archive-validation"),"prefix.log; archive-validation.log"),
    7:(wall,"run/diagnostics.json; browser.tap"),8:(gate("django","score8-api"),"django.log; score8-api.log pause"),
    9:(gate("prefix"),"prefix.log"),10:(evaluation if wall=="PASS" else wall,"run/evaluator.json; rehearsal.tap"),
    11:(gate("quota","lifecycle-browser"),"ownership-budget-rag.log; lifecycle-browser.tap"),
    12:(gate("offline-fault"),"offline-fault.tap"),
    13:("BLOCKED","Отдельная живая голосовая приёмка"),
    14:(command_status.get(6,"NOT_RUN"),"run/commands-audit.json"),15:(gate("between-segments"),"between-segments.tap"),
    16:(api,"life8-api.log; score8-api.log"),17:(proactivity,"run/summary.json"),
    18:(gate("django"),"django.log preferences"),19:(gate("django"),"django.log city preference reset"),
    20:(gate("score8-api"),"score8-api.log distance/time"),21:(evaluation,"run/evaluator.json"),
    22:(evaluation,"run/evaluator.json UTC format"),23:(command_status.get(4,"NOT_RUN"),"run/commands-audit.json"),
    24:("BLOCKED","Исходное живое аудио отсутствует"),
    25:("BLOCKED","Нет достоверного пословного выравнивания MP3"),
    26:(command_status.get(6,"NOT_RUN"),"run/commands-audit.json spoken bid"),27:(owner,"ownership-budget-rag.log; reconnect.tap"),
    28:(evaluation,"rehearsal.tap; run/LEDOROOB_log.csv"),29:(evaluation,"run/evaluator.json synthetic labels"),
    30:(regression,"exits.txt"),
}
reg=[]
for row in prior("regulation-matrix.csv"):
    n=int(row["id"].split("-")[1])
    status,evidence=reg_map[n]
    reg.append(dict(id=row["id"], criterion=row["criterion_summary_from_stage_05_03"],
                    previous_status=row["status"],status=status,evidence=evidence))
write("REG.csv",reg,["id","criterion","previous_status","status","evidence"])
quota=[]
for row in prior("quota-matrix.csv"):
    quota.append(dict(id=row["id"],previous_status=row["status"],criterion=row["evidence"],status=gate("quota"),
                      evidence="ownership-budget-rag.log mock HTTP transport and PostgreSQL test DB"))
write("QUOTA.csv",quota,["id","criterion","previous_status","status","evidence"])

product = [
    (gate("lifecycle-browser","reconnect"),"lifecycle-browser.tap; reconnect.tap"),
    (gate("score8-api"),"score8-api.log"),(gate("django","score8-api"),"django.log; score8-api.log"),
    (gate("data8"),"data8.tap"),(proactivity,"run/summary.json"),
    (api,"score8-api.log; life8-api.log"),(api,"score8-api.log; life8-api.log"),
    (command_status.get(6,"NOT_RUN"),"run/commands-audit.json"),
    (gate("django","voice"),"django.log; voice.tap correction/ambiguous command"),
    (api,"life8-api.log concurrent and stale versions"),
    (gate("life8-api"),"life8-api.log simulated passenger"),
    (gate("django","score8-api"),"django.log; score8-api.log"),
    (gate("voice","django"),"voice.tap; django.log configured floor"),
    (gate("voice","django"),"voice.tap; django.log disable and pending"),
    (gate("life8-api","browser"),"life8-api.log; browser.tap"),
    (gate("voice"),"voice.tap explicit confirmation before passenger message"),
    (gate("django","voice"),"django.log history; voice.tap earnings"),
    (gate("voice"),"voice.tap archive relocation and routes"),
    (rar,"rag-local.log; redis-pipeline.log synthetic facts"),
    (gate("lifecycle-browser","data8-browser"),"lifecycle-browser.tap; data8-browser.tap"),
    (gate("data8","prefix"),"data8.tap; prefix.log"),
    (wall if gate("browser")== "PASS" else gate("browser"),"run/diagnostics.json; browser.tap"),
    (evaluation,"run/LEDOROOB_log.csv and passport"),
    (gate("service-faults","between-segments","voice"),"service-faults.log; between-segments.tap; voice.tap"),
    (gate("prefix"),"prefix.log"),
    (owner,"ownership-budget-rag.log; reconnect.tap"),
    ("BLOCKED","Нет реальной сквозной задержки STT/LLM/TTS"),
    (stale,"run/evaluator.json advice length and availability in mock"),
    (gate("data8","two-tabs"),"data8.tap; two-tabs.json"),
    (gate("archive-decoding","redis-pipeline","scoring-perf"),"archive-decoding.log; redis-pipeline.log; scoring-perf.log"),
    (gate("archive-validation","archive-metadata"),"archive-validation.log; archive-metadata.log"),
    (gate("log8","offline-fault"),"log8-quota.log; offline-fault.tap"),
    ("BLOCKED","Нет независимой разметки организаторов"),
    (gate("django","rag-local"),"django.log RAG storage; rag-local.log"),
    (ten_commands,"run/commands-audit.json"),
    (ten_commands,"run/commands-audit.json mock STT through the real workflow"),
    (gate("life8-api","reconnect"),"life8-api.log; reconnect.tap"),
    (gate("service-faults","rag-local"),"service-faults.log; rag-local.log"),
    ("BLOCKED","Production-стенд вне локальной приёмки"),
    (regression,"build.log; openapi.log; browser.tap"),
]
cases=prior("acceptance-cases.csv")
assert len(cases)==len(product)==40
for case,(status,evidence) in zip(cases,product):
    case.update(previous_status=case["status"],previous_evidence=case["evidence"],status=status,evidence=evidence)
write("product-cases.csv",cases,list(cases[0]))
print(json.dumps({name:dict(__import__("collections").Counter(
    row["status"] for row in csv.DictReader((HERE / name).open(encoding="utf-8",newline=""))))
                  for name in ("FINAL8.csv","DEF.csv","REG.csv","QUOTA.csv","product-cases.csv")},indent=2))
