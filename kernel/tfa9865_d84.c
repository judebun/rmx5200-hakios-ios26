/*
 * D84: Dual NXP/Goodix TFA9865 speaker amplifiers for realme GT8 Pro (RMX5200 / lafa).
 * Implements the exact hakios_cs35l43_* interface called by sm8850_dsp.c (spk=1) + safe no-op
 * hakios_cs40l26_* stubs (GT8 Pro has no CS40L26).
 *
 * Verified from GT8 Pro official sorted.dtb + proprietary-firmware/audio/tfa98xx.cnt + mainline Linux tfa9865.c:
 *   - I2C bus: qupv3_se0_i2c (0xa80000) -> TLMM GPIO 80 (SDA), GPIO 83 (SCL)
 *   - Amp 0 ("P", Left, slot 0):  I2C 0x34, reset TLMM GPIO 2   (reset-polarity = 0)
 *   - Amp 1 ("S", Right, slot 1): I2C 0x35, reset TLMM GPIO 160 (reset-polarity = 0)
 *   - VDD supply: L15B_E0 (1.8 V, pmh0101_l15)
 *   - Audio link: Primary MI2S (TLMM GPIO 122 SCK, 123 DATA0, 124 DATA1, 125 WS), 48 kHz 32-bit stereo I2S (3.072 MHz)
 */
#include <kern/clock.h>
#include <kern/locks.h>
#include <libkern/libkern.h>
#include <mach/mach_types.h>
#include <pexpert/pexpert.h>
#include <sys/param.h>
#include <sys/systm.h>

#include "kernel.h"
#include "board.h"
#include "mmio.h"
#include "time.h"
#include "cmd_db.h"
#include "rpmh.h"

extern void hakios_rpmh_lock(void);
extern void hakios_rpmh_unlock(void);

bool hakios_cs35l43_prepare(uint32_t gain);
bool hakios_cs35l43_start(int32_t volume);
void hakios_cs35l43_report(const char *when);
void hakios_cs35l43_volume(int32_t volume);
void hakios_cs35l43_earpiece(bool earpiece);
void hakios_cs35l43_speakerphone(bool on, int32_t volume, uint32_t ear_gain);
bool hakios_cs35l43_start_only(int32_t volume, unsigned mask);
void hakios_cs35l43_stop(void);
void hakios_cs35l43_quiesce(void);

bool hakios_cs40l26_up(void);
bool hakios_cs40l26_mbox(uint32_t command);
bool hakios_cs40l26_read(uint32_t reg, uint32_t *value);
bool hakios_cs40l26_write(uint32_t reg, uint32_t value);

extern vm_offset_t ml_io_map(vm_offset_t phys_addr, vm_size_t size);
extern vm_offset_t ml_io_map_wcomb(vm_offset_t phys_addr, vm_size_t size);
extern void loader_log_putc(char c);

#define TLMM_PHYS               0x0f100000UL
#define TLMM_SIZE               0x100000UL
#define GPIO_CFG(n)             (tlmm + 0x1000UL * (n))
#define GPIO_IO(n)              (tlmm + 0x1000UL * (n) + 4)
#define PULL_UP                 3u
#define TFA_SDA                 80u
#define TFA_SCL                 83u

/* TFA9865 registers (mainline Linux sound/soc/codecs/tfa9865.c + GT8 Pro tfa98xx.cnt) */
#define TFA_SYS_CTRL0           0x00u
#define TFA_SYS_CTRL0_PWDN      (1u << 0)
#define TFA_SYS_CTRL0_I2CR      (1u << 1)
#define TFA_SYS_CTRL0_AMPE      (1u << 3)
#define TFA_SYS_CTRL0_DCA       (1u << 4)
#define TFA_SYS_CTRL0_MANSCONF_A3 (1u << 10)
#define TFA_SYS_CTRL1           0x01u
#define TFA_SYS_CTRL1_MANSCONF  (1u << 2)
#define TFA_SYS_CTRL2           0x02u
#define TFA_REV                 0x03u
#define TFA_CLK_GATING          0x04u
#define TFA_CLK_GATING_MANAOOSC (1u << 6)
#define TFA_DEVICE_INFO         0x06u
#define TFA_HIDE_UNHIDE_KEY     0x0fu
#define TFA_STATUS0             0x10u
#define TFA_STATUS1             0x11u
#define TFA_STATUS2             0x12u
#define TFA_TDM_CFG1            0x21u
#define TFA_TDM_GAIN            0x5fu
#define TFA_KEY1                0xa0u
#define TFA_KEY2                0xa1u
#define TFA_KEY1_SEED           0xfbu

struct tfa_amp {
	const char *name;
	uint8_t addr;
	unsigned reset_gpio;
	unsigned slot;
	bool found;
	bool is_b0;
	bool active_low_reset;
	uint16_t rev;
	uint16_t devinfo;
};

static struct tfa_amp amps[2] = {
	{ "P(L)", 0x34, 2,   0, false, false, false, 0, 0 },
	{ "S(R)", 0x35, 160, 1, false, false, false, 0, 0 },
};

static vm_offset_t tlmm;
static bool vdd_voted;
static bool prepared_once;

static LCK_GRP_DECLARE(tfa_bus_group, "hakios-tfa-i2c");
static LCK_MTX_DECLARE(tfa_bus_lock, &tfa_bus_group);

static int say(const char *format, ...) __printflike(1, 2);

static int
say(const char *format, ...)
{
	char line[300];
	va_list list;
	int length;

	va_start(list, format);
	length = vsnprintf(line, sizeof(line), format, list);
	va_end(list);
	for (const char *c = line; *c != 0; c++) {
		loader_log_putc(*c);
	}
	printf("%s", line);
	return length;
}

static void
wait_ms(uint32_t ms)
{
	delay_for_interval(ms, NSEC_PER_MSEC);
}

static void
tfa_vote_vdd(void)
{
	if (vdd_voted) {
		return;
	}
	const struct hakios_board *b = hakios_board();
	if (b == NULL || b->rpmh.cmd_db == 0 || b->rpmh.rsc == 0) {
		return;
	}
	vm_offset_t db = ml_io_map_wcomb(b->rpmh.cmd_db, b->rpmh.cmd_db_size);
	vm_offset_t rsc = ml_io_map(b->rpmh.rsc, 0x10000);
	if (db == 0 || rsc == 0) {
		return;
	}
	const struct cmd_db_header *hdr = (const struct cmd_db_header *)db;
	if (!hakios_cmd_db_valid(hdr)) {
		return;
	}
	uint32_t addr = hakios_cmd_db_address(hdr, b->rpmh.cmd_db_size, "L15B_E0");
	if (addr == 0) {
		say("tfa9865: L15B_E0 not in cmd_db (assuming already powered)\n");
		vdd_voted = true;
		return;
	}
	uint32_t a[2] = { addr, addr + 4 };
	uint32_t v[2] = { 1800, 1 };
	hakios_rpmh_lock();
	const char *err = hakios_rpmh_send_rsc(rsc, b->rpmh.tcs_offset, a, v, 2);
	hakios_rpmh_unlock();
	say("tfa9865: L15B_E0 (%#x) 1800 mV (count=2): %s\n", addr, err ? err : "ON");
	vdd_voted = true;
	wait_ms(2);
}

/* ---- 100 kHz bit-bang I2C on TLMM GPIO 80 (SDA) / GPIO 83 (SCL) ---- */

static void
half_bit(void)
{
	spin_us(5);
}

static void
line(unsigned pin, bool high)
{
	wr(GPIO_IO(pin), 0);
	wr(GPIO_CFG(pin), PULL_UP | (1u << 6) | (high ? 0u : (1u << 9)));
}

static bool
level(unsigned pin)
{
	return (rd(GPIO_IO(pin)) & 1u) != 0;
}

static void
clock_high(void)
{
	line(TFA_SCL, true);
	for (int i = 0; i < 1000 && !level(TFA_SCL); i++) {
		spin_us(1);
	}
	half_bit();
}

static void
i2c_start(void)
{
	line(TFA_SDA, true);
	clock_high();
	line(TFA_SDA, false);
	half_bit();
	line(TFA_SCL, false);
	half_bit();
}

static void
i2c_stop(void)
{
	line(TFA_SDA, false);
	half_bit();
	clock_high();
	line(TFA_SDA, true);
	half_bit();
}

static bool
i2c_put(uint8_t byte)
{
	bool ack;
	for (int bit = 7; bit >= 0; bit--) {
		line(TFA_SDA, ((byte >> bit) & 1u) != 0);
		half_bit();
		clock_high();
		line(TFA_SCL, false);
	}
	line(TFA_SDA, true);
	half_bit();
	clock_high();
	ack = !level(TFA_SDA);
	line(TFA_SCL, false);
	half_bit();
	return ack;
}

static uint8_t
i2c_get(bool more)
{
	uint8_t byte = 0;
	line(TFA_SDA, true);
	for (int bit = 7; bit >= 0; bit--) {
		half_bit();
		clock_high();
		byte = (uint8_t)((byte << 1) | (level(TFA_SDA) ? 1u : 0u));
		line(TFA_SCL, false);
	}
	line(TFA_SDA, !more);
	half_bit();
	clock_high();
	line(TFA_SCL, false);
	line(TFA_SDA, true);
	half_bit();
	return byte;
}

static void
bus_init(void)
{
	if (tlmm == 0) {
		tlmm = ml_io_map(TLMM_PHYS, TLMM_SIZE);
	}
	/* Ensure pins are released high (if stuck low, clock out 9 pulses) */
	line(TFA_SDA, true);
	line(TFA_SCL, true);
	half_bit();
	if (!level(TFA_SDA)) {
		for (int i = 0; i < 9; i++) {
			line(TFA_SCL, false);
			half_bit();
			clock_high();
		}
		i2c_stop();
	}
}

static bool
tfa_read(const struct tfa_amp *a, uint8_t reg, uint16_t *val)
{
	bool ok;
	uint16_t v = 0;

	lck_mtx_lock(&tfa_bus_lock);
	i2c_start();
	ok = i2c_put((uint8_t)(a->addr << 1)) && i2c_put(reg);
	if (ok) {
		i2c_start();
		ok = i2c_put((uint8_t)((a->addr << 1) | 1u));
	}
	if (ok) {
		v = (uint16_t)((uint16_t)i2c_get(true) << 8);
		v |= i2c_get(false);
	}
	i2c_stop();
	lck_mtx_unlock(&tfa_bus_lock);
	if (ok) {
		*val = v;
	}
	return ok;
}

static bool
tfa_write(const struct tfa_amp *a, uint8_t reg, uint16_t val)
{
	bool ok;

	lck_mtx_lock(&tfa_bus_lock);
	i2c_start();
	ok = i2c_put((uint8_t)(a->addr << 1)) && i2c_put(reg) &&
	    i2c_put((uint8_t)(val >> 8)) && i2c_put((uint8_t)(val & 0xffu));
	i2c_stop();
	lck_mtx_unlock(&tfa_bus_lock);
	return ok;
}

static bool
tfa_update(const struct tfa_amp *a, uint8_t reg, uint16_t mask, uint16_t val)
{
	uint16_t cur = 0;
	if (!tfa_read(a, reg, &cur)) {
		return false;
	}
	uint16_t next = (uint16_t)((cur & ~mask) | (val & mask));
	return tfa_write(a, reg, next);
}

static bool
tfa_set_bf(const struct tfa_amp *a, uint16_t bf, uint16_t val)
{
	uint8_t reg = (uint8_t)((bf >> 8) & 0xffu);
	unsigned pos = (bf >> 4) & 0xfu;
	unsigned width = (bf & 0xfu) + 1u;
	uint16_t mask = (width >= 16u) ? 0xffffu : (uint16_t)(((1u << width) - 1u) << pos);
	return tfa_update(a, reg, mask, (uint16_t)((val << pos) & mask));
}

static bool
tfa_wait_manstate(const struct tfa_amp *a, unsigned want)
{
	for (unsigned i = 0; i < 50; i++) {
		uint16_t s = 0;
		if (tfa_read(a, TFA_STATUS2, &s) && (s & 0xfu) == want) {
			return true;
		}
		wait_ms(1);
	}
	return false;
}

/* Mainline Linux tfa9865.c B0 init table (for rev 0x9866) */
static const struct { uint8_t reg; uint16_t val; } tfa9865_b0_init[] = {
	{ 0x00, 0xf241 }, { 0x02, 0x0c28 }, { 0x08, 0x009a }, { 0x50, 0xc000 },
	{ 0x54, 0x10e0 }, { 0x5a, 0x5f5e }, { 0x5b, 0x74e2 }, { 0x5c, 0xb02b },
	{ 0x5f, 0x00a0 }, { 0x62, 0x06c4 }, { 0x63, 0x80d4 }, { 0x65, 0x0c58 },
	{ 0x67, 0x006e }, { 0x68, 0x0820 }, { 0x69, 0x0119 }, { 0x74, 0x6028 },
	{ 0x75, 0x1daa }, { 0x78, 0x0001 }, { 0x7c, 0x10f2 }, { 0xdd, 0x01b6 },
};

/* GT8 Pro official tfa98xx.cnt (3a65_08 / TFA9865MN1A3) analog/boost tuning bitfields (non-TDM) */
static const struct { uint16_t bf; uint16_t val; } tfa9865_gt8_cnt_init[] = {
	{ 0x6802, 0x4 }, { 0x6842, 0x1 }, { 0x6872, 0x2 }, { 0x0256, 0x61 },
	{ 0x8790, 0x0 }, { 0x5f54, 0x5 }, { 0x66e1, 0x0 }, { 0x6765, 0x18 },
	{ 0x6105, 0x2 }, { 0x6165, 0x18 }, { 0x7c05, 0x32 }, { 0x7c65, 0x3 },
	{ 0x63c1, 0x1 }, { 0xd7c0, 0x1 }, { 0x6203, 0x6 }, { 0x50e0, 0x1 },
	{ 0xd190, 0x0 }, { 0x5a13, 0x7 }, { 0x7444, 0x12 }, { 0x7584, 0x16 },
	{ 0x7687, 0xc0 }, { 0x6705, 0x21 }, { 0x0833, 0x8 }, { 0x50f0, 0x1 },
	{ 0x5b41, 0x0 }, { 0x5b62, 0x2 }, { 0x5a53, 0x6 }, { 0x5a91, 0x2 },
	{ 0x5b03, 0x9 }, { 0x5ab3, 0x1 }, { 0x5c81, 0x3 }, { 0x5b93, 0x0 },
	{ 0x5c43, 0x0 }, { 0x68a1, 0x2 }, { 0x7ce1, 0x1 }, { 0xc6c1, 0x0 },
};

static void
tfa_gpio_out(unsigned gpio, bool high)
{
	wr(GPIO_IO(gpio), high ? 2u : 0u);
	wr(GPIO_CFG(gpio), (1u << 6) | (1u << 9)); /* output, 4 mA, no pull */
}

static bool
tfa_probe_one(struct tfa_amp *a)
{
	uint16_t rev = 0, info = 0;

	/* GT8 Pro DTB has reset-polarity = 0 (active-high reset: pulse HIGH then drive LOW to release).
	 * Self-verify: try active-high first; if no I2C ACK, try active-low! */
	tfa_gpio_out(a->reset_gpio, true);
	wait_ms(2);
	tfa_gpio_out(a->reset_gpio, false);
	wait_ms(3);
	if (tfa_read(a, TFA_REV, &rev) && rev != 0 && rev != 0xffffu) {
		a->active_low_reset = false;
	} else {
		tfa_gpio_out(a->reset_gpio, false);
		wait_ms(2);
		tfa_gpio_out(a->reset_gpio, true);
		wait_ms(3);
		if (!tfa_read(a, TFA_REV, &rev) || rev == 0 || rev == 0xffffu) {
			say("tfa9865: %s (%#x, rst gpio%u): no I2C ACK on either reset polarity\n",
			    a->name, a->addr, a->reset_gpio);
			return false;
		}
		a->active_low_reset = true;
	}
	(void)tfa_read(a, TFA_DEVICE_INFO, &info);
	a->rev = rev;
	a->devinfo = info;
	a->is_b0 = (rev == 0x9866u);
	a->found = true;
	say("tfa9865: %s (%#x, rst gpio%u active-%s): REV=%#06x INFO=%#06x (%s)\n",
	    a->name, a->addr, a->reset_gpio, a->active_low_reset ? "low" : "high",
	    rev, info, a->is_b0 ? "TFA9865-B0" : "TFA9865-A3/cnt");
	return true;
}

static bool
tfa_init_one(struct tfa_amp *a)
{
	uint16_t seed = 0, r20 = 0, r21 = 0, s2 = 0;

	/* Soft register reset */
	if (!tfa_write(a, TFA_SYS_CTRL0, TFA_SYS_CTRL0_I2CR)) {
		return false;
	}
	wait_ms(2);

	/* Leave powerdown + enable oscillator to unlock protected registers */
	(void)tfa_update(a, TFA_SYS_CTRL0, TFA_SYS_CTRL0_PWDN, 0);
	(void)tfa_update(a, TFA_CLK_GATING, TFA_CLK_GATING_MANAOOSC, 0);
	if (!tfa_wait_manstate(a, 1)) {
		(void)tfa_read(a, TFA_STATUS2, &s2);
		say("tfa9865: %s: wait WAIT_SRC timed out (STATUS2=%#06x), continuing\n", a->name, s2);
	}

	/* Unlock Key1 & Key2 */
	(void)tfa_write(a, TFA_HIDE_UNHIDE_KEY, 0x5a6bu);
	if (tfa_read(a, TFA_KEY1_SEED, &seed)) {
		(void)tfa_write(a, TFA_KEY1, (uint16_t)(seed ^ 0x005au));
	}
	(void)tfa_write(a, TFA_KEY2, 0x005au);

	if (a->is_b0) {
		for (size_t i = 0; i < sizeof(tfa9865_b0_init) / sizeof(tfa9865_b0_init[0]); i++) {
			(void)tfa_write(a, tfa9865_b0_init[i].reg, tfa9865_b0_init[i].val);
		}
	} else {
		for (size_t i = 0; i < sizeof(tfa9865_gt8_cnt_init) / sizeof(tfa9865_gt8_cnt_init[0]); i++) {
			(void)tfa_set_bf(a, tfa9865_gt8_cnt_init[i].bf, tfa9865_gt8_cnt_init[i].val);
		}
	}

	/* Lock Key1 & Key2 */
	(void)tfa_write(a, TFA_KEY2, 0);
	(void)tfa_write(a, TFA_KEY1, 0);
	(void)tfa_write(a, TFA_HIDE_UNHIDE_KEY, 0);

	/* Return to powerdown with oscillator gated while idle */
	(void)tfa_update(a, TFA_SYS_CTRL0, TFA_SYS_CTRL0_PWDN, TFA_SYS_CTRL0_PWDN);
	(void)tfa_wait_manstate(a, 0);
	(void)tfa_update(a, TFA_CLK_GATING, TFA_CLK_GATING_MANAOOSC, TFA_CLK_GATING_MANAOOSC);

	/* Configure 48 kHz (AUDFS=8) and Left (slot 0) / Right (slot 1) on reset-default 32-bit I2S */
	(void)tfa_update(a, TFA_SYS_CTRL2, 0x000fu, 8u);
	(void)tfa_update(a, TFA_TDM_CFG1, (0xfu << 8), (uint16_t)(a->slot << 8));
	/* Safe initial input attenuation (TDMSPKG = 8, larger = quieter; vendor max loudness = 5) */
	(void)tfa_update(a, TFA_TDM_GAIN, (0x1fu << 5), (8u << 5));

	/* Mark I2C configuration complete (MANSCONF) */
	(void)tfa_update(a, TFA_SYS_CTRL1, TFA_SYS_CTRL1_MANSCONF, TFA_SYS_CTRL1_MANSCONF);
	if (!a->is_b0) {
		(void)tfa_update(a, TFA_SYS_CTRL0, TFA_SYS_CTRL0_MANSCONF_A3, TFA_SYS_CTRL0_MANSCONF_A3);
	}

	(void)tfa_read(a, 0x20, &r20);
	(void)tfa_read(a, 0x21, &r21);
	say("tfa9865: %s: init DONE (0x20=%#06x 0x21=%#06x slot=%u)\n", a->name, r20, r21, a->slot);
	return true;
}

/* Map sm8850_dsp volume (eighths of dB <= 0, e.g. 0 = loudest, -384 = -48 dB) -> TDMSPKG [5..31] */
static uint16_t
tfa_vol_to_atten(int32_t volume)
{
	int32_t below = volume < 0 ? -volume : 0; /* eighths of dB under loudest */
	/* Each step ~1.5-2 dB; 5 = GT8 Pro vendor speaker profile, 31 = quietest */
	int32_t att = 5 + (below / 16);
	if (att < 5) {
		att = 5;
	}
	if (att > 31) {
		att = 31;
	}
	return (uint16_t)att;
}

bool
hakios_cs35l43_prepare(uint32_t gain)
{
	(void)gain;
	tfa_vote_vdd();
	bus_init();

	/* If already prepared and both chips still respond, keep fast path (zero re-init pop/latency) */
	if (prepared_once && (amps[0].found || amps[1].found)) {
		uint16_t rev = 0;
		bool alive = true;
		for (unsigned i = 0; i < 2; i++) {
			if (amps[i].found && (!tfa_read(&amps[i], TFA_REV, &rev) || rev != amps[i].rev)) {
				alive = false;
			}
		}
		if (alive) {
			return true;
		}
	}

	unsigned found = 0;
	for (unsigned i = 0; i < 2; i++) {
		if (tfa_probe_one(&amps[i]) && tfa_init_one(&amps[i])) {
			found++;
		}
	}
	prepared_once = (found > 0);
	say("tfa9865: prepare complete (%u/2 amplifiers ready)\n", found);
	return found > 0;
}

bool
hakios_cs35l43_start_only(int32_t volume, unsigned mask)
{
	uint16_t att = tfa_vol_to_atten(volume);
	unsigned started = 0;

	for (unsigned i = 0; i < 2; i++) {
		if (!amps[i].found || !(mask & (1u << i))) {
			continue;
		}
		(void)tfa_update(&amps[i], TFA_TDM_GAIN, (0x1fu << 5), (uint16_t)(att << 5));
		if (!amps[i].is_b0) {
			(void)tfa_set_bf(&amps[i], 0x60e1, 1);
			(void)tfa_set_bf(&amps[i], 0x7ce1, 1);
		}
		/* Power up + enable boost (DCA) first, then enable amp stage (AMPE) after clock lock */
		if (!tfa_update(&amps[i], TFA_SYS_CTRL0, TFA_SYS_CTRL0_PWDN | TFA_SYS_CTRL0_DCA, TFA_SYS_CTRL0_DCA)) {
			continue;
		}
		started++;
	}
	if (started == 0) {
		return false;
	}
	wait_ms(3);
	for (unsigned i = 0; i < 2; i++) {
		if (!amps[i].found || !(mask & (1u << i))) {
			continue;
		}
		(void)tfa_update(&amps[i], TFA_SYS_CTRL0, TFA_SYS_CTRL0_AMPE, TFA_SYS_CTRL0_AMPE);
	}
	hakios_cs35l43_report("after start");
	return true;
}

bool
hakios_cs35l43_start(int32_t volume)
{
	return hakios_cs35l43_start_only(volume, 3u);
}

void
hakios_cs35l43_volume(int32_t volume)
{
	uint16_t att = tfa_vol_to_atten(volume);
	for (unsigned i = 0; i < 2; i++) {
		if (amps[i].found) {
			(void)tfa_update(&amps[i], TFA_TDM_GAIN, (0x1fu << 5), (uint16_t)(att << 5));
		}
	}
}

void
hakios_cs35l43_report(const char *when)
{
	for (unsigned i = 0; i < 2; i++) {
		if (!amps[i].found) {
			continue;
		}
		uint16_t c0 = 0, s0 = 0, s1 = 0, s2 = 0;
		(void)tfa_read(&amps[i], TFA_SYS_CTRL0, &c0);
		(void)tfa_read(&amps[i], TFA_STATUS0, &s0);
		(void)tfa_read(&amps[i], TFA_STATUS1, &s1);
		(void)tfa_read(&amps[i], TFA_STATUS2, &s2);
		say("tfa9865: %s (%s): CTRL0=%#06x ST0=%#06x ST1=%#06x ST2=%#06x (manstate=%u)\n",
		    amps[i].name, when ? when : "", c0, s0, s1, s2, s2 & 0xfu);
	}
}

void
hakios_cs35l43_stop(void)
{
	hakios_cs35l43_report("before stop");
	for (unsigned i = 0; i < 2; i++) {
		if (!amps[i].found) {
			continue;
		}
		/* Pop-free disable: AMPE off -> DCA off -> PWDN on */
		(void)tfa_update(&amps[i], TFA_SYS_CTRL0, TFA_SYS_CTRL0_AMPE, 0);
		wait_ms(1);
		if (!amps[i].is_b0) {
			(void)tfa_set_bf(&amps[i], 0x60e1, 0);
		}
		(void)tfa_update(&amps[i], TFA_SYS_CTRL0, TFA_SYS_CTRL0_DCA | TFA_SYS_CTRL0_PWDN, TFA_SYS_CTRL0_PWDN);
	}
}

void
hakios_cs35l43_quiesce(void)
{
	hakios_cs35l43_stop();
}

void
hakios_cs35l43_earpiece(bool earpiece)
{
	/* Top/earpiece vs stereo speakers: on GT8 Pro, speaker P is bottom/primary, S is top/earpiece */
	if (earpiece) {
		(void)tfa_update(&amps[0], TFA_SYS_CTRL0, TFA_SYS_CTRL0_AMPE, 0);
	} else {
		if (amps[0].found) {
			(void)tfa_update(&amps[0], TFA_SYS_CTRL0, TFA_SYS_CTRL0_AMPE, TFA_SYS_CTRL0_AMPE);
		}
	}
}

void
hakios_cs35l43_speakerphone(bool on, int32_t volume, uint32_t ear_gain)
{
	(void)ear_gain;
	hakios_cs35l43_volume(volume);
	hakios_cs35l43_earpiece(!on);
}

/* Safe no-op CS40L26 stubs (GT8 Pro does not use CS40L26 haptics on GPIO 64/65/9) */
bool hakios_cs40l26_up(void) { return false; }
bool hakios_cs40l26_mbox(uint32_t command) { (void)command; return false; }
bool hakios_cs40l26_read(uint32_t reg, uint32_t *value) { (void)reg; (void)value; return false; }
bool hakios_cs40l26_write(uint32_t reg, uint32_t value) { (void)reg; (void)value; return false; }
