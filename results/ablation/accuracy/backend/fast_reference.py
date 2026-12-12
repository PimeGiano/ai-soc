import ctypes
import sys
from pathlib import Path
import numpy as np

root = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(root / "scripts"))
import model

lib = ctypes.CDLL(str(root / "build/ablation/host/matmul.so"))
lib.mm.argtypes = [ctypes.c_void_p] * 3 + [ctypes.c_int] * 3
packed = {}


def conv(x, w, b, stride, pad):
	co, k, _, ci = w.shape
	h, ww, _ = x.shape
	ho = (h + 2 * pad - k) // stride + 1
	wo = (ww + 2 * pad - k) // stride + 1
	xp = np.pad(x, ((pad, pad), (pad, pad), (0, 0)))
	y = np.broadcast_to(b, (ho, wo, co)).copy()
	part = np.empty_like(y)
	key = id(w)
	if key not in packed:
		packed[key] = [
			np.ascontiguousarray(w[:, ky, kx, :].T) for ky in range(k) for kx in range(k)
		]
	for ky in range(k):
		for kx in range(k):
			a = np.ascontiguousarray(
				xp[ky : ky + ho * stride : stride, kx : kx + wo * stride : stride]
			)
			q = packed[key][ky * k + kx]
			lib.mm(a.ctypes.data, q.ctypes.data, part.ctypes.data, ho * wo, ci, co)
			y += part
	return y


if __name__ == "__main__":
	import argparse
	import evaluate

	parser = argparse.ArgumentParser(
		description="FP416 host evaluator with a SIMD FP32 dot product"
	)
	parser.add_argument("--model", choices=("yolov3-tiny", "yolov4-tiny"), required=True)
	parser.add_argument("--destination", type=Path, required=True)
	parser.add_argument("--stretch", action="store_true")
	args = parser.parse_args()
	model.float_conv = conv
	evaluate.run(args.model, size=416, destination=args.destination, float_only=True, stretch=args.stretch)
