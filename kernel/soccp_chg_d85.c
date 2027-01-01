/*
 * D85 r2: Qualcomm SM8850 SOCCP PMIC GLINK ("PMIC_RTR_SOCCP_APPS") Fast-Charging Driver
 * for realme GT8 Pro (RMX5200 / lafa).
 *
 * Supports:
 *   1. Real TI sn28z729 dual-cell (2S) fuel gauge via OPLUS_CAPACITY + OPLUS_BATTERY_TEMP
 *   2. Public USB-PD PPS (up to 11V / 4.5A, ~40-45W) via SOCCP oplus,adsp_pps + oplus,adsp_mos (1:1 bypass)
 *   3. Public UFCS (up to 11V / 4.0A, ~36-44W) via SOCCP oplus,adsp_ufcs + oplus,adsp_mos (1:1 bypass)
 *   4. Standard Fixed USB-PD 9V/3A (27W) fallback for non-PPS/non-UFCS PD chargers
 *   5. In-RAM charging-session ring buffer that auto-replays over USB live log when plugged back into PC
 */

#include <kern/clock.h>
#include <kern/kalloc.h>
#include <kern/locks.h>
#include <kern/thread.h>
#include <libkern/libkern.h>
#include <mach/mach_types.h>
#include <mach/vm_param.h>
#include <vm/memory_types.h>
#include <machine/machine_routines.h>
#include <pexpert/pexpert.h>
#include <sys/board/input.h>
#include <sys/systm.h>
#include <stdarg.h>

#include "kernel.h"
#include "board.h"
#include "battery_core.h"
#include "log.h"
#include "mmio.h"

HAKIOS_DEFINE_SAY(ml_get_interrupts_enabled())

extern lck_mtx_t hakios_smem_alloc_lock;

/* ---- SMEM & IPCC constants (SM8850 / GT8 Pro sorted.dtb) ---- */
#define SOCCP_SMEM_PHYS         0x81d00000UL
#define SOCCP_SMEM_SIZE         0x00200000U
#define SMEM_HOST_APPS          0
#define SMEM_HOST_SOCCP         19      /* 0x13 */
#define SMEM_CANARY             0xa5a5

#define TCSR_MUTEX_PHYS         0x01f43000UL
#define TCSR_MUTEX_US           1U

#define IPCC_PHYS               0x01106000UL
#define IPCC_SEND               0x0c
#define IPCC_CLIENT_SOCCP       13U     /* 0x0d */
#define IPCC_SIG_GLINK          0U

#define ITEM_GLINK_DESC         478
#define ITEM_GLINK_OUR_Q        479
#define ITEM_GLINK_THEIR_Q      480

#define GLINK_OUR_TAIL          0
#define GLINK_OUR_HEAD          4
#define GLINK_THEIR_TAIL        8
#define GLINK_THEIR_HEAD        12
#define GLINK_RESERVE           16

enum {
	GLINK_VERSION = 0, GLINK_VERSION_ACK = 1, GLINK_OPEN = 2, GLINK_CLOSE = 3,
	GLINK_OPEN_ACK = 4, GLINK_INTENT = 5, GLINK_DONE = 6,
	GLINK_INTENT_REQUEST = 7, GLINK_INTENT_REQUEST_ACK = 8, GLINK_DATA = 9,
	GLINK_CLOSE_ACK = 11, GLINK_DATA_MORE = 12, GLINK_READ_NOTIFY = 13,
	GLINK_DONE_REUSE = 14, GLINK_SIGNALS = 15,
};
#define GLINK_VERSION_1         1
#define GLINK_INTENT_REUSE      1U

/* ---- PMIC GLINK / OPLUS SM8850 charger protocol ---- */
#define MSG_OWNER_BC            32778U
#define MSG_TYPE_REQ_RESP       1U
#define MSG_TYPE_NOTIFY         2U

#define BC_SET_NOTIFY_REQ       0x0004U
#define BC_NOTIFY_IND           0x0007U
#define BC_BATTERY_STATUS_GET   0x0030U
#define BC_USB_STATUS_GET       0x0032U
#define OPLUS_OPCODE_SET_REQ    0x0300U
#define OPLUS_OPCODE_GET_REQ    0x0301U
#define PPS_OPCODE_READ_BUFFER  0x10004U
#define AP_OPCODE_UFCS_BUFFER   0x10005U

/* Standard battery_property_id */
#define BATT_STATUS             0
#define BATT_CAPACITY           4
#define BATT_VOLT_NOW           7
#define BATT_CURR_NOW           9
#define BATT_TEMP               12
#define BATT_CYCLE_COUNT        15
#define BATT_CHG_FULL_DESIGN    16
#define BATT_CHG_FULL           17

/* Handshake flag: once SOCCP TI sn28z729 gauge is active, vbat.c yields 100% exclusive control */
volatile int hakios_soccp_battery_active = 0;

/* Standard usb_property_id */
#define USB_ONLINE              0
#define USB_VOLT_NOW            1
#define USB_CURR_NOW            3
#define USB_REAL_TYPE           11

/* OPLUS property IDs (oplus_pmic_glink_id.h) */
#define OPLUS_PROPERTY_SET_ICL          0
#define OPLUS_PROPERTY_SET_FCC          1
#define OPLUS_PROPERTY_CHARGING_ENABLE  2
#define OPLUS_USB_ONLINE                6
#define OPLUS_USB_TYPE                  7
#define OPLUS_USB_SUBTYPE               8   /* 0=unk, 1=vooc, 2=svooc, 3=pd, 4=qc */
#define OPLUS_USB_SUSPEND_PMIC          24
#define OPLUS_USB_GET_PPS_TYPE          27
#define OPLUS_USB_GET_PPS_STATUS        28
#define OPLUS_USB_SET_PPS_VOLT          29
#define OPLUS_USB_SET_PPS_CURR          30
#define OPLUS_USB_GET_PPS_MAX_CURR      31
#define OPLUS_USB_PPS_READ_VBAT0_VOLT   32
#define OPLUS_USB_PPS_MOS_CTRL          34
#define OPLUS_USB_PPS_GET_CP_VBUS       38
#define OPLUS_USB_PPS_GET_CP_MASTER_IBUS 39
#define OPLUS_USB_SET_UFCS              49
#define OPLUS_USB_SET_UFCS_VOLT         50
#define OPLUS_USB_SET_UFCS_CURRENT      51
#define OPLUS_USB_GET_UFCS_STATUS       52
#define OPLUS_USB_SET_UFCS_EXIT         56
#define OPLUS_BATTERY_TEMP              67  /* 0.01 deg C */
#define OPLUS_CAPACITY                  68  /* 0..10000 (centi-percent) */
#define OPLUS_CHG_EN                    70
#define OPLUS_SET_PDO                   71
#define OPLUS_AP_FASTCHG_ALLOW          91
#define OPLUS_GET_UFCS_RUNNING_STATE    101

#define OPLUS_PD_5V_PDO         0x31912cU
#define OPLUS_PD_9V_PDO         0x32d12cU

/* Notification opcodes in BC_NOTIFY_IND */
#define BC_PLUGIN_IRQ           0x57U
#define BC_APSD_DONE            0x58U
#define BC_UFCS_POWER_READY     0x70U
#define BC_UFCS_HANDSHAKE_OK    0x71U
#define BC_UFCS_PDO_READY       0x74U
#define PD_SOURCECAP_DONE       0x79U
#define UFCS_EXIT_MODE_NOTIFY   0x7eU
#define PD_PPS_CHECK_COMPLETED  0x91U

/* UFCS 64-bit Output Mode macros (ufcs_msg.h) */
#define UFCS_PDO_VOL_MAX(m)     ((uint32_t)((((m) >> 40) & 0xffffULL) * 10ULL))
#define UFCS_PDO_VOL_MIN(m)     ((uint32_t)((((m) >> 24) & 0xffffULL) * 10ULL))
#define UFCS_PDO_CURR_MAX(m)    ((uint32_t)((((m) >> 8)  & 0xffffULL) * 10ULL))

/* D85 r32: Smooth CV taper + sensible thermal control (tuned for GT8 Pro 2S battery).
 * SOCCP HW JEITA cuts off at 51C; SW steps down at 45C/48C and exits cleanly at 50C. */
#define SAFE_MIN_TEMP_C         5
#define SAFE_WARM1_TEMP_C       45      /* <45C: full 5.0A PPS (~45W) / 4.5A UFCS (~40W) */
#define SAFE_WARM2_TEMP_C       48      /* 45..47.9C: 3.5A (~31W), 48..49.9C: 2.5A (~22W) */
#define SAFE_MAX_TEMP_C         50      /* >=50C: exit direct charge to main buck safely */
#define SAFE_EXIT_CELL_MV       4470
#define SAFE_CV_STEPDOWN_MV     4430    /* >=4430mV: smooth -250mA CV taper */
#define SAFE_CV_HOLD_MV         4380    /* 4380..4429mV: hold current steady (no oscillation) */
#define SAFE_EXIT_SOC_CENTI     9000    /* 90% -> hand back to main buck charger for CV finish */
#define SAFE_PPS_MAX_MA         5000    /* ~45W Public PPS */
#define SAFE_UFCS_MAX_MA        4500    /* ~40W Public UFCS */
#define SAFE_VBUS_MAX_MV        11000   /* safe headroom for 2S bypass */

struct smem_table_entry {
	uint32_t offset, size, flags;
	uint16_t host0, host1;
	uint32_t cacheline, reserved[7];
};
struct smem_table {
	uint8_t magic[4];
	uint32_t version, count, reserved[5];
};
struct smem_partition {
	uint8_t magic[4];
	uint16_t host0, host1;
	uint32_t size, free_uncached, free_cached, reserved[3];
};
struct smem_entry {
	uint16_t canary, item;
	uint32_t size;
	uint16_t padding_data, padding_header;
	uint32_t reserved;
};
struct glink_msg_hdr {
	uint16_t command, param1;
	uint32_t param2;
};

struct pmic_glink_hdr {
	uint32_t owner;
	uint32_t type;
	uint32_t opcode;
};
struct bc_req_msg {
	struct pmic_glink_hdr hdr;
	uint32_t battery_id;
	uint32_t property_id;
	uint32_t value;
};
struct bc_resp_msg {
	struct pmic_glink_hdr hdr;
	uint32_t property_id;
	uint32_t value;
	uint32_t ret_code;
};
struct bc_notify_msg {
	struct pmic_glink_hdr hdr;
	uint32_t notification;
};
struct pps_read_req {
	struct pmic_glink_hdr hdr;
	uint32_t data_size;
};
struct ufcs_read_req {
	struct pmic_glink_hdr hdr;
	uint32_t data_size;
	uint32_t msg_id;
};

static const volatile uint8_t *s_smem;
static vm_offset_t s_ipcc;
static vm_offset_t s_tcsr;

static struct {
	uint32_t desc, ours, ours_sz, theirs, theirs_sz;
	bool up, agreed, open;
	uint32_t ours_cid, theirs_cid;
	struct { uint32_t id, size; bool there, in_use; } their_intents[64];
	struct { uint32_t size, fill; uint8_t *data; } our_intents[16];
	uint32_t our_intent_count;
} sg;

static struct {
	uint32_t answers;
	uint32_t opcode, prop, val, ret;
	uint32_t pps_buf[16];
	uint32_t pps_cnt;
	bool pps_got;
	uint64_t ufcs_buf[16];
	uint32_t ufcs_cnt;
	bool ufcs_got;
	bool pd_done, pps_checked, ufcs_hs_ok, ufcs_pdo_rdy, ufcs_pwr_rdy, ufcs_exited;
} sbc;

/* ---- Charging-session ring buffer for auto-replay when plugged back into PC ---- */
#define HIST_MAX 48
static char hist_lines[HIST_MAX][160];
static uint32_t hist_wr, hist_cnt;
static bool hist_dirty;

static void
hist_log(bool also_say, const char *fmt, ...)
{
	va_list ap;
	char buf[160];
	va_start(ap, fmt);
	vsnprintf(buf, sizeof(buf), fmt, ap);
	va_end(ap);

	strlcpy(hist_lines[hist_wr], buf, sizeof(hist_lines[0]));
	hist_wr = (hist_wr + 1) % HIST_MAX;
	if (hist_cnt < HIST_MAX) hist_cnt++;
	hist_dirty = true;
	if (also_say)
		say("%s\n", buf);
}

static void
hist_replay_now(void)
{
	if (!hist_dirty || hist_cnt == 0) return;
	say("soccp-chg: === REPLAY LAST FAST-CHARGE SESSION (%u lines) ===\n", hist_cnt);
	uint32_t start = (hist_wr + HIST_MAX - hist_cnt) % HIST_MAX;
	for (uint32_t i = 0; i < hist_cnt; i++) {
		say("soccp-chg[hist]: %s\n", hist_lines[(start + i) % HIST_MAX]);
	}
	say("soccp-chg: === END REPLAY ===\n");
	hist_dirty = false;
	hist_cnt = 0;
	hist_wr = 0;
}

static inline void
s_bar(void)
{
	__asm__ volatile ("dsb sy" ::: "memory");
}

static void
s_msleep(unsigned ms)
{
	delay_for_interval(ms, NSEC_PER_MSEC);
}

static bool
s_smem_peek(uint64_t off, void *to, uint32_t sz)
{
	if (s_smem == NULL || off + sz > SOCCP_SMEM_SIZE)
		return false;
	uint32_t i = 0;
	if (((off | (uintptr_t)to) & 3) == 0) {
		for (; i + 4 <= sz; i += 4) {
			uint32_t w = *(const volatile uint32_t *)(const volatile void *)(s_smem + off + i);
			memcpy((uint8_t *)to + i, &w, 4);
		}
	}
	for (; i < sz; i++)
		((uint8_t *)to)[i] = s_smem[off + i];
	return true;
}

static uint32_t
s_smem_r32(uint32_t off)
{
	return *(const volatile uint32_t *)(const volatile void *)(s_smem + off);
}

static void
s_smem_w32(uint32_t off, uint32_t v)
{
	*(volatile uint32_t *)(volatile void *)(s_smem + off) = v;
}

static uint32_t
s_find_partition(uint16_t h0, uint16_t h1, uint32_t *cacheline, uint32_t *psz)
{
	struct smem_table tbl;
	struct smem_table_entry ent;
	struct smem_partition hdr;

	if (!s_smem_peek(SOCCP_SMEM_SIZE - 0x1000, &tbl, sizeof(tbl)) ||
	    memcmp(tbl.magic, "$TOC", 4) != 0 || tbl.version != 1 || tbl.count > 64)
		return 0;
	for (uint32_t i = 0; i < tbl.count; i++) {
		if (!s_smem_peek(SOCCP_SMEM_SIZE - 0x1000 + sizeof(tbl) + i * sizeof(ent), &ent, sizeof(ent)))
			continue;
		if (ent.offset == 0 || ent.size == 0) continue;
		if (!((ent.host0 == h0 && ent.host1 == h1) || (ent.host0 == h1 && ent.host1 == h0)))
			continue;
		if ((uint64_t)ent.offset + ent.size > SOCCP_SMEM_SIZE - 0x1000) return 0;
		if (!s_smem_peek(ent.offset, &hdr, sizeof(hdr)) || memcmp(hdr.magic, "$PRT", 4) != 0)
			return 0;
		*cacheline = ent.cacheline;
		*psz = ent.size;
		return ent.offset;
	}
	return 0;
}

static uint32_t
s_find_item(uint32_t part, uint32_t cacheline, uint32_t item, uint32_t *out_sz)
{
	struct smem_partition hdr;
	struct smem_entry e;

	if (part == 0 || !s_smem_peek(part, &hdr, sizeof(hdr))) return 0;
	for (uint32_t at = sizeof(hdr); at + sizeof(e) <= hdr.free_uncached;) {
		if (!s_smem_peek(part + at, &e, sizeof(e)) || e.canary != SMEM_CANARY || e.size > hdr.size)
			break;
		if (e.item == item) {
			if (out_sz) *out_sz = e.size - e.padding_data;
			return part + at + sizeof(e) + e.padding_header;
		}
		at += sizeof(e) + e.padding_header + e.size;
	}
	if (cacheline < 8) cacheline = 8;
	for (uint32_t at = hdr.size; at > hdr.free_cached && at >= sizeof(e);) {
		at -= sizeof(e);
		if (!s_smem_peek(part + at, &e, sizeof(e)) || e.canary != SMEM_CANARY || e.size > at)
			break;
		if (e.item == item) {
			if (out_sz) *out_sz = e.size - e.padding_data;
			return part + at - e.size;
		}
		at -= e.size;
	}
	return 0;
}

static bool
s_alloc_item(uint32_t part, uint32_t item, uint32_t data_sz)
{
	struct smem_partition hdr;
	struct smem_entry e;
	uint32_t item_sz = (data_sz + 7) & ~7U;
	uint32_t need = sizeof(e) + item_sz;
	uint32_t owner = ~0U, at;
	bool ok = false;

	lck_mtx_lock(&hakios_smem_alloc_lock);
	for (uint32_t ms = 0; ms <= 500; ms++) {
		*(volatile uint32_t *)(volatile void *)s_tcsr = TCSR_MUTEX_US;
		s_bar();
		owner = *(const volatile uint32_t *)(const volatile void *)s_tcsr;
		if (owner == TCSR_MUTEX_US) break;
		s_msleep(1);
	}
	if (owner != TCSR_MUTEX_US) {
		lck_mtx_unlock(&hakios_smem_alloc_lock);
		return false;
	}
	if (!s_smem_peek(part, &hdr, sizeof(hdr)) || hdr.free_uncached > hdr.free_cached || hdr.free_cached > hdr.size)
		goto out;
	for (at = sizeof(hdr); at < hdr.free_uncached;) {
		if (!s_smem_peek(part + at, &e, sizeof(e)) || e.canary != SMEM_CANARY || e.item == item || e.size > hdr.size)
			break;
		at += sizeof(e) + e.padding_header + e.size;
	}
	if (at != hdr.free_uncached || at + need > hdr.free_cached) goto out;
	s_smem_w32(part + at, SMEM_CANARY | (item << 16));
	s_smem_w32(part + at + 4, item_sz);
	s_smem_w32(part + at + 8, item_sz - data_sz);
	s_smem_w32(part + at + 12, 0);
	for (uint32_t z = 0; z < item_sz; z += 4)
		s_smem_w32(part + at + 16 + z, 0);
	s_bar();
	s_smem_w32(part + __offsetof(struct smem_partition, free_uncached), at + need);
	s_bar();
	ok = true;
out:
	*(volatile uint32_t *)(volatile void *)s_tcsr = 0;
	s_bar();
	lck_mtx_unlock(&hakios_smem_alloc_lock);
	return ok;
}

static uint32_t
sg_waiting(void)
{
	uint32_t h = s_smem_r32(sg.desc + GLINK_THEIR_HEAD);
	uint32_t t = s_smem_r32(sg.desc + GLINK_THEIR_TAIL);
	if (h >= sg.theirs_sz || t >= sg.theirs_sz) return 0;
	return h >= t ? h - t : sg.theirs_sz - t + h;
}

static void
sg_peek(void *to, uint32_t off, uint32_t cnt)
{
	uint32_t at = (s_smem_r32(sg.desc + GLINK_THEIR_TAIL) + off) % sg.theirs_sz;
	for (uint32_t i = 0; i < cnt; i++)
		((uint8_t *)to)[i] = s_smem[sg.theirs + ((at + i) % sg.theirs_sz)];
}

static void
sg_advance(uint32_t cnt)
{
	uint32_t t = s_smem_r32(sg.desc + GLINK_THEIR_TAIL);
	s_smem_w32(sg.desc + GLINK_THEIR_TAIL, (t + cnt) % sg.theirs_sz);
	s_bar();
}

static bool
sg_put(const void *a, uint32_t alen, const void *b, uint32_t blen)
{
	uint32_t h = s_smem_r32(sg.desc + GLINK_OUR_HEAD);
	uint32_t t = s_smem_r32(sg.desc + GLINK_OUR_TAIL);
	uint32_t len = alen + blen, padded = (len + 7) & ~7U;
	uint32_t room = t <= h ? sg.ours_sz - h + t : t - h;
	if (!sg.up || room < GLINK_RESERVE + padded) return false;
	volatile uint8_t *q = (volatile uint8_t *)(uintptr_t)s_smem + sg.ours;
	for (uint32_t i = 0; i < padded; i++) {
		q[(h + i) % sg.ours_sz] = i < alen ? ((const uint8_t *)a)[i] :
		    i < len ? ((const uint8_t *)b)[i - alen] : 0;
	}
	s_bar();
	s_smem_w32(sg.desc + GLINK_OUR_HEAD, (h + padded) % sg.ours_sz);
	s_bar();
	*(volatile uint32_t *)(volatile void *)(s_ipcc + IPCC_SEND) = (IPCC_CLIENT_SOCCP << 16) | IPCC_SIG_GLINK;
	s_bar();
	return true;
}

static void
sg_cmd(uint16_t cmd, uint16_t p1, uint32_t p2, const void *more, uint32_t mlen)
{
	struct glink_msg_hdr h = { cmd, p1, p2 };
	(void)sg_put(&h, sizeof(h), more, mlen);
}

static void
sg_offer_intent(uint32_t sz)
{
	uint32_t idx = sg.our_intent_count;
	if (idx >= 16) return;
	sg.our_intents[idx].data = kalloc_data(sz, Z_WAITOK | Z_ZERO);
	if (!sg.our_intents[idx].data) return;
	sg.our_intents[idx].size = sz;
	sg.our_intents[idx].fill = 0;
	sg.our_intent_count++;
	uint32_t w[2] = { sz, idx + 1 };
	sg_cmd(GLINK_INTENT, (uint16_t)sg.ours_cid, 1, w, sizeof(w));
}

static void
sg_on_pmic_msg(const uint8_t *buf, uint32_t len)
{
	if (len < sizeof(struct pmic_glink_hdr)) return;
	struct pmic_glink_hdr hdr;
	memcpy(&hdr, buf, sizeof(hdr));
	if (hdr.owner != MSG_OWNER_BC) return;

	if (hdr.opcode == BC_NOTIFY_IND && len >= sizeof(struct bc_notify_msg)) {
		struct bc_notify_msg n;
		memcpy(&n, buf, sizeof(n));
		if (n.notification == PD_SOURCECAP_DONE) sbc.pd_done = true;
		else if (n.notification == PD_PPS_CHECK_COMPLETED) sbc.pps_checked = true;
		else if (n.notification == BC_UFCS_HANDSHAKE_OK) sbc.ufcs_hs_ok = true;
		else if (n.notification == BC_UFCS_PDO_READY) sbc.ufcs_pdo_rdy = true;
		else if (n.notification == BC_UFCS_POWER_READY) sbc.ufcs_pwr_rdy = true;
		else if (n.notification == UFCS_EXIT_MODE_NOTIFY) sbc.ufcs_exited = true;
		if (n.notification != 0x80)
			hist_log(true, "notify %#x", n.notification);
		return;
	}
	if (hdr.opcode == PPS_OPCODE_READ_BUFFER && len >= 20) {
		uint32_t avail = (len - sizeof(struct pmic_glink_hdr)) / 4;
		uint32_t n = avail > 16 ? 16 : avail;
		for (uint32_t i = 0; i < n; i++)
			memcpy(&sbc.pps_buf[i], buf + sizeof(struct pmic_glink_hdr) + i * 4, 4);
		sbc.pps_cnt = n;
		sbc.pps_got = true;
		__atomic_add_fetch(&sbc.answers, 1, __ATOMIC_RELEASE);
		return;
	}
	if (hdr.opcode == AP_OPCODE_UFCS_BUFFER && len >= 20) {
		uint32_t avail = (len - sizeof(struct pmic_glink_hdr)) / 8;
		uint32_t n = avail > 16 ? 16 : avail;
		for (uint32_t i = 0; i < n; i++)
			memcpy(&sbc.ufcs_buf[i], buf + sizeof(struct pmic_glink_hdr) + i * 8, 8);
		sbc.ufcs_cnt = n;
		sbc.ufcs_got = true;
		__atomic_add_fetch(&sbc.answers, 1, __ATOMIC_RELEASE);
		return;
	}
	if (len >= sizeof(struct bc_resp_msg)) {
		struct bc_resp_msg r;
		memcpy(&r, buf, sizeof(r));
		sbc.opcode = r.hdr.opcode;
		sbc.prop = r.property_id;
		sbc.val = r.value;
		sbc.ret = r.ret_code;
		__atomic_add_fetch(&sbc.answers, 1, __ATOMIC_RELEASE);
	}
}

static void
sg_pump(void)
{
	struct glink_msg_hdr m;
	uint32_t w[4];
	char name[64];

	while (sg.up) {
		uint32_t avail = sg_waiting();
		if (avail < sizeof(m)) break;
		sg_peek(&m, 0, sizeof(m));
		uint32_t need = sizeof(m);

		switch (m.command) {
		case GLINK_VERSION:
			sg_advance(8);
			sg_cmd(GLINK_VERSION_ACK, GLINK_VERSION_1, m.param2 & GLINK_INTENT_REUSE, NULL, 0);
			if (!sg.agreed) {
				sg.agreed = true;
				const char *ch = "PMIC_RTR_SOCCP_APPS";
				uint32_t clen = (uint32_t)strlen(ch) + 1;
				sg_cmd(GLINK_OPEN, (uint16_t)sg.ours_cid, clen, ch, clen);
			}
			break;
		case GLINK_VERSION_ACK:
			sg_advance(8);
			if (!sg.agreed) {
				sg.agreed = true;
				const char *ch = "PMIC_RTR_SOCCP_APPS";
				uint32_t clen = (uint32_t)strlen(ch) + 1;
				sg_cmd(GLINK_OPEN, (uint16_t)sg.ours_cid, clen, ch, clen);
			}
			break;
		case GLINK_OPEN: {
			uint32_t nlen = m.param2;
			need = (sizeof(m) + nlen + 7) & ~7U;
			if (avail < need) return;
			memset(name, 0, sizeof(name));
			sg_peek(name, sizeof(m), nlen < sizeof(name) - 1 ? nlen : sizeof(name) - 1);
			sg_advance(need);
			if (strcmp(name, "PMIC_RTR_SOCCP_APPS") == 0) {
				sg.theirs_cid = m.param1;
				sg_cmd(GLINK_OPEN_ACK, m.param1, 0, NULL, 0);
				if (!sg.open) {
					sg.open = true;
					for (int i = 0; i < 6; i++) sg_offer_intent(0x200);
					for (int i = 0; i < 4; i++) sg_offer_intent(0x1000);
					say("soccp-chg: PMIC_RTR_SOCCP_APPS OPEN (ours=%u theirs=%u)\n",
					    sg.ours_cid, sg.theirs_cid);
				}
			}
			break;
		}
		case GLINK_OPEN_ACK:
			sg_advance(8);
			break;
		case GLINK_INTENT: {
			uint32_t cnt = m.param2;
			need = (sizeof(m) + cnt * 8 + 7) & ~7U;
			if (avail < need) return;
			if (m.param1 == sg.theirs_cid) {
				for (uint32_t i = 0; i < cnt; i++) {
					sg_peek(w, sizeof(m) + i * 8, 8);
					for (int j = 0; j < 64; j++) {
						if (!sg.their_intents[j].there) {
							sg.their_intents[j].size = w[0];
							sg.their_intents[j].id = w[1];
							sg.their_intents[j].there = true;
							sg.their_intents[j].in_use = false;
							break;
						}
					}
				}
			}
			sg_advance(need);
			break;
		}
		case GLINK_INTENT_REQUEST:
			if (avail < 16) return;
			sg_peek(w, sizeof(m), 8);
			sg_advance(16);
			if (m.param1 == sg.theirs_cid) {
				sg_offer_intent(w[0] > 0x1000 ? w[0] : 0x1000);
				sg_cmd(GLINK_INTENT_REQUEST_ACK, (uint16_t)sg.ours_cid, 1, NULL, 0);
			}
			break;
		case GLINK_INTENT_REQUEST_ACK:
			sg_advance(8);
			break;
		case GLINK_DONE:
		case GLINK_DONE_REUSE:
			sg_advance(8);
			for (int j = 0; j < 64; j++) {
				if (sg.their_intents[j].there && sg.their_intents[j].id == m.param2) {
					sg.their_intents[j].in_use = false;
					if (m.command == GLINK_DONE) sg.their_intents[j].there = false;
					break;
				}
			}
			break;
		case GLINK_DATA:
		case GLINK_DATA_MORE: {
			if (avail < 16) return;
			sg_peek(w, sizeof(m), 8);
			uint32_t chunk = w[0], left = w[1];
			need = (16 + chunk + 7) & ~7U;
			if (avail < need) return;
			uint32_t liid = m.param2;
			if (m.param1 == sg.theirs_cid && liid >= 1 && liid <= sg.our_intent_count) {
				uint32_t idx = liid - 1;
				uint32_t fill = sg.our_intents[idx].fill;
				if (fill + chunk <= sg.our_intents[idx].size) {
					sg_peek(sg.our_intents[idx].data + fill, 16, chunk);
					sg.our_intents[idx].fill = fill + chunk;
				}
				sg_advance(need);
				if (left == 0) {
					uint32_t total = sg.our_intents[idx].fill;
					sg.our_intents[idx].fill = 0;
					sg_on_pmic_msg(sg.our_intents[idx].data, total);
					sg_cmd(GLINK_DONE_REUSE, (uint16_t)sg.ours_cid, liid, NULL, 0);
				}
			} else {
				sg_advance(need);
			}
			break;
		}
		default:
			sg_advance(8);
			break;
		}
	}
}

static bool
sg_send_data(const void *payload, uint32_t len)
{
	if (!sg.open) return false;
	int slot = -1;
	for (int retry = 0; retry < 50 && slot < 0; retry++) {
		sg_pump();
		for (int j = 0; j < 64; j++) {
			if (sg.their_intents[j].there && !sg.their_intents[j].in_use &&
			    sg.their_intents[j].size >= len) {
				slot = j;
				break;
			}
		}
		if (slot < 0) {
			if (retry == 0) {
				uint32_t req[2] = { len, 0 };
				sg_cmd(GLINK_INTENT_REQUEST, (uint16_t)sg.ours_cid, 0, req, 8);
			}
			s_msleep(10);
		}
	}
	if (slot < 0) return false;
	sg.their_intents[slot].in_use = true;

	struct {
		struct glink_msg_hdr h;
		uint32_t chunk;
		uint32_t left;
	} hdr = {
		.h = { GLINK_DATA, (uint16_t)sg.ours_cid, sg.their_intents[slot].id },
		.chunk = len,
		.left = 0,
	};
	return sg_put(&hdr, sizeof(hdr), payload, len);
}

static bool
bc_xfer(uint32_t opcode, uint32_t prop, uint32_t val, uint32_t *out)
{
	struct bc_req_msg q = {
		.hdr = { MSG_OWNER_BC, MSG_TYPE_REQ_RESP, opcode },
		.battery_id = 0,
		.property_id = prop,
		.value = val,
	};
	uint32_t before = __atomic_load_n(&sbc.answers, __ATOMIC_ACQUIRE);
	if (!sg_send_data(&q, sizeof(q))) return false;
	for (int ms = 0; ms < 500; ms += 5) {
		sg_pump();
		if (__atomic_load_n(&sbc.answers, __ATOMIC_ACQUIRE) != before) {
			if (sbc.opcode == opcode && sbc.prop == prop) {
				if (sbc.ret != 0) return false;
				if (out) *out = sbc.val;
				return true;
			}
			before = __atomic_load_n(&sbc.answers, __ATOMIC_ACQUIRE);
		}
		s_msleep(5);
	}
	return false;
}

static bool
bc_read_pps_buf(void)
{
	struct pps_read_req q = {
		.hdr = { MSG_OWNER_BC, MSG_TYPE_REQ_RESP, PPS_OPCODE_READ_BUFFER },
		.data_size = 16,
	};
	sbc.pps_got = false;
	uint32_t before = __atomic_load_n(&sbc.answers, __ATOMIC_ACQUIRE);
	if (!sg_send_data(&q, sizeof(q))) return false;
	for (int ms = 0; ms < 500; ms += 5) {
		sg_pump();
		if (sbc.pps_got || __atomic_load_n(&sbc.answers, __ATOMIC_ACQUIRE) != before) {
			if (sbc.pps_got) return true;
			before = __atomic_load_n(&sbc.answers, __ATOMIC_ACQUIRE);
		}
		s_msleep(5);
	}
	return false;
}

static bool
bc_read_ufcs_pdo(void)
{
	struct ufcs_read_req q = {
		.hdr = { MSG_OWNER_BC, MSG_TYPE_REQ_RESP, AP_OPCODE_UFCS_BUFFER },
		.data_size = 7,
		.msg_id = 0, /* UFCS_PDO_INFO */
	};
	sbc.ufcs_got = false;
	uint32_t before = __atomic_load_n(&sbc.answers, __ATOMIC_ACQUIRE);
	if (!sg_send_data(&q, sizeof(q))) return false;
	for (int ms = 0; ms < 500; ms += 5) {
		sg_pump();
		if (sbc.ufcs_got || __atomic_load_n(&sbc.answers, __ATOMIC_ACQUIRE) != before) {
			if (sbc.ufcs_got) return true;
			before = __atomic_load_n(&sbc.answers, __ATOMIC_ACQUIRE);
		}
		s_msleep(5);
	}
	return false;
}

/* ---- Charging state machine (Public PPS / Public UFCS / Fixed PD 9V) ---- */
enum chg_mode { MODE_IDLE = 0, MODE_PD9V = 1, MODE_PPS = 2, MODE_UFCS = 3 };

struct chg_state {
	enum chg_mode mode;
	uint32_t req_mv;
	uint32_t req_ma;
	uint32_t adap_min_mv;
	uint32_t adap_max_mv;
	uint32_t adap_max_ma;
	bool mos_open;
	bool probed;
	uint32_t plug_ticks;
	uint32_t wd_tick;
};

static uint32_t
compute_safe_target_ma(uint32_t adap_max_ma, uint32_t proto_cap_ma, uint32_t cur_ma, uint32_t cell_mv, int32_t temp_c)
{
	uint32_t cap = adap_max_ma < proto_cap_ma ? adap_max_ma : proto_cap_ma;
	if (temp_c >= SAFE_WARM2_TEMP_C) {
		if (cap > 2500) cap = 2500;
	} else if (temp_c >= SAFE_WARM1_TEMP_C) {
		if (cap > 3500) cap = 3500;
	}
	/* Smooth hysteretic CV taper: avoids 2.5A <-> 4.0A oscillation at 75-88% SOC */
	uint32_t next_ma = cur_ma;
	if (cell_mv >= SAFE_CV_STEPDOWN_MV) {
		next_ma = (cur_ma > 1750) ? (cur_ma - 250) : 1500;
	} else if (cell_mv >= SAFE_CV_HOLD_MV) {
		next_ma = cur_ma;
	} else {
		if (cur_ma + 500 <= cap) next_ma = cur_ma + 500;
		else next_ma = cap;
	}
	if (next_ma > cap) next_ma = cap;
	if (next_ma < 1500) next_ma = 1500;
	return next_ma;
}

static void
exit_direct_charge(struct chg_state *cs, const char *reason)
{
	if (cs->mode == MODE_PPS || cs->mode == MODE_UFCS || cs->mos_open) {
		hist_log(true, "EXIT mode=%d mos=%d reason=%s", cs->mode, cs->mos_open, reason);
	}
	if (cs->mos_open) {
		(void)bc_xfer(OPLUS_OPCODE_SET_REQ, OPLUS_USB_PPS_MOS_CTRL, 0, NULL);
		cs->mos_open = false;
	}
	if (cs->mode == MODE_UFCS) {
		(void)bc_xfer(OPLUS_OPCODE_SET_REQ, OPLUS_USB_SET_UFCS_EXIT, 1, NULL);
	} else if (cs->mode == MODE_PPS) {
		(void)bc_xfer(OPLUS_OPCODE_SET_REQ, OPLUS_SET_PDO, OPLUS_PD_5V_PDO, NULL);
	}
	/* Restore main buck charger safely */
	(void)bc_xfer(OPLUS_OPCODE_SET_REQ, OPLUS_USB_SUSPEND_PMIC, 0, NULL);
	(void)bc_xfer(OPLUS_OPCODE_SET_REQ, OPLUS_PROPERTY_CHARGING_ENABLE, 1, NULL);
	(void)bc_xfer(OPLUS_OPCODE_SET_REQ, OPLUS_CHG_EN, 1, NULL);
	(void)bc_xfer(OPLUS_OPCODE_SET_REQ, OPLUS_PROPERTY_SET_ICL, 2000, NULL);
	(void)bc_xfer(OPLUS_OPCODE_SET_REQ, OPLUS_PROPERTY_SET_FCC, 2000, NULL);
	cs->mode = MODE_IDLE;
	cs->req_mv = 5000;
	cs->req_ma = 1000;
}

static bool
set_ufcs_pdo_wait(uint32_t mv, uint32_t ma)
{
	for (int i = 0; i < 30; i++) {
		sg_pump();
		if (sbc.ufcs_exited) return false;
		if (sbc.ufcs_pwr_rdy || i >= 15) {
			bool r1 = bc_xfer(OPLUS_OPCODE_SET_REQ, OPLUS_USB_SET_UFCS_VOLT, mv, NULL);
			bool r2 = bc_xfer(OPLUS_OPCODE_SET_REQ, OPLUS_USB_SET_UFCS_CURRENT, ma, NULL);
			sbc.ufcs_pwr_rdy = false;
			return r1 && r2;
		}
		s_msleep(20);
	}
	return false;
}

static bool
start_bypass_mos(struct chg_state *cs, uint32_t cell_mv, bool is_ufcs)
{
	/* GT8 Pro 2S battery: target_vbus = floor(2*cell_mv, 100) + 800 mV and 2500 mA initial
	 * so forward current stays firmly positive when bypass MOS closes (prevents reverse-current MOS trip) */
	uint32_t pack_mv = cell_mv * 2;
	uint32_t target_vbus = ((pack_mv / 100) * 100) + 800;
	if (target_vbus < cs->adap_min_mv) target_vbus = cs->adap_min_mv;
	if (target_vbus > cs->adap_max_mv) target_vbus = cs->adap_max_mv;
	if (target_vbus > SAFE_VBUS_MAX_MV) target_vbus = SAFE_VBUS_MAX_MV;

	hist_log(true, "%s start: cell=%umV pack=%umV target_vbus=%umV (adap %u..%umV %umA)",
	         is_ufcs ? "UFCS" : "PPS", cell_mv, pack_mv, target_vbus,
	         cs->adap_min_mv, cs->adap_max_mv, cs->adap_max_ma);

	/* Suspend main buck charger BEFORE raising VBUS & opening bypass MOS */
	(void)bc_xfer(OPLUS_OPCODE_SET_REQ, OPLUS_PROPERTY_CHARGING_ENABLE, 0, NULL);
	(void)bc_xfer(OPLUS_OPCODE_SET_REQ, OPLUS_PROPERTY_SET_ICL, 100, NULL);

	cs->req_mv = target_vbus;
	cs->req_ma = (cs->adap_max_ma >= 2500) ? 2500 : cs->adap_max_ma;
	bool ok;
	if (is_ufcs) {
		ok = set_ufcs_pdo_wait(cs->req_mv, cs->req_ma);
	} else {
		bool r1 = bc_xfer(OPLUS_OPCODE_SET_REQ, OPLUS_USB_SET_PPS_VOLT, cs->req_mv, NULL);
		bool r2 = bc_xfer(OPLUS_OPCODE_SET_REQ, OPLUS_USB_SET_PPS_CURR, cs->req_ma, NULL);
		ok = r1 && r2;
	}
	if (!ok) {
		hist_log(true, "%s initial PDO set failed (%umV/%umA)", is_ufcs ? "UFCS" : "PPS", cs->req_mv, cs->req_ma);
		return false;
	}

	/* Wait up to 2 s for VBUS to settle near target_vbus */
	uint32_t vbus_mv = 0;
	for (int i = 0; i < 20; i++) {
		s_msleep(100);
		sg_pump();
		uint32_t uv = 0;
		if (bc_xfer(BC_USB_STATUS_GET, USB_VOLT_NOW, 0, &uv)) {
			vbus_mv = uv / 1000;
			if (vbus_mv + 400 >= target_vbus && vbus_mv <= target_vbus + 500)
				break;
		}
	}
	hist_log(true, "%s VBUS settled=%umV (target=%umV), opening bypass MOS",
	         is_ufcs ? "UFCS" : "PPS", vbus_mv, target_vbus);
	if (vbus_mv < 6500 || vbus_mv > SAFE_VBUS_MAX_MV + 400) {
		hist_log(true, "%s VBUS out of range (%umV), abort MOS", is_ufcs ? "UFCS" : "PPS", vbus_mv);
		return false;
	}

	if (!bc_xfer(OPLUS_OPCODE_SET_REQ, OPLUS_USB_PPS_MOS_CTRL, 1, NULL)) {
		hist_log(true, "%s MOS_CTRL(1) failed", is_ufcs ? "UFCS" : "PPS");
		return false;
	}
	s_msleep(200);
	uint32_t mos_st = 0;
	(void)bc_xfer(OPLUS_OPCODE_GET_REQ, OPLUS_USB_PPS_MOS_CTRL, 0, &mos_st);
	if (!mos_st) {
		hist_log(true, "%s MOS did not stay open (st=%u), abort", is_ufcs ? "UFCS" : "PPS", mos_st);
		(void)bc_xfer(OPLUS_OPCODE_SET_REQ, OPLUS_USB_PPS_MOS_CTRL, 0, NULL);
		return false;
	}
	cs->mos_open = true;
	/* Suspend main buck charger so direct-charge bypass path carries full current */
	(void)bc_xfer(OPLUS_OPCODE_SET_REQ, OPLUS_PROPERTY_CHARGING_ENABLE, 0, NULL);
	cs->mode = is_ufcs ? MODE_UFCS : MODE_PPS;
	hist_log(true, "%s BYPASS MOS OPEN! ramping current...", is_ufcs ? "UFCS" : "PPS");
	return true;
}

static void
soccp_chg_thread(__unused void *param, __unused wait_result_t wr)
{
	s_msleep(2500);

	s_smem = (const volatile uint8_t *)ml_io_map_unmappable(SOCCP_SMEM_PHYS, SOCCP_SMEM_SIZE, VM_WIMG_WCOMB);
	s_ipcc = ml_io_map(IPCC_PHYS, 0x1000);
	s_tcsr = ml_io_map(TCSR_MUTEX_PHYS, 0x1000);
	if (!s_smem || !s_ipcc || !s_tcsr) {
		say("soccp-chg: MMIO map failed\n");
		return;
	}

	uint32_t cl = 0, psz = 0;
	uint32_t part = s_find_partition(SMEM_HOST_APPS, SMEM_HOST_SOCCP, &cl, &psz);
	if (part == 0) {
		say("soccp-chg: no SMEM partition (0, 19)\n");
		return;
	}
	uint32_t d_sz = 0, o_sz = 0, t_sz = 0;
	sg.desc = s_find_item(part, cl, ITEM_GLINK_DESC, &d_sz);
	sg.ours = s_find_item(part, cl, ITEM_GLINK_OUR_Q, &o_sz);
	sg.theirs = s_find_item(part, cl, ITEM_GLINK_THEIR_Q, &t_sz);

	if (sg.desc == 0 && s_alloc_item(part, ITEM_GLINK_DESC, 32))
		sg.desc = s_find_item(part, cl, ITEM_GLINK_DESC, &d_sz);
	if (sg.ours == 0 && s_alloc_item(part, ITEM_GLINK_OUR_Q, 16384))
		sg.ours = s_find_item(part, cl, ITEM_GLINK_OUR_Q, &o_sz);

	for (int wait = 0; wait < 30 && sg.theirs == 0; wait++) {
		sg.theirs = s_find_item(part, cl, ITEM_GLINK_THEIR_Q, &t_sz);
		if (sg.theirs == 0) s_msleep(100);
	}
	if (!sg.desc || !sg.ours || !sg.theirs || o_sz < 1024 || t_sz < 1024) {
		say("soccp-chg: GLINK queues incomplete\n");
		return;
	}

	sg.ours_sz = o_sz;
	sg.theirs_sz = t_sz;
	sg.ours_cid = 1;
	sg.up = true;
	sg_cmd(GLINK_VERSION, GLINK_VERSION_1, GLINK_INTENT_REUSE, NULL, 0);

	for (int ms = 0; ms < 5000 && !sg.open; ms += 10) {
		sg_pump();
		s_msleep(10);
	}
	if (!sg.open) {
		say("soccp-chg: PMIC_RTR_SOCCP_APPS open timeout\n");
		return;
	}

	{
		struct pmic_glink_hdr sub = { MSG_OWNER_BC, MSG_TYPE_REQ_RESP, BC_SET_NOTIFY_REQ };
		(void)sg_send_data(&sub, sizeof(sub));
	}

	struct chg_state cs;
	memset(&cs, 0, sizeof(cs));
	uint32_t tick = 0;
	bool was_online = false;
	uint32_t cached_full_uah = 0, cached_design_uah = 0, cached_cycles = 0;
	(void)bc_xfer(BC_BATTERY_STATUS_GET, BATT_CHG_FULL, 0, &cached_full_uah);
	(void)bc_xfer(BC_BATTERY_STATUS_GET, BATT_CHG_FULL_DESIGN, 0, &cached_design_uah);
	(void)bc_xfer(BC_BATTERY_STATUS_GET, BATT_CYCLE_COUNT, 0, &cached_cycles);
	say("soccp-chg: TI gauge info: full=%uuAh design=%uuAh cycles=%u\n",
	    cached_full_uah, cached_design_uah, cached_cycles);

	for (;;) {
		sg_pump();
		uint32_t ocap = 0, otemp = 0, vbat = 0, ibat = 0;
		uint32_t uon = 0, uv = 0, ui = 0, utype = 0, usub = 0, ppsmax = 0;

		bool ok_cap = bc_xfer(OPLUS_OPCODE_GET_REQ, OPLUS_CAPACITY, 0, &ocap);
		if (!ok_cap) ok_cap = bc_xfer(BC_BATTERY_STATUS_GET, BATT_CAPACITY, 0, &ocap);
		bool ok_tmp = bc_xfer(OPLUS_OPCODE_GET_REQ, OPLUS_BATTERY_TEMP, 0, &otemp);
		bool ok_vb  = bc_xfer(BC_BATTERY_STATUS_GET, BATT_VOLT_NOW, 0, &vbat);
		bool ok_ib  = bc_xfer(BC_BATTERY_STATUS_GET, BATT_CURR_NOW, 0, &ibat);

		bool ok_uon = bc_xfer(BC_USB_STATUS_GET, USB_ONLINE, 0, &uon);
		(void)bc_xfer(BC_USB_STATUS_GET, USB_VOLT_NOW, 0, &uv);
		(void)bc_xfer(BC_USB_STATUS_GET, USB_CURR_NOW, 0, &ui);
		(void)bc_xfer(OPLUS_OPCODE_GET_REQ, OPLUS_USB_TYPE, 0, &utype);
		(void)bc_xfer(OPLUS_OPCODE_GET_REQ, OPLUS_USB_SUBTYPE, 0, &usub);
		(void)bc_xfer(OPLUS_OPCODE_GET_REQ, OPLUS_USB_GET_PPS_MAX_CURR, 0, &ppsmax);

		uint32_t cell_mv = vbat / 1000;
		int32_t ibat_ma = (int32_t)ibat / 1000;
		int32_t temp_01c = ok_tmp ? ((int32_t)otemp / 10) : 250;
		int32_t temp_c = temp_01c / 10;
		uint32_t vbus_mv = uv / 1000;
		int32_t ibus_ma = (int32_t)ui / 1000;

		/* Report real TI sn28z729 gauge to iOS (exclusive owner — vbat.c yields once active!)
		 * Note: Qualcomm/OPLUS BATT_CURR_NOW is positive when DISCHARGING, negative when CHARGING;
		 * iOS BoardBattery expects positive = charging, negative = discharging. */
		if (ok_cap && ok_vb && cell_mv >= 2500 && cell_mv <= 5000) {
			int32_t ios_curr_ua = -(int32_t)ibat;
			int32_t ios_curr_ma = ios_curr_ua / 1000;
			struct hakios_battery_state bs;
			memset(&bs, 0, sizeof(bs));
			bs.size = sizeof(bs);
			bs.percent_hundredths = (int)(ocap > 10000 ? 10000 : ocap);
			bs.voltage_uv = (int)vbat;
			bs.current_ua = ios_curr_ua;
			bs.temperature_hundredths = ok_tmp ? (int32_t)otemp : 2500;
			bs.full_uah = (int)cached_full_uah;
			bs.design_uah = (int)cached_design_uah;
			bs.cycles = (int)cached_cycles;
			bs.present = 1;
			bs.external = uon ? 1 : 0;
			bs.status = !uon ? 2 :
			            (ios_curr_ma > 50 || cs.mos_open) ? 1 :
			            (ocap >= 9950) ? 4 : 3;
			if (!hakios_soccp_battery_active) {
				hakios_soccp_battery_active = 1;
				say("soccp-chg: TI sn28z729 gauge took exclusive battery control (vbat.c yielded)\n");
			}
			hakios_battery_report(&bs);
		}

		/* Detect unplug */
		if (!ok_uon || !uon) {
			if (was_online) {
				exit_direct_charge(&cs, "unplug");
				cs.probed = false;
				cs.plug_ticks = 0;
				was_online = false;
			}
			if (tick < 3 || (tick % 10) == 0) {
				say("soccp-chg: soc=%u.%u%% cell=%umV ibat=%dmA temp=%d.%dC | unplugged\n",
				    ocap / 100, (ocap % 100) / 10, cell_mv, ibat_ma, temp_c,
				    (temp_01c < 0 ? -temp_01c : temp_01c) % 10);
			}
			tick++;
			for (int w = 0; w < 20; w++) { sg_pump(); s_msleep(100); }
			continue;
		}

		/* Plugged in! If plugged back into PC (type=1 SDP, vbus<5500) and we have fast-charge history, replay it! */
		if (!was_online) {
			was_online = true;
			cs.probed = false;
			cs.plug_ticks = 0;
			sbc.ufcs_hs_ok = false;
			sbc.ufcs_pdo_rdy = false;
			sbc.ufcs_pwr_rdy = false;
			sbc.ufcs_exited = false;
		}
		if (utype == 1 && vbus_mv < 5500 && hist_dirty && cs.plug_ticks >= 2) {
			hist_replay_now();
		}

		cs.plug_ticks++;
		bool is_fast_session = (cs.mode != MODE_IDLE || vbus_mv > 5500 || usub >= 3 || utype != 1);

		if (tick < 4 || (tick % 4) == 0 || cs.mode != MODE_IDLE) {
			if (is_fast_session) {
				uint32_t cp_vbus = 0, cp_ibus = 0;
				if (cs.mode == MODE_PPS || cs.mode == MODE_UFCS) {
					(void)bc_xfer(OPLUS_OPCODE_GET_REQ, OPLUS_USB_PPS_GET_CP_VBUS, 0, &cp_vbus);
					(void)bc_xfer(OPLUS_OPCODE_GET_REQ, OPLUS_USB_PPS_GET_CP_MASTER_IBUS, 0, &cp_ibus);
				}
				int32_t eff_ma = (cp_ibus > 100) ? (int32_t)cp_ibus :
				                 ((cs.mode == MODE_PPS || cs.mode == MODE_UFCS) && ibat_ma < -100) ? (-ibat_ma + ibus_ma) :
				                 ibus_ma;
				uint32_t eff_mv = (cp_vbus > 3000) ? cp_vbus : vbus_mv;
				uint32_t mw = (eff_ma > 0) ? (uint32_t)(((uint64_t)eff_mv * (uint64_t)eff_ma) / 1000ULL) : 0;
				hist_log(true, "m=%d soc=%u.%u%% cell=%umV ibat=%dmA temp=%d.%dC | vbus=%umV ibus=%dmA cp=%u/%u (%u.%uW) t=%u sub=%u pps=%u req=%u/%u",
				         cs.mode, ocap / 100, (ocap % 100) / 10, cell_mv, ibat_ma,
				         temp_c, (temp_01c < 0 ? -temp_01c : temp_01c) % 10,
				         vbus_mv, ibus_ma, cp_vbus, cp_ibus, mw / 1000, (mw % 1000) / 100, utype, usub, ppsmax, cs.req_mv, cs.req_ma);
			} else {
				say("soccp-chg: soc=%u.%u%% cell=%umV ibat=%dmA temp=%d.%dC | usb=1 vbus=%umV ibus=%dmA type=%u sub=%u pps=%u\n",
				    ocap / 100, (ocap % 100) / 10, cell_mv, ibat_ma,
				    temp_c, (temp_01c < 0 ? -temp_01c : temp_01c) % 10,
				    vbus_mv, ibus_ma, utype, usub, ppsmax);
			}
		}

		/* Safety check while in direct charge (PPS or UFCS) */
		if (cs.mode == MODE_PPS || cs.mode == MODE_UFCS) {
			if (temp_c < SAFE_MIN_TEMP_C || temp_c > SAFE_MAX_TEMP_C) {
				exit_direct_charge(&cs, "temp-limit");
			} else if (cell_mv >= SAFE_EXIT_CELL_MV || ocap >= SAFE_EXIT_SOC_CENTI) {
				exit_direct_charge(&cs, "cv-soc-done");
			} else if (cs.mode == MODE_UFCS && sbc.ufcs_exited) {
				exit_direct_charge(&cs, "ufcs-adapter-exit");
			} else {
				/* Check MOS still open & feed watchdog every ~2 s */
				uint32_t mos_st = 0;
				(void)bc_xfer(OPLUS_OPCODE_GET_REQ, OPLUS_USB_PPS_MOS_CTRL, 0, &mos_st);
				if (!mos_st) {
					exit_direct_charge(&cs, "mos-closed");
				} else {
					/* Feed bypass MOS watchdog EVERY 1 s */
					(void)bc_xfer(OPLUS_OPCODE_SET_REQ, OPLUS_USB_PPS_MOS_CTRL, 1, NULL);

					/* Smooth hysteretic CC/CV ramp (no 2.5A <-> 4.0A oscillation) */
					uint32_t proto_cap = (cs.mode == MODE_UFCS) ? SAFE_UFCS_MAX_MA : SAFE_PPS_MAX_MA;
					uint32_t next_ma = compute_safe_target_ma(cs.adap_max_ma, proto_cap, cs.req_ma, cell_mv, temp_c);

					uint32_t next_mv = cs.req_mv;
					uint32_t pack_mv = cell_mv * 2;
					uint32_t want_mv = ((pack_mv / 100) * 100) + 800 + (next_ma / 5); /* generous IR drop headroom */
					if (want_mv > cs.adap_max_mv) want_mv = cs.adap_max_mv;
					if (want_mv > SAFE_VBUS_MAX_MV) want_mv = SAFE_VBUS_MAX_MV;
					if (want_mv < cs.adap_min_mv) want_mv = cs.adap_min_mv;
					if (next_mv + 300 <= want_mv) next_mv += 300;
					else if (next_mv > want_mv + 300) next_mv -= 300;
					else next_mv = want_mv;

					cs.req_mv = next_mv;
					cs.req_ma = next_ma;
					/* Always refresh PPS/UFCS PDO every 1 s so adapter PPS watchdog (10s) never resets */
					if (cs.mode == MODE_UFCS) {
						(void)set_ufcs_pdo_wait(cs.req_mv, cs.req_ma);
					} else {
						(void)bc_xfer(OPLUS_OPCODE_SET_REQ, OPLUS_USB_SET_PPS_VOLT, cs.req_mv, NULL);
						(void)bc_xfer(OPLUS_OPCODE_SET_REQ, OPLUS_USB_SET_PPS_CURR, cs.req_ma, NULL);
					}
				}
			}
			tick++;
			for (int w = 0; w < 10; w++) { sg_pump(); s_msleep(100); } /* 1 s loop while fast charging */
			continue;
		}

		/* Probe fast-charging protocols once BC1.2/PD settles (~2 s after plug-in) */
		if (!cs.probed && cs.plug_ticks >= 2 && utype != 1 &&
		    temp_c >= SAFE_MIN_TEMP_C && temp_c <= SAFE_MAX_TEMP_C &&
		    cell_mv >= 3200 && cell_mv < SAFE_EXIT_CELL_MV && ocap < SAFE_EXIT_SOC_CENTI) {
			cs.probed = true;
			(void)bc_xfer(OPLUS_OPCODE_SET_REQ, OPLUS_AP_FASTCHG_ALLOW, 1, NULL);

			/* 1) Try Public USB-PD PPS first */
			bool got_pps = false;
			if (bc_read_pps_buf()) {
				uint32_t imax = sbc.pps_buf[0], vmax = sbc.pps_buf[1];
				hist_log(true, "PPS probe: imax=%u vmax=%u pdo0=%#x pdo1=%#x pdo2=%#x pdo3=%#x pdo4=%#x",
				         imax, vmax, sbc.pps_buf[2], sbc.pps_buf[3], sbc.pps_buf[4], sbc.pps_buf[5], sbc.pps_buf[6]);
				uint32_t best_min = 0, best_max = 0, best_ma = 0;
				for (uint32_t i = 2; i < sbc.pps_cnt && i < 10; i++) {
					uint32_t pdo = sbc.pps_buf[i];
					if (pdo == 0) continue;
					/* Augmented PDO (PPS): bits[31:30] == 3, bits[29:28] == 0 */
					if (((pdo >> 30) & 3) == 3 && ((pdo >> 28) & 3) == 0) {
						uint32_t pmin = ((pdo >> 8) & 0xff) * 100;
						uint32_t pmax = ((pdo >> 17) & 0xff) * 100;
						uint32_t pma  = (pdo & 0x7f) * 50;
						if (pmax >= 9000 && pmin <= 7000 && pma >= 2000 && pma >= best_ma) {
							best_min = pmin; best_max = pmax; best_ma = pma;
						}
					}
				}
				if (best_ma == 0 && vmax >= 9000 && imax >= 2000) {
					best_min = 5000; best_max = vmax; best_ma = imax;
				}
				if (best_ma >= 2000) {
					cs.adap_min_mv = best_min;
					cs.adap_max_mv = best_max;
					cs.adap_max_ma = best_ma;
					got_pps = start_bypass_mos(&cs, cell_mv, false);
				}
			}

			/* 2) If not PPS, try Public UFCS (standard D+/D- UFCS via SOCCP) */
			bool got_ufcs = false;
			if (!got_pps) {
				sbc.ufcs_hs_ok = false;
				sbc.ufcs_pdo_rdy = false;
				sbc.ufcs_pwr_rdy = false;
				sbc.ufcs_exited = false;
				if (bc_xfer(OPLUS_OPCODE_SET_REQ, OPLUS_USB_SET_UFCS, 1, NULL)) {
					for (int w = 0; w < 60 && !sbc.ufcs_hs_ok; w++) {
						sg_pump();
						s_msleep(15);
					}
					if (sbc.ufcs_hs_ok) {
						hist_log(true, "UFCS handshake OK! waiting PDO...");
						for (int w = 0; w < 40 && !sbc.ufcs_pdo_rdy; w++) {
							sg_pump();
							s_msleep(15);
						}
						if (bc_read_ufcs_pdo()) {
							uint32_t best_min = 0, best_max = 0, best_ma = 0;
							for (uint32_t i = 0; i < sbc.ufcs_cnt && i < 7; i++) {
								uint64_t p = sbc.ufcs_buf[i];
								if (p == 0) break;
								uint32_t pmin = UFCS_PDO_VOL_MIN(p);
								uint32_t pmax = UFCS_PDO_VOL_MAX(p);
								uint32_t pma  = UFCS_PDO_CURR_MAX(p);
								hist_log(true, "UFCS pdo[%u]: %u..%umV max=%umA (raw=%#llx)", i, pmin, pmax, pma, p);
								if (pmax >= 9000 && pmin <= 7000 && pma >= 2000 && pma >= best_ma) {
									best_min = pmin; best_max = pmax; best_ma = pma;
								}
							}
							if (best_ma >= 2000) {
								cs.adap_min_mv = best_min;
								cs.adap_max_mv = best_max;
								cs.adap_max_ma = best_ma;
								got_ufcs = start_bypass_mos(&cs, cell_mv, true);
							}
						}
						if (!got_ufcs) {
							(void)bc_xfer(OPLUS_OPCODE_SET_REQ, OPLUS_USB_SET_UFCS_EXIT, 1, NULL);
						}
					} else {
						hist_log(true, "UFCS handshake: no response (not UFCS adapter)");
					}
				}
			}

			/* 3) Fallback: Standard Fixed USB-PD 9V/3A (27W) via main buck charger */
			if (!got_pps && !got_ufcs && usub == 3) {
				bool e1 = bc_xfer(OPLUS_OPCODE_SET_REQ, OPLUS_CHG_EN, 1, NULL);
				bool e2 = bc_xfer(OPLUS_OPCODE_SET_REQ, OPLUS_PROPERTY_SET_ICL, 3000, NULL);
				bool e3 = bc_xfer(OPLUS_OPCODE_SET_REQ, OPLUS_PROPERTY_SET_FCC, 3000, NULL);
				bool e4 = bc_xfer(OPLUS_OPCODE_SET_REQ, OPLUS_SET_PDO, OPLUS_PD_9V_PDO, NULL);
				cs.mode = MODE_PD9V;
				hist_log(true, "Fixed PD 9V/3A fallback: en=%d icl=%d fcc=%d pdo9v=%d", e1, e2, e3, e4);
			}
		}

		tick++;
		for (int w = 0; w < 20; w++) { sg_pump(); s_msleep(100); }
	}
}

void
hakios_soccp_chg_init(void)
{
	thread_t th = THREAD_NULL;
	kern_return_t kr = kernel_thread_start(soccp_chg_thread, NULL, &th);
	if (kr == KERN_SUCCESS && th != THREAD_NULL) {
		thread_deallocate(th);
		say("soccp-chg: D85 r4 thread started (Public PPS + Public UFCS + Fixed PD)\n");
	}
}
