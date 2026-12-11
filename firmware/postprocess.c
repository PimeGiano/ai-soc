#include "driver.h"

typedef struct {
	float x0, y0, x1, y1, score;
	uint32_t label;
} Box;

static Box candidates[512];

static float fp(uint32_t x)
{
	union {
		uint32_t u;
		float f;
	} v;

	v.u = x;
	return v.f;
}

static float ex(float x)
{
	if (x > 16)
		x = 16;

	if (x < -16)
		x = -16;
	int n = (int)(x * 1.44269504089f + (x >= 0 ? .5f : -.5f));
	float r = x - (float)n * .69314718056f, p = 1, term = 1;

	for (int k = 1; k <= 8; k++) {
		term *= r / (float)k;
		p += term;
	}

	union {
		uint32_t u;
		float f;
	} v;

	v.u = (uint32_t)(n + 127) << 23;
	return p * v.f;
}

static float sigmoid(float x)
{
	return 1.f / (1.f + ex(-x));
}

static float activation(uint32_t cache[256], int8_t sample, float scale, int exponential)
{
	union {
		uint32_t bits;
		float value;
	} entry;
	unsigned index = (uint8_t)sample;
	entry.bits = cache[index];
	// Both functions return strictly positive values for finite scaled logits.
	if (!entry.bits) {
		float x = sample * scale;
		entry.value = exponential ? ex(x) : sigmoid(x);
		cache[index] = entry.bits;
	}
	return entry.value;
}

static float fmax2(float a, float b)
{
	return a > b ? a : b;
}

static float fmin2(float a, float b)
{
	return a < b ? a : b;
}

void det_postprocess_work(const uint32_t *h, void (*yield)(void))
{
	uint32_t nh = h[4], count = 0;
	const uint32_t *heads = (const uint32_t *)h[5];

	for (uint32_t j = 0; j < nh; j++) {
		const uint32_t *d = heads + j * 16;
		const int8_t *x = (const int8_t *)d[0];
		uint32_t hh = d[1], ww = d[2], cc = d[3], classes = d[12], size = d[13];
		float scale = fp(d[4]), sxy = fp(d[5]);

		if (classes + 5 != cc / 3)
			die("head format");

		uint32_t sigmoid_cache[256], exp_cache[256];
		for (unsigned i = 0; i < 256; i++) {
			sigmoid_cache[i] = 0;
			exp_cache[i] = 0;
		}
		for (uint32_t y = 0; y < hh; y++)
			for (uint32_t z = 0; z < ww; z++)
				for (uint32_t a = 0; a < 3; a++) {
					if (yield && a == 0 && !(z & 1)) yield();
					const int8_t *v = x + (y * ww + z) * cc + a * (classes + 5);
					float objectness = activation(sigmoid_cache, v[4], scale, 0);
					if (objectness < .25f)
						continue;
					uint32_t label = 0;
					int8_t best = v[5];

					for (uint32_t c = 1; c < classes; c++)
						if (v[5 + c] > best) {
							best = v[5 + c];
							label = c;
						}
					float score = objectness * activation(sigmoid_cache, best, scale, 0);

					if (score < .25f)
						continue;

					if (count == 512)
						die("candidate overflow");
					float cx =
						(activation(sigmoid_cache, v[0], scale, 0) * sxy -
						 (sxy - 1.f) * .5f + (float)z) / (float)ww;
					float cy =
						(activation(sigmoid_cache, v[1], scale, 0) * sxy -
						 (sxy - 1.f) * .5f + (float)y) / (float)hh;
					float bw = activation(exp_cache, v[2], scale, 1) *
						(float)d[6 + a * 2] / (float)size;
					float bh = activation(exp_cache, v[3], scale, 1) *
						(float)d[7 + a * 2] / (float)size;
					candidates[count++] = (Box){
						cx - bw * .5f, cy - bh * .5f, cx + bw * .5f, cy + bh * .5f, score, label};
				}
	}

	// Stable insertion sort: equal scores preserve initial source order.
	for (uint32_t i = 1; i < count; i++) {
		if (yield) yield();
		Box v = candidates[i];
		uint32_t k = i;

		while (k && candidates[k - 1].score < v.score) {
			candidates[k] = candidates[k - 1];
			k--;
		}

		candidates[k] = v;
	}

	uint32_t *out = (uint32_t *)h[6];
	Box *boxes = (Box *)(out + 1);
	uint32_t kept = 0;

	for (uint32_t i = 0; i < count && kept < 100; i++) {
		if (yield) yield();
		Box b = candidates[i];
		int accept = 1;

		for (uint32_t k = 0; k < kept; k++) {
			Box a = boxes[k];

			if (a.label != b.label)
				continue;
			float inter = fmax2(0, fmin2(a.x1, b.x1) - fmax2(a.x0, b.x0)) *
				fmax2(0, fmin2(a.y1, b.y1) - fmax2(a.y0, b.y0));
			float un = (a.x1 - a.x0) * (a.y1 - a.y0) + (b.x1 - b.x0) * (b.y1 - b.y0) - inter;

			if (un > 0 && inter / un > .45f) {
				accept = 0;
				break;
			}
		}

		if (accept)
			boxes[kept++] = b;
	}

	*out = kept;
}

void det_postprocess(const uint32_t *h)
{
	det_postprocess_work(h, 0);
}
