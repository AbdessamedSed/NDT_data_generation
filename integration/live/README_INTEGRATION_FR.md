# Intégration CORE/EMANE réelle sur cran-server — complément vérifié du ZIP Claude

Ce paquet contient les sources de Claude et des changements d'intégration. **Il n'a pas été compilé/exécuté sur cran-server par ChatGPT** : vous devez effectuer les commandes ci-dessous sur cette machine. Les fichiers sources restent protégés par SHA-256 et sauvegarde. Aucun script ne lance automatiquement 80 runs.

## Changements spécifiques ajoutés

1. Instrumentation de la réception **CORE/EMANE avant coalescence** dans `ingress_log.csv`, activée par `NDT_INGRESS_LOG` dans le lanceur réel. Les datagrammes envoyés, reçus par CORE, puis appliqués par ns-3 sont différenciés : ne pas considérer la coalescence Ditto comme perte réseau.
2. Correction des horodatages du builder live : `send_wall` du sender + `recv_wall` du DT, jointure exacte par `seq`, conversion vers l'horloge PT, préservation du coût envoyé même si le message n'a pas été appliqué.
3. Rejet des transitions aux fidélités invalides/NaN, refus d'un débit RLC parfait en absence de paquets PT, ordre IQL des actions **frequency-major** : `(1,M),(1,T),(1,MT),(2,M),...`.
4. Split par **seed** (groupant les trajectoires partagées entre scénarios). Toujours contrôler l'équilibre réel des splits avant entraînement.
5. `CAL2_FULL` reclassé diagnostic non bloquant, sans masquer les mesures de saturation.
6. Les scripts `run_SC0*_dataset.py` sont modifiés pour utiliser `results_$NDT_RESULTS_TAG` (par défaut `results_ndtfix`) et refuser de supprimer un run existant. Les résultats `results_before_ndtfix_*` ne sont pas modifiés.
7. Script de préflight avec contrôle SHA, détection des anciens processus et inventaire des profils EMANE ; installation **bloquée** si les sources gardées ont changé ou si un vieux processus NDT tourne encore.
8. Scripts `run_live_pilot.sh`, `check_live_chain.py` : test réel des jonctions PT -> CORE/EMANE -> Ditto -> DT.

## État initial observé dans les logs de l'utilisateur

- **Bonne arborescence PT :** `~/omnet/NDT_journal/omnet/FiveG_network` (ne pas déployer sur `~/omnet/FiveG_network`).
- CORE daemon et conteneurs Docker Ditto fonctionnent ; **ne pas les arrêter globalement**.
- Anciens bridges encore visibles : ingress 3404691, adapter 3404716, sender 3404898 (PIDs historiques, vérifier avant toute action).
- Aucune simulation OMNeT/ns-3 active visible dans les sorties transmises. Pour éviter de supprimer une session d'un tiers, le script ne tue aucun processus automatiquement.

### 1. Contrôle du serveur (sans modification)

```bash
cd ~/ndt_deployment/ndt-corrections
bash integration/safe_deploy.sh --check
python3 integration/server_preflight.py
```

### 2. Arrêt ciblé des anciens bridges, seulement si aucun simulateur PT/DT ne tourne

```bash
ps -o pid,ppid,etime,args -p 3404691,3404716,3404898
# Si les PIDs sont toujours ceux de l'ancienne session (et non recyclés) :
kill -TERM 3404691 3404898
sudo kill -TERM 3404716
# Ancien watcher de la même session, s'il correspond toujours au PID 3405173 :
ps -o pid,ppid,args -p 3405173
kill -TERM 3405173
sleep 2
python3 integration/server_preflight.py --require-idle
```

Si le préflight indique encore d'autres processus associés à l'ancienne session, les arrêter à partir de leur *session CORE spécifique* plutôt que tuer `core-daemon` ou Docker. Une session CORE obsolète peut être nettoyée par le lanceur existant ; contrôler les autres utilisateurs du serveur avant toute suppression de session partagée.

### 3. Installation contrôlée + compilation

```bash
cd ~/ndt_deployment/ndt-corrections
bash integration/safe_deploy.sh --apply
```

Le script vérifie les empreintes des fichiers réellement utilisés, crée une sauvegarde `~/ndt_backup_<timestamp>/`, installe, vérifie le passage des variables d'environnement à l'ingress et au sender CORE, puis compile les deux simulateurs en release. En cas d'échec, **arrêter et lire** `~/ndt_deployment/logs/`, ne pas lancer de simulation avec un mélange ancien/nouveau.

### 4. Calibration Stage A (sans CORE/Ditto)

```bash
bash ~/omnet/NDT_journal/scripts/validation/stage_a.sh |& tee ~/ndt_deployment/logs/stageA.log
```

Ne passer aux pilotes live que si A1, CAL1, CAL2 et A3 sont réussis. `CAL2_FULL` est diagnostic.

### 5. Smoke test réel SC02 (CORE/EMANE C0 + Ditto)

```bash
cd ~/ndt_deployment/ndt-corrections
bash integration/run_live_pilot.sh --scenario SC02 --profile C0 \
  --variant SC02 --duration 60 --seed 101 --tag smoke01
```

Résultats attendus : `~/omnet/NDT_journal/scenarios/SC02_mobility/results_smoke01/SC02_seed_101/raw/`.

```bash
python3 integration/check_live_chain.py \
  ~/omnet/NDT_journal/scenarios/SC02_mobility/results_smoke01/SC02_seed_101
```

Ce smoke vérifie **un vrai trajet sur CORE/EMANE, vrai Ditto, vrai ns-3**, ainsi que les journaux de messages. Il ne valide pas 21 actions avec 8 échantillons/action (60 s ne suffisent pas).

### 6. Pilote complet SC02R 480 s et profils SC05

```bash
bash integration/run_live_pilot.sh --scenario SC02 --profile C0 \
  --variant SC02R --duration 480 --seed 101 --tag pilot02r
bash integration/run_live_pilot.sh --scenario SC05 --profile C1 \
  --duration 480 --seed 101 --tag pilot05c1
bash integration/run_live_pilot.sh --scenario SC05 --profile C2 \
  --duration 480 --seed 101 --tag pilot05c2
```

Chaque run écrit dans un dossier `results_<tag>`. Refaire un `server_preflight.py --require-idle` entre les runs si des processus temporaires subsistent. Les profils C0/C1/C2 sont **lus tels qu'ils existent sur le serveur** ; aucune capacité de lien n'est modifiée automatiquement. Les trois profils pourraient tous être à 2 Mbit/s, malgré leurs noms.

À 480 s, `run_live_pilot.sh` appelle `pilot_acceptance.py` automatiquement. En cas d'échec G1/G2/G4/G5/G6/G7, n'entraîner aucun RL et ne pas régénérer les 80 runs.

### Notes RL

Le builder corrected exporte 18 features et 21 indices frequency-major. L'ancien entraînement IQL n'a **pas** été adapté dans ce paquet : ne pas commencer son entraînement avant d'avoir confirmé le contrat `input_dim=18`, la définition de récompense, le traitement des timeouts et l'usage des nouvelles transitions. L'ancien collecteur conserve des observations de diagnostic, mais ses colonnes de débit sont obsolètes pour la nouvelle définition RLC ; utiliser le builder sur les compteurs cumulés et ne pas interpréter le débit legacy.

### Retour arrière

Consulter `~/ndt_deployment/logs/ndt_integration_apply.log` pour l'emplacement exact de la sauvegarde, puis exécuter son `restore.sh` si nécessaire, après arrêt des processus utilisant les nouveaux binaires. Le rollback des sources ne remet pas automatiquement l'état des sessions CORE/Docker à un état antérieur ; les données existantes ne sont pas supprimées.
