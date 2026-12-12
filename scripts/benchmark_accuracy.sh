#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/env.sh"
cd "$AI_SOC_ROOT"
out="${1:-results/ablation/accuracy}"
export OPENBLAS_NUM_THREADS=2 OMP_NUM_THREADS=2
backend=results/ablation/accuracy/backend
if [[ ${FP416_SIMD:-0} == 1 ]]; then
	mkdir -p build/ablation/host
	gcc -O3 -march=native -ffp-contract=off -shared -fPIC \
		-o build/ablation/host/matmul.so "$backend/matmul.c"
fi
pids=()
for model in yolov3-tiny yolov4-tiny; do
	for variant in fp416 fp416-stretch int160 demo160 deploy160; do
		dir="$out/$model-$variant"
		mkdir -p "$dir"
		if [[ $variant == fp416* && ${FP416_SIMD:-0} == 1 ]]; then
			opts=()
			if [[ $variant == fp416-stretch ]]; then opts=(--stretch); fi
			python3 "$backend/fast_reference.py" --model "$model" --destination "$dir" "${opts[@]}" > "$dir/run.log" 2>&1 &
			pids+=("$!")
			continue
		fi
		opts=()
		case "$variant" in
			fp416) opts=(--size 416 --float-only) ;;
			fp416-stretch) opts=(--size 416 --float-only --stretch) ;;
			demo160) opts=(--demo-calibration) ;;
			deploy160) opts=(--demo-calibration --deployment-input) ;;
		esac
		python3 scripts/evaluate.py --model "$model" --destination "$dir" "${opts[@]}" > "$dir/run.log" 2>&1 &
		pids+=("$!")
	done
done
status=0
for pid in "${pids[@]}"; do wait "$pid" || status=1; done
exit "$status"
