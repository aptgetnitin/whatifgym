#!/bin/bash
# B1 (supervised baseline) for one seed on a pod, then full-set scoring of its adapters. No terminal needed:
#     bash training/pod_b1_run.sh SEED WORKERS SECRET [smoke]     (from the repo root; set the pod's deadline timer first)
# Runs, with the run 5 split and pool (14 held-out base models, 176 pass-rate-filtered tasks):
#   1. SFT on the 176 pool tasks' gold scenarios (3 epochs), scored (eval_after_sft), then GRPO 160 steps from there;
#   2. SFT on all 669 candidates before the pass-rate filter (2 epochs), no GRPO;
#   3. full-set scoring of the three adapters (SFT pool, SFT pool + GRPO, SFT candidates).
# CAND=no in the environment skips step 2 (to run the candidates variant on one seed only).
# SFT_DATA=pool_ask uses the pool plus asking demonstrations in step 1; GRPO_STEPS=0 stops step 1 after SFT.
# SFT_DATA=two_skill adds the plan-view rows, and scores base and adapter on the state-swap pairs (score_swap.py).
# `smoke` as the 4th argument: 3 GRPO steps, 20 rows, 1 epoch each, 20 evaluation tasks, scoring on 3 tasks per file.
# Progress and the result archive are served at https://<pod>-8000.proxy.runpod.net/SECRET/{status.txt,*.log,result.tgz}
SEED=$1; W=$2; SECRET=$3; SMOKE=$4
cd "$(dirname "$0")/.." || exit 1
P=/root/pub/$SECRET; mkdir -p "$P"; touch /root/train.log /root/train_cand.log /root/score.log /root/swap.log
for f in status.txt train.log train_cand.log score.log swap.log result.tgz; do ln -sf /root/$f "$P/$f"; done
echo "SETUP_START $(date -u +%T)" > /root/status.txt
(nohup python3 -m http.server 8000 --directory /root/pub > /root/http.log 2>&1 &)
pip install -q uv && uv venv .venv-train --python 3.12 && source .venv-train/bin/activate \
  && uv pip install vllm --torch-backend=auto \
  && uv pip install unsloth trl datasets -r requirements.txt --torch-backend=auto \
  && uv pip install vllm-bnb-plugin --torch-backend=auto && uv pip install 'highspy==1.15.1' \
  || { echo "SETUP_FAILED $(date -u +%T)" >> /root/status.txt; exit 1; }
echo "SETUP_DONE $(date -u +%T)" >> /root/status.txt
H="power_generation_hydro manpower_planning mining assignment_with_constraints covid19_facility_location
   economic_planning fantasy_basketball optimize_power_schedule railway_dispatching airline_planning drone_network
   jobshop_ft06 single_machine_scheduling technician_routing_scheduling"
COMMON="--holdout-models $H --pass-rates training/results/run5_pass_rates.json --workers $W --seed $SEED"
if [ "$SMOKE" = "smoke" ]; then
    STEPS=3; EP_POOL=1; EP_CAND=1; EXTRA="--tasks-limit 20 --eval-tasks 20"; EVERY=0; LIMIT="--limit 3"
else
    STEPS=160; EP_POOL=3; EP_CAND=2; EXTRA="--eval-tasks 400"; EVERY=20; LIMIT=""
fi
SFT_DATA=${SFT_DATA:-pool}; STEPS=${GRPO_STEPS:-$STEPS}
OUT=results/training/b1_${SFT_DATA}_seed$SEED
python training/grpo_pilot.py $COMMON $EXTRA --sft-epochs $EP_POOL --sft-data $SFT_DATA --max-steps $STEPS \
    --eval-every $EVERY --out "$OUT" > /root/train.log 2>&1
echo "TRAIN_EXIT $? $(date -u +%T)" >> /root/status.txt
OUTC=results/training/b1cand_seed$SEED
if [ "$CAND" != "no" ]; then
    python training/grpo_pilot.py $COMMON $EXTRA --sft-epochs $EP_CAND --sft-data candidates --max-steps 0 \
        --out "$OUTC" > /root/train_cand.log 2>&1
    echo "TRAIN_CAND_EXIT $? $(date -u +%T)" >> /root/status.txt
fi
ADAPTERS=()
TAG=$(echo "$SFT_DATA" | tr '_' '-')
[ -d "$OUT/lora_sft" ] && ADAPTERS+=("sft-$TAG-seed$SEED=$OUT/lora_sft")
[ "$STEPS" != "0" ] && [ -d "$OUT/lora" ] && ADAPTERS+=("sft-$TAG-grpo-seed$SEED=$OUT/lora")
[ -d "$OUTC/lora" ] && ADAPTERS+=("sft-cand-seed$SEED=$OUTC/lora")
if [ ${#ADAPTERS[@]} -gt 0 ]; then
    python training/score_models.py --no-base --adapters "${ADAPTERS[@]}" $LIMIT --workers "$W" --out /root/out \
        > /root/score.log 2>&1
    echo "SCORE_EXIT $? $(date -u +%T)" >> /root/status.txt
fi
if [ "$SFT_DATA" = "two_skill" ] && [ -d "$OUT/lora_sft" ]; then
    python training/score_swap.py --adapters "sft-$TAG-seed$SEED=$OUT/lora_sft" $LIMIT --workers "$W" --out /root/out/swap \
        > /root/swap.log 2>&1
    echo "SWAP_EXIT $? $(date -u +%T)" >> /root/status.txt
fi
KEEP=()
for d in "$OUT" "$OUTC"; do
    for f in summary.json eval_task_ids.json log_history.json answers.jsonl rollouts.jsonl lora lora_sft; do [ -e "$d/$f" ] && KEEP+=("$d/$f"); done
done
mkdir -p /root/out
tar czf /root/result.tgz "${KEEP[@]}" -C /root out
echo "TAR_DONE $(sha256sum /root/result.tgz | cut -c1-64) $(stat -c %s /root/result.tgz) $(date -u +%T)" >> /root/status.txt
