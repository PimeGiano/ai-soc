"""Capacity, bank-conflict and fused-prefetch tests beyond the fixed benchmark."""

from pathlib import Path
import runpy
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
namespace = runpy.run_path(str(ROOT / "scripts/gen_vectors.py"))
case = namespace["case"]
g = case.__globals__
g["OUT"] = ROOT / "build/stress"
g["OUT"].mkdir(exist_ok=True)
g["image"] = namespace["Image"]()
g["jobs"] = []
rng = np.random.default_rng(20261108)


def add(x, co, k, stride, tile, fusion=None, pool_output=False, error=0):
	weights = rng.integers(-128, 128, (co, k, k, x.shape[2]), dtype=np.int16).astype(np.int8)
	q = np.tile(np.array([0, 1, 12, 1, 12]), (co, 1))

	def set_tile(d):
		d[18:22] = tile

	case(
		x, weights, q, stride, (k // 2,) * 4, fusion,
		change=set_tile, pool_output=pool_output, expected_error=error,
	)


for shape, co, k, stride, tile in [
	((16, 16, 33), 19, 3, 1, [16, 16, 16, 4]),
	((16, 16, 17), 4, 1, 1, [16, 16, 16, 4]),
	((17, 17, 33), 17, 3, 2, [8, 8, 16, 16]),
	((31, 31, 17), 5, 3, 2, [13, 8, 16, 4]),
]:
	x = rng.integers(-128, 128, shape, dtype=np.int16).astype(np.int8)
	add(x, co, k, stride, tile)
for order in [0, 1]:
	lo = rng.integers(-128, 128, (7, 5, 17), dtype=np.int16).astype(np.int8)
	hi = rng.integers(-128, 128, (14, 10, 19), dtype=np.int16).astype(np.int8)
	x = namespace["materialize"](lo, hi, 3, 2, 5, 3, order)
	add(x, 17, 3, 1, [8, 5, 16, 16], (lo, hi, 3, 2, 5, 3, order))

# This legal stride-2 tile uses 8184 bytes of the 8192-byte X slot.
x = rng.integers(-128, 128, (31, 29, 17), dtype=np.int16).astype(np.int8)
add(x, 5, 3, 2, [16, 15, 8, 4])
# Paired partial sums, short second tiles, and right/bottom pool padding.
for width in (15, 17):
	x = rng.integers(-127, 128, (9, width, 19), dtype=np.int8)
	add(x, 19, 3, 1, [8, 8, 16, 16], pool_output=True)
add(x, 19, 3, 1, [7, 8, 16, 16], pool_output=True, error=2)

# Both virtual input fusion and pooled output in one descriptor.
lo = rng.integers(-127, 128, (5, 7, 17), dtype=np.int8)
hi = rng.integers(-127, 128, (10, 14, 19), dtype=np.int8)
fusion = (lo, hi, 3, 2, 5, 3, 1)
add(namespace["materialize"](*fusion), 17, 3, 1, [8, 8, 16, 16], fusion, pool_output=True)

# A final-block bias overflow can happen while the partner's X DMA is pending.
def overflowing_bias(d):
	d[18:22] = [8, 8, 4, 4]
	q = np.tile(np.array([2**31 - 1, 1, 0, 1, 0], dtype="<i4"), (5, 1))
	if d[22] == 1:
		q[:, 3] = 0
	elif d[22] == 2:
		q[:, 4] = 9
	d[3] = g["image"].put(q.tobytes())


case(
	np.ones((7, 15, 1), dtype=np.int8), np.ones((5, 1, 1, 1), dtype=np.int8),
	np.tile(np.array([0, 1, 0, 1, 0]), (5, 1)), 1, (0, 0, 0, 0),
	change=overflowing_bias, expected_error=5,
)
g["image"].write(g["OUT"] / "vectors.mem")
(g["OUT"] / "jobs.txt").write_text(
	"".join(f"{a} {b} {c} {path} {err}\n" for a, b, c, path, err in g["jobs"])
)
print("Generated", len(g["jobs"]), "capacity, scheduling and output-fusion stress cases")
