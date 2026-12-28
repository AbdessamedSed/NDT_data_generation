# RouteNet-Fermi-adapted — independent project folder

Place the complete folder here:

```text
~/GNN-DigiTwin-Wireless/routenet_fermi_adapted/
├── baseline_routenet_fermi.py
├── train_routenet_fermi.py
├── evaluate_routenet_fermi.py
├── sanity_check_routenet_fermi.py
├── run_all_scenarios.sh
├── checkpoints/
├── logs/
└── results/
```

Nothing is copied into `wireless_gnn/`, and the original `train_baselines.py`
is not replaced. The scripts import the existing graph builder, dataset,
normalizer and training functions from the parent project.

The current protocol remains unchanged: random sampling, random 70/15/15
split, `seed=42`, `subsample=0.2`, current normalization, MAPE loss, Adam,
scheduler and early stopping.

## Create the folder directly on cran-server

```bash
cd ~/GNN-DigiTwin-Wireless
mkdir -p routenet_fermi_adapted/{checkpoints,logs,results}
```

Copy the six supplied files into `routenet_fermi_adapted/`.

## Sanity check

```bash
cd ~/GNN-DigiTwin-Wireless/routenet_fermi_adapted
source ../.venc/bin/activate
python sanity_check_routenet_fermi.py
```

The final message must be:

```text
SANITY CHECK PASSED
```

## Short SC01 test

```bash
cd ~/GNN-DigiTwin-Wireless/routenet_fermi_adapted
source ../.venc/bin/activate

python train_routenet_fermi.py \
  --scenario SC01 \
  --target throughput \
  --loss mape \
  --epochs 2 \
  --hidden-dim 128 \
  --iterations 8 \
  --subsample 0.2 \
  --seed 42 \
  2>&1 | tee logs/sanity_training_SC01.log
```

## Full execution in tmux

```bash
cd ~/GNN-DigiTwin-Wireless/routenet_fermi_adapted
mkdir -p checkpoints logs results
tmux new -s journal_routenet
bash run_all_scenarios.sh
```

Detach with `Ctrl-b`, then `d`.

Reconnect:

```bash
tmux attach -t journal_routenet
```

Check the last output without attaching:

```bash
tmux capture-pane -pt journal_routenet -S -40
```

The script trains SC01 through SC07 sequentially and then evaluates every
checkpoint. All files remain under this folder:

- checkpoints: `routenet_fermi_adapted/checkpoints/`
- logs: `routenet_fermi_adapted/logs/`
- metrics and predictions: `routenet_fermi_adapted/results/`

## Resume one interrupted scenario

```bash
cd ~/GNN-DigiTwin-Wireless/routenet_fermi_adapted
source ../.venc/bin/activate

python train_routenet_fermi.py \
  --scenario SC04 \
  --target throughput \
  --loss mape \
  --epochs 50 \
  --hidden-dim 128 \
  --iterations 8 \
  --subsample 0.2 \
  --seed 42 \
  --resume \
  2>&1 | tee -a logs/routenet_fermi_SC04.log
```
