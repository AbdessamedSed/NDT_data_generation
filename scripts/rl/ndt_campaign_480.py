#!/usr/bin/env python3
"""Regenerate the 80 NDT runs, preserve historical data, audit each new run.

Usage on cran-server:
    python3 -u scripts/rl/ndt_campaign_480.py --dry-run
    python3 -u scripts/rl/ndt_campaign_480.py --run
    python3 scripts/rl/ndt_campaign_480.py --status
"""
import argparse
import csv
import json
import math
import re
import shutil
import statistics
import subprocess
import sys
import threading
import time
from collections import Counter
from pathlib import Path

ROOT = Path.home() / "omnet/NDT_journal"
DURATION = 480
CAMPAIGN = ROOT / "campaign_preparation/20261213_regeneration_480s"
PROFILE_DIR = ROOT / "core_profiles"
SCRIPTS = {
    "SC01": "scenarios/SC01_baseline_nominal/run_SC01_dataset.py",
    "SC02": "scenarios/SC02_mobility/run_SC02_dataset.py",
    "SC03": "scenarios/SC03_traffic/run_SC03_dataset.py",
    "SC04": "scenarios/SC04_joint_MT/run_SC04_dataset.py",
    "SC05": "scenarios/SC05_link_limited/run_SC05_dataset.py",
    "SC06": "scenarios/SC06_compute_limited/run_SC06_calibration.py",
}
ALLOW_F = {1, 2, 5, 10, 20, 30, 50}
ALLOW_M = {"M", "T", "MT"}


def read_json(path):
    return json.loads(Path(path).read_text())


def rows(path):
    if not path.is_file():
        return []
    try:
        return [json.loads(x) for x in path.open() if x.strip()]
    except (OSError, ValueError):
        return []


def num(x):
    try:
        n = float(x)
        return n if math.isfinite(n) else None
    except (ValueError, TypeError):
        return None


def mean(values):
    v = [x for x in values if x is not None]
    return statistics.mean(v) if v else None


def fmt(value, digits=2):
    return "-" if value is None else f"{value:.{digits}f}"


def profile_files(label):
    # C0 is explicitly defined by the historical launchers.
    if label == "C0":
        a, b = PROFILE_DIR / "C0_clean.py", PROFILE_DIR / "C0_clean_profile.py"
        if a.is_file() and b.is_file():
            return a, b
        raise RuntimeError(f"Profil C0 manquant : {a}, {b}")

    candidates = []
    for a in PROFILE_DIR.glob(f"{label}_*.py"):
        if a.stem.endswith("_profile"):
            continue
        b = a.with_name(a.stem + "_profile.py")
        if b.is_file():
            candidates.append((a, b))
    if len(candidates) != 1:
        found = [p.name for p in PROFILE_DIR.glob(f"{label}_*.py")]
        raise RuntimeError(
            f"Profil {label} non identifiable sans ambiguïté. "
            f"Paires trouvées={[(a.name,b.name) for a,b in candidates]}; "
            f"fichiers={found}. Corriger le mapping avant de lancer les 80 runs."
        )
    return candidates[0]


def build_plan():
    manifest = read_json(ROOT / "rl_data/final_runs_manifest.json")
    split = read_json(ROOT / "rl_data/dataset_sc01_sc06/split_manifest.json")
    plan, replacements = [], {}
    for sc, cfg in manifest.items():
        if sc not in SCRIPTS:
            raise RuntimeError(f"Scénario inconnu {sc}")
        base = ROOT / "scenarios" / cfg["folder"] / "results"
        for original in cfg["runs"]:
            if sc == "SC05":
                m = re.fullmatch(r"seed_(\d+)_(C[012])_600s", original)
                if not m:
                    raise RuntimeError(f"Nom SC05 non reconnu : {original}")
                seed, profile = int(m[1]), m[2]
                new_name = f"seed_{seed}_{profile}_480s"
                # SC05 launcher ignores --link-label in its output path.
                temp = base / f"seed_{seed}"
                pa, pb = profile_files(profile)
                extra = ["--core-scenario", str(pa),
                         "--core-profile", str(pb), "--link-label", profile]
            elif sc == "SC06":
                m = re.fullmatch(r"calibration/F8_seed_(\d+)", original)
                if not m:
                    raise RuntimeError(f"Nom SC06 non reconnu : {original}")
                seed, profile = int(m[1]), "F8"
                new_name, temp = original, base / original
                extra = ["--flows", "8"]
            else:
                m = re.fullmatch(r"seed_(\d+)", original)
                if not m:
                    raise RuntimeError(f"Nom {sc} non reconnu : {original}")
                seed, profile = int(m[1]), "-"
                new_name, temp = original, base / original
                extra = []
            target = base / new_name
            cmd = [sys.executable, "-u", str(ROOT / SCRIPTS[sc]),
                   "--seed", str(seed), "--duration", str(DURATION)] + extra
            plan.append(dict(scenario=sc, seed=seed, profile=profile,
                             old=original, new=new_name, temp=str(temp),
                             target=str(target), cmd=cmd,
                             id=f"{sc}_{new_name.replace('/', '_')}"))
            replacements[(sc, original)] = new_name
    if len(plan) != 80 or len({x['id'] for x in plan}) != 80:
        raise RuntimeError("Manifest invalide : 80 runs uniques attendus")
    expected = Counter({"SC01":10,"SC02":10,"SC03":10,
                        "SC04":10,"SC05":30,"SC06":10})
    if Counter(x["scenario"] for x in plan) != expected:
        raise RuntimeError("Répartition des scénarios inattendue")
    split_keys = []
    for subset, expected_n in (("train",48),("val",16),("test",16)):
        if len(split.get(subset,[])) != expected_n:
            raise RuntimeError(f"Split {subset}: {expected_n} runs attendus")
        for item in split[subset]:
            split_keys.append((item["scenario"], item["run"]))
    if Counter(split_keys) != Counter(replacements.keys()):
        raise RuntimeError("Manifest split différent du manifest 80 runs")
    new_manifest = {sc:{"folder": cfg["folder"],
                        "runs":[replacements[(sc,run)] for run in cfg["runs"]]}
                    for sc,cfg in manifest.items()}
    new_split = {subset:[dict(item, run=replacements[(item["scenario"],item["run"])])
                         for item in split[subset]] for subset in ("train","val","test")}
    for script in SCRIPTS.values():
        if not (ROOT / script).is_file():
            raise RuntimeError(f"Lanceur absent : {ROOT/script}")
    return plan, new_manifest, new_split


def audit(run):
    problems, warnings = [], []
    summary_path = run / "summary/run_summary.json"
    try:
        summary = read_json(summary_path)
    except Exception:
        summary = {}
    f = rows(run / "fidelity/fidelity_timeseries.jsonl")
    d = rows(run / "observations/decision_observations.jsonl")
    a = rows(run / "raw/actions.jsonl")
    c = rows(run / "raw/communication_metrics.jsonl")
    metrics = {"n_fidelity":len(f), "n_decision":len(d),
               "n_action":len(a), "n_comm":len(c)}
    for name, actual, expect in (("fidelity",len(f),480),
                                 ("decision",len(d),240),
                                 ("actions",len(a),240),
                                 ("communication",len(c),240)):
        if actual != expect:
            problems.append(f"{name}={actual}/{expect}")
    if not summary.get("valid"):
        problems.append("run_summary.valid=false ou absent")
    if not f or not d:
        return problems + ["observations PT/DT manquantes"], warnings, metrics

    for label, sequence, period in (("fidelity",f,1.0),("RL",d,2.0)):
        ts = [num(x.get("wall_time")) for x in sequence]
        diffs = [b-a for a,b in zip(ts, ts[1:]) if a is not None and b is not None]
        if not diffs or any(x <= 0 for x in diffs) or abs(mean(diffs)-period)>0.15:
            problems.append(f"cadence {label} incorrecte")
    for key in ("pt_sim_time", "ns3_sim_time"):
        vals = [num(x.get(key)) for x in f]
        if any(x is None for x in vals) or any(b <= a for a,b in zip(vals,vals[1:])):
            problems.append(f"progression temps {key} incorrecte")

    for domain in ("M","T"):
        vals = [num(x.get(f"aoi_{domain}_s")) for x in f]
        if any(x is None or x < 0 for x in vals):
            problems.append(f"AoI {domain} absente/négative")
        for obj,v in zip(f,vals):
            pt = num(obj.get("pt_sim_time"))
            src = num(obj.get(f"source_sim_time_{domain}"))
            if None not in (pt,src,v) and abs((pt-src)-v)>0.25:
                problems.append(f"AoI {domain} incohérente avec timestamps")
                break
        metrics[f"aoi_{domain}"] = mean(vals)

    action_pairs = set()
    for obj in d:
        ac = obj.get("action") or {}
        hz = num(ac.get("frequency_hz"))
        mask = ac.get("mask")
        if hz is None or int(hz) not in ALLOW_F or mask not in ALLOW_M:
            problems.append("action invalide")
        else:
            action_pairs.add((int(hz),mask))
    metrics["action_pairs"] = len(action_pairs)
    if len(action_pairs)<21:
        warnings.append(f"couverture actions {len(action_pairs)}/21")

    errs = []; pos = []; sinr_err = []; per_ue = {}
    for obj in f:
        ag = obj.get("aggregates") or {}
        agg = num(ag.get("mean_sinr_abs_error_db"))
        if agg is not None and agg > 200:
            problems.append("agrégat SINR contaminé/supérieur à 200 dB")
        for u in obj.get("per_ue") or []:
            uid = str(u.get("ue_id"))
            v = per_ue.setdefault(uid, dict(pt=[], dt=[], sinr_pt=[], sinr_dt=[]))
            tp = num(u.get("pt_rlc_throughput_Bps"))
            td = num(u.get("dt_rlc_throughput_Bps"))
            v["pt"].append(tp)
            v["dt"].append(td)
            ps = num(u.get("pt_sinr_dl_db"))
            ds = num(u.get("dt_sinr_dl_db"))
            v["sinr_pt"].append(ps)
            v["sinr_dt"].append(ds)
            pe = num(u.get("position_error_m"))
            if pe is not None:
                pos.append(pe)
                if pe < 0:
                    problems.append("position négative")
            e = num(u.get("sinr_abs_error_db"))
            valid_pair = ps is not None and ds is not None and -200 < ps < 200 and -200 < ds < 200
            if not valid_pair and e is not None:
                problems.append("sentinelle SINR utilisée dans erreur")
            if valid_pair:
                sinr_err.append(abs(ps-ds))
                if e is None or abs(e-abs(ps-ds))>0.01:
                    problems.append("erreur SINR incohérente")
    active = {uid: v for uid,v in per_ue.items()
              if any(x is not None and x>0 for x in v["pt"]+v["dt"])}
    metrics["active_ues"] = len(active)
    metrics["position_mae_m"] = mean(pos)
    metrics["sinr_mae_db"] = mean(sinr_err)
    if not active:
        problems.append("aucun flux DL actif")
    for uid, v in active.items():
        pt_pos = sum(x is not None and x>0 for x in v["pt"])
        dt_pos = sum(x is not None and x>0 for x in v["dt"])
        n = len(v["dt"])
        pairs = [(p,q) for p,q in zip(v["sinr_pt"],v["sinr_dt"])
                 if p is not None and q is not None and -200<p<200 and -200<q<200]
        if pt_pos < n*0.25 or dt_pos < n*0.25:
            problems.append(f"{uid} throughput PT/DT absent (>75% du run)")
        if len(pairs) < n*0.25:
            problems.append(f"{uid} moins de 25% de paires SINR valides")
        if len({round(q,3) for _,q in pairs})<3:
            warnings.append(f"{uid} SINR DT peu variable")
    metrics["pt_throughput_Bps"] = mean([mean(v["pt"]) for v in active.values()])
    metrics["dt_throughput_Bps"] = mean([mean(v["dt"]) for v in active.values()])

    sync_vals=[x.get("synchronization") or {} for x in d]
    sent=[num(x.get("sync_messages_sent")) for x in sync_vals]
    recv=[num(x.get("sync_messages_received")) for x in sync_vals]
    if not sent or any(x is None or x<0 for x in sent+recv):
        problems.append("compteurs synchronisation absents/invalides")
    elif sum(sent)<=0 or sum(recv)<=0:
        problems.append("aucune synchronisation transmise/reçue")
    elif any(r>s+1 for r,s in zip(recv,sent)):
        problems.append("plus de sync reçues qu'envoyées")
    metrics["sync_delivery"] = (sum(recv)/sum(sent)) if sent and all(x is not None for x in sent+recv) and sum(sent)>0 else None
    metrics["warnings"] = "; ".join(sorted(set(warnings)))
    return sorted(set(problems)), sorted(set(warnings)), metrics


def archive_existing(path, category, job_id):
    if not path.exists():
        return
    folder = CAMPAIGN / category / job_id
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{path.name}_{time.strftime('%Y%m%d_%H%M%S')}"
    suffix=0
    while target.exists():
        suffix += 1
        target = folder / f"{path.name}_{time.strftime('%Y%m%d_%H%M%S')}_{suffix}"
    shutil.move(str(path), str(target))
    print(f"[ARCHIVE] {path} -> {target}", flush=True)


def save_progress(progress):
    p = CAMPAIGN / "progress.json"
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(progress, indent=2, ensure_ascii=False)+"\n")
    tmp.replace(p)
    fields = ["id","scenario","seed","profile","status","attempt","n_fidelity",
              "n_decision","active_ues","pt_throughput_Bps","dt_throughput_Bps",
              "sinr_mae_db","position_mae_m","aoi_M","aoi_T","sync_delivery",
              "action_pairs","reason","warnings"]
    tmpcsv = CAMPAIGN / "status.csv.tmp"
    with tmpcsv.open("w",newline="") as fd:
        writer=csv.DictWriter(fd, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        for entry in progress.values():
            writer.writerow(entry)
    tmpcsv.replace(CAMPAIGN / "status.csv")


def show_status(plan):
    p = CAMPAIGN / "progress.json"
    progress = read_json(p) if p.is_file() else {}
    counts = Counter(x.get("status","UNKNOWN") for x in progress.values())
    print(f"Campagne 480 s : {len(plan)} runs | {dict(counts)}")
    for sc in SCRIPTS:
        c=Counter(x.get("status","PENDING") for x in progress.values() if x.get("scenario")==sc)
        print(sc, dict(c))
    for x in progress.values():
        if x.get("status")=="RUNNING":
            job = next((y for y in plan if y["id"]==x["id"]),None)
            if job:
                output = Path(job["temp"])
                f = output / "fidelity/fidelity_timeseries.jsonl"
                d = output / "observations/decision_observations.jsonl"
                def lines(p):
                    if not p.exists(): return 0
                    return sum(1 for _ in p.open())
                print(f"EN COURS: {job['id']} : {lines(f)}/480 fidélité, {lines(d)}/240 RL")
    failed = [x for x in progress.values() if x.get("status")=="FAIL"]
    for x in failed[-10:]:
        print("FAIL:",x["id"],x.get("reason"))
    print("Rapport:",CAMPAIGN/"status.csv")


def keep_sudo(stop):
    while not stop.wait(55):
        subprocess.run(["sudo", "-n", "-v"], stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL)


def run_campaign(plan, new_manifest, new_split, limit=None):
    if subprocess.run(["sudo","-n","-v"],stdout=subprocess.DEVNULL,
                      stderr=subprocess.DEVNULL).returncode != 0:
        raise RuntimeError("sudo non actif : exécuter sudo -v dans la même session tmux")
    CAMPAIGN.mkdir(parents=True, exist_ok=True)
    (CAMPAIGN/"logs").mkdir(exist_ok=True)
    (CAMPAIGN/"manifest_480s.json").write_text(json.dumps(new_manifest,indent=2)+"\n")
    (CAMPAIGN/"split_manifest_480s.json").write_text(json.dumps(new_split,indent=2)+"\n")
    p = CAMPAIGN / "progress.json"
    progress = read_json(p) if p.is_file() else {}
    stop = threading.Event()
    worker = threading.Thread(target=keep_sudo, args=(stop,),daemon=True)
    worker.start()
    completed_this_launch=0
    try:
        for index, job in enumerate(plan,1):
            job_id=job["id"]
            old = progress.get(job_id,{})
            if old.get("status") in ("PASS","WARN") and Path(job["target"]).exists():
                print(f"[SKIP] {index}/80 {job_id} déjà validé",flush=True)
                continue
            if old.get("status")=="FAIL":
                print(f"[SKIP FAIL] {job_id} (réessai manuel nécessaire)",flush=True)
                continue
            if limit is not None and completed_this_launch>=limit:
                break
            if subprocess.run(["sudo","-n","-v"],stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL).returncode!=0:
                raise RuntimeError("Cache sudo expiré : campagne interrompue sans supprimer de données")
            temp=Path(job["temp"])
            target=Path(job["target"])
            # Original launchers call shutil.rmtree(temp) unconditionally.
            # Archive their target first, then any staging directory.
            archive_existing(target,"old_results",job_id)
            if temp != target:
                archive_existing(temp,"old_staging",job_id)
            progress[job_id]=dict(id=job_id,scenario=job["scenario"],
                                  seed=job["seed"],profile=job["profile"],
                                  status="RUNNING",attempt=0)
            save_progress(progress)
            print(f"\n[START] {index}/80 {job_id} (480 s)",flush=True)
            ok=False
            last_m={}
            reason=""
            for attempt in (1,2):
                progress[job_id]["attempt"]=attempt
                save_progress(progress)
                log=CAMPAIGN/"logs"/f"{job_id}_attempt{attempt}.log"
                with log.open("w") as fd:
                    try:
                        # Keep the controlling tmux tty for existing sudo policy.
                        result=subprocess.run(job["cmd"],cwd=ROOT,stdout=fd,
                                              stderr=subprocess.STDOUT,
                                              timeout=DURATION+360)
                        rc=result.returncode
                    except subprocess.TimeoutExpired:
                        raise RuntimeError(f"Timeout {job_id}. Stop: vérifier les processus avant reprise")
                problems,warnings,last_m = audit(temp)
                if rc:
                    problems.insert(0,f"exit_code={rc}")
                if not problems:
                    if temp!=target:
                        if target.exists():
                            archive_existing(target,"unexpected_target",job_id)
                        target.parent.mkdir(parents=True,exist_ok=True)
                        shutil.move(str(temp),str(target))
                    status="WARN" if warnings else "PASS"
                    progress[job_id].update(last_m,status=status,reason="",
                                             warnings="; ".join(warnings))
                    save_progress(progress)
                    print(f"[{status}] {job_id} | PTthr={fmt(last_m.get('pt_throughput_Bps'))} "
                          f"DTthr={fmt(last_m.get('dt_throughput_Bps'))} B/s | "
                          f"SINR_MAE={fmt(last_m.get('sinr_mae_db'))} dB | "
                          f"AoI M/T={fmt(last_m.get('aoi_M'))}/{fmt(last_m.get('aoi_T'))} s",flush=True)
                    ok=True
                    break
                reason="; ".join(sorted(set(problems)))
                print(f"[ATTEMPT {attempt} FAILED] {job_id}: {reason}",flush=True)
                archive_existing(temp,"failed_attempts",f"{job_id}_attempt{attempt}")
                if attempt==1:
                    time.sleep(18)  # Existing launchers leave +15 s simulation headroom.
            if not ok:
                progress[job_id].update(last_m,status="FAIL",reason=reason)
                save_progress(progress)
                print(f"[FAIL] {job_id} | passage au suivant",flush=True)
            completed_this_launch+=1
            # Allow the +15s PT/DT run headroom to finish before next startup.
            time.sleep(18)
    finally:
        stop.set()
    show_status(plan)


def main():
    ap=argparse.ArgumentParser()
    mode=ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run",action="store_true")
    mode.add_argument("--run",action="store_true")
    mode.add_argument("--status",action="store_true")
    ap.add_argument("--limit",type=int,default=None,
                    help="Seulement N runs pour ce lancement (optionnel)")
    args=ap.parse_args()
    plan, manifest, split = build_plan()
    if args.status:
        show_status(plan)
        return
    print("Manifest original : 80 runs ; train/val/test = 48/16/16")
    print("Durée : 480s ; fidélité 1s ; décisions 2s ; 240 décisions/run")
    print("SC05 profils :",{x["profile"] for x in plan if x["scenario"]=="SC05"})
    for label in ("C0","C1","C2"):
        a,b=profile_files(label)
        print(f"  {label} : scenario={a.name} profile={b.name}")
    print("Répertoire rapport:",CAMPAIGN)
    if args.dry_run:
        for job in plan:
            print(f"{job['id']}: {job['new']} <- {job['old']}")
        print("[DRY-RUN OK] Aucun fichier modifié ; aucune simulation lancée")
        return
    run_campaign(plan, manifest, split, limit=args.limit)

if __name__=="__main__":
    try:
        main()
    except (RuntimeError, OSError, ValueError) as e:
        print("[STOP SECURISE]",e,file=sys.stderr)
        sys.exit(2)
