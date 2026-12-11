#include "driver.h"

#define MMIO(o) (*(volatile uint32_t *)(DET_BASE + (o)))

void text(const char *s)
{
	while (*s)
		*(volatile uint32_t *)0x20000000u = (uint8_t)*s++;
}

void num(uint32_t x)
{
	char b[11];
	unsigned n = 0;

	do {
		b[n++] = (char)('0' + x % 10);
		x /= 10;
	} while (x);

	while (n) {
		char c[2] = {b[--n], 0};
		text(c);
	}
}

void die(const char *s)
{
	text("FAIL ");
	text(s);
	text("\n");
	*(volatile uint32_t *)0x20000004u = 2;

	for (;;) {
	}
}

enum { CONV_EVENT = 1u << 3, POOL_EVENT = 1u << 4, COPY_EVENT = 1u << 5 };
#define COPY ((volatile uint32_t *)COPY_BASE)

static int poll_completion;

void det_set_polling(int enabled)
{
	poll_completion = enabled;
}

static void irq_timer(uint32_t count)
{
	__asm__ volatile(".insn r 0x0b, 0, 5, x0, %0, x0" :: "r"(count) : "memory");
}

uint32_t det_wait_event(void)
{
	uint32_t pending;
	irq_timer(2000000000u);
	__asm__ volatile(".insn r 0x0b, 0, 4, %0, x0, x0" : "=r"(pending) :: "memory");
	irq_timer(0);
	if (pending & 1u)
		die("device timeout");
	return pending >> 3;
}

uint32_t det_events(void)
{
	return COPY[4];
}

void det_complete(unsigned device)
{
	volatile uint32_t *status = device == DEV_CONV ? &MMIO(DET_REG_STATUS) :
		device == DEV_POOL ? (volatile uint32_t *)(POOL_BASE + POOL_REG_STATUS) :
		&COPY[COPY_REG_STATUS / 4];
	uint32_t s = *status;
	*status = s & 14u;
	det_fence();
	if ((s & 15) != 2)
		die("asynchronous device completion");
}

static uint32_t wait_job(volatile uint32_t *status, uint32_t event)
{
	uint32_t s;
	if (poll_completion) {
		uint32_t start = ticks();
		do {
			s = *status;
			if (ticks() - start > 2000000000u)
				die("poll timeout");
		} while (s & 1);
	} else {
		// PicoRV32 keeps vectoring masked. A level IRQ wakes waitirq even
		// when the device finished before the CPU reached this instruction.
		uint32_t pending = det_wait_event();
		if (!((pending << 3) & event))
			die("completion timeout or unexpected IRQ");
		s = *status;
		if (s & 1)
			die("completion while busy");
	}
	*status = s & 14u;
	det_fence();
	return s;
}

void det_copy_start(uint32_t addr, uint32_t size, int to_accel)
{
	COPY[COPY_REG_ADDR / 4] = addr;
	COPY[COPY_REG_LENGTH / 4] = size;
	det_fence();
	COPY[COPY_REG_START / 4] = to_accel != 0;
}

int det_copy(uint32_t addr, uint32_t size, int to_accel)
{
	det_copy_start(addr, size, to_accel);
	uint32_t s = wait_job(&COPY[COPY_REG_STATUS / 4], COPY_EVENT);
	return (s & 6) == 2 ? 0 : -1;
}

void det_conv_start(uint32_t desc)
{
	MMIO(DET_REG_DESC_ADDR) = desc;
	det_fence();
	MMIO(DET_REG_CTRL) = 1;
}

int det_conv(uint32_t desc)
{
	det_conv_start(desc);
	uint32_t s = wait_job(&MMIO(DET_REG_STATUS), CONV_EVENT);
	return (s & 2) && !(s & 12) ? 0 : -(int)(MMIO(DET_REG_ERROR_CODE) + 10);
}

int det_pool_start(uint32_t src, uint32_t dst, uint32_t h, uint32_t w, uint32_t c,
	uint32_t stride, uint32_t pitch, uint32_t multiplier, uint32_t shift)
{
	volatile uint32_t *p = (volatile uint32_t *)POOL_BASE;
	if (pitch) {
		if (!(p[POOL_REG_CAPABILITIES / 4] & 1u))
			return -2;
		p[POOL_REG_DST_PITCH / 4] = pitch;
		p[POOL_REG_Q_MULT / 4] = multiplier;
		p[POOL_REG_Q_SHIFT / 4] = shift;
	}
	p[POOL_REG_SRC / 4] = src;
	p[POOL_REG_DST / 4] = dst;
	p[POOL_REG_H / 4] = h;
	p[POOL_REG_W / 4] = w;
	p[POOL_REG_C / 4] = c;
	p[POOL_REG_STRIDE / 4] = stride;
	det_fence();
	p[POOL_REG_START / 4] = pitch ? 2 : 1;
	return 0;
}

static int pool_run(uint32_t src, uint32_t dst, uint32_t h, uint32_t w, uint32_t c,
	uint32_t stride, uint32_t pitch, uint32_t multiplier, uint32_t shift)
{
	if (det_pool_start(src, dst, h, w, c, stride, pitch, multiplier, shift))
		return -2;
	volatile uint32_t *p = (volatile uint32_t *)POOL_BASE;
	uint32_t status = wait_job(&p[POOL_REG_STATUS / 4], POOL_EVENT);
	return (status & 2) && !(status & 4) ? 0 : -1;
}

int det_pool(uint32_t src, uint32_t dst, uint32_t h, uint32_t w, uint32_t c, uint32_t stride)
{
	return pool_run(src, dst, h, w, c, stride, 0, 0, 0);
}

int det_pool_strided(uint32_t src, uint32_t dst, uint32_t h, uint32_t w, uint32_t c,
	uint32_t stride, uint32_t pitch, uint32_t multiplier, uint32_t shift)
{
	return pool_run(src, dst, h, w, c, stride, pitch, multiplier, shift);
}

int8_t det_requant(int32_t x, uint32_t m, uint32_t s)
{
	int64_t p = (int64_t)x * m;
	uint64_t a = p < 0 ? (uint64_t)(-p) : (uint64_t)p;

	if (s)
		a = (a + ((uint64_t)1 << (s - 1))) >> s;

	int32_t v = a > 127 ? 127 : (int32_t)a;

	return (int8_t)(p < 0 ? -v : v);
}

uint32_t det_hash(const int8_t *p, uint32_t n)
{
	uint32_t h = 2166136261u;

	while (n--)
		h = (h ^ (uint8_t)*p++) * 16777619u;

	return h;
}

void det_cpu_conv(const uint32_t *d)
{
	const int8_t *x = (const int8_t *)d[D_SRC], *w = (const int8_t *)d[D_WEIGHT];
	int8_t *y = (int8_t *)d[D_DST];
	const int32_t *q = (const int32_t *)d[D_QPARAM];

	for (uint32_t oy = 0; oy < d[D_HOUT]; oy++)
		for (uint32_t ox = 0; ox < d[D_WOUT]; ox++)
			for (uint32_t oc = 0; oc < d[D_COUT]; oc++) {
				int32_t a = 0;

				for (uint32_t ky = 0; ky < d[D_KH]; ky++)
					for (uint32_t kx = 0; kx < d[D_KW]; kx++) {
						int32_t iy = (int32_t)(oy * d[D_SH] + ky) - (int32_t)d[D_PT],
								ix = (int32_t)(ox * d[D_SW] + kx) - (int32_t)d[D_PL];

						if (iy < 0 || ix < 0 || iy >= (int32_t)d[D_H] || ix >= (int32_t)d[D_W])
							continue;

						for (uint32_t c = 0; c < d[D_CIN]; c++)
							a += (int32_t)x[((uint32_t)iy * d[D_W] + (uint32_t)ix) * d[D_CIN] + c] *
								(int32_t)w[((oc * d[D_KH] + ky) * d[D_KW] + kx) * d[D_CIN] + c];
					}

				int64_t z = (int64_t)a + q[oc * 5];

				if (z > 2147483647LL || z < -2147483648LL)
					die("bias overflow");
				unsigned j = z < 0 ? 3 : 1;
				y[(oy * d[D_WOUT] + ox) * d[D_COUT] + oc] =
					det_requant((int32_t)z, (uint32_t)q[oc * 5 + j], (uint32_t)q[oc * 5 + j + 1]);
			}
}

void *memset(void *d, int c, size_t n)
{
	uint8_t *p = d;

	while (n--)
		*p++ = (uint8_t)c;

	return d;
}

typedef uint32_t copy_word __attribute__((__may_alias__));

void *memcpy(void *d, const void *s, size_t n)
{
	uint8_t *p = d;
	const uint8_t *q = s;
	while (n && (((uintptr_t)p | (uintptr_t)q) & 3u)) {
		*p++ = *q++;
		n--;
	}
	while (n >= 4) {
		*(copy_word *)p = *(const copy_word *)q;
		p += 4;
		q += 4;
		n -= 4;
	}
	while (n--)
		*p++ = *q++;
	return d;
}
