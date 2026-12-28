#!/bin/bash
# E3 on a pod: two-turn GRPO (ask only when it matters), one seed. No terminal needed:
#     bash training/pod_multiturn_run.sh SEED WORKERS SECRET [smoke]   (from the repo root; set the pod's deadline timer first)
# Progress and the result archive are served at https://<pod>-8000.proxy.runpod.net/SECRET/{status.txt,train.log,result.tgz}
# No score_models.py step: it has no question-sensitive planner or cost ask policy. The evaluation after training
# (in train.log and summary.json) already covers every labelled under-specified task of the 14 held-out models.
# Optional env vars: ASK_COST (e.g. 0.2), SFT_ASK_EPOCHS (e.g. 3: B1's pool_ask SFT first; smoke cuts it to 20 rows),
# EXTRA_TWINS (space-separated twin files, e.g. training/results/readings_twins_s101.jsonl).
SEED=$1; W=$2; SECRET=$3; MODE=${4:-full}
cd "$(dirname "$0")/.." || exit 1
P=/root/pub/$SECRET; mkdir -p "$P"; touch /root/train.log
for f in status.txt train.log result.tgz; do ln -sf /root/$f "$P/$f"; done
echo "SETUP_START $(date -u +%T)" > /root/status.txt
(nohup python3 -m http.server 8000 --directory /root/pub > /root/http.log 2>&1 &)
pip install -q uv && uv venv .venv-train --python 3.12 && source .venv-train/bin/activate \
  && uv pip install vllm --torch-backend=auto \
  && uv pip install unsloth trl datasets -r requirements.txt --torch-backend=auto \
  && uv pip install vllm-bnb-plugin --torch-backend=auto && uv pip install 'highspy==1.15.1' \
  || { echo "SETUP_FAILED $(date -u +%T)" >> /root/status.txt; exit 1; }
echo "SETUP_DONE $(date -u +%T)" >> /root/status.txt
OUT=results/training/e3_seed$SEED
EXTRA=()
if [ "$MODE" = smoke ]; then OUT=${OUT}_smoke; EXTRA=(--smoke); fi
[ -n "$ASK_COST" ] && EXTRA+=(--ask-cost "$ASK_COST")
[ -n "$SFT_ASK_EPOCHS" ] && EXTRA+=(--sft-ask-epochs "$SFT_ASK_EPOCHS")
# shellcheck disable=SC2206  # word splitting intended: EXTRA_TWINS is a space-separated list of paths
[ -n "$EXTRA_TWINS" ] && EXTRA+=(--extra-twins $EXTRA_TWINS)
python training/grpo_multiturn.py --max-steps 160 --eval-every 20 --workers "$W" --seed "$SEED" --out "$OUT" \
    "${EXTRA[@]}" > /root/train.log 2>&1
echo "TRAIN_EXIT $? $(date -u +%T)" >> /root/status.txt
KEEP=(); for f in "$OUT/summary.json" "$OUT/eval_task_ids.json" "$OUT/log_history.json" "$OUT/answers.jsonl" "$OUT/rollouts.jsonl" "$OUT/lora" "$OUT/lora_sft"; do [ -e "$f" ] && KEEP+=("$f"); done
tar czf /root/result.tgz "${KEEP[@]}" -C /root train.log
echo "TAR_DONE $(sha256sum /root/result.tgz | cut -c1-64) $(stat -c %s /root/result.tgz) $(date -u +%T)" >> /root/status.txt
