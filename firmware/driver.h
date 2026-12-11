#ifndef DET_DRIVER_H
#define DET_DRIVER_H
#include <stdint.h>
#include <stddef.h>
#include "spec.h"

static inline void det_fence(void)
{
	__asm__ volatile("fence iorw,iorw" ::: "memory");
}

static inline uint32_t ticks(void)
{
	uint32_t x;
	__asm__ volatile("rdcycle %0" : "=r"(x));
	return x;
}

void *memcpy(void *dst, const void *src, size_t n);
void text(const char *s);
void num(uint32_t x);
void die(const char *s);
enum { DEV_CONV, DEV_POOL, DEV_COPY };
uint32_t det_events(void);
uint32_t det_wait_event(void);
void det_complete(unsigned device);
void det_conv_start(uint32_t desc);
void det_copy_start(uint32_t addr, uint32_t size, int to_accel);
int det_pool_start(uint32_t src, uint32_t dst, uint32_t h, uint32_t w, uint32_t c,
	uint32_t stride, uint32_t pitch, uint32_t multiplier, uint32_t shift);
void det_postprocess_work(const uint32_t *h, void (*yield)(void));
void det_set_polling(int enabled);
int det_copy(uint32_t addr, uint32_t size, int to_accel);
int det_conv(uint32_t desc);
int det_pool(uint32_t src, uint32_t dst, uint32_t h, uint32_t w, uint32_t c, uint32_t stride);
int det_pool_strided(uint32_t src, uint32_t dst, uint32_t h, uint32_t w, uint32_t c,
	uint32_t stride, uint32_t pitch, uint32_t multiplier, uint32_t shift);
int8_t det_requant(int32_t x, uint32_t m, uint32_t s);
uint32_t det_hash(const int8_t *p, uint32_t n);
void det_cpu_conv(const uint32_t *d);
#endif
