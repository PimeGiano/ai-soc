#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/env.sh"
cd "$AI_SOC_ROOT"
export OPENBLAS_NUM_THREADS=2 OMP_NUM_THREADS=2
python3 scripts/fetch_models.py
bash scripts/build_firmware.sh
bash scripts/build_soc.sh
destination="${1:-results/pipeline/$(date +%Y%m%d-%H%M%S)}"
pids=()
for model in yolov3-tiny yolov4-tiny; do
	for delay in 0 3; do
		label=zero
		[[ $delay == 3 ]] && label=wait
		python3 scripts/detect_frames.py --model "$model" --frames 4 --mode both \
			--delay "$delay" --cpu-delay "$delay" --verify-heads --prepared --benchmark-inputs \
			--out "$destination/$model-$label" &
		pids+=("$!")
	done
done
status=0
for pid in "${pids[@]}"; do wait "$pid" || status=1; done
(( status == 0 ))
python3 scripts/analyze_pipeline.py "$destination"
