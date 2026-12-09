#!/bin/bash
# The inference-only fixes of B2 on the training stack: the training base and the kept adapters on the 2,078
# held-out template tasks, with two retries on the validator's errors and all twelve examples in the prompt.
#     bash training/pod_score_fixes.sh SECRET WORKERS GROUP [smoke]       (GROUP: a or b; from the repo root)
#   a: training base with retries only, then training base, GRPO run 5 (3 seeds), SFT + asking (3 seeds) with both
#   b: SFT (3 seeds) and SFT -> GRPO (3 seeds) with both
# The "examples only" result needs no run: it is the "both" run with every retried episode scored invalid.
# The Mac uploads each adapter as NAME.tgz, then SHA256SUMS last, with PUT https://<pod>-8000.proxy.runpod.net/SECRET/FILE;
# progress and results: GET .../SECRET/{status.txt,score.log,LABEL.tgz}. Each model's folder is published as LABEL.tgz
# (with a `PART LABEL SHA256 BYTES` status line) as soon as it is scored, so a pod lost mid-run keeps what it finished.
# `smoke`: 2 tasks per file.
SECRET=$1; W=$2; GROUP=$3; SMOKE=$4
cd "$(dirname "$0")/.." || exit 1
P=/root/pub/$SECRET; mkdir -p "$P" /root/adapters; touch /root/score.log
for f in status.txt score.log result.tgz; do ln -sf /root/$f "$P/$f"; done
echo "SETUP_START $(date -u +%T)" > /root/status.txt
(nohup python3 training/pod_file_server.py "$SECRET" /root/pub /root/up > /root/http.log 2>&1 &)
pip install -q uv && uv venv .venv-train --python 3.12 && source .venv-train/bin/activate \
  && uv pip install vllm --torch-backend=auto \
  && uv pip install unsloth trl datasets -r requirements.txt --torch-backend=auto \
  && uv pip install vllm-bnb-plugin --torch-backend=auto && uv pip install 'highspy==1.15.1' \
  || { echo "SETUP_FAILED $(date -u +%T)" >> /root/status.txt; exit 1; }
echo "SETUP_DONE $(date -u +%T)" >> /root/status.txt
publish_scored() {    # every label with a SCORED line in score.log, once: tar to a temp name, then move into the served folder
    grep '^SCORED ' /root/score.log | grep -o '"label": "[^"]*"' | cut -d'"' -f4 | while read -r label; do
        [ -f "$P/$label.tgz" ] && continue
        tar czf "/root/$label.tgz.part" -C /root/out "$label" && mv "/root/$label.tgz.part" "$P/$label.tgz" \
          && echo "PART $label $(sha256sum "$P/$label.tgz" | cut -c1-64) $(wc -c < "$P/$label.tgz" | tr -d ' ') $(date -u +%T)" \
             >> /root/status.txt
    done
}
(while true; do publish_scored; sleep 30; done) & PUBLISHER=$!
case $GROUP in
  a) PAIRS="trained-run5-seed1:run5_seed1 trained-run5-seed2:run5_seed2 trained-run5-seed3:run5_seed3
            sft-pool-ask-seed1:sft_ask_seed1 sft-pool-ask-seed2:sft_ask_seed2 sft-pool-ask-seed3:sft_ask_seed3" ;;
  b) PAIRS="sft-pool-seed1:sft_pool_seed1 sft-pool-seed2:sft_pool_seed2 sft-pool-seed3:sft_pool_seed3
            sft-grpo-seed1:sft_grpo_seed1 sft-grpo-seed2:sft_grpo_seed2 sft-grpo-seed3:sft_grpo_seed3" ;;
  *) echo "BAD_GROUP $GROUP" >> /root/status.txt; exit 1 ;;
esac
LIMIT=""; [ "$SMOKE" = "smoke" ] && LIMIT="--limit 2"
COMMON="--held-out --workers $W --out /root/out $LIMIT"
if [ "$GROUP" = a ]; then     # needs no adapter: runs while the adapters upload
    python training/score_models.py $COMMON --retry-invalid 2 >> /root/score.log 2>&1
    echo "SCORE_BASE_R2_EXIT $? $(date -u +%T)" >> /root/status.txt
fi
until [ -f /root/up/SHA256SUMS ]; do sleep 10; done
(cd /root/up && sha256sum -c --quiet SHA256SUMS) >> /root/status.txt 2>&1 \
  || { echo "UPLOAD_BAD $(date -u +%T)" >> /root/status.txt; exit 1; }
ADAPTERS=()
for pair in $PAIRS; do
    label=${pair%%:*}; name=${pair##*:}
    tar xzf "/root/up/$name.tgz" -C /root/adapters && ADAPTERS+=("$label=/root/adapters/$name")
done
echo "UPLOAD_OK ${#ADAPTERS[@]} adapters $(date -u +%T)" >> /root/status.txt
BASE=""; [ "$GROUP" = b ] && BASE="--no-base"
python training/score_models.py $COMMON $BASE --prompt-examples all --retry-invalid 2 --adapters "${ADAPTERS[@]}" \
    >> /root/score.log 2>&1
echo "SCORE_EXIT $? $(date -u +%T)" >> /root/status.txt
kill $PUBLISHER; publish_scored
echo "ALL_PUBLISHED $(date -u +%T)" >> /root/status.txt
