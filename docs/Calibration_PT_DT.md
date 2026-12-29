# Calibration inter-simulateurs du jumeau numérique 5G

**OMNeT++/Simu5G (PT) — ns-3/5G-LENA (DT)**
Note technique de reproductibilité — campagne du 15–17 décembre 2026, bilan du 28 décembre 2026.

## 1. Objectif et périmètre

Réduire les divergences intrinsèques entre simulateurs avant d'étudier l'effet de la synchronisation adaptative. Le PT est simulé sous OMNeT++/INET/Simu5G, le DT sous ns-3/5G-LENA. La chaîne live traverse CORE/EMANE et Eclipse Ditto. Il ne s'agit pas d'une validation contre un réseau physique réel : les deux modèles restent des simulateurs distincts.

## 2. Harmonisation radio et SINR

Les corrections historiques rapportées portent sur la fréquence porteuse (3,5 GHz), la bande utile (18 MHz, 100 RB), la puissance (20 dBm), les gains, pertes et bruit, l'association UE–gNB et la désactivation du fading/shadowing pendant la calibration contrôlée. Ces valeurs doivent être confirmées dans les configurations et sources effectivement compilées avant publication ; les valeurs détaillées de gains, bruit, modèles de propagation et paramètres PHY ne sont pas établies par les extraits disponibles.

Comparer le SINR des données DL, et non mélanger SINR wideband, CQI et SINR des données. Côté ns-3, la trace DlDataSinr de NrUePhy a été identifiée. Les historiques exportent sinr_dl_cnt et sinr_dl_lin_sum. Sur une fenêtre [a,b], calculer la moyenne linéaire par UE : gamma = (S(b)-S(a))/(N(b)-N(a)), puis 10 log10(gamma). Ne comparer que des paires valides, avec incréments de compteurs strictement positifs et sommes linéaires valides. Calculer MAE, RMSE, P95 et couverture. Le builder existant applique cette moyenne, mais doit renforcer les contrôles de validité. L'audit final ci-dessous utilise les valeurs sinr_dl appariées aux fenêtres de décision ; il ne faut pas assimiler sans vérification ses chiffres à ceux de la moyenne linéaire du builder.

## 3. Harmonisation du throughput

Les mesures de débit offert (taille des paquets × fréquence d'émission) ne sont pas des mesures du débit effectivement reçu. Les anciennes moyennes cumulées ou fenêtres hétérogènes ne sont pas directement comparables. La correction commune consiste à exporter le compteur cumulatif d'octets RLC-SDU reçus, rlc_sdu_rx_bytes_cum, côté PT et DT, au même niveau de protocole.

Pour chaque UE et chaque simulateur, sur une fenêtre W nominale de 2 s :

    T = 8 × [B(b) − B(a)] / (t_b − t_a)  [bit/s]

Utiliser la durée effective de la fenêtre de chaque simulateur, des snapshots causalement disponibles et des identifiants UE harmonisés. Vérifier la monotonie des compteurs, les timestamps, la couverture et les flux DL actifs. Un zéro réellement mesuré est valide ; un compteur absent ou une fenêtre invalide ne doit pas être converti en zéro. L'audit a utilisé une tolérance de durée effective [1,8 ; 2,2] s et de fraîcheur 0,1 s. Le ratio agrégé DT/PT est distinct de l'erreur instantanée par UE. Le builder actuel emploie une erreur relative agrégée par fenêtre ; sa définition et ses contrôles doivent être harmonisés avant entraînement.

## 4. Protocole Stage A (hors CORE/Ditto)

| Étape | Objectif | État historique rapporté |
|---|---|---|
| A1 | Déterminisme, grilles 10/50 ms | PASS rapporté |
| A2 / CAL1 | Calibration radio et RLC, 1 gNB | PASS rapporté |
| A2 / CAL2 | Calibration radio et RLC, 2 gNB | Gate SINR en échec sur serveur dans le bilan historique |
| CAL2_FULL | Diagnostic de saturation | Non bloquant, ne pas masquer les écarts |
| A3 | Replay SC01–SC05 | PASS rapporté |
| A4 | Vérification de la synchronisation M/T | Étape prévue ; pas de rapport complet disponible ici |

Le replay exact des événements de trafic PT sert à isoler les différences entre simulateurs (horodatage et graines déterministes). Le mode live statistique/model ne doit pas être présenté comme un replay exact des paquets. Les mesures de fidélité live incluent donc aussi les écarts de réalisation du trafic et de synchronisation.

### Résultats historiques rapportés

| Test | SINR MAE (dB) | Ratio RLC DT/PT | Écart relatif |
|---|---:|---:|---:|
| CAL1 | 0,17456 | 1,00194 | +0,194 % |
| CAL2 local | 1,311 | non documenté | — |
| CAL2 serveur | 2,46283 | 1,00123 | +0,123 % |
| CAL2_FULL serveur | 3,9346 | 0,90665 | −9,335 % |

CAL2 serveur : association UE–gNB 100 % rapportée. Ne pas déclarer tous les gates Stage A réussis : le dernier résultat historique retrouvé indique un échec SINR CAL2, malgré une bonne concordance RLC. Les valeurs ci-dessus proviennent des comptes rendus historiques de travail, non des journaux Stage A originaux inspectés dans cette note. Le seuil exact du gate SINR et une éventuelle exécution corrective ultérieure restent à retrouver.

## 5. Validation live et campagne finale

Chaîne PT sender → CORE/EMANE → Ditto ingress → adapter → ns-3. Jointure par seq ; distinguer réception avant coalescence et application au DT. Profils C0/C1/C2 : capacité nominale 2 Mbit/s, délais configurés 0/20/50 ms et jitter 0/5/10 ms. Pilote SC02 C0 480 s : 8 084 messages envoyés et reçus par CORE, 8 063 appliqués ; 7 gates PASS. Les différences d'application ne constituent pas automatiquement des pertes réseau.

Campagne : 80 runs de 600 s, 10 seeds par configuration, 300 décisions/run, 21 actions (1,2,5,10,20,30,50 Hz × M,T,MT). Les deux manifestes indiquent 40 VALID chacun ; audit final 80 runs, zéro erreur d'exécution. 24 000 décisions nominales, avant filtrage des transitions. Les résultats suivants sont issus de la sortie d'audit finale communiquée le 28 décembre.

| Configuration | Position MAE m | SINR MAE dB | SINR RMSE dB | SINR P95 dB | Throughput MAE kbps | Throughput RMSE kbps | Throughput P95 kbps | Ratio DT/PT |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| SC01 C0 | 3,472 | 0,313 | 0,763 | 0,874 | 9,436 | 20,165 | 53,120 | 1,002236 |
| SC02 C0 | 14,683 | 0,995 | 2,447 | 4,313 | 5,653 | 11,447 | 29,880 | 0,999184 |
| SC03 C0 | 0 | 0,175 | 0,175 | 0,175 | 14,396 | 29,730 | 69,636 | 0,993211 |
| SC04 C0 | 15,267 | 1,022 | 2,489 | 4,630 | 7,073 | 15,063 | 36,433 | 0,985534 |
| SC05 C0 | 8,931 | 0,744 | 1,938 | 3,122 | 9,937 | 20,425 | 53,120 | 1,008283 |
| SC05 C1 | 8,941 | 0,771 | 1,994 | 3,281 | 9,951 | 20,427 | 53,136 | 1,008562 |
| SC05 C2 | 9,089 | 0,820 | 2,273 | 3,469 | 9,928 | 20,413 | 53,120 | 1,008458 |
| SC06 C0 | 8,930 | 0,872 | 2,225 | 3,986 | 11,866 | 22,431 | 56,505 | 1,002411 |

450 000 paires de position ; 138 000 paires SINR ; 137 881 paires throughput. La différence de 119 paires par rapport au SINR est une indication de couverture, pas une preuve d'identité des populations attendues. Écart agrégé maximal 1,4466 %, mais erreurs instantanées non négligeables. SC03 présente un écart SINR constant à la précision affichée ; vérifier le biais brut avant correction. SC06 est opérationnellement valide, mais la contrainte de calcul effective n'est pas encore démontrée.

| SC05 | Transport médian moyen (ms) | E2E P95 moyen (ms) |
|---|---:|---:|
| C0 | 22,312 | 36,169 |
| C1 | 42,010 | 55,883 |
| C2 | 72,000 | 85,000 |

Les écarts de transport +19,698 et +49,688 ms sont proches des délais configurés. Une analyse appariée par seed reste nécessaire pour quantifier l'incertitude.

## 6. Reproductibilité et archivage

Sources et traces à conserver : DTConnector.cc/.h/.ned, sources ns-3 effectivement compilées, configurations des six scénarios, scripts de replay et de calibration, sender/ingress/adapter, profils CORE/EMANE, scripts de collecte et validation, versions et empreintes des sources. Conserver les rapports et petits fichiers de configuration ; ne pas publier les historiques bruts, binaires, identifiants ou secrets.

Chemins serveur connus :

- ~/omnet/NDT_journal/scripts/validation/stage_a.sh
- ~/ndt_deployment/logs/stageA.log (chemin prévu par la documentation ; existence à vérifier)
- ~/ndt_deployment/core_integrated/ndt-corrections/integration/
- ~/ndt_collection_logs/ndt_final_20261215/manifest_live.csv et manifest_phase2.csv
- ~/ndt_quality_FINAL_80.log ; ~/audit_ndt_quality_v2.py
- raw/pt_state.jsonl, raw/dt_state_history.jsonl, raw/pt_traffic_events.csv, raw/sender_log.csv, raw/ingress_log.csv, raw/adapter_log.csv
- summary/pilot_gates.json et summary/run_summary.json

Commande historique Stage A (à documenter, pas à relancer automatiquement) :

    bash ~/omnet/NDT_journal/scripts/validation/stage_a.sh |& tee ~/ndt_deployment/logs/stageA.log

## 7. Conclusion et limites

La campagne live est validée opérationnellement et permet de poursuivre le prétraitement RL. La cohérence agrégée RLC et les faibles erreurs SINR sont encourageantes, sans prouver une équivalence instantanée ni une validation physique. Le dossier de calibration doit encore être complété par les journaux originaux Stage A, les paramètres radio exacts et les hashes des sources utilisées. Aucun résultat manquant n'a été inventé. Les corrections du builder RL et l'évaluation de la politique sont distinctes de la publication du générateur de données.
