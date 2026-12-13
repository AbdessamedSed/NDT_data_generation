#!/usr/bin/env python3
"""Read-only inspection of newly generated NDT fidelity/action/communication sequences.
Does not launch, stop, or modify any simulator or campaign files.
"""
import argparse
import bisect
import csv
import json
import math
import statistics as stats
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path.home() / 'omnet/NDT_journal'
SCENARIOS = {
    'SC01':'SC01_baseline_nominal', 'SC02':'SC02_mobility',
    'SC03':'SC03_traffic', 'SC04':'SC04_joint_MT',
    'SC05':'SC05_link_limited', 'SC06':'SC06_compute_limited',
}
CAMPAIGN = ROOT / 'campaign_preparation/20261213_regeneration_480s'


def load_jsonl(p):
    if not p.is_file():
        raise SystemExit(f'Fichier absent : {p}')
    result=[]
    with p.open() as fh:
        for lineno,line in enumerate(fh,1):
            if not line.strip():
                continue
            try:
                result.append(json.loads(line))
            except json.JSONDecodeError:
                # A line being appended concurrently may be incomplete.
                print(f'[ATTENTION] ligne JSON non lisible {p.name}:{lineno}')
    return result


def value(v):
    try:
        x=float(v)
        return x if math.isfinite(x) else None
    except (TypeError, ValueError):
        return None


def avg(v):
    v=[x for x in v if x is not None]
    return stats.mean(v) if v else None


def fmt(v, n=2):
    return '-' if v is None else f'{v:.{n}f}'


def valid_sinr(v):
    v=value(v)
    return v if v is not None and -200 < v < 200 else None


def get_ue(r, uid):
    return next((u for u in (r.get('per_ue') or []) if u.get('ue_id')==uid), {})


def write_csv(path, rows):
    if not rows:
        return
    keys=list(dict.fromkeys(k for r in rows for k in r))
    with path.open('w',newline='') as f:
        wr=csv.DictWriter(f, fieldnames=keys)
        wr.writeheader()
        wr.writerows(rows)
    print('CSV :', path)


def main():
    p=argparse.ArgumentParser(description='Examiner les séries PT-DT, AoI, CORE/EMANE et actions')
    p.add_argument('--scenario',choices=SCENARIOS,default='SC01')
    p.add_argument('--seed',type=int,default=101)
    p.add_argument('--profile',choices=['C0','C1','C2'],default='C0')
    p.add_argument('--start',type=float,default=0,help='Seconde de début en horloge réelle du run')
    p.add_argument('--end',type=float,default=120,help='Seconde de fin')
    p.add_argument('--step',type=int,default=10,help='Pas d’affichage de la table en secondes')
    p.add_argument('--ue',default='ue6',help='UE pour les graphiques et la chronologie détaillée')
    p.add_argument('--run-dir',type=Path,help='Dossier explicite d’un run, si nécessaire')
    a=p.parse_args()
    if a.end<=a.start or a.step<1:
        p.error('--end doit dépasser --start et --step >= 1')

    if a.run_dir:
        run=a.run_dir.expanduser()
    else:
        base=ROOT/'scenarios'/SCENARIOS[a.scenario]/'results'
        if a.scenario=='SC05':
            run=base/f'seed_{a.seed}_{a.profile}_480s'
        elif a.scenario=='SC06':
            run=base/'calibration'/f'F8_seed_{a.seed}'
        else:
            run=base/f'seed_{a.seed}'
    f=load_jsonl(run/'fidelity/fidelity_timeseries.jsonl')
    d=load_jsonl(run/'observations/decision_observations.jsonl')
    if not f or not d:
        raise SystemExit('Aucune observation enregistrée')
    summary_path=run/'summary/run_summary.json'
    summary=json.loads(summary_path.read_text()) if summary_path.is_file() else {}
    t0=value(f[0].get('wall_time'))
    if t0 is None:
        raise SystemExit('wall_time absent dans la fidélité')
    d_times=[value(r.get('wall_time')) for r in d]

    def preceding_decision(wall_time):
        idx=bisect.bisect_right(d_times,wall_time)-1
        return d[idx] if idx>=0 else {}

    full=[]
    observed_ues=set()
    for r in f:
        t=value(r.get('wall_time'))
        if t is None:
            continue
        relative=t-t0
        decision=preceding_decision(t)
        comm=decision.get('communication') or {}
        act=r.get('action') or {}
        ue_rows=r.get('per_ue') or []
        observed_ues.update(str(u.get('ue_id')) for u in ue_rows)
        pt_thr=[value(u.get('pt_rlc_throughput_Bps')) for u in ue_rows]
        dt_thr=[value(u.get('dt_rlc_throughput_Bps')) for u in ue_rows]
        pt_sinr=[valid_sinr(u.get('pt_sinr_dl_db')) for u in ue_rows]
        dt_sinr=[valid_sinr(u.get('dt_sinr_dl_db')) for u in ue_rows]
        pt_act=[x for x in pt_thr if x is not None]
        dt_act=[x for x in dt_thr if x is not None]
        full.append(dict(t=relative,pt_sim=r.get('pt_sim_time'),dt_sim=r.get('ns3_sim_time'),
            aoi_M=value(r.get('aoi_M_s')),aoi_T=value(r.get('aoi_T_s')),
            source_M=r.get('source_sim_time_M'),source_T=r.get('source_sim_time_T'),
            pos_error_m=value((r.get('aggregates') or {}).get('mean_position_error_m')),
            sinr_error_db=value((r.get('aggregates') or {}).get('mean_sinr_abs_error_db')),
            thr_error_Bps=value((r.get('aggregates') or {}).get('mean_throughput_abs_error')),
            sum_PT_Bps=sum(pt_act) if pt_act else None,
            sum_DT_Bps=sum(dt_act) if dt_act else None,
            mean_PT_sinr_db=avg(pt_sinr),mean_DT_sinr_db=avg(dt_sinr),
            freq_hz=act.get('frequency_hz'),mask=act.get('mask'),
            rtt_ms=value(comm.get('rtt_avg_ms')),
            jitter_ms=value(comm.get('jitter_rtt_mdev_ms')),
            loss_pct=value(comm.get('packet_loss_pct'))))

    # One row per second and per UE, even if the flow is inactive.
    per_ue=[]
    for r in f:
        t=value(r.get('wall_time'))
        if t is None: continue
        for u in r.get('per_ue') or []:
            ps=valid_sinr(u.get('pt_sinr_dl_db'))
            ds=valid_sinr(u.get('dt_sinr_dl_db'))
            per_ue.append(dict(t=t-t0,ue=u.get('ue_id'),
                pt_thr_Bps=value(u.get('pt_rlc_throughput_Bps')),
                dt_thr_Bps=value(u.get('dt_rlc_throughput_Bps')),
                pt_sinr_db=ps,dt_sinr_db=ds,
                sinr_abs_error_db=abs(ps-ds) if ps is not None and ds is not None else None,
                pos_error_m=value(u.get('position_error_m')),
                pt_packet_B=value(u.get('pt_packet_size_B')),
                dt_packet_B=value(u.get('dt_packet_size_B')),
                pt_interval_s=value(u.get('pt_interval_s')),
                dt_interval_s=value(u.get('dt_interval_s'))))

    action_rows=[]
    for obj in d:
        act=obj.get('action') or {}
        sync=obj.get('synchronization') or {}
        comm=obj.get('communication') or {}
        t=value(obj.get('wall_time'))
        if t is None: continue
        row=dict(t=t-t0,decision=obj.get('decision_index'),
            frequency_hz=act.get('frequency_hz'),mask=act.get('mask'),
            sync_sent=value(sync.get('sync_messages_sent')),
            sync_received=value(sync.get('sync_messages_received')),
            sync_lost=value(sync.get('sync_messages_lost')),
            delivery_ratio=value(sync.get('delivery_ratio')),
            sync_delay_ms=value(sync.get('mean_sync_delay_ms')),
            sync_wire_kbps=value(sync.get('sync_wire_kbps')),
            rtt_ms=value(comm.get('rtt_avg_ms')),
            jitter_ms=value(comm.get('jitter_rtt_mdev_ms')),
            packet_loss_pct=value(comm.get('packet_loss_pct')))
        action_rows.append(row)

    out=CAMPAIGN/'inspection'/f'{a.scenario}_seed_{a.seed}'
    if a.scenario=='SC05': out=out.with_name(out.name+'_'+a.profile)
    out.mkdir(parents=True,exist_ok=True)
    write_csv(out/'pt_dt_1hz.csv',full)
    write_csv(out/'per_ue_1hz.csv',per_ue)
    write_csv(out/'actions_sync_core_2s.csv',action_rows)

    print(f'\nRUN : {run}')
    print(f'Status valid={summary.get("valid", "encore en cours")} | observations={len(f)} | décisions={len(d)}')
    print(f'Période affichée: {a.start} à {a.end} s depuis le premier snapshot; pas {a.step} s')
    print('\nTEMPS | THR PT/DT (somme des flux actifs, B/s) | SINR PT/DT (moyenne UE actifs, dB) | AOI M/T | ACT | CORE RTT')
    print(f'{"t(s)":>6} {"PT B/s":>10} {"DT B/s":>10} {"SINR PT":>9} {"SINR DT":>9} {"AoI M":>7} {"AoI T":>7} {"Hz":>4} {"mask":>4} {"RTTms":>7}')
    prev_bucket=None
    for r in full:
        t=r['t']; bucket=round(t/a.step)
        if a.start<=t<=a.end and abs(t-bucket*a.step)<=0.55 and bucket!=prev_bucket:
            prev_bucket=bucket
            print(f'{t:6.1f} {fmt(r["sum_PT_Bps"]):>10} {fmt(r["sum_DT_Bps"]):>10} '
                  f'{fmt(r["mean_PT_sinr_db"]):>9} {fmt(r["mean_DT_sinr_db"]):>9} '
                  f'{fmt(r["aoi_M"]):>7} {fmt(r["aoi_T"]):>7} '
                  f'{str(r["freq_hz"]):>4} {str(r["mask"]):>4} {fmt(r["rtt_ms"]):>7}')

    print(f'\nDÉTAIL {a.ue} :')
    print(f'{"t(s)":>6} {"PT B/s":>10} {"DT B/s":>10} {"SINR PT":>9} {"SINR DT":>9} {"POS m":>7}')
    prev_bucket=None
    for r in per_ue:
        if r['ue']!=a.ue: continue
        t=r['t']; bucket=round(t/a.step)
        if a.start<=t<=a.end and abs(t-bucket*a.step)<=0.55 and bucket!=prev_bucket:
            prev_bucket=bucket
            print(f'{t:6.1f} {fmt(r["pt_thr_Bps"]):>10} {fmt(r["dt_thr_Bps"]):>10} '
                  f'{fmt(r["pt_sinr_db"]):>9} {fmt(r["dt_sinr_db"]):>9} {fmt(r["pos_error_m"]):>7}')

    print('\nRÉSUMÉ PAR UE (sur toute la durée du run)')
    print(f'{"UE":>5} {"PT B/s":>10} {"DT B/s":>10} {"DT>0":>7} {"SINR_MAE":>10} {"N_SINR":>8} {"DT_sinr_chg":>12} {"POS m":>8}')
    for uid in sorted(observed_ues):
        rows=[r for r in per_ue if r['ue']==uid]
        if not any((r['pt_thr_Bps'] or 0)>0 or (r['dt_thr_Bps'] or 0)>0 for r in rows):
            continue
        dt_positive=sum((r['dt_thr_Bps'] or 0)>0 for r in rows)
        sinr_err=[r['sinr_abs_error_db'] for r in rows if r['sinr_abs_error_db'] is not None]
        measured=[r['dt_sinr_db'] for r in rows if r['dt_sinr_db'] is not None]
        changes=sum(abs(b-a)>1e-4 for a,b in zip(measured,measured[1:]))
        print(f'{uid:>5} {fmt(avg([r["pt_thr_Bps"] for r in rows])):>10} '
              f'{fmt(avg([r["dt_thr_Bps"] for r in rows])):>10} '
              f'{dt_positive:>3}/{len(rows):<3} {fmt(avg(sinr_err)):>10} '
              f'{len(sinr_err):>4}/{len(rows):<3} {changes:>12} '
              f'{fmt(avg([r["pos_error_m"] for r in rows])):>8}')

    print('\nACTIONS : distribution des fréquences:',dict(sorted(Counter(str(r['frequency_hz']) for r in action_rows).items())))
    print('ACTIONS : distribution des masques:',dict(Counter(str(r['mask']) for r in action_rows)))
    print('ACTIONS : combinaisons:',len(set((r['frequency_hz'],r['mask']) for r in action_rows)),'/21')
    sent=sum(r['sync_sent'] or 0 for r in action_rows)
    recv=sum(r['sync_received'] or 0 for r in action_rows)
    print(f'CORE/EMANE sync: sent={sent:.0f} recv={recv:.0f} taux global={fmt(recv/sent*100 if sent else None)}%')
    print('RTT moyen (ms):',fmt(avg([r['rtt_ms'] for r in action_rows])),
          'jitter (ms):',fmt(avg([r['jitter_ms'] for r in action_rows])),
          'perte (pct):',fmt(avg([r['packet_loss_pct'] for r in action_rows])))
    for domain in ('M','T'):
        incorrect=[]
        aoi=[]
        for row in full:
            t=value(row['pt_sim']); src=value(row[f'source_{domain}']); age=row[f'aoi_{domain}']
            if None not in (t,src,age) and abs((t-src)-age)>0.25:
                incorrect.append(row['t'])
            if age is not None:aoi.append(age)
        print(f'AoI {domain}: moy={fmt(avg(aoi))} max={fmt(max(aoi) if aoi else None)} '
              f'negatifs={sum(x<0 for x in aoi)} incohérences={len(incorrect)}')

    # Each figure has a separate canvas, no simulator intervention.
    try:
        import matplotlib
        matplotlib.use('Agg')
        import matplotlib.pyplot as plt
    except ImportError:
        print('Graphiques non créés : matplotlib indisponible (CSV disponibles).')
        return
    sel=[r for r in per_ue if r['ue']==a.ue]
    def graph(name, title, x, series, ylabel, drawstyle='default'):
        fig,ax=plt.subplots(figsize=(11,4))
        for label,y in series:
            ax.plot(x,y,label=label,linewidth=1.2,drawstyle=drawstyle)
        ax.set(title=title,xlabel='Temps depuis le début de la collecte (s)',ylabel=ylabel)
        ax.set_xlim(0,max(480, max(x,default=0)))
        ax.grid(alpha=0.25)
        ax.legend()
        fig.tight_layout()
        dest=out/name
        fig.savefig(dest,dpi=150)
        plt.close(fig)
        print('GRAPHIQUE :',dest)
    graph('throughput_'+a.ue+'.png','Throughput '+a.ue+' : PT vs DT',
          [r['t'] for r in sel],
          [('PT',[r['pt_thr_Bps'] for r in sel]),('DT',[r['dt_thr_Bps'] for r in sel])], 'RLC throughput (B/s)')
    graph('sinr_'+a.ue+'.png','SINR '+a.ue+' : PT vs DT (sentinelles exclues)',
          [r['t'] for r in sel],
          [('PT',[r['pt_sinr_db'] for r in sel]),('DT',[r['dt_sinr_db'] for r in sel])], 'SINR DL (dB)')
    graph('aoi_M_T.png','Age of Information : M et T',
          [r['t'] for r in full],
          [('AoI M',[r['aoi_M'] for r in full]),('AoI T',[r['aoi_T'] for r in full])], 'AoI (s)')
    graph('action_frequency.png','Actions : fréquence de synchronisation',
          [r['t'] for r in action_rows],
          [('Fréquence choisie',[r['frequency_hz'] for r in action_rows])], 'Fréquence (Hz)',drawstyle='steps-post')
    graph('core_rtt.png','CORE/EMANE : RTT',
          [r['t'] for r in action_rows],
          [('RTT',[r['rtt_ms'] for r in action_rows])], 'RTT (ms)')
    graph('sync_tx_rx.png','Synchronisation CORE/EMANE : messages émis et reçus par décision',
          [r['t'] for r in action_rows],
          [('Émis',[r['sync_sent'] for r in action_rows]),
           ('Reçus',[r['sync_received'] for r in action_rows])], 'Messages par décision (2 s)')
    mask_levels={'M':0,'T':1,'MT':2}
    graph('action_masks.png','Actions : domaine synchronisé (M=0, T=1, MT=2)',
          [r['t'] for r in action_rows],
          [('Masque',[mask_levels.get(r['mask']) for r in action_rows])],
          'Domaine (M=0, T=1, MT=2)', drawstyle='steps-post')

if __name__=='__main__':
    main()
